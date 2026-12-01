/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 * License for 蓝鲸智云PaaS平台 (BlueKing PaaS):
 * ---------------------------------------------------
 * Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
 * documentation files (the "Software"), to deal in the Software without restriction, including without limitation
 * the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and
 * to permit persons to whom the Software is furnished to do so, subject to the following conditions:
 * The above copyright notice and this permission notice shall be included in all copies or substantial portions of
 * the Software.
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO
 * THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF
 * CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS
 * IN THE SOFTWARE.
 */

import { buildHashUrl, clickFirstSafe, clickSafeTexts, seedQuery } from '../capture-shared.mjs';

const OTHER_ROUTES = [
  { id: 'client-logs', path: '/client-log-search' },
  { id: 'template-manage', path: '/template-manage' },
  { id: 'external-auth', path: '/external-auth' },
  { id: 'data-id', path: '/data_id' },
];

async function settle(page, settleMs) {
  await page.waitForLoadState('domcontentloaded').catch(() => {});
  await Promise.race([
    page.waitForResponse(
      (response) =>
        ['xhr', 'fetch'].includes(response.request().resourceType()) &&
        /\/(?:api|search|share|bizs|databus|alert|report)\//.test(response.url()),
      { timeout: 10000 },
    ),
    page.waitForTimeout(Math.min(settleMs, 3500)),
  ]).catch(() => null);
}

/**
 * Other-domain explorer: client-logs / templates / auth / data_id + remaining static routes.
 */
export async function exploreOther(page, { origin, seed, settleMs = 2500, visited, routes } = {}) {
  const log = visited || [];
  const wait = Math.min(settleMs, 2500);

  const extras = (routes || [])
    .filter((r) => !r.unresolved)
    .filter((r) => !String(r.resolvedPath || '').startsWith('/retrieve'))
    .filter((r) => !String(r.resolvedPath || '').startsWith('/manage'))
    .filter((r) => !OTHER_ROUTES.some((o) => o.path === r.resolvedPath))
    .slice(0, 12)
    .map((r) => ({ id: r.name || r.resolvedPath, path: r.resolvedPath }));

  const targets = [...OTHER_ROUTES, ...extras];

  for (const target of targets) {
    try {
      await page.goto(buildHashUrl(origin, target.path, seedQuery(seed)), {
        waitUntil: 'domcontentloaded',
        timeout: 60000,
      });
      await settle(page, settleMs);
      log.push(`other:route:${target.path}`);

      await clickSafeTexts(page, ['查询', '搜索', 'Search', '刷新', 'Refresh', '列表', 'List'], {
        settleMs: wait,
        visited: log,
      });
      await clickFirstSafe(page, ['tbody tr a', '.bk-table-body tr a', '.bk-sideslider-title', 'tbody tr'], {
        settleMs: wait,
        label: `other-row:${target.id}`,
        visited: log,
      });
    } catch (error) {
      log.push(`other:route:${target.path}:skip:${error?.message || 'error'}`);
    }
  }

  return log;
}

export { OTHER_ROUTES };
