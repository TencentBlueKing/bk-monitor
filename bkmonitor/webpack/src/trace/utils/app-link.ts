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
import { isAidevEmbed } from 'monitor-common/utils/global-feature-map';
import { getUrlHashValue } from 'monitor-common/utils/url';

type TargetApp = 'apm' | 'monitor' | 'trace';

/** 开发环境各应用的固定端口，与 webpack.config.js 一致 */
const DEV_APP_PORTS: Record<TargetApp, string> = {
  monitor: '7001',
  trace: '7002',
  apm: '7003',
};

/** 跳转时需要带上当前时间范围的页面，值是目标页面接收时间的参数名 */
const TIME_RANGE_KEYS: Record<string, [string, string]> = {
  '/apm/application': ['from', 'to'],
  '/apm/service': ['from', 'to'],
  '/trace/home': ['start_time', 'end_time'],
};

/** APM、Trace 脱离主站和微前端宿主独立运行 */
const isStandaloneApp = () =>
  !window.__POWERED_BY_BK_WEWEB__ && (window.source_app === 'apm' || window.source_app === 'trace');

/**
 * 按当前运行方式生成跳转地址。
 *
 * `hash` 一律按主监控站点的路由书写（`#/apm/...`、`#/trace/...`、`#/k8s-new/...`）。
 * 主站和微前端下只替换当前地址的 hash；APM、Trace 独立运行时，应用内路由没有 `/apm`、`/trace` 前缀，
 * 跨应用和主站独有的页面还要换到对应的部署路径。
 *
 * @param withTimeRange 独立运行或 AIDev 嵌入时是否带上当前页时间，复制链接时传 false
 */
export function getAppLink(hash: string, { withTimeRange = true } = {}): string {
  const url = new URL(location.href);
  const standalone = isStandaloneApp();
  const aidevEmbed = isAidevEmbed();
  const link = hash.replace(/^#/, '');
  const queryIndex = link.indexOf('?');
  let path = queryIndex < 0 ? link : link.slice(0, queryIndex);
  let query = queryIndex < 0 ? '' : link.slice(queryIndex + 1);

  if (standalone || aidevEmbed) {
    // 嵌入参数只对当前页面生效，打开的新页面需要完整框架和业务参数
    if (aidevEmbed) url.searchParams.delete('from');
    url.searchParams.delete('needMenu');
    url.searchParams.delete('parentOrigin');
    if (!url.searchParams.has('space_uid') && !url.searchParams.has('bizId') && window.cc_biz_id) {
      url.searchParams.set('bizId', String(window.cc_biz_id));
    }
    const timeRangeKeys = TIME_RANGE_KEYS[path];
    // APM 页面的时间参数是 from/to，Trace 检索页是 start_time/end_time
    const from = getUrlHashValue('from') || getUrlHashValue('start_time');
    const to = getUrlHashValue('to') || getUrlHashValue('end_time');
    if (withTimeRange && timeRangeKeys && from && to) {
      const params = new URLSearchParams(query);
      params.set(timeRangeKeys[0], from);
      params.set(timeRangeKeys[1], to);
      query = params.toString();
    }
  }

  if (standalone) {
    const targetApp = (path.match(/^\/(apm|trace)\//)?.[1] || 'monitor') as TargetApp;
    if (targetApp !== 'monitor') path = path.slice(targetApp.length + 1);
    if (targetApp !== window.source_app) {
      if (process.env.NODE_ENV === 'development') {
        url.port = DEV_APP_PORTS[targetApp];
        url.pathname = '/';
      } else {
        // 子应用部署在站点根目录下的 apm/、trace/
        const sitePath = (window.site_url || '/').replace(/\/$/, '');
        url.pathname = targetApp === 'monitor' ? `${sitePath}/` : `${sitePath}/${targetApp}/`;
      }
    }
  }

  url.hash = query ? `${path}?${query}` : path;
  return url.href;
}

/**
 * 给原本按相对地址打开的跳转使用：独立运行时改写为完整地址，主站和微前端原样返回，
 * 仍由浏览器按实际页面解析（只读分享页里子应用的 location 并不是实际页面地址）。
 */
export function resolveStandaloneLink(hash: string): string {
  return isStandaloneApp() ? getAppLink(hash) : hash;
}
