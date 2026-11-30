/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2017-2025 Tencent.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 *
 * License for 蓝鲸智云PaaS平台 (BlueKing PaaS):
 *
 * ---------------------------------------------------
 * Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
 * documentation files (the "Software"), to deal in the Software without restriction, including without limitation
 * the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and
 * to permit persons to whom the Software is furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all copies or substantial portions of
 * the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO
 * THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF
 * CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS
 * IN THE SOFTWARE.
 */
export const OT_MD = `# @blueking/rum-web

## 接入应用

在应用主入口初始化一个 SDK 实例。将示例中的应用名换成本侧栏显示的应用名，填入当前环境的 Collector 根地址和应用上报 Token。根地址可以包含网关路径，SDK 会自动在末尾追加 \`/v1/rum\`。

### npm

\`\`\`bash
npm install --save-exact @blueking/rum-web@0.1.1
\`\`\`

\`\`\`javascript
import { BkRumWeb } from '@blueking/rum-web';

const rum = new BkRumWeb({
  application: { name: 'your-app', environment: 'production', version: '1.0.0' },
  transport: {
    endpoint: 'https://rum-collector.example.com',
    token: 'your-report-token',
  },
});
\`\`\`

### CDN

使用 script 标签接入时，可直接通过全局构造函数初始化。

\`\`\`html
<script src="https://unpkg.com/@blueking/rum-web@0.1.1/dist/bk-rum-web.global.js"></script>
<script>
  const rum = new window.BkRumWeb({
    application: { name: 'your-app', environment: 'production', version: '1.0.0' },
    transport: {
      endpoint: 'https://rum-collector.example.com',
      token: 'your-report-token',
    },
  });
</script>
\`\`\`

## 验证首批上报

打开浏览器开发者工具的 Network 面板，访问一个页面并切换路由。按 \`v1/rum\` 过滤，等待批量发送，或调用 \`await rum.flush()\`。确认 POST 返回 2xx，请求体包含 \`resourceSpans\`，其中 \`service.name\` 与应用名一致。跨域部署时，Collector 需要允许应用来源、POST 和 Authorization 请求头。

## 采集配置

SDK 默认自动启动，采集会话、页面访问、Fetch/XHR、静态资源、浏览器异常、Web Vitals、白屏、设备和用户操作。采样按会话生效，\`session.sampleRate\` 默认为 1。以下选项可按需加入初始化配置。

| 选项 | 用途 |
| --- | --- |
| \`tracking.view.getUrlTemplate\` | 返回路由模板，例如 \`/orders/:id\`，便于按页面汇总。自动模式支持 History 和 hash 路由。 |
| \`tracking.request.allowedTracingUrls\` | 指定可接收 traceparent 的后端地址。使用检查 origin 和路径的函数限制范围。 |
| \`tracking.request.excludedUrls\` | 排除无需采集的请求。要同时排除对页面稳定耗时的影响，将同一规则加入 \`tracking.view.excludedActivityUrls\`。 |
| \`tracking.blankScreen.rootSelector\` | 指定应用挂载节点，例如 \`#app\`。 |
| \`tracking.longTask\`、\`tracking.cspViolation\`、\`tracking.websocket\` | 设为 \`true\` 可分别采集长任务、CSP 违规和 WebSocket。 |
| \`privacy.redactUrl\`、\`privacy.redactAttributes\` | 清洗上报的 URL 和属性。路径中的分享凭据需要业务方显式脱敏。 |

## 用户与业务事件

用户身份就绪后，通过 \`rum.setUser({ id: userId })\` 更新后续事件的用户标识。SDK 原样传递该字段，按业务要求选择可上报的 ID。

\`\`\`javascript
// 首次手动上报前，等待自动启动完成。
await rum.start();

rum.reportAction({ name: 'save_settings' });
rum.reportCustomEvent({ name: 'app_ready' });
\`\`\`

在业务或框架的异常处理器中调用 \`rum.reportCustomEvent({ name: 'save_failed', error })\`，其中 \`error\` 为捕获的 Error 实例。该事件可按 \`span_type=custom\` 和 \`outcome.type=error\` 查询，异常堆栈记录在 exception 事件中。

框架接入、采样、插件和字段说明见 npm 包内的 \`skills/bk-rum-web/SKILL.md\` 及其 \`references/\` 目录。`;

export const AEGIS_MD = `# @tencent/aegis-web-sdk-v2

Aegis Web SDK v2 是Tencent OTeam开发用于 Web 页面的前端上报 SDK。它可以自动采集 PV、页面性能、Web Vitals、JS 错误、Promise 异常、资源加载错误、设备信息等数据，也支持按需开启接口测速、静态资源测速、SPA 路由、会话、白屏、WebSocket 等能力。

## 1. 安装和使用

### CDN 使用

\`\`\`html
<script src="https://aegis.cdn-go.cn/aegis-sdk-v2/latest/aegis.min.js"></script>
<script>
  window.AegisV2 = new Aegis({
    id: 'SDK-xxxxxx',
    hostUrl: {
      url: 'https://bk-aegis.tencent.com/collect',
    },
  });
</script>
\`\`\`

如果需要固定版本：

\`\`\`html
<script src="https://aegis.cdn-go.cn/aegis-sdk-v2/2.0.3/aegis.min.js"></script>
\`\`\`

如果需要指纹能力，可以使用：

\`\`\`html
<script src="https://aegis.cdn-go.cn/aegis-sdk-v2/latest/aegis.f.min.js"></script>
\`\`\`

### npm 使用

\`\`\`bash
npm install @tencent/aegis-web-sdk-v2
\`\`\`

\`\`\`javascript
import Aegis from '@tencent/aegis-web-sdk-v2';

const aegis = new Aegis({
  id: 'SDK-xxxxxx',
  hostUrl: {
    url: 'https://bk-aegis.tencent.com/collect',
  },
});

window.Aegis = aegis;
\`\`\`

\`id\` 是项目上报标识，通常从伽利略平台创建 Web 监控对象后获得。\`hostUrl.url\` 是上报地址，国内默认使用 \`https://bk-aegis.tencent.com/collect\`，海外可按需替换为 \`https://tgalileo.com/collect\`。

## 2. 默认采集

只配置 \`id\` 和 \`hostUrl.url\` 后，SDK 已经默认开启常用能力：

- \`pv\`: 页面访问上报。
- \`aid\`: 访问 ID，用于辅助识别一次访问。
- \`error\`: JS 错误、Promise 异常、静态资源加载错误。
- \`device\`: 设备、浏览器、屏幕等环境信息。
- \`close\`: 页面关闭时补充上报。
- \`pagePerformance\`: 页面加载性能和首屏时间。
- \`webVitals\`: FCP、LCP、CLS、INP 等体验指标。
- \`custom\`: 业务自定义日志、事件、测速。

默认关闭的能力需要手动打开：

- \`api\`: fetch / XMLHttpRequest 接口测速。
- \`assetSpeed\`: img、script、css、audio、video 等静态资源测速。
- \`spa\`: SPA 路由变化 PV。
- \`session\`: 会话、页面视图、用户操作链路。
- \`blankScreen\`: 白屏检测。
- \`websocket\`: WebSocket 上报。
- \`fId\`: 浏览器指纹，增强 UV 识别，但会增加性能开销。
- \`ie\`: IE 兼容补丁。

Web SDK 中 \`sendPvImmediately\` 默认是 \`true\`，PV 会尽量立即上报，避免被采样或节流影响。

## 3. 给数据加上用户和版本

\`\`\`javascript
const aegis = new Aegis({
  id: 'SDK-xxxxxx',
  uid: window.USER_ID,
  version: '1.0.0',
  env: 'production',
  hostUrl: {
    url: 'https://bk-aegis.tencent.com/collect',
  },
});
\`\`\`

常用基础字段：

- \`uid\`: 用户 ID，便于按用户排查问题。
- \`version\`: 应用版本，便于定位某个版本的异常或性能变化。
- \`env\`: 运行环境，默认 \`production\`。非生产环境日志等级更详细。
- \`pageUrl\`: 手动指定当前页面地址。
- \`urlHandler\`: 全局页面 URL 处理函数，优先级高于 \`pageUrl\`，适合去掉动态参数或敏感参数。

运行中也可以更新配置：

\`\`\`javascript
aegis.setConfig({
  uid: 'user-001',
  version: '1.0.1',
});
\`\`\`

如果要补充当前页面快照信息：

\`\`\`javascript
aegis.updateSnapshootInfo({
  from: location.href,
  biz: {
    module: 'order',
  },
});
\`\`\`

## 4. 按需打开 SPA、接口和资源采集

多数 Web 应用建议先打开这三类能力：

\`\`\`javascript
const aegis = new Aegis({
  id: 'SDK-xxxxxx',
  hostUrl: {
    url: 'https://bk-aegis.tencent.com/collect',
  },
  plugin: {
    spa: {
      onRouterChange() {
        return {
          routeName: document.title,
          from: location.href,
        };
      },
    },
    api: true,
    assetSpeed: true,
  },
});
\`\`\`

- \`spa\`: 监听 \`pushState\`、\`replaceState\`、\`hashchange\`、\`popstate\`，路由变化时上报 PV。
- \`spa.onRouterChange\`: 路由变化时追加快照信息，适合补充路由名、业务模块等字段。
- \`api\`: 自动改写 \`fetch\` 和 \`XMLHttpRequest\`，采集接口耗时、状态码、retcode、请求链路信息。
- \`assetSpeed\`: 采集静态资源加载耗时和资源加载失败。

如果是传统多页应用，可以不开 \`spa\`，默认 \`pv\` 插件会在页面初始化时上报一次 PV。

## 5. 配置接口采集

接口采集默认只需要 \`api: true\`。如果要识别业务 retcode、采集请求响应详情或注入 trace header，可以改成对象配置：

\`\`\`javascript
const aegis = new Aegis({
  id: 'SDK-xxxxxx',
  hostUrl: {
    url: 'https://bk-aegis.tencent.com/collect',
  },
  plugin: {
    api: {
      reportWhenError: true,
      reportAbort: false,
      apiDetail: true,
      retCodeHandler(data) {
        const body = JSON.parse(data || '{}');
        return {
          code: body.code,
          isErr: body.code !== 0,
        };
      },
      reqParamHandler(body) {
        return typeof body === 'string' ? body.replace(/password=[^&]+/g, 'password=***') : body;
      },
      resBodyHandler(body) {
        return String(body).slice(0, 2000);
      },
      reqHeaders: ['x-request-id'],
      resHeaders: ['trace-id'],
      injectTraceHeader: 'traceparent',
      injectTraceUrls: [/^https://api.example.com/],
      injectTraceIgnoreUrls: [//login/],
      urlHandler(url) {
        return url.replace(//user/d+/, '/user/:id');
      },
      ignoreUrls: [//healthz/],
    },
  },
});
\`\`\`

\`plugin.api\` 常用配置：

- \`apiDetail\`: 是否采集请求参数和响应内容。建议只在需要排障时开启，并做好脱敏。
- \`retCodeHandler\`: 从响应体中解析业务返回码，返回 \`{ code, isErr }\`。
- \`reqParamHandler\`: 处理请求参数，可用于截断和脱敏。
- \`resBodyHandler\`: 处理响应体，可用于截断和脱敏。
- \`reqHeaders\`: 允许上报的请求头白名单。
- \`resHeaders\`: 允许上报的响应头白名单。
- \`reportWhenError\`: 接口异常是否强制上报，默认 \`true\`。
- \`reportAbort\`: XHR abort 是否上报，默认不报。
- \`resourceTypeHandler\`: 自定义 URL 类型判断，把某些请求识别为接口或静态资源。
- \`urlHandler\`: 上报前格式化 URL，适合去掉 query 或动态 ID。
- \`urlRewrite\`: SDK 改写请求前重写 URL，返回的新 URL 会真正用于请求。
- \`reportUrls\`: 只上报命中的接口。
- \`ignoreUrls\`: 不上报命中的接口。
- \`apiDetailReportUrls\`: 只对命中的接口采集详情。
- \`apiDetailIgnoreUrls\`: 不对命中的接口采集详情。
- \`injectTraceHeader\`: 注入链路请求头，可选 \`traceparent\`、\`b3\`、\`sw8\`、\`sentry-trace\`。
- \`injectTraceUrls\`: 只对命中的 URL 注入 trace header。
- \`injectTraceIgnoreUrls\`: 不对命中的 URL 注入 trace header。
- \`isSSE\`: 自定义判断是否为 SSE 请求。
- \`isFirstSSEChunk\`: 自定义判断首个 SSE chunk。

## 6. 配置页面性能和资源测速

\`\`\`javascript
const aegis = new Aegis({
  id: 'SDK-xxxxxx',
  hostUrl: {
    url: 'https://bk-aegis.tencent.com/collect',
  },
  plugin: {
    pagePerformance: {
      longtask: true,
      reportTimestamp: true,
    },
    assetSpeed: {
      urlHandler(url) {
        return url.split('?')[0];
      },
    },
  },
});
\`\`\`

- \`pagePerformance\`: 采集 DNS、TCP、SSL、TTFB、内容下载、DOM 解析、资源下载、首屏时间、FP 等指标。
- \`pagePerformance.longtask\`: 开启 Long Task 采集。
- \`pagePerformance.reportTimestamp\`: 为性能阶段附加起止时间戳，便于还原瀑布图。
- \`assetSpeed\`: 采集静态资源成功和失败日志。
- \`assetSpeed.urlHandler\`: 上报前处理资源 URL。

首屏计算支持两个 DOM 标记：

\`\`\`html
<div AEGIS-FIRST-SCREEN-TIMING>关键首屏内容</div>
<div AEGIS-IGNORE-FIRST-SCREEN-TIMING>不参与首屏计算的区域</div>
\`\`\`

- \`AEGIS-FIRST-SCREEN-TIMING\`: 指定关键首屏元素。
- \`AEGIS-IGNORE-FIRST-SCREEN-TIMING\`: 忽略该元素及其子元素。

## 7. 开启会话和用户操作链路

\`\`\`javascript
const aegis = new Aegis({
  id: 'SDK-xxxxxx',
  hostUrl: {
    url: 'https://bk-aegis.tencent.com/collect',
  },
  plugin: {
    session: {
      actionTypes: ['click', 'submit'],
      customActionNameAttribute: 'data-aegis-action',
      sessionExpiration: 15 * 60 * 1000,
      onSessionRebuild(sessionId) {
        console.log('session rebuilt:', sessionId);
      },
    },
  },
});
\`\`\`

\`plugin.session\` 会采集三层数据：\`session\`、\`view\`、\`action\`。

- \`actionTypes\`: 采集哪些用户操作。默认采集 \`click\`；传 \`false\` 或空数组可关闭 action。
- \`customActionNameAttribute\`: 从 DOM 属性中读取操作名称。
- \`sessionExpiration\`: 会话过期时间，默认 15 分钟。
- \`sessionGenerator\`: 自定义 session 生成逻辑，可返回字符串，也可返回链路信息对象。
- \`onSessionRebuild\`: 会话重建后的回调。

示例：

\`\`\`html
<button data-aegis-action="checkout_submit">提交订单</button>
\`\`\`

## 8. 开启白屏检测

\`\`\`javascript
const aegis = new Aegis({
  id: 'SDK-xxxxxx',
  hostUrl: {
    url: 'https://bk-aegis.tencent.com/collect',
  },
  plugin: {
    blankScreen: {
      containers: ['body', 'html', '#app', '#root', '.page-skeleton'],
      ignoreContainers: ['.ignore-blank'],
      emptyElementsPercent: 70,
      sameElementsPercent: 70,
      debounceDuration: 1500,
      reDetectInterval: 1500,
      everySideSampleNumber: 9,
    },
  },
});
\`\`\`

白屏检测会在 DOM 变化、错误发生、页面隐藏或关闭等时机检查页面采样点。

\`plugin.blankScreen\` 配置项：

- \`containers\`: 被认为是空白容器的选择器，默认 \`['body', 'html', '#app', '#root']\`。如果有骨架屏，建议加入骨架屏选择器。
- \`ignoreContainers\`: 忽略的容器选择器，用于减少误报。
- \`detectStartPosition\`: 采样起点，默认 \`{ x: 0, y: 0 }\`。
- \`emptyElementsPercent\`: 空白点比例阈值，默认 \`70\`。
- \`sameElementsPercent\`: 相同元素比例阈值，默认 \`70\`。
- \`debounceDuration\`: DOM 变化后的防抖时间，默认 \`1500\` ms。
- \`everySideSampleNumber\`: 每条边采样数量，默认 \`9\`。越高越准，也越耗时。
- \`disableSameElementsCheck\`: 是否关闭相同元素检测，默认 \`false\`。
- \`ignoreElesWhenDomChange\`: DOM 变化时忽略的元素。
- \`reDetectInterval\`: 首次命中白屏后复检间隔，默认 \`1500\` ms。

## 9. 手动上报业务日志、事件和测速

### 普通日志

\`\`\`javascript
aegis.info('进入订单页', { orderId: 'O20260527001' });
\`\`\`

### 业务告警日志

\`\`\`javascript
aegis.report('库存不足', {
  skuId: 'sku-001',
});
\`\`\`

### 自定义错误

\`\`\`javascript
aegis.error('支付失败', {
  code: 'PAY_TIMEOUT',
});
\`\`\`

### 自定义事件

\`\`\`javascript
aegis.reportEvent({
  name: 'order.checkout',
  from: location.href,
  orderId: 'O20260527001',
});
\`\`\`

也可以只传事件名：

\`\`\`javascript
aegis.reportEvent('order.checkout');
\`\`\`

### 自定义测速

\`\`\`javascript
aegis.time('order.submit');

await submitOrder();

aegis.timeEnd('order.submit', {
  orderId: 'O20260527001',
});
\`\`\`

如果已有耗时，可以直接上报：

\`\`\`javascript
aegis.reportTime('order.submit', 320);

aegis.reportTime({
  name: 'order.submit',
  duration: 320,
  from: location.href,
});
\`\`\`

\`reportTime\` 的 \`duration\` 单位是 ms，要求在 \`0 - 60000\` 之间。

## 10. 控制采样、压缩、重试和慢日志

\`\`\`javascript
const aegis = new Aegis({
  id: 'SDK-xxxxxx',
  hostUrl: {
    url: 'https://bk-aegis.tencent.com/collect',
  },
  sample: {
    pv: 1,
    error: 1,
    api: 0.5,
    assetSpeed: 0.2,
    session: 0.1,
  },
  repeat: 60,
  delay: 1000,
  maxLength: 100 * 1024,
  maxBatchReportLength: 400,
  compress: true,
  enableRetry: true,
  maxRetryCount: 3,
  forceReportErrorLog: true,
  forceReportSlowLog: {
    slowFirstScreenThreshold: 1800,
    slowResourceThreshold: 3000,
    slowApiThreshold: 5000,
  },
});
\`\`\`

常用上报控制项：

- \`sample\`: 采样率。可以是 \`0 - 1\` 的数字，也可以按插件配置，例如 \`{ api: 0.5 }\`。
- \`repeat\`: 重复上报限制，默认每分钟同类日志最多 \`60\` 次。
- \`delay\`: 延迟合并上报时间，默认 \`1000\` ms。
- \`maxLength\`: 单条日志最大长度，默认 \`100 * 1024\`。
- \`maxBatchReportLength\`: 单批最大上报条数，默认 \`400\`。
- \`compress\`: 是否开启 gzip 压缩，默认 \`false\`。
- \`enableRetry\`: 请求失败后是否重试，默认 \`false\`。
- \`maxRetryCount\`: 最大重试次数，默认 \`3\`。
- \`forceReportErrorLog\`: 错误日志是否不受采样影响，默认 \`false\`。
- \`forceReportSlowLog\`: 是否开启慢日志标记。传 \`true\` 使用默认阈值，也可以传对象自定义阈值。
- \`addXTopicKey\`: 是否在请求头中加入 \`X-Topic-Key\`。
- \`onSendFail\`: 重试耗尽后的失败回调。

慢日志默认阈值：

- \`slowFirstScreenThreshold\`: 慢首屏，默认 \`1800\` ms。
- \`slowResourceThreshold\`: 慢静态资源，默认 \`3000\` ms。
- \`slowApiThreshold\`: 慢接口，默认 \`5000\` ms。

## 11. 控制上报时机和生命周期

默认 \`reportImmediately: true\`，日志产生后即可进入上报流程。若业务需要等登录态、用户信息或初始化数据准备好后再发，可以关闭立即上报：

\`\`\`javascript
const aegis = new Aegis({
  id: 'SDK-xxxxxx',
  reportImmediately: false,
  hostUrl: {
    url: 'https://bk-aegis.tencent.com/collect',
  },
});

aegis.setConfig({
  uid: 'user-001',
});

aegis.ready();
\`\`\`

销毁 SDK：

\`\`\`javascript
await aegis.destroy();
\`\`\`

如果需要强制清空实例对象：

\`\`\`javascript
await aegis.destroy(true);
\`\`\`

其他实用方法：

- \`clearPluginCache()\`: 清空插件缓存。
- \`clearThrottleCache()\`: 清空节流缓存并触发一次发送。
- \`sendLogsImmediately(logs, options)\`: 立即发送指定日志。

## 12. 使用钩子处理数据

钩子适合做统一脱敏、过滤、调试或接入自定义链路。

\`\`\`javascript
const aegis = new Aegis({
  id: 'SDK-xxxxxx',
  hostUrl: {
    url: 'https://bk-aegis.tencent.com/collect',
  },
  onBeforeSend(logs, aegis) {
    return logs.map(log => ({
      ...log,
      msg: String(log.msg).replace(/token=[^&s]+/g, 'token=***'),
    }));
  },
  onSendFail(logs, error, options) {
    console.warn('Aegis send failed:', error, options);
  },
});
\`\`\`

生命周期钩子：

- \`onNewAegis\`: 实例创建后触发。
- \`onConfigChange\`: \`setConfig\` 后触发。
- \`onBeforeDestroy\`: 销毁前触发。
- \`onDestroyed\`: 销毁后触发。
- \`onBeforeCollect\`: 日志采集前触发。
- \`onCollected\`: 日志采集后触发。
- \`onBeforeProcess\`: 日志处理前触发。
- \`onProcessed\`: 日志处理后触发。
- \`onBeforeSend\`: 上报前触发，可返回处理后的日志。
- \`onSended\`: 上报完成后触发。

## 13. 完整推荐配置

\`\`\`javascript
import Aegis from '@tencent/aegis-web-sdk-v2';

const aegis = new Aegis({
  id: 'SDK-xxxxxx',
  uid: window.USER_ID,
  version: '1.0.0',
  env: 'production',
  hostUrl: {
    url: 'https://bk-aegis.tencent.com/collect',
  },
  plugin: {
    pv: true,
    aid: true,
    error: true,
    device: true,
    close: true,
    pagePerformance: {
      reportTimestamp: true,
    },
    webVitals: true,
    spa: {
      onRouterChange() {
        return {
          routeName: document.title,
        };
      },
    },
    api: {
      apiDetail: false,
      reportWhenError: true,
      retCodeHandler(data) {
        try {
          const body = JSON.parse(data || '{}');
          return {
            code: body.code,
            isErr: body.code !== 0,
          };
        } catch (e) {
          return {
            code: 'unknown',
            isErr: false,
          };
        }
      },
      urlHandler(url) {
        return url.split('?')[0];
      },
      ignoreUrls: [//healthz/],
    },
    assetSpeed: {
      urlHandler(url) {
        return url.split('?')[0];
      },
    },
    session: {
      actionTypes: ['click'],
      customActionNameAttribute: 'data-aegis-action',
    },
    blankScreen: {
      containers: ['body', 'html', '#app', '#root'],
      ignoreContainers: ['.app-loading'],
    },
  },
  sample: 1,
  compress: true,
  enableRetry: true,
  maxRetryCount: 3,
  forceReportErrorLog: true,
  forceReportSlowLog: {
    slowFirstScreenThreshold: 1800,
    slowResourceThreshold: 3000,
    slowApiThreshold: 5000,
  },
  onBeforeSend(logs, aegis) {
    return logs;
  },
});

window.Aegis = aegis;
\`\`\`

## 14. 配置项速查

### 基础配置

- \`id\`: 必填，项目上报 ID。
- \`uid\`: 用户 ID。
- \`version\`: 应用版本。
- \`env\`: 环境，默认 \`production\`。
- \`hostUrl\`: 上报地址配置。字符串或对象均可，推荐对象写法。
- \`pageUrl\`: 手动指定页面 URL。
- \`urlHandler\`: 全局 URL 处理函数。
- \`extField\`: 额外扩展字段，会作为上报扩展信息发送。
- \`getNetworkType\`: Web 端自定义网络类型获取函数。
- \`getNetworkStatus\`: Web 端自定义网络状态获取函数。

### hostUrl 配置

- \`url\`: 主上报地址。
- \`whiteListUrl\`: 白名单和采样配置拉取地址。
- \`pvUrl\`: PV 上报地址。
- \`speedUrl\`: 接口和资源测速上报地址。
- \`performanceUrl\`: 页面性能上报地址。
- \`eventUrl\`: 自定义事件上报地址。
- \`webVitalsUrl\`: Web Vitals 上报地址。
- \`customTimeUrl\`: 自定义测速上报地址。
- \`pageUrl\`: 自定义页面 URL。

### plugin 配置

- \`pv\`: 页面访问上报，默认开启。
- \`aid\`: 访问 ID，默认开启。
- \`error\`: 错误采集，默认开启。
- \`device\`: 设备信息，默认开启。
- \`close\`: 页面关闭采集，默认开启。
- \`pagePerformance\`: 页面性能，默认开启。
- \`webVitals\`: Web Vitals，默认开启。
- \`custom\`: 自定义日志、事件、测速，默认开启。
- \`api\`: 接口测速，默认关闭。
- \`assetSpeed\`: 静态资源测速，默认关闭。
- \`spa\`: SPA 路由 PV，默认关闭。
- \`session\`: 会话和操作链路，默认关闭。
- \`blankScreen\`: 白屏检测，默认关闭。
- \`websocket\`: WebSocket 事件，默认关闭。
- \`fId\`: 浏览器指纹，默认关闭。
- \`ie\`: IE 补丁，默认关闭。

### 上报控制

- \`reportImmediately\`: 是否立即上报，默认 \`true\`。
- \`sendPvImmediately\`: 是否立即上报 PV。Web SDK 默认 \`true\`。
- \`whiteList\`: 是否启用白名单逻辑，默认 \`true\`。
- \`sample\`: 采样率，默认 \`1\`。
- \`repeat\`: 重复日志限制，默认 \`60\`。
- \`delay\`: 合并上报延迟，默认 \`1000\` ms。
- \`maxLength\`: 单条日志最大长度，默认 \`100 * 1024\`。
- \`maxBatchReportLength\`: 单批最大条数，默认 \`400\`。
- \`compress\`: 是否压缩，默认 \`false\`。
- \`enableRetry\`: 是否重试，默认 \`false\`。
- \`maxRetryCount\`: 最大重试次数，默认 \`3\`。
- \`forceReportErrorLog\`: 错误是否强制全量上报，默认 \`false\`。
- \`forceReportSlowLog\`: 是否标记慢首屏、慢资源、慢接口，默认 \`false\`。
- \`addXTopicKey\`: 是否添加 \`X-Topic-Key\` 请求头，默认 \`false\`。
`;
