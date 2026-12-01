# AUTH：控件与状态细节

[全模块自测入口](../../验证方案/全模块自测.md)

本页包含8个细项、16条样本用例。源码行为与验收契约分开：下述行为来自指定符号，预期是待实测目标；含“契约”的异常项不表示代码已经保证。

## 操作与状态关系

这是业务状态关系归纳，不是完整函数调用图。

```mermaid
flowchart LR
  N0["授权视角"]
  N1["动作与资源选择"]
  N2["有效期及用户校验"]
  N3["逐项授权及审批"]
  N0 --> N1
  N1 --> N2
  N2 --> N3
  N2 --> E["校验失败或请求异常"]
  E --> N1
  N3 --> X["取消 离页或切作用域"]
```

## LOG-AUTH-D-001 · 授权视角用户/资源/审批切换

视角切换影响表格和请求语义。

- 类型：atomic；上级总览：LOG-AUTH-001；优先级：P0。
- 具体分支：`handleAngleTabChange`。
- 源码：[src/views/authorization/authorization-list.tsx:479](../../../src/views/authorization/authorization-list.tsx#L479)。
- 用例：[TC-AUTH-D-001-01](../../测试用例/模块细节/AUTH.md#tc-auth-d-001-01)、[TC-AUTH-D-001-02](../../测试用例/模块细节/AUTH.md#tc-auth-d-001-02)。

## LOG-AUTH-D-002 · 单项动作切换清资源

切action_id先清resources再加载新资源。

- 类型：atomic；上级总览：LOG-AUTH-002；优先级：P0。
- 具体分支：`async handleActionChange`。
- 源码：[src/views/authorization/authorization-dialog.tsx:167](../../../src/views/authorization/authorization-dialog.tsx#L167)。
- 用例：[TC-AUTH-D-002-01](../../测试用例/模块细节/AUTH.md#tc-auth-d-002-01)、[TC-AUTH-D-002-02](../../测试用例/模块细节/AUTH.md#tc-auth-d-002-02)。

## LOG-AUTH-D-003 · 批量动作移除与缓存隔离

已移除动作清actionCatchSelectObj；保留动作恢复各自选择。

- 类型：atomic；上级总览：LOG-AUTH-002；优先级：P1。
- 具体分支：`handleClickActionList`。
- 源码：[src/views/authorization/authorization-dialog.tsx:175](../../../src/views/authorization/authorization-dialog.tsx#L175)。
- 用例：[TC-AUTH-D-003-01](../../测试用例/模块细节/AUTH.md#tc-auth-d-003-01)、[TC-AUTH-D-003-02](../../测试用例/模块细节/AUTH.md#tc-auth-d-003-02)。

## LOG-AUTH-D-004 · 授权到期日上下界与当天结束

过去日期与一年后当天及之后禁选；保存到23:59:59。

- 类型：atomic；上级总览：LOG-AUTH-002；优先级：P0。
- 具体分支：`disabledDate(val)`。
- 源码：[src/views/authorization/authorization-dialog.tsx:229](../../../src/views/authorization/authorization-dialog.tsx#L229)。
- 用例：[TC-AUTH-D-004-01](../../测试用例/模块细节/AUTH.md#tc-auth-d-004-01)、[TC-AUTH-D-004-02](../../测试用例/模块细节/AUTH.md#tc-auth-d-004-02)。

## LOG-AUTH-D-005 · 授权用户换行空白归一

提交前去换行和外侧空格。

- 类型：atomic；上级总览：LOG-AUTH-002；优先级：P1。
- 具体分支：`authorized_users: rest.authorized_users.map`。
- 源码：[src/views/authorization/authorization-dialog.tsx:314](../../../src/views/authorization/authorization-dialog.tsx#L314)。
- 用例：[TC-AUTH-D-005-01](../../测试用例/模块细节/AUTH.md#tc-auth-d-005-01)、[TC-AUTH-D-005-02](../../测试用例/模块细节/AUTH.md#tc-auth-d-005-02)。

## LOG-AUTH-D-006 · 批量授权部分失败和审批语义

批量请求并行；UI取首个结果决定need_approval。

- 类型：atomic；上级总览：LOG-AUTH-002；优先级：P0。
- 具体分支：`const resList = await Promise.all`。
- 源码：[src/views/authorization/authorization-dialog.tsx:288](../../../src/views/authorization/authorization-dialog.tsx#L288)。
- 用例：[TC-AUTH-D-006-01](../../测试用例/模块细节/AUTH.md#tc-auth-d-006-01)、[TC-AUTH-D-006-02](../../测试用例/模块细节/AUTH.md#tc-auth-d-006-02)。

## LOG-AUTH-D-007 · 取消延迟清理与快速重开

取消后300ms清批量缓存。

- 类型：atomic；上级总览：LOG-AUTH-002；优先级：P1。
- 具体分支：`handleCancel(val?: boolean)`。
- 源码：[src/views/authorization/authorization-dialog.tsx:242](../../../src/views/authorization/authorization-dialog.tsx#L242)。
- 用例：[TC-AUTH-D-007-01](../../测试用例/模块细节/AUTH.md#tc-auth-d-007-01)、[TC-AUTH-D-007-02](../../测试用例/模块细节/AUTH.md#tc-auth-d-007-02)。

## LOG-AUTH-D-008 · 授权列表列过滤和页码

列过滤与状态、关键词、列显隐分别管理。

- 类型：atomic；上级总览：LOG-AUTH-003；优先级：P1。
- 具体分支：`handleFilterChange(filters`。
- 源码：[src/views/authorization/authorization-list.tsx:693](../../../src/views/authorization/authorization-list.tsx#L693)。
- 用例：[TC-AUTH-D-008-01](../../测试用例/模块细节/AUTH.md#tc-auth-d-008-01)、[TC-AUTH-D-008-02](../../测试用例/模块细节/AUTH.md#tc-auth-d-008-02)。

## LOG-AUTH-D-009 · 维护人与角色限制提交

createOrUpdateAuthUser 提交 maintainer；角色限制过滤非法用户。

- 类型：atomic；上级总览：LOG-AUTH-004；优先级：P0。
- 具体分支：`createOrUpdateAuthUser`。
- 源码：[src/views/authorization/authorization-list.tsx:456](../../../../src/views/authorization/authorization-list.tsx#L456)。
- 用例：[TC-AUTH-D-009-01](../../测试用例/模块细节/AUTH.md#tc-auth-d-009-01)、[TC-AUTH-D-009-02](../../测试用例/模块细节/AUTH.md#tc-auth-d-009-02)。
