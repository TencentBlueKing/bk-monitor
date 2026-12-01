# SHARED：控件与状态细节

[全模块自测入口](../../验证方案/全模块自测.md)

本页包含17个细项、33条样本用例。源码行为与验收契约分开：下述行为来自指定符号，预期是待实测目标；含“契约”的异常项不表示代码已经保证。

## 操作与状态关系

这是业务状态关系归纳，不是完整函数调用图。

```mermaid
flowchart LR
  N0["配置及请求作用域"]
  N1["取消和环境能力"]
  N2["Worker或缓存路径"]
  N3["响应及遥测"]
  N0 --> N1
  N1 --> N2
  N2 --> N3
  N2 --> E["校验失败或请求异常"]
  E --> N1
  N3 --> X["取消 离页或切作用域"]
```

## LOG-SHARED-D-001 · 功能开关on/off/debug默认值

on/off优先，debug有白名单先判断白名单，再黑名单，均空false。

- 类型：atomic；上级总览：LOG-SHARED-001；优先级：P0。
- 具体分支：`export const isFeatureToggleOn`。
- 源码：[src/hooks/use-feature-toggle.ts:58](../../../src/hooks/use-feature-toggle.ts#L58)。
- 用例：[TC-SHARED-D-001-01](../../测试用例/模块细节/SHARED.md#tc-shared-d-001-01)、[TC-SHARED-D-001-02](../../测试用例/模块细节/SHARED.md#tc-shared-d-001-02)。

## LOG-SHARED-D-002 · 多值开关命中与空ID

多候选任一命中，空候选不命中。

- 类型：atomic；上级总览：LOG-SHARED-001；优先级：P0。
- 具体分支：`const isHitList`。
- 源码：[src/hooks/use-feature-toggle.ts:50](../../../src/hooks/use-feature-toggle.ts#L50)。
- 用例：[TC-SHARED-D-002-01](../../测试用例/模块细节/SHARED.md#tc-shared-d-002-01)、[TC-SHARED-D-002-02](../../测试用例/模块细节/SHARED.md#tc-shared-d-002-02)。

## LOG-SHARED-D-003 · 请求URL三类拼接

用户API、绝对URL、普通相对URL分别处理。

- 类型：atomic；上级总览：LOG-SHARED-001；优先级：P1。
- 具体分支：`const buildRequestConfig`。
- 源码：[src/request/index.ts:52](../../../src/request/index.ts#L52)。
- 用例：[TC-SHARED-D-003-01](../../测试用例/模块细节/SHARED.md#tc-shared-d-003-01)、[TC-SHARED-D-003-02](../../测试用例/模块细节/SHARED.md#tc-shared-d-003-02)。

## LOG-SHARED-D-004 · 空间租户请求头与Traceparent

当前space/tenant有值才附加，traceparent可显式跳过。

- 类型：atomic；上级总览：LOG-SHARED-001；优先级：P0。
- 具体分支：`headers['X-Bk-Space-Uid']`。
- 源码：[src/request/index.ts:93](../../../src/request/index.ts#L93)。
- 用例：[TC-SHARED-D-004-01](../../测试用例/模块细节/SHARED.md#tc-shared-d-004-01)、[TC-SHARED-D-004-02](../../测试用例/模块细节/SHARED.md#tc-shared-d-004-02)。

## LOG-SHARED-D-005 · GET无body与AbortSignal传递

非GET序列化JSON，GET不传body，signal透传。

- 类型：atomic；上级总览：LOG-SHARED-001；优先级：P0。
- 具体分支：`body: ['GET', 'HEAD']`。
- 源码：[src/request/index.ts:107](../../../src/request/index.ts#L107)。
- 用例：[TC-SHARED-D-005-01](../../测试用例/模块细节/SHARED.md#tc-shared-d-005-01)、[TC-SHARED-D-005-02](../../测试用例/模块细节/SHARED.md#tc-shared-d-005-02)。

## LOG-SHARED-D-006 · 请求池同key取消与全部取消

取消删除指定key，cancelAll清整个Map。

- 类型：atomic；上级总览：LOG-SHARED-001；优先级：P0。
- 具体分支：`execCanceToken(key`。
- 源码：[src/store/request-pool.ts:44](../../../src/store/request-pool.ts#L44)。
- 用例：[TC-SHARED-D-006-01](../../测试用例/模块细节/SHARED.md#tc-shared-d-006-01)、[TC-SHARED-D-006-02](../../测试用例/模块细节/SHARED.md#tc-shared-d-006-02)。

## LOG-SHARED-D-007 · Worker不支持与IndexedDB不可用

Worker流式检索先检查运行环境和IndexedDB能力。

- 类型：atomic；上级总览：LOG-SHARED-002；优先级：P0。
- 具体分支：`if (!this.workerSupported)`。
- 源码：[src/storage/services/retrieve-search-worker.service.ts:144](../../../src/storage/services/retrieve-search-worker.service.ts#L144)。
- 用例：[TC-SHARED-D-007-01](../../测试用例/模块细节/SHARED.md#tc-shared-d-007-01)、[TC-SHARED-D-007-02](../../测试用例/模块细节/SHARED.md#tc-shared-d-007-02)。

## LOG-SHARED-D-008 · Worker超时与迟到消息

超时发送cancel并清pending，按requestId匹配消息。

- 类型：atomic；上级总览：LOG-SHARED-002；优先级：P0。
- 具体分支：`WebWorker search stream timeout`。
- 源码：[src/storage/services/retrieve-search-worker.service.ts:267](../../../src/storage/services/retrieve-search-worker.service.ts#L267)。
- 用例：[TC-SHARED-D-008-01](../../测试用例/模块细节/SHARED.md#tc-shared-d-008-01)、[TC-SHARED-D-008-02](../../测试用例/模块细节/SHARED.md#tc-shared-d-008-02)。

## LOG-SHARED-D-009 · Worker加载/消息错误释放全部pending

运行错误使待处理请求失败，并重置worker。

- 类型：atomic；上级总览：LOG-SHARED-002；优先级：P0。
- 具体分支：`this.rejectAllPending`。
- 源码：[src/storage/services/retrieve-search-worker.service.ts:395](../../../src/storage/services/retrieve-search-worker.service.ts#L395)。
- 用例：[TC-SHARED-D-009-01](../../测试用例/模块细节/SHARED.md#tc-shared-d-009-01)。

## LOG-SHARED-D-010 · 通用响应与登录失效分开

HTTP错误、业务失败和登录过期由请求层分流。

- 类型：atomic；上级总览：LOG-SHARED-001；优先级：P0。
- 具体分支：`function handleReject`。
- 源码：[src/api/index.js:274](../../../src/api/index.js#L274)。
- 用例：[TC-SHARED-D-010-01](../../测试用例/模块细节/SHARED.md#tc-shared-d-010-01)、[TC-SHARED-D-010-02](../../测试用例/模块细节/SHARED.md#tc-shared-d-010-02)。

## LOG-SHARED-D-011 · 流式搜索进度不等于终态

progress消息仅更新阶段，终态再完成pending。

- 类型：atomic；上级总览：LOG-SHARED-002；优先级：P0。
- 具体分支：`if (message.progress)`。
- 源码：[src/storage/services/retrieve-search-worker.service.ts:314](../../../src/storage/services/retrieve-search-worker.service.ts#L314)。
- 用例：[TC-SHARED-D-011-01](../../测试用例/模块细节/SHARED.md#tc-shared-d-011-01)、[TC-SHARED-D-011-02](../../测试用例/模块细节/SHARED.md#tc-shared-d-011-02)。

## LOG-SHARED-D-012 · 语言cookie与组件库语言一致

语言从cookie读取，en时切组件库英文，缺失回zh-cn。

- 类型：atomic；上级总览：LOG-SHARED-004；优先级：P1。
- 具体分支：`const localLanguage = jsCookie.get('blueking_language')`。
- 源码：[src/language/i18n.ts:40](../../../src/language/i18n.ts#L40)。
- 用例：[TC-SHARED-D-012-01](../../测试用例/模块细节/SHARED.md#tc-shared-d-012-01)、[TC-SHARED-D-012-02](../../测试用例/模块细节/SHARED.md#tc-shared-d-012-02)。

## LOG-SHARED-D-013 · 全局别名/省略方向/行数保存与取消

弹层临时配置确认后更新storage。

- 类型：atomic；上级总览：LOG-SHARED-004；优先级：P1。
- 具体分支：`function handleConfirm()`。
- 源码：[src/views/retrieve-v2/sub-bar/bar-global-setting.tsx:175](../../../src/views/retrieve-v2/sub-bar/bar-global-setting.tsx#L175)。
- 用例：[TC-SHARED-D-013-01](../../测试用例/模块细节/SHARED.md#tc-shared-d-013-01)、[TC-SHARED-D-013-02](../../测试用例/模块细节/SHARED.md#tc-shared-d-013-02)。

## LOG-SHARED-D-014 · RUM开启条件、单例与宿主排除

需enabled+endpoint且非监控组件，重复初始化复用实例。

- 类型：atomic；上级总览：LOG-SHARED-005；优先级：P0。
- 具体分支：`export const canStartRum`。
- 源码：[src/open-telemetry.ts:58](../../../src/open-telemetry.ts#L58)。
- 用例：[TC-SHARED-D-014-01](../../测试用例/模块细节/SHARED.md#tc-shared-d-014-01)、[TC-SHARED-D-014-02](../../测试用例/模块细节/SHARED.md#tc-shared-d-014-02)。

## LOG-SHARED-D-015 · 遥测URL归一和敏感参数遮盖

token/bk_ticket/access_token遮盖，路径数字/UUID归为:id。

- 类型：atomic；上级总览：LOG-SHARED-005；优先级：P0。
- 具体分支：`export const redactRumUrl`。
- 源码：[src/open-telemetry.ts:55](../../../src/open-telemetry.ts#L55)。
- 用例：[TC-SHARED-D-015-01](../../测试用例/模块细节/SHARED.md#tc-shared-d-015-01)、[TC-SHARED-D-015-02](../../测试用例/模块细节/SHARED.md#tc-shared-d-015-02)。

## LOG-SHARED-D-016 · 缓存按queryKey隔离与原始/渲染副本

queryKey构造rowKey，渲染投影和复制原文分开。

- 类型：atomic；上级总览：LOG-SHARED-003；优先级：P0。
- 具体分支：`async replaceRows(`。
- 源码：[src/storage/services/retrieve-row-cache.service.ts:78](../../../src/storage/services/retrieve-row-cache.service.ts#L78)。
- 用例：[TC-SHARED-D-016-01](../../测试用例/模块细节/SHARED.md#tc-shared-d-016-01)、[TC-SHARED-D-016-02](../../测试用例/模块细节/SHARED.md#tc-shared-d-016-02)。

## LOG-SHARED-D-017 · 缓存部分命中时保持请求顺序

内存缺失项从DB读取后回填对应位置。

- 类型：atomic；上级总览：LOG-SHARED-003；优先级：P0。
- 具体分支：`async getCopyRows(`。
- 源码：[src/storage/services/retrieve-row-cache.service.ts:210](../../../src/storage/services/retrieve-row-cache.service.ts#L210)。
- 用例：[TC-SHARED-D-017-01](../../测试用例/模块细节/SHARED.md#tc-shared-d-017-01)、[TC-SHARED-D-017-02](../../测试用例/模块细节/SHARED.md#tc-shared-d-017-02)。
