/* Copyright (C) 2021 THL A29 Limited, a Tencent company, MIT License. */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as Vue from 'vue';
import { renderToString } from '@vue/server-renderer';
import { loadTypeScript } from './helpers/load-typescript.mjs';
test('field-value menu renders native ownership / item attributes and preserves callbacks and Trace restrictions',async()=>{
  const previousWindow=globalThis.window,previousTimer=globalThis.setTimeout;
  globalThis.window={};globalThis.setTimeout=()=>0;
  try{
    const {UseSegmentProp}=loadTypeScript(new URL('../src/shared/composables/use-segment-pop.ts',import.meta.url),{
      vue:Vue,'@/platform/compat/vue-runtime.mjs':{},'@/shared/composables/use-locale':{__esModule:true,default:()=>({$t:x=>x})},
      '@/shared/assets/images/ai/ai-bluking-2.svg':{__esModule:true,default:'/fixture-ai.svg'},'../global/utils/task-pool':{__esModule:true,default:()=>{}},
      'tdesign-vue-next':{Tooltip:Vue.defineComponent({setup:(_,ctx)=>()=>ctx.slots.default?.()})},
    });
    const events=[],context={};const instance=new UseSegmentProp();instance.setClickContext({keyRef:context,clickEvent:(...args)=>events.push(args)});
    const menu=instance.createSegmentContent(Vue.ref());const nodes=menu.children[0];
    assert.ok(menu.props['data-segment-owner']);assert.equal(menu.props.attrs,undefined);
    assert.deepEqual(nodes.map(n=>n.props['data-item-id']),['copy','highlight','is','not','new-search-page-is','trace-view']);
    for(const node of nodes)node.props.onClick({});
    assert.deepEqual(events,[['copy'],['highlight'],['is'],['not'],['new-search-page-is',true],['trace-view',true]]);
    const other=new UseSegmentProp({delineate:true,allowDelineateSearch:true});assert.notEqual(other.createSegmentContent(Vue.ref()).props['data-segment-owner'],menu.props['data-segment-owner']);
    const html=await renderToString(other.createSegmentContent(Vue.ref()));assert.match(html,/src="\/fixture-ai.svg"/);assert.doesNotMatch(html,/\s(?:attrs|on|directives)=/);
    window.__IS_MONITOR_TRACE__=true;
    const trace=instance.createSegmentContent(Vue.ref()).children[0];assert.ok(trace.every(n=>n.props['data-item-id']!=='new-search-page-is'));
  }finally{globalThis.window=previousWindow;globalThis.setTimeout=previousTimer;}
});
