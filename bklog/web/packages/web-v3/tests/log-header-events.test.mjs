/* Copyright (C) 2021 THL A29 Limited, a Tencent company, MIT License. */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as Vue from 'vue';
import { loadTypeScript } from './helpers/load-typescript.mjs';
const fieldNames = loadTypeScript(new URL('../src/shared/composables/use-field-name.ts', import.meta.url), {
  '@/shared/lib/field-display': loadTypeScript(new URL('../src/shared/lib/field-display.ts', import.meta.url)),
  '@/app/state/domains/application-store': {},
  '@/platform/persistence/index': {},
  '../../app/state/services/runtime-cache.service.js': {},
  '../../app/state/store.type.ts': { BK_LOG_STORAGE: { SHOW_FIELD_ALIAS: 'showAlias' } },
});
function fixture(order, { showAlias = true, union = false } = {}) {
  const calls=[];
  const store={state:{globals:{fieldTypeMap:{keyword:{name:'Keyword',icon:'icon',color:'red'}}},isNotVisibleFieldsShow:false,indexItem:{sort_list:order?[['level',order]]:[]}},getters:{isUnionSearch:false,unionIndexItemList:[],visibleFields:[{field_name:'level'},{field_name:'log'}]},dispatch:(...args)=>calls.push(['dispatch',...args]),commit:(...args)=>calls.push(['commit',...args])};
  store.state.storage = { showAlias };
  store.getters.displayFieldAliasMap = { a: '同名(a)', b: '同名(b)' };
  store.getters.isUnionSearch = union;
  store.getters.unionIndexItemList = [
    { index_set_id: '1', index_set_name: 'A' },
    { index_set_id: '2', index_set_name: 'B' },
  ];
  const hook=loadTypeScript(new URL('../src/features/retrieval/workbench/search-result-panel/log-result/use-render-header.ts',import.meta.url),{
    vue:Vue,'tdesign-vue-next':{Tooltip:Vue.defineComponent({setup:(_,ctx)=>()=>ctx.slots.default?.()})},
    '@/shared/utils/typed-record':{asDictionary:x=>x,includesValue:(list,value)=>list.includes(value)},
    '@/shared/composables/use-field-name':fieldNames,
    '@/shared/composables/use-locale':{__esModule:true,default:()=>({$t:x=>x})},
    '@/app/state/domains/globals-store': {useGlobalsStore:()=>({$state:store.state.globals})},
    '@/shared/composables/use-store':{__esModule:true,default:()=>store},
    '@/features/retrieval/retrieve-helper':{__esModule:true,default:{fire:(...args)=>calls.push(['fire',...args])},RetrieveEvent:{VISIBLE_FIELD_COLUMN_LAYOUT_CHANGE:'layout'}},
  }).default();
  const node=hook.renderHead({field_name:'level',field_type:'keyword',es_doc_values:true},value=>calls.push(['sort',value]));
  return {node,calls,hook};
}
test('header titles respect alias settings and tips retain raw keys and union sources', () => {
  const { hook } = fixture(null);
  const header = (renderer, field) => {
    const tip = renderer.renderHead({ field_type: 'keyword', ...field }, () => {}).children[1];
    return [tip.children.default().children[0], tip.props.content];
  };
  const field = { field_name: 'a', field_alias: '同名' };
  assert.deepEqual(header(hook, field), ['同名', 'a']);
  assert.deepEqual(header(hook, { ...field, field_name: 'b' }), ['同名', 'b']);
  assert.deepEqual(header(hook, { ...field, query_alias: '自定义' }), ['自定义', 'a']);
  assert.deepEqual(header(fixture(null, { showAlias: false }).hook, field), ['a', 'a']);
  const union = fixture(null, { union: true }).hook;
  assert.deepEqual(header(union, { ...field, index_set_ids: ['1'] }), ['同名', 'a · 字段来源: A']);
  assert.deepEqual(header(union, { ...field, index_set_ids: ['1', '2'] }), ['同名', 'a']);
});
test('native table header click preserves ascending, descending and unsorted transitions',()=>{
  for(const [active,expected]of [[null,'asc'],['asc','desc'],['desc',undefined]]){
    const {node,calls}=fixture(active);
    const arrow={classList:{contains:name=>name==='active'||name===(active==='asc'?'ascending':'descending'),remove:()=>{}}};
    node.props.onClick({target:{parentElement:{querySelectorAll:()=>active?[arrow]:[]}}});
    assert.deepEqual(calls,[['sort',expected]]);assert.equal(node.props.on,undefined);
  }
});
test('remove-field control retains propagation, persistence, state and layout events',()=>{
  const {node,calls}=fixture(null);const tooltip=node.children.at(-1);const icon=tooltip.children.default();let stopped=false;
  assert.equal(tooltip.props.content,'将字段从表格中移除');
  icon.props.onClick({stopPropagation:()=>{stopped=true;}});
  assert.equal(stopped,true);assert.equal(icon.props.on,undefined);assert.equal(icon.props.directives,undefined);
  assert.deepEqual(calls,[['dispatch','userFieldConfigChange',{displayFields:['log']}],['commit','resetVisibleFields',['log']],['commit','updateIsSetDefaultTableColumn'],['fire','layout']]);
});
