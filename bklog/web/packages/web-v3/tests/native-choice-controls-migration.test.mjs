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
import {parse,compileTemplate} from '@vue/compiler-sfc';
import ts from 'typescript';
import {migrateChoiceControls} from '../tools/migrate-native-choice-controls.mjs';
test('checkbox group identity stays value while standalone state becomes checked',()=>{
 const source=`<template><div><bk-checkbox :value="enabled" @change="setEnabled"/><bk-checkbox-group v-model="ids"><bk-checkbox :value="item.id" /></bk-checkbox-group><bk-radio-group v-model="mode"><bk-radio :label="'json'">JSON</bk-radio></bk-radio-group></div></template>`;
 const {output}=migrateChoiceControls(source,'sample.vue');
 assert.match(output,/<t-checkbox :checked="enabled"/);assert.match(output,/<t-checkbox :value="item.id"/);assert.match(output,/<t-radio :value="'json'"/);
 const{descriptor}=parse(output);assert.deepEqual(compileTemplate({source:descriptor.template.content,filename:'sample.vue',id:'choice'}).errors,[]);
});
test('switch guard is called with the proposed next value and preserves asynchronous veto',async()=>{
 const source=`<template><bk-switcher v-model="isYaml" :pre-check="convert" /></template>`;
 const{output}=migrateChoiceControls(source,'sample.vue');assert.match(output,/:before-change="\(\) => \(convert\)\(!\(isYaml\)\)"/);
 const guard=(convert,isYaml)=>()=>convert(!isYaml);const called=[];
 assert.equal(await guard(async value=>(called.push(value),true),false)(),true);
 assert.equal(await guard(async()=>false,true)(),false);assert.deepEqual(called,[true]);
});
test('TSX uses TDesign imports with radio values, checkbox state and switch guard',()=>{
 const source=`import {bkCheckbox as Checkbox} from '@/platform/compat/tdesign/magic-controls'; const c=<><Checkbox value={enabled} onChange={change}/><bk-radio label={1}/><bk-switcher value={enabled} preCheck={guard}/></>`;
 const {output}=migrateChoiceControls(source,'sample.tsx');assert.doesNotMatch(output,/magic-controls/);assert.match(output,/<Checkbox checked=\{enabled\}/);assert.match(output,/<TRadio value=\{1\}/);assert.match(output,/beforeChange=\{\(\) => \(guard\)\(!\(enabled\)\)\}/);
 assert.equal(ts.createSourceFile('sample.tsx',output,ts.ScriptTarget.Latest,true,ts.ScriptKind.TSX).parseDiagnostics.length,0);
});
