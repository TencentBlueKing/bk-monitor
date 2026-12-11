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

import {test} from 'node:test';import assert from 'node:assert/strict';import {parse,compileTemplate} from '@vue/compiler-sfc';import ts from 'typescript';
import {migrateTextInputs} from '../tools/migrate-native-text-inputs.mjs';
test('text input keeps model modifiers, maxlength and search icon in native slots',()=>{
 const source=`<template><bk-input v-model.trim="name" :maxlength="64" :right-icon="'bk-icon icon-search'" :clearable="false" @enter="search" /></template>`;
 const result=migrateTextInputs(source,'test.vue');assert.equal(result.count,1);assert.match(result.output,/v-model.trim="name"/);assert.match(result.output,/:maxlength="64"/);assert.match(result.output,/#suffix/);assert.match(result.output,/@enter="search"/);
 const {descriptor}=parse(result.output);assert.deepEqual(compileTemplate({source:descriptor.template.content,id:'text',filename:'test.vue'}).errors,[]);
 assert.equal(migrateTextInputs(result.output,'test.vue').output,result.output);
});
test('unsupported numeric constraints, emoji filtering and clear visibility remain explicitly pending',()=>{
 for(const extra of ['type="number" :min="1" :precision="0"','type="textarea" :rows="4"',':allow-emoji="false"','clearable','@clear="reset"']){
  const source=`<template><bk-input v-model="value" ${extra} /></template>`,result=migrateTextInputs(source,'test.vue');assert.equal(result.output,source);assert.equal(result.count,0);assert.equal(result.skipped.length,1);
 }
});
test('TSX migrates simple inputs without removing a legacy import still needed by a numeric control',()=>{
 const source=`import {bkInput as Input} from '@/platform/compat/tdesign/magic-controls';const c=<><Input value={name} onChange={update} rightIcon='bk-icon icon-search'/><Input type='number' min={1}/></>`;
 const result=migrateTextInputs(source,'test.tsx');assert.equal(result.count,1);assert.match(result.output,/<TInput value=\{name\}/);assert.match(result.output,/<Input type='number'/);assert.match(result.output,/bkInput as Input/);assert.match(result.output,/suffix=\{\(\) => <i/);
 assert.equal(ts.createSourceFile('test.tsx',result.output,ts.ScriptTarget.Latest,true,ts.ScriptKind.TSX).parseDiagnostics.length,0);
});
test('a V2 two-argument focus handler receives the DOM event, not TDesign context',()=>{
 const source=`<template><bk-input v-model="name" @focus="handleFocus" /></template><script>export default {methods:{handleFocus(value,event){event.target.setSelectionRange(0,0)}}}</script>`;
 const result=migrateTextInputs(source,'test.vue');assert.match(result.output,/@focus="\(value, \{e\}\) => handleFocus\(value, e\)"/);
});
