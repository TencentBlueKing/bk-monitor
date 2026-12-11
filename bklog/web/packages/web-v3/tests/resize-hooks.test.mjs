import { baselineUrl } from '../tools/source-baseline.mjs';
/* Copyright (C) 2021 THL A29 Limited, a Tencent company.
 * 蓝鲸智云PaaS平台 (BlueKing PaaS), MIT License. */
import {test} from 'node:test';
import assert from 'node:assert/strict';
import {effectScope} from 'vue';
import {loadTypeScript} from './helpers/load-typescript.mjs';
const {useDimensionResize}=loadTypeScript(new URL('../src/shared/composables/use-dimension-resize.ts',import.meta.url));
const SourceDrag=loadTypeScript(baselineUrl('mixins/class-drag-mixin.ts'),{
  'vue-property-decorator':{Vue:class {},Component:target=>target},
}).default;
const sourceIntro=loadTypeScript(baselineUrl('mixins/drag-mixin.js')).default;
let commits=[];
const {useIntroResize}=loadTypeScript(new URL('../src/shared/composables/use-intro-resize.ts',import.meta.url),{
  './use-store':()=>({commit:name=>commits.push(name)}),
});
class TrackedWindow extends EventTarget {
  handlers=new Set();
  addEventListener(name,listener,options){this.handlers.add(listener);super.addEventListener(name,listener,options);}
  removeEventListener(name,listener){this.handlers.delete(listener);super.removeEventListener(name,listener);}
}
const event=(type,x,y)=>Object.assign(new Event(type),{screenX:x,screenY:y});

for(const axis of ['dragX','dragY']) for(const delta of [-500,50,500]) {
  test(`editor resize matches V2 clamping and stop behavior: ${axis} ${delta}`,()=>{
    const previous=globalThis.window;globalThis.window=new TrackedWindow();
    const scope=effectScope();
    try {
      const old=new SourceDrag(),hook=scope.run(()=>useDimensionResize());
      old.collectHeight=300;old.collectWidth=300;hook.collectHeight.value=300;hook.collectWidth.value=300;
      old.dragMoving=old.dragMoving.bind(old);old.dragStop=old.dragStop.bind(old);
      old.dragBegin(event('mousedown',100,100),axis);hook.dragBegin(event('mousedown',100,100),axis);
      window.dispatchEvent(event('mousemove',100+delta,100+delta));
      for(const name of ['collectHeight','collectWidth','isChanging','currentScreenX','currentScreenY','currentBoxHeight','currentBoxWidth','currentDragType']) assert.equal(hook[name].value,old[name],name);
      old.dragStop();hook.dragStop();assert.equal(window.handlers.size,0);
      hook.dragBegin(event('mousedown',100,100),axis);assert.equal(window.handlers.size,2);
      scope.stop();assert.equal(window.handlers.size,0);
    } finally {scope.stop();globalThis.window=previous;}
  });
}
test('intro pane keeps right-edge direction, configurable bounds, chart notification and unmount cleanup',()=>{
  const previous=globalThis.window;globalThis.window=new TrackedWindow();
  const scope=effectScope();commits=[];
  try {
    const old={...sourceIntro.data(),$store:{commit:name=>commits.push(name)}};
    for(const [name,method] of Object.entries(sourceIntro.methods)) old[name]=method.bind(old);
    const hook=scope.run(()=>useIntroResize());
    old.maxIntroWidth=720;hook.maxIntroWidth.value=720;
    old.dragBegin(event('mousedown',100,100));hook.dragBegin(event('mousedown',100,100));
    for(const x of [-400,120,800]) {
      window.dispatchEvent(event('mousemove',x,100));
      assert.equal(hook.introWidth.value,old.introWidth);
      assert.equal(hook.isDraging.value,old.isDraging);
    }
    window.dispatchEvent(event('mouseup',800,100));
    assert.deepEqual(commits,['updateChartSize','updateChartSize']);assert.equal(window.handlers.size,0);
    hook.dragBegin(event('mousedown',100,100));scope.stop();
    assert.equal(window.handlers.size,0);assert.equal(commits.length,2);
  } finally {scope.stop();globalThis.window=previous;}
});
