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
import { fileURLToPath } from 'node:url';
import { createHash } from 'node:crypto';
import { parse } from 'yaml';
import { adaptLegacyCase } from '../lib/legacy.mjs';
import { validateCase } from '../lib/config.mjs';
const root=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'../assets');
const manifest=JSON.parse(await fs.readFile(path.join(root,'manifest.json'),'utf8'));
const report={files:manifest.files.length,architectureYaml:0,architectureSpecs:0,e2eSpecs:0,e2eYaml:0,legacyCompatible:0,needsAdapter:[],specsWithSkippedSteps:[],integrityErrors:[]};
for(const file of manifest.files){
  const raw=await fs.readFile(path.join(root,file.path));
  if(createHash('sha256').update(raw).digest('hex')!==file.sha256) report.integrityErrors.push(file.path);
  if(file.path.startsWith('architecture-chema/cases/'))report.architectureYaml++;
  if(file.path.startsWith('architecture-chema/tests/') && file.path.includes('.spec.'))report.architectureSpecs++;
  if(file.path.startsWith('e2e/specs/'))report.e2eSpecs++;
  if(file.path.startsWith('e2e/cases/'))report.e2eYaml++;
  if(file.skippedUnsupported)report.specsWithSkippedSteps.push({path:file.path,count:file.skippedUnsupported});
  if(/(?:^e2e\/cases\/|^architecture-chema\/cases\/).+\.ya?ml$/.test(file.path)){
    try{validateCase(adaptLegacyCase(parse(raw.toString())));report.legacyCompatible++;}
    catch{report.needsAdapter.push(file.path);}
  }
}
console.log(JSON.stringify(report,null,2));
if(report.integrityErrors.length)process.exitCode=1;
