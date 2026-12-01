# INTEGRATION：控件与状态细节

[全模块自测入口](../../验证方案/全模块自测.md)

本页包含8个细项、16条样本用例。源码行为与验收契约分开：下述行为来自指定符号，预期是待实测目标；含“契约”的异常项不表示代码已经保证。

## 操作与状态关系

这是业务状态关系归纳，不是完整函数调用图。

```mermaid
flowchart LR
  N0["宿主或AI入口"]
  N1["上下文和时间"]
  N2["会话或检索请求"]
  N3["回填及边界页面"]
  N0 --> N1
  N1 --> N2
  N2 --> N3
  N2 --> E["校验失败或请求异常"]
  E --> N1
  N3 --> X["取消 离页或切作用域"]
```

## LOG-INTEGRATION-D-001 · AI无流stop异常后重新打开

已知AbortError/空content噪音可忽略，其他错误保留。

- 类型：atomic；上级总览：LOG-INTEGRATION-001；优先级：P0。
- 具体分支：`const isIgnorableAiBluekingError`。
- 源码：[src/global/ai-assitant/index.tsx:115](../../../src/global/ai-assitant/index.tsx#L115)。
- 用例：[TC-INTEGRATION-D-001-01](../../测试用例/模块细节/INTEGRATION.md#tc-integration-d-001-01)、[TC-INTEGRATION-D-001-02](../../测试用例/模块细节/INTEGRATION.md#tc-integration-d-001-02)。

## LOG-INTEGRATION-D-002 · AI已有会话重新解释另一行

已有chatid时先stop再setAiStart新会话。

- 类型：atomic；上级总览：LOG-INTEGRATION-001；优先级：P0。
- 具体分支：`const showAiAssistant`。
- 源码：[src/global/ai-assitant/index.tsx:199](../../../src/global/ai-assitant/index.tsx#L199)。
- 用例：[TC-INTEGRATION-D-002-01](../../测试用例/模块细节/INTEGRATION.md#tc-integration-d-002-01)、[TC-INTEGRATION-D-002-02](../../测试用例/模块细节/INTEGRATION.md#tc-integration-d-002-02)。

## LOG-INTEGRATION-D-003 · AI行值原始类型和mark清理

对象序列化后去mark，真值判断可能跳过0/false。

- 类型：atomic；上级总览：LOG-INTEGRATION-001；优先级：P0。
- 具体分支：`const value = args[comp.key]`。
- 源码：[src/global/ai-assitant/index.tsx:185](../../../src/global/ai-assitant/index.tsx#L185)。
- 用例：[TC-INTEGRATION-D-003-01](../../测试用例/模块细节/INTEGRATION.md#tc-integration-d-003-01)、[TC-INTEGRATION-D-003-02](../../测试用例/模块细节/INTEGRATION.md#tc-integration-d-003-02)。

## LOG-INTEGRATION-D-004 · AI三段请求失败短路

createSession→createSessionContent→chatCompletion依赖前一结果。

- 类型：atomic；上级总览：LOG-INTEGRATION-001；优先级：P0。
- 具体分支：`export const requestAIResult`。
- 源码：[src/global/ai-assitant/ai-request.tsx:176](../../../src/global/ai-assitant/ai-request.tsx#L176)。
- 用例：[TC-INTEGRATION-D-004-01](../../测试用例/模块细节/INTEGRATION.md#tc-integration-d-004-01)、[TC-INTEGRATION-D-004-02](../../测试用例/模块细节/INTEGRATION.md#tc-integration-d-004-02)。

## LOG-INTEGRATION-D-005 · 监控宿主时间范围变更

先重置结果和字段配置，随后请求字段及查询。

- 类型：atomic；上级总览：LOG-INTEGRATION-002；优先级：P0。
- 具体分支：`() => props.timeRange`。
- 源码：[src/views/retrieve-v3/monitor/monitor.tsx:112](../../../src/views/retrieve-v3/monitor/monitor.tsx#L112)。
- 用例：[TC-INTEGRATION-D-005-01](../../测试用例/模块细节/INTEGRATION.md#tc-integration-d-005-01)、[TC-INTEGRATION-D-005-02](../../测试用例/模块细节/INTEGRATION.md#tc-integration-d-005-02)。

## LOG-INTEGRATION-D-006 · 宿主timezone与refreshImmediate

时区更新同时写store和全局时区并重查，refresh单独触发。

- 类型：atomic；上级总览：LOG-INTEGRATION-002；优先级：P1。
- 具体分支：`() => props.timezone`。
- 源码：[src/views/retrieve-v3/monitor/monitor.tsx:129](../../../src/views/retrieve-v3/monitor/monitor.tsx#L129)。
- 用例：[TC-INTEGRATION-D-006-01](../../测试用例/模块细节/INTEGRATION.md#tc-integration-d-006-01)、[TC-INTEGRATION-D-006-02](../../测试用例/模块细节/INTEGRATION.md#tc-integration-d-006-02)。

## LOG-INTEGRATION-D-007 · SDK追踪空组件边界

当前源码模板仅空div且data为空；没有接入表单、配置复制或外部跳转实现。只验证路由边界，不能计为已实现业务能力。

- 类型：boundary；上级总览：LOG-INTEGRATION-004；优先级：P1。
- 具体分支：`data()`。
- 源码：[src/views/manage/trace-track/sdk-track/index.vue:34](../../../src/views/manage/trace-track/sdk-track/index.vue#L34)。
- 用例：[TC-INTEGRATION-D-007-01](../../测试用例/模块细节/INTEGRATION.md#tc-integration-d-007-01)、[TC-INTEGRATION-D-007-02](../../测试用例/模块细节/INTEGRATION.md#tc-integration-d-007-02)。

## LOG-INTEGRATION-D-008 · 采集追踪空组件边界

当前源码模板仅空div且data为空；没有接入表单、配置复制或外部跳转实现。只验证路由边界，不能计为已实现业务能力。

- 类型：boundary；上级总览：LOG-INTEGRATION-003；优先级：P1。
- 具体分支：`data()`。
- 源码：[src/views/manage/trace-track/collection-track/index.vue:34](../../../src/views/manage/trace-track/collection-track/index.vue#L34)。
- 用例：[TC-INTEGRATION-D-008-01](../../测试用例/模块细节/INTEGRATION.md#tc-integration-d-008-01)、[TC-INTEGRATION-D-008-02](../../测试用例/模块细节/INTEGRATION.md#tc-integration-d-008-02)。

## LOG-INTEGRATION-D-009 · AI 输入框自适应高度

按 scrollHeight 调整，最小 24px，并同步搜索栏高度。

- 类型：atomic；上级总览：LOG-INTEGRATION-001；优先级：P2。
- 具体分支：`adjustTextareaHeight`。
- 源码：[src/views/retrieve-v3/search-bar/ai-mode/index.tsx:73](../../../../src/views/retrieve-v3/search-bar/ai-mode/index.tsx#L73)。
- 用例：[TC-INTEGRATION-D-009-01](../../测试用例/模块细节/INTEGRATION.md#tc-integration-d-009-01)、[TC-INTEGRATION-D-009-02](../../测试用例/模块细节/INTEGRATION.md#tc-integration-d-009-02)。

## LOG-INTEGRATION-D-010 · 告警策略列表与查看日志

告警/策略双 Tab；查看日志回填关联条件。

- 类型：atomic；上级总览：LOG-INTEGRATION-005；优先级：P1。
- 具体分支：`handleViewLogInfo`。
- 源码：[src/views/retrieve-v2/sub-bar/warning-setting.vue:172](../../../../src/views/retrieve-v2/sub-bar/warning-setting.vue#L172)。
- 用例：[TC-INTEGRATION-D-010-01](../../测试用例/模块细节/INTEGRATION.md#tc-integration-d-010-01)、[TC-INTEGRATION-D-010-02](../../测试用例/模块细节/INTEGRATION.md#tc-integration-d-010-02)。
