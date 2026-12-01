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
import { isDeepStrictEqual } from 'node:util';
import { BKOP } from './config.mjs';

export function tokenFromMcp(result) {
  const token = result?.structuredContent?.cookies?.bk_token;
  if (result?.isError || typeof token !== 'string' || !token.trim()) throw new Error('MCP result missing structuredContent.cookies.bk_token');
  return token;
}
export function matchRecord(records, request) {
  const url = new URL(request.url());
  return records.find(r => r.method === request.method() && r.pathname === url.pathname && r.search === url.search && (!Object.hasOwn(r,'requestBody') || isDeepStrictEqual(r.requestBody,request.postDataJSON())));
}
export async function installMock(context, c) {
  const misses = [], hits = new Set();
  if (context.routeWebSocket) await context.routeWebSocket('**/*', socket => { misses.push('unsupported-websocket'); socket.close(); });
  await context.route('**/*', async route => {
    const req = route.request(), u = new URL(req.url());
    const api = c.apiPrefixes.some(p=>u.pathname.startsWith(p)) || ['xhr','fetch'].includes(req.resourceType());
    if (u.origin !== c.baseURL) { misses.push('external-request'); return route.abort(); }
    if (!api) return route.continue();
    let record;
    try { record = matchRecord(c.records,req); } catch { /* malformed request is unmatched */ }
    if (!record) { misses.push(`${req.method()} ${u.pathname}`); return route.abort(); }
    hits.add(record);
    if (record.delayMs) await new Promise(resolve=>setTimeout(resolve,Math.min(record.delayMs,30000)));
    await route.fulfill({status:record.status,contentType:'application/json',headers:record.headers,body:typeof record.body === 'string' ? record.body : JSON.stringify(record.body)});
  });
  return () => {
    if (misses.length || c.records.some(r=>r.required && !hits.has(r))) throw new Error('Mock coverage failed: unmatched request or required response unused');
  };
}
export async function authenticate(context, token, c) {
  await context.addCookies([{name:'bk_token',value:token,url:BKOP,httpOnly:true,secure:true,sameSite:'Lax'}]);
  const response = await context.request.get(new URL(c.auth?.verifyPath || '/api/v1/meta/mine/',BKOP).href,{maxRedirects:0});
  let body; try { body = await response.json(); } catch { /* HTML login is not authenticated */ }
  if (response.status() !== 200 || body?.result !== true || !body.data || typeof body.data !== 'object' || !Object.keys(body.data).length) throw new Error('BKOP authentication verification failed');
}
export async function executeCase(page,c,item,expect) {
  // A complete online TAPD URL is retained, including hash/query. Cases cannot silently replace it.
  const entry = c.mode === 'online' ? c.targetURL : new URL(item.entry || '/',c.baseURL).href;
  if (new URL(entry).origin !== c.baseURL) throw new Error('case entry left target origin');
  for (const s of item.steps) {
    const l = s.selector ? page.locator(s.selector) : null;
    switch(s.action) {
      case 'waitLoad': await page.waitForLoadState('load'); break;
      case 'goto': await page.goto(entry,{waitUntil:'domcontentloaded'}); break;
      case 'click': await l.click(); break;
      case 'fill': await l.fill(String(s.value)); break;
      case 'check': await l.check(); break;
      case 'uncheck': await l.uncheck(); break;
      case 'select': await l.selectOption(String(s.value)); break;
      case 'press': await l.press(String(s.value)); break;
      case 'hover': await l.hover(); break;
      case 'waitVisible': await expect(l).toBeVisible(); break;
      default: throw new Error('unsupported action');
    }
  }
  if (new URL(page.url()).origin !== c.baseURL || /\/(login|accounts)(\/|\?|$)/.test(page.url())) throw new Error('unexpected navigation/login');
  for (const a of item.assertions) {
    const l = a.selector ? page.locator(a.selector) : null;
    switch(a.check) {
      case 'visible': await expect(l).toBeVisible(); break;
      case 'hidden': await expect(l).toBeHidden(); break;
      case 'text': await expect(l).toHaveText(String(a.value)); break;
      case 'value': await expect(l).toHaveValue(String(a.value)); break;
      case 'count': await expect(l).toHaveCount(a.value); break;
      case 'checked': if(a.value) await expect(l).toBeChecked(); else await expect(l).not.toBeChecked(); break;
      case 'attribute': await expect(l).toHaveAttribute(a.name,String(a.value)); break;
      case 'url': await expect(page).toHaveURL(new URL(a.value,c.baseURL).href); break;
      default: throw new Error('unsupported assertion');
    }
  }
}
