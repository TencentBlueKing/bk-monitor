# ARCHIVE：控件与状态细节

[全模块自测入口](../../验证方案/全模块自测.md)

本页包含8个细项、16条样本用例。源码行为与验收契约分开：下述行为来自指定符号，预期是待实测目标；含“契约”的异常项不表示代码已经保证。

## 操作与状态关系

这是业务状态关系归纳，不是完整函数调用图。

```mermaid
flowchart LR
  N0["仓库类型"]
  N1["归档及权限"]
  N2["回溯时间与过期"]
  N3["进度与操作"]
  N0 --> N1
  N1 --> N2
  N2 --> N3
  N2 --> E["校验失败或请求异常"]
  E --> N1
  N3 --> X["取消 离页或切作用域"]
```

## LOG-ARCHIVE-D-001 · HDFS/FS/COS仓库切换与参数清理

不同仓库类型显示独立表单并构造对应es_config。

- 类型：atomic；上级总览：LOG-ARCHIVE-001；优先级：P1。
- 具体分支：`const changeRepository`。
- 源码：[src/views/manage-v2/log-archive/archive-repository/repository-slider.tsx:190](../../../src/views/manage-v2/log-archive/archive-repository/repository-slider.tsx#L190)。
- 用例：[TC-ARCHIVE-D-001-01](../../测试用例/模块细节/ARCHIVE.md#tc-archive-d-001-01)、[TC-ARCHIVE-D-001-02](../../测试用例/模块细节/ARCHIVE.md#tc-archive-d-001-02)。

## LOG-ARCHIVE-D-002 · HDFS安全开关与principal

安全开启时principal去空白后必填，关闭时不发送该项。

- 类型：atomic；上级总览：LOG-ARCHIVE-001；优先级：P1。
- 具体分支：`security.principal.trim()`。
- 源码：[src/views/manage-v2/log-archive/archive-repository/repository-slider.tsx:138](../../../src/views/manage-v2/log-archive/archive-repository/repository-slider.tsx#L138)。
- 用例：[TC-ARCHIVE-D-002-01](../../测试用例/模块细节/ARCHIVE.md#tc-archive-d-002-01)、[TC-ARCHIVE-D-002-02](../../测试用例/模块细节/ARCHIVE.md#tc-archive-d-002-02)。

## LOG-ARCHIVE-D-003 · 仓库删除复合身份和最后一页

请求使用cluster_id+repository_name，成功更新本地分页。

- 类型：atomic；上级总览：LOG-ARCHIVE-001；优先级：P0。
- 具体分支：`const requestDeleteRepo`。
- 源码：[src/views/manage-v2/log-archive/archive-repository/index.tsx:214](../../../src/views/manage-v2/log-archive/archive-repository/index.tsx#L214)。
- 用例：[TC-ARCHIVE-D-003-01](../../测试用例/模块细节/ARCHIVE.md#tc-archive-d-003-01)、[TC-ARCHIVE-D-003-02](../../测试用例/模块细节/ARCHIVE.md#tc-archive-d-003-02)。

## LOG-ARCHIVE-D-004 · 归档编辑/回溯与资源权限

归档操作绑定采集管理权限，删除单独确认。

- 类型：atomic；上级总览：LOG-ARCHIVE-002；优先级：P0。
- 具体分支：`const requestDelete`。
- 源码：[src/views/manage-v2/log-archive/archive-list/index.tsx:203](../../../src/views/manage-v2/log-archive/archive-list/index.tsx#L203)。
- 用例：[TC-ARCHIVE-D-004-01](../../测试用例/模块细节/ARCHIVE.md#tc-archive-d-004-01)、[TC-ARCHIVE-D-004-02](../../测试用例/模块细节/ARCHIVE.md#tc-archive-d-004-02)。

## LOG-ARCHIVE-D-005 · 回溯进度0、部分、完成及零总数

按完成数/总数更新状态；0分支在完成分支之后。

- 类型：atomic；上级总览：LOG-ARCHIVE-003；优先级：P0。
- 具体分支：`const statusHandler`。
- 源码：[src/views/manage-v2/log-archive/archive-restore/index.tsx:211](../../../src/views/manage-v2/log-archive/archive-restore/index.tsx#L211)。
- 用例：[TC-ARCHIVE-D-005-01](../../测试用例/模块细节/ARCHIVE.md#tc-archive-d-005-01)、[TC-ARCHIVE-D-005-02](../../测试用例/模块细节/ARCHIVE.md#tc-archive-d-005-02)。

## LOG-ARCHIVE-D-006 · 回溯轮询代次与异常停止

timerNum隔离已停轮询的返回。

- 类型：atomic；上级总览：LOG-ARCHIVE-003；优先级：P0。
- 具体分支：`const currentTimerNum = timerNum.value`。
- 源码：[src/views/manage-v2/log-archive/archive-restore/index.tsx:118](../../../src/views/manage-v2/log-archive/archive-restore/index.tsx#L118)。
- 用例：[TC-ARCHIVE-D-006-01](../../测试用例/模块细节/ARCHIVE.md#tc-archive-d-006-01)、[TC-ARCHIVE-D-006-02](../../测试用例/模块细节/ARCHIVE.md#tc-archive-d-006-02)。

## LOG-ARCHIVE-D-007 · 过期回溯的操作禁用

过期行检索/编辑/删除入口受禁用状态约束。

- 类型：atomic；上级总览：LOG-ARCHIVE-003；优先级：P1。
- 具体分支：`disabled={props.row.is_expired}`。
- 源码：[src/views/manage-v2/log-archive/archive-restore/index.tsx:467](../../../src/views/manage-v2/log-archive/archive-restore/index.tsx#L467)。
- 用例：[TC-ARCHIVE-D-007-01](../../测试用例/模块细节/ARCHIVE.md#tc-archive-d-007-01)、[TC-ARCHIVE-D-007-02](../../测试用例/模块细节/ARCHIVE.md#tc-archive-d-007-02)。

## LOG-ARCHIVE-D-008 · 回溯新建与编辑表单回显

编辑身份控制初始化，归档选项与过期策略关联。

- 类型：atomic；上级总览：LOG-ARCHIVE-003；优先级：P1。
- 具体分支：`const isEdit =`。
- 源码：[src/views/manage-v2/log-archive/archive-restore/restore-slider.tsx:104](../../../src/views/manage-v2/log-archive/archive-restore/restore-slider.tsx#L104)。
- 用例：[TC-ARCHIVE-D-008-01](../../测试用例/模块细节/ARCHIVE.md#tc-archive-d-008-01)、[TC-ARCHIVE-D-008-02](../../测试用例/模块细节/ARCHIVE.md#tc-archive-d-008-02)。

## LOG-ARCHIVE-D-009 · 永久保存与自定义过期

过期下拉含永久(0)和自定义天数，提交 snapshot_days。

- 类型：atomic；上级总览：LOG-ARCHIVE-002；优先级：P1。
- 具体分支：`updateDaysList`。
- 源码：[src/views/manage-v2/log-archive/archive-list/list-slider.tsx:179](../../../../src/views/manage-v2/log-archive/archive-list/list-slider.tsx#L179)。
- 用例：[TC-ARCHIVE-D-009-01](../../测试用例/模块细节/ARCHIVE.md#tc-archive-d-009-01)、[TC-ARCHIVE-D-009-02](../../测试用例/模块细节/ARCHIVE.md#tc-archive-d-009-02)。

## LOG-ARCHIVE-D-010 · 归档状态滚动加载

展开行滚到距底 60px 加载下一页 indices。

- 类型：atomic；上级总览：LOG-ARCHIVE-002；优先级：P1。
- 具体分支：`loadMore`。
- 源码：[src/views/manage-v2/log-archive/archive-list/state-table.tsx:103](../../../../src/views/manage-v2/log-archive/archive-list/state-table.tsx#L103)。
- 用例：[TC-ARCHIVE-D-010-01](../../测试用例/模块细节/ARCHIVE.md#tc-archive-d-010-01)、[TC-ARCHIVE-D-010-02](../../测试用例/模块细节/ARCHIVE.md#tc-archive-d-010-02)。

## LOG-ARCHIVE-D-011 · 回溯通知人必填

ValidateUserSelector 要求通知人非空，提交带 notice_user。

- 类型：atomic；上级总览：LOG-ARCHIVE-003；优先级：P0。
- 具体分支：`notice_user`。
- 源码：[src/views/manage-v2/log-archive/archive-restore/restore-slider.tsx:80](../../../../src/views/manage-v2/log-archive/archive-restore/restore-slider.tsx#L80)。
- 用例：[TC-ARCHIVE-D-011-01](../../测试用例/模块细节/ARCHIVE.md#tc-archive-d-011-01)、[TC-ARCHIVE-D-011-02](../../测试用例/模块细节/ARCHIVE.md#tc-archive-d-011-02)。
