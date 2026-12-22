/* Copyright (C) 2021 THL A29 Limited, a Tencent company.
 * 蓝鲸智云PaaS平台 (BlueKing PaaS), MIT License. */
import {test} from 'node:test';
import assert from 'node:assert/strict';
import {ref} from 'vue';
import {loadTypeScript} from './helpers/load-typescript.mjs';
const {useUserConfiguration}=loadTypeScript(new URL('../src/shared/composables/use-user-configuration.ts',import.meta.url));
test('configuration hook preserves create-on-missing, saved identifier and update failure behavior',async()=>{
 const calls=[],storeId=ref('');
 const services={list:async(...args)=>{calls.push(['list',...args]);return[];},create:async(...args)=>{calls.push(['create',...args]);return{id:'fixture-id'};},update:async(...args)=>{calls.push(['update',...args]);return true;}};
 const hook=useUserConfiguration(services,storeId);
 assert.equal(await hook.handleGetUserConfig('fixture-key'),undefined);
 assert.equal(storeId.value,'fixture-id');
 assert.deepEqual(calls[1],['create',{key:'fixture-key',value:'""'},{reject403:true}]);
 assert.equal(await hook.handleSetUserConfig('fixture-key','900001','fallback-id'),true);
 assert.deepEqual(calls[2],['update','fixture-id',{value:'900001'},{reject403:true}]);
 services.update=async()=>{throw new Error('fixture failure');};
 assert.equal(await hook.handleSetUserConfig('fixture-key','900001'),false);
});
test('configuration hook reads saved JSON without manufacturing a backend operation',async()=>{
 let creations=0;
 const hook=useUserConfiguration({list:async()=>[{id:'saved-id',value:'{"spaceUid":"fixture"}'}],create:async()=>{creations++;return{id:'new-id'};},update:async()=>true},ref(''));
 assert.deepEqual(await hook.handleGetUserConfig('fixture'),{spaceUid:'fixture'});
 assert.equal(hook.storeId.value,'saved-id');assert.equal(creations,0);
});
