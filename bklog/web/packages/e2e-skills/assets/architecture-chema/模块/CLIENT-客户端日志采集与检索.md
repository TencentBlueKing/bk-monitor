# 客户端日志采集与检索

[返回总览](../README.md) · [测试用例](../测试用例/CLIENT.md) · [流程图源](../流程图/CLIENT.mmd)

## 职责与入口

用户/客户端 → 采集任务 → 同步与文件状态 → 任务日志列表 → 详情查看。

入口：`/#/manage/tgpa-task/list、/#/client-log-search`。

前置条件：已登录，使用专用测试业务；菜单及资源权限可用。`packages/web-v1/**` 不属于本模块范围。

## 数据流与业务关系

```mermaid
flowchart LR
  N0["用户/客户端"]
  N1["采集任务"]
  N2["同步与文件状态"]
  N3["任务日志列表"]
  N4["详情查看"]
  N0 --> N1
  N1 --> N2
  N2 --> N3
  N3 --> N4
```

图为基于下列源码的模块级关系归纳；箭头表示数据/业务先后关系，不等于每个节点之间都有直接函数调用。具体调用见[关键交互图](../流程图/关键交互.md)。

## 功能与验证要点

### LOG-CLIENT-001 客户端任务查询与采集

- 功能路径：按测试用户查询任务，发起测试客户端采集。
- 输出与验收预期：用户、任务、业务关系准确，任务创建结果可查询。
- 异常/边界：无匹配用户或创建失败；预期：空用户与错误状态可区分，不显示前一用户任务。
- 优先级：P1；数据集：`DATA-RESOURCE`。
- 用例：[TC-CLIENT-001-N](../测试用例/CLIENT.md#tc-client-001-n)、[TC-CLIENT-001-E](../测试用例/CLIENT.md#tc-client-001-e)。

### LOG-CLIENT-002 用户上报同步与文件状态

- 功能路径：选择测试用户上报记录同步，查看同步记录及文件状态。
- 输出与验收预期：同步绑定目标记录，进度和文件状态按服务端更新。
- 异常/边界：文件失败或同步请求失败；预期：失败可回查，不显示已下载/已同步成功。
- 优先级：P1；数据集：`DATA-RESOURCE`。
- 用例：[TC-CLIENT-002-N](../测试用例/CLIENT.md#tc-client-002-n)、[TC-CLIENT-002-E](../测试用例/CLIENT.md#tc-client-002-e)。

### LOG-CLIENT-003 客户端信息及日志详情

- 功能路径：选择 openid、任务，查看客户端信息与日志详情。
- 输出与验收预期：信息及日志属于同一用户和任务，详情支持当前工具操作。
- 异常/边界：快速切两条任务，使旧详情最后返回；预期：最终显示新任务，旧日志不串入。
- 优先级：P0；数据集：`DATA-LOG`。
- 用例：[TC-CLIENT-003-N](../测试用例/CLIENT.md#tc-client-003-n)、[TC-CLIENT-003-E](../测试用例/CLIENT.md#tc-client-003-e)。

### LOG-CLIENT-004 客户端清洗配置

- 功能路径：从客户端管理打开 clean-config，保存测试解析规则。
- 输出与验收预期：配置针对客户端采集项，预览与样例字段一致。
- 异常/边界：缺少采集项标识或无权限；预期：给出不可配置状态，不修改其他采集项。
- 优先级：P1；数据集：`DATA-CLEAN`。
- 用例：[TC-CLIENT-004-N](../测试用例/CLIENT.md#tc-client-004-n)、[TC-CLIENT-004-E](../测试用例/CLIENT.md#tc-client-004-e)。

## 源码与接口

- [src/views/manage-v2/client-log/index.tsx](../../src/views/manage-v2/client-log/index.tsx#L27)
- [src/views/manage-v2/client-log/hooks/use-search-task.ts](../../src/views/manage-v2/client-log/hooks/use-search-task.ts#L27)
- [src/views/client-log-search/index.tsx](../../src/views/client-log-search/index.tsx#L27)
- [src/services/client-log.ts](../../src/services/client-log.ts#L28)
- [src/services/collect.js](../../src/services/collect.js#L28)

服务声明见[接口清单](../清单/接口声明.json)。本模块涉及服务命名空间：`client-log`、`collect`。需以调用处 data/query/params 和接口响应为准；服务声明本身不证明请求已发生。

## 回归边界

涉及查询、字段或空间状态时，同时执行 APP、QUERY、RESULT、SHARED 的 P0 用例。菜单隐藏、第三方服务不可用及条件编译未启用分别记录为配置条件或阻塞；不得静默从覆盖分母中移除。上述预期尚未经产品实测。

## 控件与状态细节

本模块已补充[11个细项](模块细节/CLIENT.md)与[22条样本用例](../测试用例/模块细节/CLIENT.md)。上方保留业务主流程索引；细节断言及证据以新增章节为准。
