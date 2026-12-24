/* Copyright (C) 2021 THL A29 Limited, a Tencent company.
 * 蓝鲸智云PaaS平台 (BlueKing PaaS), MIT License. */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { effectScope, reactive, ref, nextTick } from 'vue';
import { loadTypeScript } from './helpers/load-typescript.mjs';
const { toWorkerMessage } = loadTypeScript(new URL('../src/shared/lib/worker-message.ts', import.meta.url));
// Exercise the original comparator, including its recursive object semantics.
const utils = readFileSync(new URL('../src/shared/lib/util.js', import.meta.url), 'utf8');
const isObject = new Function(utils.match(/export function isObject\(obj\) \{[\s\S]*?\n\}/)[0].replace('export ', '') + ';return isObject;')();
const deepEqual = new Function('isObject', utils.match(/export const deepEqual = [\s\S]*?\n\};/)[0].replace('export ', '') + ';return deepEqual;')(isObject);
let prompt;
const { useSidebarDiff } = loadTypeScript(new URL('../src/shared/composables/use-sidebar-diff.ts', import.meta.url), {
  '@/shared/lib/util': { deepEqual }, '@/shared/lib/worker-message': { toWorkerMessage },
  '@/shared/composables/use-locale': () => ({t:s=>s}),
  '@/shared/ui/dialog/show-confirmation': { showConfirmation: options => { prompt = options; } },
});

test('sidebar tracks nested edits and replacement, keeps dirty state after cancel, and resets after confirmation', async () => {
  const scope = effectScope();
  const form = ref({formData:{name:'original',nested:{value:1}}, basicFormData:{cluster:3}});
  const sidebar = scope.run(() => useSidebarDiff(form));
  form.value.formData.name='loaded';
  await nextTick();
  assert.equal(sidebar.isChange.value,false);
  sidebar.initSidebarFormData();
  form.value.formData.nested.value=2;
  await nextTick();
  assert.equal(sidebar.isChange.value,true);
  form.value.formData.nested.value=1;
  await nextTick();
  assert.equal(sidebar.isChange.value,true);
  let closing=sidebar.handleCloseSidebar();
  assert.equal(prompt.extCls,'sideslider-close-cls');
  prompt.cancelFn();
  assert.equal(await closing,false);
  assert.equal(sidebar.isChange.value,true);
  closing=sidebar.handleCloseSidebar(); prompt.confirmFn();
  assert.equal(await closing,true);
  assert.equal(sidebar.isChange.value,false);
  assert.equal(sidebar.isDataInit.value,false);
  form.value={formData:{name:'replacement',nested:{value:5}},basicFormData:{cluster:4}};
  sidebar.initSidebarFormData(); await nextTick();
  assert.equal(sidebar.isChange.value,false);
  form.value.basicFormData.cluster=8; await nextTick();
  assert.equal(sidebar.isChange.value,true);
  scope.stop();
});

test('getter-based Options API forms can initialize after setup and dispose asynchronously created watchers', async () => {
  const vm=reactive({});
  const scope=effectScope();
  const sidebar=scope.run(()=>useSidebarDiff(()=>({formData:vm.formData})));
  // Options data is created after setup; initialization may follow an API load.
  await Promise.resolve();vm.formData={name:'loaded'};sidebar.initSidebarFormData();
  assert.equal(await sidebar.handleCloseSidebar(),true);
  sidebar.initSidebarFormData();scope.stop();
  vm.formData.name='after-unmount';await nextTick();
  assert.equal(sidebar.isChange.value,false);
});
