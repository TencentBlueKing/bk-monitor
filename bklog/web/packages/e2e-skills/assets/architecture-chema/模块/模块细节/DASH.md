# DASH：控件与状态细节

[全模块自测入口](../../验证方案/全模块自测.md)

本页包含6个细项、11条样本用例。源码行为与验收契约分开：下述行为来自指定符号，预期是待实测目标；含“契约”的异常项不表示代码已经保证。

## 操作与状态关系

这是业务状态关系归纳，不是完整函数调用图。

```mermaid
flowchart LR
  N0["新旧入口"]
  N1["查看和管理权限"]
  N2["业务iframe地址"]
  N3["消息及最近仪表盘"]
  N0 --> N1
  N1 --> N2
  N2 --> N3
  N2 --> E["校验失败或请求异常"]
  E --> N1
  N3 --> X["取消 离页或切作用域"]
```

## LOG-DASH-D-001 · 新监控窗口与日志内旧仪表盘入口

两个按钮分别window.open监控和路由进入default-dashboard。

- 类型：atomic；上级总览：LOG-DASH-001；优先级：P1。
- 具体分支：`const handleBtnClick`。
- 源码：[src/views/dashboard/home.tsx:44](../../../src/views/dashboard/home.tsx#L44)。
- 用例：[TC-DASH-D-001-01](../../测试用例/模块细节/DASH.md#tc-dash-d-001-01)、[TC-DASH-D-001-02](../../测试用例/模块细节/DASH.md#tc-dash-d-001-02)。

## LOG-DASH-D-002 · 仪表盘查看权限与空iframe

切业务先清src和权限再检查查看能力。

- 类型：atomic；上级总览：LOG-DASH-001；优先级：P0。
- 具体分支：`async handleBizChange()`。
- 源码：[src/views/dashboard/old-index.vue:115](../../../src/views/dashboard/old-index.vue#L115)。
- 用例：[TC-DASH-D-002-01](../../测试用例/模块细节/DASH.md#tc-dash-d-002-01)、[TC-DASH-D-002-02](../../测试用例/模块细节/DASH.md#tc-dash-d-002-02)。

## LOG-DASH-D-003 · 按业务恢复最近仪表盘

localStorage按bkBizId保存dashboardId，路径规范SITE_URL斜线。

- 类型：atomic；上级总览：LOG-DASH-002；优先级：P1。
- 具体分支：`updateIframeSrc()`。
- 源码：[src/views/dashboard/old-index.vue:122](../../../src/views/dashboard/old-index.vue#L122)。
- 用例：[TC-DASH-D-003-01](../../测试用例/模块细节/DASH.md#tc-dash-d-003-01)、[TC-DASH-D-003-02](../../测试用例/模块细节/DASH.md#tc-dash-d-003-02)。

## LOG-DASH-D-004 · 嵌入消息pathname解析与来源

从/d/id/提取ID后写业务缓存。

- 类型：atomic；上级总览：LOG-DASH-003；优先级：P0。
- 具体分支：`messageListener(e)`。
- 源码：[src/views/dashboard/old-index.vue:100](../../../src/views/dashboard/old-index.vue#L100)。
- 用例：[TC-DASH-D-004-01](../../测试用例/模块细节/DASH.md#tc-dash-d-004-01)、[TC-DASH-D-004-02](../../测试用例/模块细节/DASH.md#tc-dash-d-004-02)。

## LOG-DASH-D-005 · iframe加载后的管理权限

manageAction在load后处理，管理权限不同于查看。

- 类型：atomic；上级总览：LOG-DASH-003；优先级：P1。
- 具体分支：`async handleIframeLoad()`。
- 源码：[src/views/dashboard/old-index.vue:166](../../../src/views/dashboard/old-index.vue#L166)。
- 用例：[TC-DASH-D-005-01](../../测试用例/模块细节/DASH.md#tc-dash-d-005-01)、[TC-DASH-D-005-02](../../测试用例/模块细节/DASH.md#tc-dash-d-005-02)。

## LOG-DASH-D-006 · message监听生命周期

卸载移除消息监听。

- 类型：atomic；上级总览：LOG-DASH-003；优先级：P1。
- 具体分支：`window.removeEventListener('message'`。
- 源码：[src/views/dashboard/old-index.vue:97](../../../src/views/dashboard/old-index.vue#L97)。
- 用例：[TC-DASH-D-006-01](../../测试用例/模块细节/DASH.md#tc-dash-d-006-01)。
