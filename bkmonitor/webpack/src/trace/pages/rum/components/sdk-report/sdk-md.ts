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
const RUM_WEB_VERSION = '0.1.6';

export const OT_MD = `# 蓝鲸 RUM Web SDK 接入指引

第一次接入，完成第 1、2 节即可在平台找到一条自己发送的事件。第 3～9 节说明如何观察页面、接口、用户操作和异常，第 10 节提供可直接改用的生产配置。已有数据但和预期不符，可直接看最后的排障表。

## 1. 安装并初始化

在浏览器客户端入口、业务请求发出前创建一个实例。微前端由主应用初始化，子应用复用实例。SSR 应用在客户端初始化。npm 和 CDN 任选一种。

| 配置 | 实际要填的值 |
| --- | --- |
| \`application.name\` | 侧栏顶部的应用名（\`app_name\`），与平台登记的名字一致。应用别名仅用于展示。 |
| \`transport.endpoint\` | 向当前环境的 RUM 管理员获取浏览器可访问的 Collector 根地址，可包含网关前缀。SDK 会追加 \`/v1/rum\`，填写时去掉这个后缀。 |
| \`transport.token\` | 复制侧栏的 TOKEN，只填值。SDK 会添加 \`Authorization: Bearer\`。浏览器中的值对访问者可见，请使用应用专用的上报凭证。 |

### npm 接入

\`\`\`bash
npm install --save-exact @blueking/rum-web@${RUM_WEB_VERSION}
\`\`\`

\`\`\`javascript
// rum.js，在客户端主入口导入一次
import { BkRumWeb } from '@blueking/rum-web';

export const rum = new BkRumWeb({
  application: {
    name: 'YOUR_APP_NAME',
    environment: 'staging',
    version: '1.0.0',
  },
  transport: {
    endpoint: 'https://collector.example.com',
    token: 'YOUR_RUM_WRITE_TOKEN',
  },
});
\`\`\`

将 \`environment\` 换成实际环境，将 \`version\` 换成业务应用的发布版本。后续业务模块从这个文件导入 \`rum\`。

### CDN 接入

在普通 HTML 页面的业务脚本之前加载固定版本的脚本，再通过全局构造函数创建实例。

\`\`\`html
<script src="https://staticfile.qq.com/bkmagicbox/bk-rum/${RUM_WEB_VERSION}/bk-rum-web.global.js"></script>
<script>
  const rum = new window.BkRumWeb({
    application: { name: 'YOUR_APP_NAME', environment: 'staging', version: '1.0.0' },
    transport: {
      endpoint: 'https://collector.example.com',
      token: 'YOUR_RUM_WRITE_TOKEN',
    },
  });
</script>
\`\`\`

## 2. 从浏览器到平台验证第一条数据

在测试环境打开前台页面，先在开发者工具 Network 中按 \`v1/rum\` 过滤，再临时把下面的代码加到实例初始化之后并刷新。构造函数默认异步启动，手动事件没有启动前队列。

\`\`\`javascript
async function verifyRum() {
  await rum.start();
  rum.reportCustomEvent({ name: 'integration_check' });
  await rum.flush();
}
verifyRum();
\`\`\`

1. **检查发送。** 找到 \`POST <上报根地址>/v1/rum\`，确认返回 2xx。展开请求体的 \`resourceSpans\`，在 Resource 属性中核对 \`service.name\`，在 Spans 中找到 \`custom.integration_check\`，记下它的 \`view.id\`。
2. **检查入库。** 进入「数据探索 → RUM 检索」，选择当前应用和刚才的时间范围。在「Span (OT)」的 Custom 类型里找到同名事件，用 \`view.id\` 核对是否来自这次页面访问。\`flush()\` 完成只表示 SDK 已尝试导出，平台检索结果才能确认入库。
3. **移除验证代码。** 保留实例初始化。再切换一次路由并触发一次业务请求，分别在 View 和 Resource 中查看自动采集的数据。

## 3. 默认采什么，数据在哪里看

SDK 通过同一条 OTLP/HTTP JSON 通道发送 Span。一条会话可以包含多个页面，\`session.id\` 贯穿会话，\`view.id\` 标识一次页面访问。在原始数据中看 \`span_type\` 区分类别。

| 能力 | 默认状态 | 可以回答的问题 |
| --- | --- | --- |
| 会话、页面（View） | 开启 | 用户访问过哪些页面？哪次路由切换慢？页面和后续事件可用 \`view.id\` 关联。 |
| 接口、静态资源（Resource） | 开启 | 哪条 Fetch/XHR 请求慢？哪张图片加载久？通过 \`resource.type\` 区分接口与静态资源。 |
| 用户操作（Action） | 开启 | 用户点击了哪个控件？哪些资源、异常或长任务出现在这次操作中？ |
| 浏览器异常、白屏 | 开启 | 是否发生 JS 错误、未处理的 Promise 拒绝、资源加载错误或白屏？已捕获的业务异常见第 7 节。 |
| Web Vitals、设备上下文 | 开启 | 用户看到内容和完成交互用了多久？可按可用的浏览器和设备信息分析，指标取决于浏览器能力。 |
| 长任务、WebSocket、CSP 违规 | 按需开启 | \`tracking.longTask\` 观察主线程卡顿，\`tracking.websocket\` 观察连接生命周期，\`tracking.cspViolation\` 观察浏览器的安全策略违规。 |
| 控制台错误 | 按需开启 | \`tracking.error.captureConsole\` 可采集 \`console.error\`。普通控制台日志不会因此上报。 |

SDK 不读取 HTTP 请求体、响应体或 WebSocket 消息正文。需要按业务结果统计时，在业务代码已知道结果的位置记录事件。

## 4. 会话、用户与 SPA 路由

**登录后再绑定用户。** 用户标识可以晚于 SDK 初始化。传入允许用于监控的 ID，SDK 不会自动哈希。更新影响后续事件，登录和退出都不会主动切换会话。

\`\`\`javascript
// 登录成功后调用，传入业务侧允许上报的字符串标识
function onLogin(monitoringUserId) {
  rum.setUser({ id: monitoringUserId });
}
function onLogout() {
  rum.setUser({ id: undefined });
}
\`\`\`

会话连续 15 分钟没有有效用户活动，或达到 4 小时上限时过期，后台轮询不会续期。在同源且存储、Web Locks 可用时，标签页可以共享有效会话。降级到内存时，刷新后可能产生新会话。

**按页面边界选择一种接法。**

| 你的页面怎样切换 | 接入方式 |
| --- | --- |
| 普通 History 或 hash SPA | 保持默认值。逻辑路径变化时建立新 View，只改查询参数或页内锚点通常不会新建。多页应用要忽略同文档导航可设 \`tracking.view.routeMode: 'document'\`。 |
| Vue Router 4/5 或 3 | 将现有 router 交给适配器，按成功导航与路由定义建立 View，见下方示例。Router 3 使用 \`@blueking/rum-web/vue-router3\` 的 \`vueRouter3Source\`。 |
| React Router 或 Angular Router | React Data Router 用 \`/react-router\` 的 \`reactRouterSource(router)\`。声明式 React Router 用包根的 \`createViewSource()\` 配合 \`ReactRouterView\`。Angular 用 \`/angular-router\` 的 \`angularRouterSource(router)\`。子入口均以 \`@blueking/rum-web\` 开头。 |
| 向导步骤、标签面板等业务页面不改变 URL | 仅在这些切换确实代表新页面时设 \`tracking.view.tracking: 'manual'\`。在首屏和每次确认切换后调用 \`rum.startView({ name: '订单详情', urlTemplate: '/orders/:id' })\`。手动事件放在首个 View 建立之后。 |

例如 Vue Router 4/5 的 \`/orders/42\` 和 \`/orders/43\` 应记录两次访问，但都可按路由定义 \`/orders/:id\` 汇总。把下面的 \`view\` 合并进原实例的 \`tracking\`。使用框架路由源后，保留原有路由初始化，不要再指定 \`tracking: 'auto'\` 或从路由钩子重复调用 \`startView()\`。

\`\`\`javascript
import { vueRouterSource } from '@blueking/rum-web/vue-router';
import router from './router';

const view = { source: vueRouterSource(router) };
\`\`\`

## 5. 接口、静态资源与后端 Trace

Fetch/XHR 自动生成 Resource。\`http.response.status_code\` 可区分 HTTP 状态，HTTP 4xx/5xx 会标为错误。网络失败和超时也可产生错误，主动取消有单独的 \`abort\` 结果。HTTP 200 里返回的业务错误码，需要业务侧判断。

下面示例可作为原实例的 \`tracking\` 配置。健康检查无需出现在接口列表，长轮询仍然可查，但不应该让页面一直处于加载中。\`beforeSend\` 是同步钩子，返回 \`false\` 会丢弃该次请求的遥测，不会取消真实请求。

\`\`\`typescript
import type { BkRumWebTrackingConfig } from '@blueking/rum-web';

const tracking: BkRumWebTrackingConfig = {
  request: {
    excludedUrls: [url => new URL(url).pathname === '/healthz'],
    allowedTracingUrls: ['https://api.example.com/orders'],
    beforeSend(event) {
      if (event.resource.outcome.type === 'abort') return false;
      event.attributes['biz.request_outcome'] = event.resource.outcome.type;
    },
  },
  view: {
    excludedActivityUrls: [url => new URL(url).pathname === '/notifications/poll'],
  },
};
\`\`\`

- **关联后端。** 默认采集耗时不会主动注入链路头。把示例地址换成自己负责且已接入 APM 的 API，匹配来源和路径范围的请求才允许注入 W3C \`traceparent\`。已有受支持的合法链路头会保留。跨域时，业务 API 还需允许 \`traceparent\` 请求头。
- **看资源瀑布。** \`tracking.resource\` 和 \`tracking.request\` 独立控制静态资源与接口。要查看跨域资源的 DNS、连接、下载等详细阶段，需要资源服务器通过 \`Timing-Allow-Origin\` 向页面开放计时数据。没有阶段明细时先检查此响应头和浏览器是否提供 Resource Timing。

## 6. 页面性能、长任务与白屏

| 要观察的问题 | 用什么看 | 如何解读 |
| --- | --- | --- |
| 首屏何时开始或完成主要内容绘制 | TTFB、FCP、LCP | 它们描述文档导航，普通 SPA 切页不会重新产生一套首屏指标。 |
| 这次切页何时可用 | \`view.loading_time\` | 默认根据页面活动稳定情况估算。若业务能准确判断主体可用，可在真实就绪回调里调用 \`rum.setViewLoadingTime()\`。 |
| 用户有没有看到布局跳动、点了多久才有反馈 | CLS、INP | 按 View 观测。INP 需要真实交互和支持的浏览器，没有值时先核对这两个条件。 |
| 业务内容何时就绪 | \`rum.addTiming('content_ready')\` | 在内容渲染就绪时调用，记录从当前 View 起点到此刻的毫秒数。可在 \`view.custom_timings.content_ready\` 查看。 |

**卡顿排查。** 需要脚本归因时，可在 \`tracking\` 中设置 \`longTask: { threshold: 80, maxScripts: 5 }\`，观察 80 ms 以上的长任务。SDK 优先用 Long Animation Frames，必要时退回 Long Tasks。浏览器都不支持时不会产生该类事件。

**白屏排查。** 检测根节点选主要业务内容区。如果选了包含常驻导航栏的整页容器，正文为空时仍可能被判有内容。把业务骨架屏列入等待元素，在正常空状态里提供可见内容。下例替换为应用真实的选择器后，作为 \`tracking.blankScreen\` 的值。

\`\`\`javascript
const blankScreen = {
  rootSelector: '#order-content',
  ignoreSelectors: ['.order-skeleton'],
  checkDelay: 1000,
  confirmationDelay: 200,
  threshold: 0.8,
};
\`\`\`

页面活动稳定后，连续两次采样的空白比例达到阈值，才会生成 \`blank_screen.detected\`（Error）。观察到内容恢复时生成 \`blank_screen.recovered\`（Custom）。加载中、无法判断和 SDK 本身未执行，都不能据此断言页面发生了白屏。

## 7. 用户操作、业务耗时与异常

**给关键按钮一个稳定名称。** 点击默认可以从安全的可访问名称或 DOM 文本取名。优先为关键控件添加固定标签。若只允许显式命名，可设 \`tracking.action.nameCollection: 'explicit'\`，没有标签时回退到元素名。不要在名称中拼用户名、订单号或表单值。

\`\`\`html
<button data-bk-action-name="submit_order">提交订单</button>
\`\`\`

**记录一次业务结果。** 自动点击可关联当时的请求和错误。\`rum.reportAction({ name: 'confirm_payment' })\` 适合补充有业务含义的瞬时动作，它不会等待后续请求。已有自动点击的按钮仅需命名时，使用上面的 HTML 即可。

业务步骤的独立耗时可自己计时。下面的函数接收应用已有的导出操作，成功时记录毫秒数，失败时保留原有错误处理流程。在平台的 Custom 中查 \`custom.export_finished\`，耗时在 \`biz.duration_ms\` 属性里。

\`\`\`javascript
async function measureExport(exportFile) {
  const start = performance.now();
  const result = await exportFile();
  rum.reportCustomEvent({
    name: 'export_finished',
    attributes: { 'biz.duration_ms': Math.round(performance.now() - start) },
  });
  return result;
}
\`\`\`

**将已处理的异常放进 Error。** 在已有的 catch、Vue 异常处理器或 React Error Boundary 里调用 \`reportError\`。例如下面的处理函数可把失败归到导出场景，平台中查看 \`error.source=custom\` 及 \`exception\` 事件的消息和可用堆栈。

\`\`\`javascript
function reportExportFailure(error) {
  rum.reportError(error, {
    attributes: { 'biz.scene': 'file_export' },
    fingerprint: 'export_failed',
  });
}
\`\`\`

\`reportCustomEvent({ name, error })\` 仍归为 Custom。同一故障选一个上报入口，以免既手动报告又被未处理异常监听器重复记录。自动错误、手动错误和启用的 \`console.error\` 共用每实例每分钟的错误额度，默认 100 条，可用 \`tracking.error.maxPerMinute\` 调整。超出部分以 \`custom.error_suppressed\` 汇总。

## 8. 会话采样、批量发送与生命周期

- **控制流量。** \`session.sampleRate\` 取 0～1，默认 1。\`0.1\` 表示约选取 10% 的会话，同一会话的页面、接口、异常和手动事件共用采样决定。联调先设为 1，上线前依据访问量和接收端容量选择比例。
- **控制批量发送。** \`transport.processor\` 默认 \`'batch'\`。可通过 \`transport.batch.scheduledDelayMillis\` 调整批量发送间隔，通过 \`maxQueueSize\` 和 \`maxExportBatchSize\` 调整队列与单批上限。仅在本地排障需要逐条观察时用 \`'simple'\`。
- **理解丢数边界。** \`transport.timeoutMillis\` 限制一次导出及其重试的总时间。429、502、503、504 和部分网络错误会有限重试。队列满时可能丢数，页面关闭时尽力发送，无离线持久队列。不要依靠它记账或确认交易成功。

| 什么时候调用 | API 与行为 |
| --- | --- |
| 自己控制启动时刻，或注册扩展 | 构造时设 \`autoStart: false\`，需要时先 \`rum.use(plugin)\` 或 \`rum.useInstrumentation(instrumentation)\`，然后 \`await rum.start()\`。避免再注册一套采集相同 Fetch/XHR 的 instrumentation。 |
| 联调，或重要跳转前尝试发送 | \`await rum.flush()\` 刷新已采集的数据。正常页面由 SDK 批量发送，无需给每个点击加 flush。 |
| 用户改变授权 | 用 \`await rum.setTrackingConsent('granted')\` 或 \`'not-granted'\` 更改状态。撤销后停止记录新事件，此前采集的数据仍可能发送。 |
| 应用完全卸载 | \`await rum.shutdown()\` 移除监听并关闭实例。关闭后的实例不能重新启动，普通 SPA 切页无需调用。 |

## 9. 用户授权、URL 脱敏与发送前过滤

如果必须等用户同意才采集，初始化时设 \`privacy.trackingConsent: 'not-granted'\`，在同意回调里授权。若要求同意前连设备信息也不能读取，请等到同意后再创建实例。

| 要处理的数据 | 配置位置 | 容易忽略的地方 |
| --- | --- | --- |
| URL 中的敏感值 | \`privacy.redactUrl\` | 默认去掉用户名、密码、查询串和片段，保留路径。自定义函数会替换默认实现，需保留这些清洗步骤。 |
| 路由或接口的聚合维度 | \`tracking.view.getUrlTemplate\`、\`tracking.request.getUrlTemplate\` | 路径模板决定如何归组。原始 URL、页面名称和模板都应检查，尤其是将凭据放在路径里的分享页。 |
| 业务属性和异常文本 | \`privacy.redactAttributes\` | 可清洗 Span、Event、Link 的属性和错误状态消息。函数可能被多次调用，应对同一输入产生稳定结果。不要把原始错误对象、输入框内容或响应体塞进属性。 |
| 不希望导出的整条记录 | \`tracking.beforeSend\` | 同步返回 \`false\` 丢弃该 Span。如果只想处理接口结果，用第 5 节的请求级钩子。 |

例如仅屏蔽内部自检事件，不影响其余业务事件。在原实例的 \`tracking\` 中配置此钩子。

\`\`\`typescript
import type { BkRumWebTrackingConfig } from '@blueking/rum-web';

const filterSelfCheck: BkRumWebTrackingConfig = {
  beforeSend(event) {
    if (event.name === 'custom.internal_self_check') return false;
  },
};
\`\`\`

## 10. 一份可改用的生产配置

下面是一套 **History 路由订单应用** 的完整入口示例。它把分享页凭据和订单 ID 从 URL 与分组路径中移除，只向订单 API 传播链路头，保留轮询请求的耗时供排查。首次联调保留全量采样。上线前换成真实应用参数，核对所有敏感路由、字段和选择器，再按容量调整采样。这份配置用于替换第 1 节的初始化。

\`\`\`javascript
import { BkRumWeb } from '@blueking/rum-web';

function pageTemplate(rawUrl) {
  const path = new URL(rawUrl, location.href).pathname;
  if (path.startsWith('/share/')) return '/share/:token';
  if (path.startsWith('/orders/')) return '/orders/:id';
  // 其他路径交给 SDK 的默认分组规则。
  return undefined;
}

export const rum = new BkRumWeb({
  application: {
    name: 'YOUR_APP_NAME',
    environment: 'production',
    version: '1.0.0',
  },
  transport: {
    endpoint: 'https://collector.example.com',
    token: 'YOUR_RUM_WRITE_TOKEN',
    processor: 'batch',
  },
  session: { sampleRate: 1 },
  tracking: {
    view: {
      routeMode: 'history',
      getUrlTemplate: pageTemplate,
      excludedActivityUrls: [url => new URL(url).pathname === '/notifications/poll'],
    },
    request: {
      getUrlTemplate: pageTemplate,
      allowedTracingUrls: ['https://api.example.com/orders'],
    },
    action: { nameCollection: 'explicit' },
    blankScreen: { rootSelector: '#order-content', ignoreSelectors: ['.order-skeleton'] },
  },
  privacy: {
    redactUrl(rawUrl) {
      if (!rawUrl) return '';
      try {
        const url = new URL(rawUrl, location.href);
        if (url.protocol !== 'https:' && url.protocol !== 'http:') return '';
        return url.origin + (pageTemplate(url.href) ?? url.pathname);
      } catch {
        return '';
      }
    },
    redactAttributes(attributes) {
      const clean = { ...attributes };
      delete clean['biz.email'];
      return clean;
    },
  },
});
\`\`\`

\`redactAttributes\` 在这里仅演示移除一个已知的业务字段。如果异常消息、堆栈或点击标签可能包含个人信息，还需针对实际内容配置规则。先在测试环境查看一条真实形状的请求体，再扩大采样。

## 11. 配置速查与常见故障

| 常用配置 | 0.1.6 默认值与调整时机 |
| --- | --- |
| \`application.name\`、\`transport.endpoint\` | 两项必填。\`application.environment\` 默认 \`production\`，\`application.version\` 由业务发布流程提供。 |
| \`context.user.id\`、\`context.attributes\` | 默认不提供业务用户和自定义属性。可通过 \`page\`、\`error\`、\`custom\` 函数给相应事件添加稳定维度，例如发布渠道。只给当前页面添加属性可用 \`rum.setViewContextProperty('biz.page_kind', 'order_detail')\`。 |
| \`session.sampleRate\`、\`tracking.view.routeMode\` | 采样率默认 \`1\`，路由识别默认 \`'auto'\`。前者决定哪些会话可导出，后者影响自动 View 的划分。 |
| \`tracking.request.allowedTracingUrls\` | 默认不主动传播链路头。用可信任的 API 来源和路径限定范围，独立于接口采集开关。 |
| \`tracking.blankScreen\`、\`tracking.longTask\` | 白屏默认检测 \`body\`，按业务实际内容区调整。长任务默认关闭，开启后默认阈值 50 ms。 |
| \`transport.batch\` | 默认内存队列 2048 条，单批最多 512 条，调度间隔 5000 ms。批满或主动 flush 可以提早发送。 |
| \`privacy.trackingConsent\`、\`privacy.redactAttributes\` | 授权状态默认 \`'granted'\`，业务属性默认原样保留。有授权或脱敏要求时显式配置。 |
| \`enabled\`、\`autoStart\`、\`debug\` | 依次默认为 \`true\`、\`true\`、\`false\`。临时打开 \`debug\` 可观察 SDK 诊断信息，注意控制台可见的数据。 |
| \`extensions.plugins\`、\`extensions.instrumentations\` | 默认无业务扩展。分别注册自定义 RUM 插件、标准 OpenTelemetry instrumentation。 |

| 现象 | 排查顺序 |
| --- | --- |
| Network 中没有 POST | 确认前台页面执行了初始化，\`enabled\` 已开启、授权已授予且会话采样率为 1。按第 2 节发送事件并 flush。手动 View 模式要先建立页面。 |
| Collector 只有失败的 OPTIONS | 在接收端允许页面的 Origin、POST，以及 \`Content-Type\`、\`Authorization\` 请求头。只对白名单业务 API 传播的 \`traceparent\` 要在对应 API 的跨域配置里放行。 |
| 请求返回 401、403 或 404 | 前两种先查应用和环境是否匹配 Token，确认没有手工重复拼接 Bearer。404 先查网关前缀和是否写成 \`/v1/rum/v1/rum\`。 |
| POST 返回 2xx，平台查不到 | 先核对请求体内的 \`service.name\` 和事件名，再核对平台所选应用、时间范围及 Span 类型。仍查不到时向管理员提供操作时间与 \`view.id\`，不要附带 Token。 |
| 页面或请求被记录两次 | 核对 npm 与 CDN 是否同时初始化、子应用是否重复创建实例、框架路由源是否与手动 \`startView()\` 混用。 |
| 有接口耗时却没有后端 Trace，或瀑布缺少阶段明细 | 前者看业务 API 白名单、链路头和后端 APM，后者看浏览器计时能力与资源服务器的 \`Timing-Allow-Origin\`。 |
| 看到 Custom 却找不到 Error | 检查业务是否只调用了 \`reportCustomEvent\`。需要 Error 类型时，在负责处理异常的位置调用 \`reportError\`。 |

更多参数与框架示例随 npm 包发布。打开 \`skills/bk-rum-web/SKILL.md\` 可按主题找到同版本的配置、路由、隐私、字段字典和排障说明。`;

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
