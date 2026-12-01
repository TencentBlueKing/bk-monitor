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

import { buildHashUrl, clickSafeTexts, seedQuery } from '../capture-shared.mjs';

async function waitRetrieveReady(page) {
  const selectors = [
    '.v3-bklog-root',
    '.search-bar-row',
    '.v3-bklog-toolbar',
    '.bklog-v3-root',
    '.retrieve-v3',
    '[class*="retrieve"]',
    '#app',
  ];
  for (const selector of selectors) {
    try {
      await page.waitForSelector(selector, { timeout: 8000, state: 'attached' });
      break;
    } catch {
      // next
    }
  }
  await Promise.race([
    page.waitForResponse(
      (response) =>
        /\/(?:search\/index_set|api\/v1|favorite|clustering_config|bizs)\//.test(response.url()) &&
        ['xhr', 'fetch'].includes(response.request().resourceType()),
      { timeout: 20000 },
    ),
    page.waitForTimeout(8000),
  ]).catch(() => null);
}

function withTab(origin, seed, tab) {
  const route = seed.indexSetId ? `/retrieve/${seed.indexSetId}` : '/retrieve';
  return buildHashUrl(origin, route, { ...seedQuery(seed), tab });
}

/**
 * Retrieval explorer: tab deep-links + safe UI clicks for terms/topk/context/history.
 */
export async function exploreRetrieval(page, { origin, seed, settleMs = 2500, visited } = {}) {
  const log = visited || [];
  const settle = Math.min(settleMs, 2500);

  for (const tab of ['origin', 'clustering', 'graph_analysis', 'grep']) {
    try {
      await page.goto(withTab(origin, seed, tab), { waitUntil: 'domcontentloaded', timeout: 60000 });
      await waitRetrieveReady(page);
      await page.waitForTimeout(Math.min(settleMs, 4000));
      log.push(`retrieval:tab:${tab}`);
    } catch (error) {
      log.push(`retrieval:tab:${tab}:skip:${error?.message || 'error'}`);
    }
  }

  await clickSafeTexts(page, ['原始日志', 'Original Log'], { settleMs: settle, visited: log });
  await clickSafeTexts(page, ['日志聚类', 'Log Clustering'], { settleMs: settle, visited: log });
  await clickSafeTexts(page, ['图表分析', 'Chart Analysis'], { settleMs: settle, visited: log });
  await clickSafeTexts(page, ['Grep模式', 'Grep'], { settleMs: settle, visited: log });

  await clickSafeTexts(page, ['收藏', 'Favorite'], { settleMs: settle, visited: log });
  await clickSafeTexts(page, ['字段', 'Fields', '字段过滤'], { settleMs: settle, visited: log });
  await clickSafeTexts(page, ['历史', 'History', '检索历史'], { settleMs: settle, visited: log });

  const fieldItem = page
    .locator('.field-item, .field-list-item, .bklog-field-item, [class*="field-filter"] .item')
    .first();
  if (await fieldItem.count().catch(() => 0)) {
    try {
      await fieldItem.click({ timeout: 2000 });
      log.push('retrieval:field-item');
      await page.waitForTimeout(settle);
      await clickSafeTexts(page, ['TopK', 'TOPK', '统计分析', 'Stats', 'Terms'], {
        settleMs: settle,
        visited: log,
      });
    } catch {
      log.push('retrieval:field-item:skip');
    }
  }

  const logRow = page.locator('.origin-log-list .list-item, .log-row, .bklog-result-row, tr.is-row').first();
  if (await logRow.count().catch(() => 0)) {
    try {
      await logRow.click({ timeout: 2000 });
      log.push('retrieval:log-row');
      await page.waitForTimeout(Math.min(settle, 2000));
      await clickSafeTexts(page, ['上下文', 'Context', '实时日志', 'Real-time'], {
        settleMs: settle,
        visited: log,
      });
    } catch {
      log.push('retrieval:log-row:skip');
    }
  }

  await clickSafeTexts(page, ['原始日志', 'Original Log'], { settleMs: settle, visited: log });
  return log;
}

export { waitRetrieveReady };
