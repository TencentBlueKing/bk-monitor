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

import {test} from 'node:test';
import assert from 'node:assert/strict';
import {parse,compileTemplate} from '@vue/compiler-sfc';
import ts from 'typescript';
import {migrateDisplayControls} from '../tools/migrate-native-display-controls.mjs';
test('progress translates V2 fractions into percentages without changing the source calculation',()=>{
 const {output}=migrateDisplayControls('<template><bk-progress :percent="downloaded / total" :show-text="false" :theme="state" /></template>','fixture.vue');
 assert.match(output,/:percentage="Number\(\(\(downloaded \/ total\) \* 100\)\.toFixed\(0\)\)"/);
 assert.match(output,/:label="false"/);assert.match(output,/'danger':'#ea3636'/);
 for(const [fraction,expected]of [[0,0],[0.125,13],[0.76,76],[1,100]])assert.equal(Number((fraction*100).toFixed(0)),expected);
});
test('alert retains slotted actions, visibility and close behavior, and badge keeps its child when count is hidden',()=>{
 const source=`<template><div><bk-alert v-if="warn" type="warning" :show-icon="false" closable><template #title><button @click="retry">重试</button></template></bk-alert><bk-badge :visible="failed > 0" :val="failed" theme="danger"><button @click="download">下载</button></bk-badge></div></template>`;
 const {output}=migrateDisplayControls(source,'fixture.vue');
 assert.match(output,/<template #message>/);assert.match(output,/:close-btn="true"/);assert.match(output,/:icon="\(false\) \? undefined : \(\) => null"/);
 assert.match(output,/:count="\(failed > 0\) \? \(failed\) : 0"/);assert.match(output,/:max-count="Infinity"/);
 assert.match(output,/@click="retry"/);assert.match(output,/@click="download"/);
 const {descriptor}=parse(output);assert.deepEqual(compileTemplate({source:descriptor.template.content,filename:'fixture.vue',id:'test'}).errors,[]);
 assert.equal(migrateDisplayControls(output,'fixture.vue').output,output);
});
test('TSX uses native imports and unwraps Tag close events while retaining title action slots',()=>{
 const source=`import {bkTag as Tag} from '@/platform/compat/tdesign/magic-controls'; const c=<><Tag radius='6px' theme='info' onClose={remove}>x</Tag><bk-alert type='info' v-slots={{title:()=> <button onClick={retry}>Retry</button>}}/></>`;
 const {output}=migrateDisplayControls(source,'fixture.tsx');
 assert.doesNotMatch(output,/magic-controls/);assert.match(output,/onClose=\{\(\{e\}\) => \(remove\)\(e\)\}/);assert.match(output,/message:\(\)=>/);
 assert.equal(ts.createSourceFile('fixture.tsx',output,ts.ScriptTarget.Latest,true,ts.ScriptKind.TSX).parseDiagnostics.length,0);
});
