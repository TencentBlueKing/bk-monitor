# REPORT：控件与状态细节

[全模块自测入口](../../验证方案/全模块自测.md)

本页包含8个细项、16条样本用例。源码行为与验收契约分开：下述行为来自指定符号，预期是待实测目标；含“契约”的异常项不表示代码已经保证。

## 操作与状态关系

这是业务状态关系归纳，不是完整函数调用图。

```mermaid
flowchart LR
  N0["内容和日志条数"]
  N1["频率与日期"]
  N2["接收人和生效范围"]
  N3["提交或管理iframe"]
  N0 --> N1
  N1 --> N2
  N2 --> N3
  N2 --> E["校验失败或请求异常"]
  E --> N1
  N3 --> X["取消 离页或切作用域"]
```

## LOG-REPORT-D-001 · 每周/月频率必选日期

weekly要求week_list，monthly要求day_list。

- 类型：atomic；上级总览：LOG-REPORT-002；优先级：P1。
- 具体分支：`case FrequencyType.weekly`。
- 源码：[src/views/retrieve-v3/search-result/log-clustering/top-operation/email-subscription/create-subscription/subscription-form/send-config/index.tsx:147](../../../src/views/retrieve-v3/search-result/log-clustering/top-operation/email-subscription/create-subscription/subscription-form/send-config/index.tsx#L147)。
- 用例：[TC-REPORT-D-001-01](../../测试用例/模块细节/REPORT.md#tc-report-d-001-01)、[TC-REPORT-D-001-02](../../测试用例/模块细节/REPORT.md#tc-report-d-001-02)。

## LOG-REPORT-D-002 · 自定义小时0.5至24及去重

零/NaN拒绝，范围外钳制，已存在数值直接选择。

- 类型：atomic；上级总览：LOG-REPORT-002；优先级：P1。
- 具体分支：`const handleEnterCustomHour`。
- 源码：[src/views/retrieve-v3/search-result/log-clustering/top-operation/email-subscription/create-subscription/subscription-form/send-config/index.tsx:393](../../../src/views/retrieve-v3/search-result/log-clustering/top-operation/email-subscription/create-subscription/subscription-form/send-config/index.tsx#L393)。
- 用例：[TC-REPORT-D-002-01](../../测试用例/模块细节/REPORT.md#tc-report-d-002-01)、[TC-REPORT-D-002-02](../../测试用例/模块细节/REPORT.md#tc-report-d-002-02)。

## LOG-REPORT-D-003 · 订阅自己与指定收件人

self跳过指定渠道校验，指定订阅至少一启用渠道。

- 类型：atomic；上级总览：LOG-REPORT-002；优先级：P0。
- 具体分支：`subscriber_type === 'self'`。
- 源码：[src/views/retrieve-v3/search-result/log-clustering/top-operation/email-subscription/create-subscription/subscription-form/send-config/index.tsx:162](../../../src/views/retrieve-v3/search-result/log-clustering/top-operation/email-subscription/create-subscription/subscription-form/send-config/index.tsx#L162)。
- 用例：[TC-REPORT-D-003-01](../../测试用例/模块细节/REPORT.md#tc-report-d-003-01)、[TC-REPORT-D-003-02](../../测试用例/模块细节/REPORT.md#tc-report-d-003-02)。

## LOG-REPORT-D-004 · 邮件格式与关闭渠道旧值

启用email逐个验证地址。

- 类型：atomic；上级总览：LOG-REPORT-002；优先级：P0。
- 具体分支：`const emailRegex`。
- 源码：[src/views/retrieve-v3/search-result/log-clustering/top-operation/email-subscription/create-subscription/subscription-form/send-config/index.tsx:139](../../../src/views/retrieve-v3/search-result/log-clustering/top-operation/email-subscription/create-subscription/subscription-form/send-config/index.tsx#L139)。
- 用例：[TC-REPORT-D-004-01](../../测试用例/模块细节/REPORT.md#tc-report-d-004-01)、[TC-REPORT-D-004-02](../../测试用例/模块细节/REPORT.md#tc-report-d-004-02)。

## LOG-REPORT-D-005 · 生效时间严格先后与无期限

起点必填，结束空代表无期限；有结束要求start<end。

- 类型：atomic；上级总览：LOG-REPORT-002；优先级：P0。
- 具体分支：`const [start, end] = formData.value.timerange`。
- 源码：[src/views/retrieve-v3/search-result/log-clustering/top-operation/email-subscription/create-subscription/subscription-form/send-config/index.tsx:223](../../../src/views/retrieve-v3/search-result/log-clustering/top-operation/email-subscription/create-subscription/subscription-form/send-config/index.tsx#L223)。
- 用例：[TC-REPORT-D-005-01](../../测试用例/模块细节/REPORT.md#tc-report-d-005-01)、[TC-REPORT-D-005-02](../../测试用例/模块细节/REPORT.md#tc-report-d-005-02)。

## LOG-REPORT-D-006 · 日志展示条数0与整数规则

实现允许>=0且非小数，文案却称正整数。

- 类型：atomic；上级总览：LOG-REPORT-002；优先级：P1。
- 具体分支：`scenario_config__log_display_count`。
- 源码：[src/views/retrieve-v3/search-result/log-clustering/top-operation/email-subscription/create-subscription/subscription-form/subscription-content/index.tsx:73](../../../src/views/retrieve-v3/search-result/log-clustering/top-operation/email-subscription/create-subscription/subscription-form/subscription-content/index.tsx#L73)。
- 用例：[TC-REPORT-D-006-01](../../测试用例/模块细节/REPORT.md#tc-report-d-006-01)、[TC-REPORT-D-006-02](../../测试用例/模块细节/REPORT.md#tc-report-d-006-02)。

## LOG-REPORT-D-007 · 保存时self收件人转换

提交前复制表单并规范self配置。

- 类型：atomic；上级总览：LOG-REPORT-002；优先级：P0。
- 具体分支：`cloneFormData.subscriber_type === 'self'`。
- 源码：[src/views/retrieve-v3/search-result/log-clustering/top-operation/email-subscription/create-subscription/subscription-form/index.tsx:76](../../../src/views/retrieve-v3/search-result/log-clustering/top-operation/email-subscription/create-subscription/subscription-form/index.tsx#L76)。
- 用例：[TC-REPORT-D-007-01](../../测试用例/模块细节/REPORT.md#tc-report-d-007-01)、[TC-REPORT-D-007-02](../../测试用例/模块细节/REPORT.md#tc-report-d-007-02)。

## LOG-REPORT-D-008 · 订阅管理iframe业务与环境

日志侧嵌入监控trace/report，needMenu=false。

- 类型：atomic；上级总览：LOG-REPORT-001；优先级：P1。
- 具体分支：`const targetSrc`。
- 源码：[src/views/manage/report-management/index.tsx:36](../../../src/views/manage/report-management/index.tsx#L36)。
- 用例：[TC-REPORT-D-008-01](../../测试用例/模块细节/REPORT.md#tc-report-d-008-01)、[TC-REPORT-D-008-02](../../测试用例/模块细节/REPORT.md#tc-report-d-008-02)。

## LOG-REPORT-D-009 · 相对时间附件新类与标题变量

相对 data_range；generate_attachment；is_show_new_pattern；标题变量与 is_link_enabled。

- 类型：atomic；上级总览：LOG-REPORT-001；优先级：P1。
- 具体分支：`generate_attachment`。
- 源码：[src/views/retrieve-v3/search-result/log-clustering/top-operation/email-subscription/create-subscription/subscription-form/subscription-content/index.tsx:63](../../../../src/views/retrieve-v3/search-result/log-clustering/top-operation/email-subscription/create-subscription/subscription-form/subscription-content/index.tsx#L63)。
- 用例：[TC-REPORT-D-009-01](../../测试用例/模块细节/REPORT.md#tc-report-d-009-01)、[TC-REPORT-D-009-02](../../测试用例/模块细节/REPORT.md#tc-report-d-009-02)。
