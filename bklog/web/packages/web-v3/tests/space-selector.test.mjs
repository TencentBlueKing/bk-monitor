import { baselineUrl } from '../tools/source-baseline.mjs';
/* Copyright (C) 2021 THL A29 Limited, a Tencent company.
 * 蓝鲸智云PaaS平台 (BlueKing PaaS), MIT License. */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { ref } from 'vue';
import { loadTypeScript } from './helpers/load-typescript.mjs';
const constants = loadTypeScript(new URL('../src/app/state/constant.ts', import.meta.url), {
  '@/platform/i18n/i18n':{t:s=>s},
});
const {useSpaceSelector}=loadTypeScript(new URL('../src/shared/composables/use-space-selector.ts', import.meta.url), {
  '@/shared/composables/use-locale':()=>({t:s=>s}), '@/app/state/constant':constants,
});
const source=loadTypeScript(baselineUrl('mixins/space-selector-mixin.js'), {
  '@/store/constant':constants,
}).default;
const h=(type,data,children)=>({type,data,children});
const item={bk_biz_id:'fixture-space',is_use:true,space_full_code_name:'fixture',space_type_name:'business',tags:[{id:'bkcc',name:'业务'}]};
for(const selected of [false,true]) {
  test(`space option renders and toggles exactly as V2: selected=${selected}`,()=>{
    const original={...source.data(),visibleBkBiz:selected?[item.bk_biz_id]:[],$t:s=>s};
    for(const [name,fn] of Object.entries(source.methods)) original[name]=fn.bind(original);
    const ids=ref([...original.visibleBkBiz]);
    const hook=useSpaceSelector(ids);
    const oldTree=original.virtualscrollSpaceList(item,h),newTree=hook.virtualscrollSpaceList(item,h);
    assert.deepEqual({...newTree,data:{...newTree.data,on:undefined}},{...oldTree,data:{...oldTree.data,on:undefined}});
    let stopped=0;
    oldTree.data.on.click({stopPropagation(){stopped++;}});
    newTree.data.on.click({stopPropagation(){stopped++;}});
    assert.equal(stopped,2);
    assert.deepEqual(ids.value,original.visibleBkBiz);
  });
}
test('single-space custom selection keeps the caller override and hides use marks',()=>{
  const selected=[];
  const hook=useSpaceSelector(ref([]),{spaceMultiple:false,isUseMark:false,onSelect:id=>selected.push(id)});
  const tree=hook.virtualscrollSpaceList(item,h);
  assert.equal(tree.data.class,'space-code-option ');
  assert.equal(tree.children[0].children[0],false);
  assert.equal(tree.children[1].children[1],false);
  tree.data.on.click({stopPropagation(){}});
  assert.deepEqual(selected,[item.bk_biz_id]);
});
