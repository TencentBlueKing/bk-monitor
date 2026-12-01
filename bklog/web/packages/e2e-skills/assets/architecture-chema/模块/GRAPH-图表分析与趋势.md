# 图表分析与趋势

[返回总览](../README.md) · [测试用例](../测试用例/GRAPH.md) · [流程图源](../流程图/GRAPH.mmd)

## 职责与入口

搜索条件 → 分桶或 SQL 生成 → 统计查询 → 图表 → 导出或保存仪表盘。

入口：`检索页趋势及图表分析页签`。

前置条件：已登录，使用专用测试业务；菜单及资源权限可用。`packages/web-v1/**` 不属于本模块范围。

## 数据流与业务关系

```mermaid
flowchart LR
  N0["搜索条件"]
  N1["分桶或 SQL 生成"]
  N2["统计查询"]
  N3["图表"]
  N4["导出或保存仪表盘"]
  N0 --> N1
  N1 --> N2
  N2 --> N3
  N3 --> N4
```

图为基于下列源码的模块级关系归纳；箭头表示数据/业务先后关系，不等于每个节点之间都有直接函数调用。具体调用见[关键交互图](../流程图/关键交互.md)。

## 功能与验证要点

### LOG-GRAPH-001 趋势分桶与刷新

- 功能路径：查询固定窗口后改变时间和过滤条件，检查趋势桶及数量。
- 输出与验收预期：桶与主查询范围一致，无旧条件趋势残留。
- 异常/边界：快速缩放/切页签，旧图请求晚返回；预期：最终趋势对应最新条件，空数据不沿用旧桶。
- 优先级：P0；数据集：`DATA-LOG`。
- 用例：[TC-GRAPH-001-N](../测试用例/GRAPH.md#tc-graph-001-n)、[TC-GRAPH-001-E](../测试用例/GRAPH.md#tc-graph-001-e)。

### LOG-GRAPH-002 SQL 图表分析

- 功能路径：用 service 分组统计，查看生成 SQL 并执行图表查询。
- 输出与验收预期：生成条件保留索引和时间，统计值与样例一致。
- 异常/边界：输入非法 SQL 或返回空结果；预期：给出查询错误/空态，不能继续显示上一次成功图表。
- 优先级：P1；数据集：`DATA-LOG`。
- 用例：[TC-GRAPH-002-N](../测试用例/GRAPH.md#tc-graph-002-n)、[TC-GRAPH-002-E](../测试用例/GRAPH.md#tc-graph-002-e)。

### LOG-GRAPH-003 图表导出与保存仪表盘

- 功能路径：导出当前聚合结果，选择测试仪表盘保存图表。
- 输出与验收预期：导出值与当前查询一致，保存目标和图表配置正确。
- 异常/边界：目标无权限或保存接口失败；预期：不提示保存成功，不把图保存到默认的其他目录。
- 优先级：P1；数据集：`DATA-RESOURCE`。
- 用例：[TC-GRAPH-003-N](../测试用例/GRAPH.md#tc-graph-003-n)、[TC-GRAPH-003-E](../测试用例/GRAPH.md#tc-graph-003-e)。

## 源码与接口

- [src/hooks/use-trend-chart.ts](../../src/hooks/use-trend-chart.ts#L26)
- [src/views/retrieve-v2/search-result-panel/graph-analysis/index.tsx](../../src/views/retrieve-v2/search-result-panel/graph-analysis/index.tsx#L27)
- [src/services/graph-analysis.js](../../src/services/graph-analysis.js#L27)
- [src/services/dashboard.js](../../src/services/dashboard.js#L2)

服务声明见[接口清单](../清单/接口声明.json)。本模块涉及服务命名空间：`retrieve`、`graph-analysis`、`dashboard`。需以调用处 data/query/params 和接口响应为准；服务声明本身不证明请求已发生。

## 回归边界

涉及查询、字段或空间状态时，同时执行 APP、QUERY、RESULT、SHARED 的 P0 用例。菜单隐藏、第三方服务不可用及条件编译未启用分别记录为配置条件或阻塞；不得静默从覆盖分母中移除。上述预期尚未经产品实测。

## 控件与状态细节

本模块已补充[9个细项](模块细节/GRAPH.md)与[17条样本用例](../测试用例/模块细节/GRAPH.md)。上方保留业务主流程索引；细节断言及证据以新增章节为准。
