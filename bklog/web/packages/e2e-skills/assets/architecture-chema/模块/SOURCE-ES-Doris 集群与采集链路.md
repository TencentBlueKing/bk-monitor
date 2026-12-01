# ES/Doris 集群与采集链路

[返回总览](../README.md) · [测试用例](../测试用例/SOURCE.md) · [流程图源](../流程图/SOURCE.mmd)

## 职责与入口

集群类型与权限 → 集群配置/连通性 → 列表与状态 → 采集链路引用。

入口：`/#/manage/es-cluster-manage、manage-data-link-conf`。

前置条件：已登录，使用专用测试业务；菜单及资源权限可用。`packages/web-v1/**` 不属于本模块范围。

## 数据流与业务关系

```mermaid
flowchart LR
  N0["集群类型与权限"]
  N1["集群配置/连通性"]
  N2["列表与状态"]
  N3["采集链路引用"]
  N0 --> N1
  N1 --> N2
  N2 --> N3
```

图为基于下列源码的模块级关系归纳；箭头表示数据/业务先后关系，不等于每个节点之间都有直接函数调用。具体调用见[关键交互图](../流程图/关键交互.md)。

## 功能与验证要点

### LOG-SOURCE-001 集群接入和连通性

- 功能路径：配置专用测试 ES 集群，执行连接检测并保存编辑。
- 输出与验收预期：连接检测、集群详情与列表引用同一目标；凭据不写入测试报告。
- 异常/边界：错误连接参数、超时及权限不足；预期：提示失败，不能以列表可见替代连接成功。
- 优先级：P0；数据集：`DATA-RESOURCE`。
- 用例：[TC-SOURCE-001-N](../测试用例/SOURCE.md#tc-source-001-n)、[TC-SOURCE-001-E](../测试用例/SOURCE.md#tc-source-001-e)。

### LOG-SOURCE-002 Doris 条件入口与集群操作

- 功能路径：在支持 Doris 的测试配置切换 ES/Doris，再执行可用管理操作。
- 输出与验收预期：类型与权限判定一致，列表和操作请求针对当前类型。
- 异常/边界：Doris 开关关闭或访问被拒绝；预期：不能执行 Doris 管理；切回 ES 后状态可恢复。
- 优先级：P1；数据集：`DATA-RESOURCE`。
- 用例：[TC-SOURCE-002-N](../测试用例/SOURCE.md#tc-source-002-n)、[TC-SOURCE-002-E](../测试用例/SOURCE.md#tc-source-002-e)。

### LOG-SOURCE-003 采集链路配置

- 功能路径：创建测试 data_link，选择集群并编辑，回列表检查。
- 输出与验收预期：链路与所选集群、业务参数一致。
- 异常/边界：删除引用中的链路或集群列表请求失败；预期：显示引用/加载错误，不保存错误的空集群关联。
- 优先级：P1；数据集：`DATA-RESOURCE`。
- 用例：[TC-SOURCE-003-N](../测试用例/SOURCE.md#tc-source-003-n)、[TC-SOURCE-003-E](../测试用例/SOURCE.md#tc-source-003-e)。

## 源码与接口

- [src/views/manage-v2/es-cluster/cluster-manage/index.tsx](../../src/views/manage-v2/es-cluster/cluster-manage/index.tsx#L27)
- [src/views/manage/manage-data-link/manage-data-link-conf/index.vue](../../src/views/manage/manage-data-link/manage-data-link-conf/index.vue#L1)
- [src/services/source.js](../../src/services/source.js#L31)
- [src/services/link-configuration.js](../../src/services/link-configuration.js#L32)

服务声明见[接口清单](../清单/接口声明.json)。本模块涉及服务命名空间：`source`、`link-configuration`。需以调用处 data/query/params 和接口响应为准；服务声明本身不证明请求已发生。

## 回归边界

涉及查询、字段或空间状态时，同时执行 APP、QUERY、RESULT、SHARED 的 P0 用例。菜单隐藏、第三方服务不可用及条件编译未启用分别记录为配置条件或阻塞；不得静默从覆盖分母中移除。上述预期尚未经产品实测。

## 控件与状态细节

本模块已补充[15个细项](模块细节/SOURCE.md)与[29条样本用例](../测试用例/模块细节/SOURCE.md)。上方保留业务主流程索引；细节断言及证据以新增章节为准。
