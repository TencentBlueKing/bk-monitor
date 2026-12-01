# EXPORT：控件与状态细节

[全模块自测入口](../../验证方案/全模块自测.md)

本页包含7个细项、13条样本用例。源码行为与验收契约分开：下述行为来自指定符号，预期是待实测目标；含“契约”的异常项不表示代码已经保证。

## 操作与状态关系

这是业务状态关系归纳，不是完整函数调用图。

```mermaid
flowchart LR
  N0["总数就绪"]
  N1["方式及字段"]
  N2["按范围提交任务"]
  N3["轮询进度及重试"]
  N0 --> N1
  N1 --> N2
  N2 --> N3
  N2 --> E["校验失败或请求异常"]
  E --> N1
  N3 --> X["取消 离页或切作用域"]
```

## LOG-EXPORT-D-001 · 总数未完成、0和趋势回退

queueStatus控制入口；0结果拒绝；totalCount可能回退趋势计数。

- 类型：atomic；上级总览：LOG-EXPORT-001；优先级：P0。
- 具体分支：`exportLog()`。
- 源码：[src/views/retrieve-v2/result-comp/export-log.vue:541](../../../src/views/retrieve-v2/result-comp/export-log.vue#L541)。
- 用例：[TC-EXPORT-D-001-01](../../测试用例/模块细节/EXPORT.md#tc-export-d-001-01)、[TC-EXPORT-D-001-02](../../测试用例/模块细节/EXPORT.md#tc-export-d-001-02)。

## LOG-EXPORT-D-002 · 快速下载单索引/联合/场景分流

三种范围使用不同接口，联合附is_quick_export/union_configs。

- 类型：atomic；上级总览：LOG-EXPORT-001；优先级：P0。
- 具体分支：`quickDownload()`。
- 源码：[src/views/retrieve-v2/result-comp/export-log.vue:564](../../../src/views/retrieve-v2/result-comp/export-log.vue#L564)。
- 用例：[TC-EXPORT-D-002-01](../../测试用例/模块细节/EXPORT.md#tc-export-d-002-01)、[TC-EXPORT-D-002-02](../../测试用例/模块细节/EXPORT.md#tc-export-d-002-02)。

## LOG-EXPORT-D-003 · 下载方式与字段子集

quick/all/其他分别进入快速、异步和链接下载。

- 类型：atomic；上级总览：LOG-EXPORT-001；优先级：P1。
- 具体分支：`handleClickSubmit()`。
- 源码：[src/views/retrieve-v2/result-comp/export-log.vue:562](../../../src/views/retrieve-v2/result-comp/export-log.vue#L562)。
- 用例：[TC-EXPORT-D-003-01](../../测试用例/模块细节/EXPORT.md#tc-export-d-003-01)、[TC-EXPORT-D-003-02](../../测试用例/模块细节/EXPORT.md#tc-export-d-003-02)。

## LOG-EXPORT-D-004 · 提交后关闭与失败重试

重试基于历史任务，而非直接复制当前UI条件。

- 类型：atomic；上级总览：LOG-EXPORT-003；优先级：P1。
- 具体分支：`handleRetryExport`。
- 源码：[src/views/retrieve-v2/result-comp/export-log.vue:74](../../../src/views/retrieve-v2/result-comp/export-log.vue#L74)。
- 用例：[TC-EXPORT-D-004-01](../../测试用例/模块细节/EXPORT.md#tc-export-d-004-01)、[TC-EXPORT-D-004-02](../../测试用例/模块细节/EXPORT.md#tc-export-d-004-02)。

## LOG-EXPORT-D-005 · 模拟进度99%上限

模拟增长不能自行宣布完成。

- 类型：atomic；上级总览：LOG-EXPORT-002；优先级：P1。
- 具体分支：`calculateProgress(task`。
- 源码：[src/views/retrieve-v2/result-comp/download/downloadProgress.ts:54](../../../src/views/retrieve-v2/result-comp/download/downloadProgress.ts#L54)。
- 用例：[TC-EXPORT-D-005-01](../../测试用例/模块细节/EXPORT.md#tc-export-d-005-01)、[TC-EXPORT-D-005-02](../../测试用例/模块细节/EXPORT.md#tc-export-d-005-02)。

## LOG-EXPORT-D-006 · 多任务当前用户与终态通知

终态从pending状态变化触发通知，按当前用户处理。

- 类型：atomic；上级总览：LOG-EXPORT-002；优先级：P1。
- 具体分支：`handleTaskStatus(data)`。
- 源码：[src/views/retrieve-v2/result-comp/export-log.vue:860](../../../src/views/retrieve-v2/result-comp/export-log.vue#L860)。
- 用例：[TC-EXPORT-D-006-01](../../测试用例/模块细节/EXPORT.md#tc-export-d-006-01)、[TC-EXPORT-D-006-02](../../测试用例/模块细节/EXPORT.md#tc-export-d-006-02)。

## LOG-EXPORT-D-007 · 任务轮询取消与卸载

任务查询持有取消器和卸载标志。

- 类型：atomic；上级总览：LOG-EXPORT-003；优先级：P0。
- 具体分支：`currentTaskCancelExecutor`。
- 源码：[src/views/retrieve-v2/result-comp/export-log.vue:365](../../../src/views/retrieve-v2/result-comp/export-log.vue#L365)。
- 用例：[TC-EXPORT-D-007-01](../../测试用例/模块细节/EXPORT.md#tc-export-d-007-01)。

## LOG-EXPORT-D-008 · 导出阈值文件类型与脱敏选择

1万/200万阈值分流快速/异步；可选文件类型和原始/脱敏值。

- 类型：atomic；上级总览：LOG-EXPORT-001；优先级：P1。
- 具体分支：`exportFirstComparedSize`。
- 源码：[src/views/retrieve-v2/result-comp/export-log.vue:321](../../../../src/views/retrieve-v2/result-comp/export-log.vue#L321)。
- 用例：[TC-EXPORT-D-008-01](../../测试用例/模块细节/EXPORT.md#tc-export-d-008-01)、[TC-EXPORT-D-008-02](../../测试用例/模块细节/EXPORT.md#tc-export-d-008-02)。

## LOG-EXPORT-D-009 · 下载历史日期与索引范围

按日期筛选；可在当前或全部索引范围搜索。

- 类型：atomic；上级总览：LOG-EXPORT-003；优先级：P1。
- 具体分支：`handleSearchAll`。
- 源码：[src/views/retrieve-v2/result-comp/export-history.vue:63](../../../../src/views/retrieve-v2/result-comp/export-history.vue#L63)。
- 用例：[TC-EXPORT-D-009-01](../../测试用例/模块细节/EXPORT.md#tc-export-d-009-01)、[TC-EXPORT-D-009-02](../../测试用例/模块细节/EXPORT.md#tc-export-d-009-02)。
