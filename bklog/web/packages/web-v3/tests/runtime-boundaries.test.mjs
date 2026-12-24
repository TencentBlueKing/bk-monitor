/* Copyright (C) 2021 THL A29 Limited, a Tencent company, MIT License. */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import { resolve, relative } from 'node:path';
const root = new URL('../src/', import.meta.url).pathname;
const walk = dir => readdirSync(dir,{withFileTypes:true}).flatMap(entry=>entry.isDirectory()?walk(resolve(dir,entry.name)):[resolve(dir,entry.name)]);
test('active application sources use Pinia and compiled messages without Vuex, decorators or Vue I18n imports', () => {
  const violations = [];
  for (const file of walk(root).filter(file=>/\.(?:vue|[cm]?[jt]sx?)$/.test(file))) {
    const source = readFileSync(file,'utf8');
    if (/(?:from\s*|import\s*\(|require\s*\()\s*['"](?:vuex|vuex-module-decorators|vue-i18n)['"]/.test(source)) violations.push(relative(root,file));
    if (/\._(?:actions|mutations|actionSubscribers)\b/.test(source)) violations.push(`private state engine: ${relative(root,file)}`);
  }
  assert.deepEqual(violations,[]);
});
