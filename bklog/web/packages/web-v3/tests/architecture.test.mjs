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

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, mkdtempSync, mkdirSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { resolve } from 'node:path';
import * as vue from 'vue';
import { createMemoryHistory, createRouter } from 'vue-router';

import ts from 'typescript';
import { scan, check, impacted, architectureViolations, moduleTestErrors, routeSignatures, resolveReference, packageRoot } from '../tools/ai-native.mjs';
import { loadTypeScript } from './helpers/load-typescript.mjs';

const src = file => resolve(packageRoot, 'src', file);
const { default: registry, registerServiceDefinitions } = loadTypeScript(src('platform/http/service-registry.ts'));
const graph = scan();

test('V3 service definitions publish callable operations with stable names and valid endpoints', () => {
  const client = loadTypeScript(src('platform/services/runtime/service-client.ts'));
  const entry = 'app/bootstrap/service-definitions.ts';
  const imports = ts.preProcessFile(readFileSync(src(entry), 'utf8')).importedFiles;
  const dependencies = {};
  for (const { fileName } of imports) {
    const file = resolveReference(entry, fileName);
    assert.ok(file, `Unresolved service: ${fileName}`);
    dependencies[fileName] = loadTypeScript(src(file), { '@/platform/services/runtime/service-client': client });
  }
  const definitions = loadTypeScript(src(entry), dependencies).default;
  const services = client.createServices(definitions, () => ({ request: id => id }));
  assert.deepEqual(definitions.grok.updateGrok, { method: 'put', url: '/databus/grok/:id/' });
  assert.deepEqual(definitions.project.getMyProjectList, { method: 'get', url: '/meta/projects/mine/' });
  for (const [name, method, action] of [
    ['setRemark', 'post', 'remark'],
    ['updateRemark', 'put', 'update_remark'],
    ['deleteRemark', 'delete', 'delete_remark'],
  ]) {
    assert.deepEqual(definitions.logClustering[name], { method, url: `/pattern/:index_set_id/${action}/` });
  }
  assert.equal(services.clean.deleteClean, undefined);
  for (const [namespace, operations] of Object.entries(definitions)) {
    assert.ok(Object.keys(operations).length, namespace);
    for (const [name, descriptor] of Object.entries(operations)) {
      const id = `${namespace}/${name}`;
      if (id === 'clean/deleteClean') {
        assert.deepEqual(descriptor, {});
        continue;
      }
      assert.match(descriptor.url, /^\S+$/, id);
      if (descriptor.method !== undefined) assert.match(descriptor.method, /^(get|post|put|patch|delete)$/, id);
      assert.equal(services[namespace][name].id, id);
      assert.equal(services[namespace][name](), id);
    }
  }
});
test('all route declarations retain paths, component branches and redirect expressions', () => {
  const expected = JSON.parse(readFileSync(resolve(packageRoot, 'ai-native/route-signatures.json'), 'utf8'));
  assert.deepEqual(routeSignatures(), expected);
});
const inventory = JSON.parse(readFileSync(new URL('../ai-native/routes.json', import.meta.url), 'utf8'));

test('V3 route inventory covers named entries and anonymous redirects without counting redirect destinations', () => {
  const records = routeSignatures().filter(route => route.name || route.redirect);
  const names = records.filter(route => route.name).map(route => route.name);
  assert.equal(new Set(names).size, names.length);
  assert.deepEqual(names.sort(), inventory.map(route => route.name).filter(Boolean).sort());
  assert.deepEqual(records.filter(route => !route.name).map(route => route.path).sort(), ['/', 'collect']);
  assert.equal(records.find(route => route.name === 'exception').path, '/:pathMatch(.*)*');
});

test('V3 management routes resolve their full paths, collection navigation and back targets', () => {
  const routerFile = name => new URL(`../src/app/router/${name}.ts`, import.meta.url);
  const routes = loadTypeScript(routerFile('manage'), {
    './async-view': loadTypeScript(routerFile('async-view'), { vue }),
    './use-manage-version': { useManageVersion: () => vue.ref(true) },
    '@/shared/composables/use-locale': { t: key => key },
    '@/shared/ui/loading/route-view-skeleton': {},
  }).default();
  const router = createRouter({ history: createMemoryHistory(), routes });
  const expected = inventory.filter(entry => entry.targetRouter === 'app/router/manage.ts');
  const records = router.getRoutes();
  assert.equal(records.length, expected.length);
  for (const entry of expected) {
    // An empty child path resolves to the parent's path without another slash.
    const path = entry.localPath === '' ? entry.path.replace(/\/$/, '') : entry.path;
    const record = records.find(item => (item.name ?? null) === entry.name && item.path === path);
    assert.ok(record, path);
    if (record.meta.backName) assert.ok(router.hasRoute(record.meta.backName), path);
  }
  assert.equal(router.resolve('/manage/collect').matched.at(-1).redirect, '/manage/log-collection/collection-item');
  for (const name of ['collection-item-list', 'manage-collection', 'collectAdd']) {
    const record = records.find(item => item.name === name);
    assert.equal(record.meta.navId, 'log-collection');
    if (name !== 'collection-item-list') {
      assert.equal(record.meta.needBack, true);
      assert.equal(record.meta.backName, 'collection-item');
    }
  }
});

test('V3 source inventory, module boundaries and AI-Native dependency index stay in sync', () => {
  assert.deepEqual(check(graph), []);
});
test('module test indexes reject stale or duplicate paths without blocking shared tests', () => {
  const current = 'tests/current.test.mjs';
  const runnable = new Set([current]);
  assert.deepEqual(moduleTestErrors('app', [current], runnable), []);
  assert.deepEqual(moduleTestErrors('shared', [current], runnable), []);
  assert.deepEqual(moduleTestErrors('platform', [], runnable), []);
  assert.deepEqual(moduleTestErrors('app', [current, current, 'tests/removed.test.mjs'], runnable), [
    'app: duplicate test reference tests/current.test.mjs',
    'app: unknown test reference tests/removed.test.mjs',
  ]);
  assert.deepEqual(moduleTestErrors('shared', current, runnable), ['shared: tests must be an array']);
});
test('HTTP registration preserves descriptor identity and existing namespace lookup', () => {
  const service = { url: '/databus/grok/:id/', method: 'put' };
  registerServiceDefinitions({ contractFixture: { update: service } });
  assert.equal(registry.contractFixture.update, service);
  assert.equal(registry.contractFixture.update.method, 'put');
  delete registry.contractFixture;
});
test('impact traversal handles cycles and includes all reverse callers once', () => {
  const graph = { edges: [{from:'a',to:'b'}, {from:'b',to:'a'}, {from:'route',to:'a'}, {from:'unrelated',to:'other'}] };
  assert.deepEqual(impacted(graph,['b']), ['a','b','route']);
});
test('dependency boundary gate rejects a new shared-to-business dependency', () => {
  const known = {from:'shared/ui/legacy.js',to:'features/retrieval/index.js'};
  const fresh = {from:'platform/http/new.js',to:'features/grok/index.js'};
  assert.deepEqual(architectureViolations({edges:[known,fresh]},[known]),[fresh]);
});
test('graph resolves actual imports and reports missing relative modules without swallowing them', () => {
  const root = mkdtempSync(resolve(tmpdir(),'bklog-ai-graph-'));
  try {
    mkdirSync(resolve(root,'features/demo'),{recursive:true});
    writeFileSync(resolve(root,'features/demo/index.ts'),"import value from './value'; import './missing'; export default value;");
    writeFileSync(resolve(root,'features/demo/value.ts'),'export default 42;');
    const graph = scan(root);
    assert(graph.edges.some(edge=>edge.to==='features/demo/value.ts'));
    assert.deepEqual(graph.unresolved.map(edge=>edge.specifier),['./missing']);
  } finally { rmSync(root,{recursive:true,force:true}); }
});

test('service-call impact links actual Grok request handlers to their endpoint owner', () => {
  const callers = graph.edges.filter(edge => edge.kind === 'service-call' && edge.to === 'features/grok/services/grok.ts');
  assert(callers.length > 0);
  assert(callers.some(edge => edge.from.startsWith('features/grok/')));
  const affected = impacted(graph, ['features/grok/services/grok.ts']);
  for (const caller of callers) assert(affected.includes(caller.from));
});
