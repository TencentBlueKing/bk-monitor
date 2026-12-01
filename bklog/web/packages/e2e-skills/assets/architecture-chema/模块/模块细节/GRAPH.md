# GRAPH：控件与状态细节

[全模块自测入口](../../验证方案/全模块自测.md)

本页包含7个细项、13条样本用例。源码行为与验收契约分开：下述行为来自指定符号，预期是待实测目标；含“契约”的异常项不表示代码已经保证。

## 操作与状态关系

这是业务状态关系归纳，不是完整函数调用图。

```mermaid
flowchart LR
  N0["查询和时间窗"]
  N1["SQL结果字段"]
  N2["图形与轴校验"]
  N3["缩放及表格"]
  N0 --> N1
  N1 --> N2
  N2 --> N3
  N2 --> E["校验失败或请求异常"]
  E --> N1
  N3 --> X["取消 离页或切作用域"]
```

## LOG-GRAPH-D-001 · 各图形的轴配置门槛

饼图需x+y，数值图需y，其他非表格需x或dimensions且有y。

- 类型：atomic；上级总览：LOG-GRAPH-002；优先级：P1。
- 具体分支：`getChartConfigValidate()`。
- 源码：[src/views/retrieve-v2/search-result-panel/graph-analysis/index.tsx:478](../../../src/views/retrieve-v2/search-result-panel/graph-analysis/index.tsx#L478)。
- 用例：[TC-GRAPH-D-001-01](../../测试用例/模块细节/GRAPH.md#tc-graph-d-001-01)、[TC-GRAPH-D-001-02](../../测试用例/模块细节/GRAPH.md#tc-graph-d-001-02)。

## LOG-GRAPH-D-002 · SQL结果字段变化后的轴清理

从新结果字段中筛选有效轴配置。

- 类型：atomic；上级总览：LOG-GRAPH-002；优先级：P0。
- 具体分支：`setDefaultFieldSettings(`。
- 源码：[src/views/retrieve-v2/search-result-panel/graph-analysis/index.tsx:605](../../../src/views/retrieve-v2/search-result-panel/graph-analysis/index.tsx#L605)。
- 用例：[TC-GRAPH-D-002-01](../../测试用例/模块细节/GRAPH.md#tc-graph-d-002-01)、[TC-GRAPH-D-002-02](../../测试用例/模块细节/GRAPH.md#tc-graph-d-002-02)。

## LOG-GRAPH-D-003 · SQL错误与空态区分

SQL错误状态与结果变更分别处理。

- 类型：atomic；上级总览：LOG-GRAPH-002；优先级：P1。
- 具体分支：`handleSqlQueryError(`。
- 源码：[src/views/retrieve-v2/search-result-panel/graph-analysis/index.tsx:283](../../../src/views/retrieve-v2/search-result-panel/graph-analysis/index.tsx#L283)。
- 用例：[TC-GRAPH-D-003-01](../../测试用例/模块细节/GRAPH.md#tc-graph-d-003-01)、[TC-GRAPH-D-003-02](../../测试用例/模块细节/GRAPH.md#tc-graph-d-003-02)。

## LOG-GRAPH-D-004 · 高级配置与图表/表格切换

画布类型与配置面板可独立切换。

- 类型：atomic；上级总览：LOG-GRAPH-002；优先级：P1。
- 具体分支：`handleCanvasTypeChange(`。
- 源码：[src/views/retrieve-v2/search-result-panel/graph-analysis/index.tsx:448](../../../src/views/retrieve-v2/search-result-panel/graph-analysis/index.tsx#L448)。
- 用例：[TC-GRAPH-D-004-01](../../测试用例/模块细节/GRAPH.md#tc-graph-d-004-01)、[TC-GRAPH-D-004-02](../../测试用例/模块细节/GRAPH.md#tc-graph-d-004-02)。

## LOG-GRAPH-D-005 · 趋势缩放查询与双击恢复

缩放事件防抖更新时间窗口；双击另有恢复入口。

- 类型：atomic；上级总览：LOG-GRAPH-001；优先级：P0。
- 具体分支：`const handleDataZoom`。
- 源码：[src/hooks/use-trend-chart.ts:579](../../../src/hooks/use-trend-chart.ts#L579)。
- 用例：[TC-GRAPH-D-005-01](../../测试用例/模块细节/GRAPH.md#tc-graph-d-005-01)、[TC-GRAPH-D-005-02](../../测试用例/模块细节/GRAPH.md#tc-graph-d-005-02)。

## LOG-GRAPH-D-006 · 趋势桶边界与tooltip时间

提示以桶起点加interval秒形成范围。

- 类型：atomic；上级总览：LOG-GRAPH-001；优先级：P0。
- 具体分支：`const startTimestamp = params[0].value[0]`。
- 源码：[src/hooks/use-trend-chart.ts:529](../../../src/hooks/use-trend-chart.ts#L529)。
- 用例：[TC-GRAPH-D-006-01](../../测试用例/模块细节/GRAPH.md#tc-graph-d-006-01)、[TC-GRAPH-D-006-02](../../测试用例/模块细节/GRAPH.md#tc-graph-d-006-02)。

## LOG-GRAPH-D-007 · 图表resize与资源释放

页面卸载应释放ResizeObserver。

- 类型：atomic；上级总览：LOG-GRAPH-003；优先级：P1。
- 具体分支：`destoyResizeObserve()`。
- 源码：[src/views/retrieve-v2/search-result-panel/graph-analysis/index.tsx:680](../../../src/views/retrieve-v2/search-result-panel/graph-analysis/index.tsx#L680)。
- 用例：[TC-GRAPH-D-007-01](../../测试用例/模块细节/GRAPH.md#tc-graph-d-007-01)。

## LOG-GRAPH-D-008 · SQL 停止格式化与全屏预览

停止走 AbortController；格式化用 sql-formatter；全屏用 screenfull。

- 类型：atomic；上级总览：LOG-GRAPH-002；优先级：P1。
- 具体分支：`handleStopBtnClick`。
- 源码：[src/views/retrieve-v2/search-result-panel/graph-analysis/sql-editor/index.tsx:182](../../../../src/views/retrieve-v2/search-result-panel/graph-analysis/sql-editor/index.tsx#L182)。
- 用例：[TC-GRAPH-D-008-01](../../测试用例/模块细节/GRAPH.md#tc-graph-d-008-01)、[TC-GRAPH-D-008-02](../../测试用例/模块细节/GRAPH.md#tc-graph-d-008-02)。

## LOG-GRAPH-D-009 · 图表表格搜索分页与字段标签

表格本地正则搜索加分页；隐藏字段控制列。

- 类型：atomic；上级总览：LOG-GRAPH-002；优先级：P1。
- 具体分支：`filterTableData`。
- 源码：[src/views/retrieve-v2/search-result-panel/graph-analysis/chart/index.tsx:208](../../../../src/views/retrieve-v2/search-result-panel/graph-analysis/chart/index.tsx#L208)。
- 用例：[TC-GRAPH-D-009-01](../../测试用例/模块细节/GRAPH.md#tc-graph-d-009-01)、[TC-GRAPH-D-009-02](../../测试用例/模块细节/GRAPH.md#tc-graph-d-009-02)。
