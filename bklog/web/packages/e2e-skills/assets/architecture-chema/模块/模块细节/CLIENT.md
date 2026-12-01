# CLIENT：控件与状态细节

[全模块自测入口](../../验证方案/全模块自测.md)

本页包含8个细项、16条样本用例。源码行为与验收契约分开：下述行为来自指定符号，预期是待实测目标；含“契约”的异常项不表示代码已经保证。

## 操作与状态关系

这是业务状态关系归纳，不是完整函数调用图。

```mermaid
flowchart LR
  N0["查询类型和来源"]
  N1["列表及当前任务"]
  N2["文件过滤和采集"]
  N3["状态轮询"]
  N0 --> N1
  N1 --> N2
  N2 --> N3
  N2 --> E["校验失败或请求异常"]
  E --> N1
  N3 --> X["取消 离页或切作用域"]
```

## LOG-CLIENT-D-001 · openid/task_id/file_name三种输入

valueType决定查询字段；task_id经Number转换。

- 类型：atomic；上级总览：LOG-CLIENT-001；优先级：P0。
- 具体分支：`params.valueType ===`。
- 源码：[src/views/client-log-search/index.tsx:219](../../../src/views/client-log-search/index.tsx#L219)。
- 用例：[TC-CLIENT-D-001-01](../../测试用例/模块细节/CLIENT.md#tc-client-d-001-01)、[TC-CLIENT-D-001-02](../../测试用例/模块细节/CLIENT.md#tc-client-d-001-02)。

## LOG-CLIENT-D-002 · URL文件回填只消费一次

首轮keyword空时使用file_name，之后移除初始回填。

- 类型：atomic；上级总览：LOG-CLIENT-001；优先级：P0。
- 具体分支：`const urlFileName = initialUrlState?.fileName`。
- 源码：[src/views/client-log-search/index.tsx:206](../../../src/views/client-log-search/index.tsx#L206)。
- 用例：[TC-CLIENT-D-002-01](../../测试用例/模块细节/CLIENT.md#tc-client-d-002-01)、[TC-CLIENT-D-002-02](../../测试用例/模块细节/CLIENT.md#tc-client-d-002-02)。

## LOG-CLIENT-D-003 · 任务切换清理文件过滤和高亮

切任务同步fileName，清fileId/filterKey/filterType/highlightList。

- 类型：atomic；上级总览：LOG-CLIENT-001；优先级：P0。
- 具体分支：`const handleLogItemSelect`。
- 源码：[src/views/client-log-search/index.tsx:331](../../../src/views/client-log-search/index.tsx#L331)。
- 用例：[TC-CLIENT-D-003-01](../../测试用例/模块细节/CLIENT.md#tc-client-d-003-01)、[TC-CLIENT-D-003-02](../../测试用例/模块细节/CLIENT.md#tc-client-d-003-02)。

## LOG-CLIENT-D-004 · 列表追加、总数和空结果选择

首次替换列表并默认选中，更多追加，hasMore按累计/total。

- 类型：atomic；上级总览：LOG-CLIENT-002；优先级：P0。
- 具体分支：`const fetchTaskList`。
- 源码：[src/views/client-log-search/index.tsx:184](../../../src/views/client-log-search/index.tsx#L184)。
- 用例：[TC-CLIENT-D-004-01](../../测试用例/模块细节/CLIENT.md#tc-client-d-004-01)、[TC-CLIENT-D-004-02](../../测试用例/模块细节/CLIENT.md#tc-client-d-004-02)。

## LOG-CLIENT-D-005 · task/report来源立即采集分流

task用task_id_list，report用file_name_list；本地先置running。

- 类型：atomic；上级总览：LOG-CLIENT-003；优先级：P0。
- 具体分支：`const handleCollectNow`。
- 源码：[src/views/client-log-search/index.tsx:497](../../../src/views/client-log-search/index.tsx#L497)。
- 用例：[TC-CLIENT-D-005-01](../../测试用例/模块细节/CLIENT.md#tc-client-d-005-01)、[TC-CLIENT-D-005-02](../../测试用例/模块细节/CLIENT.md#tc-client-d-005-02)。

## LOG-CLIENT-D-006 · 任务状态轮询与业务切换

按来源分组查询running任务。

- 类型：atomic；上级总览：LOG-CLIENT-003；优先级：P1。
- 具体分支：`const checkTaskStatus`。
- 源码：[src/views/client-log-search/index.tsx:414](../../../src/views/client-log-search/index.tsx#L414)。
- 用例：[TC-CLIENT-D-006-01](../../测试用例/模块细节/CLIENT.md#tc-client-d-006-01)、[TC-CLIENT-D-006-02](../../测试用例/模块细节/CLIENT.md#tc-client-d-006-02)。

## LOG-CLIENT-D-007 · 客户端功能开关与外部菜单

内部tgpa_task与外部菜单采用不同可用条件。

- 类型：atomic；上级总览：LOG-CLIENT-004；优先级：P0。
- 具体分支：`const hasExternalPermission`。
- 源码：[src/views/client-log-search/index.tsx:576](../../../src/views/client-log-search/index.tsx#L576)。
- 用例：[TC-CLIENT-D-007-01](../../测试用例/模块细节/CLIENT.md#tc-client-d-007-01)、[TC-CLIENT-D-007-02](../../测试用例/模块细节/CLIENT.md#tc-client-d-007-02)。

## LOG-CLIENT-D-008 · 管理页标签切换与分页配置

客户端管理按TabType切不同内容及查询。

- 类型：atomic；上级总览：LOG-CLIENT-004；优先级：P1。
- 具体分支：`const handleTabClick`。
- 源码：[src/views/manage-v2/client-log/index.tsx:159](../../../src/views/manage-v2/client-log/index.tsx#L159)。
- 用例：[TC-CLIENT-D-008-01](../../测试用例/模块细节/CLIENT.md#tc-client-d-008-01)、[TC-CLIENT-D-008-02](../../测试用例/模块细节/CLIENT.md#tc-client-d-008-02)。

## LOG-CLIENT-D-009 · 采集任务侧栏查看与克隆

create/clone/view 打开同一侧栏；clone 回填 logData；view 直接关，create/clone 未保存需确认。

- 类型：atomic；上级总览：LOG-CLIENT-001；优先级：P1。
- 具体分支：`getTitleByOperateType`。
- 源码：[src/views/manage-v2/client-log/collection-slider/index.tsx:210](../../../../src/views/manage-v2/client-log/collection-slider/index.tsx#L210)。
- 用例：[TC-CLIENT-D-009-01](../../测试用例/模块细节/CLIENT.md#tc-client-d-009-01)、[TC-CLIENT-D-009-02](../../测试用例/模块细节/CLIENT.md#tc-client-d-009-02)。

## LOG-CLIENT-D-010 · 上传结果状态重试与跳转检索

批量上传标 RUNNING；失败可重试；成功跳 retrieve 而非 client-log-search。

- 类型：atomic；上级总览：LOG-CLIENT-002；优先级：P1。
- 具体分支：`handleUploadRetry`。
- 源码：[src/views/manage-v2/client-log/user-report/index.tsx:492](../../../../src/views/manage-v2/client-log/user-report/index.tsx#L492)。
- 用例：[TC-CLIENT-D-010-01](../../测试用例/模块细节/CLIENT.md#tc-client-d-010-01)、[TC-CLIENT-D-010-02](../../测试用例/模块细节/CLIENT.md#tc-client-d-010-02)。

## LOG-CLIENT-D-011 · 详情过滤高亮与下载错误

包含/不包含多词过滤；高亮最多 5 词并转义特殊字符；非 zip 下载读 JSON 错误。

- 类型：atomic；上级总览：LOG-CLIENT-003；优先级：P1。
- 具体分支：`handleFilterType`。
- 源码：[src/views/client-log-search/log-detail-panel/toolbar/index.tsx:113](../../../../src/views/client-log-search/log-detail-panel/toolbar/index.tsx#L113)。
- 用例：[TC-CLIENT-D-011-01](../../测试用例/模块细节/CLIENT.md#tc-client-d-011-01)、[TC-CLIENT-D-011-02](../../测试用例/模块细节/CLIENT.md#tc-client-d-011-02)。
