# 请求、缓存、Worker 与通用体验

[返回总览](../README.md) · [测试用例](../测试用例/SHARED.md) · [流程图源](../流程图/SHARED.mmd)

## 职责与入口

调用者 → 参数/取消/错误处理 → API 或 Worker → 缓存作用域 → Store/视图。

入口：`跨模块公共能力`。

前置条件：已登录，使用专用测试业务；菜单及资源权限可用。`packages/web-v1/**` 不属于本模块范围。

## 数据流与业务关系

```mermaid
flowchart LR
  N0["调用者"]
  N1["参数/取消/错误处理"]
  N2["API 或 Worker"]
  N3["缓存作用域"]
  N4["Store/视图"]
  N0 --> N1
  N1 --> N2
  N2 --> N3
  N3 --> N4
```

图为基于下列源码的模块级关系归纳；箭头表示数据/业务先后关系，不等于每个节点之间都有直接函数调用。具体调用见[关键交互图](../流程图/关键交互.md)。

## 功能与验证要点

### LOG-SHARED-001 请求取消与错误收敛

- 功能路径：发起慢请求后切路由并再次查询，观察取消及错误处理。
- 输出与验收预期：取消不被当作业务成功；新请求正常完成，旧请求不更新当前页。
- 异常/边界：分别返回 401、403、500、超时和业务 result=false；预期：登录/权限/业务失败按实际分支处理，loading 结束，不产生无限重试。
- 优先级：P0；数据集：`DATA-FAILURE`。
- 用例：[TC-SHARED-001-N](../测试用例/SHARED.md#tc-shared-001-n)、[TC-SHARED-001-E](../测试用例/SHARED.md#tc-shared-001-e)。

### LOG-SHARED-002 流式搜索与 Worker 故障

- 功能路径：受控返回分批日志，在搜索进行中取消并发起新查询。
- 输出与验收预期：分批数据与当前 requestId 对应，总数和行缓存一致。
- 异常/边界：禁止 Worker 启动或返回解析错误；预期：错误有可解释反馈；若实际支持回退则验证结果一致，不假设所有故障都有回退。
- 优先级：P0；数据集：`DATA-FAILURE`。
- 用例：[TC-SHARED-002-N](../测试用例/SHARED.md#tc-shared-002-n)、[TC-SHARED-002-E](../测试用例/SHARED.md#tc-shared-002-e)。

### LOG-SHARED-003 本地缓存隔离与恢复

- 功能路径：查询后刷新，再切索引和空间，比较字段及行内容。
- 输出与验收预期：缓存键隔离作用域，恢复内容与当前查询一致。
- 异常/边界：禁用 IndexedDB 或模拟容量/读写失败；预期：界面不无限加载；按实现的降级行为继续或明确报错。
- 优先级：P0；数据集：`DATA-FAILURE`。
- 用例：[TC-SHARED-003-N](../测试用例/SHARED.md#tc-shared-003-n)、[TC-SHARED-003-E](../测试用例/SHARED.md#tc-shared-003-e)。

### LOG-SHARED-004 语言、布局与个人配置

- 功能路径：切换已支持语言、时区、个人展示配置并刷新。
- 输出与验收预期：文案与配置正常应用，主要操作仍可见，配置按约定持久化。
- 异常/边界：窄屏、长字段名、无效历史配置；预期：无主要控件遮挡；无效配置可恢复默认，不阻塞检索。
- 优先级：P2；数据集：`DATA-LOG`。
- 用例：[TC-SHARED-004-N](../测试用例/SHARED.md#tc-shared-004-n)、[TC-SHARED-004-E](../测试用例/SHARED.md#tc-shared-004-e)。

### LOG-SHARED-005 遥测与异常不阻断业务

- 功能路径：打开遥测配置执行检索，记录受控遥测请求。
- 输出与验收预期：检索不依赖上报完成，上报关联本次操作且报告不含凭据。
- 异常/边界：遥测服务失败或关闭上报开关；预期：业务查询仍可用，不因上报失败造成检索失败。
- 优先级：P2；数据集：`DATA-FAILURE`。
- 用例：[TC-SHARED-005-N](../测试用例/SHARED.md#tc-shared-005-n)、[TC-SHARED-005-E](../测试用例/SHARED.md#tc-shared-005-e)。

## 源码与接口

- [src/api/index.js](../../src/api/index.js#L32)
- [src/request/index.ts](../../src/request/index.ts#L27)
- [src/store/request-pool.ts](../../src/store/request-pool.ts#L26)
- [src/storage/index.ts](../../src/storage/index.ts#L21)
- [src/storage/services/retrieve-search-worker.service.ts](../../src/storage/services/retrieve-search-worker.service.ts#L5)
- [src/hooks/use-feature-toggle.ts](../../src/hooks/use-feature-toggle.ts#L34)
- [src/open-telemetry.ts](../../src/open-telemetry.ts#L26)

服务声明见[接口清单](../清单/接口声明.json)。本模块涉及服务命名空间：`userInfo`。需以调用处 data/query/params 和接口响应为准；服务声明本身不证明请求已发生。

## 回归边界

公共入口和共享状态修改会扩大回归范围；执行所有依赖业务模块的用例。菜单隐藏、第三方服务不可用及条件编译未启用分别记录为配置条件或阻塞；不得静默从覆盖分母中移除。上述预期尚未经产品实测。

## 控件与状态细节

本模块已补充[17个细项](模块细节/SHARED.md)与[33条样本用例](../测试用例/模块细节/SHARED.md)。上方保留业务主流程索引；细节断言及证据以新增章节为准。
