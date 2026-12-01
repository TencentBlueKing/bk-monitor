# FAVORITE：控件与状态细节

[全模块自测入口](../../验证方案/全模块自测.md)

本页包含8个细项、16条样本用例。源码行为与验收契约分开：下述行为来自指定符号，预期是待实测目标；含“契约”的异常项不表示代码已经保证。

## 操作与状态关系

这是业务状态关系归纳，不是完整函数调用图。

```mermaid
flowchart LR
  N0["范围及分组"]
  N1["收藏类型和搜索"]
  N2["恢复或复制配置"]
  N3["当前页或新窗口"]
  N0 --> N1
  N1 --> N2
  N2 --> N3
  N2 --> E["校验失败或请求异常"]
  E --> N1
  N3 --> X["取消 离页或切作用域"]
```

## LOG-FAVORITE-D-001 · 当前索引过滤的联合集合语义

联合过滤检查收藏ids均属于当前union；不是简单单索引相等。

- 类型：atomic；上级总览：LOG-FAVORITE-001；优先级：P0。
- 具体分支：`const filteredFavoriteList`。
- 源码：[src/views/retrieve-v3/favorite/hooks/use-favorite.ts:107](../../../src/views/retrieve-v3/favorite/hooks/use-favorite.ts#L107)。
- 用例：[TC-FAVORITE-D-001-01](../../测试用例/模块细节/FAVORITE.md#tc-favorite-d-001-01)、[TC-FAVORITE-D-001-02](../../测试用例/模块细节/FAVORITE.md#tc-favorite-d-001-02)。

## LOG-FAVORITE-D-002 · 收藏分组顺序与类型页签

首尾特殊分组保留，中间按group_name排序；search/chart分开。

- 类型：atomic；上级总览：LOG-FAVORITE-002；优先级：P1。
- 具体分支：`const provideFavorite`。
- 源码：[src/views/retrieve-v3/favorite/hooks/use-favorite.ts:128](../../../src/views/retrieve-v3/favorite/hooks/use-favorite.ts#L128)。
- 用例：[TC-FAVORITE-D-002-01](../../测试用例/模块细节/FAVORITE.md#tc-favorite-d-002-01)、[TC-FAVORITE-D-002-02](../../测试用例/模块细节/FAVORITE.md#tc-favorite-d-002-02)。

## LOG-FAVORITE-D-003 · 收藏搜索名称和创建人

名称或created_by包含关键词即匹配。

- 类型：atomic；上级总览：LOG-FAVORITE-002；优先级：P1。
- 具体分支：`const filterDataList`。
- 源码：[src/views/retrieve-v3/favorite/hooks/use-favorite.ts:158](../../../src/views/retrieve-v3/favorite/hooks/use-favorite.ts#L158)。
- 用例：[TC-FAVORITE-D-003-01](../../测试用例/模块细节/FAVORITE.md#tc-favorite-d-003-01)、[TC-FAVORITE-D-003-02](../../测试用例/模块细节/FAVORITE.md#tc-favorite-d-003-02)。

## LOG-FAVORITE-D-004 · 删除收藏与刷新范围

删除类型决定接口，成功回调刷新。

- 类型：atomic；上级总览：LOG-FAVORITE-002；优先级：P1。
- 具体分支：`const handleDeleteApi`。
- 源码：[src/views/retrieve-v3/favorite/hooks/use-favorite.ts:503](../../../src/views/retrieve-v3/favorite/hooks/use-favorite.ts#L503)。
- 用例：[TC-FAVORITE-D-004-01](../../测试用例/模块细节/FAVORITE.md#tc-favorite-d-004-01)、[TC-FAVORITE-D-004-02](../../测试用例/模块细节/FAVORITE.md#tc-favorite-d-004-02)。

## LOG-FAVORITE-D-005 · 复制收藏与多索引资源

复制时单索引/多索引数据分别构造。

- 类型：atomic；上级总览：LOG-FAVORITE-001；优先级：P1。
- 具体分支：`const handleCreateCopy`。
- 源码：[src/views/retrieve-v3/favorite/hooks/use-favorite.ts:520](../../../src/views/retrieve-v3/favorite/hooks/use-favorite.ts#L520)。
- 用例：[TC-FAVORITE-D-005-01](../../测试用例/模块细节/FAVORITE.md#tc-favorite-d-005-01)、[TC-FAVORITE-D-005-02](../../测试用例/模块细节/FAVORITE.md#tc-favorite-d-005-02)。

## LOG-FAVORITE-D-006 · 新窗口打开的查询还原

链接按收藏类型与查询信息恢复。

- 类型：atomic；上级总览：LOG-FAVORITE-003；优先级：P0。
- 具体分支：`const handleNewLink`。
- 源码：[src/views/retrieve-v3/favorite/hooks/use-favorite.ts:445](../../../src/views/retrieve-v3/favorite/hooks/use-favorite.ts#L445)。
- 用例：[TC-FAVORITE-D-006-01](../../测试用例/模块细节/FAVORITE.md#tc-favorite-d-006-01)、[TC-FAVORITE-D-006-02](../../测试用例/模块细节/FAVORITE.md#tc-favorite-d-006-02)。

## LOG-FAVORITE-D-007 · 分享短链加载失败和过期

分享页解析分享数据后路由到实际目标。

- 类型：atomic；上级总览：LOG-FAVORITE-004；优先级：P0。
- 具体分支：`setup()`。
- 源码：[src/views/share/index.tsx:38](../../../src/views/share/index.tsx#L38)。
- 用例：[TC-FAVORITE-D-007-01](../../测试用例/模块细节/FAVORITE.md#tc-favorite-d-007-01)、[TC-FAVORITE-D-007-02](../../测试用例/模块细节/FAVORITE.md#tc-favorite-d-007-02)。

## LOG-FAVORITE-D-008 · DataID映射跳转与歧义

data-id入口需解析为当前可用日志资源。

- 类型：atomic；上级总览：LOG-FAVORITE-004；优先级：P1。
- 具体分支：`setup()`。
- 源码：[src/views/data-id-url/index.tsx:35](../../../src/views/data-id-url/index.tsx#L35)。
- 用例：[TC-FAVORITE-D-008-01](../../测试用例/模块细节/FAVORITE.md#tc-favorite-d-008-01)、[TC-FAVORITE-D-008-02](../../测试用例/模块细节/FAVORITE.md#tc-favorite-d-008-02)。

## LOG-FAVORITE-D-009 · 分组重命名解散后进未分组

重命名改组名；解散后收藏进 unknown 未分组。

- 类型：atomic；上级总览：LOG-FAVORITE-002；优先级：P0。
- 具体分支：`解散后，该分组下的收藏项将统一挪动至[未分组]`。
- 源码：[src/views/retrieve-v3/favorite/components/collect-list/collect-list.tsx:102](../../../../src/views/retrieve-v3/favorite/components/collect-list/collect-list.tsx#L102)。
- 用例：[TC-FAVORITE-D-009-01](../../测试用例/模块细节/FAVORITE.md#tc-favorite-d-009-01)、[TC-FAVORITE-D-009-02](../../测试用例/模块细节/FAVORITE.md#tc-favorite-d-009-02)。

## LOG-FAVORITE-D-010 · 收藏栏显隐宽度持久化

拖宽 160–400；拖到最小隐藏并写 isAutoShowCollect。

- 类型：atomic；上级总览：LOG-FAVORITE-005；优先级：P1。
- 具体分支：`dragMoving`。
- 源码：[src/views/retrieve-v3/favorite/components/drag-container/drag-container.tsx:56](../../../../src/views/retrieve-v3/favorite/components/drag-container/drag-container.tsx#L56)。
- 用例：[TC-FAVORITE-D-010-01](../../测试用例/模块细节/FAVORITE.md#tc-favorite-d-010-01)、[TC-FAVORITE-D-010-02](../../测试用例/模块细节/FAVORITE.md#tc-favorite-d-010-02)。
