# 日志聚类、模式与规则

[返回总览](../README.md) · [测试用例](../测试用例/CLUSTER.md) · [流程图源](../流程图/CLUSTER.mmd)

## 职责与入口

字段/聚类配置 → 开通状态检查 → TopOperation 参数 → 模式搜索 → 聚类表格及规则操作。

入口：`检索页 tab=clustering 和 /#/template-manage`。

前置条件：已登录，使用专用测试业务；菜单及资源权限可用。`packages/web-v1/**` 不属于本模块范围。

## 数据流与业务关系

```mermaid
flowchart LR
  N0["字段/聚类配置"]
  N1["开通状态检查"]
  N2["TopOperation 参数"]
  N3["模式搜索"]
  N4["聚类表格及规则操作"]
  N0 --> N1
  N1 --> N2
  N2 --> N3
  N3 --> N4
```

图为基于下列源码的模块级关系归纳；箭头表示数据/业务先后关系，不等于每个节点之间都有直接函数调用。具体调用见[关键交互图](../流程图/关键交互.md)。

## 功能与验证要点

### LOG-CLUSTER-001 聚类开通与状态轮询

- 功能路径：对未开通索引进入聚类，完成测试配置并观察准备/完成状态。
- 输出与验收预期：开通入口与配置状态一致，完成后展示聚类操作区。
- 异常/边界：模拟开通失败和状态接口失败后重试；预期：失败有对应视图；切索引/离页停止旧状态轮询。
- 优先级：P0；数据集：`DATA-CLUSTER`。
- 用例：[TC-CLUSTER-001-N](../测试用例/CLUSTER.md#tc-cluster-001-n)、[TC-CLUSTER-001-E](../测试用例/CLUSTER.md#tc-cluster-001-e)。

### LOG-CLUSTER-002 查询刷新和条件同步

- 功能路径：在聚类页改变主搜索条件后点击查询，再点击一次查询。
- 输出与验收预期：每次明确查询触发当前索引的模式搜索，表格随响应更新。
- 异常/边界：A 查询慢返回，提交 B 查询并切换索引；预期：最终使用当前条件与索引的数据，不显示过期模式。
- 优先级：P0；数据集：`DATA-CLUSTER`。
- 用例：[TC-CLUSTER-002-N](../测试用例/CLUSTER.md#tc-cluster-002-n)、[TC-CLUSTER-002-E](../测试用例/CLUSTER.md#tc-cluster-002-e)。

### LOG-CLUSTER-003 敏感度、分组及同比

- 功能路径：设置 pattern_level、group_by、year_on_year_hour 和仅新模式。
- 输出与验收预期：请求与 URL clusterParams 对应选择，模式数/同比与固定响应一致。
- 异常/边界：分组为空、同比关闭及零模式结果；预期：保留合法空参数，旧同比列和旧结果不残留。
- 优先级：P1；数据集：`DATA-CLUSTER`。
- 用例：[TC-CLUSTER-003-N](../测试用例/CLUSTER.md#tc-cluster-003-n)、[TC-CLUSTER-003-E](../测试用例/CLUSTER.md#tc-cluster-003-e)。

### LOG-CLUSTER-004 模式备注和负责人

- 功能路径：给一个模式设置备注、负责人，再筛选该负责人。
- 输出与验收预期：变更关联正确模式，刷新后可恢复，筛选只保留对应行。
- 异常/边界：删除备注或保存失败；预期：删除后的显示与返回一致；失败不伪装已保存。
- 优先级：P1；数据集：`DATA-CLUSTER`。
- 用例：[TC-CLUSTER-004-N](../测试用例/CLUSTER.md#tc-cluster-004-n)、[TC-CLUSTER-004-E](../测试用例/CLUSTER.md#tc-cluster-004-e)。

### LOG-CLUSTER-005 规则模板与正则调试

- 功能路径：创建测试规则模板，对固定样例调试后应用。
- 输出与验收预期：模板名与规则保存一致，调试结果能对照样例，应用到指定索引。
- 异常/边界：非法正则、重名模板、删除已引用模板；预期：校验/后端错误可见，不覆盖原规则；记录引用限制。
- 优先级：P1；数据集：`DATA-CLUSTER`。
- 用例：[TC-CLUSTER-005-N](../测试用例/CLUSTER.md#tc-cluster-005-n)、[TC-CLUSTER-005-E](../测试用例/CLUSTER.md#tc-cluster-005-e)。

### LOG-CLUSTER-006 模式下钻、变量与策略

- 功能路径：对固定模式查看占位符分布、趋势及样例，进入策略配置。
- 输出与验收预期：下钻条件绑定当前模式；策略对象与索引、模式匹配。
- 异常/边界：切模式后旧分布返回或策略接口失败；预期：不串用旧模式结果；失败不显示策略已生效。
- 优先级：P1；数据集：`DATA-CLUSTER`。
- 用例：[TC-CLUSTER-006-N](../测试用例/CLUSTER.md#tc-cluster-006-n)、[TC-CLUSTER-006-E](../测试用例/CLUSTER.md#tc-cluster-006-e)。

## 源码与接口

- [src/views/retrieve-v3/search-result/log-clustering/index.tsx](../../src/views/retrieve-v3/search-result/log-clustering/index.tsx#L26)
- [src/views/retrieve-v3/search-result/log-clustering/top-operation/index.tsx](../../src/views/retrieve-v3/search-result/log-clustering/top-operation/index.tsx#L27)
- [src/views/retrieve-v3/search-result/template-manage/index.tsx](../../src/views/retrieve-v3/search-result/template-manage/index.tsx#L27)
- [src/services/log-clustering.ts](../../src/services/log-clustering.ts#L31)

服务声明见[接口清单](../清单/接口声明.json)。本模块涉及服务命名空间：`retrieve`、`log-clustering`、`alert_strategy`。需以调用处 data/query/params 和接口响应为准；服务声明本身不证明请求已发生。

## 回归边界

涉及查询、字段或空间状态时，同时执行 APP、QUERY、RESULT、SHARED 的 P0 用例。菜单隐藏、第三方服务不可用及条件编译未启用分别记录为配置条件或阻塞；不得静默从覆盖分母中移除。上述预期尚未经产品实测。

## 控件与状态细节

本模块已补充[17个细项](模块细节/CLUSTER.md)与[33条样本用例](../测试用例/模块细节/CLUSTER.md)。上方保留业务主流程索引；细节断言及证据以新增章节为准。
