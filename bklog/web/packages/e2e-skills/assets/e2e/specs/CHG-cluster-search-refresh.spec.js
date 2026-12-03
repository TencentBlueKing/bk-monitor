/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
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

import { expect, test } from '@playwright/test';

const TARGET_URL =
  String(process.env.AAFE_E2E_BASE_URL ?? '') ||
  'http://127.0.0.1:8011/#/retrieve/10001?page_from=retrieve&type=indexset&spaceUid=bkcc__100001&bizId=100001&tab=clustering&clusterParams=%7B%22pattern_level%22%3A%2205%22,%22year_on_year_hour%22%3A0,%22show_new_pattern%22%3Afalse,%22group_by%22%3A%5B%22service_name%22%5D,%22size%22%3A10000,%22remark_config%22%3A%22all%22,%22owner_config%22%3A%22all%22,%22owners%22%3A%5B%5D%7D&search_mode=ui&keyword=&addition=%5B%5D&pid=%5B%22%23%22%5D';

const isClusterSearch = response => {
  const url = response.url();
  return url.includes('/pattern/') && url.includes('/search/') && response.request().method() === 'POST';
};

test('聚类页点击查询会重新拉取并渲染结果', async ({ page }) => {
  test.setTimeout(120000);
  const firstSearch = page.waitForResponse(isClusterSearch, { timeout: 60000 });
  await page.goto(TARGET_URL);
  await page.waitForLoadState('domcontentloaded');
  await expect(page.locator('.log-cluster-table-container-main')).toBeVisible({ timeout: 60000 });
  await firstSearch.catch(() => null);
  await expect(page.locator('.log-table-main')).toBeVisible({ timeout: 60000 });
  await expect(page.locator('.search-tool.search-btn')).toBeVisible();

  const refreshSearch = page.waitForResponse(isClusterSearch, { timeout: 60000 });
  await page.locator('.search-tool.search-btn .bk-button').click();
  const refreshResponse = await refreshSearch;
  expect(refreshResponse.ok(), 'clusterSearch refresh should succeed').toBeTruthy();

  const payload = await refreshResponse.json().catch(() => null);
  const list = Array.isArray(payload) ? payload : payload?.data;
  await expect(page.locator('.log-table-main')).toBeVisible({ timeout: 60000 });
  if (Array.isArray(list) && list.length > 0) {
    await expect(page.getByText('搜索结果为空')).toHaveCount(0);
  }
});
