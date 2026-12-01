# 上下文、实时日志与 WebConsole

[返回总览](../README.md) · [测试用例](../测试用例/RELATED.md) · [流程图源](../流程图/RELATED.mmd)

## 职责与入口

目标行解析 → 索引及原始定位字段 → context/tail_f 请求 → 关联日志布局 → 滚动或轮询。

入口：`单条日志操作入口及独立关联日志页`。

前置条件：已登录，使用专用测试业务；菜单及资源权限可用。`packages/web-v1/**` 不属于本模块范围。

## 数据流与业务关系

```mermaid
flowchart LR
  N0["目标行解析"]
  N1["索引及原始定位字段"]
  N2["context/tail_f 请求"]
  N3["关联日志布局"]
  N4["滚动或轮询"]
  N0 --> N1
  N1 --> N2
  N2 --> N3
  N3 --> N4
```

图为基于下列源码的模块级关系归纳；箭头表示数据/业务先后关系，不等于每个节点之间都有直接函数调用。具体调用见[关键交互图](../流程图/关键交互.md)。

## 功能与验证要点

### LOG-RELATED-001 上下文定位与双向加载

- 功能路径：选 DATA-LOG 中间行打开上下文，向上和向下加载。
- 输出与验收预期：目标行定位正确，前后行按来源顺序衔接，上翻时可视位置保持。
- 异常/边界：context 返回 zero_index=-1 或缺少定位信息；预期：提示无法定位上下文，不定位到第一条或其他文件日志。
- 优先级：P0；数据集：`DATA-LOG`。
- 用例：[TC-RELATED-001-N](../测试用例/RELATED.md#tc-related-001-n)、[TC-RELATED-001-E](../测试用例/RELATED.md#tc-related-001-e)。

### LOG-RELATED-002 实时轮询与暂停

- 功能路径：打开实时日志并追加两批固定日志，暂停后再继续。
- 输出与验收预期：开启时按轮询读取新日志，暂停停止轮询，追加内容对应目标来源。
- 异常/边界：切换目标行后返回旧请求，关闭页面后继续等待；预期：旧请求不更新新目标；销毁时定时器释放。
- 优先级：P0；数据集：`DATA-LOG`。
- 用例：[TC-RELATED-002-N](../测试用例/RELATED.md#tc-related-002-n)、[TC-RELATED-002-E](../测试用例/RELATED.md#tc-related-002-e)。

### LOG-RELATED-003 实时日志上限与时间字段

- 功能路径：让结果超过配置的 REAL_TIME_LOG_MAX_LENGTH，观察截断与后续追加。
- 输出与验收预期：按上限与裁剪配置控制缓冲，仍可查看最近日志。
- 异常/边界：目标行时间戳缺失、null 或 None；预期：不发起无效实时请求；0 时间戳不因真假判断被误拒绝。
- 优先级：P1；数据集：`DATA-LARGE`。
- 用例：[TC-RELATED-003-N](../测试用例/RELATED.md#tc-related-003-n)、[TC-RELATED-003-E](../测试用例/RELATED.md#tc-related-003-e)。

### LOG-RELATED-004 独立页恢复与容器终端入口

- 功能路径：从原始日志打开独立关联页，并对有容器信息的行打开 WebConsole。
- 输出与验收预期：独立页恢复目标行/索引；终端链接来自对应接口且目标容器一致。
- 异常/边界：独立页缺失目标或终端接口返回无权限；预期：给出错误状态，不打开错误目标或复用其他行的链接。
- 优先级：P1；数据集：`DATA-LOG`。
- 用例：[TC-RELATED-004-N](../测试用例/RELATED.md#tc-related-004-n)、[TC-RELATED-004-E](../测试用例/RELATED.md#tc-related-004-e)。

## 源码与接口

- [src/views/retrieve-v3/search-result/original-log/context-log/page.tsx](../../src/views/retrieve-v3/search-result/original-log/context-log/page.tsx#L1)
- [src/views/retrieve-v3/search-result/original-log/real-time-log/page.tsx](../../src/views/retrieve-v3/search-result/original-log/real-time-log/page.tsx#L1)
- [src/views/retrieve-v3/search-result/original-log/standalone-tab/hooks/use-context-related-log.ts](../../src/views/retrieve-v3/search-result/original-log/standalone-tab/hooks/use-context-related-log.ts#L1)
- [src/views/retrieve-v3/search-result/original-log/standalone-tab/hooks/use-realtime-related-log.ts](../../src/views/retrieve-v3/search-result/original-log/standalone-tab/hooks/use-realtime-related-log.ts#L1)
- [src/services/retrieve.ts](../../src/services/retrieve.ts#L27)

服务声明见[接口清单](../清单/接口声明.json)。本模块涉及服务命名空间：`retrieve`。需以调用处 data/query/params 和接口响应为准；服务声明本身不证明请求已发生。

## 回归边界

涉及查询、字段或空间状态时，同时执行 APP、QUERY、RESULT、SHARED 的 P0 用例。菜单隐藏、第三方服务不可用及条件编译未启用分别记录为配置条件或阻塞；不得静默从覆盖分母中移除。上述预期尚未经产品实测。

## 控件与状态细节

本模块已补充[9个细项](模块细节/RELATED.md)与[14条样本用例](../测试用例/模块细节/RELATED.md)。上方保留业务主流程索引；细节断言及证据以新增章节为准。
