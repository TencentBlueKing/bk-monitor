# APP：控件与状态细节

[全模块自测入口](../../验证方案/全模块自测.md)

本页包含8个细项、16条样本用例。源码行为与验收契约分开：下述行为来自指定符号，预期是待实测目标；含“契约”的异常项不表示代码已经保证。

## 操作与状态关系

这是业务状态关系归纳，不是完整函数调用图。

```mermaid
flowchart LR
  N0["地址和空间"]
  N1["恢复或正常切换"]
  N2["菜单和权限检查"]
  N3["挂载页面"]
  N0 --> N1
  N1 --> N2
  N2 --> N3
  N2 --> E["校验失败或请求异常"]
  E --> N1
  N3 --> X["取消 离页或切作用域"]
```

## LOG-APP-D-001 · 空间解析失败后恢复原索引与查询

恢复分支复制原params/query，仅重写空间标识；旧未授权链接迁移query.indexId。

- 类型：atomic；上级总览：LOG-APP-001；优先级：P0。
- 具体分支：`buildSpaceRecoveryLocation`。
- 源码：[src/global/bk-space-choice/space-switch-route.ts:48](../../../src/global/bk-space-choice/space-switch-route.ts#L48)。
- 用例：[TC-APP-D-001-01](../../测试用例/模块细节/APP.md#tc-app-d-001-01)、[TC-APP-D-001-02](../../测试用例/模块细节/APP.md#tc-app-d-001-02)。

## LOG-APP-D-002 · 场景切空间的参数白名单

场景切空间重置默认k8s，仅保留明确允许的时间/模式等参数。

- 类型：atomic；上级总览：LOG-APP-002；优先级：P0。
- 具体分支：`buildSpaceSwitchQuery`。
- 源码：[src/global/bk-space-choice/space-switch-route.ts:82](../../../src/global/bk-space-choice/space-switch-route.ts#L82)。
- 用例：[TC-APP-D-002-01](../../测试用例/模块细节/APP.md#tc-app-d-002-01)、[TC-APP-D-002-02](../../测试用例/模块细节/APP.md#tc-app-d-002-02)。

## LOG-APP-D-003 · 空间字段规范化与去重

空间列表先规范标识再构建可用列表。

- 类型：atomic；上级总览：LOG-APP-002；优先级：P1。
- 具体分支：`normalizeSpaceList`。
- 源码：[src/store/services/space-list.service.ts:62](../../../src/store/services/space-list.service.ts#L62)。
- 用例：[TC-APP-D-003-01](../../测试用例/模块细节/APP.md#tc-app-d-003-01)、[TC-APP-D-003-02](../../测试用例/模块细节/APP.md#tc-app-d-003-02)。

## LOG-APP-D-004 · 离开路由时取消旧请求

路由切换对请求队列执行取消。

- 类型：atomic；上级总览：LOG-APP-006；优先级：P0。
- 具体分支：`const cancelRequest`。
- 源码：[src/router/index.js:154](../../../src/router/index.js#L154)。
- 用例：[TC-APP-D-004-01](../../测试用例/模块细节/APP.md#tc-app-d-004-01)、[TC-APP-D-004-02](../../测试用例/模块细节/APP.md#tc-app-d-004-02)。

## LOG-APP-D-005 · 菜单配置与默认入口

菜单由当前空间和内外部环境决定。

- 类型：atomic；上级总览：LOG-APP-003；优先级：P1。
- 具体分支：`getMenuListAction`。
- 源码：[src/store/actions/app-actions.js:27](../../../src/store/actions/app-actions.js#L27)。
- 用例：[TC-APP-D-005-01](../../测试用例/模块细节/APP.md#tc-app-d-005-01)、[TC-APP-D-005-02](../../测试用例/模块细节/APP.md#tc-app-d-005-02)。

## LOG-APP-D-006 · 检索Hub权限空态与重新挂载

Hub按当前应用上下文选择可用检索内容。

- 类型：atomic；上级总览：LOG-APP-006；优先级：P1。
- 具体分支：`setup()`。
- 源码：[src/views/retrieve-hub.tsx:40](../../../src/views/retrieve-hub.tsx#L40)。
- 用例：[TC-APP-D-006-01](../../测试用例/模块细节/APP.md#tc-app-d-006-01)、[TC-APP-D-006-02](../../测试用例/模块细节/APP.md#tc-app-d-006-02)。

## LOG-APP-D-007 · 权限检查拒绝时申请参数保持一致

任一is_allowed=false转申请，其余返回允许。

- 类型：atomic；上级总览：LOG-APP-004；优先级：P0。
- 具体分支：`export function checkAndGetDataAction`。
- 源码：[src/store/actions/app-actions.js:150](../../../src/store/actions/app-actions.js#L150)。
- 用例：[TC-APP-D-007-01](../../测试用例/模块细节/APP.md#tc-app-d-007-01)、[TC-APP-D-007-02](../../测试用例/模块细节/APP.md#tc-app-d-007-02)。

## LOG-APP-D-008 · 管理版本debug名单优先级

管理开关复用规范化名单；白名单非空优先。

- 类型：atomic；上级总览：LOG-APP-005；优先级：P1。
- 具体分支：`if (status === 'debug')`。
- 源码：[src/hooks/use-feature-toggle.ts:72](../../../src/hooks/use-feature-toggle.ts#L72)。
- 用例：[TC-APP-D-008-01](../../测试用例/模块细节/APP.md#tc-app-d-008-01)、[TC-APP-D-008-02](../../测试用例/模块细节/APP.md#tc-app-d-008-02)。

## LOG-APP-D-009 · 空间类型常用分组键盘与默认业务

类型 Tab、常用分组、上下回车、设默认业务。

- 类型：atomic；上级总览：LOG-APP-002；优先级：P1。
- 具体分支：`handleKeyDown`。
- 源码：[src/global/bk-space-choice/index.tsx:139](../../../../src/global/bk-space-choice/index.tsx#L139)。
- 用例：[TC-APP-D-009-01](../../测试用例/模块细节/APP.md#tc-app-d-009-01)、[TC-APP-D-009-02](../../测试用例/模块细节/APP.md#tc-app-d-009-02)。

## LOG-APP-D-010 · 头部用户菜单与帮助入口

用户菜单和产品文档/版本日志/问题反馈。

- 类型：atomic；上级总览：LOG-APP-007；优先级：P1。
- 具体分支：`dropdownHelpTriggerHandler`。
- 源码：[src/global/head-navi/index.tsx:315](../../../../src/global/head-navi/index.tsx#L315)。
- 用例：[TC-APP-D-010-01](../../测试用例/模块细节/APP.md#tc-app-d-010-01)、[TC-APP-D-010-02](../../测试用例/模块细节/APP.md#tc-app-d-010-02)。

## LOG-APP-D-011 · 全局设置菜单与跨页入口

全屏设置左侧菜单切换；检索页另有字段别名入口。

- 类型：atomic；上级总览：LOG-APP-003；优先级：P1。
- 具体分支：`getContentPanel`。
- 源码：[src/components/global-setting/index.tsx:64](../../../../src/components/global-setting/index.tsx#L64)。
- 用例：[TC-APP-D-011-01](../../测试用例/模块细节/APP.md#tc-app-d-011-01)、[TC-APP-D-011-02](../../测试用例/模块细节/APP.md#tc-app-d-011-02)。

## LOG-APP-D-012 · 公告展示与布局偏移

公告高度写入 store，顶栏和弹层跟随。

- 类型：atomic；上级总览：LOG-APP-008；优先级：P1。
- 具体分支：`showAlertChange`。
- 源码：[src/app.tsx:124](../../../../src/app.tsx#L124)。
- 用例：[TC-APP-D-012-01](../../测试用例/模块细节/APP.md#tc-app-d-012-01)、[TC-APP-D-012-02](../../测试用例/模块细节/APP.md#tc-app-d-012-02)。
