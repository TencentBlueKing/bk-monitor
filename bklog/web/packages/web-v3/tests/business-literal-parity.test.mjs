import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, readdirSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import ts from 'typescript';
const sourceRoot = new URL('../src/', import.meta.url);
const dotOperations = [
  ['shared/global/head-navi/index.tsx', ['split', 'join']],
  ['shared/global/json-view/index.ts', ['concat', 'join']],
  ['features/collection/access/step-field.vue', ['includes', 'split', 'split', 'split']],
  ['features/charts/value-formats-package/value-formats.ts', ['indexOf']],
  ['features/retrieval/workbench/field-filter-comp/field-item.tsx', ['split']],
  ['features/retrieval/workbench/components/text-segmentation/index.tsx', ['split']],
  ['features/retrieval/workbench/search-result-panel/graph-analysis/sql-editor/lang.ts', ['indexOf', 'split']],
  ['features/retrieval/workspace/search-result/original-log/components/origin-log-result/index.tsx', ['split']],
  ['features/extraction/current/extract-config/config-slider.tsx', ['startsWith']],
  ['features/extraction/classic/manage-extract-permission/directory-manage.vue', ['startsWith']],
];
const calls = new Set(['split', 'join', 'concat', 'indexOf', 'includes', 'startsWith', 'endsWith']);
function parseSource(url) {
  let source = readFileSync(url, 'utf8');
  if (url.pathname.endsWith('.vue')) source = source.match(/<script\b[^>]*>([\s\S]*?)<\/script>/)?.[1] ?? '';
  return ts.createSourceFile(fileURLToPath(url), source, ts.ScriptTarget.Latest, true);
}

function literals(url) {
  const result = [];
  function visit(node) {
    // Visit the receiver first so a chained split('.').slice(...).join('.') follows evaluation order.
    ts.forEachChild(node, visit);
    if (
      ts.isCallExpression(node) &&
      ts.isPropertyAccessExpression(node.expression) &&
      calls.has(node.expression.name.text)
    ) {
      const argument = node.arguments[0];
      if (argument && ts.isStringLiteral(argument) && ['.', './index'].includes(argument.text))
        result.push([node.expression.name.text, argument.text]);
    }
  }
  visit(parseSource(url));
  return result;
}
for (const [target, operations] of dotOperations)
  test(`business operations use a literal dot: ${target}`, () => {
    assert.deepEqual(
      literals(new URL(target, sourceRoot)),
      operations.map(operation => [operation, '.']),
    );
  });

test('module entry resolution cannot rewrite a business delimiter anywhere in V3', () => {
  const invalid = [];
  function walk(dir) {
    for (const entry of readdirSync(dir, { withFileTypes: true })) {
      const url = new URL(entry.name + (entry.isDirectory() ? '/' : ''), dir);
      if (entry.isDirectory()) walk(url);
      else if (/\.(?:ts|tsx|vue|js)$/.test(entry.name)) {
        if (literals(url).some(([, value]) => value === './index')) invalid.push(fileURLToPath(url));
      }
    }
  }
  walk(sourceRoot);
  assert.deepEqual(invalid, []);
});

function businessParentPaths(url) {
  const values = [];
  function visit(node) {
    if (
      ts.isStringLiteral(node) &&
      ['../', '../index'].includes(node.text) &&
      !ts.isImportDeclaration(node.parent) &&
      !ts.isExportDeclaration(node.parent)
    ) {
      const parent = node.parent;
      if (ts.isBinaryExpression(parent)) {
        values.push([parent.left.getText(), parent.operatorToken.getText(), node.text]);
      } else if (ts.isPropertyAssignment(parent)) {
        values.push([parent.name.getText(), ':', node.text]);
      } else {
        values.push([ts.SyntaxKind[parent.kind], node.text]);
      }
    }
    ts.forEachChild(node, visit);
  }
  visit(parseSource(url));
  return values;
}

test('download preview recognizes and emits the parent directory path', () => {
  const file = new URL('features/extraction/download/create/preview-files.vue', sourceRoot);
  assert.deepEqual(businessParentPaths(file), [
    ['path', '===', '../'],
    ['path', ':', '../'],
  ]);
});

test('task preview uses the parent path for the root guard, history restoration and navigation button', () => {
  const file = new URL('features/extraction/current/extract-task/task-create/preview-files.tsx', sourceRoot);
  assert.deepEqual(businessParentPaths(file), [
    ['row.path', '===', '../'],
    ['path', '===', '../'],
    ['path', ':', '../'],
  ]);
});
