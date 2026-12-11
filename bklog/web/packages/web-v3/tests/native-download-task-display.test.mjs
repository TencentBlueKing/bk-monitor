/* Copyright (C) 2026 Tencent. BlueKing PaaS, MIT License. */
import {test} from 'node:test';
import assert from 'node:assert/strict';
import ts from 'typescript';
import * as Vue from 'vue';
import {Progress} from 'tdesign-vue-next';
import {loadTypeScript} from './helpers/load-typescript.mjs';
import {baselineUrl} from '../tools/source-baseline.mjs';
const current=new URL('../src/features/retrieval/workbench/result-comp/TaskItem.tsx',import.meta.url);
const legacy=baselineUrl('views/retrieve-v2/result-comp/TaskItem.tsx');
function load(file){return loadTypeScript(file,{vue:Vue,'tdesign-vue-next':{Progress},'bk-magic-vue':{},'@/platform/compat/tdesign/magic-controls':{},'@/shared/composables/use-locale':{t:key=>key},'@/hooks/use-locale':{t:key=>key},'@/views/retrieve-v2/result-comp/download/downloadProgress':{formatNumber:String},'@/features/retrieval/workbench/result-comp/download/downloadProgress':{formatNumber:String},'./TaskItem.scss':{}},{jsx:ts.JsxEmit.ReactJSX,jsxImportSource:'vue'}).default;}
function nodes(node){return node&&typeof node==='object'?[node,...(Array.isArray(node.children)?node.children.flatMap(nodes):[])]:[];}
test('actual download task renderer retains V2 progress and retry payload for all task states',()=>{
 const native=load(current);
 // The frozen V2 component is evaluated with only import paths supplied by its source.
 const old=load(legacy);
 for(const status of ['download_log','export_package','export_upload','failed',null]){
  const item={id:7,export_status:status,progressPercent:37,exported_count:37,export_total_count:100},emitted=[];
  const previous=nodes(old.setup({item},{emit:(...args)=>emitted.push(args)})());
  const next=nodes(native.setup({item},{emit:(...args)=>emitted.push(args)})());
  const before=previous.find(n=>n.type==='bk-progress'),after=next.find(n=>n.type===Progress);
  assert.ok(before);assert.ok(after);assert.equal(after.props.percentage,Number((before.props.percent*100).toFixed(0)));
  assert.equal(after.props.label,false);
  if(status==='failed'){
   assert.equal(after.props.color,'#ea3636');let stopped=0;
   const retry=next.find(n=>n.props?.class==='detail-link');retry.props.onClick({stopPropagation(){stopped++;}});
   assert.equal(stopped,1);assert.deepEqual(emitted,[['retry-export',item]]);
  }
 }
});
