# FIELDS：控件与状态细节

[全模块自测入口](../../验证方案/全模块自测.md)

本页包含8个细项、16条样本用例。源码行为与验收契约分开：下述行为来自指定符号，预期是待实测目标；含“契约”的异常项不表示代码已经保证。

## 操作与状态关系

这是业务状态关系归纳，不是完整函数调用图。

```mermaid
flowchart LR
  N0["字段树及筛选"]
  N1["显隐别名配置"]
  N2["统计请求"]
  N3["图例与分页"]
  N0 --> N1
  N1 --> N2
  N2 --> N3
  N2 --> E["校验失败或请求异常"]
  E --> N1
  N3 --> X["取消 离页或切作用域"]
```

## LOG-FIELDS-D-001 · 字段搜索与类型/可聚合复合过滤

可见和隐藏字段均参与筛选。

- 类型：atomic；上级总览：LOG-FIELDS-001；优先级：P1。
- 具体分支：`filterListByCondition()`。
- 源码：[src/views/retrieve-v2/field-filter-comp/index.tsx:294](../../../src/views/retrieve-v2/field-filter-comp/index.tsx#L294)。
- 用例：[TC-FIELDS-D-001-01](../../测试用例/模块细节/FIELDS.md#tc-fields-d-001-01)、[TC-FIELDS-D-001-02](../../测试用例/模块细节/FIELDS.md#tc-fields-d-001-02)。

## LOG-FIELDS-D-002 · 字段显隐与拖拽顺序

拖拽后的visibleFields影响结果列顺序。

- 类型：atomic；上级总览：LOG-FIELDS-001；优先级：P1。
- 具体分支：`handleVisibleMoveEnd()`。
- 源码：[src/views/retrieve-v2/field-filter-comp/index.tsx:337](../../../src/views/retrieve-v2/field-filter-comp/index.tsx#L337)。
- 用例：[TC-FIELDS-D-002-01](../../测试用例/模块细节/FIELDS.md#tc-fields-d-002-01)、[TC-FIELDS-D-002-02](../../测试用例/模块细节/FIELDS.md#tc-fields-d-002-02)。

## LOG-FIELDS-D-003 · 对象树折叠与内置字段查看更多

字段树展开与内置/隐藏字段截断列表独立。

- 类型：atomic；上级总览：LOG-FIELDS-001；优先级：P1。
- 具体分支：`expandChange(TreeNode`。
- 源码：[src/views/retrieve-v2/field-filter-comp/index.tsx:427](../../../src/views/retrieve-v2/field-filter-comp/index.tsx#L427)。
- 用例：[TC-FIELDS-D-003-01](../../测试用例/模块细节/FIELDS.md#tc-fields-d-003-01)、[TC-FIELDS-D-003-02](../../测试用例/模块细节/FIELDS.md#tc-fields-d-003-02)。

## LOG-FIELDS-D-004 · 别名对象展开不重复提交

展开插入children，收起移除；提交排除虚拟对象行。

- 类型：atomic；上级总览：LOG-FIELDS-002；优先级：P1。
- 具体分支：`expandObject =`。
- 源码：[src/views/retrieve-v2/field-filter-comp/update/field-alias.vue:107](../../../src/views/retrieve-v2/field-filter-comp/update/field-alias.vue#L107)。
- 用例：[TC-FIELDS-D-004-01](../../测试用例/模块细节/FIELDS.md#tc-fields-d-004-01)、[TC-FIELDS-D-004-02](../../测试用例/模块细节/FIELDS.md#tc-fields-d-004-02)。

## LOG-FIELDS-D-005 · 别名非空过滤与校验失败保留

提交先校验，过滤空query_alias；成功刷新字段信息。

- 类型：atomic；上级总览：LOG-FIELDS-002；优先级：P1。
- 具体分支：`await checkQueryAlias()`。
- 源码：[src/views/retrieve-v2/field-filter-comp/update/field-alias.vue:60](../../../src/views/retrieve-v2/field-filter-comp/update/field-alias.vue#L60)。
- 用例：[TC-FIELDS-D-005-01](../../测试用例/模块细节/FIELDS.md#tc-fields-d-005-01)、[TC-FIELDS-D-005-02](../../测试用例/模块细节/FIELDS.md#tc-fields-d-005-02)。

## LOG-FIELDS-D-006 · 字段图例单击与Shift多选

单击独显/恢复全部；Shift切换单项，单图例不切换。

- 类型：atomic；上级总览：LOG-FIELDS-003；优先级：P1。
- 具体分支：`handleLegendEvent(`。
- 源码：[src/views/retrieve-v2/field-filter-comp/field-analysis.tsx:538](../../../src/views/retrieve-v2/field-filter-comp/field-analysis.tsx#L538)。
- 用例：[TC-FIELDS-D-006-01](../../测试用例/模块细节/FIELDS.md#tc-fields-d-006-01)、[TC-FIELDS-D-006-02](../../测试用例/模块细节/FIELDS.md#tc-fields-d-006-02)。

## LOG-FIELDS-D-007 · 图例分页滚轮与边界

页码钳在1到legendMaxPageNum。

- 类型：atomic；上级总览：LOG-FIELDS-003；优先级：P1。
- 具体分支：`legendWheel =`。
- 源码：[src/views/retrieve-v2/field-filter-comp/field-analysis.tsx:599](../../../src/views/retrieve-v2/field-filter-comp/field-analysis.tsx#L599)。
- 用例：[TC-FIELDS-D-007-01](../../测试用例/模块细节/FIELDS.md#tc-fields-d-007-01)、[TC-FIELDS-D-007-02](../../测试用例/模块细节/FIELDS.md#tc-fields-d-007-02)。

## LOG-FIELDS-D-008 · 统计请求取消与资源释放

销毁清理图表和请求资源。

- 类型：atomic；上级总览：LOG-FIELDS-004；优先级：P0。
- 具体分支：`cleanupResources()`。
- 源码：[src/views/retrieve-v2/field-filter-comp/field-analysis.tsx:187](../../../src/views/retrieve-v2/field-filter-comp/field-analysis.tsx#L187)。
- 用例：[TC-FIELDS-D-008-01](../../测试用例/模块细节/FIELDS.md#tc-fields-d-008-01)、[TC-FIELDS-D-008-02](../../测试用例/模块细节/FIELDS.md#tc-fields-d-008-02)。

## LOG-FIELDS-D-009 · 模板导出保留显示字段和排序

纯前端导出 name/sort_list/display_fields/index 身份。

- 类型：atomic；上级总览：LOG-FIELDS-005；优先级：P1。
- 具体分支：`handleFieldConfigExport`。
- 源码：[src/views/retrieve-v2/result-comp/update/fields-setting.vue:450](../../../../src/views/retrieve-v2/result-comp/update/fields-setting.vue#L450)。
- 用例：[TC-FIELDS-D-009-01](../../测试用例/模块细节/FIELDS.md#tc-fields-d-009-01)、[TC-FIELDS-D-009-02](../../测试用例/模块细节/FIELDS.md#tc-fields-d-009-02)。

## LOG-FIELDS-D-010 · 导入失败保留原配置

JSON.parse 失败提示；结构错误靠 API 失败后 initRequestConfigListShow 回滚。

- 类型：atomic；上级总览：LOG-FIELDS-006；优先级：P0。
- 具体分支：`handleFieldConfigImport`。
- 源码：[src/views/retrieve-v2/result-comp/update/fields-setting.vue:53](../../../../src/views/retrieve-v2/result-comp/update/fields-setting.vue#L53)。
- 用例：[TC-FIELDS-D-010-01](../../测试用例/模块细节/FIELDS.md#tc-fields-d-010-01)、[TC-FIELDS-D-010-02](../../测试用例/模块细节/FIELDS.md#tc-fields-d-010-02)。

## LOG-FIELDS-D-011 · 字段统计查看全部与全量下载

查看全部打开侧栏；下载 limit=distinct_count 且走 fetch_value_list。

- 类型：atomic；上级总览：LOG-FIELDS-003；优先级：P1。
- 具体分支：`downloadFieldStatistics`。
- 源码：[src/views/retrieve-v2/field-filter-comp/field-item.tsx:261](../../../../src/views/retrieve-v2/field-filter-comp/field-item.tsx#L261)。
- 用例：[TC-FIELDS-D-011-01](../../测试用例/模块细节/FIELDS.md#tc-fields-d-011-01)、[TC-FIELDS-D-011-02](../../测试用例/模块细节/FIELDS.md#tc-fields-d-011-02)。

## LOG-FIELDS-D-012 · 字段设置入口显示状态

联合/外部/场景隐藏别名或整块设置；模板入口才有导入导出。

- 类型：atomic；上级总览：LOG-FIELDS-001；优先级：P1。
- 具体分支：`isFieldSettingShow`。
- 源码：[src/views/retrieve-v2/field-filter-comp/update/field-setting.vue:45](../../../../src/views/retrieve-v2/field-filter-comp/update/field-setting.vue#L45)。
- 用例：[TC-FIELDS-D-012-01](../../测试用例/模块细节/FIELDS.md#tc-fields-d-012-01)、[TC-FIELDS-D-012-02](../../测试用例/模块细节/FIELDS.md#tc-fields-d-012-02)。
