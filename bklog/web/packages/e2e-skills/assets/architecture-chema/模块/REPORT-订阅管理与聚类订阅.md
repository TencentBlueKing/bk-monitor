# 订阅管理与聚类订阅

[返回总览](../README.md) · [测试用例](../测试用例/REPORT.md) · [流程图源](../流程图/REPORT.mmd)

## 职责与入口

订阅查询 → 内容/变量/发送配置 → 保存订阅 → 结果回查。

入口：`/#/manage/report-manage 及聚类订阅入口`。

前置条件：已登录，使用专用测试业务；菜单及资源权限可用。`packages/web-v1/**` 不属于本模块范围。

## 数据流与业务关系

```mermaid
flowchart LR
  N0["订阅查询"]
  N1["内容/变量/发送配置"]
  N2["保存订阅"]
  N3["结果回查"]
  N0 --> N1
  N1 --> N2
  N2 --> N3
```

图为基于下列源码的模块级关系归纳；箭头表示数据/业务先后关系，不等于每个节点之间都有直接函数调用。具体调用见[关键交互图](../流程图/关键交互.md)。

## 功能与验证要点

### LOG-REPORT-001 订阅新增与编辑

- 功能路径：使用测试接收目标保存聚类订阅，更改时间和内容后回查。
- 输出与验收预期：订阅条件对应当前索引/聚类，变量及发送配置保存一致。
- 异常/边界：内容或时间配置不合法，或保存失败；预期：显示校验/接口错误，不丢失原订阅配置。
- 优先级：P1；数据集：`DATA-RESOURCE`。
- 用例：[TC-REPORT-001-N](../测试用例/REPORT.md#tc-report-001-n)、[TC-REPORT-001-E](../测试用例/REPORT.md#tc-report-001-e)。

### LOG-REPORT-002 订阅发送结果

- 功能路径：在隔离环境使用模拟发送端执行测试发送。
- 输出与验收预期：发送请求绑定正确订阅，成功状态由接口结果决定。
- 异常/边界：模拟发送接口失败；预期：显示失败，不能仅因点击发送显示成功；不向真实人员发送测试信息。
- 优先级：P1；数据集：`DATA-RESOURCE`。
- 用例：[TC-REPORT-002-N](../测试用例/REPORT.md#tc-report-002-n)、[TC-REPORT-002-E](../测试用例/REPORT.md#tc-report-002-e)。

## 源码与接口

- [src/views/manage/report-management/index.tsx](../../src/views/manage/report-management/index.tsx#L26)
- [src/views/retrieve-v3/search-result/log-clustering/top-operation/email-subscription/index.tsx](../../src/views/retrieve-v3/search-result/log-clustering/top-operation/email-subscription/index.tsx#L27)
- [src/services/new-report.ts](../../src/services/new-report.ts#L27)

服务声明见[接口清单](../清单/接口声明.json)。本模块涉及服务命名空间：`new-report`。需以调用处 data/query/params 和接口响应为准；服务声明本身不证明请求已发生。

## 回归边界

涉及查询、字段或空间状态时，同时执行 APP、QUERY、RESULT、SHARED 的 P0 用例。菜单隐藏、第三方服务不可用及条件编译未启用分别记录为配置条件或阻塞；不得静默从覆盖分母中移除。上述预期尚未经产品实测。

## 控件与状态细节

本模块已补充[9个细项](模块细节/REPORT.md)与[18条样本用例](../测试用例/模块细节/REPORT.md)。上方保留业务主流程索引；细节断言及证据以新增章节为准。
