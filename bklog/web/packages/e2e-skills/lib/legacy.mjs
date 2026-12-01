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

// Preserve the observable scope of historical YAML, not the prose claim in `expect`.
export function adaptLegacyCase(c) {
  if (c.version === 1) return c;
  if (c.engine !== 'playwright') throw new Error('Unsupported legacy engine');
  if (c.preconditions?.some(p=>p.required)) throw new Error('Legacy required precondition needs explicit adapter');
  const steps = (c.steps || []).map(s=>{
    if(s.action === 'navigate' && s.target === 'entry') return {action:'goto'};
    if(s.action === 'wait' && s.target === 'load') return {action:'waitLoad'};
    if(s.action === 'wait' && s.target === 'visible' && s.value) return {action:'waitVisible',selector:s.value};
    if(s.action === 'tap' && s.target) return {action:'click',selector:s.target};
    throw new Error('Unsupported legacy step; conversion must not skip it');
  });
  const assertions = (c.assertions || []).map(a=>{
    if(a.check === 'dom-exists' && a.selector) return {check:'visible',selector:a.selector};
    throw new Error('Unsupported legacy assertion; conversion must not skip it');
  });
  return {version:1,id:c.id,title:c.title,module:c.id.split('-')[0].replace(/D$/,''),priority:c.priority,entry: c.entry?.path?.startsWith('/#') ? c.entry.path : '/#'+c.entry?.path,steps,assertions,provenance:{format:'aafe',scope:'legacy-ui-smoke',sources:c.sources || [],originalAssertions:c.assertions}};
}
export async function loadLegacyMock(directory) {
  const manifest = JSON.parse(await fs.readFile(path.join(directory,'manifest.json'),'utf8'));
  const records = [], seen = new Map();
  for(const item of manifest.records || []) {
    const file = path.resolve(directory,item.file);
    if(!file.startsWith(path.resolve(directory)+path.sep)) throw new Error('Mock response path escapes scene');
    const old = JSON.parse(await fs.readFile(file,'utf8'));
    const r = {method:old.method,pathname:old.pathname,search:old.search || '',status:old.status,body:old.body};
    if(old.request?.body != null) r.requestBody = old.request.body;
    const key = JSON.stringify([r.method,r.pathname,r.search,r.requestBody]);
    if(seen.has(key)) {
      if(JSON.stringify(seen.get(key)) !== JSON.stringify(r)) throw new Error('Conflicting recorded responses: split scene before replay');
      continue;
    }
    seen.set(key,r); records.push(r);
  }
  if(!records.length) throw new Error('Empty recorded scene');
  return {version:1,records};
}
