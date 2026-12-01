# Grep 二次检索

[返回总览](../README.md) · [测试用例](../测试用例/GREP.md) · [流程图源](../流程图/GREP.mmd)

## 职责与入口

主查询结果范围 → Grep 字段与表达式 → 分批匹配与总数 → 二次筛选结果。

入口：`检索页 tab=grep`。

前置条件：已登录，使用专用测试业务；菜单及资源权限可用。`packages/web-v1/**` 不属于本模块范围。

## 数据流与业务关系

```mermaid
flowchart LR
  N0["主查询结果范围"]
  N1["Grep 字段与表达式"]
  N2["分批匹配与总数"]
  N3["二次筛选结果"]
  N0 --> N1
  N1 --> N2
  N2 --> N3
```

图为基于下列源码的模块级关系归纳；箭头表示数据/业务先后关系，不等于每个节点之间都有直接函数调用。具体调用见[关键交互图](../流程图/关键交互.md)。

## 功能与验证要点

### LOG-GREP-001 字段选择和匹配模式

- 功能路径：进入 Grep，选择 log 字段输入 error，分别切大小写、正则、全词模式。
- 输出与验收预期：查询参数和匹配结果遵守当前模式，结果范围仍受主查询约束。
- 异常/边界：log 字段缺失，只有其他 text 字段或无 text 字段；预期：默认选择符合字段规则，无法选择时不提交错误字段。
- 优先级：P1；数据集：`DATA-LOG`。
- 用例：[TC-GREP-001-N](../测试用例/GREP.md#tc-grep-001-n)、[TC-GREP-001-E](../测试用例/GREP.md#tc-grep-001-e)。

### LOG-GREP-002 分页与匹配总数

- 功能路径：用多批匹配数据滚动加载并查看匹配总数。
- 输出与验收预期：批次衔接正确，匹配数与主搜索总数不混淆。
- 异常/边界：无匹配或最后一批为空；预期：显示零匹配/结束，不保留旧结果或无限加载。
- 优先级：P1；数据集：`DATA-LARGE`。
- 用例：[TC-GREP-002-N](../测试用例/GREP.md#tc-grep-002-n)、[TC-GREP-002-E](../测试用例/GREP.md#tc-grep-002-e)。

### LOG-GREP-003 主查询刷新及恢复

- 功能路径：修改主查询后重新执行，刷新含 grep_field/grep_query 的 URL。
- 输出与验收预期：二次检索对应新主查询，URL 恢复字段与表达式。
- 异常/边界：Grep 请求失败或离开页签后返回旧结果；预期：错误有反馈，旧数据不污染新作用域，离页取消请求。
- 优先级：P0；数据集：`DATA-LOG`。
- 用例：[TC-GREP-003-N](../测试用例/GREP.md#tc-grep-003-n)、[TC-GREP-003-E](../测试用例/GREP.md#tc-grep-003-e)。

## 源码与接口

- [src/views/retrieve-v3/grep/index.tsx](../../src/views/retrieve-v3/grep/index.tsx#L26)
- [src/views/retrieve-v3/grep/resolve-grep-request.ts](../../src/views/retrieve-v3/grep/resolve-grep-request.ts#L5)
- [src/services/retrieve.ts](../../src/services/retrieve.ts#L27)

服务声明见[接口清单](../清单/接口声明.json)。本模块涉及服务命名空间：`retrieve`。需以调用处 data/query/params 和接口响应为准；服务声明本身不证明请求已发生。

## 回归边界

涉及查询、字段或空间状态时，同时执行 APP、QUERY、RESULT、SHARED 的 P0 用例。菜单隐藏、第三方服务不可用及条件编译未启用分别记录为配置条件或阻塞；不得静默从覆盖分母中移除。上述预期尚未经产品实测。

## 控件与状态细节

本模块已补充[7个细项](模块细节/GREP.md)与[11条样本用例](../测试用例/模块细节/GREP.md)。上方保留业务主流程索引；细节断言及证据以新增章节为准。
