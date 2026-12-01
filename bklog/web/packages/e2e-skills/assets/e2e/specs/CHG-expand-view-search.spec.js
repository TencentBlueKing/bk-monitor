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

test('retrieve expand-view KV search input and icon', async ({ page }) => {
  await page.goto('/#/retrieve', { waitUntil: 'domcontentloaded' });
  await expect(page).not.toHaveURL(/\/login|\/accounts\//);
  await expect(page.locator('body')).toBeVisible();

  const expandIcon = page.locator('.bklog-expand-icon').first();
  await expect(expandIcon).toBeVisible({ timeout: 45000 });
  await expandIcon.click();

  const expandView = page.locator('.expand-view-wrapper').first();
  await expect(expandView).toBeVisible({ timeout: 15000 });
  await expect(expandView.locator('.search-input')).toBeVisible();
  await expect(expandView.locator('.search-input .right-icon')).toBeVisible();
});
