/* Copyright (C) 2021 THL A29 Limited, a Tencent company.
 * 蓝鲸智云PaaS平台 (BlueKing PaaS), MIT License. */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, readdirSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { parse } from '@vue/compiler-sfc';
import ts from 'typescript';
import { loadTypeScript } from './helpers/load-typescript.mjs';
const root = fileURLToPath(new URL('../src', import.meta.url));
const composition = resolve(root,'app/bootstrap/service-definitions.ts');
const ast = ts.createSourceFile(composition,readFileSync(composition,'utf8'),ts.ScriptTarget.Latest,true);
const dependencies = {};
for (const node of ast.statements) if (ts.isImportDeclaration(node)) {
  const specifier=node.moduleSpecifier.text;
  dependencies[specifier]=loadTypeScript(pathToFileURL(resolve(dirname(composition),specifier.endsWith('.ts') ? specifier : specifier+'.ts')), {
    '@/platform/services/runtime/service-client':{defineEndpoint:definition=>definition},
  });
}
const definitions=loadTypeScript(pathToFileURL(composition),dependencies).default;
function* files(dir) {
  for (const entry of readdirSync(dir,{withFileTypes:true})) {
    const path=resolve(dir,entry.name);
    if(entry.isDirectory()) yield* files(path);
    else if(/\.(?:[jt]sx?|vue)$/.test(path)) yield path;
  }
}
test('business services have a real imported endpoint, including unchecked JS and dynamic selectors', () => {
  const failures=[];
  for(const file of files(root)) {
    const source=readFileSync(file,'utf8');
    const blocks=file.endsWith('.vue')?(()=>{const {descriptor}=parse(source,{filename:file});return [descriptor.script,descriptor.scriptSetup].filter(Boolean).map(block=>block.content);})():[source];
    for(const block of blocks) {
      const tree=ts.createSourceFile(`${file}.tsx`,block,ts.ScriptTarget.Latest,true,ts.ScriptKind.TSX);
      const imported=tree.statements.some(node=>ts.isImportDeclaration(node)&&node.importClause?.namedBindings&&ts.isNamedImports(node.importClause.namedBindings)&&node.importClause.namedBindings.elements.some(item=>item.name.text==='ServicesInstance'&&!item.isTypeOnly));
      function visit(node) {
        if(ts.isPropertyAccessExpression(node)) {
          const match=/^ServicesInstance\.(\w+)\.(\w+)$/.exec(node.getText(tree));
          if(match) {
            if(!imported) failures.push(`${file}: ServicesInstance was not imported`);
            if(!definitions[match[1]]?.[match[2]]?.url) failures.push(`${file}: missing endpoint ${match[1]}.${match[2]}`);
          }
        }
        if(ts.isCallExpression(node)&&/(?:\$http|\bhttp)\.request$/.test(node.expression.getText(tree))&&!file.includes('/platform/http/')&&!file.includes('/platform/services/')) failures.push(`${file}: untyped HTTP dispatch`);
        ts.forEachChild(node,visit);
      }
      visit(tree);
    }
  }
  assert.deepEqual(failures,[]);
});

test('application source contains no Vue mixin registration or class mixin inheritance',()=>{
  const violations=[];
  for(const file of files(root)) {
    const text=readFileSync(file,'utf8');
    const blocks=file.endsWith('.vue')?(()=>{const {descriptor}=parse(text,{filename:file});return [descriptor.script,descriptor.scriptSetup].filter(Boolean).map(block=>block.content);})():[text];
    for(const code of blocks) {
      const ast=ts.createSourceFile(`${file}.tsx`,code,ts.ScriptTarget.Latest,true,ts.ScriptKind.TSX);
      function visit(node) {
        if(ts.isPropertyAssignment(node)&&node.name.getText(ast)==='mixins')violations.push(file);
        if(ts.isCallExpression(node)&&(/\.mixin$/.test(node.expression.getText(ast))||node.expression.getText(ast)==='Mixins'))violations.push(file);
        ts.forEachChild(node,visit);
      }
      visit(ast);
    }
  }
  assert.deepEqual(violations,[]);
});
