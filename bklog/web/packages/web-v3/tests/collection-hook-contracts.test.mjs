import { baselineUrl } from '../tools/source-baseline.mjs';
/* Copyright (C) 2021 THL A29 Limited, a Tencent company.
 * 蓝鲸智云PaaS平台 (BlueKing PaaS), MIT License. */
import {test} from 'node:test';
import assert from 'node:assert/strict';
import {effectScope,reactive,watch,nextTick} from 'vue';
import {loadTypeScript} from './helpers/load-typescript.mjs';
import {createServiceFixture} from './helpers/service-fixture.mjs';
const root=new URL('../',import.meta.url);
const authority=loadTypeScript(new URL('src/shared/lib/authority-map.ts',root));
const sourceCollected=loadTypeScript(baselineUrl('mixins/collected-items-mixin.js'),{'../common/authority-map':authority}).default;
const sourceStorage=loadTypeScript(baselineUrl('mixins/storage-mixin.js'),{
  '../common/authority-map':authority,'@/common/collector-api-error':{showClusterSelectError(){}},
}).default;
const clone=value=>JSON.parse(JSON.stringify(value));
const settle=async()=>{await nextTick();await nextTick();await Promise.resolve();};
function collectedHarness(native,{count=1,page=2,allowed=true,routeName='collection-item'}={}) {
  const calls=[];
  const store={dispatch:async(name,payload)=>{calls.push(['dispatch',name,clone(payload)]);return{isAllowed:allowed,data:{apply_url:'/fixture-authorize'}};},commit:(...args)=>calls.push(['commit',...args])};
  const http={request:async(...args)=>{calls.push(['request',...clone(args)]);return{result:true};}};
  const model=reactive({spaceUid:'fixture-space',isAllowedCreate:allowed,isTableLoading:false,collectProject:{},collectList:Array.from({length:count},()=>({})),pagination:{current:page,limit:10},
    leaveCurrentPage:(row,op)=>calls.push(['navigate',clone(row),op]),requestData:()=>calls.push(['reload']),stopStatusPolling:()=>calls.push(['stop-polling']),$store:store,$route:{name:routeName},$http:http,$t:s=>s});
  let hook;
  if(native) {
    const {useCollectedItems}=loadTypeScript(new URL('src/features/collection/composables/use-collected-items.ts',root),{
      'vue-router':{useRoute:()=>model.$route},'@/platform/services':{ServicesInstance:createServiceFixture(http.request)},'@/shared/composables/use-store':()=>store,'@/shared/composables/use-locale':()=>({t:s=>s}),'@/shared/lib/authority-map':authority,
    });hook=useCollectedItems(()=>model);
  }else{Object.assign(model,sourceCollected.data.call(model));hook=Object.fromEntries(Object.entries(sourceCollected.methods).map(([name,method])=>[name,method.bind(model)]));Object.assign(model,hook);}
  return{model,hook,calls};
}
const fullRow={collector_config_id:1,index_set_id:2,table_id:'fixture.table',bkdata_index_set_ids:[],permission:Object.fromEntries(Object.values(authority).map(key=>[key,true])),status:'success',is_active:true};
const operations=['add','view','status','search','edit','field','start','stop','delete','clone','storage','clean','masking','report'];
test('collection permissions, disabled conditions and navigation match V2 for every operation',async()=>{
  for(const operation of operations) for(const variant of ['allowed','denied','terminated','inactive','no-table']) {
    const row=clone(fullRow);
    if(variant==='denied')row.permission={};
    if(variant==='terminated')row.status='terminated';
    if(variant==='inactive')row.is_active=false;
    if(variant==='no-table')delete row.table_id;
    const old=collectedHarness(false,{allowed:variant!=='denied'}),current=collectedHarness(true,{allowed:variant!=='denied'});
    assert.equal(current.hook.getOperatorCanClick(row,operation),old.hook.getOperatorCanClick(row,operation),`${operation}/${variant}`);
    assert.equal(current.hook.getDisabledTipsMessage(row,operation),old.hook.getDisabledTipsMessage(row,operation),`${operation}/${variant}`);
    await old.hook.operateHandler(row,operation);await current.hook.operateHandler(row,operation);
    assert.deepEqual(current.calls,old.calls,`${operation}/${variant}`);
    assert.equal(current.model.isTableLoading,old.model.isTableLoading);
  }
});
test('deleting a created resource preserves last-page correction and status polling order',async()=>{
  for(const [count,page] of [[1,2],[1,1],[2,2]]) {
    const old=collectedHarness(false,{count,page}),current=collectedHarness(true,{count,page});
    old.hook.requestDeleteCollect(fullRow);current.hook.requestDeleteCollect(fullRow);await settle();
    assert.deepEqual(current.calls,old.calls);
    assert.deepEqual(current.model.pagination,old.model.pagination);
    old.hook.handleLimitChange(20);current.hook.handleLimitChange(20);
    await old.hook.checkCreateAuth();await current.hook.checkCreateAuth();
    assert.deepEqual(current.calls,old.calls);
  }
});
const clusters=[
 {storage_cluster_id:1,is_platform:false,permission:{},setup_config:{retention_days_default:7,retention_days_max:30}},
 {storage_cluster_id:2,is_platform:true,enable_hot_warm:true,permission:{[authority.MANAGE_ES_SOURCE_AUTH]:true},setup_config:{retention_days_default:14,retention_days_max:30,number_of_replicas_default:2,number_of_replicas_max:5,es_shards_default:3,es_shards_max:10}},
];
function storageHarness(native,edit=false) {
  const calls=[],scope=effectScope();
  const store={state:{spaceUid:'fixture-space'},dispatch:async(...args)=>{calls.push(['dispatch',...clone(args)]);return{data:{apply_url:'/fixture-authorize'}};}};
  const router={resolve:arg=>{calls.push(['resolve',clone(arg)]);return{href:'/fixture-clusters'};}};
  const http={request:async(...args)=>{calls.push(['request',...clone(args)]);return{data:clone(clusters)};}};
  const model=reactive({bkBizId:900001,curCollect:{data_link_id:3},clusterType:'es',formData:{storage_cluster_id:'',allocation_min_days:'0',retention:'42',storage_replies:4,es_shards:6},storageList:[],clusterList:[],exclusiveList:[],selectedStorageCluster:{setup_config:{}},editStorageClusterID:edit?2:'',replicasMax:0,shardsMax:1,customRetentionDay:'',customHotDataDay:'',retentionDaysList:[],hotDataDaysList:[],globalsData:{storage_duration_time:[1,7,14,30,60].map(id=>({id,name:`${id}天`}))},basicLoading:false,
    $el:{click:()=>calls.push(['close-dropdown'])},messageWarn:message=>calls.push(['warn',message]),messageError:message=>calls.push(['error',message]),$http:http,$store:store,$router:router,$t:s=>s,$nextTick:nextTick});
  let hook;
  if(native) {
    const {useStorageClusterForm}=loadTypeScript(new URL('src/features/collection/composables/use-storage-cluster-form.ts',root),{
      'vue-router':{useRouter:()=>router},'@/platform/services':{ServicesInstance:createServiceFixture(http.request)},'@/shared/composables/use-store':()=>store,'@/shared/composables/use-locale':()=>({t:s=>s}),'@/shared/lib/authority-map':authority,'@/shared/lib/collector-api-error':{showClusterSelectError:error=>calls.push(['storage-error',error])},
    });hook=scope.run(()=>useStorageClusterForm(()=>model));hook.startStorageWatching();
  }else{
    hook=Object.fromEntries(Object.entries(sourceStorage.methods).map(([name,method])=>[name,method.bind(model)]));Object.assign(model,hook);
    scope.run(()=>{watch(()=>model.formData.storage_cluster_id,(...args)=>sourceStorage.watch['formData.storage_cluster_id'].handler.apply(model,args));watch(()=>model.formData.allocation_min_days,(...args)=>sourceStorage.watch['formData.allocation_min_days'].apply(model,args));});
  }
  return{model,hook,calls,scope};
}
const storageSnapshot=model=>clone(Object.fromEntries(['formData','storageList','clusterList','exclusiveList','selectedStorageCluster','replicasMax','shardsMax','customRetentionDay','customHotDataDay','retentionDaysList','hotDataDaysList','basicLoading'].map(key=>[key,model[key]])));
for(const edit of [false,true]) test(`storage selection and expiry validation match V2: edit=${edit}`,async()=>{
  const old=storageHarness(false,edit),current=storageHarness(true,edit);
  const priorWindow=globalThis.window,priorDocument=globalThis.document;
  globalThis.window={open(){}};globalThis.document={body:{click(){}}};
  try{
    await old.hook.getStorage();await current.hook.getStorage();
    old.model.formData.storage_cluster_id=2;current.model.formData.storage_cluster_id=2;await settle();
    assert.deepEqual(current.calls,old.calls);assert.deepEqual(storageSnapshot(current.model),storageSnapshot(old.model));
    if(edit)assert.equal(current.model.formData.retention,'42');
    for(const input of ['15','60','0','invalid','-1']) {
      old.hook.enterCustomDay(input,'retention');current.hook.enterCustomDay(input,'retention');await settle();
      assert.deepEqual(current.calls,old.calls);assert.deepEqual(storageSnapshot(current.model),storageSnapshot(old.model));
    }
    old.model.formData.allocation_min_days='100';current.model.formData.allocation_min_days='100';await settle();
    assert.deepEqual(current.calls,old.calls);assert.deepEqual(storageSnapshot(current.model),storageSnapshot(old.model));
    old.hook.changeCopyNumber('');current.hook.changeCopyNumber('');old.hook.changeShardsNumber('');current.hook.changeShardsNumber('');
    await old.hook.applySearchAccess(clusters[1]);await current.hook.applySearchAccess(clusters[1]);
    assert.deepEqual(current.calls,old.calls);assert.deepEqual(storageSnapshot(current.model),storageSnapshot(old.model));
  }finally{old.scope.stop();current.scope.stop();globalThis.window=priorWindow;globalThis.document=priorDocument;}
});
