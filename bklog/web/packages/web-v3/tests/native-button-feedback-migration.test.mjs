/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 *
 * License for 蓝鲸智云PaaS平台 (BlueKing PaaS):
 *
 * ---------------------------------------------------
 * Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
 * documentation files (the "Software"), to deal in the Software without restriction, including without limitation
 * the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and
 * to permit persons to whom the Software is furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all copies or substantial portions of
 * the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO
 * THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF
 * CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS
 * IN THE SOFTWARE.
 */

import { test } from 'node:test';
import assert from 'node:assert/strict';
import ts from 'typescript';
import { parse, compileTemplate } from '@vue/compiler-sfc';
import { migrateButtonFeedback } from '../tools/migrate-native-button-feedback.mjs';

test('template migration preserves disabled/loading/events, converts visual API and icon slot', () => {
  const source=`<template><bk-button :disabled="busy" :loading="saving" :text="compact" outline icon="plus" @click.stop="save">保存</bk-button></template><script setup>const saving=false;</script>`;
  const {output}=migrateButtonFeedback(source,'sample.vue');
  assert.match(output, /<t-button/);assert.doesNotMatch(output,/<\/?bk-button/);
  assert.match(output,/:variant="\(compact\) \? 'text' : \(\(true\) \? 'outline' : 'base'\)"/);
  assert.match(output,/#icon/);assert.match(output,/:disabled="busy"/);assert.match(output,/@click.stop="save"/);
  const {descriptor,errors}=parse(output);assert.deepEqual(errors,[]);
  assert.deepEqual(compileTemplate({source:descriptor.template.content,filename:'sample.vue',id:'native-buttons'}).errors,[]);
});
test('TSX migration imports native Button and converts text, icon, ext class and message options', () => {
  const source=`import { bkButton as Button, bkMessage as Message } from '@/platform/compat/tdesign/magic-controls'; const view=<Button text={compact} loading={busy} class="old" ext-cls="extra" icon="plus" onClick={save}>Save</Button>; Message({theme:'success',message:label,delay:1200,zIndex:5000});`;
  const {output}=migrateButtonFeedback(source,'sample.tsx');
  assert.match(output,/Button as Button/);assert.doesNotMatch(output,/magic-controls/);
  assert.match(output,/TDesignMessage\("success", \{ content: label, duration: 1200, zIndex: 5000 \}\)/);
  assert.match(output,/class=\{\["old", "extra"\]\}/);assert.match(output,/icon=\{\(\) => <span/);
  assert.equal(ts.createSourceFile('sample.tsx',output,ts.ScriptTarget.Latest,true,ts.ScriptKind.TSX).parseDiagnostics.length,0);
});
test('unsupported rich feedback is reported rather than dropping actions', () => {
  const source=`import {bkMessage} from '@/platform/compat/tdesign/magic-controls'; bkMessage({message:'download',actions:[action]});`;
  const result=migrateButtonFeedback(source,'sample.ts');
  assert.equal(result.skipped.length,1);assert.equal(result.output,source);
});
test('self-closing template buttons gain a valid native icon slot', () => {
  const {output}=migrateButtonFeedback('<template><bk-button icon="edit" /></template>','sample.vue');
  const {descriptor}=parse(output);assert.deepEqual(compileTemplate({source:descriptor.template.content,filename:'sample.vue',id:'native-buttons'}).errors,[]);
  assert.match(output,/<\/t-button>/);
});
