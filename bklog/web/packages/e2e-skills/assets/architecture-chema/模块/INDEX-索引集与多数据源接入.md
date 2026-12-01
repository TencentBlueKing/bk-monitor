# 索引集与多数据源接入

[返回总览](../README.md) · [测试用例](../测试用例/INDEX.md) · [流程图源](../流程图/INDEX.mmd)

## 职责与入口

来源场景 → 索引候选 → 索引集配置与权限 → 创建/编辑 → 详情及检索入口。

入口：`采集/计算平台/第三方 ES 的索引集列表、创建和详情`。

前置条件：已登录，使用专用测试业务；菜单及资源权限可用。`packages/web-v1/**` 不属于本模块范围。

## 数据流与业务关系

```mermaid
flowchart LR
  N0["来源场景"]
  N1["索引候选"]
  N2["索引集配置与权限"]
  N3["创建/编辑"]
  N4["详情及检索入口"]
  N0 --> N1
  N1 --> N2
  N2 --> N3
  N3 --> N4
```

图为基于下列源码的模块级关系归纳；箭头表示数据/业务先后关系，不等于每个节点之间都有直接函数调用。具体调用见[关键交互图](../流程图/关键交互.md)。

## 功能与验证要点

### LOG-INDEX-001 索引集创建与编辑

- 功能路径：分别用采集、计算平台和第三方 ES 来源创建测试索引集，再编辑。
- 输出与验收预期：来源、结果表、时间字段及索引集 ID 回显正确；不混用场景参数。
- 异常/边界：取消创建及提交空结果表/非法索引匹配规则；预期：无效数据被拒绝，失败不产生可用索引集假象。
- 优先级：P0；数据集：`DATA-RESOURCE`。
- 用例：[TC-INDEX-001-N](../测试用例/INDEX.md#tc-index-001-n)、[TC-INDEX-001-E](../测试用例/INDEX.md#tc-index-001-e)。

### LOG-INDEX-002 索引详情与检索跳转

- 功能路径：从三类来源列表进入详情，再进入检索。
- 输出与验收预期：当前索引和空间随跳转传递，检索请求指向所选资源。
- 异常/边界：旧业务详情打开期间切业务再进入检索；预期：使用当前确认的资源上下文，不携带冲突 bizId。
- 优先级：P1；数据集：`DATA-RESOURCE`。
- 用例：[TC-INDEX-002-N](../测试用例/INDEX.md#tc-index-002-n)、[TC-INDEX-002-E](../测试用例/INDEX.md#tc-index-002-e)。

### LOG-INDEX-003 收藏标记、删除与权限

- 功能路径：标记一个索引集，刷新后取消标记；删除测试索引集。
- 输出与验收预期：标记状态持久化，删除只作用于目标资源。
- 异常/边界：无权限删除或取消确认；预期：不删除；权限提示关联目标资源；失败后仍可操作列表。
- 优先级：P1；数据集：`DATA-RESOURCE`。
- 用例：[TC-INDEX-003-N](../测试用例/INDEX.md#tc-index-003-n)、[TC-INDEX-003-E](../测试用例/INDEX.md#tc-index-003-e)。

### LOG-INDEX-004 时间、频次、耗时与检索历史

- 功能路径：查看索引详情中的检索统计与历史。
- 输出与验收预期：指标范围与当前索引一致，历史对应相应时间窗口。
- 异常/边界：切索引后延迟返回旧指标或空指标；预期：不混合两个索引指标，空值不误显示为旧值。
- 优先级：P1；数据集：`DATA-RESOURCE`。
- 用例：[TC-INDEX-004-N](../测试用例/INDEX.md#tc-index-004-n)、[TC-INDEX-004-E](../测试用例/INDEX.md#tc-index-004-e)。

### LOG-INDEX-005 索引快捷配置

- 功能路径：从检索页打开索引快捷配置，编辑后保存。
- 输出与验收预期：侧栏回显当前采集/字段并提交 fastUpdateCollection，保存后检索仍用同一索引。
- 异常/边界：保存失败或关闭未保存；预期：失败不改线上配置；取消不提交。
- 优先级：P1；数据集：`DATA-RESOURCE`。
- 用例：[TC-INDEX-005-N](../测试用例/INDEX.md#tc-index-005-n)、[TC-INDEX-005-E](../测试用例/INDEX.md#tc-index-005-e)。

### LOG-INDEX-006 索引基础信息

- 功能路径：查看操作记录、审计信息和健康状态。
- 输出与验收预期：操作记录按 index_set 分页；健康状态用 healthMap 展示 green/yellow/red。
- 异常/边界：记录接口失败或无记录；预期：失败不把空表当成无审计能力；空记录与请求失败可区分。
- 优先级：P1；数据集：`DATA-RESOURCE`。
- 用例：[TC-INDEX-006-N](../测试用例/INDEX.md#tc-index-006-n)、[TC-INDEX-006-E](../测试用例/INDEX.md#tc-index-006-e)。

### LOG-INDEX-007 物理索引

- 功能路径：查看物理索引分页，并在可删时删除。
- 输出与验收预期：指标分页只影响当前页；仅剩一条时删除禁用。
- 异常/边界：删除最后一条或删除失败；预期：最后一条删除按钮禁用；失败保留原列表。
- 优先级：P1；数据集：`DATA-RESOURCE`。
- 用例：[TC-INDEX-007-N](../测试用例/INDEX.md#tc-index-007-n)、[TC-INDEX-007-E](../测试用例/INDEX.md#tc-index-007-e)。

## 源码与接口

- [src/views/manage/manage-access/components/index-set/list/index.vue](../../src/views/manage/manage-access/components/index-set/list/index.vue#L1)
- [src/views/manage/manage-access/components/index-set/create/index.vue](../../src/views/manage/manage-access/components/index-set/create/index.vue#L1)
- [src/views/manage/manage-access/components/index-set/manage/index.vue](../../src/views/manage/manage-access/components/index-set/manage/index.vue#L1)
- [src/services/indexSet.js](../../src/services/indexSet.js#L32)
- [src/services/custom.js](../../src/services/custom.js#L27)

服务声明见[接口清单](../清单/接口声明.json)。本模块涉及服务命名空间：`indexSet`、`result-tables`、`custom`。需以调用处 data/query/params 和接口响应为准；服务声明本身不证明请求已发生。

## 回归边界

涉及查询、字段或空间状态时，同时执行 APP、QUERY、RESULT、SHARED 的 P0 用例。菜单隐藏、第三方服务不可用及条件编译未启用分别记录为配置条件或阻塞；不得静默从覆盖分母中移除。上述预期尚未经产品实测。

## 控件与状态细节

本模块已补充[14个细项](模块细节/INDEX.md)与[26条样本用例](../测试用例/模块细节/INDEX.md)。上方保留业务主流程索引；细节断言及证据以新增章节为准。
