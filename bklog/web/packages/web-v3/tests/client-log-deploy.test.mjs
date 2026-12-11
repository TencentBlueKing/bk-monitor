/* Copyright (C) 2021 THL A29 Limited, a Tencent company, MIT License. */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import ts from 'typescript';
import * as vue from 'vue';
import { loadTypeScript } from './helpers/load-typescript.mjs';
import { createServiceFixture } from './helpers/service-fixture.mjs';
import { baselineUrl } from '../tools/source-baseline.mjs';
const files = [baselineUrl('views/manage-v2/client-log/collection-deploy/index.tsx'), new URL('../src/features/client-logs/management/collection-deploy/index.tsx', import.meta.url)];
const settle = async () => { for (let i=0;i<12;i++) await Promise.resolve(); };
function fixture(file) {
  const calls=[], events=[], lifecycle={}, listeners=new Map();
  const task={ id:71, task_id:'task-fixture', task_name:'fixture', status:4, status_name:'completed' };
  let rows=[task];
  const request=async (id, options) => { calls.push([id,structuredClone(options)]); return {data:id.endsWith('getUsernameList')?['fixture-user']:{total:rows.length,list:structuredClone(rows)}}; };
  const runtime={...vue,defineComponent: x=>x,onMounted: cb=>{lifecycle.mount=cb;},onBeforeUnmount: cb=>{lifecycle.unmount=cb;}};
  const jsx=(type,props)=>({type,props:file===files[0]?Object.fromEntries(Object.entries(props??{}).map(([key,value])=>[key.startsWith('on-')?key.replace(/-([a-z])/g,(_,letter)=>letter.toUpperCase()):key,value])):props});
  const dependencies={
    vue:runtime,'vue/jsx-runtime':{jsx,jsxs:jsx},
    '@/platform/services':{ServicesInstance:createServiceFixture(request)},'@/api':{request},
    './types':{TaskStatus:{COMPLETED:4}},'./collection-table':{__esModule:true,default:'fixture-table'},
    '../collection-slider/index':{__esModule:true,default:'fixture-slider'},'../collection-slider':{__esModule:true,default:'fixture-slider'},
    'lodash-es':{debounce:fn=>fn},'./index.scss':{},
  };
  const store={state:{storage:{biz:'900001'},spaceUid:'fixture-space'}};
  const tenantManager={batchGetUserDisplayInfo:async()=>new Map([['fixture-user',{display_name:'Fixture User'}]]),on:(name,cb)=>listeners.set(name,cb),off:name=>listeners.delete(name)};
  for(const [,id] of readFileSync(file,'utf8').matchAll(/from ['"]([^'"]+)['"]/g)) {
    if(id.endsWith('/use-store'))dependencies[id]={__esModule:true,default:()=>store};
    if(id.endsWith('/use-utils'))dependencies[id]={__esModule:true,default:()=>({formatResponseListTimeZoneString:rows=>rows})};
    if(id.endsWith('/store.type')||id.endsWith('/store.type.ts'))dependencies[id]={BK_LOG_STORAGE:{BK_BIZ_ID:'biz'}};
    if(id.endsWith('/use-locale'))dependencies[id]={t:key=>key};
    if(id.endsWith('/authority-map'))dependencies[id]={};
    if(id.endsWith('/tenant-manager'))dependencies[id]={tenantManager};
  }
  dependencies['@/app/state/domains/application-store']={useApplicationStore:()=>({...store.state})};
  const component=loadTypeScript(file,dependencies,{jsx:ts.JsxEmit.ReactJSX,jsxImportSource:'vue'}).default;
  const render=component.setup({indexSetId:'900102',isAllowedCreate:true,isAllowedDownload:true,paginationConfig:{limit:10,limitList:[10,20]}},{emit:(...args)=>events.push(args)});
  function search(type,node) {if(node?.type===type)return node;for(const child of [node?.props?.children].flat(Infinity)){if(!child||typeof child!=='object')continue;const result=search(type,child);if(result)return result;}return null;}
  const find=type=>search(type,render());
  return {calls,events,lifecycle,listeners,find,setRows:value=>{rows=value;},task};
}

test('client log list preserves baseline requests, creator labels, filters, paging, clone/view and polling cleanup',async()=>{
  const outcomes=[];
  for(const file of files) {
    const timers=new Map();let serial=0;
    const oldSet=globalThis.setTimeout,oldClear=globalThis.clearTimeout;
    globalThis.setTimeout=(fn,ms)=>{const id=++serial;timers.set(id,{fn,ms});return id;};
    globalThis.clearTimeout=id=>timers.delete(id);
    try {
      const f=fixture(file);f.lifecycle.mount();await settle();
      assert.equal(f.find('fixture-table').props.createdBys[0].text,'Fixture User');
      assert.equal(f.find('fixture-table').props.data[0].id,71);
      f.find('fixture-table').props.onFilterChange({status:[4],created_by:['fixture-user']});await settle();
      assert.equal(f.calls.at(-2)[1].query.status,4);
      f.find('fixture-table').props.onPageChange(2);await settle();
      assert.equal(f.calls.at(-2)[1].query.page,2);
      f.find('fixture-table').props.onCloneTask(f.task);
      assert.equal(f.find('fixture-slider').props.operateType,'clone');
      assert.equal(f.find('fixture-slider').props.logData.id,71);
      f.find('fixture-slider').props.onCancelSlider();
      assert.equal(f.find('fixture-slider').props.showSlider,false);
      f.find('fixture-table').props.onViewTask(f.task);
      assert.equal(f.find('fixture-slider').props.operateType,'view');
      f.setRows([{...f.task,status:1}]);f.find('fixture-table').props.onFilterChange({status:[],created_by:[]});await settle();
      assert.ok([...timers.values()].some(timer=>timer.ms===30000));
      f.lifecycle.unmount();assert.equal(timers.size,0);assert.equal(f.listeners.size,0);
      outcomes.push({calls:f.calls,events:f.events});
    } finally {globalThis.setTimeout=oldSet;globalThis.clearTimeout=oldClear;}
  }
  assert.deepEqual(outcomes[1],outcomes[0]);
});
