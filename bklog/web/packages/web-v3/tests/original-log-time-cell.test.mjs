/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 * License for 蓝鲸智云PaaS平台 (BlueKing PaaS):
 * ---------------------------------------------------
 * Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
 * documentation files (the "Software"), to deal in the Software without restriction, including without limitation
 * the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and
 * to permit persons to whom the Software is furnished to do so, subject to the following conditions:
 * The above copyright notice and this permission notice shall be included in all copies or substantial portions of
 * the Software.
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO
 * THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF
 * CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS
 * IN THE SOFTWARE.
 */

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import ts from 'typescript';
import * as Vue from 'vue';
import { renderToString } from '@vue/server-renderer';
import { loadTypeScript } from './helpers/load-typescript.mjs';
import { baselineUrl } from '../tools/source-baseline.mjs';
const core = new URL('../src/features/retrieval/core/', import.meta.url);
const ranges = loadTypeScript(new URL('highlight-range.ts',core));
const util = loadTypeScript(new URL('static.util.ts',core));
const highlight = loadTypeScript(new URL('page-highlight.ts',core),{vue:Vue,'./highlight-range':ranges,'./static.util.ts':util});
const current = new URL('../src/features/retrieval/workbench/search-result-panel/log-result/log-rows.tsx', import.meta.url);
const originalTimeCell = new URL('./original-log-time-cell.ts', current);
const settings = loadTypeScript(new URL('../src/shared/composables/result-render-settings.ts', import.meta.url));
// Frozen source preserves the V2 renderer without a dependency on the active V2 checkout.
const v2 = baselineUrl('views/retrieve-v2/search-result-panel/log-result/log-rows.tsx');
function timeColumn(file,formatDate,fieldType,legacy=false) {
  const source=ts.createSourceFile(file.pathname,readFileSync(file,'utf8'),ts.ScriptTarget.Latest,true,ts.ScriptKind.TSX);
  let factory;
  function visit(node) {if(ts.isVariableDeclaration(node)&&node.name.getText(source)==='originalColumns')factory=node.initializer.arguments[0];else ts.forEachChild(node,visit);}
  visit(source);assert.ok(factory,'exercise the actual originalColumns render function');
  const code=ts.transpileModule(`const factory=${factory.getText(source)};`,{compilerOptions:{target:ts.ScriptTarget.ES2022,jsx:ts.JsxEmit.React,jsxFactory:'h'}}).outputText;
  const calls=[];
  const state = { isFormatDate: formatDate, indexItem: { timezone: 'Asia/Shanghai' } };
  const context={
    store: legacy ? { state } : state,
    timeFieldType:{value:fieldType},timeField:{value:'custom_timestamp'},pageHighlightState:highlight.pageHighlightState,
    RetrieveHelper:{formatTimeZoneValue:(...args)=>{calls.push(args);return args[0]??'--';}},
    h:legacy?(tag,props,children)=>Vue.h(tag,{class:props.class,...props.attrs,...props.domProps},children):Vue.h,
    parseResultMarkedText:highlight.parseResultMarkedText,buildHighlightHtml:highlight.buildHighlightHtml,
    ROW_F_ORIGIN_TIME:'origin-time',ROW_F_ORIGIN_CTX:'origin-context',
  };
  if (!legacy) {
    context.OriginalLogTimeCell = loadTypeScript(originalTimeCell, {
      vue: Vue,
      '@/shared/composables/result-render-settings': settings,
      '@/features/retrieval/core/page-highlight': highlight,
      '../../../retrieve-helper': context.RetrieveHelper,
    }).default;
  }
  const columns=new Function(...Object.keys(context),`${code}\nreturn factory();`)(...Object.values(context));
  const column = columns[0];
  return {
    column,
    calls,
    render(row) {
      if (legacy) return renderToString(column.renderBodyCell({ row }));
      return renderToString(Vue.h({
        setup() {
          Vue.provide(settings.resultRenderSettingsKey, Vue.shallowRef({ formatDate }));
          return () => column.renderBodyCell({ row });
        },
      }));
    },
  };
}

test('original log time cell renders V2 time, nanoseconds, timezone and highlight with native Vue3 DOM props',async()=>{
  const raw='<mark>2026-10-29</mark> 10:31:10.137433000';
  const outputs=[];
  for(const [file,legacy]of [[v2,true],[current,false]]) {
    const {column,calls,render}=timeColumn(file,true,'date_nanos',legacy);
    const html=await render({custom_timestamp:raw});
    assert.match(html,/data-field-name="custom_timestamp"/);
    assert.match(html,/result-highlight[^>]*>2026-10-29<\/mark>/);
    assert.match(html,/10:31:10\.137433000/);
    assert.doesNotMatch(html,/domprops=|attrs=/i);
    assert.equal(column.minWidth,250);
    assert.deepEqual(calls,[[raw,'date_nanos','Asia/Shanghai']]);
    outputs.push(html);
  }
  assert.equal(outputs[1],outputs[0]);
});

test('unformatted time preserves zero, escapes raw values, and retains missing-value fallback',async()=>{
  for(const value of [0,null,undefined,'','<img src=x onerror=alert(1)>']) {
    const outputs=[];
    for(const [file,legacy]of [[v2,true],[current,false]]) {
      const {column,calls,render}=timeColumn(file,false,'date',legacy);
      const html=await render({custom_timestamp:value});
      assert.equal(calls.length,0);
      assert.equal(column.minWidth,200);
      assert.doesNotMatch(html,/<img/);
      if(value===null||value===undefined||value==='')assert.match(html,/>--<\/span>/);
      if(value===0)assert.match(html,/>0<\/span>/);
      outputs.push(html);
    }
    assert.equal(outputs[1],outputs[0]);
  }
});
