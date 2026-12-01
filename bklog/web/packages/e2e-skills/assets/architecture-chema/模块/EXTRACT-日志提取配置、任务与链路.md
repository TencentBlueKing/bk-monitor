# 日志提取配置、任务与链路

[返回总览](../README.md) · [测试用例](../测试用例/EXTRACT.md) · [流程图源](../流程图/EXTRACT.mmd)

## 职责与入口

提取策略与链路 → 主机/路径预览 → 文本过滤与文件选择 → 下载任务 → 状态/下载/克隆。

入口：`/#/manage/manage-log-extract、log-extract-task、extract-link-manage/list`。

前置条件：已登录，使用专用测试业务；菜单及资源权限可用。`packages/web-v1/**` 不属于本模块范围。

## 数据流与业务关系

```mermaid
flowchart LR
  N0["提取策略与链路"]
  N1["主机/路径预览"]
  N2["文本过滤与文件选择"]
  N3["下载任务"]
  N4["状态/下载/克隆"]
  N0 --> N1
  N1 --> N2
  N2 --> N3
  N3 --> N4
```

图为基于下列源码的模块级关系归纳；箭头表示数据/业务先后关系，不等于每个节点之间都有直接函数调用。具体调用见[关键交互图](../流程图/关键交互.md)。

## 功能与验证要点

### LOG-EXTRACT-001 提取权限策略

- 功能路径：为测试主机及路径创建提取策略并编辑。
- 输出与验收预期：策略范围与生效业务一致，路径预览依据可用范围。
- 异常/边界：尝试不在策略范围内的路径；预期：预览/提交受策略限制，不能把无权限路径加入下载任务。
- 优先级：P0；数据集：`DATA-RESOURCE`。
- 用例：[TC-EXTRACT-001-N](../测试用例/EXTRACT.md#tc-extract-001-n)、[TC-EXTRACT-001-E](../测试用例/EXTRACT.md#tc-extract-001-e)。

### LOG-EXTRACT-002 文件预览与创建任务

- 功能路径：选主机、链路、目录和时间，预览并选择文件，设置文本过滤后提交。
- 输出与验收预期：createDownloadTask 包含所选 ip_list/file_path/link_id 及 filter_type/filter_content；成功返回任务列表。
- 异常/边界：创建接口失败后再次提交；预期：loading 解除，输入可修正，不伪报完成或重复创建。
- 优先级：P0；数据集：`DATA-RESOURCE`。
- 用例：[TC-EXTRACT-002-N](../测试用例/EXTRACT.md#tc-extract-002-n)、[TC-EXTRACT-002-E](../测试用例/EXTRACT.md#tc-extract-002-e)。

### LOG-EXTRACT-003 任务状态、重试和下载

- 功能路径：打开测试任务详情，查看状态并下载，失败文件触发重试。
- 输出与验收预期：下载 URL 与目标任务绑定，重试结果可回查。
- 异常/边界：任务失败或下载链接过期；预期：提供失败结果，不下载其他任务缓存文件。
- 优先级：P1；数据集：`DATA-RESOURCE`。
- 用例：[TC-EXTRACT-003-N](../测试用例/EXTRACT.md#tc-extract-003-n)、[TC-EXTRACT-003-E](../测试用例/EXTRACT.md#tc-extract-003-e)。

### LOG-EXTRACT-004 克隆任务及一次性状态

- 功能路径：从列表克隆任务，修改路径后提交。
- 输出与验收预期：恢复原任务的主机/过滤/预览信息，修改后创建独立任务，cloneData 被消费。
- 异常/边界：直接刷新克隆入口或 cloneData 缺失；预期：不复用之前另一任务的克隆数据；可作为新任务填写。
- 优先级：P1；数据集：`DATA-RESOURCE`。
- 用例：[TC-EXTRACT-004-N](../测试用例/EXTRACT.md#tc-extract-004-n)、[TC-EXTRACT-004-E](../测试用例/EXTRACT.md#tc-extract-004-e)。

### LOG-EXTRACT-005 提取链路维护

- 功能路径：创建、编辑专用提取链路，在任务创建中选择它。
- 输出与验收预期：链路信息保存后回显，任务引用对应 link_id。
- 异常/边界：删除被引用链路或无权限编辑；预期：引用/权限限制明确，原任务信息不被静默替换。
- 优先级：P1；数据集：`DATA-RESOURCE`。
- 用例：[TC-EXTRACT-005-N](../测试用例/EXTRACT.md#tc-extract-005-n)、[TC-EXTRACT-005-E](../测试用例/EXTRACT.md#tc-extract-005-e)。

## 源码与接口

- [src/views/manage-v2/log-extract/extract-task/task-create/index.tsx](../../src/views/manage-v2/log-extract/extract-task/task-create/index.tsx#L27)
- [src/views/manage-v2/log-extract/extract-task/task-list/index.tsx](../../src/views/manage-v2/log-extract/extract-task/task-list/index.tsx#L27)
- [src/views/manage-v2/log-extract/extract-config/index.tsx](../../src/views/manage-v2/log-extract/extract-config/index.tsx#L27)
- [src/views/manage-v2/log-extract/extract-link/link-create.tsx](../../src/views/manage-v2/log-extract/extract-link/link-create.tsx#L26)
- [src/services/extract.js](../../src/services/extract.js#L27)
- [src/services/extract-manage.js](../../src/services/extract-manage.js#L27)

服务声明见[接口清单](../清单/接口声明.json)。本模块涉及服务命名空间：`extract`、`extract-manage`。需以调用处 data/query/params 和接口响应为准；服务声明本身不证明请求已发生。

## 回归边界

涉及查询、字段或空间状态时，同时执行 APP、QUERY、RESULT、SHARED 的 P0 用例。菜单隐藏、第三方服务不可用及条件编译未启用分别记录为配置条件或阻塞；不得静默从覆盖分母中移除。上述预期尚未经产品实测。

## 控件与状态细节

本模块已补充[16个细项](模块细节/EXTRACT.md)与[32条样本用例](../测试用例/模块细节/EXTRACT.md)。上方保留业务主流程索引；细节断言及证据以新增章节为准。
