# 采集接入与采集任务

[返回总览](../README.md) · [测试用例](../测试用例/COLLECT.md) · [流程图源](../流程图/COLLECT.mmd)

## 职责与入口

采集列表与权限 → 分步配置 → 提交采集配置 → 任务/下发状态 → 列表回查。

入口：`/#/manage/log-collection/collection-item/list`。

前置条件：已登录，使用专用测试业务；菜单及资源权限可用。`packages/web-v1/**` 不属于本模块范围。

## 数据流与业务关系

```mermaid
flowchart LR
  N0["采集列表与权限"]
  N1["分步配置"]
  N2["提交采集配置"]
  N3["任务/下发状态"]
  N4["列表回查"]
  N0 --> N1
  N1 --> N2
  N2 --> N3
  N3 --> N4
```

图为基于下列源码的模块级关系归纳；箭头表示数据/业务先后关系，不等于每个节点之间都有直接函数调用。具体调用见[关键交互图](../流程图/关键交互.md)。

## 功能与验证要点

### LOG-COLLECT-001 采集列表、分组和分页

- 功能路径：按名称/类型过滤采集列表，翻页并调整索引分组。
- 输出与验收预期：过滤请求与界面一致，分组变化只影响选中资源，页切换不丢筛选。
- 异常/边界：筛选结果为空后清除条件；预期：列表恢复，分页回到有效范围，空态不等同请求失败。
- 优先级：P1；数据集：`DATA-RESOURCE`。
- 用例：[TC-COLLECT-001-N](../测试用例/COLLECT.md#tc-collect-001-n)、[TC-COLLECT-001-E](../测试用例/COLLECT.md#tc-collect-001-e)。

### LOG-COLLECT-002 主机采集新建和编辑

- 功能路径：在测试业务创建主机文本采集，填写路径、目标、清洗和存储，回列表打开编辑。
- 输出与验收预期：各步骤保存同一 collector ID，编辑回显路径/目标/存储一致。
- 异常/边界：路径或必填字段为空时跨步，再模拟保存失败；预期：校验阻止无效保存；失败不前进到完成态，已输入内容可继续修正。
- 优先级：P0；数据集：`DATA-RESOURCE`。
- 用例：[TC-COLLECT-002-N](../测试用例/COLLECT.md#tc-collect-002-n)、[TC-COLLECT-002-E](../测试用例/COLLECT.md#tc-collect-002-e)。

### LOG-COLLECT-003 容器采集目标选择

- 功能路径：创建容器采集，选择测试集群、命名空间及容器范围，预检后保存。
- 输出与验收预期：请求准确表达选中的容器目标，不误带主机采集字段。
- 异常/边界：集群无权限或目标不再存在；预期：目标选择/预检给出对应错误，不以空范围启动采集。
- 优先级：P0；数据集：`DATA-RESOURCE`。
- 用例：[TC-COLLECT-003-N](../测试用例/COLLECT.md#tc-collect-003-n)、[TC-COLLECT-003-E](../测试用例/COLLECT.md#tc-collect-003-e)。

### LOG-COLLECT-004 启停、重试与状态

- 功能路径：对专用采集项停用、启用，并对失败任务触发重试。
- 输出与验收预期：操作绑定该 collector，状态经过服务端确认后更新。
- 异常/边界：取消确认或令启停接口返回失败；预期：取消无请求；失败保留可解释状态，不将操作意图当作成功状态。
- 优先级：P0；数据集：`DATA-RESOURCE`。
- 用例：[TC-COLLECT-004-N](../测试用例/COLLECT.md#tc-collect-004-n)、[TC-COLLECT-004-E](../测试用例/COLLECT.md#tc-collect-004-e)。

### LOG-COLLECT-005 分步编辑与离开恢复

- 功能路径：直接打开 field/storage/masking/start/stop 路由并操作对应步骤。
- 输出与验收预期：路由定位相应步骤，切步时按 handleStepChange 完成需要的保存。
- 异常/边界：保存未完成时切换步骤或离开页面；预期：不丢失已确认配置，不出现重复提交；离页清理轮询/监听。
- 优先级：P1；数据集：`DATA-RESOURCE`。
- 用例：[TC-COLLECT-005-N](../测试用例/COLLECT.md#tc-collect-005-n)、[TC-COLLECT-005-E](../测试用例/COLLECT.md#tc-collect-005-e)。

### LOG-COLLECT-006 采集预检与任务日志

- 功能路径：选择不可用 Agent 目标执行预检，再查看下发任务日志。
- 输出与验收预期：预检与日志指向选中的主机/任务，成功与失败明细可辨。
- 异常/边界：恢复 Agent 后重试，分页查看多条日志；预期：新结果更新旧错误，任务日志顺序和任务归属不串位。
- 优先级：P1；数据集：`DATA-RESOURCE`。
- 用例：[TC-COLLECT-006-N](../测试用例/COLLECT.md#tc-collect-006-n)、[TC-COLLECT-006-E](../测试用例/COLLECT.md#tc-collect-006-e)。

### LOG-COLLECT-007 自定义上报

- 功能路径：在自定义上报入口创建并编辑测试配置，打开详情。
- 输出与验收预期：调用 custom_create/custom_update，详情与所建配置一致。
- 异常/边界：缺少必填项或无编辑权限；预期：校验/权限反馈明确，失败不生成伪成功详情。
- 优先级：P1；数据集：`DATA-RESOURCE`。
- 用例：[TC-COLLECT-007-N](../测试用例/COLLECT.md#tc-collect-007-n)、[TC-COLLECT-007-E](../测试用例/COLLECT.md#tc-collect-007-e)。

### LOG-COLLECT-008 添加已有采集项

- 功能路径：选中具体分组后打开添加已有采集项，同一次操作既新增又移除采集项。
- 输出与验收预期：确认后并行提交新增和移除，列表只反映本次变更，未变更直接关闭。
- 异常/边界：未选分组、隐藏停用项后只剩不可选项，或请求失败；预期：无有效变更不发请求；停用项按排除规则不可选；失败不改已有关联。
- 优先级：P1；数据集：`DATA-RESOURCE`。
- 用例：[TC-COLLECT-008-N](../测试用例/COLLECT.md#tc-collect-008-n)、[TC-COLLECT-008-E](../测试用例/COLLECT.md#tc-collect-008-e)。

### LOG-COLLECT-009 采集项详情

- 功能路径：从列表查看进入详情，切换基础信息、采集状态、数据存储、字段信息。
- 输出与验收预期：各 Tab 绑定同一 collectorId，内容来自 collect/details 且互不串数据。
- 异常/边界：无查看权限或未完成采集无 table_id；预期：无权限进入申请页；未完成采集被拦截到编辑而不是空详情。
- 优先级：P1；数据集：`DATA-RESOURCE`。
- 用例：[TC-COLLECT-009-N](../测试用例/COLLECT.md#tc-collect-009-n)、[TC-COLLECT-009-E](../测试用例/COLLECT.md#tc-collect-009-e)。

## 源码与接口

- [src/router/manage.js](../../src/router/manage.js#L27)
- [src/views/manage-v2/log-collection/index.tsx](../../src/views/manage-v2/log-collection/index.tsx#L27)
- [src/views/manage-v2/log-collection/hook/useCollectList.ts](../../src/views/manage-v2/log-collection/hook/useCollectList.ts#L27)
- [src/views/manage-v2/log-collection/components/create-operation/index.tsx](../../src/views/manage-v2/log-collection/components/create-operation/index.tsx#L27)
- [src/services/collect.js](../../src/services/collect.js#L28)

服务声明见[接口清单](../清单/接口声明.json)。本模块涉及服务命名空间：`collect`、`container`、`particulars`。需以调用处 data/query/params 和接口响应为准；服务声明本身不证明请求已发生。

## 回归边界

涉及查询、字段或空间状态时，同时执行 APP、QUERY、RESULT、SHARED 的 P0 用例。菜单隐藏、第三方服务不可用及条件编译未启用分别记录为配置条件或阻塞；不得静默从覆盖分母中移除。上述预期尚未经产品实测。

## 控件与状态细节

本模块已补充[21个细项](模块细节/COLLECT.md)与[42条样本用例](../测试用例/模块细节/COLLECT.md)。上方保留业务主流程索引；细节断言及证据以新增章节为准。
