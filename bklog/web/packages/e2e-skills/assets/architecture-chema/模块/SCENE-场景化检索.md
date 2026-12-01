# 场景化检索

[返回总览](../README.md) · [测试用例](../测试用例/SCENE.md) · [流程图源](../流程图/SCENE.mmd)

## 职责与入口

场景配置 → 标签值与过滤条件 → 场景字段请求 → 空态判定 → 场景搜索与趋势。

入口：`检索页的场景模式及标签过滤`。

前置条件：场景配置可用，使用对应场景权限和功能开关。`packages/web-v1/**` 不属于本模块范围。

## 数据流与业务关系

```mermaid
flowchart LR
  N0["场景配置"]
  N1["标签值与过滤条件"]
  N2["场景字段请求"]
  N3["空态判定"]
  N4["场景搜索与趋势"]
  N0 --> N1
  N1 --> N2
  N2 --> N3
  N3 --> N4
```

图为基于下列源码的模块级关系归纳；箭头表示数据/业务先后关系，不等于每个节点之间都有直接函数调用。具体调用见[关键交互图](../流程图/关键交互.md)。

## 功能与验证要点

### LOG-SCENE-001 未过滤场景的保护态

- 功能路径：进入场景模式，清空所有场景过滤条件。
- 输出与验收预期：显示当前日志未过滤，结果及趋势隐藏，不把默认全量结果作为有效结果。
- 异常/边界：刷新带空场景条件的 URL；预期：仍显示保护态，不因历史字段缓存闪现旧结果。
- 优先级：P0；数据集：`DATA-SCENE`。
- 用例：[TC-SCENE-001-N](../测试用例/SCENE.md#tc-scene-001-n)、[TC-SCENE-001-E](../测试用例/SCENE.md#tc-scene-001-e)。

### LOG-SCENE-002 场景标签与字段映射

- 功能路径：选 service=api 场景标签，等待字段响应后搜索。
- 输出与验收预期：table_id_conditions 和 scene_filter_values 与标签一致；字段就绪后展示结果。
- 异常/边界：令标签匹配不到索引，字段接口返回空列表；预期：提示未匹配到索引集；调整标签后恢复，不永久停在 loading。
- 优先级：P0；数据集：`DATA-SCENE`。
- 用例：[TC-SCENE-002-N](../测试用例/SCENE.md#tc-scene-002-n)、[TC-SCENE-002-E](../测试用例/SCENE.md#tc-scene-002-e)。

### LOG-SCENE-003 场景过滤恢复与切换

- 功能路径：带场景参数打开链接，再切换场景与业务。
- 输出与验收预期：场景配置独立恢复过滤值，切换时重置不适用字段状态。
- 异常/边界：旧场景字段请求晚于新场景返回；预期：旧字段不覆盖新场景；隐藏到显示结果时趋势重新刷新。
- 优先级：P0；数据集：`DATA-SCENE`。
- 用例：[TC-SCENE-003-N](../测试用例/SCENE.md#tc-scene-003-n)、[TC-SCENE-003-E](../测试用例/SCENE.md#tc-scene-003-e)。

### LOG-SCENE-004 场景字段与导出接口分流

- 功能路径：在有效场景进行字段分析、字段配置及导出。
- 输出与验收预期：使用场景对应接口及过滤参数，不能误用单索引请求缺失场景限制。
- 异常/边界：恢复单索引模式再执行相同操作；预期：切回单索引参数，不残留 scene_filter_values。
- 优先级：P1；数据集：`DATA-SCENE`。
- 用例：[TC-SCENE-004-N](../测试用例/SCENE.md#tc-scene-004-n)、[TC-SCENE-004-E](../测试用例/SCENE.md#tc-scene-004-e)。

## 源码与接口

- [src/views/retrieve-v3/search-bar/scene-filter/index.tsx](../../src/views/retrieve-v3/search-bar/scene-filter/index.tsx#L27)
- [src/views/retrieve-v3/search-bar/scene-filter/scene-config.ts](../../src/views/retrieve-v3/search-bar/scene-filter/scene-config.ts#L27)
- [src/views/retrieve-v3/scene-empty-view.ts](../../src/views/retrieve-v3/scene-empty-view.ts#L27)
- [src/store/scene-filter-config.ts](../../src/store/scene-filter-config.ts#L21)
- [src/views/retrieve-v3/index.tsx](../../src/views/retrieve-v3/index.tsx#L27)

服务声明见[接口清单](../清单/接口声明.json)。本模块涉及服务命名空间：`retrieve`。需以调用处 data/query/params 和接口响应为准；服务声明本身不证明请求已发生。

## 回归边界

涉及查询、字段或空间状态时，同时执行 APP、QUERY、RESULT、SHARED 的 P0 用例。菜单隐藏、第三方服务不可用及条件编译未启用分别记录为配置条件或阻塞；不得静默从覆盖分母中移除。上述预期尚未经产品实测。

## 控件与状态细节

本模块已补充[9个细项](模块细节/SCENE.md)与[17条样本用例](../测试用例/模块细节/SCENE.md)。上方保留业务主流程索引；细节断言及证据以新增章节为准。
