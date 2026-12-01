# EXTRACT：控件与状态细节

[全模块自测入口](../../验证方案/全模块自测.md)

本页包含10个细项、20条样本用例。源码行为与验收契约分开：下述行为来自指定符号，预期是待实测目标；含“契约”的异常项不表示代码已经保证。

## 操作与状态关系

这是业务状态关系归纳，不是完整函数调用图。

```mermaid
flowchart LR
  N0["策略及目标类型"]
  N1["目录预览和文件选择"]
  N2["链路及创建请求"]
  N3["任务轮询和下载"]
  N0 --> N1
  N1 --> N2
  N2 --> N3
  N2 --> E["校验失败或请求异常"]
  E --> N1
  N3 --> X["取消 离页或切作用域"]
```

## LOG-EXTRACT-D-001 · 提取目标INSTANCE/TOPO/SERVICE_TEMPLATE

节点类型映射到不同选择器结构及target_nodes。

- 类型：atomic；上级总览：LOG-EXTRACT-002；优先级：P0。
- 具体分支：`const selectorNodes`。
- 源码：[src/views/manage-v2/log-extract/extract-task/task-create/index.tsx:93](../../../src/views/manage-v2/log-extract/extract-task/task-create/index.tsx#L93)。
- 用例：[TC-EXTRACT-D-001-01](../../测试用例/模块细节/EXTRACT.md#tc-extract-d-001-01)、[TC-EXTRACT-D-001-02](../../测试用例/模块细节/EXTRACT.md#tc-extract-d-001-02)。

## LOG-EXTRACT-D-002 · 提交按钮目标/文件/链路组合

disabled表达式依赖selectedCount、downloadFiles及linkId。

- 类型：atomic；上级总览：LOG-EXTRACT-002；优先级：P0。
- 具体分支：`const canSubmit`。
- 源码：[src/views/manage-v2/log-extract/extract-task/task-create/index.tsx:84](../../../src/views/manage-v2/log-extract/extract-task/task-create/index.tsx#L84)。
- 用例：[TC-EXTRACT-D-002-01](../../测试用例/模块细节/EXTRACT.md#tc-extract-d-002-01)、[TC-EXTRACT-D-002-02](../../测试用例/模块细节/EXTRACT.md#tc-extract-d-002-02)。

## LOG-EXTRACT-D-003 · 文件预览目录、递归和时间提交

预览路径、选中文件及筛选参数一并发送。

- 类型：atomic；上级总览：LOG-EXTRACT-002；优先级：P0。
- 具体分支：`preview_directory: fileOrPath.value`。
- 源码：[src/views/manage-v2/log-extract/extract-task/task-create/index.tsx:353](../../../src/views/manage-v2/log-extract/extract-task/task-create/index.tsx#L353)。
- 用例：[TC-EXTRACT-D-003-01](../../测试用例/模块细节/EXTRACT.md#tc-extract-d-003-01)、[TC-EXTRACT-D-003-02](../../测试用例/模块细节/EXTRACT.md#tc-extract-d-003-02)。

## LOG-EXTRACT-D-004 · 克隆任务开关与session数据

只有clone路由且sessionStorage有cloneData才初始化克隆。

- 类型：atomic；上级总览：LOG-EXTRACT-004；优先级：P1。
- 具体分支：`const isClone`。
- 源码：[src/views/manage-v2/log-extract/extract-task/task-create/index.tsx:88](../../../src/views/manage-v2/log-extract/extract-task/task-create/index.tsx#L88)。
- 用例：[TC-EXTRACT-D-004-01](../../测试用例/模块细节/EXTRACT.md#tc-extract-d-004-01)、[TC-EXTRACT-D-004-02](../../测试用例/模块细节/EXTRACT.md#tc-extract-d-004-02)。

## LOG-EXTRACT-D-005 · 任务状态对应下载与重新下载

downloadable/redownloadable/expired/failed与处理中区别展示。

- 类型：atomic；上级总览：LOG-EXTRACT-003；优先级：P1。
- 具体分支：`const notLoadingStatus`。
- 源码：[src/views/manage-v2/log-extract/extract-task/task-list/index.tsx:77](../../../src/views/manage-v2/log-extract/extract-task/task-list/index.tsx#L77)。
- 用例：[TC-EXTRACT-D-005-01](../../测试用例/模块细节/EXTRACT.md#tc-extract-d-005-01)、[TC-EXTRACT-D-005-02](../../测试用例/模块细节/EXTRACT.md#tc-extract-d-005-02)。

## LOG-EXTRACT-D-006 · 页面隐藏和路由离开的轮询

隐藏清timer，显示重新加载；轮询还检查route.name。

- 类型：atomic；上级总览：LOG-EXTRACT-003；优先级：P0。
- 具体分支：`const handleVisibilityChange`。
- 源码：[src/views/manage-v2/log-extract/extract-task/task-list/index.tsx:191](../../../src/views/manage-v2/log-extract/extract-task/task-list/index.tsx#L191)。
- 用例：[TC-EXTRACT-D-006-01](../../测试用例/模块细节/EXTRACT.md#tc-extract-d-006-01)、[TC-EXTRACT-D-006-02](../../测试用例/模块细节/EXTRACT.md#tc-extract-d-006-02)。

## LOG-EXTRACT-D-007 · 内网/COS与K8s部署限制

K8s新建默认COS，历史common编辑有独立限制。

- 类型：atomic；上级总览：LOG-EXTRACT-005；优先级：P0。
- 具体分支：`const isK8sDeploy`。
- 源码：[src/views/manage-v2/log-extract/extract-link/link-create.tsx:83](../../../src/views/manage-v2/log-extract/extract-link/link-create.tsx#L83)。
- 用例：[TC-EXTRACT-D-007-01](../../测试用例/模块细节/EXTRACT.md#tc-extract-d-007-01)、[TC-EXTRACT-D-007-02](../../测试用例/模块细节/EXTRACT.md#tc-extract-d-007-02)。

## LOG-EXTRACT-D-008 · 中转主机增删与必填

动态主机行有独立key，最后一行UI不可删除。

- 类型：atomic；上级总览：LOG-EXTRACT-005；优先级：P1。
- 具体分支：`const addHost`。
- 源码：[src/views/manage-v2/log-extract/extract-link/link-create.tsx:121](../../../src/views/manage-v2/log-extract/extract-link/link-create.tsx#L121)。
- 用例：[TC-EXTRACT-D-008-01](../../测试用例/模块细节/EXTRACT.md#tc-extract-d-008-01)、[TC-EXTRACT-D-008-02](../../测试用例/模块细节/EXTRACT.md#tc-extract-d-008-02)。

## LOG-EXTRACT-D-009 · 提取策略创建权限和编辑身份

创建先权限判定，编辑复用侧栏但保持资源身份。

- 类型：atomic；上级总览：LOG-EXTRACT-001；优先级：P0。
- 具体分支：`const handleCreateStrategy`。
- 源码：[src/views/manage-v2/log-extract/extract-config/index.tsx:140](../../../src/views/manage-v2/log-extract/extract-config/index.tsx#L140)。
- 用例：[TC-EXTRACT-D-009-01](../../测试用例/模块细节/EXTRACT.md#tc-extract-d-009-01)、[TC-EXTRACT-D-009-02](../../测试用例/模块细节/EXTRACT.md#tc-extract-d-009-02)。

## LOG-EXTRACT-D-010 · 链路维护启停与操作人选择

链路操作人是独立用户选择，启用状态单独保存。

- 类型：atomic；上级总览：LOG-EXTRACT-005；优先级：P1。
- 具体分支：`const handleUserChange`。
- 源码：[src/views/manage-v2/log-extract/extract-link/link-create.tsx:207](../../../src/views/manage-v2/log-extract/extract-link/link-create.tsx#L207)。
- 用例：[TC-EXTRACT-D-010-01](../../测试用例/模块细节/EXTRACT.md#tc-extract-d-010-01)、[TC-EXTRACT-D-010-02](../../测试用例/模块细节/EXTRACT.md#tc-extract-d-010-02)。

## LOG-EXTRACT-D-011 · 文本过滤边界与预览失败

四种过滤模式；输入 maxlength/数值边界；预览失败 emptyType=500。

- 类型：atomic；上级总览：LOG-EXTRACT-002；优先级：P1。
- 具体分支：`filterList`。
- 源码：[src/views/manage-v2/log-extract/extract-task/task-create/text-filter.tsx:52](../../../../src/views/manage-v2/log-extract/extract-task/task-create/text-filter.tsx#L52)。
- 用例：[TC-EXTRACT-D-011-01](../../测试用例/模块细节/EXTRACT.md#tc-extract-d-011-01)、[TC-EXTRACT-D-011-02](../../测试用例/模块细节/EXTRACT.md#tc-extract-d-011-02)。

## LOG-EXTRACT-D-012 · 链路权限三态分页与删除确认

权限 null/true/false；前端 slice 分页；删除 InfoBox 确认。

- 类型：atomic；上级总览：LOG-EXTRACT-005；优先级：P1。
- 具体分支：`isAllowedManage`。
- 源码：[src/views/manage-v2/log-extract/extract-link/link-list.tsx:49](../../../../src/views/manage-v2/log-extract/extract-link/link-list.tsx#L49)。
- 用例：[TC-EXTRACT-D-012-01](../../测试用例/模块细节/EXTRACT.md#tc-extract-d-012-01)、[TC-EXTRACT-D-012-02](../../测试用例/模块细节/EXTRACT.md#tc-extract-d-012-02)。

## LOG-EXTRACT-D-013 · 任务详情基本信息与过滤详情

侧栏聚合基本信息、文本过滤和步骤状态。

- 类型：atomic；上级总览：LOG-EXTRACT-003；优先级：P1。
- 具体分支：`viewDetail`。
- 源码：[src/views/manage-v2/log-extract/extract-task/task-list/index.tsx:206](../../../../src/views/manage-v2/log-extract/extract-task/task-list/index.tsx#L206)。
- 用例：[TC-EXTRACT-D-013-01](../../测试用例/模块细节/EXTRACT.md#tc-extract-d-013-01)、[TC-EXTRACT-D-013-02](../../测试用例/模块细节/EXTRACT.md#tc-extract-d-013-02)。

## LOG-EXTRACT-D-014 · 文件路径候选与绝对路径校验

候选路径必须匹配授权目录且禁止 ./。

- 类型：atomic；上级总览：LOG-EXTRACT-002；优先级：P1。
- 具体分支：`validate`。
- 源码：[src/views/manage-v2/log-extract/extract-task/task-create/files-input.tsx:80](../../../../src/views/manage-v2/log-extract/extract-task/task-create/files-input.tsx#L80)。
- 用例：[TC-EXTRACT-D-014-01](../../测试用例/模块细节/EXTRACT.md#tc-extract-d-014-01)、[TC-EXTRACT-D-014-02](../../测试用例/模块细节/EXTRACT.md#tc-extract-d-014-02)。

## LOG-EXTRACT-D-015 · 策略授权目录后缀与执行人

策略维护 visible_dir/file_type/operator 并校验。

- 类型：atomic；上级总览：LOG-EXTRACT-001；优先级：P1。
- 具体分支：`visible_dir`。
- 源码：[src/views/manage-v2/log-extract/extract-config/config-slider.tsx:60](../../../../src/views/manage-v2/log-extract/extract-config/config-slider.tsx#L60)。
- 用例：[TC-EXTRACT-D-015-01](../../测试用例/模块细节/EXTRACT.md#tc-extract-d-015-01)、[TC-EXTRACT-D-015-02](../../测试用例/模块细节/EXTRACT.md#tc-extract-d-015-02)。

## LOG-EXTRACT-D-016 · 下载链接一次有效与状态机

复制一次性链接；expired/failed 不可下；downloadable/redownloadable 可下。

- 类型：atomic；上级总览：LOG-EXTRACT-003；优先级：P1。
- 具体分支：`handleClick`。
- 源码：[src/views/manage-v2/log-extract/extract-task/task-list/download-url.tsx:49](../../../../src/views/manage-v2/log-extract/extract-task/task-list/download-url.tsx#L49)。
- 用例：[TC-EXTRACT-D-016-01](../../测试用例/模块细节/EXTRACT.md#tc-extract-d-016-01)、[TC-EXTRACT-D-016-02](../../测试用例/模块细节/EXTRACT.md#tc-extract-d-016-02)。
