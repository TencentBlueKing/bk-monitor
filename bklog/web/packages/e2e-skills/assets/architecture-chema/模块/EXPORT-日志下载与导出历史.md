# 日志下载与导出历史

[返回总览](../README.md) · [测试用例](../测试用例/EXPORT.md) · [流程图源](../流程图/EXPORT.mmd)

## 职责与入口

当前查询与字段 → 单索引/联合/场景导出 → 文件或异步任务 → 下载进度与历史。

入口：`检索结果下载入口`。

前置条件：已登录，使用专用测试业务；菜单及资源权限可用。`packages/web-v1/**` 不属于本模块范围。

## 数据流与业务关系

```mermaid
flowchart LR
  N0["当前查询与字段"]
  N1["单索引/联合/场景导出"]
  N2["文件或异步任务"]
  N3["下载进度与历史"]
  N0 --> N1
  N1 --> N2
  N2 --> N3
```

图为基于下列源码的模块级关系归纳；箭头表示数据/业务先后关系，不等于每个节点之间都有直接函数调用。具体调用见[关键交互图](../流程图/关键交互.md)。

## 功能与验证要点

### LOG-EXPORT-001 当前结果导出内容

- 功能路径：按固定条件选择导出字段并下载小数据量日志。
- 输出与验收预期：导出文件内容、字段和时间范围与当前查询一致，特殊字符和大整数保留。
- 异常/边界：无结果或无下载权限时导出；预期：空结果/权限错误明确，不下载上次查询文件。
- 优先级：P0；数据集：`DATA-LOG`。
- 用例：[TC-EXPORT-001-N](../测试用例/EXPORT.md#tc-export-001-n)、[TC-EXPORT-001-E](../测试用例/EXPORT.md#tc-export-001-e)。

### LOG-EXPORT-002 联合及场景导出路由

- 功能路径：分别对联合索引与有效场景发起导出。
- 输出与验收预期：使用对应导出接口，保留索引集合或场景过滤限制。
- 异常/边界：在下载窗口打开期间切换查询模式；预期：按确认时明确的查询快照导出，不混合两个模式的参数。
- 优先级：P1；数据集：`DATA-SCENE`。
- 用例：[TC-EXPORT-002-N](../测试用例/EXPORT.md#tc-export-002-n)、[TC-EXPORT-002-E](../测试用例/EXPORT.md#tc-export-002-e)。

### LOG-EXPORT-003 异步任务与导出历史

- 功能路径：提交大数据导出，查看进度及历史记录并下载结果。
- 输出与验收预期：任务状态与服务端一致，下载绑定该任务和查询。
- 异常/边界：令任务失败或中断进度请求后重新打开历史；预期：失败可见，恢复后能读取真实任务状态，不无限等待或伪报完成。
- 优先级：P1；数据集：`DATA-LARGE`。
- 用例：[TC-EXPORT-003-N](../测试用例/EXPORT.md#tc-export-003-n)、[TC-EXPORT-003-E](../测试用例/EXPORT.md#tc-export-003-e)。

## 源码与接口

- [src/views/retrieve-v2/result-comp/download/constants.ts](../../src/views/retrieve-v2/result-comp/download/constants.ts#L28)
- [src/views/retrieve-v2/result-comp/download/downloadProgress.ts](../../src/views/retrieve-v2/result-comp/download/downloadProgress.ts#L32)
- [src/services/retrieve.ts](../../src/services/retrieve.ts#L27)

服务声明见[接口清单](../清单/接口声明.json)。本模块涉及服务命名空间：`retrieve`。需以调用处 data/query/params 和接口响应为准；服务声明本身不证明请求已发生。

## 回归边界

涉及查询、字段或空间状态时，同时执行 APP、QUERY、RESULT、SHARED 的 P0 用例。菜单隐藏、第三方服务不可用及条件编译未启用分别记录为配置条件或阻塞；不得静默从覆盖分母中移除。上述预期尚未经产品实测。

## 控件与状态细节

本模块已补充[9个细项](模块细节/EXPORT.md)与[17条样本用例](../测试用例/模块细节/EXPORT.md)。上方保留业务主流程索引；细节断言及证据以新增章节为准。
