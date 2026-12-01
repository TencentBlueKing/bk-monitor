# INDEX：控件与状态细节

[全模块自测入口](../../验证方案/全模块自测.md)

本页包含10个细项、18条样本用例。源码行为与验收契约分开：下述行为来自指定符号，预期是待实测目标；含“契约”的异常项不表示代码已经保证。

## 操作与状态关系

这是业务状态关系归纳，不是完整函数调用图。

```mermaid
flowchart LR
  N0["来源集群及已选表"]
  N1["时间与排序字段"]
  N2["保存索引"]
  N3["详情及使用历史"]
  N0 --> N1
  N1 --> N2
  N2 --> N3
  N2 --> E["校验失败或请求异常"]
  E --> N1
  N3 --> X["取消 离页或切作用域"]
```

## LOG-INDEX-D-001 · 已选索引锁定集群

有已选索引时集群控件禁止直接变更。

- 类型：atomic；上级总览：LOG-INDEX-001；优先级：P0。
- 具体分支：`:disabled="!!formData.indexes.length"`。
- 源码：[src/views/manage/manage-access/components/index-set/create/index.vue:106](../../../src/views/manage/manage-access/components/index-set/create/index.vue#L106)。
- 用例：[TC-INDEX-D-001-01](../../测试用例/模块细节/INDEX.md#tc-index-d-001-01)。

## LOG-INDEX-D-002 · 已选索引标签删除与活动表

删除集合后更新当前结果表及字段候选。

- 类型：atomic；上级总览：LOG-INDEX-001；优先级：P0。
- 具体分支：`removeCollection(index`。
- 源码：[src/views/manage/manage-access/components/index-set/create/index.vue:148](../../../src/views/manage/manage-access/components/index-set/create/index.vue#L148)。
- 用例：[TC-INDEX-D-002-01](../../测试用例/模块细节/INDEX.md#tc-index-d-002-01)、[TC-INDEX-D-002-02](../../测试用例/模块细节/INDEX.md#tc-index-d-002-02)。

## LOG-INDEX-D-003 · 时间字段及目标表切换

目标表切换后拉取对应字段。

- 类型：atomic；上级总览：LOG-INDEX-001；优先级：P1。
- 具体分支：`handleChangeShowTableList`。
- 源码：[src/views/manage/manage-access/components/index-set/create/index.vue:516](../../../src/views/manage/manage-access/components/index-set/create/index.vue#L516)。
- 用例：[TC-INDEX-D-003-01](../../测试用例/模块细节/INDEX.md#tc-index-d-003-01)、[TC-INDEX-D-003-02](../../测试用例/模块细节/INDEX.md#tc-index-d-003-02)。

## LOG-INDEX-D-004 · 排序字段去重、拖动和删除

已选排序字段禁用重复添加，拖动改变顺序。

- 类型：atomic；上级总览：LOG-INDEX-001；优先级：P1。
- 具体分支：`getSortDisabledState(id)`。
- 源码：[src/views/manage/manage-access/components/index-set/create/index.vue:840](../../../src/views/manage/manage-access/components/index-set/create/index.vue#L840)。
- 用例：[TC-INDEX-D-004-01](../../测试用例/模块细节/INDEX.md#tc-index-d-004-01)、[TC-INDEX-D-004-02](../../测试用例/模块细节/INDEX.md#tc-index-d-004-02)。

## LOG-INDEX-D-005 · 创建成功的授权跳转

创建响应可能带bkdata_auth_url及新index_set_id。

- 类型：atomic；上级总览：LOG-INDEX-001；优先级：P0。
- 具体分支：`handleCreatSuccess`。
- 源码：[src/views/manage/manage-access/components/index-set/create/index.vue:672](../../../src/views/manage/manage-access/components/index-set/create/index.vue#L672)。
- 用例：[TC-INDEX-D-005-01](../../测试用例/模块细节/INDEX.md#tc-index-d-005-01)、[TC-INDEX-D-005-02](../../测试用例/模块细节/INDEX.md#tc-index-d-005-02)。

## LOG-INDEX-D-006 · 列表分页与搜索重置

搜索/分页参数分别维护。

- 类型：atomic；上级总览：LOG-INDEX-002；优先级：P1。
- 具体分支：`handleSearchChange()`。
- 源码：[src/views/manage/manage-access/components/index-set/list/index.vue:534](../../../src/views/manage/manage-access/components/index-set/list/index.vue#L534)。
- 用例：[TC-INDEX-D-006-01](../../测试用例/模块细节/INDEX.md#tc-index-d-006-01)、[TC-INDEX-D-006-02](../../测试用例/模块细节/INDEX.md#tc-index-d-006-02)。

## LOG-INDEX-D-007 · 索引编辑能力与权限分开

资源可编辑状态与权限控制不同动作。

- 类型：atomic；上级总览：LOG-INDEX-003；优先级：P0。
- 具体分支：`async manageIndexSet(type`。
- 源码：[src/views/manage/manage-access/components/index-set/list/index.vue:438](../../../src/views/manage/manage-access/components/index-set/list/index.vue#L438)。
- 用例：[TC-INDEX-D-007-01](../../测试用例/模块细节/INDEX.md#tc-index-d-007-01)、[TC-INDEX-D-007-02](../../测试用例/模块细节/INDEX.md#tc-index-d-007-02)。

## LOG-INDEX-D-008 · 管理页动态组件与检索跳转

按当前scenario选择管理组件。

- 类型：atomic；上级总览：LOG-INDEX-002；优先级：P1。
- 具体分支：`dynamicComponent()`。
- 源码：[src/views/manage/manage-access/components/index-set/manage/index.vue:110](../../../src/views/manage/manage-access/components/index-set/manage/index.vue#L110)。
- 用例：[TC-INDEX-D-008-01](../../测试用例/模块细节/INDEX.md#tc-index-d-008-01)、[TC-INDEX-D-008-02](../../测试用例/模块细节/INDEX.md#tc-index-d-008-02)。

## LOG-INDEX-D-009 · 使用详情图时间窗与历史时间窗分开

使用图和检索历史表各自维护时间选择。

- 类型：atomic；上级总览：LOG-INDEX-004；优先级：P0。
- 具体分支：`handleTableDateValueChange`。
- 源码：[src/views/manage/manage-access/components/usage-details/index.vue:65](../../../src/views/manage/manage-access/components/usage-details/index.vue#L65)。
- 用例：[TC-INDEX-D-009-01](../../测试用例/模块细节/INDEX.md#tc-index-d-009-01)、[TC-INDEX-D-009-02](../../测试用例/模块细节/INDEX.md#tc-index-d-009-02)。

## LOG-INDEX-D-010 · 检索历史分页与时区

历史表时区更新和页码操作与索引绑定。

- 类型：atomic；上级总览：LOG-INDEX-004；优先级：P1。
- 具体分支：`handleTimezoneChange(timezone)`。
- 源码：[src/views/manage/manage-access/components/usage-details/index.vue:213](../../../src/views/manage/manage-access/components/usage-details/index.vue#L213)。
- 用例：[TC-INDEX-D-010-01](../../测试用例/模块细节/INDEX.md#tc-index-d-010-01)。

## LOG-INDEX-D-011 · 检索页快捷配置保存

侧栏编辑采集名/存储/字段后 fastUpdateCollection。

- 类型：atomic；上级总览：LOG-INDEX-005；优先级：P1。
- 具体分支：`fastUpdateCollection`。
- 源码：[src/global/field-setting.vue:600](../../../../src/global/field-setting.vue#L600)。
- 用例：[TC-INDEX-D-011-01](../../测试用例/模块细节/INDEX.md#tc-index-d-011-01)、[TC-INDEX-D-011-02](../../测试用例/模块细节/INDEX.md#tc-index-d-011-02)。

## LOG-INDEX-D-012 · 操作记录审计与健康状态

操作记录分页；健康态映射 green/yellow/red。

- 类型：atomic；上级总览：LOG-INDEX-006；优先级：P1。
- 具体分支：`fetchRecords`。
- 源码：[src/views/manage/manage-access/components/index-set/manage/basic-info.vue:319](../../../../src/views/manage/manage-access/components/index-set/manage/basic-info.vue#L319)。
- 用例：[TC-INDEX-D-012-01](../../测试用例/模块细节/INDEX.md#tc-index-d-012-01)、[TC-INDEX-D-012-02](../../测试用例/模块细节/INDEX.md#tc-index-d-012-02)。

## LOG-INDEX-D-013 · 物理索引分页与删除保护

采集项/物理索引分页；仅剩一条时删除禁用。

- 类型：atomic；上级总览：LOG-INDEX-007；优先级：P0。
- 具体分支：`removeIndex`。
- 源码：[src/views/manage/manage-access/components/index-set/manage/basic-info.vue:173](../../../../src/views/manage/manage-access/components/index-set/manage/basic-info.vue#L173)。
- 用例：[TC-INDEX-D-013-01](../../测试用例/模块细节/INDEX.md#tc-index-d-013-01)、[TC-INDEX-D-013-02](../../测试用例/模块细节/INDEX.md#tc-index-d-013-02)。

## LOG-INDEX-D-014 · 存储用量进度而非三图

当前实现用进度条展示空闲率，不是折线/柱状/饼图。

- 类型：atomic；上级总览：LOG-INDEX-001；优先级：P2。
- 具体分支：`storage_usage`。
- 源码：[src/views/manage-v2/log-collection/components/business-comp/step4/cluster-table.tsx:63](../../../../src/views/manage-v2/log-collection/components/business-comp/step4/cluster-table.tsx#L63)。
- 用例：[TC-INDEX-D-014-01](../../测试用例/模块细节/INDEX.md#tc-index-d-014-01)、[TC-INDEX-D-014-02](../../测试用例/模块细节/INDEX.md#tc-index-d-014-02)。
