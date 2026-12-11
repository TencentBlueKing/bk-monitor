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
import {readFileSync} from 'node:fs';
import ts from 'typescript';
import {parse} from '@vue/compiler-sfc';
const current=new URL('../src/features/index-sets/components/index-set/create/select-es.vue',import.meta.url);
test('ES index focus still inserts wildcard and restores cursor using the native DOM event',()=>{
 const {descriptor}=parse(readFileSync(current,'utf8'));
 const script=ts.createSourceFile('select-es.js',descriptor.script.content,ts.ScriptTarget.Latest,true,ts.ScriptKind.JS);
 let method;const find=n=>{if(ts.isMethodDeclaration(n)&&n.name.getText(script)==='handleFocus')method=n;ts.forEachChild(n,find);};find(script);assert.ok(method);
 const handler=new Function('setTimeout',`return function(${method.parameters.map(p=>p.getText(script)).join(',')}) ${method.body.getText(script)}`)(callback=>callback());
 let expression;const visit=n=>{if(n.type===1&&n.tag==='t-input')for(const p of n.props||[])if(p.type===7&&p.name==='on'&&p.arg?.content==='focus')expression=p.exp.content;for(const c of n.children||[])visit(c);};visit(descriptor.template.ast);assert.ok(expression);
 const model={formData:{resultTableId:''}},ranges=[];
 const callback=new Function('handleFocus',`return (${expression})`)(handler.bind(model));
 callback('',{e:{target:{setSelectionRange:(...args)=>ranges.push(args)}}});
 assert.equal(model.formData.resultTableId,'*');assert.deepEqual(ranges,[[0,0]]);
 callback('*',{e:{target:{setSelectionRange:()=>assert.fail('existing value must not move cursor')}}});
});
