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

import {test} from 'node:test';
import assert from 'node:assert/strict';
import {mkdtempSync,mkdirSync,writeFileSync,readFileSync,readdirSync,rmSync,existsSync} from 'node:fs';
import os, {tmpdir} from 'node:os';
import {dirname,resolve} from 'node:path';
import {createRequire} from 'node:module';
import {runtimeWarningPatchesVitePlugin} from '../tools/runtime-warning-patches.mjs';
import postcss from 'postcss';
import {monitorControlStyleScope} from '../tools/monitor-style-scope.mjs';
import {verifyMonitorBuild,monitorBuildIdentity} from '../tools/verify-monitor-build.mjs';
import {packageMonitor} from '../tools/package-monitor.mjs';
test('Trace control CSS preserves body overlays and valid keyframes without leaking controls into host',async()=>{
 const css='.bk-input{color:red}.bk-select-dropdown-list{color:blue}@keyframes spin{0%{opacity:0}100%{opacity:1}}';
 const result=await postcss([monitorControlStyleScope('trace')]).process(css,{from:'/fixture/node_modules/bk-magic-vue/lib/ui/input.min.css'});
 assert.match(result.css,/\.tippy-content \.bk-input,\s*\.monitor-trace-log \.bk-input/);
 assert.match(result.css,/\.bk-select-dropdown-list\{/);assert.doesNotMatch(result.css,/monitor-trace-log \.bk-select-dropdown-list/);
 assert.match(result.css,/@keyframes spin\{0%/);
 const apm=await postcss([monitorControlStyleScope('apm')]).process(css,{from:'/fixture/node_modules/bk-magic-vue/lib/ui/input.min.css'});
 assert.equal(apm.css,css);
});
function fixture(root, entry = 'MonitorTraceLog') {
 const output=resolve(root,'output');mkdirSync(resolve(output,'css'),{recursive:true});mkdirSync(resolve(output,'assets'));
 const names=[entry,'Vue2','configureMonitorApp','logStore','i18n','initMonitorState','initGlobalComponents','initWindowState'];
 writeFileSync(resolve(output,'build-identity.json'),JSON.stringify(monitorBuildIdentity()));
 writeFileSync(resolve(output,'main.js'),names.map(name=>`exports.${name} = {};`).join('\n'));
 writeFileSync(resolve(output,'css/main.css'),'.monitor-trace-log .t-input{background:url(../assets/fixture.woff)}');
 for(const file of ['fixture.woff','retrieve-search.worker-fixture.js','cluster-table.worker-fixture.js'])writeFileSync(resolve(output,'assets',file),'fixture');
 return output;
}
test('Monitor packaging keeps default rollback archives outside the web workspace', t => {
 const root = mkdtempSync(resolve(tmpdir(), 'bklog-package-default-'));
 t.after(() => rmSync(root, {recursive:true, force:true}));
 const home = resolve(root, 'home');
 t.mock.method(os, 'homedir', () => home);
 const webRoot = resolve(root, 'web');
 const output = fixture(root, 'MonitorApmLog');
 mkdirSync(webRoot);
 const first = packageMonitor('apm', {webRoot, output});
 assert.equal(first.archive, undefined);
 const second = packageMonitor('apm', {webRoot, output});
 assert.equal(dirname(second.archive), resolve(home, '.bklog', 'monitor-package-archives'));
 assert.ok(existsSync(second.archive));
 assert.ok(existsSync(second.archive + '.json'));
 assert.deepEqual(readdirSync(webRoot), ['monitor-apm-retrieve']);
});
test('Monitor packaging checks resources and archives previous outputs while preserving package version',()=>{
 const root=mkdtempSync(resolve(tmpdir(),'bklog-package-monitor-'));
 try {
  const output=fixture(root),webRoot=resolve(root,'web'),destination=resolve(webRoot,'monitor-trace-retrieve');
  mkdirSync(destination,{recursive:true});writeFileSync(resolve(destination,'main.js'),'previous artifact');
  writeFileSync(resolve(destination,'package.json'),JSON.stringify({name:'@blueking/monitor-trace-log',version:'fixture-version',main:'main.js'}));
  const result=packageMonitor('trace',{webRoot,output,archiveRoot:resolve(root,'archives')});
  assert.equal(dirname(result.archive),resolve(root,'archives'));
  assert.equal(result.version,'fixture-version');assert.ok(existsSync(result.archive));
  assert.equal(JSON.parse(readFileSync(resolve(destination,'package.json'),'utf8')).version,'fixture-version');
  assert.match(readFileSync(resolve(destination,'main.js'),'utf8'),/exports.MonitorTraceLog/);
  const archive=JSON.parse(readFileSync(result.archive+'.json','utf8'));
  assert.ok(archive.files.some(file=>file.path==='main.js'));
  const broken=readFileSync(resolve(output,'css/main.css'),'utf8').replace('fixture.woff','missing.woff');
  writeFileSync(resolve(output,'css/main.css'),broken);
  assert.throws(()=>verifyMonitorBuild('trace',output),/Missing stylesheet asset/);
 }finally{rmSync(root,{recursive:true,force:true});}
});

test('Monitor verification rejects a changed build snapshot and retains the recorded source identity',()=>{
 const root=mkdtempSync(resolve(tmpdir(),'bklog-monitor-stale-'));
 try {
  const output=fixture(root);
  const identityFile=resolve(output,'build-identity.json');
  const identity=JSON.parse(readFileSync(identityFile,'utf8'));
  writeFileSync(identityFile,JSON.stringify({...identity,sourceDigest:'stale-source'}));
  assert.throws(()=>verifyMonitorBuild('trace',output),/snapshot differs/);
  assert.equal(existsSync(resolve(output,'migration-build.json')),false);
  writeFileSync(identityFile,JSON.stringify(identity));
  verifyMonitorBuild('trace',output);
  const manifestFile=resolve(output,'migration-build.json');
  const recorded=readFileSync(manifestFile,'utf8');
  writeFileSync(resolve(output,'main.js'),readFileSync(resolve(output,'main.js'),'utf8')+'\n// modified output');
  assert.throws(()=>verifyMonitorBuild('trace',output),/changed after verification/);
  assert.equal(readFileSync(manifestFile,'utf8'),recorded);
 }finally{rmSync(root,{recursive:true,force:true});}
});

test('Trace isolates native TDesign controls and theme variables while preserving body overlays', async () => {
 const css = ':root{--td-brand-color:blue}.t-button,.t-checkbox{color:red}.t-popup{position:absolute}.t-popup .t-select-option{color:blue}@keyframes spin{0%{opacity:0}100%{opacity:1}}';
 const result = await postcss([monitorControlStyleScope('trace')]).process(css, {from:'/fixture/node_modules/tdesign-vue-next/es/style/index.css'});
 const selectors=[]; result.root.walkRules(rule=>{if(rule.parent?.type==='atrule'&&/keyframes$/i.test(rule.parent.name))return;selectors.push(...rule.selectors);});
 assert.ok(selectors.includes('.monitor-trace-log .t-button'));
 assert.ok(selectors.includes('.t-dialog .t-button'));
 assert.ok(selectors.includes('.t-popup'));
 assert.ok(selectors.includes('.t-popup .t-select-option'));
 assert.ok(!selectors.includes(':root'));
 assert.ok(!selectors.includes('.t-button'));
 assert.ok(!selectors.includes('.t-checkbox'));
 assert.match(result.css, /@keyframes spin\{0%/);
 const apm = await postcss([monitorControlStyleScope('apm')]).process(css, {from:'/fixture/node_modules/tdesign-vue-next/es/style/index.css'});
 assert.equal(apm.css, css);
});

test('Trace scopes shared TDesign aliases and Tabs while preserving app tokens and portals', async () => {
  const css = [
    ':root{--bklog-tab-height:36px}',
    ':root{--td-comp-size-m:32px}',
    ":root:not([theme-mode='dark']){--td-brand-color:blue}",
    ":root:not([theme-mode='dark']) .t-tabs__nav-item{height:36px}",
    'body .t-popup{z-index:9}',
    'body .t-drawer{z-index:10}',
    'body .t-message__list,body .t-notification{z-index:12}',
    'body .t-dialog__ctx.t-dialog__ctx--fixed{z-index:11}',
    ':root .t-drawer :is(.t-drawer__content-wrapper,.t-drawer__mask){transition-duration:0.01ms}',
    ':root :is(.t-dialog-zoom__vue-enter-active,.t-dialog-zoom__vue-leave-active) :is(.t-dialog,.t-dialog__mask){animation-duration:0.01ms}',
    ':root :is(.t-popup--animation-enter-active,.t-popup--animation-leave-active){transition-duration:0.01ms}',
  ].join('');
  const from = '/fixture/src/shared/styles/theme/tdesign-bklog.scss';
  const trace = await postcss([monitorControlStyleScope('trace')]).process(css, {from});
  assert.match(trace.css, /:root\{--bklog-tab-height:36px\}/);
  assert.doesNotMatch(trace.css, /:root\{--td-comp-size-m/);
  assert.match(trace.css, /:is\(\.monitor-trace-log[^)]+\)\{--td-comp-size-m/);
  assert.match(trace.css, /:where\(\.monitor-trace-log[^)]+\) \.t-tabs__nav-item/);
  assert.match(trace.css, /body \.t-popup:where\(\.monitor-trace-log \*, \.bklog-text-tooltip, \.bklog-native-select-popup\)\{z-index:9\}/);
  assert.match(trace.css, /body \.t-drawer:where\([^}]+\)\{z-index:10\}/);
  assert.match(trace.css, /body \.t-dialog__ctx\.t-dialog__ctx--fixed:where\([^}]+\)\{z-index:11\}/);
  assert.match(trace.css, /:where\(\.monitor-trace-log \*, \.bklog-text-tooltip, \.bklog-native-select-popup\)\{transition-duration:0.01ms\}/);
  assert.match(trace.css, /\.t-drawer:where\(\.monitor-trace-log \*,[^)]+\.agg-field-item-sideslider[^)]+\.cluster-settings-drawer\)/);
  assert.match(trace.css, /:has\(\.bklog-info-box, \.log-realtime-dialog-main, \.log-context-dialog-main\)\) :is\(\.t-dialog,\.t-dialog__mask\)/);
  assert.match(trace.css, /body \.t-message__list:where\(\.monitor-trace-log \*\),body \.t-notification:where\(\.monitor-trace-log \*\)\{z-index:12\}/);
  const apm = await postcss([monitorControlStyleScope('apm')]).process(css, {from});
  assert.equal(apm.css, css);
});


test('Trace artifact verification rejects reduced-motion rules that could affect host overlays', () => {
  const root = mkdtempSync(resolve(tmpdir(), 'bklog-trace-overlay-scope-'));
  try {
    const output = fixture(root);
    const cssFile = resolve(output, 'css/main.css');
    const base = readFileSync(cssFile, 'utf8');
    for (const selector of [
      '.t-popup--animation-enter-active',
      '.t-drawer .t-drawer__content-wrapper',
      '.t-dialog-zoom__vue-enter-active .t-dialog',
    ]) {
      writeFileSync(cssFile, `${base}@media (prefers-reduced-motion:reduce){${selector}{transition-duration:.01ms}}`);
      assert.throws(() => verifyMonitorBuild('trace', output), /missing its overlay scope/);
    }
    assert.equal(existsSync(resolve(output, 'migration-build.json')), false);
  } finally {
    rmSync(root, {recursive: true, force: true});
  }
});

test('Trace dependency patch guards the installed draggable bundle’s optional Vue registration', () => {
  const path = createRequire(import.meta.url).resolve('vuedraggable');
  const source = readFileSync(path, 'utf8');
  const patched = runtimeWarningPatchesVitePlugin().transform(source, path)?.code;
  assert.ok(patched);
  const autoRegister = patched.match(/"undefined"!==typeof window&&"function"==typeof window\.Vue\?\.component&&window\.Vue\.component\("draggable",([\w$]+)\)/);
  assert.ok(autoRegister);
  const register = new Function('window', autoRegister[1], autoRegister[0]);
  const component = {};
  assert.doesNotThrow(() => register({Vue: {}}, component));
  const registrations = [];
  register({Vue: {component: (...args) => registrations.push(args)}}, component);
  assert.deepEqual(registrations, [['draggable', component]]);
});
