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
import path from 'node:path';
import { parse } from 'yaml';
import { adaptLegacyCase, loadLegacyMock } from './legacy.mjs';

export const BKOP = process.env.BKLOG_ONLINE_ORIGIN || 'https://bklog.example.com';
const TAPD_HOST = process.env.BKLOG_TAPD_HOST || 'tapd.example.com';
const LOCAL_DEV_HOSTS = [
  'localhost',
  '127.0.0.1',
  '[::1]',
  ...(process.env.BKLOG_DEV_HOST ? [process.env.BKLOG_DEV_HOST] : []),
  ...(process.env.AAFE_E2E_HOST ? [process.env.AAFE_E2E_HOST] : []),
];
export class ValidationError extends Error {}
const assert = (ok, message) => { if (!ok) throw new ValidationError(message); };
const filled = value => typeof value === 'string' && value.trim() && !/REPLACE_WITH/.test(value);
export function onlineTarget(target) {
  assert(target && filled(target.evidence) && filled(target.scenario), 'online requires TAPD evidence and concrete scenario');
  const tapd = new URL(target.tapdUrl);
  assert(tapd.protocol === 'https:' && tapd.hostname === TAPD_HOST && /\/(story|bug)\/detail\/\d+/.test(tapd.pathname), 'invalid TAPD story/bug URL');
  assert(['retrieve', 'manage'].includes(target.kind), 'target.kind must be retrieve or manage');
  let url;
  if (filled(target.url)) url = new URL(target.url);
  else {
    assert(filled(String(target.spaceId ?? '')) && filled(target.route), 'require complete target URL or spaceId + explicit route');
    if (target.kind === 'retrieve') assert(filled(String(target.indexId ?? '')), 'retrieve requires indexId');
    assert(target.route.startsWith('/') && !target.route.startsWith('//'), 'route must be a relative path from TAPD');
    url = new URL(target.route, BKOP);
    const query = url.hash.includes('?') ? new URLSearchParams(url.hash.split('?')[1]) : url.searchParams;
    assert(query.get('spaceUid') === String(target.spaceId), 'route spaceUid must equal spaceId');
    if (target.kind === 'retrieve') assert(query.get('index_id') === String(target.indexId), 'route index_id must equal indexId');
  }
  assert(url.origin === BKOP && !url.username && !url.password, 'online target must use trusted BKOP origin');
  assert(!['', '/', '#', '#/'].includes(url.hash || url.pathname), 'target must be a business page, not origin only');
  assert(!/\/(login|accounts)(\/|\?|$)/.test(url.href), 'login page is not a business target');
  assert(!/(bk_token|access_token|password)=/i.test(url.href), 'credentials must not appear in URL');
  return url.href;
}
const actions = { goto: [], waitLoad: [], click: ['selector'], fill: ['selector','value'], check: ['selector'], uncheck: ['selector'], select: ['selector','value'], press: ['selector','value'], hover: ['selector'], waitVisible: ['selector'] };
const checks = { visible:['selector'], hidden:['selector'], text:['selector','value'], value:['selector','value'], count:['selector','value'], checked:['selector','value'], attribute:['selector','name','value'], url:['value'] };
export function validateCase(c) {
  assert(c?.version === 1 && filled(c.id) && /^[\w-]+$/.test(c.id), 'case requires version 1 and safe unique id');
  assert(filled(c.title) && filled(c.module) && ['P0','P1','P2'].includes(c.priority), 'case requires title/module/priority');
  assert(c.steps?.[0]?.action === 'goto', 'first step must navigate to the configured target');
  for (const [items, key, allowed] of [[c.steps,'action',actions],[c.assertions,'check',checks]]) {
    assert(Array.isArray(items) && items.length > 0, `case ${c.id}: missing ${key}s`);
    for (const item of items) {
      assert(item && Object.hasOwn(allowed,item[key]), `case ${c.id}: unsupported ${key}`);
      for (const field of allowed[item[key]]) assert(item[field] !== undefined && (typeof item[field] !== 'string' || filled(item[field])), `case ${c.id}: missing ${field}`);
      if (item.selector) assert(filled(item.selector), 'empty selector');
      if (item.check === 'count') assert(Number.isInteger(item.value) && item.value >= 0, 'count must be nonnegative integer');
      if (item.check === 'checked') assert(typeof item.value === 'boolean', 'checked must be boolean');
    }
  }
  return c;
}
export function validateMock(data) {
  assert(data?.version === 1 && Array.isArray(data.records), 'mock requires version 1 / records');
  const keys = new Set();
  const groups = new Map();
  for (const r of data.records) {
    assert(['GET','POST','PUT','PATCH','DELETE','HEAD','OPTIONS'].includes(r.method) && r.pathname?.startsWith('/'), 'mock method/path invalid');
    assert(typeof r.search === 'string' && (!r.search || r.search.startsWith('?')), 'mock search must be explicit');
    assert(Number.isInteger(r.status) && r.status >= 200 && r.status <= 599 && Object.hasOwn(r,'body'), 'mock status/body required');
    assert(!r.headers || Object.keys(r.headers).every(k => ['content-type','retry-after'].includes(k.toLowerCase())), 'mock headers may contain only content-type/retry-after');
    assert(r.delayMs === undefined || (Number.isInteger(r.delayMs) && r.delayMs >= 0 && r.delayMs <= 30000), 'delayMs must be 0..30000');
    const group = JSON.stringify([r.method,r.pathname,r.search]);
    const previous = groups.get(group) || [];
    assert(!previous.length || (Object.hasOwn(r,'requestBody') && previous.every(x=>Object.hasOwn(x,'requestBody'))), 'ambiguous generic/body-specific mock');
    previous.push(r); groups.set(group,previous);
    const key = JSON.stringify([r.method,r.pathname,r.search,r.requestBody]);
    assert(!keys.has(key), 'duplicate mock key'); keys.add(key);
  }
  return data.records;
}
export async function loadConfig(file) {
  const absolute = path.resolve(file), root = path.dirname(absolute);
  const c = JSON.parse(await fs.readFile(absolute,'utf8'));
  assert(c.version === 1 && ['mock','online'].includes(c.mode), 'config requires version 1 and mode mock|online');
  assert(Array.isArray(c.cases) && c.cases.length, 'no cases selected');
  c.baseURL = c.mode === 'online' ? BKOP : new URL(c.baseURL).origin;
  if (c.mode === 'mock') assert(LOCAL_DEV_HOSTS.includes(new URL(c.baseURL).hostname), 'mock target must be local');
  c.targetURL = c.mode === 'online' ? onlineTarget(c.target) : c.baseURL;
  c.caseData = await Promise.all(c.cases.map(async f => validateCase(adaptLegacyCase(parse(await fs.readFile(path.resolve(root,f),'utf8'))))));
  assert(new Set(c.caseData.map(x=>x.id)).size === c.caseData.length, 'duplicate case id');
  assert(!(c.mock && c.legacyMock), 'select mock or legacyMock, not both');
  c.records = c.mode === 'mock' ? validateMock(c.legacyMock ? await loadLegacyMock(path.resolve(root,c.legacyMock)) : JSON.parse(await fs.readFile(path.resolve(root,c.mock),'utf8'))) : [];
  if (c.mode === 'mock' && c.entryOverride) {
    assert(typeof c.entryOverride === 'string' && c.entryOverride.startsWith('/'), 'entryOverride must be explicit local route');
    for (const item of c.caseData) item.entry = c.entryOverride;
  }
  c.apiPrefixes ??= ['/api/'];
  if (c.mode === 'online') {
    const verify = c.auth?.verifyPath || '/api/v1/meta/mine/';
    assert(new URL(verify,BKOP).origin === BKOP, 'auth verifyPath must stay on BKOP');
  }
  return c;
}
