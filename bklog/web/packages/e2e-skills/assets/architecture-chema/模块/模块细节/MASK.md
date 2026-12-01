# MASK：控件与状态细节

[全模块自测入口](../../验证方案/全模块自测.md)

本页包含7个细项、14条样本用例。源码行为与验收契约分开：下述行为来自指定符号，预期是待实测目标；含“契约”的异常项不表示代码已经保证。

## 操作与状态关系

这是业务状态关系归纳，不是完整函数调用图。

```mermaid
flowchart LR
  N0["字段或表达式"]
  N1["调试及遮盖配置"]
  N2["采集或索引身份"]
  N3["保存及清空规则"]
  N0 --> N1
  N1 --> N2
  N2 --> N3
  N2 --> E["校验失败或请求异常"]
  E --> N1
  N3 --> X["取消 离页或切作用域"]
```

## LOG-MASK-D-001 · 字段匹配与表达式至少保留一项

字段与表达式开关互相约束，关闭会清对应配置。

- 类型：atomic；上级总览：LOG-MASK-001；优先级：P0。
- 具体分支：`handleChangeFieldCheck`。
- 源码：[src/components/log-masking/masking-add-rule.tsx:416](../../../src/components/log-masking/masking-add-rule.tsx#L416)。
- 用例：[TC-MASK-D-001-01](../../测试用例/模块细节/MASK.md#tc-mask-d-001-01)、[TC-MASK-D-001-02](../../测试用例/模块细节/MASK.md#tc-mask-d-001-02)。

## LOG-MASK-D-002 · 表达式调试与保存隔离

调试使用样例与当前match_pattern，保存另走表单验证。

- 类型：atomic；上级总览：LOG-MASK-001；优先级：P0。
- 具体分支：`async handleDebugging()`。
- 源码：[src/components/log-masking/masking-add-rule.tsx:367](../../../src/components/log-masking/masking-add-rule.tsx#L367)。
- 用例：[TC-MASK-D-002-01](../../测试用例/模块细节/MASK.md#tc-mask-d-002-01)、[TC-MASK-D-002-02](../../测试用例/模块细节/MASK.md#tc-mask-d-002-02)。

## LOG-MASK-D-003 · 遮盖数量输入边界

遮盖长度失焦处理与最终表单验证共同决定参数。

- 类型：atomic；上级总览：LOG-MASK-002；优先级：P0。
- 具体分支：`handleChangeCoverNumber()`。
- 源码：[src/components/log-masking/masking-add-rule.tsx:455](../../../src/components/log-masking/masking-add-rule.tsx#L455)。
- 用例：[TC-MASK-D-003-01](../../测试用例/模块细节/MASK.md#tc-mask-d-003-01)、[TC-MASK-D-003-02](../../测试用例/模块细节/MASK.md#tc-mask-d-003-02)。

## LOG-MASK-D-004 · 字段路径去空白与特殊字符

匹配字段失焦进行值处理。

- 类型：atomic；上级总览：LOG-MASK-002；优先级：P1。
- 具体分支：`handleValueBlur`。
- 源码：[src/components/log-masking/masking-add-rule.tsx:435](../../../src/components/log-masking/masking-add-rule.tsx#L435)。
- 用例：[TC-MASK-D-004-01](../../测试用例/模块细节/MASK.md#tc-mask-d-004-01)、[TC-MASK-D-004-02](../../测试用例/模块细节/MASK.md#tc-mask-d-004-02)。

## LOG-MASK-D-005 · 采集ID和索引ID路由分流

bkdata/es走索引参数，普通采集读取collector详情。

- 类型：atomic；上级总览：LOG-MASK-003；优先级：P0。
- 具体分支：`const useIndexSetParam`。
- 源码：[src/views/manage-v2/log-collection/components/masking-operation/index.tsx:61](../../../src/views/manage-v2/log-collection/components/masking-operation/index.tsx#L61)。
- 用例：[TC-MASK-D-005-01](../../测试用例/模块细节/MASK.md#tc-mask-d-005-01)、[TC-MASK-D-005-02](../../测试用例/模块细节/MASK.md#tc-mask-d-005-02)。

## LOG-MASK-D-006 · 空规则配置与删除已有配置

无field_configs且非更新可直接返回；已有配置更新不能因此跳过清空。

- 类型：atomic；上级总览：LOG-MASK-003；优先级：P0。
- 具体分支：`const submitSelectRule`。
- 源码：[src/views/manage-v2/log-collection/components/masking-operation/index.tsx:136](../../../src/views/manage-v2/log-collection/components/masking-operation/index.tsx#L136)。
- 用例：[TC-MASK-D-006-01](../../测试用例/模块细节/MASK.md#tc-mask-d-006-01)、[TC-MASK-D-006-02](../../测试用例/模块细节/MASK.md#tc-mask-d-006-02)。

## LOG-MASK-D-007 · 脱敏开关关闭的直接地址访问

功能不可用时重定向检索。

- 类型：atomic；上级总览：LOG-MASK-003；优先级：P1。
- 具体分支：`if (!store.getters.isShowMaskingTemplate)`。
- 源码：[src/views/manage-v2/log-collection/components/masking-operation/index.tsx:122](../../../src/views/manage-v2/log-collection/components/masking-operation/index.tsx#L122)。
- 用例：[TC-MASK-D-007-01](../../测试用例/模块细节/MASK.md#tc-mask-d-007-01)、[TC-MASK-D-007-02](../../测试用例/模块细节/MASK.md#tc-mask-d-007-02)。

## LOG-MASK-D-008 · 已应用规则同步与停用删除保护

accessNum>0 时停用/删除先确认；字段配置用 handleAllSync 合并 new_rule。

- 类型：atomic；上级总览：LOG-MASK-002；优先级：P0。
- 具体分支：`handleStopOrDeleteRule`。
- 源码：[src/components/log-masking/masking-setting.tsx:442](../../../../src/components/log-masking/masking-setting.tsx#L442)。
- 用例：[TC-MASK-D-008-01](../../测试用例/模块细节/MASK.md#tc-mask-d-008-01)、[TC-MASK-D-008-02](../../测试用例/模块细节/MASK.md#tc-mask-d-008-02)。

## LOG-MASK-D-009 · 字段固定刷新失焦预览与新建规则

内置字段固定分组；挂载自动拉采样；失焦才预览；可新建规则。

- 类型：atomic；上级总览：LOG-MASK-003；优先级：P1。
- 具体分支：`handleRefreshConfigStr`。
- 源码：[src/components/log-masking/masking-field-input.tsx:113](../../../../src/components/log-masking/masking-field-input.tsx#L113)。
- 用例：[TC-MASK-D-009-01](../../测试用例/模块细节/MASK.md#tc-mask-d-009-01)、[TC-MASK-D-009-02](../../测试用例/模块细节/MASK.md#tc-mask-d-009-02)。
