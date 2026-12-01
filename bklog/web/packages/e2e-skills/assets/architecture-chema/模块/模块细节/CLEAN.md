# CLEAN：控件与状态细节

[全模块自测入口](../../验证方案/全模块自测.md)

本页包含14个细项、28条样本用例。源码行为与验收契约分开：下述行为来自指定符号，预期是待实测目标；含“契约”的异常项不表示代码已经保证。

## 操作与状态关系

这是业务状态关系归纳，不是完整函数调用图。

```mermaid
flowchart LR
  N0["草稿或模板"]
  N1["清洗模式与展开深度"]
  N2["调试和字段合并"]
  N3["保存同步及导入"]
  N0 --> N1
  N1 --> N2
  N2 --> N3
  N2 --> E["校验失败或请求异常"]
  E --> N1
  N3 --> X["取消 离页或切作用域"]
```

## LOG-CLEAN-D-001 · 额外JSON展开深度1/2/3/无限

深度选择与retain_extra_json及功能开关共同作用。

- 类型：atomic；上级总览：LOG-CLEAN-001；优先级：P0。
- 具体分支：`handleExpandDepthSelected`。
- 源码：[src/views/manage-v2/log-collection/components/create-operation/step3-clean.tsx:503](../../../src/views/manage-v2/log-collection/components/create-operation/step3-clean.tsx#L503)。
- 用例：[TC-CLEAN-D-001-01](../../测试用例/模块细节/CLEAN.md#tc-clean-d-001-01)、[TC-CLEAN-D-001-02](../../测试用例/模块细节/CLEAN.md#tc-clean-d-001-02)。

## LOG-CLEAN-D-002 · 编辑展开深度的二次确认

已有清洗配置变更深度可能需要确认。

- 类型：atomic；上级总览：LOG-CLEAN-001；优先级：P1。
- 具体分支：`needConfirmExpandDepthChange()`。
- 源码：[src/views/manage-v2/log-collection/components/create-operation/step3-clean.tsx:524](../../../src/views/manage-v2/log-collection/components/create-operation/step3-clean.tsx#L524)。
- 用例：[TC-CLEAN-D-002-01](../../测试用例/模块细节/CLEAN.md#tc-clean-d-002-01)、[TC-CLEAN-D-002-02](../../测试用例/模块细节/CLEAN.md#tc-clean-d-002-02)。

## LOG-CLEAN-D-003 · 清洗模板选择与异步详情

相同模板避免重复加载，详情受生命周期控制。

- 类型：atomic；上级总览：LOG-CLEAN-003；优先级：P0。
- 具体分支：`currentSelectedTemplate.value?.clean_template_id`。
- 源码：[src/views/manage-v2/log-collection/components/create-operation/step3-clean.tsx:560](../../../src/views/manage-v2/log-collection/components/create-operation/step3-clean.tsx#L560)。
- 用例：[TC-CLEAN-D-003-01](../../测试用例/模块细节/CLEAN.md#tc-clean-d-003-01)、[TC-CLEAN-D-003-02](../../测试用例/模块细节/CLEAN.md#tc-clean-d-003-02)。

## LOG-CLEAN-D-004 · 清洗模板JSON导入与重复提交

导入状态与文件内容独立校验。

- 类型：atomic；上级总览：LOG-CLEAN-006；优先级：P1。
- 具体分支：`const handleImport`。
- 源码：[src/views/manage-v2/log-clean/clean-template/list.tsx:442](../../../src/views/manage-v2/log-clean/clean-template/list.tsx#L442)。
- 用例：[TC-CLEAN-D-004-01](../../测试用例/模块细节/CLEAN.md#tc-clean-d-004-01)、[TC-CLEAN-D-004-02](../../测试用例/模块细节/CLEAN.md#tc-clean-d-004-02)。

## LOG-CLEAN-D-005 · 草稿同步入口与非草稿限制

同步入口有DRAFT条件，不能按普通编辑等价处理。

- 类型：atomic；上级总览：LOG-CLEAN-004；优先级：P1。
- 具体分支：`disabled={row.status !==`。
- 源码：[src/views/manage-v2/log-clean/clean-template/list.tsx:722](../../../src/views/manage-v2/log-clean/clean-template/list.tsx#L722)。
- 用例：[TC-CLEAN-D-005-01](../../测试用例/模块细节/CLEAN.md#tc-clean-d-005-01)、[TC-CLEAN-D-005-02](../../测试用例/模块细节/CLEAN.md#tc-clean-d-005-02)。

## LOG-CLEAN-D-006 · 模板详情字段与采集项页签

点击字段数或采集项数指定不同initialTab。

- 类型：atomic；上级总览：LOG-CLEAN-004；优先级：P1。
- 具体分支：`handleOpenDetailSlider`。
- 源码：[src/views/manage-v2/log-clean/clean-template/list.tsx:502](../../../src/views/manage-v2/log-clean/clean-template/list.tsx#L502)。
- 用例：[TC-CLEAN-D-006-01](../../测试用例/模块细节/CLEAN.md#tc-clean-d-006-01)、[TC-CLEAN-D-006-02](../../测试用例/模块细节/CLEAN.md#tc-clean-d-006-02)。

## LOG-CLEAN-D-007 · Grok搜索、内置筛选与排序

is_builtin/updated_by筛选与分页排序共同构造列表。

- 类型：atomic；上级总览：LOG-CLEAN-005；优先级：P1。
- 具体分支：`const handleFilterChange`。
- 源码：[src/views/manage-v2/grok-manage/index.tsx:231](../../../src/views/manage-v2/grok-manage/index.tsx#L231)。
- 用例：[TC-CLEAN-D-007-01](../../测试用例/模块细节/CLEAN.md#tc-clean-d-007-01)、[TC-CLEAN-D-007-02](../../测试用例/模块细节/CLEAN.md#tc-clean-d-007-02)。

## LOG-CLEAN-D-008 · Grok新建编辑取消与删除失败

对话框保存根据编辑身份调用不同请求。

- 类型：atomic；上级总览：LOG-CLEAN-005；优先级：P1。
- 具体分支：`const handleDialogConfirm`。
- 源码：[src/views/manage-v2/grok-manage/index.tsx:279](../../../src/views/manage-v2/grok-manage/index.tsx#L279)。
- 用例：[TC-CLEAN-D-008-01](../../测试用例/模块细节/CLEAN.md#tc-clean-d-008-01)、[TC-CLEAN-D-008-02](../../测试用例/模块细节/CLEAN.md#tc-clean-d-008-02)。

## LOG-CLEAN-D-009 · 分隔符、正则/Grok清洗参数

清洗模式决定separator或separator_regexp/is_grok；模板与采集预览接口不同。

- 类型：atomic；上级总览：LOG-CLEAN-001；优先级：P0。
- 具体分支：`const debugHandler`。
- 源码：[src/views/manage-v2/log-collection/components/create-operation/step3-clean.tsx:922](../../../src/views/manage-v2/log-collection/components/create-operation/step3-clean.tsx#L922)。
- 用例：[TC-CLEAN-D-009-01](../../测试用例/模块细节/CLEAN.md#tc-clean-d-009-01)、[TC-CLEAN-D-009-02](../../测试用例/模块细节/CLEAN.md#tc-clean-d-009-02)。

## LOG-CLEAN-D-010 · 仅刷新值与重新清洗保留配置

刷新值保留字段配置；重新清洗先缓存并合并旧配置。

- 类型：atomic；上级总览：LOG-CLEAN-001；优先级：P0。
- 具体分支：`const isRefresh = type === 'refresh'`。
- 源码：[src/views/manage-v2/log-collection/components/create-operation/step3-clean.tsx:923](../../../src/views/manage-v2/log-collection/components/create-operation/step3-clean.tsx#L923)。
- 用例：[TC-CLEAN-D-010-01](../../测试用例/模块细节/CLEAN.md#tc-clean-d-010-01)、[TC-CLEAN-D-010-02](../../测试用例/模块细节/CLEAN.md#tc-clean-d-010-02)。

## LOG-CLEAN-D-011 · Grok调试成功门槛及修改失效

只有SUCCESS可提交，pattern/sample变化使调试状态变CHANGED。

- 类型：atomic；上级总览：LOG-CLEAN-005；优先级：P0。
- 具体分支：`const canSubmit`。
- 源码：[src/views/manage-v2/grok-manage/grok-slider.tsx:116](../../../src/views/manage-v2/grok-manage/grok-slider.tsx#L116)。
- 用例：[TC-CLEAN-D-011-01](../../测试用例/模块细节/CLEAN.md#tc-clean-d-011-01)、[TC-CLEAN-D-011-02](../../测试用例/模块细节/CLEAN.md#tc-clean-d-011-02)。

## LOG-CLEAN-D-012 · 模板导入与保存的业务校验

格式正确仍须通过模板内容校验。

- 类型：atomic；上级总览：LOG-CLEAN-006；优先级：P1。
- 具体分支：`const handleImport`。
- 源码：[src/views/manage-v2/log-clean/clean-template/list.tsx:442](../../../src/views/manage-v2/log-clean/clean-template/list.tsx#L442)。
- 用例：[TC-CLEAN-D-012-01](../../测试用例/模块细节/CLEAN.md#tc-clean-d-012-01)、[TC-CLEAN-D-012-02](../../测试用例/模块细节/CLEAN.md#tc-clean-d-012-02)。

## LOG-CLEAN-D-013 · 草稿恢复模板关联和展开深度

草稿包含etl参数、可见业务、模板关联和展开深度。

- 类型：atomic；上级总览：LOG-CLEAN-002；优先级：P0。
- 具体分支：`const getCleanStash`。
- 源码：[src/views/manage-v2/log-collection/components/create-operation/step3-clean.tsx:731](../../../src/views/manage-v2/log-collection/components/create-operation/step3-clean.tsx#L731)。
- 用例：[TC-CLEAN-D-013-01](../../测试用例/模块细节/CLEAN.md#tc-clean-d-013-01)、[TC-CLEAN-D-013-02](../../测试用例/模块细节/CLEAN.md#tc-clean-d-013-02)。

## LOG-CLEAN-D-014 · 清洗配置差异与离开恢复

表单差异用于离开/保存判断。

- 类型：atomic；上级总览：LOG-CLEAN-002；优先级：P1。
- 具体分支：`const hasConfigChanged`。
- 源码：[src/views/manage-v2/log-collection/components/create-operation/step3-clean.tsx:638](../../../src/views/manage-v2/log-collection/components/create-operation/step3-clean.tsx#L638)。
- 用例：[TC-CLEAN-D-014-01](../../测试用例/模块细节/CLEAN.md#tc-clean-d-014-01)、[TC-CLEAN-D-014-02](../../测试用例/模块细节/CLEAN.md#tc-clean-d-014-02)。

## LOG-CLEAN-D-015 · 独立清洗列表查询分页与删除

requestData 带 page/pagesize；operateHandler 分流编辑/删除。

- 类型：atomic；上级总览：LOG-CLEAN-007；优先级：P0。
- 具体分支：`requestData`。
- 源码：[src/views/manage/log-clean/clean-manage/list.vue:270](../../../../src/views/manage/log-clean/clean-manage/list.vue#L270)。
- 用例：[TC-CLEAN-D-015-01](../../测试用例/模块细节/CLEAN.md#tc-clean-d-015-01)、[TC-CLEAN-D-015-02](../../测试用例/模块细节/CLEAN.md#tc-clean-d-015-02)。

## LOG-CLEAN-D-016 · 模板全部同步范围与导出失败

同步前展示采集项/索引集范围，同步后展示成功失败数；导出失败静默。

- 类型：atomic；上级总览：LOG-CLEAN-004；优先级：P1。
- 具体分支：`summaryList`。
- 源码：[src/views/manage-v2/log-clean/clean-template/sync-slider.tsx:117](../../../../src/views/manage-v2/log-clean/clean-template/sync-slider.tsx#L117)。
- 用例：[TC-CLEAN-D-016-01](../../测试用例/模块细节/CLEAN.md#tc-clean-d-016-01)、[TC-CLEAN-D-016-02](../../测试用例/模块细节/CLEAN.md#tc-clean-d-016-02)。

## LOG-CLEAN-D-017 · Grok 联想键盘选择与关闭清理

光标在 %{} 出候选；搜索分页；键盘选择替换；关闭清 currentKeyword。

- 类型：atomic；上级总览：LOG-CLEAN-005；优先级：P1。
- 具体分支：`handleGrokSelect`。
- 源码：[src/views/manage-v2/grok-manage/components/grok-input.tsx:417](../../../../src/views/manage-v2/grok-manage/components/grok-input.tsx#L417)。
- 用例：[TC-CLEAN-D-017-01](../../测试用例/模块细节/CLEAN.md#tc-clean-d-017-01)、[TC-CLEAN-D-017-02](../../测试用例/模块细节/CLEAN.md#tc-clean-d-017-02)。
