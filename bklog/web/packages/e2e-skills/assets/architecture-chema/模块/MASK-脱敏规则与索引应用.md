# 脱敏规则与索引应用

[返回总览](../README.md) · [测试用例](../测试用例/MASK.md) · [流程图源](../流程图/MASK.mmd)

## 职责与入口

规则定义 → 调试/预览 → 规则启停 → 索引脱敏配置 → 检索显示验证。

入口：`/#/manage/log-desensitize/list 及索引/采集脱敏配置`。

前置条件：已登录，使用专用测试业务；菜单及资源权限可用。`packages/web-v1/**` 不属于本模块范围。

## 数据流与业务关系

```mermaid
flowchart LR
  N0["规则定义"]
  N1["调试/预览"]
  N2["规则启停"]
  N3["索引脱敏配置"]
  N4["检索显示验证"]
  N0 --> N1
  N1 --> N2
  N2 --> N3
  N3 --> N4
```

图为基于下列源码的模块级关系归纳；箭头表示数据/业务先后关系，不等于每个节点之间都有直接函数调用。具体调用见[关键交互图](../流程图/关键交互.md)。

## 功能与验证要点

### LOG-MASK-001 脱敏规则调试与维护

- 功能路径：对合成手机号/标识创建规则，预览后保存再编辑。
- 输出与验收预期：匹配位置与替换结果正确，不破坏其他字段；规则归属当前空间。
- 异常/边界：非法正则、无匹配及调试失败；预期：无匹配与错误区分，失败不保存或显示旧预览成功。
- 优先级：P0；数据集：`DATA-CLEAN`。
- 用例：[TC-MASK-001-N](../测试用例/MASK.md#tc-mask-001-n)、[TC-MASK-001-E](../测试用例/MASK.md#tc-mask-001-e)。

### LOG-MASK-002 规则启停及删除

- 功能路径：对测试规则停用、启用，并删除不再使用的规则。
- 输出与验收预期：列表状态与接口一致，操作只作用于目标 rule_id。
- 异常/边界：无权限/接口失败/取消删除；预期：保留原状态，错误可见，不影响其他规则。
- 优先级：P1；数据集：`DATA-CLEAN`。
- 用例：[TC-MASK-002-N](../测试用例/MASK.md#tc-mask-002-n)、[TC-MASK-002-E](../测试用例/MASK.md#tc-mask-002-e)。

### LOG-MASK-003 索引脱敏配置与原文

- 功能路径：把测试规则应用到指定索引，检索样例并按权限查看原文。
- 输出与验收预期：配置与检索脱敏结果一致，原文请求走独立权限路径。
- 异常/边界：无原文权限账号尝试查看原文；预期：不能获得原文；更换索引不沿用前一个索引的脱敏配置。
- 优先级：P0；数据集：`DATA-CLEAN`。
- 用例：[TC-MASK-003-N](../测试用例/MASK.md#tc-mask-003-n)、[TC-MASK-003-E](../测试用例/MASK.md#tc-mask-003-e)。

## 源码与接口

- [src/views/manage/log-clean/clean-masking/list.tsx](../../src/views/manage/log-clean/clean-masking/list.tsx#L27)
- [src/views/manage-v2/log-collection/components/masking-operation/index.tsx](../../src/views/manage-v2/log-collection/components/masking-operation/index.tsx#L27)
- [src/services/masking.js](../../src/services/masking.js#L30)

服务声明见[接口清单](../清单/接口声明.json)。本模块涉及服务命名空间：`masking`。需以调用处 data/query/params 和接口响应为准；服务声明本身不证明请求已发生。

## 回归边界

涉及查询、字段或空间状态时，同时执行 APP、QUERY、RESULT、SHARED 的 P0 用例。菜单隐藏、第三方服务不可用及条件编译未启用分别记录为配置条件或阻塞；不得静默从覆盖分母中移除。上述预期尚未经产品实测。

## 控件与状态细节

本模块已补充[9个细项](模块细节/MASK.md)与[18条样本用例](../测试用例/模块细节/MASK.md)。上方保留业务主流程索引；细节断言及证据以新增章节为准。
