/* Copyright (C) 2021 THL A29 Limited, a Tencent company.
 * 蓝鲸智云PaaS平台 (BlueKing PaaS), MIT License. */
import {test} from 'node:test';
import assert from 'node:assert/strict';
import * as Vue from 'vue';
import {routerKey,routeLocationKey,createRouter,createMemoryHistory} from 'vue-router';
import {loadTypeScript} from './helpers/load-typescript.mjs';
const hostModule=loadTypeScript(new URL('../src/platform/embedding/host-router.ts',import.meta.url));
const {createMonitorHostRouter}=hostModule;
const {asSourceRouter}=loadTypeScript(new URL('../src/platform/routing/source-router.ts',import.meta.url));
function hostRouter() {
  const route={query:{indexId:'900104',spaceUid:'fixture',opaque:['a',null]},params:{extra:'keep'}};
  return{currentRoute:route,calls:[],prefix:'#/',replace(location){this.calls.push(location);Object.assign(route,location);},push(location){this.calls.push(location);Object.assign(route,location);},resolve(){return{href:this.prefix+'fixture'};}};
}
test('host router retains unknown parameters, host ownership and Vue3 reactive contracts',async()=>{
 const host=hostRouter(),bridge=createMonitorHostRouter(host);
 assert.deepEqual(bridge.router.currentRoute.value.query,host.currentRoute.query);
 assert.equal(bridge.router.resolve({}).href,'#/fixture');
 const seen=[];const stop=Vue.watch(()=>bridge.route.query,query=>seen.push(query));
 const query={...host.currentRoute.query,indexId:'900102',keyword:'fixture'};
 await bridge.router.replace({query,params:{extra:'keep',legacy:'retained'}});await Vue.nextTick();
 assert.deepEqual(host.calls,[{query,params:{extra:'keep',legacy:'retained'}}]);
 assert.deepEqual(bridge.route.query,query);assert.equal(bridge.route.params.legacy,'retained');assert.equal(seen.length,1);stop();
});
test('host asynchronous navigation preserves settlement and original rejection',async()=>{
 const host=hostRouter(),failure=new Error('host navigation rejected');
 host.replace=async()=>{throw failure;};
 const bridge=createMonitorHostRouter(host),before=bridge.route.query;
 await assert.rejects(bridge.router.replace({query:{indexId:'other'}}),error=>error===failure);
 assert.equal(bridge.route.query,before);
});
test('source router preserves live native routing and caches its adapter',async()=>{
 const router=createRouter({history:createMemoryHistory(),routes:[{path:'/cluster/:id',name:'cluster',component:{}}]});
 const source=asSourceRouter(router);assert.equal(asSourceRouter(router),source);
 await source.push({name:'cluster',params:{id:'5'},query:{unknown:'keep'}});
 assert.equal(source.currentRoute.params.id,'5');assert.equal(source.currentRoute.query.unknown,'keep');
 await source.replace({name:'cluster',params:{id:'6'}});assert.equal(source.currentRoute.params.id,'6');
});
test('legacy Monitor constructor mounts a configured Vue3 app, updates host props and destroys once',()=>{
 let app,root,configured=0,mounts=0,unmounts=0;
 const vm={$el:{tagName:'DIV'},$refs:{componentRef:{fixture:true}}};
 const {createMonitorApplication}=loadTypeScript(new URL('../src/platform/embedding/monitor-application.ts',import.meta.url),{
  './host-router':hostModule,
  'vue-router': { routerKey, routeLocationKey },
  vue:{...Vue,createApp:options=>{root=options;app={config:{globalProperties:{}},provided:new Map(),provide(key,value){this.provided.set(key,value);},mount(){mounts++;return vm;},unmount(){unmounts++;}};return app;}},
 });
 const store={state:{fixture:true}},i18n={locale:'fixture',t(key){return`${this.locale}:${key}`;}};
 const feedback={messageSuccess:()=>{},messageError:()=>{},messageInfo:()=>{},messageWarn:()=>{},$bkInfo:()=>({close(){}})};
 const Runtime=createMonitorApplication({configure(){configured++;},store,i18n,feedback});
 const host=hostRouter();Runtime.prototype.$router=host;Runtime.prototype.$route=host.currentRoute;
 let message='first';const component={props:['message'],render(){return Vue.h('p',this.message);}};
 const instance=new Runtime({render:h=>h(component,{ref:'componentRef',props:{message},attrs:{id:'fixture-host'}})});
 assert.equal(instance.$t('label'),'fixture:label');assert.equal(instance.$store,store);
 for(const [name,service] of Object.entries(feedback)) assert.equal(instance[name],service,`${name} is available before mount`);
 assert.equal(instance.$mount('#fixture'),instance);instance.$mount('#fixture');
 assert.equal(configured,1);assert.equal(mounts,1);assert.deepEqual(root.compatConfig,{MODE:3});
 assert.equal(app.provided.get(routerKey).currentRoute.value,app.provided.get(routeLocationKey));
 assert.equal(root.render().props.message,'first');assert.equal(root.render().props.id,'fixture-host');
 message='second';instance.$forceUpdate();assert.equal(root.render().props.message,'second');
 assert.equal(instance.$refs.componentRef.fixture,true);assert.equal(instance.$el,vm.$el);
 instance.$destroy();instance.$destroy();assert.equal(unmounts,1);assert.equal(instance._isDestroyed,true);
 assert.deepEqual(instance.$refs,{});instance.$forceUpdate();assert.equal(mounts,1);
});
