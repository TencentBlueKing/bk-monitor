# 检索条件、索引与时间

[返回总览](../README.md) · [测试用例](../测试用例/QUERY.md) · [流程图源](../流程图/QUERY.mmd)

## 职责与入口

用户输入/URL → 查询编译与条件归一化 → buildRetrieveParams → 请求分派 → 结果及趋势刷新。

入口：`/#/retrieve/:indexId?`。

前置条件：已登录，使用专用测试业务；菜单及资源权限可用。`packages/web-v1/**` 不属于本模块范围。

## 数据流与业务关系

```mermaid
flowchart LR
  N0["用户输入/URL"]
  N1["查询编译与条件归一化"]
  N2["buildRetrieveParams"]
  N3["请求分派"]
  N4["结果及趋势刷新"]
  N0 --> N1
  N1 --> N2
  N2 --> N3
  N3 --> N4
```

图为基于下列源码的模块级关系归纳；箭头表示数据/业务先后关系，不等于每个节点之间都有直接函数调用。具体调用见[关键交互图](../流程图/关键交互.md)。

## 功能与验证要点

### LOG-QUERY-001 单索引与联合检索

- 功能路径：先选择索引 A 查询，再选 A+B 联合检索。
- 输出与验收预期：单索引与联合请求模式、索引列表及结果来源一致，不漏掉 B。
- 异常/边界：从联合切回单索引并刷新地址；预期：联合标记及多余索引被更新，结果只来自当前单索引。
- 优先级：P0；数据集：`DATA-LOG`。
- 用例：[TC-QUERY-001-N](../测试用例/QUERY.md#tc-query-001-n)、[TC-QUERY-001-E](../测试用例/QUERY.md#tc-query-001-e)。

### LOG-QUERY-002 UI 条件及操作符

- 功能路径：添加 service=api、status=500 条件，修改为排除，再删除一项。
- 输出与验收预期：addition 与操作符反映界面条件，结果满足已选条件，重复添加不产生意外重复。
- 异常/边界：添加值为 0、false、空字符串及含引号/反斜杠的值；预期：合法值不会因真假判断丢失，特殊字符语义保持；不能转换的输入明确报错。
- 优先级：P0；数据集：`DATA-LOG`。
- 用例：[TC-QUERY-002-N](../测试用例/QUERY.md#tc-query-002-n)、[TC-QUERY-002-E](../测试用例/QUERY.md#tc-query-002-e)。

### LOG-QUERY-003 查询语句模式与编译

- 功能路径：切换 UI/语句模式，输入 service:api 并查询，比较界面及请求。
- 输出与验收预期：语句模式保留 keyword 并使用相应 search_mode；UI 模式从结构化条件构造请求。
- 异常/边界：输入未闭合引号、转义字符、括号组合及空白查询；预期：错误不会使编辑器崩溃；空查询按默认语义处理；不静默扩大查询范围。
- 优先级：P0；数据集：`DATA-LOG`。
- 用例：[TC-QUERY-003-N](../测试用例/QUERY.md#tc-query-003-n)、[TC-QUERY-003-E](../测试用例/QUERY.md#tc-query-003-e)。

### LOG-QUERY-004 绝对时间及时区

- 功能路径：选择 DATA-LOG 固定时间窗，在 Asia/Shanghai 与 UTC 下查看同一时刻。
- 输出与验收预期：请求时间代表同一时间区间，时区用于展示与分桶，不产生八小时偏移。
- 异常/边界：窗口缩到单条日志的前后边界，再切回原窗口；预期：边界行为与后端约定一致且记录；恢复窗口后总数恢复。
- 优先级：P0；数据集：`DATA-LOG`。
- 用例：[TC-QUERY-004-N](../测试用例/QUERY.md#tc-query-004-n)、[TC-QUERY-004-E](../测试用例/QUERY.md#tc-query-004-e)。

### LOG-QUERY-005 主机与容器范围过滤

- 功能路径：通过 IP/拓扑选择器选择 host-a，再换另一节点查询。
- 输出与验收预期：ip_chooser/host_scopes 对应所选范围，不遗漏业务标识。
- 异常/边界：选择动态分组或空节点并切换业务；预期：无目标有明确提示或空结果，不把旧业务主机带入新请求。
- 优先级：P1；数据集：`DATA-LOG`。
- 用例：[TC-QUERY-005-N](../测试用例/QUERY.md#tc-query-005-n)、[TC-QUERY-005-E](../测试用例/QUERY.md#tc-query-005-e)。

### LOG-QUERY-006 搜索历史和 URL 分享前置状态

- 功能路径：执行两组不同条件，恢复第一条历史并刷新 URL。
- 输出与验收预期：索引、时间、条件与对应历史一致，不仅恢复输入文案。
- 异常/边界：从浏览器后退/前进恢复条件；预期：路由与 Store 条件一致，不能显示新 URL 配旧结果。
- 优先级：P1；数据集：`DATA-LOG`。
- 用例：[TC-QUERY-006-N](../测试用例/QUERY.md#tc-query-006-n)、[TC-QUERY-006-E](../测试用例/QUERY.md#tc-query-006-e)。

### LOG-QUERY-007 自动刷新

- 功能路径：切换刷新周期，观察相对时间推进和定时重新查询。
- 输出与验收预期：周期按毫秒建定时器；每次用当前相对时间重算 start/end 并触发 AUTO_REFRESH。
- 异常/边界：关闭刷新、切换周期或离开页面；预期：off 清除定时器；切换周期只保留新周期；离页不残留旧定时器。
- 优先级：P0；数据集：`DATA-LOG`。
- 用例：[TC-QUERY-007-N](../测试用例/QUERY.md#tc-query-007-n)、[TC-QUERY-007-E](../测试用例/QUERY.md#tc-query-007-e)。

### LOG-QUERY-008 检索更多菜单采集详情

- 功能路径：在外部版、场景模式、联合检索和新旧日志管理下检查更多>采集详情。
- 输出与验收预期：外部/场景/联合不显示更多；显示时按索引来源带 collectorId/typeKey/indexSetId 跳转。
- 异常/边界：无采集来源或开关关闭；预期：无采集来源不出现采集详情；参数不串到错误管理页。
- 优先级：P1；数据集：`DATA-LOG`。
- 用例：[TC-QUERY-008-N](../测试用例/QUERY.md#tc-query-008-n)、[TC-QUERY-008-E](../测试用例/QUERY.md#tc-query-008-e)。

### LOG-QUERY-009 旧版检索页面

- 功能路径：点击回到旧版后检查加载、空间同步、导出和切回新版。
- 输出与验收预期：iframe 加载旧应用；空间和路由通过 postMessage 同步；导出由父页触发；切回写 v3 并 reload。
- 异常/边界：资源校验失败或 iframe 报错；预期：失败展示错误而不是空白成功；切回新版不残留 v1 状态。
- 优先级：P1；数据集：`DATA-LOG`。
- 用例：[TC-QUERY-009-N](../测试用例/QUERY.md#tc-query-009-n)、[TC-QUERY-009-E](../测试用例/QUERY.md#tc-query-009-e)。

## 源码与接口

- [src/views/retrieve-v3/search-bar/index.tsx](../../src/views/retrieve-v3/search-bar/index.tsx#L27)
- [src/views/retrieve-v3/use-app-init.tsx](../../src/views/retrieve-v3/use-app-init.tsx#L26)
- [src/store/services/retrieve-query.service.js](../../src/store/services/retrieve-query.service.js#L5)
- [src/store/actions/query-condition-actions.js](../../src/store/actions/query-condition-actions.js#L5)
- [src/store/url-resolver.ts](../../src/store/url-resolver.ts#L27)
- [src/hooks/log-query-compiler/compiler.ts](../../src/hooks/log-query-compiler/compiler.ts#L8)

服务声明见[接口清单](../清单/接口声明.json)。本模块涉及服务命名空间：`retrieve`、`indexSet`、`union-search`。需以调用处 data/query/params 和接口响应为准；服务声明本身不证明请求已发生。

## 回归边界

涉及查询、字段或空间状态时，同时执行 APP、QUERY、RESULT、SHARED 的 P0 用例。菜单隐藏、第三方服务不可用及条件编译未启用分别记录为配置条件或阻塞；不得静默从覆盖分母中移除。上述预期尚未经产品实测。

## 控件与状态细节

本模块已补充[19个细项](模块细节/QUERY.md)与[38条样本用例](../测试用例/模块细节/QUERY.md)。上方保留业务主流程索引；细节断言及证据以新增章节为准。
