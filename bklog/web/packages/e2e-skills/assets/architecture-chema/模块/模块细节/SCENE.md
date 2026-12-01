# SCENE：控件与状态细节

[全模块自测入口](../../验证方案/全模块自测.md)

本页包含8个细项、15条样本用例。源码行为与验收契约分开：下述行为来自指定符号，预期是待实测目标；含“契约”的异常项不表示代码已经保证。

## 操作与状态关系

这是业务状态关系归纳，不是完整函数调用图。

```mermaid
flowchart LR
  N0["场景与筛选"]
  N1["脏状态与快照"]
  N2["字段加载与空态"]
  N3["显式查询"]
  N0 --> N1
  N1 --> N2
  N2 --> N3
  N2 --> E["校验失败或请求异常"]
  E --> N1
  N3 --> X["取消 离页或切作用域"]
```

## LOG-SCENE-D-001 · 空筛选、字段加载和无匹配三态

无筛选不转圈，已筛选待字段隐藏结果，字段完成为空显示无匹配。

- 类型：atomic；上级总览：LOG-SCENE-001；优先级：P0。
- 具体分支：`resolveSceneEmptyView`。
- 源码：[src/views/retrieve-v3/scene-empty-view.ts:48](../../../src/views/retrieve-v3/scene-empty-view.ts#L48)。
- 用例：[TC-SCENE-D-001-01](../../测试用例/模块细节/SCENE.md#tc-scene-d-001-01)、[TC-SCENE-D-001-02](../../测试用例/模块细节/SCENE.md#tc-scene-d-001-02)。

## LOG-SCENE-D-002 · 首屏分享与切业务的索引摘除差异

仅切业务且存在路由索引时摘旧indexId。

- 类型：atomic；上级总览：LOG-SCENE-003；优先级：P0。
- 具体分支：`shouldStripIndexIdOnEmptyScene`。
- 源码：[src/views/retrieve-v3/scene-empty-view.ts:60](../../../src/views/retrieve-v3/scene-empty-view.ts#L60)。
- 用例：[TC-SCENE-D-002-01](../../测试用例/模块细节/SCENE.md#tc-scene-d-002-01)、[TC-SCENE-D-002-02](../../测试用例/模块细节/SCENE.md#tc-scene-d-002-02)。

## LOG-SCENE-D-003 · 未查询变更提示与快照

空数组忽略，其余value参与与上次查询快照对照。

- 类型：atomic；上级总览：LOG-SCENE-002；优先级：P0。
- 具体分支：`normalizeFilterValues`。
- 源码：[src/views/retrieve-v3/search-bar/scene-filter/index.tsx:118](../../../src/views/retrieve-v3/search-bar/scene-filter/index.tsx#L118)。
- 用例：[TC-SCENE-D-003-01](../../测试用例/模块细节/SCENE.md#tc-scene-d-003-01)、[TC-SCENE-D-003-02](../../测试用例/模块细节/SCENE.md#tc-scene-d-003-02)。

## LOG-SCENE-D-004 · 场景切换清理与迟到用户配置

取消检索，清空keyword/addition和固定过滤；重新加载场景用户配置。

- 类型：atomic；上级总览：LOG-SCENE-003；优先级：P0。
- 具体分支：`handleSceneChange`。
- 源码：[src/views/retrieve-v3/search-bar/scene-filter/index.tsx:146](../../../src/views/retrieve-v3/search-bar/scene-filter/index.tsx#L146)。
- 用例：[TC-SCENE-D-004-01](../../测试用例/模块细节/SCENE.md#tc-scene-d-004-01)、[TC-SCENE-D-004-02](../../测试用例/模块细节/SCENE.md#tc-scene-d-004-02)。

## LOG-SCENE-D-005 · 清空条件与查询触发区分

清空本地值/标签和变更标记，查询另由入口触发。

- 类型：atomic；上级总览：LOG-SCENE-002；优先级：P1。
- 具体分支：`handleClear`。
- 源码：[src/views/retrieve-v3/search-bar/scene-filter/index.tsx:201](../../../src/views/retrieve-v3/search-bar/scene-filter/index.tsx#L201)。
- 用例：[TC-SCENE-D-005-01](../../测试用例/模块细节/SCENE.md#tc-scene-d-005-01)。

## LOG-SCENE-D-006 · 显示字段按业务和场景隔离

配置以业务→场景存储，剔除配置中已不存在的字段。

- 类型：atomic；上级总览：LOG-SCENE-004；优先级：P1。
- 具体分支：`currentDisplayFields`。
- 源码：[src/views/retrieve-v3/search-bar/scene-filter/index.tsx:190](../../../src/views/retrieve-v3/search-bar/scene-filter/index.tsx#L190)。
- 用例：[TC-SCENE-D-006-01](../../测试用例/模块细节/SCENE.md#tc-scene-d-006-01)、[TC-SCENE-D-006-02](../../测试用例/模块细节/SCENE.md#tc-scene-d-006-02)。

## LOG-SCENE-D-007 · 操作符修改同步显示配置

条件操作符同时更新当前显示字段配置。

- 类型：atomic；上级总览：LOG-SCENE-002；优先级：P1。
- 具体分支：`payload.operatorChange`。
- 源码：[src/views/retrieve-v3/search-bar/scene-filter/index.tsx:188](../../../src/views/retrieve-v3/search-bar/scene-filter/index.tsx#L188)。
- 用例：[TC-SCENE-D-007-01](../../测试用例/模块细节/SCENE.md#tc-scene-d-007-01)、[TC-SCENE-D-007-02](../../测试用例/模块细节/SCENE.md#tc-scene-d-007-02)。

## LOG-SCENE-D-008 · 场景运算符按字段类型映射

choicesType/fieldType参与UI操作符到请求操作符映射。

- 类型：atomic；上级总览：LOG-SCENE-002；优先级：P1。
- 具体分支：`getOperatorRequestParam`。
- 源码：[src/store/scene-filter-config.ts:125](../../../src/store/scene-filter-config.ts#L125)。
- 用例：[TC-SCENE-D-008-01](../../测试用例/模块细节/SCENE.md#tc-scene-d-008-01)、[TC-SCENE-D-008-02](../../测试用例/模块细节/SCENE.md#tc-scene-d-008-02)。

## LOG-SCENE-D-009 · 场景字段联想与过滤标签折叠

字段候选防抖请求 listSceneFieldCandidates；标签按宽度折叠 +N。

- 类型：atomic；上级总览：LOG-SCENE-002；优先级：P1。
- 具体分支：`fetchFieldCandidates`。
- 源码：[src/views/retrieve-v3/search-bar/scene-filter/filter-panel.tsx:486](../../../../src/views/retrieve-v3/search-bar/scene-filter/filter-panel.tsx#L486)。
- 用例：[TC-SCENE-D-009-01](../../测试用例/模块细节/SCENE.md#tc-scene-d-009-01)、[TC-SCENE-D-009-02](../../测试用例/模块细节/SCENE.md#tc-scene-d-009-02)。
