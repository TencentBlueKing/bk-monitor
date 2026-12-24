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

import {readFileSync,readdirSync,writeFileSync,existsSync} from 'node:fs';
import {createHash} from 'node:crypto';
import {resolve,relative,dirname} from 'node:path';
import {fileURLToPath} from 'node:url';
import postcss from 'postcss';
import { readWorkspaceLock, v3LockInputs, webRoot } from './workspace-lock.mjs';
const packageRoot=fileURLToPath(new URL('../',import.meta.url));
const digest=content=>createHash('sha256').update(content).digest('hex');
function walk(dir){return readdirSync(dir,{withFileTypes:true}).flatMap(entry=>entry.isDirectory()?walk(resolve(dir,entry.name)):[resolve(dir,entry.name)]).sort();}
export function monitorBuildIdentity() {
  const sourceDigest=digest(walk(resolve(packageRoot,'src')).map(file=>relative(packageRoot,file)+'\0'+digest(readFileSync(file))).join('\n'));
  const configs=['vite.config.ts','vite.application.config.mjs','vite.application-source.config.ts','vite.base.config.ts','vite.monitor.config.ts','tools/monitor-style-scope.mjs','tools/runtime-warning-patches.mjs','tools/production-delivery.mjs','tools/production-paths.mjs','tools/runtime-environment.html','tools/native-sdk-vue.mjs','tools/legacy-static-entry.mjs','tools/verify-legacy-deployment.mjs','tools/verify-monitor-build.mjs','tools/compile-messages.mjs','project.inlang/settings.json','project.inlang/paraglide.config.mjs','package.json'];
  // Root tool upgrades should not invalidate an otherwise identical V3 package.
  const { packageManager, engines } = JSON.parse(readFileSync(new URL('package.json', webRoot), 'utf8'));
  const dependencies = v3LockInputs(readWorkspaceLock());
  const workspace=['../../pnpm-workspace.yaml','../../.pnpmfile.cjs','tools/workspace-lock.mjs'].map(file=>resolve(packageRoot,file));
  const inputs=[...workspace,...configs.map(file=>resolve(packageRoot,file)).filter(existsSync),...walk(resolve(packageRoot,'migration-runtime'))];
  const files = inputs.sort().map(file => [relative(packageRoot, file), digest(readFileSync(file))]);
  const buildConfigDigest = digest(JSON.stringify({ files, packageManager, engines, dependencies }));
  return {sourceDigest,buildConfigDigest};
}
function verifyTraceOverlayScope(css) {
  const overlays = [
    ['.t-popup--animation-', '.bklog-text-tooltip'],
    ['.t-drawer__content-wrapper', '.bklog-compat-drawer'],
    ['.t-dialog-zoom__vue-', '.bklog-info-box'],
  ];
  postcss.parse(css).walkAtRules('media', media => {
    if (!media.params.includes('prefers-reduced-motion')) return;
    media.walkRules(rule => {
      for (const selector of rule.selectors) {
        const overlay = overlays.find(([prefix]) => selector.includes(prefix));
        if (!overlay) continue;
        if (!selector.includes('.monitor-trace-log') || !selector.includes(overlay[1])) {
          throw new Error(`Trace reduced-motion rule is missing its overlay scope: ${overlay[0]}`);
        }
      }
    });
  });
}

export function verifyMonitorBuild(kind,output=resolve(packageRoot,'dist-monitor',kind)) {
  if(!['apm','trace'].includes(kind))throw new Error('Expected apm or trace');
  const entry=readFileSync(resolve(output,'main.js'),'utf8');
  const required=[kind==='apm'?'MonitorApmLog':'MonitorTraceLog','Vue2','configureMonitorApp','logStore','i18n','initMonitorState','initGlobalComponents','initWindowState'];
  // Rollup emits the public CommonJS assignments at the end of the entry chunk.
  const exported=[...entry.slice(-12000).matchAll(/exports\.([\w$]+)\s*=/g)].map(match=>match[1]);
  for(const name of required)if(!exported.includes(name))throw new Error(`Missing Monitor export: ${name}`);
  const cssFile=resolve(output,'css/main.css');
  const css=readFileSync(cssFile,'utf8');
  for(const match of css.matchAll(/url\(["']?([^)'"\s]+)["']?\)/g)) {
    const url=match[1];if(/^(?:data:|https?:|\/|#)/.test(url))continue;
    if(!existsSync(resolve(dirname(cssFile),decodeURIComponent(url.split(/[?#]/)[0]))))throw new Error(`Missing stylesheet asset: ${url}`);
  }
  const assets=walk(output).filter(file=>file.endsWith('.js')&&file!==resolve(output,'main.js'));
  for(const worker of ['retrieve-search.worker','cluster-table.worker'])if(!assets.some(file=>file.includes(worker)))throw new Error(`Missing compiled worker: ${worker}`);
  if (kind === 'trace') {
    if (!css.includes('.monitor-trace-log .t-')) throw new Error('Trace control CSS scope is absent');
    verifyTraceOverlayScope(css);
  }
  writeFileSync(resolve(output,'package.json'),JSON.stringify({name:`@blueking/monitor-${kind}-log`,private:true,type:'commonjs',main:'main.js'},null,2)+'\n');
  const identity=monitorBuildIdentity();
  const recordedIdentity=JSON.parse(readFileSync(resolve(output,'build-identity.json'),'utf8'));
  if(recordedIdentity.sourceDigest!==identity.sourceDigest||recordedIdentity.buildConfigDigest!==identity.buildConfigDigest)throw new Error('Monitor build snapshot differs from current sources; rebuild before packaging');
  const manifestFile=resolve(output,'migration-build.json');
  if(existsSync(manifestFile)){
    const prior=JSON.parse(readFileSync(manifestFile,'utf8'));
    if(prior.sourceDigest!==identity.sourceDigest||prior.buildConfigDigest!==identity.buildConfigDigest)throw new Error('Monitor artifacts are stale; rebuild before packaging');
    const currentFiles=walk(output).filter(file=>file!==manifestFile).map(file=>({path:relative(output,file),sha256:digest(readFileSync(file))}));
    if(JSON.stringify(prior.files)!==JSON.stringify(currentFiles))throw new Error('Monitor artifacts changed after verification; rebuild before packaging');
  }
  const files=walk(output).filter(file=>!file.endsWith('/migration-build.json')).map(file=>({path:relative(output,file),sha256:digest(readFileSync(file))}));
  const manifest={schemaVersion:1,kind,sourceRoot:'src',...identity,format:'commonjs',entry:'main.js',stylesheet:'css/main.css',exports:required,files};
  writeFileSync(resolve(output,'migration-build.json'),JSON.stringify(manifest,null,2)+'\n');
  return manifest;
}
if(process.argv[1]&&resolve(process.argv[1])===fileURLToPath(import.meta.url)){
  const manifest=verifyMonitorBuild(process.argv[2]);console.log(JSON.stringify({kind:manifest.kind,files:manifest.files.length,exports:manifest.exports,sourceDigest:manifest.sourceDigest},null,2));
}
