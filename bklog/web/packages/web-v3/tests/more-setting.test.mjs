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
import { effectScope, reactive } from 'vue';
import { loadScriptSetup } from './helpers/load-script-setup.mjs';

const root = new URL('../src/features/retrieval/workbench/sub-bar/', import.meta.url);

function nodesOfType(node, type) {
  if (Array.isArray(node)) return node.flatMap(child => nodesOfType(child, type));
  if (!node || typeof node !== 'object') return [];
  return node.type === type ? [node] : nodesOfType(node.children, type);
}

test('more menu initializes from hydrated Pinia state and hides for union queries', () => {
  const state = reactive({
    isExternal: false,
    isSceneMode: false,
    isUnionSearch: false,
    spaceUid: 'fixture-space',
    bkBizId: '1',
    indexId: '2',
    indexItem: { ids: ['2'], isUnionIndex: false },
    storage: {},
    indexSetFieldConfig: { clustering_config: { is_active: false } },
    storeIsShowClusterStep: false,
    isShowMaskingTemplate: false,
  });
  const item = { index_set_id: '2', scenario_id: 'log', collector_scenario_id: 'container', collector_config_id: 3 };
  const routes = [], opened = [];
  const bindings = {
    useApplicationStore: () => state,
    useRetrieveStore: () => ({ $state: { flatIndexSetList: [item], indexSetList: [item] } }),
    useRoute: () => ({ params: { indexId: state.indexId } }),
    useRouter: () => ({
      resolve(route) {
        routes.push(route);
        return { href: '/detail' };
      },
    }),
    window: { open: (...args) => opened.push(args) },
    useLocale: () => ({ $t: key => key }),
    isFeatureToggleOn: () => false,
  };
  const MoreSetting = loadScriptSetup(new URL('more-setting.vue', root), bindings, { inlineTemplate: true });
  const bar = loadScriptSetup(
    new URL('index.vue', root),
    { ...bindings, MoreSetting, RetrieveType: { Normal: 'normal', Scene: 'scene' } },
    { inlineTemplate: true },
  );
  const scope = effectScope();
  try {
    const renderBar = scope.run(() => bar.setup({}, { emit() {} }));
    const menus = () => nodesOfType(renderBar({}, []), MoreSetting);
    assert.equal(menus().length, 1);
    const renderMenu = scope.run(() => MoreSetting.setup({}, { emit() {} }));
    const popup = () => renderMenu({}, []);
    assert.equal(popup().props.visible, false);
    popup().props.onVisibleChange(true);
    assert.equal(popup().props.visible, true);
    const items = nodesOfType(popup().children.content(), 'li');
    assert.deepEqual(items.map(node => [node.key, node.children]), [['logInfo', '采集详情']]);
    items[0].props.onClick();
    assert.equal(popup().props.visible, false);
    assert.deepEqual(routes, [{
      name: 'manage-collection',
      params: { indexSetId: '2', collectorId: 3 },
      query: { spaceUid: 'fixture-space', bizId: '1' },
    }]);
    assert.deepEqual(opened, [['/detail', '_blank', 'noopener']]);

    state.isUnionSearch = true;
    assert.equal(menus().length, 0);
    state.isUnionSearch = false;
    assert.equal(menus().length, 1);
  } finally {
    scope.stop();
  }
});
