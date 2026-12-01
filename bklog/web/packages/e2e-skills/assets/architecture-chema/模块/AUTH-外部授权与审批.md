# 外部授权与审批

[返回总览](../README.md) · [测试用例](../测试用例/AUTH.md) · [流程图源](../流程图/AUTH.mmd)

## 职责与入口

用户/资源/审批视图 → 操作与资源选择 → 授权提交 → 审批或生效记录。

入口：`/#/external-auth/:activeNav?`。

前置条件：已登录，使用专用测试业务；菜单及资源权限可用。`packages/web-v1/**` 不属于本模块范围。

## 数据流与业务关系

```mermaid
flowchart LR
  N0["用户/资源/审批视图"]
  N1["操作与资源选择"]
  N2["授权提交"]
  N3["审批或生效记录"]
  N0 --> N1
  N1 --> N2
  N2 --> N3
```

图为基于下列源码的模块级关系归纳；箭头表示数据/业务先后关系，不等于每个节点之间都有直接函数调用。具体调用见[关键交互图](../流程图/关键交互.md)。

## 功能与验证要点

### LOG-AUTH-001 授权视图与过滤

- 功能路径：切换用户、资源、审批视图并按状态过滤翻页。
- 输出与验收预期：列表请求和展示与视图一致，分页切换保留过滤。
- 异常/边界：过滤为空后清除，切换空间再查询；预期：恢复当前空间列表，不残留另一视图/空间数据。
- 优先级：P1；数据集：`DATA-SPACE`。
- 用例：[TC-AUTH-001-N](../测试用例/AUTH.md#tc-auth-001-n)、[TC-AUTH-001-E](../测试用例/AUTH.md#tc-auth-001-e)。

### LOG-AUTH-002 授权创建与修改

- 功能路径：为测试用户选择操作、资源、有效期，提交并回查。
- 输出与验收预期：createOrUpdateExternalPermission 参数对应用户/操作/资源/时效；按返回展示审批或成功。
- 异常/边界：缺用户、缺资源或无授权权限时提交；预期：校验/权限反馈明确，不出现实际未生效的成功授权。
- 优先级：P0；数据集：`DATA-SPACE`。
- 用例：[TC-AUTH-002-N](../测试用例/AUTH.md#tc-auth-002-n)、[TC-AUTH-002-E](../测试用例/AUTH.md#tc-auth-002-e)。

### LOG-AUTH-003 撤销与审批链接

- 功能路径：查看测试审批记录链接；撤销专用测试授权。
- 输出与验收预期：链接指向该审批记录，撤销后状态回查一致。
- 异常/边界：取消撤销或撤销接口失败；预期：原授权状态保留，失败不显示已撤销。
- 优先级：P1；数据集：`DATA-SPACE`。
- 用例：[TC-AUTH-003-N](../测试用例/AUTH.md#tc-auth-003-n)、[TC-AUTH-003-E](../测试用例/AUTH.md#tc-auth-003-e)。

### LOG-AUTH-004 授权人变更

- 功能路径：变更授权人，核对角色限制、空间身份和维护人提交。
- 输出与验收预期：提交 maintainer 与当前空间身份一致，角色限制阻止非法账号。
- 异常/边界：空维护人或无权限角色；预期：校验阻止提交；失败不覆盖原维护人。
- 优先级：P0；数据集：`DATA-SPACE`。
- 用例：[TC-AUTH-004-N](../测试用例/AUTH.md#tc-auth-004-n)、[TC-AUTH-004-E](../测试用例/AUTH.md#tc-auth-004-e)。

## 源码与接口

- [src/views/authorization/authorization-list.tsx](../../src/views/authorization/authorization-list.tsx#L27)
- [src/views/authorization/authorization-dialog.tsx](../../src/views/authorization/authorization-dialog.tsx#L27)
- [src/services/authorization.js](../../src/services/authorization.js#L32)

服务声明见[接口清单](../清单/接口声明.json)。本模块涉及服务命名空间：`authorization`。需以调用处 data/query/params 和接口响应为准；服务声明本身不证明请求已发生。

## 回归边界

涉及查询、字段或空间状态时，同时执行 APP、QUERY、RESULT、SHARED 的 P0 用例。菜单隐藏、第三方服务不可用及条件编译未启用分别记录为配置条件或阻塞；不得静默从覆盖分母中移除。上述预期尚未经产品实测。

## 控件与状态细节

本模块已补充[9个细项](模块细节/AUTH.md)与[18条样本用例](../测试用例/模块细节/AUTH.md)。上方保留业务主流程索引；细节断言及证据以新增章节为准。
