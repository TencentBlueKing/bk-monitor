# 仪表盘与嵌入页面

[返回总览](../README.md) · [测试用例](../测试用例/DASH.md) · [流程图源](../流程图/DASH.mmd)

## 职责与入口

空间 → 仪表盘入口/目录 → 权限检查 → iframe 或保存接口 → 当前业务仪表盘。

入口：`/#/dashboard/home、default-dashboard、create-dashboard、create-folder、import-dashboard`。

前置条件：已登录，使用专用测试业务；菜单及资源权限可用。`packages/web-v1/**` 不属于本模块范围。

## 数据流与业务关系

```mermaid
flowchart LR
  N0["空间"]
  N1["仪表盘入口/目录"]
  N2["权限检查"]
  N3["iframe 或保存接口"]
  N4["当前业务仪表盘"]
  N0 --> N1
  N1 --> N2
  N2 --> N3
  N3 --> N4
```

图为基于下列源码的模块级关系归纳；箭头表示数据/业务先后关系，不等于每个节点之间都有直接函数调用。具体调用见[关键交互图](../流程图/关键交互.md)。

## 功能与验证要点

### LOG-DASH-001 目录及业务切换

- 功能路径：打开首页目录进入仪表盘，再切测试业务。
- 输出与验收预期：目录及嵌入页面使用当前业务，页面加载后展示对应内容。
- 异常/边界：iframe 加载失败或新业务无仪表盘；预期：异常/空态可区分，不残留前一业务的有效视图。
- 优先级：P1；数据集：`DATA-RESOURCE`。
- 用例：[TC-DASH-001-N](../测试用例/DASH.md#tc-dash-001-n)、[TC-DASH-001-E](../测试用例/DASH.md#tc-dash-001-e)。

### LOG-DASH-002 新建目录和仪表盘

- 功能路径：用管理账号新建测试目录及仪表盘，回目录检查。
- 输出与验收预期：新建目标归属正确，创建入口与嵌入管理动作匹配。
- 异常/边界：无管理权限账号打开 create-dashboard/create-folder；预期：权限检查限制管理动作，不仅隐藏按钮。
- 优先级：P1；数据集：`DATA-RESOURCE`。
- 用例：[TC-DASH-002-N](../测试用例/DASH.md#tc-dash-002-n)、[TC-DASH-002-E](../测试用例/DASH.md#tc-dash-002-e)。

### LOG-DASH-003 仪表盘导入与返回

- 功能路径：导入最小合法测试仪表盘，然后返回默认仪表盘。
- 输出与验收预期：导入动作作用于当前业务，返回路径正确。
- 异常/边界：格式错误的导入内容或 iframe 未就绪；预期：有明确错误或就绪处理，不对错误窗口发送管理动作。
- 优先级：P1；数据集：`DATA-RESOURCE`。
- 用例：[TC-DASH-003-N](../测试用例/DASH.md#tc-dash-003-n)、[TC-DASH-003-E](../测试用例/DASH.md#tc-dash-003-e)。

## 源码与接口

- [src/views/dashboard/home.tsx](../../src/views/dashboard/home.tsx#L26)
- [src/views/dashboard/old-index.vue](../../src/views/dashboard/old-index.vue#L1)
- [src/services/dashboard.js](../../src/services/dashboard.js#L2)
- [src/router/dashboard.js](../../src/router/dashboard.js#L28)

服务声明见[接口清单](../清单/接口声明.json)。本模块涉及服务命名空间：`dashboard`。需以调用处 data/query/params 和接口响应为准；服务声明本身不证明请求已发生。

## 回归边界

涉及查询、字段或空间状态时，同时执行 APP、QUERY、RESULT、SHARED 的 P0 用例。菜单隐藏、第三方服务不可用及条件编译未启用分别记录为配置条件或阻塞；不得静默从覆盖分母中移除。上述预期尚未经产品实测。

## 控件与状态细节

本模块已补充[6个细项](模块细节/DASH.md)与[11条样本用例](../测试用例/模块细节/DASH.md)。上方保留业务主流程索引；细节断言及证据以新增章节为准。
