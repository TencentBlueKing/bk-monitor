# 告警治理与告警分派 API 联调手册 · R3

**适用版本**　2026-12-18 R3，前端需求 #140574793。2026-12-21 对照告警治理实现核对。R3 是文档修订号。规则编辑、调试和保存沿用 v2，组能力仍为 `dispatch_config_version: 2`。详情新增字段按每条告警的实际返回判断，不能按组版本、前端版本或发布日期判断。

| 入口 | 要解决的问题 | 取数边界 |
| --- | --- | --- |
| 配置 → 告警配置 → 告警治理 | `#/trace/alarm-governance` 查看规则，`#/trace/alarm-governance/add` 新建组，`#/trace/alarm-governance/edit/:id` 编辑组。`:id` 是组 ID | A1–A9。开发与生产均使用当前业务的真实接口和权限。调试只预览，确认写入会修改实际配置 |
| 告警中心 → 告警详情 → 视图 → 告警治理 | 解释单条告警建档时的命中、处置和普通通知来源 | D1 读历史，D2、D3 查实际执行。第 7 节描述 R3 对接要求，详情页改造另行验收 |
| 旧告警分派 | `#/alarm-dispatch`、`#/alarm-dispatch-config/:id` | 保留原绑定、CSV 和统一条件编辑。旧入口及其迁移限制见[第 11 节](#legacy) |

**从 R2 升级时先核对** [各组匹配时间](#d1-time)、[属性裁决](#result-v2)、[普通通知来源](#d1-notification)和[混合裁决示例](#d1-mixed)。配置页的历史命中列表另有查询协议，本手册中的 D1 只查一条告警，不能用它逐行拼接列表，也不能拿当前规则调试结果还原历史。

> **整组保存会删除本次未带回的原规则。** 修改一行也要先取该组全部规则。读取失败、只有分页或筛选子集时禁止保存。调试和保存共用一份完整草稿。新版字段只走 `match_debug_v2/` 和 `batch_update_v2/`。

| 我要做什么 | 从这里开始 |
| --- | --- |
| 接入列表、新建、改名、删除 | [调用顺序](#overview) → [请求与错误](#protocol) → [组和规则查询](#groups) |
| 开发新增、编辑、复制和批改 | [规则字段](#models) → [双群与降噪](#config-v2) → [回填与提交映射](#mapping) → [完整草稿](#draft-v2) |
| 验证调试和保存 | [效果调试](#a5-v2) → [整组保存](#a6-v2) → [回读核对](#readback) |
| 解释一次告警 | [命中与快照](#d1) → [通知来源](#d1-notification) → [处理方式卡片](#d1-cards) → [流转记录](#d2) → [普通通知任务](#d3) |
| 联调排查 | [验收清单和接入范围](#r3-checks) · [条件选项与普通告警组](#options) · [侧栏和权限](#related) · [旧接口迁移](#legacy) |

<a id="overview"></a>
<a id="changes"></a>
## 1. 前端操作与接口清单

规则组决定优先级，规则记录条件与动作，普通告警组提供人员。AI 结果群单独配置。告警分派与 AI 分析分别裁决，前端展示后台返回的结果。独立订阅和策略自带的处理套餐不受定向降噪影响。

| 操作 | 方法与路径 | 读取结果或下一步 | 接口说明 |
| --- | --- | --- | --- |
| [A1 加载规则组](#a1) | GET `/fta/assign/rule_groups/` | 规则组数组，检查版本与可编辑性 | 读取扩展字段 |
| [A2 读规则](#a2) | GET `/fta/assign/rules/` | 按 `assign_group_id` 关联组，编辑时按组取全 | 读取扩展字段 |
| [A3 新建组](#a3) | POST `/fta/assign/rule_groups/` | 组对象，取 `id` 与能力版本 | 读取扩展字段 |
| [A4 旧列表改名或调整优先级](#a4) | PATCH `/fta/assign/rule_groups/{pk}/` | 组对象，刷新 A1、A2 | 沿用 |
| [A5-v2 效果调试](#a5-v2) | POST `/fta/assign/rule_operate/match_debug_v2/` | 组 → 规则 → 生效和被压制的样本 | 已绑定 v2 |
| [A6-v2 确认保存](#a6-v2) | POST `/fta/assign/rule_operate/batch_update_v2/` | 规则 ID 清单，再调 A2、A8 | 已绑定 v2 |
| [A7 确认删组](#a7) | DELETE `/fta/assign/rule_groups/{pk}/` | 刷新组和规则，仅限明确删除操作 | 沿用 |
| [A8 读当前组](#a8) | GET `/fta/assign/rule_groups/{pk}/` | 回读组设置、对比当前优先级 | 读取扩展字段 |
| [A9 读当前规则](#a9) | GET `/fta/assign/rules/{pk}/` | 读取当前配置，再用返回的组 ID 查 A8 | 读取扩展字段 |
| [D1 进入告警详情](#d1) | GET `/fta/alert/v2/alert/detail/` | 各组命中时间、通知来源、历史快照和最终裁决 | R3 扩展 |
| [D2 展开流转记录](#d2) | POST `/fta/alert/v2/alert/log/` | 流水数组，筛选中加入 `DISPATCH_NOISE` | 按需加载 |
| [D3 展开通知状态](#d3) | GET `/fta/alert/v2/action/detail/sub_actions/` | 按接收人和渠道组织的普通通知状态 | 沿用 |

路径相对监控 Web API 根，保留尾部 `/`。R3 速查表覆盖上表中的 10 项，A4、A7 列出已有的组操作以便区分。两个 v2 POST 已在 [assign 模块](../src/monitor-api/modules/assign.js) 注册，由[告警治理服务](../src/trace/pages/alarm-governance/services/real.ts)调用。客户端有绑定不能证明目标环境已经部署。

### 首次联调的核对路径

1. 读目标组和全部规则。确认版本为整数 `2`、组允许编辑且当前业务有管理权限。
2. 在[完整草稿](#draft-v2)中为已有 AI 规则增加一个告警结果群，再增加一条仅阻断分派的规则。另一个低优先级组已有普通通知，保持该组不变。
3. 选取一条能命中这三行的历史告警进行模拟。高组生效 2 次，低组 0 次，去重后只有 1 条告警。低组通知应出现在 `suppressed_alerts`，原因是 `noise_won`。
4. 用户确认后只保存正在编辑的组。按组回读原 ID、新 ID、两类群、方向和备注。用同条件的**新告警**核对 D1 和 D2，旧告警快照应保持不变。

```mermaid
sequenceDiagram
    participant P as 告警治理配置页
    participant S as 监控 Web API
    participant D as 告警详情
    P->>S: A1 查询可见组和能力
    opt 编辑已有组
        P->>S: A2 按组读全部规则，A8 读完整组设置
    end
    alt 权限允许且目标组支持 v2，或用户新建组
        P->>S: A5-v2 完整草稿和样本时间，新组暂不传 ID
        S-->>P: 按组返回生效和被压制的样本
        opt 用户确认且草稿未变化
            opt 新建组
                P->>S: A3 创建组，核对真实 ID、版本和编辑权限
            end
            opt 目标组可写且基线一致
                P->>S: A6-v2 确认过的完整草稿和组 ID
                S-->>P: 保存后组内 ID 与已删除 ID
                P->>S: A2、A8 回读并核对
            end
        end
    else 能力或权限不足
        P->>P: 保留草稿并说明原因
    end
    D->>S: D1 按业务和告警 ID 读历史裁决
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

**权限与标识**　A5-v2、A6-v2 都要求 `manage_rule_v2`。详情、流水和子任务沿用已有告警权限，展开当前规则另需 `view_rule_v2`。业务未解析时暂停请求，禁止用全局业务 0 占位。空间解析失败、组件加载失败、无权限和成功返回空组要分开展示。告警 ID、群聊 ID 保留字符串，组 ID、规则 ID、普通告警组 ID 使用整数。接口时间戳为 Unix 秒，展示时转换为毫秒并标注时区。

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

HTTP 200 或 `code=200` 都不足以确定业务成功。`result=false` 进入异常分支。非 2xx 检查 `err.status` 和 `err.data`，优先展示 `error_details.popup_message` 或 `error_details.detail`，再读 `message`。后者可以是文本或字段错误对象。网络异常或取消可能没有错误体。

例如漏填故障群时，序列化层可能按下列结构给出错误。`rules[0]` 对应**提交数组**第一项，应按本次提交的行键映射回表格，第二项 `{}` 表示该行无此错误。外层也可能只返回文本或顶层 `dispatch_config`、`user_groups` 错误，无法定位行时放在表单顶部。

```text
{"rules":[{"dispatch_config":{"ai_analysis":{"non_field_errors":["{{双群校验提示}}"]}}},{}]}
```

| 失败阶段 | 处理方式 |
| --- | --- |
| A2、A8 读取不完整或 A5-v2 调试失败 | 保留草稿并停止写入，不能显示为空组或零命中 |
| A3、A6-v2 明确拒绝输入 | 按本次提交的下标映射到原草稿的行键。双群联合错误标在 AI 区域。组级、跨行或本次编辑无法修改的错误放在表单顶部，保留可用的组名、行号和原因 |
| A3、A6-v2 超时、网关错误或提交后回读失败 | 写入结果待核对。不能只凭响应内某个字段判定未保存。先核实是否已建组或写入，避免重发新增行。已知新组 ID 时保留并复用 |


请求实现见 [请求工厂](../src/monitor-api/base.ts)、[响应拦截器](../src/monitor-api/axios/axios.ts)、[Web 渲染器](../../bkmonitor/views/renderers.py) 和 [AJAX 中间件](../../packages/monitor_api/middlewares.py)。

<a id="groups"></a>
## 3. 列表、新建、改名与删除

列表用 A1 的 `id` 与 A2 的 `assign_group_id` 关联。编辑已有组时，按组并行读取 A2 和 A8，两者都成功后才建立保存基线。组名、优先级和 `settings` 取组对象。规则无独立名称，列表与编辑器均应保留降噪方向和备注。

<a id="a1"></a>
### A1 · 查询规则组

**GET `/fta/assign/rule_groups/`** · `model.listAssignGroup` · 无需分页。

| Query | 类型 | 要求和含义 |
| --- | --- | --- |
| `bk_biz_id` | int | 页面必带，返回本业务和全局组（`bk_biz_id=0`）。后端没有业务上下文时只查询全局组 |
| `name` / `name__icontains` | string | 可选，精确名称 / 忽略大小写的包含匹配，页面未传 |
| `priority` | int | 可选，优先级精确过滤，页面未传 |

A1 返回当前业务及可见全局组，默认按 `priority` 降序，不分页。`data: AssignGroup[]`，无可见组时为 `[]`。列表用它关联 A2 并检查优先级冲突，进入某组后用 A8 读取最新设置。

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
| `priority` | int | 数值越大优先级越高。创建接口省略时默认 0。前端新增或调整时只允许 1–10000 的整数，未改动的历史值按原值展示和提交。整组保存必填 |
| `settings` | object | 组设置，创建默认 `{}`。编辑时保留原对象的全部键 |
| `settings.public_conditions?` | boolean | 旧配置页的统一条件开关。条件明细仍在每条规则的 `conditions` 中 |
| `source` | string 或 null | 只读来源。不能据此推断是否为默认组、接口版本或写权限 |
| `update_user` / `update_time` | string 或 null | 最近修改人和格式化时间，均只读。不要把时间字符串当时间戳 |
| `edit_allowed` | boolean | 仅为 true 时才允许继续检查写权限。告警治理还要求属于当前业务、有管理权限且版本为 2 |
| `dispatch_config_version?` | int | 只读。值为整数 `2` 时支持双群及定向降噪。不能用作并发版本或判断单条告警是否有历史快照 |

**能力检查**　已有组逐组检查版本和可编辑性，不能因一组支持 v2 就放开其他组。空列表无法判版，禁止自动创建探测组。新建时先用无 ID 草稿预览，用户确认后核对 A3 返回值，再决定能否写入 A6-v2。版本不支持、v2 不通或结果未确认时保留草稿，不降级提交。

<a id="a2"></a>
### A2 · 查询分派规则

**GET `/fta/assign/rules/`** · `model.listAssignRule` · 读列表、编辑底稿及保存后回读。

| Query | 类型 | 要求和含义 |
| --- | --- | --- |
| `bk_biz_id` | int | 页面必带，查询业务及全局规则 |
| `page` | int | 可选，从 1 开始，旧列表传 1 |
| `page_size` | int | 可选，默认 100，上限 1000，旧列表传 1000。按组查询不受该分页上限限制 |
| `assign_group_id` | int | 可选，配置页按一个规则组精确过滤，提供有效值后取消分页 |
| `assign_group_ids` | string | 可选，传 JSON 编码的整数数组字符串，非空数组触发多组过滤并取消分页。不要传逗号串或重复的 `assign_group_ids[]` |

```text
GET /fta/assign/rules/?bk_biz_id={{业务ID}}&page=1&page_size=1000
GET /fta/assign/rules/?bk_biz_id={{业务ID}}&assign_group_id={{规则组ID}}
GET /fta/assign/rules/?bk_biz_id={{业务ID}}&assign_group_ids=%5B{{组ID甲}}%2C{{组ID乙}}%5D
```

`data: AssignRule[]`，结构见[第 4 节](#models)。单组和多组过滤**二选一**。多组传 `JSON.stringify(组ID数组)`，由请求层做一次 URL 编码。

- 告警治理列表按 A1 的 ID 每批最多 60 个组请求 A2，只有一个组时用 `assign_group_id`。分批用于限制 URL 长度，不截断单组内的规则。
- 编辑、保存和回读按单组取全。`needRes: true` 保留外层包装。若出现分页 `_meta`、重复 ID、错误归属或不完整规则，停止保存。A8 缺少有效的 `settings` 对象时也不能用空对象补齐。
- 旧列表无组过滤时只请求第一页，滚动只追加渲染已加载的数据。禁止将这页、筛选结果或选中行直接作为整组底稿。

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
### A3 · 新建规则组

**POST `/fta/assign/rule_groups/`** · `model.createAssignGroup`。

```text
{"bk_biz_id": {{业务ID}}, "name": "{{组名}}", "priority": {{优先级}}}
```

- Body 必填 `bk_biz_id: int`、`name: string`。`priority: int` 在页面必填，后端可省略。`settings?: object` 默认 `{}`。页面不提交 `rules`。
- 首组建议优先级为 100。已有组时取最大优先级 `p`，能被 5 整除则加 5，否则取 `p + 10 - p % 5`。建议值不在 1–9999 时留空等待输入。
- 前端检查组名非空、长度、表情及冲突。当前业务及可见全局组内，组名和显式优先级不得重复。组名不能以 `集成内置` 或 `Datalink BuiltIn` 开头。
- 新版新建页要求至少一条规则。先 A5-v2 调试无 ID 草稿，确认后才调用 A3。成功返回 `data: AssignGroup`。核对业务、名称、真实组 ID、`dispatch_config_version` 和 `edit_allowed`，创建请求不传只读字段。
- A3 和 A6-v2 是两次写入。A3 已成功但规则未保存时保留组 ID，重试前核对组仍为空且设置未变。A3 超时且无 ID 时先用 A1 核对，同名或同优先级只能提示可能已建组，不能据此认领并覆盖。
- 旧入口在新建弹窗确认时直接创建，再跳转配置页。取消后续规则编辑不会撤销已创建的组。

<a id="a4"></a>
### A4 · 旧列表直接改名或改优先级

**PATCH `/fta/assign/rule_groups/{pk}/`** · `model.partialUpdateAssignGroup`。

`{pk}: int` 是规则组 ID。Body 传 `bk_biz_id: int` 及本次修改字段。页面一次提交下列一种结构。

```text
{"bk_biz_id": {{业务ID}}, "name": "{{新组名}}"}
{"bk_biz_id": {{业务ID}}, "priority": {{新优先级}}}
```

沿用 A3 的名称和优先级校验，排除当前组。未提交属性保持原值。返回 `data: AssignGroup`，随后刷新 A1、A2。新版告警治理的组名和优先级随整组草稿调试、保存，使用 `group_name` 和 `priority`。

<a id="a7"></a>
### A7 · 删除规则组

**DELETE `/fta/assign/rule_groups/{pk}/`** · `model.destroyAssignGroup`。

| 位置 | 字段 | 类型 | 用途 |
| --- | --- | --- | --- |
| Path | `pk` | int | 必填，要删除的规则组 ID |
| Body | `bk_biz_id` | int | 页面封装补充的业务上下文 |

新版删组在确认前按 A2、A8 读取规则数和组信息，用户确认后重读核对。如有变更则中止，未变才调用 A7。后端删除该组全部规则，再将组标记为已删除并停用，页面无恢复入口。A5-v2 的 `exclude_groups` 仅影响模拟，A7 不接收排除列表或匹配结果。

```text
DELETE /fta/assign/rule_groups/{{规则组ID}}/
{"bk_biz_id": {{业务ID}}}
```

成功无业务对象，页面按请求成功判断，随后重新请求 A1、A2。原生删除响应可能是 204，Web AJAX 经过中间件处理后按成功包装读取，勿依赖返回的规则列表。

<a id="a8"></a>
### A8 · 查询一个规则组

**GET `/fta/assign/rule_groups/{pk}/`** · `model.retrieveAssignGroup`

Path 必填 `pk: int`（组 ID），Query 必填 `bk_biz_id: int`。返回单个 [AssignGroup](#a1)。保存后核对 `priority`、`name`、`settings` 和 `dispatch_config_version`。查看告警时仅用于对比当前配置。

```text
GET /fta/assign/rule_groups/{{规则组ID}}/?bk_biz_id={{业务ID}}
```

<a id="a9"></a>
### A9 · 查询一条当前规则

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
| `conditions` | Condition[] | 必填且至少一项，按原顺序匹配。停用行仍须满足保存校验 |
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

追加标签 `additional_tags[]` 中的 `key`、`value` 为必填字符串，`display_key`、`display_value` 可选，展示文本为空时省略。新输入兼容 `key:value` 和 `key=value`，只切分首个分隔符，保留值中的后续分隔符。键值不能为空，同一规则内键不能重复。后端拒绝尖括号、&、单双引号和反引号。编辑已有行时保留未修改标签的原始键值、空白和非空展示名。

**保留普通动作**　`actions` 只放 `notice` 和 `itsm`。关闭普通通知时保留停用动作及升级参数。已有 ITSM 若为停用，必须显式带 `is_enabled:false`，避免回存后恢复默认启用。仅增加 AI 时保留原通知、升级组、间隔、级别与标签。

<a id="config-v2"></a>
### 4.4 DispatchConfig · 双群与定向降噪

以下路径相对 `rules[i].dispatch_config`。A2 和 A9 读取配置，A5-v2 和 A6-v2 提交同形对象。**规则开关、动作开关和历史裁决相互独立**。不要把调试的 `dispatch_result` 或详情快照的 `actions` 直接回填到表单。

| JSON 字段 | 类型 | 告警治理规则模型 | 约束与含义 |
| --- | --- | --- | --- |
| `ai_analysis` | object 或 null | `ai` | 关闭显式 AI 传 null。新开或重新配置时必须同时提供两类群 |
| `ai_analysis.alert_chat_ids` | string[] | `ai.alertChatIds` | 告警分析结果的企微群 ID，至少一个非空字符串 |
| `ai_analysis.incident_chat_ids` | string[] | `ai.incidentChatIds` | 故障分析结果的企微群 ID，至少一个非空字符串 |
| `ai_analysis.user_groups` | int[] | `ai.legacy.user_groups` | 原 ID 下历史配置可保留，禁止与双群混写。规则顶层告警组和升级组仍为整数 ID |
| `noise` | boolean | 是否有 `noise` 对象 | 显式配置内默认 false。为 true 时本行不能启用通知、ITSM 或 AI |
| `noise_scopes` | string[] | `noise.scopes` | 只在标噪时传。可选 `dispatch`、`ai` 或两项，禁止 `[]`。新建打开时默认双选 |
| `noise_remark` | string | `noise.remark` | 可选，去首尾空白。显式提交配置时省略、传空串或关闭标噪均清空 |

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

| 传值或场景 | 写入结果及兼容要求 |
| --- | --- |
| 省略整个 `dispatch_config` | 同业务、同组、同 ID 保留原扩展配置。新增行默认关闭。其他普通字段没有这一保留保证 |
| `dispatch_config:{}` | 清除 AI 与标噪，仍需通过普通告警组校验 |
| `dispatch_config:null` | 非法。可传 null 的是内部 `ai_analysis` |
| 显式对象缺 `ai_analysis` 或值为 null | 关闭本条显式 AI。缺 `noise` 则关闭标噪。只改备注也须带上需要保留的开关和方向 |
| 历史 `ai_analysis:{}` 或仅含 `user_groups` | 空对象沿用顶层组。历史 `user_groups:[]` 表示开启分析但未指定结果接收组。展示「历史告警组配置」，原 ID 可原样保留，含原有空数组。复制、新增或重新配置必须补齐双群 |
| 旧标噪无方向，或编辑时省略方向 | 历史无方向按双向回显。新增标噪省略方向默认双向。已有单向仍开标噪时省略方向保留原方向 |

<a id="mapping"></a>
### 4.5 表单回填与提交映射

以下对应 [告警治理规则模型](../src/trace/pages/alarm-governance/typings/index.ts)和[转换函数](../src/trace/pages/alarm-governance/transform.ts)。请求字段保持接口的下划线命名，不能把页面模型直接序列化发送。

| 读取位置 | 页面模型 | 提交位置和注意事项 |
| --- | --- | --- |
| 组 `id` / `name` / `priority` | `group.id` / `group.name` / `group.priority` | `assign_group_id` / `group_name` / `priority`。创建组时使用 `name` |
| 组 `settings` | `group.settings` | 合并回原对象，保留 `public_conditions` 及页面不认识的键 |
| 规则 `id` / `is_enabled` | `id` / `enabled` | 原 ID 保留，新增或复制省略 ID。明确写回 false |
| `user_groups` / `alert_severity` | `teams` / `severity` | 顶层普通告警组和等级调整，保留空数组与 0 |
| `actions[]` 中的 `notice` | `notice.enabled`、`notice.upgrade` | 映射 `is_enabled` 和 `upgrade_config`。回填 `actions:[]` 时勿自动补启用的通知 |
| `actions[]` 中的 `itsm` | `process.id`、`process.enabled` | `action_id` 与 `is_enabled` 同时保留 |
| `conditions[]` 的 `field / method / value / condition` | `field / method / values / join` | 保留条件顺序、AND/OR、空串及自定义字段。候选项缺失时保留原值 |
| `additional_tags[]` | `tags[]` 的 `key / value / displayKey / displayValue` | 展示名映回 `display_key / display_value`。仅修改属性无需额外开启通知 |
| `dispatch_config` | `ai`、`noise` 及 `omitDispatchConfig` | 明确区分省略、空对象和内部 null，见 [4.4](#config-v2)。复制时单独复制双群和方向数组 |

`dispatch` 是页面派生状态。标噪前暂存的 `noise.previous` 只在本次编辑内生效。取消标噪时恢复先前的动作配置，保留期间修改的条件、状态和组归属，重新校验。临时键、快照、只读角色和展示用的裁决字段均不提交。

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
## 5. A5-v2 · 效果调试

**POST `/fta/assign/rule_operate/match_debug_v2/`** · `assign.matchDebugV2` · 已在 [assign 模块](../src/monitor-api/modules/assign.js) 注册。只模拟，不写规则、不发通知、不调用 BKFara。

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

**模拟排除与删组分开处理。** 新版全局调试只调用 A5-v2。旧版抽屉的 `excludeGroups` 非空时，`handleSave` 会调用 A7，不能把普通预览接入该删除流程。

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

`alerts_count` 为 0 时仍要允许展开压制原因。两个样本数组都为空只说明本次样本无对应记录。统计生效影响范围时按 `alerts` 内的字符串告警 ID 跨行去重。完全被压制的记录另计。调试失败保留草稿并展示错误，不能显示零命中。

### 5.3 生效动作与压制原因

以下相对 `rules[].alerts[]` 或 `rules[].suppressed_alerts[]`。同一告警的不同命中行共享最终 `dispatch_result`，本条动作和方向可能不同。

| 样本字段 | 类型 | 读取方式 |
| --- | --- | --- |
| `id` | string | 告警 ID，点击跳转到告警中心。区别于规则、规则组的整数 ID |
| `alert_name` / `content` | string | 告警名、事件描述，缺少描述时可为空 |
| `origin_severity` / `severity` | int | 匹配前与重算后的严重级别 |
| `time?` | int | 告警发生时间，Unix 秒。旧版本后端可能缺失 |
| `metrics` | object[] | `id: string` 为指标标识，`name?: string 或 null` 为翻译出的名称，展示时可回退到 ID |
| `assign_mode` | string[] | 样本策略允许的通知来源。有策略但未指定时按 `only_notice`，无策略按 `by_rule`。它不能替代 D1 的 `notification.source` 或 D3 的执行结果 |
| `action_types` | string[] | 本条生效的 `notice`、`itsm`、`ai_analysis`、`noise`。仅调整属性或兼容旧规则时可为空，空数组不能证明普通通知已被分派接管 |
| `suppressed_actions` | object | 未生效动作 → 原因码。可与生效动作并存 |
| `noise_scopes` | string[] | 本条实际生效的拦截方向，可能少于规则配置 |
| `suppressed_noise_scopes` | object | 本条未生效的方向 → 原因码。只拦一项时仍可解释另一项 |
| `dispatch_result` | object | 单条告警跨规则合并后的裁决。只读取这里实际返回的方向及 AI 结果，详见 [D1 裁决规则](#result-v2)。负责人组和流程属于 D1 的 `matched_rule_info`，不从这里取 |

以 `alerts` 和 `suppressed_alerts` 区分整条规则的命中状态。`alerts` 中若部分动作或方向被压制，要同时解释生效项和原因。仅有属性变更、未返回生效动作时可显示「已命中，未返回生效动作」。调试按当前规则展开动态分组，不会修改原告警快照。告警时间缺失时显示 `--`，不能拿采样时间或 D1 的匹配时间代替。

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
  "alert_name": "{{告警名称}}",
  "content": "{{告警内容}}",
  "metrics": [{"id": "{{指标ID}}", "name": "{{指标名称}}"}],
  "origin_severity": {{调整前等级}},
  "severity": {{调整后等级}},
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
## 6. A6-v2 · 整组保存与回读

**POST `/fta/assign/rule_operate/batch_update_v2/`** · `assign.batchUpdateV2` · 已在 [assign 模块](../src/monitor-api/modules/assign.js) 注册。一次只写一个已存在的组。新组确认后先 A3，拿到真实 ID 并检查版本。

| Body 字段 | 类型 | 写入约定 |
| --- | --- | --- |
| `bk_biz_id` | int | 必填，与组所属业务一致 |
| `assign_group_id` | int | 必填，不能传 null。调试可以临时建组，保存必须使用真实组 |
| `priority` | int | 必填，未改也要回传 |
| `group_name` | string | 可选，缺省保留原名。建组传 `name`，此处改名传 `group_name` |
| `settings` | object | 可选，省略写成 `{}`。以原组设置为基础合并修改，保留 `public_conditions` 等键 |
| `rules` | AssignRule[] | **页面必须显式传完整数组**，包括未改和停用行。后端缺省 `[]` 会删除整组原规则。用户确认清空后才可提交空数组 |

**请求体使用 [4.6 完整草稿](#draft-v2)**。A5-v2 与 A6-v2 复用同一份组数据，除新建后补入组 ID 外，草稿变化须重新预览。A6-v2 去掉采样时间、数量和 `exclude_groups`，不能用含 `alerts`、`is_changed`、`suppressed_alerts`、`dispatch_result` 的调试结果回写。

| 操作 | 确认时机与请求顺序 |
| --- | --- |
| 单独全局调试 | 仅 A5-v2。修改时间范围也只重新查询 |
| 列表启停或删除单条规则 | 气泡确认后才读取完整组，依次预览、核对基线、写入和回读。取消时不提交 |
| 编辑规则、配置组或跨组批改 | A5-v2 返回后查看影响摘要，确认后逐组 A6-v2 并回读 |
| 新建组 | A5-v2 无 ID 草稿 → 确认 → A3 → 检查已分配组 → A6-v2 → 回读 |
| 删除整个组 | 按 [A7](#a7) 二次核对组并删除。与提交 `rules:[]` 清空组内规则分开处理 |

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
2. [保存流程](../src/trace/pages/alarm-governance/services/save.ts)由 `previewEntry` 记录预览过的完整草稿。`commitEntry` 在写入前核对草稿、权限和组基线。发现外部变更时先重读、合并再预览。两次请求之间仍有并发窗口，客户端复查无法提供原子写入保证。
3. 校验返回的业务和组 ID。核对 `aborted_rules` 与用户主动删除的 ID 集合，不按返回顺序给新增行配 ID。
4. 按组并行读 A2 和 [A8](#a8)。用完整规则重建表格，核对 ID、双群、方向、备注、普通动作和组设置。回读通过后才更新本地基线。
5. 跨组批改按 `assign_group_id` 分组取全、合并、逐组预览和核验。各组预览分别替换一个组，影响数不能相加当作联合调试结果。失败保留成功组，只处理未确认组。详见[异常恢复](#protocol)。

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
| A6-v2 超时或回读失败 | 重读后按原 ID、删除项、各新增行内容及组属性核对，确认已落库则不再发送 | 无法确认时保留草稿和已知回执。直接重发含无 ID 新行的请求可能重复创建或替换行 |

<a id="history"></a>
## 7. 告警详情、流转记录和普通通知任务

R3 的目标入口为「告警中心 → 告警详情 → 视图 → 告警治理」，放在「维度分析」和「告警流转记录」之间。保留现有默认页签和右侧 AI 面板。**首屏只复用已加载的 D1**，不在告警列表逐行加载详情。D2 在查看流转记录时请求，D3 只查普通通知任务。本节描述接口契约，当前配置页的实现不代表详情页已完成接入。

| 要回答的问题 | 数据来源 |
| --- | --- |
| 现在如何配置 | [A2](#a2) 或 [单条 GET](#a9) 的 `dispatch_config` |
| 这份草稿对历史样本会怎样 | [A5-v2](#a5-v2) 的 `rules[].alerts`、`suppressed_alerts` |
| 告警当时是否匹配、何时命中各组 | D1 的 `extra_info.dispatch_evaluation.status`、`evaluated_at` 以及 `extra_info.matched_rule_info.matched_rules[].matched_at` |
| 当时配置了哪些动作，最终哪些生效 | D1 的 `extra_info.matched_rule_info.rule_snaps` 保存历史配置，`extra_info.matched_rule_info.dispatch_result` 保存最终裁决 |
| 建档时普通通知选了哪些组 | D1 的 `extra_info.dispatch_evaluation.notification`。即使只命中 AI 或噪声也要单独核对 |
| 普通通知执行得怎样 | D2 的通知流水 → D3 的接收人、渠道与子任务状态。上述接口均不能证明 AI 结果已送达 |

<a id="d1"></a>
### D1 · 告警详情【R3 返回扩展】

**GET `/fta/alert/v2/alert/detail/`** · `alert_v2.alertDetail` · 已有接口。Query 必填 `bk_biz_id: int`、`id: string`。可选 `ownership_only: boolean` 默认 false，true 时仅返回归属，无法读取裁决。调用时传查询对象，不能只传裸 ID。

```text
GET /fta/alert/v2/alert/detail/?bk_biz_id={{业务ID}}&id={{告警ID}}
```

以下为 [4.6 草稿](#draft-v2) 保存后，另一条同条件新告警的 `data` 节选。`dispatch_evaluation` 和 `matched_rule_info` 在 `extra_info` 下同级。`notification.source="suppressed"` 说明普通通知被拦截。对照 [5.3 调试结果](#debug)，新增标噪行已有服务端 ID，低组通知即使被压制也可从快照查看。

```text
{
  "id": "{{新告警ID}}",
  "bk_biz_id": {{业务ID}},
  "extra_info": {
    "strategy": {"notice": {"options": {"assign_mode": ["by_rule"]}, "user_groups": {{策略组ID数组}}}},
    "dispatch_evaluation": {
      "status": "matched",
      "evaluated_at": {{整轮评估秒或null}},
      "notification": {"source": "suppressed", "user_groups": [], "follow_groups": []}
    },
    "matched_rule_info": {
      "history_complete": true,
      "notice_appointees": [],
      "follow_groups": [],
      "notice_upgrade_user_groups": [],
      "itsm_actions": {},
      "severity": 0,
      "additional_tags": [],
      "group_info": {"group_id": {{规则组ID}}, "group_name": "{{当时组名}}"},
      "matched_rules": [
        {
          "rule_id": {{已有规则ID}},
          "group_id": {{规则组ID}},
          "group_name": "{{当时组名}}",
          "priority": {{当时优先级}},
          "matched_at": {{高组首次命中秒}},
          "action_types": ["ai_analysis"],
          "suppressed_actions": {}
        },
        {
          "rule_id": {{新增标噪规则ID}},
          "group_id": {{规则组ID}},
          "group_name": "{{当时组名}}",
          "priority": {{当时优先级}},
          "matched_at": {{高组首次命中秒}},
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
          "matched_at": {{低组首次命中秒}},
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

<a id="d1-time"></a>
#### 匹配状态与时间

先读 `extra_info.dispatch_evaluation.status`，再分别展示整轮评估和每组首次命中时间。两类时间均为 Unix 秒，转换为毫秒后展示日期和时区。

| 位置（相对 `extra_info`） | 类型 | 含义与缺失处理 |
| --- | --- | --- |
| `dispatch_evaluation.evaluated_at` | int 或 null | 整轮评估时间。无值时显示「评估时间未知」 |
| `matched_rule_info.matched_rules[].matched_at` | int，可缺省 | 建档时该组首次命中条件的时间。生效和被压制的行都可有。同一组的命中时间相同，不同组也可能相同。缺失时显示「组匹配时间未知」 |

组匹配时间不会因调试、重新通知、升级、修改策略或刷新页面变化。禁止用整轮时间、告警产生时间、流水时间或当前时间补组时间。D1 请求失败、无权限和已请求成功但无历史字段分别处理。

| `status` | 解释与处理 |
| --- | --- |
| `matched` | 已命中。没有快照则单独提示「当时配置不可用」 |
| `unmatched` | 已执行匹配、未命中。继续核对当时的策略通知来源 |
| `failed` | 匹配失败，不能当作未命中 |
| `not_executed` | 未执行，例如屏蔽托管 |
| `unknown` 或字段缺失 | 结果未知。只展示实际留存的事实，不推断当时的优先级、时间或裁决 |

旧告警可能只保留部分配置快照。即使有快照也不能据此伪造 `status`、命中时间或最终裁决。组版本 `dispatch_config_version` 只用于配置接口能力判断。

<a id="result-v2"></a>
#### 命中与最终裁决

以下路径相对 `extra_info.matched_rule_info`。历史数据可能缺少整个对象或部分字段。调试样本只共用 `dispatch_result` 的裁决字段，不能从中读取 D1 的负责人、关注组或流程字典。

| 路径 | 类型 | 读取方式 |
| --- | --- | --- |
| `history_complete` | boolean? | false 提示「部分规则历史不可用」，仍展示已记录的最终裁决 |
| `matched_rules[]` | object[] | `rule_id/group_id/priority` 为 int，`group_name` 为 string。历史组名和优先级**取该条命中**，不能用当前组或快照补算 |
| `matched_rules[].matched_at` | int? | [本组首次命中时间](#d1-time)，包括被压制的行 |
| `matched_rules[].attributes_selected` | boolean? | 配置了级别调整或追加标签时可返回。true 表示入选属性裁决层，false 表示未入选，缺失表示未知。不能逐项断定某个级别或标签最终被采纳 |
| `matched_rules[].action_types` / `suppressed_actions` | string[] / object | 生效动作及被压制动作的原因。空动作数组不能用来判断属性入选、通知接管或送达 |
| `matched_rules[].noise_scopes` / `suppressed_noise_scopes` | string[]? / object? | 本条实际拦截方向及未生效方向的原因，两者可同时出现。[原因码同 A5-v2](#a5-v2) |
| `dispatch_result.noise_scopes` | string[]? | **非空方向优先**。出现 `dispatch` 表示拦截分派，出现 `ai` 表示拦截自动分析。即便同时有 `noise:true`，也只按方向解释 |
| `dispatch_result.noise` | boolean | 方向缺失或为空且此值为 true 才按旧全局阻断处理，沿用历史手工操作限制。定向降噪本身不禁用手工操作 |
| `dispatch_result.ai_analysis` | object 或 null | 非空时按类别取合并去重的 `alert_chat_ids: string[]`、`incident_chat_ids: string[]`。历史 `user_groups: int[]` 可与双群并存于裁决结果中 |
| `rule_snaps` | object | 字符串规则 ID → 当时配置。包含历史留存的被压制行 |
| `group_info` | object | 代表组的 `group_id: int`、`group_name: string`，不可用于枚举所有命中组 |
| `notice_appointees` / `follow_groups` | int[] | 分派的负责人告警组、关注组，尚不能证明人员收到通知 |
| `notice_upgrade_user_groups` | 数组 | 兼容的升级组字段，可能为空。核对当时升级设置看快照中的通知动作，实际执行看流水 |
| `itsm_actions` | object | 字符串套餐 ID → 告警组 ID 整数数组。`{"42":[]}` 表示选中流程 42，关联组数组为空 |
| `severity` / `additional_tags` | int / object[] | 0 表示没有新的级别调整。最终级别读详情的 `data.severity`，标签按实际结果展示，不能用后续低层规则覆盖 |

**先判定阻断方向，再解释 AI。** 整份 `dispatch_result` 缺失时显示裁决信息不足。已取得有效结果、没有非空方向且 `noise:false` 时，表示没有降噪拦截。例如 `{"noise":true,"noise_scopes":["dispatch"]}` 只拦截分派，AI 仍单独判断。

1. AI 被拦截时显示「AI 分析已被降噪拦截」，即使 `ai_analysis:null` 也不显示默认分析。
2. 未被拦截且 `ai_analysis` 为对象时，分开展示告警群、故障群和历史告警组，不能据此声称分析完成或发送成功。
3. 未被拦截且 `ai_analysis` 明确为 null 时，检查 `matched_rule_info.additional_tags` 中是否有 `{"key":"is_ai_analyze","value":"true"}`。有则显示「历史 AI 标签，无双群快照」，否则显示「沿用 BKFara 默认策略」。字段缺失不推断为 null。

#### 展开快照与对比当前配置

1. 从每条命中取 `rule_id`，按 `extra_info.matched_rule_info.rule_snaps[String(rule_id)]` 关联。条件优先读 `configured_conditions`，缺少时读 `conditions`。外层 `extra_info.rule_snaps` 可能只存生效规则，不能替代这里的历史快照。
2. 保留快照中的普通通知和 ITSM 动作。将历史扩展动作按下表转换到可比结构，再比较当前规则。忽略升级进度等运行时字段。
3. 展开对比时，具备查看权限才用业务 ID 和规则 ID 请求 [A9](#a9)，再按返回的**当前** `assign_group_id` 请求 [A8](#a8)。历史组名、优先级仍以命中记录为准。规则换组时同时显示原组与当前组。跳转 `#/trace/alarm-governance/edit/:id` 使用当前组 ID，并保留业务上下文。
4. 当前配置不可读、无权限和已删除分别提示。单个 404 不能证明删除。动态分组仅保留展开后的主机集合时，也不能据此断言规则已变更。无管理权限时只展示可读信息，单行查询失败不影响其他卡片。切换业务或告警后清空展开状态，丢弃不属于当前业务与告警 ID 的异步结果。

快照普通字段沿用[规则字典](#models)。`id` 为规则 ID，`assign_group_id` 为当时组 ID，`is_enabled` 为规则开关。条件保留 `field`、`method`、`value`、`condition`。`user_groups`、`user_type`、`alert_severity` 和 `additional_tags` 分别表示原接收组、角色、等级调整和追加标签。对比时区分字段缺失和显式空值。

| 快照 `actions[]` 类型 | 快照字段 | 当前配置对应路径 |
| --- | --- | --- |
| `ai_analysis` | 动作上的 `alert_chat_ids`、`incident_chat_ids` | `dispatch_config.ai_analysis.alert_chat_ids`、`dispatch_config.ai_analysis.incident_chat_ids` |
| `noise` | `noise_scopes`、`remark` | `dispatch_config.noise=true`、`dispatch_config.noise_scopes`、`dispatch_config.noise_remark` |
| `notice`、`itsm` | 普通动作开关、升级配置、套餐 ID | `actions[]`，首次组仍取规则顶层 `user_groups` |

<a id="d1-notification"></a>
#### 建档时的普通通知来源

优先读取 `extra_info.dispatch_evaluation.notification`。该对象与 `status`、`evaluated_at` 同级，可整项缺失。即使命中 AI 或降噪也要独立展示普通通知来源。后续通知、升级或恢复可能重新匹配，订阅另行合并，实际执行查 [D2](#d2) 和 [D3](#d3)。

| 字段 | 类型 | 读取规则 |
| --- | --- | --- |
| `source` | string | 取下表四种来源。缺失或未知时只展示已知事实 |
| `user_groups` | int[] | 普通通知的负责人告警组 ID。明确的空数组表示此类未选组 |
| `follow_groups` | int[] | 分派关注组 ID。与负责人分开展示，只有关注组也算选中了通知对象 |

| `source` | 建档时的决定 | 展示与回退 |
| --- | --- | --- |
| `strategy` | 选用策略原生通知 | 展示策略通知组。明确为空时提示「策略未配置可用通知组」 |
| `dispatch` | 分派接管普通通知 | 展示负责人和关注组。两数组均为空时提示「分派已接管，未选中普通通知组」。可能仅命中 ITSM 或由历史空动作接管，不回退策略组 |
| `none` | 未选中分派通知，且无策略默认通知来源 | 显示「未选中普通通知来源」，不补策略组 |
| `suppressed` | 分派方向被拦截，或存在旧全局阻断 | 显示「普通通知已被降噪拦截」，不回退策略组，不据此隐藏独立订阅 |

**未命中但有策略通知的 D1 节选。** 下例仍应列出策略组 20 和 21。若策略仅允许按规则分派且未命中，则以服务端返回的 `source:"none"` 和两个空数组为准。

```json
{
  "extra_info": {
    "dispatch_evaluation": {
      "status": "unmatched",
      "evaluated_at": 1797206402,
      "notification": {"source":"strategy","user_groups":[20,21],"follow_groups":[]}
    },
    "matched_rule_info": {"matched_rules":[],"rule_snaps":{},"history_complete":true}
  }
}
```

**缺字段时的处理。** 旧告警、未执行、匹配失败、结果未知或无法回读策略组时都可能没有 `notification`。缺失不等于 `none`，缺失数组也不等于 `[]`。先展示 D1 的实际状态。只有旧记录有充分历史证据时才按下表兼容，不请求当前策略拼接当时的选组结果。

1. 检查[最终裁决](#result-v2)。有非空 `noise_scopes` 时只按方向判断，只有方向缺失或为空且 `noise:true` 才是旧全局阻断。分派被拦截时不回退普通通知。整份裁决缺失时不补造阻断结论。
2. 核对当时的 `extra_info.strategy.notice.options.assign_mode` 和 `extra_info.strategy.notice.user_groups`。确认未阻断普通分派后，再结合实际的接管证据解释。

| 历史 `assign_mode` | 普通通知的解释 |
| --- | --- |
| 仅 `only_notice` | 走策略自身告警组，AI 仍独立评估 |
| 仅 `by_rule` | 只使用规则分派，无分派对象时不回退 |
| 同时包含两项 | 有分派通知则使用分派对象。未命中或只命中纯 AI 时可沿用策略组。只有生效 ITSM 或已确认由历史空动作接管时，不回退策略组。无法确定时显示来源未知 |
| 当时配置缺失 | 提示「当时通知配置不可用」。只有确认读到空对象列表才提示无可用通知对象 |

`action_types:[]` 不足以证明接管。例如高优先级行只拦 AI 并调整属性，低层空动作行可能仅留下命中记录。不要以这行覆盖建档时的级别和标签，也不能据此隐藏默认通知。订阅只在来源可确认时单列，不按收件人重合推断。

<a id="d1-cards"></a>
#### 从命中行到卡片和弹层

| 卡片 | 参与的命中行 | 结果与展开信息 |
| --- | --- | --- |
| 告警分派 | 生效或被压制的 `notice`、`itsm`，以及配置了级别或标签的行 | 普通通知取 `notification`，流程取 `matched_rule_info.itsm_actions` 的键，升级配置取快照的 `upgrade_config`。属性的配置值、是否入选和最终值分开显示 |
| AI 分析 | 生效或被压制的 `ai_analysis` | 群列表取 `dispatch_result.ai_analysis`。单行快照仅解释当时配置，不合并所有命中行的群来推算结果 |
| 标记为噪声 | 有 `noise` 生效动作、压制原因或分方向裁决的行 | 配置方向和备注取快照，实际拦截与未生效原因取该行的 `noise_scopes` 和 `suppressed_noise_scopes`。整条告警结论取 `dispatch_result` |

- 同时查看 `action_types` 和 `suppressed_actions` 的键，同一行可进入多张卡。仅配置但停用的动作不算命中。若同时有 `suppressed_actions.noise` 和分方向原因，不重复计数。
- 每张卡按 `group_id` 去重，组内保留每条 `rule_id` 的详情，按历史优先级降序展示并保留同级项。有生效项的组进入主结果，有压制项时展开标明原因。属性单独显示「入选裁决层」「未入选」或「未知」。
- 「另有 N 个未生效规则组」只统计当前卡上**明确全部未生效**的不同组。弹层保留全部已知组，零生效仍可展开。若 `history_complete=false` 或证据不足，提示历史不全，不声称已知总数。
- 名称优先用现有字典。缺失时按业务合并请求 [B1、B2](#options)，保留负责人、关注、升级等角色。补查得到的是当前名称。无权限、已删除或查不到时保留类型和 ID。企微群字符串 ID 不查普通告警组。

<a id="d1-mixed"></a>
#### 混合裁决示例

以下为独立的 R3 示例，省略历史快照。策略允许默认通知及规则分派，默认组为 20、21。组 17 的普通通知与双向噪声同级，组 18 配置 AI，组 19 只配流程。

```json
{
  "severity": 1,
  "extra_info": {
    "dispatch_evaluation": {
      "status": "matched",
      "evaluated_at": 1797206402,
      "notification": {"source":"dispatch","user_groups":[30],"follow_groups":[]}
    },
    "matched_rule_info": {
      "history_complete": true,
      "dispatch_result": {"ai_analysis":null,"noise":false,"noise_scopes":["ai"]},
      "itsm_actions": {"42":[]},
      "matched_rules": [
        {"rule_id":31,"group_id":17,"group_name":"一线通知","priority":100,"matched_at":1797206400,"action_types":["notice"],"suppressed_actions":{},"attributes_selected":true},
        {"rule_id":32,"group_id":17,"group_name":"一线通知","priority":100,"matched_at":1797206400,"action_types":["noise"],"suppressed_actions":{},"noise_scopes":["ai"],"suppressed_noise_scopes":{"dispatch":"ordinary_at_same_priority"}},
        {"rule_id":33,"group_id":18,"group_name":"AI 兜底","priority":90,"matched_at":1797206401,"action_types":[],"suppressed_actions":{"ai_analysis":"noise_won"},"attributes_selected":false},
        {"rule_id":34,"group_id":19,"group_name":"流程","priority":80,"matched_at":1797206402,"action_types":["itsm"],"suppressed_actions":{}}
      ]
    }
  }
}
```

| 核对项 | 展示结果 |
| --- | --- |
| 告警分派 | 组 17 选择告警组 30，不再列策略组 20、21。组 19 的流程 42 仍然生效，即使关联组数组为空 |
| 属性与时间 | 组 17 两行共用 `matched_at`，与整轮 `evaluated_at` 不同。规则 31 入选属性层，规则 33 未入选。最终级别以顶层 `severity:1` 为准 |
| AI 分析 | 组 18 的 AI 被拦截，原因是 `noise_won`。此处 `ai_analysis:null` 不能解释成沿用默认分析 |
| 标记为噪声 | 组 17 仅拦截 AI，分派方向因 `ordinary_at_same_priority` 放行。该组部分生效，不计入噪声卡的全部未生效组数 |

<a id="d2"></a>
### D2 · 告警流转记录

**POST `/fta/alert/v2/alert/log/`** · `alert_v2.listAlertLog`。`operate:[]` 表示不限制类型。显式传白名单时，须在原数组、筛选项和展示映射中补上 `DISPATCH_NOISE`，保留其他类型及节点过滤。下例只筛分派相关记录。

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
| `operate="ACTION"` 且 `action_plugin_type="assign"` | 首次非标噪分派可在记录同级带 `dispatch_evaluation.{status,evaluated_at,matched_rules,dispatch_result}`，命中行可有 `matched_at`、`attributes_selected`。旧记录和重试可能缺少。普通通知来源只读 D1 的 `notification`。此处 `action_id` 可能是时间戳，不可查 D3 |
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
### D3 · 普通通知任务

**GET `/fta/alert/v2/action/detail/sub_actions/`** · `alert_v2.subActionDetail` · Query 必填 `bk_biz_id: int` 和 `parent_action_id: string`。只使用 D2 普通通知流水中的父任务 ID，不能用告警 ID、分派时间戳或标噪日志 ID。

仅当 D2 的 `operate="ACTION"` 且 `action_plugin_type="notice"` 时，用 `String(item.action_id)` 调用 `subActionDetail({ bk_biz_id, parent_action_id })`。例如 D1 第一份示例中的低组普通通知被拦截，无需为这条被压制的命中单独请求 D3。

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
<a id="r3-checks"></a>
## 8. 联调与排查

### 8.1 验收清单

下表为 R3 联调预期，需在目标环境逐项核对。模板和本地测试不能代替真实请求及送达验证。

| 场景 | 预期与核对位置 |
| --- | --- |
| 一条告警同时命中 [完整草稿](#draft-v2)的两行和低优先级组的普通通知 | A5-v2 高组 `alerts_count=2`，低组为 0。低组通知仍在 `suppressed_alerts`，`suppressed_actions.notice=noise_won`。按告警 ID 去重只有 1 条，AI 生效，分派被拦。模拟不创建任务 |
| 保存并验证上例 | A6-v2 返回 ID 数组。回读确认原 ID、新行、告警群、故障群、单向勾选和备注。用同条件新告警在 D1 展开低组被压制原因，在 D2 查标噪。旧告警保持原快照 |
| 同级普通通知与双向噪声，另有低级 AI | 普通通知生效，最终只拦 `ai`。噪声行的 `suppressed_noise_scopes.dispatch=ordinary_at_same_priority`。新标噪不禁用手工操作 |
| 纯 AI、仅拦 AI、仅拦分派及同级多条 AI | 无普通组的纯 AI、纯噪声可调试保存。未拦方向独立工作。同层两类群分别去重，不补低层群。订阅与策略自带套餐不受定向降噪影响 |
| 未命中但允许策略通知，或仅按规则分派且未命中 | D1 分别核对 `notification.source=strategy` 与 `none`，只有前者列策略组。即使仅命中 AI 也要核对通知来源 |
| 仅 ITSM 或旧空动作接管、只有关注组 | `source=dispatch` 且两组皆空时不展示策略兜底。仅 `follow_groups` 非空时单列关注组 |
| [混合裁决](#d1-mixed) | 组 17 的两行时间一致，分派放行，AI 被拦。组 18 的属性未入选，组 19 流程保留，零生效组仍可展开 |
| 旧告警缺字段或 `history_complete=false` | 不补造组时间、通知来源或未生效总数。方向与 `noise:true` 并存时方向优先。已知裁决仍可展示 |
| 快速切换业务或告警，原规则已修改或删除 | 丢弃前一次对比的迟到响应。保留建档快照，区分现配置已变更、已删除和无权限 |
| 只填一类群、空白、数字、混用旧组或同条标噪加动作 | 阻止调试和提交，定位到行及字段。关闭最后一个动作重新检查普通告警组 |
| 复制历史规则、清空备注、局部编辑和跨组部分失败 | 原 ID 可保留旧 AI 结构，复制需双群。清空备注可回读确认。未改行和组设置不丢，已成功组不重复新增 |
| 无权限、缺版本、请求超时、快照不完整或无回执 | 区分错误、未命中与无配置。保留草稿，写入状态不明先回读，不降级写入。无回执不标成功 |
| 两入口同一业务 | 联合部署时监控与 BKFara 读取相同规则和权限，跨入口保存后回读一致。独立部署时隐藏监控分派入口 |

### 8.2 常见联调问题

| 现象 | 核对位置 |
| --- | --- |
| 规则少于预期 | 新版核对 A1 的组 ID 与各批 A2 返回。旧入口无组过滤时检查 `_meta.count`，不能拿单页数据保存 |
| 新建后退出，组仍存在 | 确认 A3 是否已成功。新版在确认前仅预览，旧入口可先建组再编辑。取消后续提交不自动删除已创建的组 |
| 双群或方向保存后消失 | 对照 A2 原始返回、表单回填、A5-v2 和 A6-v2 的两个请求体以及 A2 回读。两个 POST 中的规则字段应相同 |
| 仅 AI 也被要求选普通组 | 检查 `ruleErrors`、普通通知和 ITSM 开关，以及空 `actions` 是否被误填默认通知 |
| 只改开关或备注，保存按钮未启用 | 检查 `writeRule` 和变更比较，特别核对 false、空数组、null 与省略的区别。旧入口另查 `RuleData` |
| 调试与旧告警详情不同 | 调试使用历史样本、当前参与模拟的规则和动态分组。详情读取当时的裁决和快照 |
| 只看到告警分派，没有标噪记录 | D2 的 `operate` 非空时需包含 `DISPATCH_NOISE`。检查过滤项、图标和展示映射 |
| 无法获取普通通知执行状态 | D2 只选择 `ACTION` 且插件为 `notice` 的流水。D3 的键来自父任务 ID，不能用告警 ID、标噪 ID 或分派流水时间戳 |
| 候选项缺失 | 核对 B6、B9、B10 的页长，B11、B12 的时间窗及字段分批，B13 只读首个监控项。保留原 ID |
| 只改组名 | 旧列表使用 A4 的 `name`。新版配置页将 `group_name` 与完整草稿一起提交 A5-v2 和 A6-v2 |

### 8.3 依据与验证范围

| 证据 | 已核对的内容 |
| --- | --- |
| 协议来源 | 2026-12-18《告警分派、AI 分析与降噪 · 前端 API 入参与返回字段》R3。原稿第 2–5 节对应本文第 3–6 节，第 6–7 节对应 D1–D3，第 8 节对应错误与验收清单 |
| 配置页 | 对照 Vue3 告警治理的真实接口、字段转换、校验和保存流程。两条 v2 POST 已注册。旧分派入口保留原调用，不能由此推定旧编辑器会写入新字段 |
| 详情页 | 已有 D1、D2、D3 请求绑定。R3 详情页签、组时间、通知来源和流水筛选为对接要求。`fetchAlarmDetail` 的空结果不能直接解释成未命中，接入时需保留失败类型 |
| 旧入口参考 | 旧版曾只读观察列表、新建弹窗及配置页的 A1、A2、B1–B12、C12。本次按 R3 和源码核对，旧观察不作为新版后端验收依据 |
| 验证范围 | 文档使用占位模板及隔离示例。未验证目标环境的部署、线上写入、真实裁决或通知送达。配置页历史命中列表、独立 BKFara 页面及详情改造另行验收 |

### 8.4 前端与服务端源码定位

| 主题 | 阅读入口 |
| --- | --- |
| 告警治理 | [主站路由](../src/monitor-pc/router/manager/alarm-governance.ts) · [业务与权限](../src/trace/pages/alarm-governance/store/governance.ts) · [接口调用](../src/trace/pages/alarm-governance/services/real.ts) · [目录与错误解析](../src/trace/pages/alarm-governance/services/source.ts) |
| 字段与调试 | [接口字段](../src/trace/pages/alarm-governance/typings/api.ts) · [转换](../src/trace/pages/alarm-governance/transform.ts) · [表单校验](../src/trace/pages/alarm-governance/utils/rules.ts) · [裁决展示](../src/trace/pages/alarm-governance/components/result-table.tsx) |
| 编辑与回读 | [控制流程](../src/trace/pages/alarm-governance/hooks/use-workflow.ts) · [整组保存](../src/trace/pages/alarm-governance/services/save.ts) · [前端回归用例](../tests/alarm-governance.test.cjs) |
| 旧分派入口 | [列表](../src/monitor-pc/pages/alarm-dispatch/alarm-dispatch.tsx) · [编辑器](../src/monitor-pc/pages/alarm-dispatch/alarm-dispatch-config.tsx) · [调试侧栏](../src/monitor-pc/pages/alarm-dispatch/components/debugging-result.tsx) · [RuleData.getSubmitParams](../src/monitor-pc/pages/alarm-dispatch/typing/index.ts) |
| 条件候选 | [治理与 AI 设置的共用查询](../src/trace/hooks/use-match-rule-fields.ts) · [旧版策略维度](../src/monitor-pc/pages/alarm-dispatch/typing/condition.ts) · [旧版条件选择器](../src/monitor-pc/pages/alarm-dispatch/components/common-condition-new.tsx) |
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

B1、B2 用于告警组和流程名称，B3–B14 供条件选择、候选查询和补充维度使用。除特别注明外，均带 `bk_biz_id: int`。旧页初始化可请求 B1–B12，新版根据权限和需要加载。联调时以各入口实际调用为准。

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
| B2 插件 | `plugin_id: int`、`plugin_name: string`、`plugin_type: string 或 null` | `plugin_id` 用于 C7–C9。新版按 `itsm`、`itsmv4` 筛选流程，提交动作统一为 `itsm`。当前流程停用不改变历史裁决 |
| B2 统计 | `strategy_count/execute_count: int`、`edit_allowed/delete_allowed: boolean` | 关联策略数、近 7 天执行次数及操作可用性。告警治理调用 `listActionConfig` 时传 `with_advance_fields=no`，不依赖统计字段 |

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

C1–C10 是旧分派入口的关联侧栏依赖，默认带当前 `bk_biz_id: int`。C11–C13 的作用域单独说明。新版加载治理规则时也用 C12 检查当前业务权限。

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
| C2 群列表 | C1 含 `channel=bkchat` 时调用，传业务 ID | `{id: string, name: string}[]`。标识由通知方式、竖线和原 ID 拼成，名称含群名及触发器名。此复合 ID 不能填入 两类 AI 群数组 |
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
| C12 权限判断 | 告警治理初始化和切换业务时批量查询规则查看、管理及告警组查看权限。旧入口可根据权限缓存补查不同子集 | `{action_id: string, is_allowed: boolean}[]`，逐个动作判定，缺少告警组查看权限时跳过 B1 |
| C13 权限详情 | 套餐允许编辑但当前账号缺相应权限时点击编辑，Body `action_ids: string[]` 通常含 `manage_rule_v2` | `apply_url: string` 为申请地址，`authority_list: object` 为 IAM 申请信息，含 `system`、`actions[].id/name` 和 `related_resource_types[]`。查询本身不提交申请 |

C12、C13 传 `bk_biz_id: int` 或 `space_uid: string`，非空的 `space_uid` 优先解析为业务。告警治理先解析业务，再显式传入 `bk_biz_id`。C12 请求如下。

```text
{"bk_biz_id": {{业务ID}}, "action_ids": ["view_rule_v2", "manage_rule_v2", "view_notify_team_v2"]}
```

**用户显示名组件的外部依赖**。多租户或禁用 ESB 且用户服务、租户配置可用时，更新人等展示使用独立用户服务。单用户 GET `/api/v3/open-web/tenant/users/{id}/display_info/` 取 `data.display_name: string`。多用户组件还支持 GET `/api/v3/open-web/tenant/users/-/display_info/`，Query `bk_usernames: string` 逗号分隔，取 `data[].bk_username/display_name`。组件可复用缓存，配置缺失时可直接显示原标识。这两个地址使用用户服务基址，不计入本文的监控 API 数量。

<a id="legacy"></a>
<a id="unused"></a>
## 11. 迁移附录 · 旧版入口和其他模型操作

本节仅供排查现有调用。**告警治理的调试和整组保存只使用第 5、6 节**。版本缺失、接口不可用或回读异常时保留草稿并提示，禁止自动把新字段交给旧版或单条 PATCH。

### 11.1 两个旧版入口

**POST `/fta/assign/rule_operate/match_debug/`** · `assign.matchDebug` · 源码与已有测试用例核对，未在线上发起。

迁移至 [A5-v2](#a5-v2)。原编辑器主要展示 `alerts` 和命中次数。新版还需分别读取完全压制、部分压制、每条规则生效方向与整条告警最终结果。旧全局噪声的 `noise=true` 不能用于判断新版结果的实际阻断方向。

**POST `/fta/assign/rule_operate/batch_update/`** · `assign.batchUpdate` · 源码与已有测试用例核对，未在线上写入。

迁移至 [A6-v2](#a6-v2)。旧版已经按组替换，旧 AI 接收组用整数 ID，不能直接转为企微群字符串。保留旧规则与关闭配置的区别见 [4.4](#config-v2)。

### 11.2 未用于 v2 整组保存的其他模型接口

旧入口可沿用 PATCH 启停普通旧规则。新版列表启停和删除单条规则均走 A5-v2、A6-v2。A8、A9 两个 GET 已纳入主流程，其余模型写接口列在下表备查。

| 方法和路径 | 前端函数 | 作用与主要参数 |
| --- | --- | --- |
| PUT `/fta/assign/rule_groups/{pk}/` | `updateAssignGroup` | 按组 ID 更新组属性，使用 `name`、`bk_biz_id` 等组字段 |
| POST `/fta/assign/rules/` | `createAssignRule` | 新建单条规则，Body 在规则字段中包含 `bk_biz_id` 和 `assign_group_id` |
| PUT `/fta/assign/rules/{pk}/` | `updateAssignRule` | 按规则 ID 更新，使用单条规则模型和必填条件 |
| PATCH `/fta/assign/rules/{pk}/` | `partialUpdateAssignRule` | 按规则 ID 局部更新，显式提交的动作数组整体替换 |
| DELETE `/fta/assign/rules/{pk}/` | `destroyAssignRule` | 按规则 ID 删除单条，区别于 A7 删组 |

### 11.3 旧分派页本地操作

列表搜索、排序、折叠和分批渲染在浏览器内完成。搜索框匹配告警组名称、规则组 ID、追加标签的键、值或键值对。路由 `groupName`、`group_id` 用来预填搜索，后者优先。配置页的查找替换、统一设置、批量启停、撤销和删除行先改本地草稿，旧页通过 `assign.batchUpdate` 保存，新版不提供这些旧工具。

CSV 导出使用当前表格的告警组、匹配规则、通知升级、流程、等级调整、追加标签和状态七列。导入要求当前语言的列头及顺序一致，解析后追加为新行。CSV 不含规则 ID、`dispatch_config` 和 `user_type`，无法完整往返扩展配置。导入前须提示丢失风险，不能当作新版的整组备份。导入导出没有文件上传或下载 API。
