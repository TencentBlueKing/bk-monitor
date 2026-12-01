# 归档仓库、归档与回溯

[返回总览](../README.md) · [测试用例](../测试用例/ARCHIVE.md) · [流程图源](../流程图/ARCHIVE.mmd)

## 职责与入口

归档仓库 → 归档配置 → 可回溯归档 → 回溯任务 → 批量状态查询与结果。

入口：`/#/manage/archive-repository、archive-list、archive-restore`。

前置条件：已登录，使用专用测试业务；菜单及资源权限可用。`packages/web-v1/**` 不属于本模块范围。

## 数据流与业务关系

```mermaid
flowchart LR
  N0["归档仓库"]
  N1["归档配置"]
  N2["可回溯归档"]
  N3["回溯任务"]
  N4["批量状态查询与结果"]
  N0 --> N1
  N1 --> N2
  N2 --> N3
  N3 --> N4
```

图为基于下列源码的模块级关系归纳；箭头表示数据/业务先后关系，不等于每个节点之间都有直接函数调用。具体调用见[关键交互图](../流程图/关键交互.md)。

## 功能与验证要点

### LOG-ARCHIVE-001 归档仓库维护

- 功能路径：新增专用测试仓库，查询列表后删除空测试仓库。
- 输出与验收预期：仓库名、集群与配置一致，删除后列表刷新。
- 异常/边界：仓库连接错误、被引用或删除取消；预期：错误/引用限制明确，取消不变更，不误删其他仓库。
- 优先级：P1；数据集：`DATA-RESOURCE`。
- 用例：[TC-ARCHIVE-001-N](../测试用例/ARCHIVE.md#tc-archive-001-n)、[TC-ARCHIVE-001-E](../测试用例/ARCHIVE.md#tc-archive-001-e)。

### LOG-ARCHIVE-002 归档配置生命周期

- 功能路径：创建测试归档配置，查看详情并编辑范围。
- 输出与验收预期：配置绑定正确索引和仓库，归档列表与详情一致。
- 异常/边界：归档创建/修改接口失败；预期：表单可修正，列表不出现伪成功条目。
- 优先级：P1；数据集：`DATA-RESOURCE`。
- 用例：[TC-ARCHIVE-002-N](../测试用例/ARCHIVE.md#tc-archive-002-n)、[TC-ARCHIVE-002-E](../测试用例/ARCHIVE.md#tc-archive-002-e)。

### LOG-ARCHIVE-003 回溯任务与状态

- 功能路径：选固定归档时间段创建回溯，观察批量状态更新。
- 输出与验收预期：回溯范围和目标一致，状态来源于任务返回，完成后可定位结果。
- 异常/边界：任务失败、空归档范围或状态请求失败；预期：显示对应状态，不能把状态请求失败当作任务完成。
- 优先级：P0；数据集：`DATA-RESOURCE`。
- 用例：[TC-ARCHIVE-003-N](../测试用例/ARCHIVE.md#tc-archive-003-n)、[TC-ARCHIVE-003-E](../测试用例/ARCHIVE.md#tc-archive-003-e)。

## 源码与接口

- [src/views/manage-v2/log-archive/archive-repository/index.tsx](../../src/views/manage-v2/log-archive/archive-repository/index.tsx#L27)
- [src/views/manage-v2/log-archive/archive-list/index.tsx](../../src/views/manage-v2/log-archive/archive-list/index.tsx#L27)
- [src/views/manage-v2/log-archive/archive-restore/index.tsx](../../src/views/manage-v2/log-archive/archive-restore/index.tsx#L27)
- [src/services/archive.js](../../src/services/archive.js#L28)

服务声明见[接口清单](../清单/接口声明.json)。本模块涉及服务命名空间：`archive`。需以调用处 data/query/params 和接口响应为准；服务声明本身不证明请求已发生。

## 回归边界

涉及查询、字段或空间状态时，同时执行 APP、QUERY、RESULT、SHARED 的 P0 用例。菜单隐藏、第三方服务不可用及条件编译未启用分别记录为配置条件或阻塞；不得静默从覆盖分母中移除。上述预期尚未经产品实测。

## 控件与状态细节

本模块已补充[11个细项](模块细节/ARCHIVE.md)与[22条样本用例](../测试用例/模块细节/ARCHIVE.md)。上方保留业务主流程索引；细节断言及证据以新增章节为准。
