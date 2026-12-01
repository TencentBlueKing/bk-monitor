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
import fs from 'node:fs/promises';
import { test, expect } from '@playwright/test';
import { loadConfig } from './config.mjs';
import { authenticate, executeCase, installMock, tokenFromMcp } from './runtime.mjs';
const config = await loadConfig(process.env.BKLOG_E2E_CONFIG);
for (const item of config.caseData) {
  test(`${item.id} ${item.title}`, async ({ browser }) => {
    const context = await browser.newContext({serviceWorkers:'block',baseURL:config.baseURL});
    let verify = () => {};
    try {
      if(config.mode === 'mock') {
        verify = await installMock(context,config);
      } else {
        const file = process.env.BKLOG_E2E_MCP_FILE;
        if(!file) throw new Error('BKLOG_E2E_MCP_FILE must point to private MCP JSON');
        const stat = await fs.stat(file);
        if(process.platform !== 'win32' && stat.mode & 0o077) throw new Error('MCP JSON must have mode 0600');
        const token = tokenFromMcp(JSON.parse(await fs.readFile(file,'utf8')));
        await authenticate(context,token,config);
        // Do not send authenticated browser requests to arbitrary origins.
        await context.route('**/*',route => new URL(route.request().url()).origin === config.baseURL ? route.continue() : route.abort());
      }
      const page = await context.newPage();
      await executeCase(page,config,item,expect);
      verify();
    } finally { await context.close(); }
  });
}
