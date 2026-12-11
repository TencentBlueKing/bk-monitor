import { getBaselineRoot } from '../tools/source-baseline.mjs';
/* Copyright (C) 2021 THL A29 Limited, a Tencent company.
 * 蓝鲸智云PaaS平台 (BlueKing PaaS), MIT License. */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, mkdtempSync, mkdirSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { resolve } from 'node:path';
import { createRequire } from 'node:module';
import { scan, impacted, architectureViolations, routeSignatures, resolveReference, packageRoot } from '../tools/ai-native.mjs';
const require = createRequire(import.meta.url), ts = require('typescript');
const registryModule = {};
const registryCode = ts.transpileModule(readFileSync(new URL('../src/platform/http/service-registry.ts', import.meta.url), 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText;
new Function('exports', registryCode)(registryModule);
const { default: registry, registerServiceDefinitions } = registryModule;

const manifest = JSON.parse(readFileSync(resolve(packageRoot, 'ai-native/source-map.json'))).files;
const originalByTarget = new Map(manifest.map(item => [item.target, item.source]));
function tokens(file, sourceRoot, owner, target) {
  const scanner = ts.createScanner(ts.ScriptTarget.Latest, true, ts.LanguageVariant.JSX, readFileSync(file, 'utf8'));
  const result = [];
  for (let token = scanner.scan(); token !== ts.SyntaxKind.EndOfFileToken; token = scanner.scan()) {
    let value = scanner.getTokenText();
    if (token === ts.SyntaxKind.StringLiteral) {
      const path = resolveReference(owner, scanner.getTokenValue(), sourceRoot);
      if (path) value = `origin:${target ? originalByTarget.get(path) : path}`;
    }
    result.push([token, value]);
  }
  return result;
}
function endpointModule(file) {
  const source = readFileSync(file, 'utf8');
  const ast = ts.createSourceFile(file, source, ts.ScriptTarget.Latest, true);
  const edits = [];
  for (const statement of ast.statements) {
    if (!ts.isImportDeclaration(statement)) continue;
    assert.equal(statement.moduleSpecifier.text, '@/platform/services/runtime/service-client', `Unexpected descriptor dependency: ${file}`);
    edits.push([statement.getStart(ast), statement.end]);
  }
  let code = source;
  for (const [start, end] of edits.reverse()) code = code.slice(0, start) + code.slice(end);
  const { outputText } = ts.transpileModule(code, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } });
  const exports = {};
  new Function('exports', 'defineEndpoint', outputText)(exports, definition => definition);
  return exports;
}
test('typed domain endpoint definitions preserve every V2 method, URL and export', () => {
  for (const item of manifest.filter(item => item.source.startsWith('services/') && /\.[jt]s$/.test(item.source) && item.target.includes('/services/'))) {
    assert.deepEqual(endpointModule(resolve(packageRoot, 'src', item.target)),
      endpointModule(resolve(getBaselineRoot(), item.source)), item.source);
  }
});
test('all route declarations retain paths, component branches and redirect expressions', () => {
  const legacyRoutes = routeSignatures(getBaselineRoot(), 'router');
  const expectedRoutes = legacyRoutes.map(route => {
    if (route.path === '' && route.redirect && route.name === null) return { ...route, path: '/' };
    if (route.path === '*' && route.name === 'exception') return { ...route, path: '/:pathMatch(.*)*' };
    return route;
  });
  assert.deepEqual(routeSignatures(), expectedRoutes);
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
  const graph = scan();
  const callers = graph.edges.filter(edge => edge.kind === 'service-call' && edge.to === 'features/grok/services/grok.ts');
  assert(callers.length > 0);
  assert(callers.some(edge => edge.from.startsWith('features/grok/')));
  const affected = impacted(graph, ['features/grok/services/grok.ts']);
  for (const caller of callers) assert(affected.includes(caller.from));
});
