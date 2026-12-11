/* Copyright (C) 2021 THL A29 Limited, a Tencent company.
 * 蓝鲸智云PaaS平台 (BlueKing PaaS), MIT License. */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import ts from 'typescript';
const source = readFileSync(new URL('../src/shared/utils/typed-record.ts', import.meta.url), 'utf8');
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext } });
const { asDictionary, includesValue } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`);

test('dynamic lookup typing preserves identity, inherited keys, and missing entries', () => {
  const prototype = { inherited: 'retained' };
  const lookup = Object.assign(Object.create(prototype), { alpha: 1, beta: false });
  const typed = asDictionary(lookup);
  assert.equal(typed, lookup);
  assert.equal(typed.inherited, 'retained');
  assert.equal(typed.absent, undefined);
  assert.deepEqual(Object.keys(typed), ['alpha', 'beta']);
  typed.alpha = 2;
  assert.equal(lookup.alpha, 2);
});

test('membership preserves SameValueZero without string/number coercion', () => {
  assert.equal(includesValue([1, 2], '1'), false);
  assert.equal(includesValue([NaN, -0], NaN), true);
  assert.equal(includesValue([NaN, -0], +0), true);
  assert.equal(includesValue(['ui', 'sql'], undefined), false);
  assert.equal(includesValue(['ui', 'sql'], null), false);
  const reference = {};
  assert.equal(includesValue([reference], reference), true);
  assert.equal(includesValue([reference], {}), false);
});
