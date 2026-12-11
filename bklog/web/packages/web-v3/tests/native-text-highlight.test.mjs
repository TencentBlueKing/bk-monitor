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
import * as Vue from 'vue';
import {renderToString} from '@vue/server-renderer';
import source from 'vue-text-highlight/dist/component.js';
import {loadTypeScript} from './helpers/load-typescript.mjs';
const chunks=loadTypeScript(new URL('../src/shared/ui/text-highlight/highlight-chunks.ts',import.meta.url),{'vue-text-highlight/dist/component.js':source});
const {default:TextHighlight}=loadTypeScript(new URL('../src/shared/ui/text-highlight/index.ts',import.meta.url),{vue:Vue,'./highlight-chunks':chunks,'vue-text-highlight/dist/style.css':{}});
test('Vue3 renders current plain-text slots and exact V2 Pattern highlights, including escaped content',async()=>{
 const text='<script> #DATETIME# ERROR tokenchecker #PATH# #NUMBER#';
 const html=await renderToString(Vue.h(TextHighlight,{queries:text.match(/#.*?#/g),class:'monospace-text'},()=>text));
 assert.match(html,/&lt;script&gt;/);assert.match(html,/ERROR tokenchecker/);assert.match(html,/<mark[^>]*text__highlight[^>]*>#DATETIME#<\/mark>/);assert.match(html,/>#PATH#<\/mark>/);assert.match(html,/monospace-text/);
 const next=await renderToString(Vue.h(TextHighlight,{queries:['WARN']},()=> 'WARN second pattern'));
 assert.match(next,/>WARN<\/mark> second pattern/);assert.doesNotMatch(next,/#DATETIME#/);
});
test('matching retains source regex, case/accent, overlapping and adjacent range contracts',()=>{
 for(const [text,queries,options]of [
  ['banana',['ana','nan'],{}],['foofoo',['foo'],{}],['CAFÉ cafe','cafe',{}],['CAFÉ cafe','cafe',{diacriticsSensitive:true}],['ABC abc','abc',{caseSensitive:true}],['ab 12 ab 34',/\d+/,{}],['abc',[],{}],
 ])assert.deepEqual(chunks.highlightChunks(text,queries,options),source.computed.highlights.call({text,queries,...options}));
});
test('custom highlighter component receives text, index and forwarded attributes',async()=>{
 const Mark=Vue.defineComponent({props:['index','text','aria-label'],setup:props=>()=>Vue.h('strong',{'data-index':props.index,'aria-label':props.ariaLabel},props.text)});
 const html=await renderToString(Vue.h(TextHighlight,{queries:'abc',highlightComponent:Mark,'aria-label':'pattern'},()=> 'abc xyz'));
 assert.match(html,/<strong[^>]*data-index="0"[^>]*aria-label="pattern"[^>]*>abc<\/strong> xyz/);
});
test('highlight click listeners fire once on marks, with no duplicate root listener',()=>{
 let clicks=0;
 const render=TextHighlight.setup({queries:'abc',highlightComponent:'mark'}, {attrs:{onClick:()=>clicks++,id:'root'},slots:{default:()=>[Vue.createTextVNode('abc xyz')]}});
 const root=render();assert.equal(root.props.onClick,undefined);assert.equal(root.props.id,'root');
 const mark=root.children[0];assert.equal(mark.props.id,undefined);mark.props.onClick();assert.equal(clicks,1);
});
