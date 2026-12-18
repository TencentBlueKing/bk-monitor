import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, readdirSync, readFileSync, writeFileSync, rmSync } from 'node:fs';
import { resolve } from 'node:path';
import { tmpdir } from 'node:os';
import { auditBusinessControls } from '../tools/business-control-audit.mjs';
test('retirement guard catches aliases, reexports, registrations, directives and declarations, not comments or vendor boundary',()=>{
 const root=mkdtempSync(resolve(tmpdir(),'bklog-control-audit-'));
 try{
  mkdirSync(resolve(root,'platform/compat/tdesign'),{recursive:true});
  writeFileSync(resolve(root,'platform/compat/tdesign/bkui-vue.ts'),`import {bkMessage} from 'bk-magic-vue'; bkMessage({});`);
  writeFileSync(resolve(root,'page.vue'),`<template><!-- <bk-button/> --><bk-input v-bkloading="busy" /><BkCheckbox /></template><script setup>import {bkButton as Button} from '@/platform/compat/tdesign/magic-controls';</script>`);
  writeFileSync(resolve(root,'page.tsx'),`import {bkMessage as Message} from '@/platform/compat/tdesign/magic-controls'; export {bkDialog} from '@/platform/compat/tdesign/magic-controls'; Message({}); app.component('BkTable', Table); app.directive('bkloading', loading); resolveComponent('bk-form'); const x=<bk-dialog/>;`);
  writeFileSync(resolve(root,'globals.d.ts'),`declare module 'bk-magic-vue' { export const bkButton: unknown; }`);
  const report=auditBusinessControls(root);
  assert.equal(report.status,'INCOMPLETE');assert.equal(report.counts.component,3);assert.equal(report.counts.directive,1);assert.equal(report.counts.service,1);assert.equal(report.counts.reexport,1);assert.equal(report.counts.registration,3);assert.equal(report.counts.declaration,1);
  assert.ok(report.occurrences.every(x=>!x.file.startsWith('platform/compat/')));
  writeFileSync(resolve(root,'platform/compat/business.tsx'), 'const view = <bk-button/>;');
  assert.ok(auditBusinessControls(root).occurrences.some(x=>x.file==='platform/compat/business.tsx'));
  writeFileSync(resolve(root,'custom.vue'), `<template><BkSearchSelect/><bk-tag-input/><bk-user-selector/><bk-log-panel/></template>`);
  assert.ok(auditBusinessControls(root).occurrences.every(x=>x.file!=='custom.vue'));
  writeFileSync(resolve(root,'legacy-lib.ts'), `export { Form } from 'bkui-vue/lib/form'; const load = () => import('bkui-vue/lib/dialog');`);
  assert.ok(auditBusinessControls(root).occurrences.some(x=>x.file==='legacy-lib.ts'&&x.kind==='reexport'));
  assert.ok(auditBusinessControls(root).occurrences.some(x=>x.file==='legacy-lib.ts'&&x.kind==='import'));
 }finally{rmSync(root,{recursive:true,force:true});}
});
test('retired business controls and services cannot return',()=>{
 const report=auditBusinessControls();
 assert.equal(report.total, 0, JSON.stringify(report.occurrences, null, 2));
});

test('globally used native tags are linked to TDesign, not to the compatibility layer', () => {
  const bootstrap = readFileSync(new URL('../src/app/bootstrap/configure-app.ts', import.meta.url), 'utf8');
  const nativeImports = bootstrap.match(/import\s*{([^{}]*)}\s*from 'tdesign-vue-next';/)?.[1];
  assert.ok(nativeImports);
  for (const name of ['Form', 'Input', 'InputAdornment', 'Textarea', 'Select', 'Option', 'OptionGroup', 'Drawer', 'Popconfirm', 'Table', 'Dialog']) {
    assert.match(nativeImports, new RegExp(`\\b${name}\\b`));
    assert.match(bootstrap, new RegExp(`registerComponent\\(app, 'T${name}', ${name}\\)`));
  }
  assert.doesNotMatch(bootstrap, /installLegacyBkControls|legacy-bk-controls/);
});

test('global and local form items use the same TDesign feedback component', () => {
  const src = new URL('../src/', import.meta.url);
  const bootstrap = readFileSync(new URL('app/bootstrap/configure-app.ts', src), 'utf8');
  assert.match(bootstrap, /import { LogFormItem } from '@\/shared\/ui\/form\/feedback'/);
  assert.match(bootstrap, /registerComponent\(app, 'TFormItem', LogFormItem\)/);
  const nativeItem = /import\s*{[^{}]*\bFormItem\b[^{}]*}\s*from\s*['"]tdesign-vue-next['"]/;
  assert.match(readFileSync(new URL('shared/ui/form/feedback.ts', src), 'utf8'), nativeItem);
  for (const file of readdirSync(src, { recursive: true })) {
    if (!/^(features|shared)\/.*\.(?:vue|[jt]sx?)$/.test(file) || file === 'shared/ui/form/feedback.ts') continue;
    assert.doesNotMatch(readFileSync(new URL(file, src), 'utf8'), nativeItem, file);
  }
});
