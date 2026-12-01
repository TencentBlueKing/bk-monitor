# 原始日志展示与交互

[返回总览](../README.md) · [测试用例](../测试用例/RESULT.md) · [流程图源](../流程图/RESULT.mmd)

## 职责与入口

搜索响应/行缓存 → 结果面板 → 虚拟行与单元格 → 展开/复制/排序等交互。

入口：`检索结果原始日志页签`。

前置条件：已登录，使用专用测试业务；菜单及资源权限可用。`packages/web-v1/**` 不属于本模块范围。

## 数据流与业务关系

```mermaid
flowchart LR
  N0["搜索响应/行缓存"]
  N1["结果面板"]
  N2["虚拟行与单元格"]
  N3["展开/复制/排序等交互"]
  N0 --> N1
  N1 --> N2
  N2 --> N3
```

图为基于下列源码的模块级关系归纳；箭头表示数据/业务先后关系，不等于每个节点之间都有直接函数调用。具体调用见[关键交互图](../流程图/关键交互.md)。

## 功能与验证要点

### LOG-RESULT-001 结果总数、空态与分页

- 功能路径：查询固定日志集，滚动加载下一批，核对总数和稳定行标识。
- 输出与验收预期：总数不被当前页行数替代；追加批次不重复、不丢行。
- 异常/边界：先有数据后查询不存在的关键词；预期：空结果替换旧数据，页游标与加载状态重置。
- 优先级：P0；数据集：`DATA-LOG`。
- 用例：[TC-RESULT-001-N](../测试用例/RESULT.md#tc-result-001-n)、[TC-RESULT-001-E](../测试用例/RESULT.md#tc-result-001-e)。

### LOG-RESULT-002 字段展示和 JSON 展开

- 功能路径：展示嵌套对象、数组、大整数及多行日志，展开完整行。
- 输出与验收预期：结构与原值一致，大整数不丢精度，展开不改变其他行。
- 异常/边界：缺少常用字段或字段元数据时查看同批日志；预期：仍可查看真实字段/原始内容，不整行空白或把另一行缓存当成本行。
- 优先级：P0；数据集：`DATA-LOG`。
- 用例：[TC-RESULT-002-N](../测试用例/RESULT.md#tc-result-002-n)、[TC-RESULT-002-E](../测试用例/RESULT.md#tc-result-002-e)。

### LOG-RESULT-003 复制与划词检索

- 功能路径：复制含换行、引号和特殊字符的日志，再划词添加到搜索。
- 输出与验收预期：复制结果保持可读原文，条件符合所选字段和值。
- 异常/边界：对嵌套字段和含 HTML 字样的日志重复操作；预期：不执行日志中的 HTML；字段定位及转义正确，不污染页面。
- 优先级：P1；数据集：`DATA-LOG`。
- 用例：[TC-RESULT-003-N](../测试用例/RESULT.md#tc-result-003-n)、[TC-RESULT-003-E](../测试用例/RESULT.md#tc-result-003-e)。

### LOG-RESULT-004 列宽、行高、固定列与滚动

- 功能路径：调整列宽、换行和固定列，滚动到末端再回首行。
- 输出与验收预期：表头与行对齐，滚动区域正确，可读内容不因布局丢失。
- 异常/边界：浏览器缩放和窗口收窄，快速拖动列宽；预期：最终布局可用，滚动高度随行高重算，无持续空白区域。
- 优先级：P1；数据集：`DATA-LARGE`。
- 用例：[TC-RESULT-004-N](../测试用例/RESULT.md#tc-result-004-n)、[TC-RESULT-004-E](../测试用例/RESULT.md#tc-result-004-e)。

### LOG-RESULT-005 排序及页签状态

- 功能路径：按时间排序后切聚类、图表，再回原始日志。
- 输出与验收预期：排序字段/方向与请求一致，tab 被写回 URL；非聚类页不遗留 clusterParams。
- 异常/边界：排序 A 慢响应后发起排序 B；预期：展示 B 的结果，loading 正常结束，不被 A 覆盖。
- 优先级：P0；数据集：`DATA-LOG`。
- 用例：[TC-RESULT-005-N](../测试用例/RESULT.md#tc-result-005-n)、[TC-RESULT-005-E](../测试用例/RESULT.md#tc-result-005-e)。

## 源码与接口

- [src/views/retrieve-v3/search-result/index.tsx](../../src/views/retrieve-v3/search-result/index.tsx#L27)
- [src/views/retrieve-v2/search-result-panel/index.vue](../../src/views/retrieve-v2/search-result-panel/index.vue#L1)
- [src/views/retrieve-v2/search-result-panel/log-result/log-rows.tsx](../../src/views/retrieve-v2/search-result-panel/log-result/log-rows.tsx#L26)
- [src/views/retrieve-v2/search-result-panel/log-result/row-render.tsx](../../src/views/retrieve-v2/search-result-panel/log-result/row-render.tsx#L26)
- [src/store/actions/retrieve-search-actions.js](../../src/store/actions/retrieve-search-actions.js#L5)

服务声明见[接口清单](../清单/接口声明.json)。本模块涉及服务命名空间：`retrieve`。需以调用处 data/query/params 和接口响应为准；服务声明本身不证明请求已发生。

## 回归边界

涉及查询、字段或空间状态时，同时执行 APP、QUERY、RESULT、SHARED 的 P0 用例。菜单隐藏、第三方服务不可用及条件编译未启用分别记录为配置条件或阻塞；不得静默从覆盖分母中移除。上述预期尚未经产品实测。

## 检索结果细节补充

新增[46个控件/分支细项与85条模式用例](../验证方案/检索结果自测.md)，包括Origin/Table、行号、换行、JSON深度、空字段、DateNano、四种展开、排序与异步状态。旧条目作为主流程总览保留。
