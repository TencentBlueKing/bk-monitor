# 收藏、分组与分享

[返回总览](../README.md) · [测试用例](../测试用例/FAVORITE.md) · [流程图源](../流程图/FAVORITE.mmd)

## 职责与入口

检索快照 → 收藏/分组或分享 token → 恢复 Store 配置与路由 → 重新查询。

入口：`检索收藏栏及 /#/share/:linkId?`。

前置条件：已登录，使用专用测试业务；菜单及资源权限可用。`packages/web-v1/**` 不属于本模块范围。

## 数据流与业务关系

```mermaid
flowchart LR
  N0["检索快照"]
  N1["收藏/分组或分享 token"]
  N2["恢复 Store 配置与路由"]
  N3["重新查询"]
  N0 --> N1
  N1 --> N2
  N2 --> N3
```

图为基于下列源码的模块级关系归纳；箭头表示数据/业务先后关系，不等于每个节点之间都有直接函数调用。具体调用见[关键交互图](../流程图/关键交互.md)。

## 功能与验证要点

### LOG-FAVORITE-001 收藏新增与恢复

- 功能路径：保存包含索引、条件和时间的收藏，更改条件后点击收藏。
- 输出与验收预期：恢复保存的查询上下文，名称与内容一致。
- 异常/边界：编辑收藏后刷新再恢复；预期：恢复编辑后内容，不保留旧快照。
- 优先级：P1；数据集：`DATA-LOG`。
- 用例：[TC-FAVORITE-001-N](../测试用例/FAVORITE.md#tc-favorite-001-n)、[TC-FAVORITE-001-E](../测试用例/FAVORITE.md#tc-favorite-001-e)。

### LOG-FAVORITE-002 分组、排序与批量操作

- 功能路径：创建测试分组，把两条收藏移入，调整顺序后刷新。
- 输出与验收预期：分组归属和顺序保持，批量操作只作用于选择项。
- 异常/边界：删除分组/收藏前取消，再执行并让接口失败；预期：取消不变更；失败不丢失本地列表中的有效项。
- 优先级：P1；数据集：`DATA-RESOURCE`。
- 用例：[TC-FAVORITE-002-N](../测试用例/FAVORITE.md#tc-favorite-002-n)、[TC-FAVORITE-002-E](../测试用例/FAVORITE.md#tc-favorite-002-e)。

### LOG-FAVORITE-003 分享 token 恢复

- 功能路径：生成测试分享并以新浏览器上下文打开。
- 输出与验收预期：从 token 返回数据恢复 storage、indexItem、字段配置和目标路由。
- 异常/边界：打开失效 token 与缺失 linkId 的分享路径；预期：失效显示解析失败；缺失 token 回检索，不持续转圈。
- 优先级：P0；数据集：`DATA-LOG`。
- 用例：[TC-FAVORITE-003-N](../测试用例/FAVORITE.md#tc-favorite-003-n)、[TC-FAVORITE-003-E](../测试用例/FAVORITE.md#tc-favorite-003-e)。

### LOG-FAVORITE-004 data_id 到索引跳转

- 功能路径：打开 /data_id/ 对应测试 data ID，保留一项查询参数。
- 输出与验收预期：跳到返回的 index_set_id 和 space_uid，保留其余查询并去除旧 bizId。
- 异常/边界：使用不存在的 data ID；预期：显示解析失败，不跳到旧索引。
- 优先级：P1；数据集：`DATA-RESOURCE`。
- 用例：[TC-FAVORITE-004-N](../测试用例/FAVORITE.md#tc-favorite-004-n)、[TC-FAVORITE-004-E](../测试用例/FAVORITE.md#tc-favorite-004-e)。

### LOG-FAVORITE-005 收藏栏

- 功能路径：显示/隐藏收藏栏、调整宽度并刷新页面。
- 输出与验收预期：宽度限制在 160–400；拖到最小隐藏；isAutoShowCollect 持久化。
- 异常/边界：刷新或切空间后检查恢复；预期：持久化只作用于收藏栏布局，不改查询条件。
- 优先级：P1；数据集：`DATA-LOG`。
- 用例：[TC-FAVORITE-005-N](../测试用例/FAVORITE.md#tc-favorite-005-n)、[TC-FAVORITE-005-E](../测试用例/FAVORITE.md#tc-favorite-005-e)。

## 源码与接口

- [src/views/retrieve-v3/favorite/hooks/use-favorite.ts](../../src/views/retrieve-v3/favorite/hooks/use-favorite.ts#L27)
- [src/views/retrieve-v3/favorite/index.tsx](../../src/views/retrieve-v3/favorite/index.tsx#L27)
- [src/views/share/index.tsx](../../src/views/share/index.tsx#L27)
- [src/views/data-id-url/index.tsx](../../src/views/data-id-url/index.tsx#L27)

服务声明见[接口清单](../清单/接口声明.json)。本模块涉及服务命名空间：`favorite`、`retrieve`。需以调用处 data/query/params 和接口响应为准；服务声明本身不证明请求已发生。

## 回归边界

涉及查询、字段或空间状态时，同时执行 APP、QUERY、RESULT、SHARED 的 P0 用例。菜单隐藏、第三方服务不可用及条件编译未启用分别记录为配置条件或阻塞；不得静默从覆盖分母中移除。上述预期尚未经产品实测。

## 控件与状态细节

本模块已补充[10个细项](模块细节/FAVORITE.md)与[20条样本用例](../测试用例/模块细节/FAVORITE.md)。上方保留业务主流程索引；细节断言及证据以新增章节为准。
