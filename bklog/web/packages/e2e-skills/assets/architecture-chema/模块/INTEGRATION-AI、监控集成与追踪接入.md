# AI、监控集成与追踪接入

[返回总览](../README.md) · [测试用例](../测试用例/INTEGRATION.md) · [流程图源](../流程图/INTEGRATION.mmd)

## 职责与入口

开关/构建环境 → 日志侧参数适配 → 检索或 AI 请求 → 日志侧展示/外部跳转。

入口：`AI 助手、APM/Trace 日志嵌入及追踪接入路由`。

前置条件：按功能开关及 MONITOR_APP 分配置执行，不扩展测试外部产品内部行为。`packages/web-v1/**` 不属于本模块范围。

## 数据流与业务关系

```mermaid
flowchart LR
  N0["开关/构建环境"]
  N1["日志侧参数适配"]
  N2["检索或 AI 请求"]
  N3["日志侧展示/外部跳转"]
  N0 --> N1
  N1 --> N2
  N2 --> N3
```

图为基于下列源码的模块级关系归纳；箭头表示数据/业务先后关系，不等于每个节点之间都有直接函数调用。具体调用见[关键交互图](../流程图/关键交互.md)。

## 功能与验证要点

### LOG-INTEGRATION-001 AI 助手入口和响应

- 功能路径：开启 AI 助手，输入合成日志问题并接收受控响应。
- 输出与验收预期：入口遵守 isAiAssistantActive，回答/生成条件与本次输入对应。
- 异常/边界：关闭开关、取消请求或响应失败；预期：关闭不渲染助手；取消/失败不污染后续回答及检索条件。
- 优先级：P1；数据集：`DATA-LOG`。
- 用例：[TC-INTEGRATION-001-N](../测试用例/INTEGRATION.md#tc-integration-001-n)、[TC-INTEGRATION-001-E](../测试用例/INTEGRATION.md#tc-integration-001-e)。

### LOG-INTEGRATION-002 APM/Trace 嵌入参数

- 功能路径：分别在 apm/trace 构建载入日志组件，传入测试索引及 Trace 条件。
- 输出与验收预期：组件使用当前宿主参数查询，构建禁用的图表/页签不误出现。
- 异常/边界：宿主切换 Trace 或销毁组件后旧请求返回；预期：不残留上一 Trace 数据，监听器和 worker 资源正确释放。
- 优先级：P0；数据集：`DATA-LOG`。
- 用例：[TC-INTEGRATION-002-N](../测试用例/INTEGRATION.md#tc-integration-002-n)、[TC-INTEGRATION-002-E](../测试用例/INTEGRATION.md#tc-integration-002-e)。

### LOG-INTEGRATION-003 追踪采集与计算平台接入

- 功能路径：打开bk-data-track列表/创建/编辑；collection-track仅核实当前空组件边界。
- 输出与验收预期：bk-data-track复用索引集页面，详情/编辑返回绑定当前资源；collection-track当前为空div，不存在采集表单。
- 异常/边界：缺少结果表或权限不足；预期：阻止无效接入，不将追踪接入误存为普通来源。
- 优先级：P1；数据集：`DATA-RESOURCE`。
- 用例：[TC-INTEGRATION-003-N](../测试用例/INTEGRATION.md#tc-integration-003-n)、[TC-INTEGRATION-003-E](../测试用例/INTEGRATION.md#tc-integration-003-e)。

### LOG-INTEGRATION-004 SDK 接入占位边界

- 功能路径：打开sdk-track，核实当前空组件边界并从应用导航返回。
- 输出与验收预期：当前组件仅空div，无接入说明、复制或外部跳转实现；记录占位边界，不计为已实现接入能力。
- 异常/边界：SDK路由未开放或当前为空组件；预期：页面可从应用导航返回；没有外部服务调用实现，不虚构外部依赖失败场景。
- 优先级：P2；数据集：`DATA-RESOURCE`。
- 用例：[TC-INTEGRATION-004-N](../测试用例/INTEGRATION.md#tc-integration-004-n)、[TC-INTEGRATION-004-E](../测试用例/INTEGRATION.md#tc-integration-004-e)。

### LOG-INTEGRATION-005 告警查看

- 功能路径：打开告警策略列表并从告警进入对应日志。
- 输出与验收预期：策略列表与当前索引相关；查看日志回填 getLogRelatedInfo 条件。
- 异常/边界：无策略或回填失败；预期：空列表不等于请求失败；失败不覆盖当前检索条件。
- 优先级：P1；数据集：`DATA-LOG`。
- 用例：[TC-INTEGRATION-005-N](../测试用例/INTEGRATION.md#tc-integration-005-n)、[TC-INTEGRATION-005-E](../测试用例/INTEGRATION.md#tc-integration-005-e)。

## 源码与接口

- [src/global/ai-assitant/index.tsx](../../src/global/ai-assitant/index.tsx#L26)
- [src/global/ai-assitant/ai-request.tsx](../../src/global/ai-assitant/ai-request.tsx#L27)
- [src/views/retrieve-v3/monitor/monitor.tsx](../../src/views/retrieve-v3/monitor/monitor.tsx#L27)
- [src/router/monitor.js](../../src/router/monitor.js#L28)
- [src/views/manage/trace-track/collection-track/index.vue](../../src/views/manage/trace-track/collection-track/index.vue#L1)
- [src/views/manage/trace-track/sdk-track/index.vue](../../src/views/manage/trace-track/sdk-track/index.vue#L1)

服务声明见[接口清单](../清单/接口声明.json)。本模块涉及服务命名空间：`retrieve`、`monitor`。需以调用处 data/query/params 和接口响应为准；服务声明本身不证明请求已发生。

## 回归边界

涉及查询、字段或空间状态时，同时执行 APP、QUERY、RESULT、SHARED 的 P0 用例。菜单隐藏、第三方服务不可用及条件编译未启用分别记录为配置条件或阻塞；不得静默从覆盖分母中移除。上述预期尚未经产品实测。

## 控件与状态细节

本模块已补充[8个细项](模块细节/INTEGRATION.md)与[20条样本用例](../测试用例/模块细节/INTEGRATION.md)。上方保留业务主流程索引；细节断言及证据以新增章节为准。
