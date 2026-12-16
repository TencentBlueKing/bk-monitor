# 告警分派 API 联调手册 · AI 分析与定向降噪

**适用版本**　TAPD #140574793 · 2026-12-14 R2 · 规则组能力 `dispatch_config_version: 2`。2026-12-15 对照 `master@b0d7aca463` 核对。本文以需求指定的 R2 为开发目标，接口是否可用须在目标环境确认。

覆盖监控平台 `#/alarm-dispatch`（列表）、`#/alarm-dispatch-config/:id`（配置规则）和告警详情「视图 → 分派和通知」。路径相对监控 Web 站点，保留尾部 `/`。以下字段均以 HTTP 实际传输的名称为准。

> **整组保存会删除本次未带回的原规则。** 修改一行也要先取该组全部规则。读取失败、只有分页或筛选子集时禁止保存。调试和保存共用一份完整草稿。新版字段只走 `match_debug_v2/` 和 `batch_update_v2/`。

| 我要做什么 | 从这里开始 |
| --- | --- |
| 接入列表、新建、改名、删除 | [调用顺序](#overview) → [请求与错误](#protocol) → [组和规则查询](#groups) |
| 开发新增、编辑、复制和批改 | [规则字段](#models) → [双群与降噪](#config-v2) → [回填与提交映射](#mapping) → [完整草稿](#draft-v2) |
| 验证调试和保存 | [效果调试](#a5-v2) → [整组保存](#a6-v2) → [回读核对](#readback) |
| 解释一次告警 | [当时的命中和快照](#d1) → [最终裁决](#result-v2) → [流转记录](#d2) → [普通通知任务](#d3) |
| 联调排查 | [验收清单和接入缺口](#r2-checks) · [条件选项与普通告警组](#options) · [侧栏和权限](#related) · [旧接口迁移](#legacy) |

<a id="overview"></a>
<a id="changes"></a>
## 1. 前端操作与接口清单

规则组决定优先级，规则记录条件与动作，普通告警组提供人员。AI 结果群单独配置。告警分派与 AI 分析分别裁决，前端展示后台返回的结果。独立订阅和策略自带的处理套餐不受定向降噪影响。

| 操作 | 方法与路径 | 读取结果或下一步 | 本期变化 |
| --- | --- | --- | --- |
| [A1 进入分派页](#a1) | GET `/fta/assign/rule_groups/` | 规则组数组，检查版本与可编辑性 | 返回扩展 |
| [A2 读规则](#a2) | GET `/fta/assign/rules/` | 按 `assign_group_id` 关联组，编辑时按组取全 | 返回扩展 |
| [A3 新建组](#a3) | POST `/fta/assign/rule_groups/` | 组对象，取 `id` 与能力版本 | 返回扩展 |
| [A4 列表改名或调整优先级](#a4) | PATCH `/fta/assign/rule_groups/{pk}/` | 组对象，刷新 A1、A2 | 沿用 |
| [A5-v2 效果调试](#a5-v2) | POST `/fta/assign/rule_operate/match_debug_v2/` | 组 → 规则 → 生效和被压制的样本 | **新增** |
| [A6-v2 确认保存](#a6-v2) | POST `/fta/assign/rule_operate/batch_update_v2/` | 规则 ID 清单，再调 A2、A8 | **新增** |
| [A7 确认删组](#a7) | DELETE `/fta/assign/rule_groups/{pk}/` | 刷新组和规则，仅限明确删除操作 | 沿用 |
| [A8 读当前组](#a8) | GET `/fta/assign/rule_groups/{pk}/` | 回读组设置、对比当前优先级 | 返回扩展 |
| [A9 读当前规则](#a9) | GET `/fta/assign/rules/{pk}/` | 读取当前配置，再用返回的组 ID 查 A8 | 返回扩展 |
| [D1 进入告警详情](#d1) | GET `/fta/alert/v2/alert/detail/` | 匹配状态、历史规则和最终裁决 | 返回扩展 |
| [D2 展开流转记录](#d2) | POST `/fta/alert/v2/alert/log/` | 流水数组，筛选中加入 `DISPATCH_NOISE` | 调用调整 |
| [D3 展开通知状态](#d3) | GET `/fta/alert/v2/action/detail/sub_actions/` | 按接收人和渠道组织的普通通知状态 | 沿用 |

R2 附件速查表对应其中 10 项。A4、A7 沿用现有组操作。当前分派页的候选与关联接口集中在第 9、10 节。两个新增 POST 在本地基线的 [assign 模块](../src/monitor-api/modules/assign.js) 尚未注册，下文对应函数名为建议命名。

### 首次联调的核对路径

1. 读目标组和全部规则。确认版本为整数 `2`、组允许编辑且当前业务有管理权限。
2. 在[完整草稿](#draft-v2)中为已有 AI 规则增加一个告警结果群，再增加一条仅阻断分派的规则。另一个低优先级组已有普通通知，保持该组不变。
3. 选取一条能命中这三行的历史告警进行模拟。高组生效 2 次，低组 0 次，去重后只有 1 条告警。低组通知应出现在 `suppressed_alerts`，原因是 `noise_won`。
4. 用户确认后只保存正在编辑的组。按组回读原 ID、新 ID、两类群、方向和备注。用同条件的**新告警**核对 D1 和 D2，旧告警快照应保持不变。

```mermaid
sequenceDiagram
    participant P as 分派页面
    participant S as 监控 Web API
    participant D as 告警详情
    P->>S: A1 组列表或 A3 用户确认建组
    S-->>P: 组 ID、版本与编辑权限
    P->>S: A2 按组读全部规则
    alt 版本为 2 且具备管理权限并可编辑
        P->>S: A5-v2 完整草稿和样本时间
        S-->>P: 按组返回生效和被压制的样本
        opt 用户确认保存
            P->>S: A6-v2 原完整草稿
            S-->>P: 保留和删除的规则 ID
            P->>S: A2、A8 回读并核对
        end
    else 能力或权限不足
        P->>P: 保留草稿并说明原因
    end
    D->>S: D1 按告警 ID 读历史裁决
    opt 展开与当前配置对比
        D->>S: A9 读单条规则，再按当前组 ID 读 A8
    end
    D->>S: D2 查询流转记录
    opt 普通通知任务
        D->>S: D3 按父任务 ID 查渠道状态
    end
```

模拟不会改写历史。保存后的效果用同条件的新告警核对。联合部署时监控与 BKFara 两个入口复用同一组件、业务和监控权限。BKFara 独立部署时隐藏监控分派入口，由 BKFara 管理自有数据。自动分析和发送结果由 BKFara 负责。

本期保留通知升级、ITSM 和策略自带的 Issue 聚合。未新增分派生成 Issue、群名解析、直接发群或触发 AI 的接口。

<a id="protocol"></a>
## 2. 请求、权限与响应

### 2.1 请求约定

- 表中的 `int` 指整数，`T[]` 指数组，`?` 表示字段可以省略，`null` 表示显式空值。模板中 `{{变量}}` 由调用方替换为相应类型的值，带双引号的占位符为字符串。模板只描述协议，不包含可直接提交的业务数据。
- `{pk}` 是路径参数。GET 用 Query，POST、PATCH、DELETE 按页面封装用 Body。下文以 JSON 表达结构，直接调用时使用 `Content-Type: application/json`。保留站点部署前缀，不给 `/fta/` 额外添加 `/rest/v2/`。
- 默认在当前业务上下文补 `bk_biz_id: int`。URL 中的 `bizId` 是前端路由参数。缺少可用业务 ID 时封装可按配置补 `space_uid: string`，这不替代序列化器明确要求的 `bk_biz_id`。告警聚合还使用复数 `bk_biz_ids: int[]`。空间目录 C11 关闭自动补参。
- 页面使用已有登录态，封装处理 CSRF、来源和追踪信息，并设置 `X-Requested-With: XMLHttpRequest`。文档中的请求模板省略认证信息。
- 组和规则的读取、条件键查询使用 `view_rule_v2`，新增、修改、删除、**效果调试**、批量保存使用 `manage_rule_v2`。CMDB 属性查询沿用通用业务访问校验。告警组读权限为 `view_notify_team_v2`。全局资源还涉及租户和对象权限，仅凭按钮可见或 `edit_allowed` 无法确认写权限。

**R2 权限与标识**　A5-v2、A6-v2 都要求 `manage_rule_v2`，详情、流水、子任务沿用已有告警权限，展开当前规则另需 `view_rule_v2`。业务未解析时暂停请求，禁止以全局业务 0 代替。区分空间解析失败、组件加载失败、无权限与成功返回空组。告警 ID、群聊 ID 全程使用字符串，避免大整数精度丢失。

### 2.2 页面请求与响应包装

| 场景 | `monitor-api` 的传参方式 |
| --- | --- |
| 无 `{pk}` 的列表、调试、保存及 D1–D3 | 第一个参数为请求对象，第二个为可选请求配置。告警详情的 `id` 放在查询对象里，传裸字符串会被当成路径参数 |
| 有 `{pk}` 的 A4、A7、A8、A9 | 第一个参数为整数主键，第二个为 Query 或 Body 对象，第三个为可选请求配置 |
| 默认成功响应 | 页面已拿到 `data`。列表直接取数组，保存结果直接读 `rules`。指定 `needRes: true` 才使用 `data.rules` 或顶层 `_meta` |
| 业务上下文 | 使用当前已解析的业务 ID。调用方显式传业务且关闭 `needBiz` 时须自己提供完整业务参数。不能向组或规则中写入当前路由参数名 `bizId` |

以下为 Web 成功响应外层示意。`_meta` 仅在分页时出现。后续响应模板仅展示 `data`。

```text
{
  "result": true,
  "code": 200,
  "message": "OK",
  "data": {{业务结果}},
  "_meta": {"count": {{总条数}}, "next": {{下一页链接或null}}, "previous": {{上一页链接或null}}}
}
```

| 字段 | 类型 | 用途 |
| --- | --- | --- |
| `result` | boolean | 业务成功标志。先检查 HTTP 状态，再检查此值 |
| `code` | int 或 string | 常规成功为 200，B10 人员查询成功为 0。错误码随异常类型变化，不能单独用于判定成功 |
| `message` | string，部分错误可为对象 | 成功提示或失败原因 |
| `data` | 由接口决定 | 下文响应均描述这一层。失败时可能缺失、为空或包含字段错误 |
| `_meta?` | object | 仅通用分页响应出现。`count: int` 是总数，`next/previous: string 或 null` 是翻页链接 |
| `error_details?` | object 或 null | 异常概述、详情等，按异常类型提供 |

Web 的 AJAX 中间件可将成功状态及部分服务端异常统一转换为 HTTP 200。页面请求封装正常返回 `data`，要读 `_meta` 使用 `needRes: true` 获取业务响应包装。用户列表的 `data.results`、插件的 `data.list` 等属于各自的业务结构。

| 现象 | 先检查 |
| --- | --- |
| 401、403 或前端出现权限侧栏 | 登录态、空间、对应读写权限及对象归属。前端也对 499 执行权限提示处理 |
| 校验失败或 `result=false` | `message`、`error_details`，再定位名称、优先级、规则下标、通知升级和动作互斥 |
| 404 或按组查不到数据 | 业务上下文、对象是否已删除、传的是组 ID 还是规则 ID |
| 查询失败却看到空表或空预览 | 部分页面逻辑将异常回退为 `[]`。核对原请求是否成功，读取失败时不要用空列表覆盖配置 |

### 2.3 失败与行级错误

`result=false` 进入异常分支。非 2xx 检查 `err.status`、`err.data`，优先展示 `error_details.popup_message` 或 `error_details.detail`，再取 `message`。超时、取消等情况可能没有错误体。调试或保存失败保留草稿。

例如漏填故障群时，序列化层可能按下列结构给出错误。`rules[0]` 对应**提交数组**第一项，应按本次提交的行键映射回表格，第二项 `{}` 表示该行无此错误。外层也可能只返回文本或顶层 `dispatch_config`、`user_groups` 错误，无法定位行时放在表单顶部。

```text
{"rules":[{"dispatch_config":{"ai_analysis":{"non_field_errors":["{{双群校验提示}}"]}}},{}]}
```

请求实现见 [请求工厂](../src/monitor-api/base.ts)、[响应拦截器](../src/monitor-api/axios/axios.ts)、[Web 渲染器](../../bkmonitor/views/renderers.py) 和 [AJAX 中间件](../../packages/monitor_api/middlewares.py)。

<a id="groups"></a>
## 3. 列表、新建、改名与删除

列表用 A1 的 `id` 与 A2 的 `assign_group_id` 关联。编辑时等待组信息和按组读取的规则均成功，再回填统一条件及开放提交。组名、优先级、`settings` 取组对象，规则本身无独立名称。列表和编辑器都应显示降噪方向与备注。

<a id="a1"></a>
### A1 · 查询规则组【R2 返回扩展】

**GET `/fta/assign/rule_groups/`** · `model.listAssignGroup` · 无需分页。

| Query | 类型 | 要求和含义 |
| --- | --- | --- |
| `bk_biz_id` | int | 页面必带，返回本业务和全局组（`bk_biz_id=0`）。后端没有业务上下文时只查询全局组 |
| `name` / `name__icontains` | string | 可选，精确名称 / 忽略大小写的包含匹配，页面未传 |
| `priority` | int | 可选，优先级精确过滤，页面未传 |

默认按 `priority` 降序，**不分页**。`data: AssignGroup[]`，无可见组时为 `[]`。配置页用路由 `:id` 在此数组中查找目标组，同时取所有优先级用于冲突提示。

```text
GET /fta/assign/rule_groups/?bk_biz_id={{业务ID}}
```

以下为支持新版的组数组元素。A3、A8 成功时直接返回一个组对象。版本是可选的只读能力字段。

```text
{
  "id": {{规则组ID}},
  "name": "{{组名}}",
  "bk_biz_id": {{归属业务ID}},
  "priority": {{优先级}},
  "settings": {"public_conditions": {{是否统一设置条件}}},
  "source": "{{来源系统}}",
  "update_user": "{{更新人标识}}",
  "update_time": "{{更新时间}}",
  "edit_allowed": {{是否允许编辑}},
  "dispatch_config_version": 2
}
```

#### AssignGroup

| 字段 | 类型 | 含义与写入规则 |
| --- | --- | --- |
| `id` | int | 规则组主键，作为配置页路由 ID、A4/A7/A8 的 `{pk}` 和 A2/A5-v2/A6-v2 的 `assign_group_id`。页面新建时省略 |
| `bk_biz_id` | int | 所属业务。注意区分当前正在浏览的业务与全局组的归属 |
| `name` | string | 非空组名，模型长度 128。新建及列表改名用此字段，批量改名用 `group_name` |
| `priority` | int | 数值越大越先匹配。前端输入范围 1–10000。建组序列化器默认 0，批量保存必填 |
| `settings` | object | 组设置，默认 `{}`。后端按 JSON 存储 |
| `settings.public_conditions?` | boolean | 配置页是否启用统一条件回显。条件明细仍在各条规则的 `conditions` 中 |
| `source` | string 或 null | 来源系统。`__datalink_collecting__` 表示数据链路内置组 |
| `update_user` / `update_time` | string 或 null | 最后更新人标识和格式化时间，由服务端维护。R2 允许空值，有时间时按当前时区展示 |
| `edit_allowed` | boolean | 根据来源计算。内置组为 false，页面禁用配置与删除，批量保存也会校验 |
| `dispatch_config_version?` | int | **R2 新增，只读**。组返回 `"dispatch_config_version": 2` 才能按新版提交双群及方向。此字段不表示权限或并发版本 |

**判版顺序**　读取目标组的 `dispatch_config_version` → 检查 `edit_allowed` 与业务管理权限 → 调用对应 v2 接口。空列表不能判版，也不能为探测能力自动创建组。用户实际建组后检查 A3 响应。版本缺失、值不符或 v2 不可用时保留草稿，提示环境能力不支持或保存未确认，禁止降级提交新字段。

<a id="a2"></a>
### A2 · 查询分派规则【R2 返回扩展】

**GET `/fta/assign/rules/`** · `model.listAssignRule` · 读列表、编辑底稿及保存后回读。

| Query | 类型 | 要求和含义 |
| --- | --- | --- |
| `bk_biz_id` | int | 页面必带，查询业务及全局规则 |
| `page` | int | 可选，从 1 开始，列表传 1 |
| `page_size` | int | 可选，默认 100，上限 1000，列表传 1000 |
| `assign_group_id` | int | 可选，配置页按一个规则组精确过滤，提供有效值后取消分页 |
| `assign_group_ids` | string | 可选，传 JSON 编码的整数数组字符串，非空数组触发多组过滤并取消分页。不要传逗号串或重复的 `assign_group_ids[]` |

```text
GET /fta/assign/rules/?bk_biz_id={{业务ID}}&page=1&page_size=1000
GET /fta/assign/rules/?bk_biz_id={{业务ID}}&assign_group_id={{规则组ID}}
GET /fta/assign/rules/?bk_biz_id={{业务ID}}&assign_group_ids=%5B{{组ID甲}}%2C{{组ID乙}}%5D
```

`data: AssignRule[]`，结构见[第 4 节](#models)。分页时读顶层 `_meta`，按组时没有该字段。单组和多组过滤**二选一**。多组传 `JSON.stringify(组ID数组)`，由请求层做一次 URL 编码。页面列表只请求第一页，滚动只追加渲染已加载的组。超过 1000 条时应按页取全或按组查询，不能把页面首屏当作整组底稿。

以下为一条开启 AI 的规则在修改前的返回值。A2 返回由此类对象组成的数组，A9 直接返回对象。普通通知和标噪的字段见[规则字典](#models)。可用「组名 + 规则 ID」区分同组多条规则。

```text
{
  "id": {{已有规则ID}},
  "bk_biz_id": {{业务ID}},
  "assign_group_id": {{规则组ID}},
  "is_enabled": true,
  "user_groups": [],
  "user_type": "main",
  "conditions": [{"field": "tags.team", "method": "eq", "value": ["{{团队标签值}}"], "condition": ""}],
  "actions": [],
  "dispatch_config": {
    "ai_analysis": {
      "alert_chat_ids": ["{{告警结果群ID}}"],
      "incident_chat_ids": ["{{故障结果群ID}}"]
    },
    "noise": false
  },
  "alert_severity": 0,
  "additional_tags": []
}
```

<a id="a3"></a>
### A3 · 新建规则组【R2 返回扩展】

**POST `/fta/assign/rule_groups/`** · `model.createAssignGroup`。

```text
{"bk_biz_id": {{业务ID}}, "name": "{{组名}}", "priority": {{优先级}}}
```

- Body 必填 `bk_biz_id: int`、`name: string`。`priority: int` 在页面必填，后端可省略。`settings?: object` 默认 `{}`。页面不提交 `rules`。
- 首组建议优先级为 100。已有组时，页面取首组优先级 `p`，若能被 5 整除则加 5，否则取 `p + 10 - p % 5`。建议值达到 10000 时留空等待输入。
- 页面检查非空、部分 emoji 和优先级冲突。服务端在当前业务及全局组内校验组名及显式优先级唯一，组名不能以 `集成内置` 或 `Datalink BuiltIn` 开头。
- 成功返回 `data: AssignGroup`。读取 `data.id` 跳转配置页。R2 同时取 `data.dispatch_config_version` 和 `data.edit_allowed`，创建请求无需传这两个字段。只要 A3 成功，后续即使取消编辑也会留下已创建的空组。

<a id="a4"></a>
### A4 · 列表直接改名或改优先级

**PATCH `/fta/assign/rule_groups/{pk}/`** · `model.partialUpdateAssignGroup`。

`{pk}: int` 是规则组 ID。Body 传 `bk_biz_id: int` 及本次修改字段。页面一次提交下列一种结构。

```text
{"bk_biz_id": {{业务ID}}, "name": "{{新组名}}"}
{"bk_biz_id": {{业务ID}}, "priority": {{新优先级}}}
```

同 A3 的名称和优先级校验，排除当前组。未提交属性保持原值。返回 `data: AssignGroup`，随后刷新 A1、A2。配置页顶部的同名操作会带上草稿进入 A5-v2，确认后走 A6-v2。

<a id="a7"></a>
### A7 · 删除规则组

**DELETE `/fta/assign/rule_groups/{pk}/`** · `model.destroyAssignGroup`。

| 位置 | 字段 | 类型 | 用途 |
| --- | --- | --- | --- |
| Path | `pk` | int | 必填，要删除的规则组 ID |
| Body | `bk_biz_id` | int | 页面封装补充的业务上下文 |

若需预览删除效果，先向 A5-v2 传 `exclude_groups: [{{规则组ID}}]`。只有用户确认删除指定组后才发 A7。普通模拟即使带了排除项，也不允许调用 A7。A7 不接收 `exclude_groups` 或匹配结果。后端先删除该组全部规则，再将组标记为已删除并停用。页面无恢复入口。

```text
DELETE /fta/assign/rule_groups/{{规则组ID}}/
{"bk_biz_id": {{业务ID}}}
```

成功无业务对象，页面按请求成功判断，随后重新请求 A1、A2。原生删除响应可能是 204，Web AJAX 经过中间件处理后按成功包装读取，勿依赖返回的规则列表。

<a id="a8"></a>
### A8 · 查询一个规则组【R2 返回扩展】

**GET `/fta/assign/rule_groups/{pk}/`** · `model.retrieveAssignGroup`

Path 必填 `pk: int`（组 ID），Query 必填 `bk_biz_id: int`。返回单个 [AssignGroup](#a1)。保存后核对 `priority`、`name`、`settings` 和 `dispatch_config_version`。查看告警时仅用于对比当前配置。

```text
GET /fta/assign/rule_groups/{{规则组ID}}/?bk_biz_id={{业务ID}}
```

<a id="a9"></a>
### A9 · 查询一条当前规则【R2 返回扩展】

**GET `/fta/assign/rules/{pk}/`** · `model.retrieveAssignRule`

Path 必填 `pk: int`（规则 ID），Query 必填 `bk_biz_id: int`。返回单个 [AssignRule](#a2)。详情展开时用命中记录的 `rule_id` 请求，再用返回的 `assign_group_id` 读 A8。当前配置缺失不改变历史命中结果。

```text
GET /fta/assign/rules/{{规则ID}}/?bk_biz_id={{业务ID}}
```

<a id="models"></a>
## 4. 规则、条件和动作字段字典

### 4.1 AssignRule 与批量输入
A2、A9 读取规则。A5-v2 和 A6-v2 的 `rules[]` 只提交下表的草稿字段。业务与组 ID 在外层传一次。编辑行的临时键、复制来源、选中状态和校验提示仅供页面使用。

| 字段 | 类型 | 草稿要求与业务含义 |
| --- | --- | --- |
| `id` | int | 保留或修改已有规则必须传原 ID。新增、复制、CSV 导入行省略，不能用 0、负数或 null 占位 |
| `bk_biz_id` | int | A2 返回，规则归属业务。草稿继承组级值 |
| `assign_group_id` | int | A2 返回，分派规则组 ID。与接收人的告警组 ID 属于不同资源 |
| `is_enabled` | boolean | 可选，序列化器默认 false。页面新增行初始为 true。false 保留规则但跳过匹配 |
| `user_groups` | int[] | 普通告警组 ID，来源 B1。通知或 ITSM 启用时必填。未开 AI 也未标噪时同样必填。纯 AI、纯噪声可传 `[]` |
| `conditions` | Condition[] | 必填且至少一项，按原顺序匹配。R2 停用行仍须满足保存校验 |
| `actions` | AssignAction[] | 普通通知与处理套餐。建议显式提交，清空时传 `[]`。不得把 AI 或噪声作为普通动作写入 |
| `dispatch_config` | DispatchConfig | 可选，AI 分析和噪声配置。省略与显式关闭含义不同，见 [4.4](#config-v2) |
| `alert_severity` | int | 可选，默认 `0` 保持原样，`1` 致命、`2` 预警、`3` 提醒 |
| `additional_tags` | AdditionalTag[] | 可选，追加标签。页面始终提交数组，清空时传 `[]` |
| `user_type` | string | 读取时 `main` 为负责人，`follower` 为关注人。整组请求不提交，不能通过本接口切换角色 |

### 4.2 Condition

| 字段 | 类型 | 要求与含义 |
| --- | --- | --- |
| `field` | string | 必填，实际匹配键，见 [B1–B14](#options)。选择器的展示分组名不能当字段名，后端会尝试去掉前导方括号分组别名 |
| `value` | string[] | 必填，多选值或正则表达式。策略 ID、云区域 ID 等按字符串传。元素允许空串，`[""]` 与 `[]` 含义不同 |
| `method` | string | 可选，默认 `eq` |
| `condition` | string | 可选，默认空串。`and` 或空串与上一项取交集，`or` 从此项开始新的条件组。第一项无前驱 |

| `method` | 页面展示 | 判定方式 |
| --- | --- | --- |
| `eq` | in | 告警值和候选值存在交集 |
| `neq` | not in | 两组值没有交集 |
| `include` | like | 至少一个告警值包含至少一个给定子串 |
| `exclude` | not like | 没有任一给定子串被包含 |
| `reg` | regex | 对第一个告警值搜索给出的正则，任一命中即成功 |
| `nreg` | nregex | 对 `reg` 的结果取反 |
| `issuperset` | ⊇ | 告警的值集合包含全部给定值。由条件选择器在基础运算符列表上追加 |

例如三个连续条件 A、B、C 的连接符分别为 `and`、`or`、`and`，匹配结果是 `A OR (B AND C)`。普通值比较前转为字符串并去掉两端空白。若字段不存在，否定条件同样不会匹配。正则编译失败时正向匹配返回 false，应在提交前检查表达式。

### 4.3 AssignAction、通知升级与 AdditionalTag

| 字段 | 类型 | 要求与含义 |
| --- | --- | --- |
| `action_type` | string | 必填，`notice` 告警通知或 `itsm` 流程套餐。AI 和噪声用 4.4 的对象 |
| `is_enabled` | boolean | 可选，动作是否启用，提交普通动作时默认 true。与规则级开关独立 |
| `action_id` | int | ITSM 使用 B2 的套餐 `id`。缺失或为 0 时匹配器跳过流程，页面直接移除该动作 |
| `upgrade_config` | object | 通知动作的升级配置，下列三个字段均在其内部 |
| `upgrade_config.is_enabled` | boolean | 是否升级通知，默认 false |
| `upgrade_config.user_groups` | int[] | 升级组，按数组顺序逐级通知。启用后页面要求至少一组，不能与首次通知组重叠 |
| `upgrade_config.upgrade_interval` | int | 分钟。启用时显式传正整数。关闭时页面可传 0。内部校验器的默认 60 不保证写回原 JSON，执行逻辑缺值取 0 |

追加标签 `additional_tags[]` 的 `key: string` 和 `value: string` 必填，`display_key?: string`、`display_value?: string` 是展示文本，默认空串。编辑器支持 `key:value` 和 `key=value`，键值非空、分隔符只有一个、同一规则内键不能重复。普通标签提交 `key` 和 `value` 即可。后端拒绝尖括号、&、单双引号和反引号。

**R2 保留普通动作**　`actions` 只放 `notice` 和 `itsm`。已有 ITSM 若为停用，必须显式带 `is_enabled:false`，避免仅提交类型和 ID 时恢复默认启用状态。仅增加 AI 时保留原通知、升级组、间隔、级别与标签。`display_key`、`display_value` 为空串时省略。

<a id="config-v2"></a>
### 4.4 DispatchConfig【R2 双群与定向降噪】

以下路径相对 `rules[i].dispatch_config`。A2 和 A9 读取配置，A5-v2 和 A6-v2 提交同形对象。**规则开关、动作开关和历史裁决相互独立**。不要把调试的 `dispatch_result` 或详情快照的 `actions` 直接回填到表单。

| JSON 字段 | 类型 | 表单映射（相对 `dispatchConfig`） | R2 约束与含义 |
| --- | --- | --- | --- |
| `ai_analysis` | object 或 null | `aiAnalysis` | 关闭显式 AI 传 null。新开或重新配置时必须同时提供下面两类群 |
| `ai_analysis.alert_chat_ids` | string[] | `aiAnalysis.alertChatIds` | **新增**。告警分析结果的企微群 ID，至少一个非空字符串 |
| `ai_analysis.incident_chat_ids` | string[] | `aiAnalysis.incidentChatIds` | **新增**。故障分析结果的企微群 ID，至少一个非空字符串 |
| `ai_analysis.user_groups` | int[] | 历史值原样保留 | **兼容旧数据**。禁止与双群混传。规则顶层 `user_groups` 和通知升级组继续使用整数 ID |
| `noise` | boolean | `noise` | 显式配置内默认 false。为 true 时本行不能启用通知、ITSM 或 AI |
| `noise_scopes` | string[] | `noiseScopes` | **新增**。只在标噪时传。可选 `dispatch`、`ai` 或两项，禁止 `[]`。新建打开时默认双选 |
| `noise_remark` | string | `noiseRemark` | 标噪备注，可选，去首尾空白。显式提交配置时省略、传空串或关闭标噪均清空 |

双群分别去首尾空白、按首次出现顺序去重，两个类别独立保留。同一数组含空白项、数字，或任一数组缺失、为空都要拒绝。使用企微群原始字符串 ID，不能传群名、逗号拼接串、普通告警组 ID 或 C2 的「渠道 + 组 ID」。不自行设置固定长度，未解析名称时展示 ID。

| 本条规则的意图 | 顶层 `user_groups` / `actions` | 扩展配置与实际边界 |
| --- | --- | --- |
| 普通通知或 ITSM，可同时开 AI | 普通告警组非空，保留启用的普通动作 | 需要显式分析时填双群，不标噪 |
| 只开启 AI | 均可 `[]` | 传双群，`noise:false`。同一告警只分析一次，结果按类别投递 |
| 只停止告警分派 | 均可 `[]` | `noise:true`、`noise_scopes:["dispatch"]`。阻断分派通知、升级、恢复及分派触发的 ITSM。独立订阅、策略自带套餐和 AI 仍可生效 |
| 只停止自动分析 | 均可 `[]` | `noise:true`、`noise_scopes:["ai"]`。不影响普通通知。仅关显式 AI 仍可能走其他规则或 BKFara 默认策略 |
| 两个方向均参与拦截 | 均可 `[]` | `noise:true`、`noise_scopes:["dispatch","ai"]`。分方向比较优先级，可能只拦住一项 |
| 无 AI 且无标噪 | 仍需非空普通告警组 | 关闭标噪传 `noise:false`，去掉方向和备注，恢复用户实际选择的普通动作并重新校验 |

若要「停止分派且开启 AI」，须用两条能同时命中的规则，见[完整草稿](#draft-v2)。即使只勾选一个拦截方向，标噪仍与**同一行**的所有已启用动作互斥。

#### 省略、关闭与历史值迁移

| 传值或场景 | R2 行为 |
| --- | --- |
| 省略整个 `dispatch_config` | 同业务、同组、同 ID 保留原扩展配置。新增行默认关闭。其他普通字段没有这一保留保证 |
| `dispatch_config:{}` | 清除 AI 与标噪，仍需通过普通告警组校验 |
| `dispatch_config:null` | 非法。可传 null 的是内部 `ai_analysis` |
| 显式对象缺 `ai_analysis` 或值为 null | 关闭本条显式 AI。缺 `noise` 则关闭标噪。只改备注也须带上需要保留的开关和方向 |
| 历史 `ai_analysis:{}` 或仅含 `user_groups` | 空对象沿用顶层组。历史 `user_groups:[]` 表示开启分析但未指定结果接收组。展示「历史告警组配置」，原 ID 可原样保留，含原有空数组。复制、新增或重新配置必须补齐双群 |
| 旧标噪无方向，或编辑时省略方向 | 历史无方向按双向回显。新增标噪省略方向默认双向。已有单向仍开标噪时省略方向保留原方向 |

<a id="mapping"></a>
### 4.5 表单回填与提交映射

接口返回保留下划线键，表单使用驼峰键时按下表映射。只转换已知的结构字段。保留 `settings` 的其他键、条件的 `field` 和 `value`、字符串规则 ID、动作原因字典、接收人和渠道等动态键的原文。

| 读取位置 | 表单值 | 提交位置和注意事项 |
| --- | --- | --- |
| 组 `id` / `name` / `priority` | 目标组 ID、组名、优先级 | `assign_group_id` / `group_name` / `priority`。创建组时使用 `name` |
| 组 `settings.public_conditions` | 统一条件开关 | 合并回原 `settings`，将实际条件写到每一行 |
| 规则 `id` / `is_enabled` | `id` / `isEnabled` | 原 ID 保留，新增或复制省略 ID。保留 false |
| `user_groups` / `alert_severity` | `userGroups` / `alertSeverity` | 顶层普通告警组和等级调整，保留空数组与 0 |
| `actions[]` 中的 `notice` | `upgradeConfig.noticeIsEnabled`，另取动作内的升级配置 | 通知开关回到动作 `is_enabled`，升级开关回到 `upgrade_config.is_enabled`。无通知动作时勿自动补启用的通知 |
| `actions[]` 中的 `itsm` | 套餐 ID 与流程开关 | `action_id` 与 `is_enabled` 同时保留，禁用流程不能被回存为启用 |
| `conditions` / `additional_tags` | 条件数组 / `additionalTags` | 保留顺序和字符串类型，勿仅因候选项缺失清空原值 |
| `dispatch_config` | `dispatchConfig`，子字段见 [4.4](#config-v2) | 明确区分省略、空对象和内部 null。复制时独立复制双群和方向数组 |

首次打开、复制、撤销、批量修改、空行判断及离开前的变更检查均应覆盖双群、方向、备注和开关。只改备注或仅把 true 改成 false 也要标记已修改。规则加载出错时保留草稿并禁止提交，不能创建一个空白行冒充已加载的组。

<a id="draft-v2"></a>
### 4.6 调试和保存共用的整组草稿

以下组仅含一条原有纯 AI 规则和一条新增的「只停分派」规则。两个条件可命中同一告警。其他组仅参与后台调试，不写入本组。请求体直接使用该对象，外层不套 `draft`。A5-v2 在同层追加时间、样本数和排除项。A6-v2 只提交原始草稿。

```text
{
  "bk_biz_id": {{业务ID}},
  "assign_group_id": {{规则组ID}},
  "group_name": "{{原组名或新组名}}",
  "priority": {{组优先级}},
  "settings": {"public_conditions": false},
  "rules": [
    {
      "id": {{已有规则ID}},
      "is_enabled": true,
      "conditions": [{"field": "tags.team", "method": "eq", "value": ["{{团队标签值}}"]}],
      "user_groups": [],
      "actions": [],
      "dispatch_config": {
        "ai_analysis": {
          "alert_chat_ids": ["{{告警结果群ID}}", "{{新增告警结果群ID}}"],
          "incident_chat_ids": ["{{故障结果群ID}}"]
        },
        "noise": false
      },
      "alert_severity": 0,
      "additional_tags": []
    },
    {
      "is_enabled": true,
      "conditions": [{"field": "tags.env", "method": "eq", "value": ["{{环境标签值}}"]}],
      "user_groups": [],
      "actions": [],
      "dispatch_config": {
        "ai_analysis": null,
        "noise": true,
        "noise_scopes": ["dispatch"],
        "noise_remark": "{{标噪备注}}"
      },
      "alert_severity": 0,
      "additional_tags": []
    }
  ]
}
```

<a id="draft"></a>
### 4.7 原有普通通知、升级和流程增加 AI

下面是另一种场景的**单条规则**。在实际组的 `rules` 中按原 ID 合入修改，其他行完整保留。仅新增 AI 时，不能把上例纯 AI 的空 `user_groups` 和 `actions` 复制到有通知的行。未配置 ITSM 时省略对应动作。

```text
{
  "id": {{已有规则ID}},
  "is_enabled": true,
  "user_groups": [{{首次告警组ID}}],
  "conditions": [
    {"field": "alert.strategy_id", "method": "eq", "value": ["{{策略ID}}"], "condition": "and"},
    {"field": "{{维度键}}", "method": "include", "value": ["{{待匹配子串}}"], "condition": "and"}
  ],
  "actions": [
    {
      "action_type": "notice",
      "is_enabled": true,
      "upgrade_config": {
        "is_enabled": true,
        "user_groups": [{{下一级告警组ID}}],
        "upgrade_interval": {{升级间隔分钟}}
      }
    },
    {"action_type": "itsm", "action_id": {{流程套餐ID}}, "is_enabled": {{原流程开关}}}
  ],
  "dispatch_config": {
    "ai_analysis": {
      "alert_chat_ids": ["{{告警结果群ID}}"],
      "incident_chat_ids": ["{{故障结果群ID}}"]
    },
    "noise": false
  },
  "alert_severity": {{原等级调整值}},
  "additional_tags": {{原标签数组}}
}
```

<a id="debug"></a>
<a id="a5-v2"></a>
## 5. A5-v2 · 效果调试【新增】

**POST `/fta/assign/rule_operate/match_debug_v2/`** · 建议绑定 `assign.matchDebugV2`，基线尚未注册。只模拟，不写规则、不发通知、不调用 BKFara。

| 输入方式 | Body 与默认值 |
| --- | --- |
| 仅看已保存组 | 所有场景都必填 `bk_biz_id: int`。只传它即可预览已有组。不要附带一个无草稿的已有组 ID |
| 预览已有组 | 传 [A6-v2 完整草稿](#draft-v2)。`assign_group_id: int` 将该组临时**整体替换**，漏传 `rules` 等于空草稿，其他组照常参与 |
| 预览未建组 | `assign_group_id` 省略或 null，`rules` 为非空数组。草稿建议带 `group_name: string` 和 `priority: int`，分别默认为空串和 0。`settings` 不决定匹配 |
| 选时间与样本 | 与草稿同层传 `start_time?: int`、`end_time?: int`，Unix 秒。省略或 0 分别按当前时间减 `days` 天、当前时间计算。`days?: int` 默认 7，`max_alert_count?: int` 默认 1000，按告警创建时间倒序取样 |
| 模拟排除 | `exclude_groups?: int[]` 默认 `[]`，不要排除当前草稿组。仅影响本次预览 |

### 5.1 请求模板

第一种只看当前已保存的规则，第二种指定同组完整草稿及采样范围。第二种的 `rules` 替换成 [4.6](#draft-v2) 的规则数组。组信息同样取该草稿。修改时间时仅重新调试。

```text
{"bk_biz_id":{{业务ID}}}
```

```text
{
  "bk_biz_id": {{业务ID}},
  "assign_group_id": {{规则组ID}},
  "group_name": "{{规则组名}}",
  "priority": {{组优先级}},
  "settings": {{完整组设置}},
  "rules": {{完整草稿规则数组}},
  "start_time": {{开始秒}},
  "end_time": {{结束秒}},
  "max_alert_count": {{最大样本数}},
  "exclude_groups": []
}
```

**不要将模拟排除接到删组回调。** 当前抽屉 `excludeGroups` 非空时，`handleSave` 会调用 A7。普通预览中的 `exclude_groups` 不应导致任何写操作。

### 5.2 响应与计数

返回 `data: DebugGroup[]`。以下是按组展开的结构节选，实际规则还可包含第 4 节中的配置字段。新建组的 `group_id` 为 null，新增规则省略 `id`。

```text
[
  {
    "group_id": {{组ID或null}},
    "group_name": "{{组名}}",
    "priority": {{优先级}},
    "alerts_count": {{各规则生效次数之和}},
    "rules": [
      {
        "id": {{已有规则ID}},
        "is_changed": {{是否变化}},
        "conditions": {{条件数组}},
        "user_groups": {{首次告警组ID数组}},
        "is_enabled": {{是否启用}},
        "actions": {{动作数组}},
        "dispatch_config": {{分派扩展配置}},
        "alerts": {{生效告警数组}},
        "suppressed_alerts": {{被压制告警数组}}
      }
    ]
  }
]
```

| 路径 | 类型 | 含义 |
| --- | --- | --- |
| `group_id` | int 或 null | 预览组 ID，对应输入 `assign_group_id` |
| `group_name` / `priority` | string / int | 本次模拟使用的组名和优先级 |
| `alerts_count` | int | 组内各规则 `alerts.length` 之和，按命中次数累加。相同告警命中两条生效规则就计两次 |
| `rules` | object[] | 规则及匹配明细。复用第 4 节字段，已保存的规则还可能展开组信息 |
| `rules[].id?` | int | 已有规则 ID。新增草稿行没有 ID，应按本地行键和草稿顺序关联 |
| `rules[].is_changed?` | boolean | 当前草稿与原规则相比是否有变化，新增为 true。非编辑组可缺失，单独改组名或优先级不能据此判断 |
| `rules[].alerts` | DebugAlert[] | 生效、部分生效及按原逻辑命中的样本 |
| `rules[].suppressed_alerts` | DebugAlert[] | 条件命中但整条规则未生效，不计入 `alerts_count`。禁用、未匹配不属于压制 |

`alerts_count` 为 0 时仍要允许展开压制原因。两个样本数组都为空只说明本次样本无对应记录。统计受影响告警数时按字符串 `id` 去重。调试失败要展示错误并保留原草稿，不能显示零命中。

### 5.3 生效动作与压制原因

以下相对 `rules[].alerts[]` 或 `rules[].suppressed_alerts[]`。同一告警的不同命中行共享最终 `dispatch_result`，本条动作和方向可能不同。

| 样本字段 | 类型 | R2 解读 |
| --- | --- | --- |
| `id` | string | 告警 ID，点击跳转到告警中心。区别于规则、规则组的整数 ID |
| `alert_name` / `content` | string | 告警名、事件描述，缺少描述时可为空 |
| `origin_severity` / `severity` | int | 匹配前与重算后的严重级别 |
| `metrics` | object[] | `id: string` 为指标标识，`name?: string 或 null` 为翻译出的名称，展示时可回退到 ID |
| `assign_mode` | string[] | 样本当时的通知来源。有策略但未指定来源时按 `only_notice`，无策略按 `by_rule`。动态分组按当前数据展开 |
| `action_types` | string[] | 本条生效的 `notice`、`itsm`、`ai_analysis`、`noise`，仅变更属性时可为空 |
| `suppressed_actions` | object | 未生效动作 → 原因码。可与生效动作并存 |
| `noise_scopes` | string[] | 本条实际生效的拦截方向，可能少于规则配置 |
| `suppressed_noise_scopes` | object | 本条未生效的方向 → 原因码。只拦一项时仍可解释另一项 |
| `dispatch_result` | object | 整条告警的最终结果，字段与 [D1 的裁决](#result-v2)共用。新版即使双向拦截，`noise` 仍为 false |

以 [4.6 完整草稿](#draft-v2) 为例。假设本次只抽到一条告警，允许按规则分派，高组两行和低组通知均满足条件。按相同告警 ID 核对三个位置。

| 命中规则 | 样本所在数组 | `action_types` | 本行 `noise_scopes` | 对组计数的贡献 |
| --- | --- | --- | --- | --- |
| 高组原有 AI 行 | `alerts` | `["ai_analysis"]` | `[]` | 1 |
| 高组新增标噪行 | `alerts` | `["noise"]` | `["dispatch"]` | 1 |
| 低组普通通知行 | `suppressed_alerts` | `[]` | `[]` | 0 |

低组 `rules[].suppressed_alerts[]` 的关键字段如下。该行没有生效方向，最终结果却包含高组拦截的 `dispatch` 和合并后的两类群。

```text
{
  "id": "{{告警ID}}",
  "assign_mode": ["by_rule"],
  "action_types": [],
  "suppressed_actions": {"notice": "noise_won"},
  "noise_scopes": [],
  "suppressed_noise_scopes": {},
  "dispatch_result": {
    "noise": false,
    "noise_scopes": ["dispatch"],
    "ai_analysis": {
      "alert_chat_ids": ["{{告警结果群ID}}", "{{新增告警结果群ID}}"],
      "incident_chat_ids": ["{{故障结果群ID}}"]
    }
  }
}
```

### 5.4 两个方向分别比较优先级

通知和 ITSM 属于 `dispatch`，自动分析属于 `ai`。后台分别比较优先级，数值高者优先，同级非噪声动作优先。放行后各动作各取自身最高命中层，同层合并。AI 双群按类别去重，低优先级不补群。前端直接展示服务端结论，不重算优先级。

| 原因码 | 展示含义 |
| --- | --- |
| `higher_priority_same_type` | 更高优先级的同类动作已生效 |
| `higher_priority_ordinary` | 更高优先级的非噪声动作已放行该方向 |
| `ordinary_at_same_priority` | 同级非噪声动作优先 |
| `noise_won` | 更高优先级的噪声已拦截该方向 |
| `strategy_only_notice` | 策略仅使用默认通知，不参与分派方向裁决，AI 仍独立判断 |

例如同级通知和双向噪声命中，AI 规则优先级更低。噪声行仍在 `alerts`，下列节选说明只拦了 AI。低层 AI 行的 `suppressed_actions.ai_analysis` 为 `noise_won`。

```text
{
  "action_types": ["noise"],
  "suppressed_actions": {},
  "noise_scopes": ["ai"],
  "suppressed_noise_scopes": {"dispatch": "ordinary_at_same_priority"},
  "dispatch_result": {"noise": false, "noise_scopes": ["ai"], "ai_analysis": null}
}
```

<a id="save"></a>
<a id="a6-v2"></a>
## 6. A6-v2 · 整组保存与回读【新增】

**POST `/fta/assign/rule_operate/batch_update_v2/`** · 建议绑定 `assign.batchUpdateV2`，基线尚未注册。只写一个已存在的组。新组先 A3，拿到真实 ID 并确认版本。

| Body 字段 | 类型 | R2 写入约定 |
| --- | --- | --- |
| `bk_biz_id` | int | 必填，与组所属业务一致 |
| `assign_group_id` | int | 必填，不能传 null。调试可以临时建组，保存必须使用真实组 |
| `priority` | int | 必填，未改也要回传 |
| `group_name` | string | 可选，缺省保留原名。建组传 `name`，此处改名传 `group_name` |
| `settings` | object | 可选，省略写成 `{}`。以原组设置为基础合并修改，保留 `public_conditions` 等键 |
| `rules` | AssignRule[] | **页面必须显式传完整数组**，包括未改和停用行。后端缺省 `[]` 会删除整组原规则。用户确认清空后才可提交空数组 |

**请求体使用 [4.6 完整草稿](#draft-v2)**。调试通过后由用户确认。保存时去掉采样时间、数量和 `exclude_groups`。调试结果属于展示数据，不要把结果里的 `rules` 数组当作请求。

### 6.1 成功响应

| `data` 字段 | 类型 | 含义 |
| --- | --- | --- |
| `bk_biz_id` | int | 已保存业务 |
| `assign_group_id` | int | 已保存规则组 |
| `rules` | int[] | 保存后组内全部规则 ID，包含新旧规则，不保证与请求行顺序一一对应 |
| `aborted_rules` | int[] | 本次已移除的原规则 ID，非保存失败项 |

```text
{
  "bk_biz_id": {{业务ID}},
  "assign_group_id": {{规则组ID}},
  "rules": {{保存后规则ID数组}},
  "aborted_rules": {{本次移除ID数组}}
}
```

<a id="readback"></a>
### 6.2 提交前检查与保存后回读

1. A2 按组取完整列表。拒绝把失败、分页、搜索结果或选中行当作整组。按原 ID 合并改动，检查所有已有 ID 都属于当前业务和组且无重复。**原 ID 集合减去保留 ID 集合**必须恰好等于主动删除项，错误 ID 未必会触发后端报错。
2. `handleStartDebug` 生成完整草稿，`getRuleMatchDebug` 用 A5-v2 预览。用户确认后 `handleSave` 用 A6-v2 保存这份草稿，不能把 `alerts`、`is_changed`、`suppressed_alerts`、`dispatch_result` 等展示字段带回。
3. 校验返回的业务和组 ID。核对删除集合，不按返回顺序给新增行配 ID。
4. 按返回业务、组 ID 调 A2，再 [A8 单组](#a8)。用完整规则重建表格，核对 ID、双群、单向或双向、备注、普通动作和组设置后才更新本地基线。失败、超时或不一致时保留草稿并提示未确认，先回读再决定是否重试。
5. 跨组批改按 `assign_group_id` 分组取全、合并、逐组调试保存和核验。发现外部变更先重读合并。保留已成功组，只处理未确认组。当前抽屉只取 `ruleGroupsData[0]`，不能一次塞入多组。旧 CSV 缺失扩展字段，导入前需提示丢失风险。

```text
GET /fta/assign/rules/?bk_biz_id={{响应中的业务ID}}&assign_group_id={{响应中的规则组ID}}
GET /fta/assign/rule_groups/{{响应中的规则组ID}}/?bk_biz_id={{响应中的业务ID}}
```

| 回读位置 | 成功条件 | 失败时的处理 |
| --- | --- | --- |
| A2 的 `id` 集合 | 与保存响应的 `rules` 集合相等，已删 ID 不再出现 | 保留原草稿及提交结果，不按数组下标分配新行 ID |
| A2 的原有行 | 原 ID 未变，普通通知、流程开关、升级、级别和标签与预期一致 | 排查是否丢失 false、空数组或误删未选中的规则 |
| A2 的 AI 与降噪行 | 双群分别去重、拦截方向不扩大、备注保留或按用户意图清除 | 检查原始响应和表单映射，不能回退旧接口写入 |
| A8 的组属性 | 组名、优先级、原有设置和本次修改均符合预期 | 先确认其他编辑者的更改，再合并草稿 |
| 响应超时或回读失败 | 状态为「保存结果未确认」 | 先回读。直接重发含无 ID 新行的原请求可能重复创建或替换行 |

<a id="history"></a>
## 7. 告警详情、流转记录和普通通知任务

在告警详情「视图」的「维度分析」和「告警流转记录」之间增加「分派和通知」。进入详情复用 D1，按处理方式展开当时的规则及原因。查看流转记录走 D2，普通通知才用 D3 取执行明细。告警列表不逐行请求详情。

| 要回答的问题 | 数据来源 |
| --- | --- |
| 现在如何配置 | [A2](#a2) 或 [单条 GET](#a9) 的 `dispatch_config` |
| 这份草稿对历史样本会怎样 | [A5-v2](#a5-v2) 的 `rules[].alerts`、`suppressed_alerts` |
| 告警当时匹配了什么 | D1 的 `extra_info.dispatch_evaluation` 及 `extra_info.matched_rule_info.matched_rules` |
| 当时配置了哪些动作，最终哪些生效 | D1 的 `extra_info.matched_rule_info.rule_snaps` 保存历史配置，`extra_info.matched_rule_info.dispatch_result` 保存最终裁决 |
| 普通通知执行得怎样 | D2 的通知流水 → D3 的接收人、渠道与子任务状态。上述接口均不能证明 AI 结果已送达 |

<a id="d1"></a>
### D1 · 告警详情【R2 返回扩展】

**GET `/fta/alert/v2/alert/detail/`** · `alert_v2.alertDetail` · 已有接口。Query 必填 `bk_biz_id: int`、`id: string`。可选 `ownership_only: boolean` 默认 false，true 时仅返回归属，无法读取裁决。调用时传查询对象，不能只传裸 ID。

```text
GET /fta/alert/v2/alert/detail/?bk_biz_id={{业务ID}}&id={{告警ID}}
```

以下为 [4.6 草稿](#draft-v2) 保存后，另一条同条件新告警的 `data` 节选。`dispatch_evaluation` 和 `matched_rule_info` 在详情中是同级字段。对照 [5.3 调试结果](#debug)，新增标噪行已有服务端 ID，低组通知即使被压制也可从快照查看。快照的键使用规则 ID 的字符串形式。

```text
{
  "id": "{{新告警ID}}",
  "bk_biz_id": {{业务ID}},
  "extra_info": {
    "strategy": {"notice": {"options": {"assign_mode": ["by_rule"]}, "user_groups": {{策略组ID数组}}}},
    "dispatch_evaluation": {"status": "matched", "evaluated_at": {{匹配秒或null}}},
    "matched_rule_info": {
      "history_complete": true,
      "matched_rules": [
        {
          "rule_id": {{已有规则ID}},
          "group_id": {{规则组ID}},
          "group_name": "{{当时组名}}",
          "priority": {{当时优先级}},
          "action_types": ["ai_analysis"],
          "suppressed_actions": {}
        },
        {
          "rule_id": {{新增标噪规则ID}},
          "group_id": {{规则组ID}},
          "group_name": "{{当时组名}}",
          "priority": {{当时优先级}},
          "action_types": ["noise"],
          "suppressed_actions": {},
          "noise_scopes": ["dispatch"],
          "suppressed_noise_scopes": {}
        },
        {
          "rule_id": {{低组通知规则ID}},
          "group_id": {{低组ID}},
          "group_name": "{{低组名称}}",
          "priority": {{低组优先级}},
          "action_types": [],
          "suppressed_actions": {"notice": "noise_won"}
        }
      ],
      "rule_snaps": {
        "{{已有规则ID}}": {
          "conditions": [{"field": "tags.team", "method": "eq", "value": ["{{团队标签值}}"]}],
          "actions": [
            {
              "action_type": "ai_analysis",
              "is_enabled": true,
              "alert_chat_ids": ["{{告警结果群ID}}", "{{新增告警结果群ID}}"],
              "incident_chat_ids": ["{{故障结果群ID}}"]
            }
          ]
        },
        "{{新增标噪规则ID}}": {
          "conditions": [{"field": "tags.env", "method": "eq", "value": ["{{环境标签值}}"]}],
          "actions": [
            {"action_type": "noise", "is_enabled": true, "noise_scopes": ["dispatch"], "remark": "{{标噪备注}}"}
          ]
        },
        "{{低组通知规则ID}}": {
          "conditions": [{"field": "tags.team", "method": "eq", "value": ["{{团队标签值}}"]}],
          "user_groups": [{{普通告警组ID}}],
          "actions": [{"action_type": "notice", "is_enabled": true}]
        }
      },
      "dispatch_result": {
        "noise": false,
        "noise_scopes": ["dispatch"],
        "ai_analysis": {
          "alert_chat_ids": ["{{告警结果群ID}}", "{{新增告警结果群ID}}"],
          "incident_chat_ids": ["{{故障结果群ID}}"]
        }
      }
    }
  }
}
```

#### 匹配状态与时间

先读 `extra_info.dispatch_evaluation.status: string`。`evaluated_at: int 或 null` 为 Unix 秒，展示时标明时区。缺失时显示「匹配时间未知」，不代入告警产生时间、流水写入时间或请求时间。

| `status` | 解释与处理 |
| --- | --- |
| `matched` | 已命中。没有快照则单独提示「当时配置不可用」 |
| `unmatched` | 已执行匹配、未命中。继续核对当时的策略通知来源 |
| `failed` | 匹配失败，不能当作未命中 |
| `not_executed` | 未执行，例如屏蔽托管 |
| `unknown` 或字段缺失 | 结果未知。只展示实际留存的事实，不推断当时的优先级、时间或裁决 |

基线后端对缺少状态的旧数据，在 `matched_rule_info.rule_snaps` 或 `group_info` 非空时可补 `matched`，否则补 `unknown`。`shield_end_close` 优先补 `not_executed`，补出的时间为 null。前端沿用实际返回，不再次推断。

<a id="result-v2"></a>
#### 命中与最终裁决

以下路径相对 `extra_info.matched_rule_info`。历史记录可能缺少整个对象或子字段。调试样本也使用下表的 `dispatch_result` 结构。

| 路径 | 类型 | 读取方式 |
| --- | --- | --- |
| `history_complete` | boolean? | false 提示「部分规则历史不可用」，仍展示已记录的最终裁决 |
| `matched_rules[]` | object[] | `rule_id/group_id/priority` 为 int，`group_name` 为 string。历史组名和优先级**取该条命中**，不能用当前组或快照补算 |
| `matched_rules[].action_types` / `suppressed_actions` | string[] / object | 生效动作与被压制动作原因。仅旧属性变更时可显示「已命中，无生效动作」 |
| `matched_rules[].noise_scopes` / `suppressed_noise_scopes` | string[]? / object? | **R2** 本条实际拦截方向和未生效方向 → 原因。可能两项同时出现，[原因码同 A5-v2](#a5-v2) |
| `dispatch_result.noise` | boolean | 历史 true 表示旧全局阻断，沿用历史手工操作限制。**新版即使双向拦截仍为 false**，定向降噪本身不禁用手工操作 |
| `dispatch_result.noise_scopes` | string[]? | **R2** 整条告警实际拦截方向。已取得新版裁决时缺省表示无定向拦截，整个结果缺失表示信息不足 |
| `dispatch_result.ai_analysis` | object 或 null | 非空时按类别取合并去重的 `alert_chat_ids: string[]`、`incident_chat_ids: string[]`。兼容已有 `user_groups: int[]`，可能与双群并存于结果中 |
| `rule_snaps` | object | 字符串规则 ID → 当时配置。包含历史留存的被压制行 |
| `group_info` | object | 代表组的 `group_id: int`、`group_name: string`，不可用于枚举所有命中组 |
| `notice_appointees` / `follow_groups` | int[] | 分派的负责人告警组、关注组，尚不能证明人员收到通知 |
| `notice_upgrade_user_groups` | 数组 | 兼容的升级组字段，可能为空。核对当时升级设置看快照中的通知动作，实际执行看流水 |
| `itsm_actions` | object | 字符串套餐 ID → 告警组 ID 整数数组 |
| `severity` / `additional_tags` | int / object[] | 0 表示没有新的级别调整。最终告警级别读详情顶层 `severity`。标签项含 `key`、`value` |

**AI 为 null 时的判断顺序**　先确认存在有效裁决，再检查旧全局阻断与 `ai` 方向。未被拦截且 `ai_analysis` 为 null 时，检查 `matched_rule_info.additional_tags` 是否有 `key="is_ai_analyze"` 且 `value="true"`（字符串）。有则显示「历史 AI 标签，无双群快照」，否则显示「沿用 BKFara 默认策略」。有双群只表示分析规则已生效，不显示分析完成或发送成功。

#### 展开快照与对比当前配置

1. 从每条命中取 `rule_id`，按 `extra_info.matched_rule_info.rule_snaps[String(rule_id)]` 关联。条件优先读 `configured_conditions`，缺少时读 `conditions`。外层 `extra_info.rule_snaps` 可能只存生效规则，不能替代这里的历史快照。
2. 保留快照中的普通通知和 ITSM 动作。将历史扩展动作按下表转换到可比结构，再比较当前规则。忽略升级进度等运行时字段。
3. 用户展开对比时才按业务和规则 ID 请求 [`retrieveAssignRule`](#a9)，用返回的 **当前** `assign_group_id` 请求 [A8](#a8)。当前组名和优先级仅用于比较，不覆盖历史。区分变更、无权限、当前配置不可用与已删除。单次 404 也可能是归属不匹配，只有明确删除证据才标记已删除。

快照普通字段沿用[规则字典](#models)。`id` 为规则 ID，`assign_group_id` 为当时组 ID，`is_enabled` 为规则开关。条件保留 `field`、`method`、`value`、`condition`。`user_groups`、`user_type`、`alert_severity` 和 `additional_tags` 分别表示原接收组、角色、等级调整和追加标签。对比时区分字段缺失和显式空值。

| 快照 `actions[]` 类型 | 快照字段 | 当前配置对应路径 |
| --- | --- | --- |
| `ai_analysis` | 动作上的 `alert_chat_ids`、`incident_chat_ids` | `dispatch_config.ai_analysis.alert_chat_ids`、`dispatch_config.ai_analysis.incident_chat_ids` |
| `noise` | `noise_scopes`、`remark` | `dispatch_config.noise=true`、`dispatch_config.noise_scopes`、`dispatch_config.noise_remark` |
| `notice`、`itsm` | 普通动作开关、升级配置、套餐 ID | `actions[]`，首次组仍取规则顶层 `user_groups` |

#### 普通通知来源

读 `extra_info.strategy.notice.options.assign_mode: string[]` 和 `extra_info.strategy.notice.user_groups: int[]`。先检查历史 `noise=true`，再检查最终 `noise_scopes` 是否含 `dispatch`。已拦截时不展示默认组回退。未拦截时按下表解释。独立订阅仅在来源可确认时单列，不靠人员重合推断。

| 当时的来源 | 普通通知的解释 |
| --- | --- |
| 仅 `only_notice` | 策略自身告警组。显式 AI 仍独立评估 |
| 仅 `by_rule` | 只使用规则分派，无分派对象时不回退 |
| 同时包含两项 | 有规则通知则使用分派对象。未命中、仅命中纯 AI 时沿用策略组。仅命中旧空动作或仅命中 ITSM 时普通组为空 |
| 当时配置缺失 | 提示「当时通知配置不可用」。确实取到空对象列表才提示「无可用通知对象」 |

<a id="d2"></a>
### D2 · 告警流转记录【R2 调用调整】

**POST `/fta/alert/v2/alert/log/`** · `alert_v2.listAlertLog` · 基线已有标噪流水。当前页面默认传全部已知类型，但筛选项缺 `DISPATCH_NOISE`，会漏掉标噪。R2 在原白名单、过滤选项和展示映射中追加该值。下例仅筛分派相关记录，不替换页面的其他选项。

```text
{"bk_biz_id":{{业务ID}},"id":"{{告警ID}}","operate":["ACTION","DISPATCH_NOISE"],"limit":{{每页条数}}}
```

| Body | 类型 | 说明 |
| --- | --- | --- |
| `id` / `bk_biz_id` | string / int | 告警 ID 必填。沿用 D1 的业务上下文 |
| `operate` | string[] | 默认 `[]` 表示不限类型，显式传数组则按类型过滤 |
| `limit` / `offset` | int | 后端默认每页 10，当前页面用 20。首页可省略 offset，当前页面初始 0。下一页取末条 `offset`，按写入时间严格早于该秒查询。不可传页码或累计条数，同秒跨页时不能据此保证完整 |
| `begin_time` | int? | 告警开始时间，正整数 Unix 秒，供展示使用 |
| `trigger_condition` | object 或 null，可省略 | 算法用 `{type:"algorithm",check_window:正整数,count:正整数}`，无数据用 `{type:"no_data",continuous:正整数}`。明确无需文案传 null。与 `begin_time` 同传可省一次详情查询，取不到时可省略两项 |

返回 `data: object[]`，无 `total` 或 `results` 包装。每条含 `action_id: string 或 number`、`time: string`（流水写入时间）、`operate: string`、`operate_display: string`、`offset: int` 和 `contents: string[]`。`ACTION` 还可带 `action_plugin_type`、`router_info`、`url`。

| 记录条件 | 如何处理 |
| --- | --- |
| `operate="DISPATCH_NOISE"` | 仅保证通用字段。方向取 D1，不解析中文文案。`action_id` 可能只是日志 ID |
| `operate="ACTION"` 且 `action_plugin_type="assign"` | 首次非标噪分派可在记录同级带 `dispatch_evaluation.{status,evaluated_at,matched_rules,dispatch_result}`，旧记录和重试可能缺少。与 D1 的嵌套层级不同。`action_id` 可能是时间戳 |
| `operate="ACTION"` 且 `action_plugin_type="notice"` | 取有效 `action_id` 转为字符串，作为 D3 的 `parent_action_id` |

标噪流水的返回结构如下。`offset` 用于继续翻页。若需展示被阻断的方向，仍以 D1 的最终裁决为准。

```text
[
  {
    "action_id": "{{流水标识}}",
    "operate": "DISPATCH_NOISE",
    "operate_display": "{{操作显示名}}",
    "time": "{{流水写入时间}}",
    "offset": {{流水游标秒}},
    "contents": ["{{标噪说明}}"]
  }
]
```

<a id="d3"></a>
### D3 · 普通通知任务【R2 沿用】

**GET `/fta/alert/v2/action/detail/sub_actions/`** · `alert_v2.subActionDetail` · Query 必填 `bk_biz_id: int` 和 `parent_action_id: string`。只使用 D2 普通通知流水中的父任务 ID，不能用告警 ID、分派时间戳或标噪日志 ID。

上例中的低组普通通知已被拦截，无需为这条命中查 D3。联调通知明细时另选存在 `ACTION` 且 `action_plugin_type="notice"` 流水的告警。

```text
GET /fta/alert/v2/action/detail/sub_actions/?bk_biz_id={{业务ID}}&parent_action_id={{普通通知父任务ID}}
```

返回 `data[接收人][渠道]` 两层动态键，接收人键可能由多人用逗号连接。值含 `status: string`、子任务 `action_id`、`status_display: string` 及 `status_tips`（兼容字符串或数组），沿用服务端状态文案。`{}` 表示暂无可展示明细，不能判定成功。接口不提供 BKFara 告警群或故障群回执。

```text
{
  "{{接收人键}}": {
    "{{渠道键}}": {
      "status": "{{任务状态}}",
      "action_id": "{{子任务ID}}",
      "status_display": "{{状态文案}}",
      "status_tips": {{提示字符串或数组}}
    }
  }
}
```

<a id="evidence"></a>
<a id="r2-checks"></a>
## 8. 联调与排查

### 8.1 验收清单

以下是 R2 的预期行为，尚未在目标环境执行。

| 场景 | 预期与核对位置 |
| --- | --- |
| 一条告警同时命中 [R2 草稿](#draft-v2)两行和低优先级组的普通通知 | A5-v2 高组 `alerts_count=2`，低组为 0。低组通知仍在 `suppressed_alerts`，`suppressed_actions.notice=noise_won`。按告警 ID 去重只有 1 条，AI 生效，分派被拦。模拟不创建任务 |
| 保存并验证上例 | A6-v2 返回 ID 数组。回读确认原 ID、新行、告警群、故障群、单向勾选和备注。用同条件新告警在 D1 展开低组被压制原因，在 D2 查标噪。旧告警保持原快照 |
| 同级普通通知与双向噪声，另有低级 AI | 普通通知生效，最终只拦 `ai`。噪声行的 `suppressed_noise_scopes.dispatch=ordinary_at_same_priority`。新标噪不禁用手工操作 |
| 纯 AI、仅拦 AI、仅拦分派及同级多条 AI | 无普通组的纯 AI、纯噪声可调试保存。未拦方向独立工作。同层两类群分别去重，不补低层群。订阅与策略自带套餐不受定向降噪影响 |
| 只有默认通知，或同时选择两种来源 | 仅默认时策略通知照常、AI 独立评估。混合时对照 D1，未命中、仅旧空动作、仅 ITSM、仅 AI 的普通组依次为策略组、空、空、策略组 |
| 只填一类群、空白、数字、混用旧组或同条标噪加动作 | 阻止调试和提交，定位到行及字段。关闭最后一个动作重新检查普通告警组 |
| 复制历史规则、清空备注、局部编辑和跨组部分失败 | 原 ID 可保留旧 AI 结构，复制需双群。清空备注可回读确认。未改行和组设置不丢，已成功组不重复新增 |
| 无权限、缺版本、请求超时、快照不完整或无回执 | 区分错误、未命中与无配置。保留草稿，写入状态不明先回读，不降级写入。无回执不标成功 |
| 两入口同一业务 | 联合部署时监控与 BKFara 读取相同规则和权限，跨入口保存后回读一致。独立部署时隐藏监控分派入口 |

### 8.2 常见联调问题

| 现象 | 核对位置 |
| --- | --- |
| 规则少于预期 | A2 分页看 `_meta.count`，编辑组用单组过滤取全。列表滚动只追加本地渲染 |
| 用户只点了新建然后退出，组仍存在 | A3 创建时已入库。取消后续规则草稿不会撤销建组 |
| 双群或方向保存后消失 | 对照 A2 原始返回、表单回填、A5-v2 和 A6-v2 的两个请求体以及 A2 回读。两个 POST 中的规则字段应相同 |
| 仅 AI 也被要求选普通组 | 检查 `validateAlarmGroup`、`debugVerificatory` 两处校验，以及空 `actions` 是否被误填默认通知 |
| 只改开关或备注，保存按钮未启用 | 查看 `RuleData` 初始化、空行和变更比较，特别检查 false、空数组和 null。测试第一行撤销、复制和批量修改 |
| 调试与旧告警详情不同 | 调试使用历史样本、当前参与模拟的规则和动态分组。详情读取当时的裁决和快照 |
| 只看到告警分派，没有标噪记录 | D2 的 `operate` 非空时需包含 `DISPATCH_NOISE`。检查过滤项、图标和展示映射 |
| 无法获取普通通知执行状态 | D2 只选择 `ACTION` 且插件为 `notice` 的流水。D3 的键来自父任务 ID，不能用告警 ID、标噪 ID 或分派流水时间戳 |
| 候选项缺失 | 核对 B6、B9、B10 的页长，B11、B12 的时间窗及字段分批，B13 只读首个监控项。保留原 ID |
| 只改组名 | 列表使用 A4。配置页有规则草稿时用 A5-v2、A6-v2 保留整组 |

### 8.3 依据与验证范围

| 证据 | 已核对的内容 |
| --- | --- |
| 浏览器只读观察 | 列表、新建弹窗及取消、已有组配置页。核对 A1、A2、B1–B12 的请求方法和参数名，以及组、规则、条件、候选项等响应结构。观察到 C12 请求 |
| 源码分析 | 组操作、单条查询、B13–B14、侧栏与权限、告警详情及流水。两条新增 POST 的目标字段来自 R2 附件 |
| TAPD 正文与最新附件 | #140574793，《告警分派与AI分析-前端API入参与返回字段-20261214-R2.md》，附件 ID `1010158081548647629`。R2 第 2–3 节对应本文第 3–4 节，第 4–5 节对应本文第 5–6 节，第 6–7 节对应 D1–D3，第 8 节对应错误与验收清单 |
| R2 分派页差异 | 基线 `assign` 模块只有旧版调试和保存绑定。`RuleData` 未组装 `dispatch_config`，当前抽屉以 `alerts` 为主。需补能力判断、双群和方向回填、分方向结果与完整组回读 |
| R2 详情侧差异 | 三个 `alert_v2` 绑定已存在。基线后端已有历史状态、快照和标噪流水。`fetchAlarmDetail` 捕获异常后返回 null，需保留错误种类。详情类型与渲染需补历史字段，流水默认筛选需加入 `DISPATCH_NOISE` |
| 已有测试用例阅读 | 组名和优先级、规则校验、批量更新、扩展动作保留、优先级和噪声压制。未执行这些测试 |
| 未做的操作 | 未在线上提交新增、修改、删除、调试或排班预览。未实测 R2 能力版本、两个 v2 POST、D1–D3 或实际投递。未保存抓包、业务数据或截图 |

### 8.4 前端与服务端源码定位

| 主题 | 阅读入口 |
| --- | --- |
| 页面操作 | [列表](../src/monitor-pc/pages/alarm-dispatch/alarm-dispatch.tsx) · [编辑器](../src/monitor-pc/pages/alarm-dispatch/alarm-dispatch-config.tsx) · [调试侧栏](../src/monitor-pc/pages/alarm-dispatch/components/debugging-result.tsx) |
| 字段组装 | [RuleData.getSubmitParams](../src/monitor-pc/pages/alarm-dispatch/typing/index.ts) · [allKVOptions 和策略维度](../src/monitor-pc/pages/alarm-dispatch/typing/condition.ts) · [条件选择器](../src/monitor-pc/pages/alarm-dispatch/components/common-condition-new.tsx) |
| 请求注册 | [分派操作](../src/monitor-api/modules/assign.js) · [模型接口](../src/monitor-api/modules/model.js) · [其他模块](../src/monitor-api/modules/) |
| 告警详情与通知 | [alert_v2 接口](../src/monitor-api/modules/alert_v2.js) · [详情请求](../src/trace/pages/alarm-center/services/alarm-detail.ts) · [详情类型](../src/trace/pages/alarm-center/typings/detail.ts) · [流水筛选](../src/trace/pages/alarm-center/common-detail/components/alarm-view/alarm-records.tsx) · [通知明细](../src/trace/pages/alarm-center/common-detail/components/alarm-view/components/notice-status-dialog.tsx) |
| 历史与流水来源 | [v2 视图](../../packages/fta_web/alert_v2/views.py) · [详情、流水、普通通知子任务](../../packages/fta_web/alert/resources.py) · [流水处理器](../../packages/fta_web/alert/handlers/alert_log.py) · [匹配状态写入](../../alarm_backends/service/alert/enricher/rule_assign.py) |
| Web 路由与权限 | [路由](../../packages/fta_web/assign/urls.py) · [视图与分页切换](../../packages/fta_web/assign/views.py) · [分页默认值](../../packages/monitor_api/pagination.py) |
| 存储和校验 | [模型](../../bkmonitor/models/fta/assign.py) · [分派序列化器和整组保存](../../bkmonitor/action/serializers/assign.py) · [批量更新、调试和字典资源](../../packages/fta_web/assign/resources.py) |
| 匹配逻辑 | [优先级与动作](../../bkmonitor/action/alert_assign.py) · [条件运算符](../../bkmonitor/utils/range/conditions.py) · [字段取值](../../bkmonitor/utils/range/fields.py) · [条件键与动作常量](../../constants/action.py) |
| 告警和策略候选 | [告警聚合](../../packages/fta_web/alert/resources.py) · [告警检索](../../packages/fta_web/alert/handlers/alert.py) · [事件插件](../../packages/fta_web/event_plugin/resources.py) · [策略与指标](../../packages/monitor_web/strategies/resources/v2.py) · [变量值](../../packages/monitor_web/grafana/resources/time_series.py) |
| CMDB 与人员候选 | [属性过滤](../../api/cmdb/default.py) · [动态分组](../../bkm_ipchooser/handlers/dynamic_group_handler.py) · [人员搜索](../../packages/monitor_web/commons/user/views.py) · [告警组和轮值规则](../../bkmonitor/action/serializers/strategy.py) |
| 套餐与通知 | [套餐列表和详情](../../packages/fta_web/action/views.py) · [动作与通知结构](../../bkmonitor/action/serializers/action.py) · [通知方式](../../packages/monitor_web/notice_group/resources/front.py) |
| 侧栏与权限 | [告警组](../src/monitor-pc/pages/alarm-group/alarm-group-detail/alarm-group-detail.tsx) · [排班](../../packages/monitor_web/user_group/resources.py) · [套餐](../src/fta-solutions/pages/setting/set-meal-detail/set-meal-detail.tsx) · [插件](../../packages/fta_web/action/resources/frontend_resources.py) · [权限判断](../../packages/monitor_web/iam/resources.py) · [空间目录](../src/monitor-common/utils/space-directory.ts) · [显示名](../src/monitor-pc/common/user-display-name.ts) |
| 行为用例 | [分派规则](../../tests/web/fta_actions/test_assign_rule.py) · [扩展配置](../../tests/web/fta_actions/test_assign_dispatch_config.py) · [优先级](../../alarm_backends/tests/service/fta_action/test_dispatch_priority.py) · [噪声](../../alarm_backends/tests/service/fta_action/test_dispatch_noise.py) |

<a id="options"></a>
## 9. 条件、告警组和套餐候选接口

B1–B12 在列表或编辑页初始化时已观察。B13、B14 按策略条件触发，依据源码。除特别注明外均带 `bk_biz_id: int`，下表及小节只补充其他参数。跨模块响应列出页面使用和解释这些值所需的字段，其他模块的扩展字段以各自接口为准。

| 编号 | 触发点 | 方法和站点路径 | 前端模块和函数 |
| --- | --- | --- | --- |
| B1 | 告警组、通知升级组、刷新 | GET `/rest/v2/user_groups/` | `model.listUserGroup` |
| B2 | 流程套餐候选 | GET `/fta/action/config/` | `model.listActionConfig` |
| B3 | 可选条件字段 | GET `/fta/assign/rule_operate/get_assign_condition_keys/` | `assign.getAssignConditionKeys` |
| B4 | 集群、模块、主机二级属性 | GET `/fta/assign/cmdb/search_object_attribute/` | `assign.searchObjectAttribute` |
| B5 | 动态分组候选 | POST `/rest/v2/commons/ip_chooser_dynamic_group/groups/` | `model.groupsIpChooserDynamicGroup` |
| B6 | 第三方告警源 | GET `/fta/plugin/event/` | `event_plugin.listEventPlugin` |
| B7 | 监控对象 | GET `/rest/v2/strategies/get_scenario_list/` | `strategies.getScenarioList` |
| B8 | 策略候选和手动刷新 | GET `/rest/v2/strategies/plain_strategy_list/` | `strategies.plainStrategyList` |
| B9 | 指标候选 | POST `/rest/v2/strategies/v2/get_metric_list/` | `strategies.getMetricListV2` |
| B10 | 通知人员初始值和远程搜索 | GET `/rest/v2/commons/user/list_users/` | `model.listUsersUser` |
| B11 | 告警维度键 | POST `/fta/alert/alert/tags/` | `alert.listAlertTags` |
| B12 | 告警名、IP、云区域、策略标签和维度值 | POST `/fta/alert/alert/top_n/` | `alert.alertTopN` |
| B13 | 回显或选择策略后读取聚合维度 | GET `/rest/v2/strategies/v2/get_strategy/` | `strategies.getStrategyV2` |
| B14 | 按聚合维度取值 | POST `/query-api/rest/v2/grafana/get_variable_value/` | `grafana.getVariableValue` |

### 9.1 B1、B2 · 告警组和处理套餐

两个 GET 均无其他页面必传参数，返回数组，不分页。B1 和 B2 均可按 `name` 精确查找或按 `name__icontains` 模糊查找。B2 还支持 `plugin_id: int` 和 `plugin_id__in: string`（逗号分隔）过滤插件，排除内置通知套餐。页面在本地过滤流程类型。

| 来源 | 响应字段及类型 | 页面使用方式 |
| --- | --- | --- |
| B1 告警组 | `id: int`、`name: string`、`bk_biz_id: int` | 本业务及可见公共组。`id` 写入 `user_groups[]` 或 `upgrade_config.user_groups[]` |
| B1 成员 | `users: {id: string, type: string, display_name: string}[]` | 非轮值取首个非空安排，轮值取第一条有成员的有效轮值规则中的去重成员。完整排班用 C5，按人员匹配用 B10 |
| B1 排班 | `need_duty: boolean`、`duty_rules: int[]`、`channels: string[]`、`timezone: string` | 是否轮值、轮值规则、渠道及排班时区 |
| B1 关联信息 | `strategy_count: int`、`rules_count: int`、`edit_allowed/delete_allowed: boolean`、`config_source: string` | 关联策略及规则数、允许编辑/删除、配置来源（UI 或 YAML） |
| B2 套餐 | `id: int`、`name: string`、`bk_biz_id: int`、`desc: string`、`is_enabled: boolean` | 写入 `actions[].action_id` 的是套餐 `id`，由该 ID 进入 C6 |
| B2 插件 | `plugin_id: int`、`plugin_name: string`、`plugin_type: string 或 null` | `plugin_id` 用于 C7–C9。列表筛选 `itsm`，配置页筛选 `itsm` 和 `itsmv4`，提交动作类型统一为 `itsm` |
| B2 统计 | `strategy_count/execute_count: int`、`edit_allowed/delete_allowed: boolean` | 关联策略数、近 7 天执行次数及操作可用性。`with_advance_fields=no` 时跳过统计，页面默认获取 |

例如，选择 B1 的两个接收组和 B2 的一个套餐，字段映射为 `user_groups = [告警组甲.id, 告警组乙.id]` 和 `actions[].action_id = 套餐.id`。B1 需要告警组查看权限，B2 需要策略查看权限。若候选查询失败，应保留原 ID 并核查权限，避免把暂时无法显示名称误判为已删除。

### 9.2 B3 · 条件字段到实际值的映射

无额外 Query。`data: {key: string, display_key: string}[]`。`key` 是计算键或分类入口，`display_key` 是界面文案。后端常量定义 14 项，前端过滤裸 `tags` 项并补入 `dynamic_group`。

| 选择器字段 | 含义 | `conditions[].field` 与 `value[]` 如何填写 |
| --- | --- | --- |
| `alert.event_source` | 告警源 | 原键。传 B6 的 `plugin_id` 或监控策略内置标识 `bkmonitor` |
| `alert.scenario` | 监控对象 | 原键。传 B7 二级对象的 `id` |
| `alert.strategy_id` | 策略 | 原键。传 B8 的 `id` 转成的字符串 |
| `alert.name` | 告警名称 | 原键。取 B12 的 `alert_name` 桶值 |
| `alert.metric` | 指标 | 原键。取 B9 的 `metric_id`，与事件指标列表匹配 |
| `labels` | 策略标签 | 原键。取 B12 的 `labels` 桶值。匹配器也提供 `alert.labels` |
| `is_empty_users` | 通知人员为空 | 原键。值为字符串 `"true"` 或 `"false"` |
| `notice_users` | 通知人员 | 原键。使用 B10 的 `username`。预览时与告警的 `assignee` 比较 |
| `dimensions` | 维度分类 | 选择 B11 的完整 `id`、B13 的维度名或输入自定义维度键，`field` 直接用该键，不拼 `dimensions.` |
| `ip` | 告警 IP | 原键。取 B12 的 `ip` 桶值 |
| `bk_cloud_id` | 云区域 | 原键。取 B12 的云区域 ID 并转成字符串 |
| `set` | 集群属性分类 | `set.<bk_property_id>`，值取 B4 的选项 ID 或实际属性值 |
| `module` | 模块属性分类 | `module.<bk_property_id>`，取值同上 |
| `host` | 主机属性分类 | `host.<bk_property_id>`，取值同上 |
| `dynamic_group` | 动态分组，前端补充 | 原键。传 B5 的动态分组 ID 列表，选择器只允许 `eq` |

普通告警维度可按裸键匹配，事件标签使用 `tags.<键>`。服务端先构造告警固有字段，再依次叠加去掉 `tags.` 前缀的告警维度、原始告警维度、带 `tags.` 前缀的事件标签和 CMDB 属性。同名键以后写入的值为准。

### 9.3 B4、B5 · CMDB 属性与动态分组

**B4** 必填 Query `bk_obj_id: string`，页面对 `set`、`module`、`host` 各请求一次。`data` 为属性数组。

| 字段 | 类型 | 用途 |
| --- | --- | --- |
| `bk_obj_id` / `bk_property_id` | string | 模型标识和属性标识，拼成匹配字段。数值型 `id` 是属性记录主键 |
| `bk_property_name` / `bk_property_type` | string | 属性显示名及属性类型 |
| `option` | string、对象或数组等 | 数组项为字符串时用自身作为 ID 和名称，为对象时取 `id` 和 `name`。非数组不生成下拉项 |
| `ismultiple` / `isrequired` | boolean | CMDB 属性是否多选、是否必填，不能据此判断分派条件是否必选 |

```text
GET /fta/assign/cmdb/search_object_attribute/?bk_biz_id={{业务ID}}&bk_obj_id=host
```

此入口默认剔除业务自定义属性，主机属性还受缓存字段范围限制。同一主机可属于多个集群或模块，属性可以有多个实际值。调试优先按事件主机 ID 查找主机，再尝试 IP 和云区域组合。无法定位主机时没有对应拓扑属性。

**B5** Body 示例模板如下。

```text
{"bk_biz_id": {{业务ID}}, "scope_list": [{"scope_type": "biz", "scope_id": {{业务ID}}}]}
```

`scope_list` 使用非空对象数组，服务端只取首个范围。`scope_type: string` 取 `biz`，`scope_id` 为业务 ID，序列化器按数字字符串解析。可选 `dynamic_group_list: {id: string}[]` 默认 `[]`。仅返回主机动态分组，`data[]` 含 `id/name: string`、`bk_obj_id/bk_obj_name: string`、`last_time: string`、`meta: object`。提交分组 `id`，匹配时动态查询各分组主机并集并按 `bk_host_id` 比较。并集为空时 `eq` 不命中。

### 9.4 B6–B10 · 来源、策略和人员候选

| API | 页面请求与默认值 | 响应 `data` 及使用方式 |
| --- | --- | --- |
| B6 告警源 | 不传额外条件。可选 `page: int=1`、`page_size: int=10`、`search_key: string`，`plugin_type/status/scenario` 支持逗号分隔过滤 | `list[]` 取 `plugin_id: string`、`plugin_display_name: string`。`count` 是按场景、状态等分类的对象。页面使用默认首批并额外加入监控策略 |
| B7 监控对象 | 不传额外条件 | `{id: string, name: string, index: int, children: object[]}[]`。展开一级节点，取 `children[].id/name` |
| B8 策略 | 需要业务 ID，无额外过滤 | 数组每项含 `id: int`、`name/scenario: string`、`is_enabled: boolean`、`first_label/second_label` 及对应 `_name: string`。含停用策略，前端以字符串 ID 建索引 |
| B9 指标 | Body 见下。`conditions: object[]`、`tag: string` 为过滤项，`page/page_size: int` 可选。页面取第一页 1000 条 | `count: int`、`metric_list: object[]`、`tag_list/data_source_list/scenario_list: array`。指标项用 `metric_id/name: string`，另有 `id: int`、`result_table_id/metric_field: string` |
| B10 人员 | Query `app_code=bk-magicbox`、`page=1`、`page_size=20`、`fuzzy_lookups: string` 初始为空，输入后防抖 300 毫秒再查 | `{count: int, results: {username: string, display_name: string, logo?: string}[]}`。显示名称，存储账号标识 |

B10 的 `page`、`page_size` 是正整数，`fuzzy_lookups` 是字符串。若指定 `lookup_field`，只支持 `username` 和 `display_name`。关键字须做 URL 编码。

```text
GET /rest/v2/commons/user/list_users/?app_code=bk-magicbox&page=1&page_size=20&fuzzy_lookups={{搜索词}}&bk_biz_id={{业务ID}}
```

B9 请求采用策略模块的指标接口。条件中的 `value` 在此处是查询字符串。

```text
{
  "bk_biz_id": {{业务ID}},
  "conditions": [{"key": "query", "value": ""}],
  "page": 1,
  "page_size": 1000,
  "tag": ""
}
```

### 9.5 B11、B12 · 告警标签与 Top N

两者使用 `alert` 模块，路径不带 `/alert/v2/`。共用下面的查询条件。B11 传完整模板，B12 额外传 `fields`、`size`。

```text
{
  "bk_biz_id": {{业务ID}},
  "bk_biz_ids": [{{业务ID}}],
  "start_time": {{七天前秒}},
  "end_time": {{当前秒}},
  "status": [],
  "conditions": [],
  "query_string": ""
}
```

| Body 字段 | 类型 | 说明 |
| --- | --- | --- |
| `start_time` / `end_time` | int | 必填，Unix 秒，页面取近 7 天 |
| `bk_biz_ids` / `space_uids` | int[] / string[] | 可选，默认 null。页面传当前业务数组，空间 UID 可转换成业务并合并去重 |
| `status` / `query_string` | string[] / string | 状态过滤和检索串，页面不限制 |
| `conditions` | object[] | 默认 `[]`。告警检索使用 `key: string`、`value: array`、`method?: string`、`condition?: string`，不要直接套用分派的 `field` |
| `fields` | string[] | B12 专用，默认 `[]`，每次最多 20 个 `tags.` 类字段 |
| `size` / `need_time_partition` | int / boolean | B12 每个字段返回的桶数默认 10，按时间分片默认 true |

- **B11** 返回 `{id: string, name: string, count: int}[]`。`id` 为 `tags.<键>`，`name` 为标签名，`count` 为聚合频次。作为维度键候选，并将各 `id` 每 20 个一批交给 B12。
- **B12** 分别查询 `["alert_name","ip","bk_cloud_id"]`、`["labels"]` 和各批维度键。返回 `doc_count: int` 和 `fields[]`。每项 `field: string` 为聚合字段，`is_char: boolean` 指示字符处理，`bucket_count: int` 为桶总数，`buckets[]` 含 `id/name: string 或 number`、`count: int`。按频次降序截取。`is_char=true` 时页面去除 ID 首尾双引号。
- 候选受时间窗、权限、分页及 Top N 限制。某个值没有出现在候选中，仍可能是有效的匹配值。

<a id="b13"></a>
### 9.6 B13、B14 · 按策略补充维度值

**B13** Query 必填 `bk_biz_id: int`、`id: int`（策略 ID）。配置页回显和变更 `alert.strategy_id` 后按 ID 去重，取 `data.items[0].query_configs[]`。每个查询配置读取 `agg_dimension: string[]`，同一策略下相同维度只查一次。无策略详情或无聚合维度就不继续查询。

**B14** Body 必填 `bk_biz_id: int`、`type: string` 和 `params: object`。`scenario?: string` 默认 `os`。每个维度发一次请求。

```text
{
  "bk_biz_id": {{业务ID}},
  "type": "dimension",
  "params": {
    "data_source_label": "{{数据源标识}}",
    "data_type_label": "{{数据类型标识}}",
    "field": "{{聚合维度键}}",
    "metric_field": "{{指标字段}}",
    "result_table_id": "{{结果表标识}}",
    "where": []
  }
}
```

参数来自 B13 的查询配置。`metric_field` 优先取同名字段，其次取 `metric_id` 按点拆分的末段，最后回退空串。`where: array` 为额外过滤条件。后端处理维度键的 `tags.` 前缀。此查询模式下 `prometheus` 数据源、维度与指标字段相同等情形可返回空数组。

`data: {label: string, value: string}[]` 为常见返回结构，具体数据源也可能提供数值。页面用 `label` 展示、`value` 作为选项 ID，缓存到策略和维度对应的候选集合。请求失败时当前维度候选回退为空。

<a id="related"></a>
## 10. 详情侧栏、空间和权限接口

以下是留在分派页面内即可触发的依赖。C1–C10 默认带当前 `bk_biz_id: int`，C11–C13 的作用域单独说明。除 C12 在页面初始化期间观察到请求外，本节根据调用方和服务端源码整理。未进入告警组管理、套餐管理或告警中心执行其他操作。

| 编号 | 方法和站点路径 | 前端模块和函数 |
| --- | --- | --- |
| C1 | GET `/rest/v2/notice_group/get_notice_way/` | `notice_group.getNoticeWay` |
| C2 | GET `/rest/v2/bkchat_group/get_bkchat_group/` | `user_groups.getBkchatGroup` |
| C3 | GET `/rest/v2/user_groups/{pk}/` | `model.retrieveUserGroup` |
| C4 | GET `/rest/v2/duty_rules/` | `model.listDutyRule` |
| C5 | POST `/rest/v2/duty_plan/preview_user_group_plan/` | `user_groups.previewUserGroupPlan` |
| C6 | GET `/fta/action/config/{pk}/` | `model.retrieveActionConfig` |
| C7 | GET `/fta/action/plugins/get_plugins/` | `action.getPlugins` |
| C8 | GET `/fta/action/plugins/get_plugin_templates/` | `action.getPluginTemplates` |
| C9 | GET `/fta/action/plugins/get_template_detail/` | `action.getTemplateDetail` |
| C10 | POST `/rest/v2/strategies/v2/get_strategy_list/` | `strategies.getStrategyListV2` |
| C11 | GET `/rest/v2/commons/list_spaces/` | `commons.listSpaces` |
| C12 | POST `/rest/v2/iam/check_allowed_by_action_ids/` | `iam.checkAllowedByActionIds` |
| C13 | POST `/rest/v2/iam/get_authority_detail/` | `iam.getAuthorityDetail` |

### 10.1 C1–C5 · 告警组详情和排班

点击告警组名称后先取通知字典，再取详情。C3–C5 依赖告警组查看权限和非零请求业务。轮值未开启时无须查询排班。

| API | 请求和触发条件 | 响应 `data` 与用途 |
| --- | --- | --- |
| C1 通知方式 | 告警组侧栏已有非空字典时复用，套餐侧栏也调用。`show_all?: boolean=false` 默认只列启用的方式 | `{type: string, label: string, channel: string, icon?: string, name?: string}[]`。分别为方式标识、名称、渠道、图标和提示名称 |
| C2 群列表 | C1 含 `channel=bkchat` 时调用，传业务 ID | `{id: string, name: string}[]`。标识由通知方式、竖线和原 ID 拼成，名称含群名及触发器名。此复合 ID 不能填入 R2 的两类 AI 群数组 |
| C3 告警组详情 | Path `pk: int` 为 B1 的告警组 ID | 单个告警组对象，见下表。轮值时按 `duty_rules` 加载 C4、C5 |
| C4 轮值规则 | `need_duty=true` 时全量查询，无显式过滤，不分页 | `{id: int, name: string, category: string, ...}[]`。按 C3 的规则 ID 顺序关联，`regular` 常规、`handoff` 交替 |
| C5 排班预览 | `need_duty=true` 时请求，切换日期重复调用。轮值规则非空由后端校验 | 按轮值规则返回计划数组，详见下文 |

**C3 字段**

| 路径 | 类型和含义 |
| --- | --- |
| `id`、`bk_biz_id`、`name`、`desc` | 告警组和所属业务 ID 为 int，名称与描述为 string |
| `create_user/update_user`、`create_time/update_time` | 创建及更新人员和时间，均为字符串 |
| `edit_allowed`、`need_duty` | boolean，能否编辑、是否轮值 |
| `channels`、`mention_list` | 渠道 string[]（如 `user`、`wxwork-bot`、`bkchat`），以及群内提醒的成员数组 |
| `duty_arranges[].users` | 非轮值的人员安排。成员含 `id: string`、`type: user 或 group`、`display_name: string`、`logo?: string` |
| `duty_rules`、`duty_plans` | 轮值规则 ID 数组及已有排班对象数组。计划含 `users` 和 `work_times` |
| `alert_notice[]`、`action_notice[]` | 各项都有 `time_range: string`（起止用 `--` 分隔）和 `notify_config: object[]` |
| `notify_config[]` | 告警通知按 `level: int` 区分致命、预警、提醒。处理通知按 `phase: int` 区分 1 失败、2 成功、3 开始。`notice_ways[]` 包含 `name: string` 和 `receivers: string[]` |
| `duty_notice.hit_first_duty` | boolean，是否命中第一班，默认 true |
| `duty_notice.plan_notice?` | 排班通知。开关 `enabled: boolean`、周期 `type: string`、日期 `date?: int`、发送时刻 `time: string`、预览天数 `days: int`、群列表 `chat_ids: string[]` |
| `duty_notice.personal_notice?` | 个人通知。开关 `enabled: boolean`、提前小时数 `hours_ago: int` 及指定的轮值规则 `duty_rules: int[]` |

**C5 请求及结果**

```text
{
  "bk_biz_id": {{业务ID}},
  "source_type": "DB",
  "id": {{告警组ID}},
  "days": 7,
  "begin_time": "{{日期}} 00:00:00"
}
```

- 页面明确指定 `source_type: string="DB"` 并传 `id: int`。后端另支持默认 `API` 模式，需要 `config.duty_rules`。轮值规则不能为空，须属于本业务或公共范围。
- `days?: int` 后端默认 30，页面传 7。`timezone?: string` 默认 `Asia/Shanghai`。`begin_time?: string` 首次传日期零点。当前侧栏切换周期的事件回调未透传开始时间，省略时后端按当前时间计算。
- `data[]` 含 `rule_id: int` 和 `duty_plans: object[]`。每段计划含 `id?: int`、`users: object[]`、`user_index: int`、`order?: int`、`work_times: {start_time: string, end_time: string}[]`，用于标注轮值人、顺序和排班区间。

### 10.2 C6–C10 · 流程套餐详情

点击已配置的 ITSM 流程时，先取 C6，再加载 C7、C1，按套餐类型、模板和策略数决定后续请求。套餐与插件查询依赖策略查看权限。

| API | 参数和触发条件 | 响应 `data` 与用途 |
| --- | --- | --- |
| C6 套餐详情 | Path `pk: int` 等于 `actions[].action_id` | `id/bk_biz_id/plugin_id/strategy_count: int`，`name/desc/plugin_name/plugin_type: string`，`is_enabled/edit_allowed: boolean`，创建与更新人及时间。公共套餐业务 ID 为 0，不展示编辑入口 |
| C7 处理插件 | 无额外 Query | `{name: string, children: object[]}[]`。子项含 `id: int`、`name/plugin_type/description/plugin_source: string`、`has_child: boolean`。展开后按 C6 的 `plugin_id` 关联 |
| C8 插件模板 | 非 `webhook`、非 `notice` 时传 `plugin_id: int` | `name: string` 为模板标签，`templates[]` 含 `id: string 或 int`、`name: string`、`url?: string`，按字符串形式比对模板 ID |
| C9 模板详情 | 满足 C8 且有模板时再传 `plugin_id: int`、`template_id: string` | `name: string` 为表单名，`params[]` 里用 `key: string` 匹配模板值，`formItemProps.label: string` 用于显示字段名 |
| C10 关联策略 | 关联数大于已加载条数且未到末页时请求 | `total: int` 总数、`strategy_config_list: object[]`，取 `id: int` 和 `name: string`。侧栏展开滚动时继续分页 |

C6 的 `execute_config.template_id: string` 标识流程模板，`template_detail: object` 以字段键保存动态表单值，`timeout: int` 单位秒，侧栏换算为分钟。B2 列表的 `plugin_type` 取插件键，C6 详情取插件类型，筛选和展示分别以各自接口为准。

C10 的 `conditions[].value` 为套餐 ID 数组。`page: int` 从 1 开始，`page_size: int` 为 10，`with_user_group: boolean` 表示补充告警组。页面传 `order_by`，当前后端按更新时间倒序处理，避免依赖此参数自定义排序。

```text
{
  "bk_biz_id": {{业务ID}},
  "page": 1,
  "page_size": 10,
  "conditions": [{"key": "action_id", "value": [{{套餐ID}}]}],
  "with_user_group": true,
  "order_by": "-update_time"
}
```

### 10.3 C11–C13 · 归属空间与权限

| API | 参数和触发条件 | 响应 `data` 与用途 |
| --- | --- | --- |
| C11 空间查询 | 侧栏归属业务非零、缓存中缺失且启用分页目录。`needBiz=false` 为前端配置，Query 用 `mode=page`、`bk_biz_ids: string`（逗号分隔）、`page_size: int`（此处通常 1，范围 1–100）、`cursor?: string` | `items[]` 按 `bk_biz_id: int` 取 `space_name: string`，`next_cursor: string 或 null`、`partial?: boolean` 指示后续分页和部分结果。兼容旧目录数组 |
| C12 权限判断 | 页面初始化按权限缓存补查，超级用户或临时分享场景可跳过。Body `action_ids: string[]` 非空，常见为 `manage_rule_v2`、`manage_notify_team_v2` 的待查询子集 | `{action_id: string, is_allowed: boolean}[]`，按动作 ID 控制页面入口 |
| C13 权限详情 | 套餐允许编辑但当前账号缺相应权限时点击编辑，Body `action_ids: string[]` 通常含 `manage_rule_v2` | `apply_url: string` 为申请地址，`authority_list: object` 为 IAM 申请信息，含 `system`、`actions[].id/name` 和 `related_resource_types[]`。查询本身不提交申请 |

C12、C13 传 `bk_biz_id: int` 或 `space_uid: string`，非空的 `space_uid` 优先解析为业务。C12 批量检查权限的请求如下。

```text
{"bk_biz_id": {{业务ID}}, "action_ids": ["manage_rule_v2", "manage_notify_team_v2"]}
```

**用户显示名组件的外部依赖**。多租户或禁用 ESB 且用户服务、租户配置可用时，更新人等展示使用独立用户服务。单用户 GET `/api/v3/open-web/tenant/users/{id}/display_info/` 取 `data.display_name: string`。多用户组件还支持 GET `/api/v3/open-web/tenant/users/-/display_info/`，Query `bk_usernames: string` 逗号分隔，取 `data[].bk_username/display_name`。组件可复用缓存，配置缺失时可直接显示原标识。这两个地址使用用户服务基址，不计入本文的监控 API 数量。

<a id="legacy"></a>
<a id="unused"></a>
## 11. 迁移附录 · 旧版入口和其他模型操作

本节仅供排查现有调用。**R2 的调试和保存只使用第 5、6 节**。版本缺失、接口不可用或回读异常时保留草稿并提示，禁止自动把新字段交给旧版或单条 PATCH。

### 11.1 两个旧版入口

**POST `/fta/assign/rule_operate/match_debug/`** · `assign.matchDebug` · 源码与已有测试用例核对，未在线上发起。

迁移至 [A5-v2](#a5-v2)。原编辑器主要展示 `alerts` 和命中次数。新版还需分别读取完全压制、部分压制、每条规则生效方向与整条告警最终结果。旧全局噪声的 `noise=true` 不能用于判断新版结果的实际阻断方向。

**POST `/fta/assign/rule_operate/batch_update/`** · `assign.batchUpdate` · 源码与已有测试用例核对，未在线上写入。

迁移至 [A6-v2](#a6-v2)。旧版已经按组替换，旧 AI 接收组用整数 ID，不能直接转为企微群字符串。保留旧规则与关闭配置的区别见 [4.4](#config-v2)。

### 11.2 未用于 R2 整组保存的其他模型接口

单纯启停普通旧规则可沿用已有 PATCH。A8、A9 两个 GET 已纳入主流程，其余模型写接口列在下表备查。

| 方法和路径 | 前端函数 | 作用与主要参数 |
| --- | --- | --- |
| PUT `/fta/assign/rule_groups/{pk}/` | `updateAssignGroup` | 按组 ID 更新组属性，使用 `name`、`bk_biz_id` 等组字段 |
| POST `/fta/assign/rules/` | `createAssignRule` | 新建单条规则，Body 在规则字段中包含 `bk_biz_id` 和 `assign_group_id` |
| PUT `/fta/assign/rules/{pk}/` | `updateAssignRule` | 按规则 ID 更新，使用单条规则模型和必填条件 |
| PATCH `/fta/assign/rules/{pk}/` | `partialUpdateAssignRule` | 按规则 ID 局部更新，显式提交的动作数组整体替换 |
| DELETE `/fta/assign/rules/{pk}/` | `destroyAssignRule` | 按规则 ID 删除单条，区别于 A7 删组 |

### 11.3 沿用的页面本地操作

列表搜索、排序、折叠和分批渲染在浏览器内完成。搜索框匹配告警组名称、规则组 ID、追加标签的键、值或键值对。路由 `groupName`、`group_id` 用来预填搜索，后者优先。配置页的查找替换、统一设置、批量启停、撤销和删除行先改本地草稿，持久化统一走 A6-v2。

CSV 导出使用当前表格的告警组、匹配规则、通知升级、流程、等级调整、追加标签和状态七列。导入要求当前语言的列头及顺序一致，解析后追加为新行。CSV 不含规则 ID、`dispatch_config` 和 `user_type`，无法完整往返扩展配置。导入导出没有文件上传或下载 API。
