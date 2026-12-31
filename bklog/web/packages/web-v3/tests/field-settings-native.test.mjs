import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as Vue from 'vue';
import { renderToString } from 'vue/server-renderer';
import { loadScriptSetup } from './helpers/load-script-setup.mjs';
import { loadTypeScript } from './helpers/load-typescript.mjs';
import { OverlayRegistry, shouldHideOnOutsideClick } from '../src/shared/global/overlay/overlay-registry.js';
import * as overlayLayers from '../src/shared/global/overlay/z-index-manager.js';
const { toWorkerMessage } = loadTypeScript(new URL('../src/shared/lib/worker-message.ts', import.meta.url), {
  vue: Vue,
});
const root = new URL('../src/features/retrieval/workbench/result-comp/', import.meta.url);
const fields = [
  { field_name: 'log', field_type: 'text', query_alias: 'Message', field_alias: '正文', es_doc_values: false },
  { field_name: 'level', field_type: 'keyword', es_doc_values: true },
  { field_name: 'host', field_alias: '节点', field_type: 'keyword', es_doc_values: true },
  { field_name: 'virtual', field_type: '__virtual__', es_doc_values: true },
  { field_name: 'flat', field_type: 'flattened', es_doc_values: true },
];
const store = {
  state: { storage: {}, globals: { fieldTypeMap: { keyword: { color: 'red', icon: 'test-icon' } } } },
  getters: { filteredFieldList: fields },
};
const fieldDisplay = loadTypeScript(new URL('../src/shared/lib/field-display.ts', import.meta.url));
const { buildDisplayFieldAliasMap, getFieldDisplayName, getFieldLabel, getFieldMatch, matchesField } = fieldDisplay;
const bindings = {
  ...fieldDisplay,
  useStore: () => store,
  useLocale: () => ({ $t: (value) => value }),
  getRegExp: (value) => new RegExp(value, 'i'),
  BK_LOG_STORAGE: { TEXT_ELLIPSIS_DIR: 'dir' },
  toWorkerMessage,
  overlayRegistry: new OverlayRegistry(),
  random: () => String(Math.random()),
  mapGetters: () => ({}),
};
function setup(file, props) {
  const component = loadScriptSetup(new URL(file, root), bindings);
  const scope = Vue.effectScope();
  let exposed;
  const model = scope.run(() =>
    component.setup(Vue.reactive(props), {
      expose: (value) => {
        exposed = value;
      },
    }),
  );
  return { model, scope, exposed };
}
test('field draft initializes ordered metadata, searches aliases and supports add/remove/all/clear', () => {
  const { model, scope } = setup('update/field-setting.vue', { initData: ['level', 'log'] });
  assert.deepEqual(
    model.shadowVisible.value.map((field) => field.field_name),
    ['level', 'log'],
  );
  assert.equal(model.shadowVisible.value[1].first_name, 'Message');
  model.searchKeyword.value = '节点';
  assert.equal(model.shadowTotal.value[0]?.first_name, '节点');
  assert.equal(model.shadowTotal.value[0]?.query_alias, undefined);
  model.searchKeyword.value = 'host';
  assert.deepEqual(
    model.shadowTotal.value.map((field) => field.field_name),
    ['host'],
  );
  model.addField(model.shadowTotal.value[0]);
  assert.equal(model.shadowVisible.value.length, 3);
  const previous = globalThis.Element;
  class TestElement {
    hasAttribute() {
      return true;
    }
  }
  globalThis.Element = TestElement;
  try {
    model.deleteField({ target: new TestElement() }, null, 0);
    assert.equal(model.shadowVisible.value.length, 3);
    model.deleteField({ target: null }, null, 0);
    assert.equal(model.shadowVisible.value.length, 2);
  } finally {
    if (previous === undefined) delete globalThis.Element;
    else globalThis.Element = previous;
  }
  scope.stop();
});
test('field draft add-all excludes virtual fields and clearing never mutates source metadata', () => {
  const { model, scope } = setup('update/field-setting.vue', { initData: [] });
  model.addAllField();
  assert.ok(!model.shadowVisible.value.some((field) => field.field_type === '__virtual__'));
  model.deleteAllField();
  assert.deepEqual(model.shadowVisible.value, []);
  assert.equal(fields.length, 5);
  scope.stop();
});
test('sort draft preserves order, metadata and direction; clearing uses V2 empty-string semantics', () => {
  const { model, scope } = setup('update/table-sort.vue', { initData: [['level', 'desc']], shouldRefresh: false });
  assert.deepEqual(model.shadowSort.value, [['level', 'desc']]);
  assert.ok(model.selectList.value.find((field) => field.field_name === 'level').disabled);
  assert.ok(!model.selectList.value.some((field) => ['__virtual__', 'flattened'].includes(field.field_type)));
  model.addTableItem();
  const entry = model.sortList.value[1];
  model.updateSortValue(entry.sorts, 0, 'host');
  model.updateSortValue(entry.sorts, 1, 'asc');
  assert.deepEqual(model.shadowSort.value, [
    ['level', 'desc'],
    ['host', 'asc'],
  ]);
  model.updateSortValue(entry.sorts, 1, undefined);
  assert.deepEqual(entry.sorts, ['host', '']);
  assert.equal(model.shadowSort.value.length, 1);
  model.deleteTableItem(model.sortList.value[0].key);
  assert.deepEqual(model.shadowSort.value, []);
  scope.stop();
});
for (const prefix of ['', 'update/'])
  test(`${prefix || 'classic/'}config actions clone Vue3 proxies and preserve operation payload`, async () => {
    const component = loadScriptSetup(new URL(`${prefix}fields-setting-operate.vue`, root), bindings);
    const original = Vue.reactive({
      id: 17,
      name: 'test',
      index: 2,
      display_fields: ['log'],
      sort_list: [['level', 'desc']],
    });
    const events = [];
    let focused = 0;
    await component.methods.emitOperate.call(
      {
        configItem: original,
        nameStr: 'renamed',
        $emit: (...args) => events.push(args),
        $nextTick: (fn) => fn(),
        $refs: {
          inputRef: {
            focus() {
              focused++;
            },
          },
        },
      },
      'edit',
    );
    assert.equal(events[0][0], 'operateChange');
    assert.equal(events[0][1], 'edit');
    assert.equal(events[0][2].id, 17);
    assert.equal(events[0][2].editStr, 'test');
    assert.notEqual(events[0][2], original);
    assert.deepEqual(events[0][2].display_fields, ['log']);
    assert.equal(focused, prefix ? 1 : 0);
  });
test('current field settings caches native reactive drafts without structured-clone errors', async () => {
  const component = loadScriptSetup(new URL('update/fields-setting.vue', root), bindings);
  const vm = {
    isTemplateConfig: false,
    localVisibleFields: ['log'],
    shadowVisible: Vue.reactive(['log']),
    shadowSort: Vue.reactive([['level', 'desc']]),
    initShadowFields() {},
  };
  await component.methods.initRequestConfigListShow.call(vm);
  assert.deepEqual(vm.cachedVisibleFields, ['log']);
  assert.deepEqual(vm.cachedSortFields, [['level', 'desc']]);
  assert.notEqual(vm.cachedSortFields, vm.shadowSort);
});
test('shared popovers allocate an overlay layer without requiring the removed UI library global', () => {
  const registry = new OverlayRegistry();
  const { default: Popover } = loadTypeScript(new URL('../src/shared/global/pop-instance-util.ts', import.meta.url), {
    vue: Vue,
    'lodash-es': { debounce: (fn) => fn },
    'tippy.js': () => {},
    './overlay/overlay-registry': { overlayRegistry: registry },
    './overlay/z-index-manager.js': overlayLayers,
    './pop-instance-util.scss': {},
  });
  let canShow = true;
  const pop = new Popover({ refContent: 'fixture', onShowFn: () => canShow });
  const previous = globalThis.window;
  delete globalThis.window;
  try {
    const first = pop.getDefaultOption();
    const second = pop.getDefaultOption();
    const layers = [];
    const instance = { popper: { style: {} }, setProps: options => layers.push(options.zIndex) };
    first.onShow(instance);
    second.onShow(instance);
    assert.ok(layers[1] > layers[0]);
    assert.equal(instance.popper.style.zIndex, String(layers[1]));
    canShow = false;
    assert.equal(second.onShow(instance), false);
    assert.equal(layers.length, 2);
    canShow = true;
    globalThis.window = { __bk_zIndex_manager: { nextZIndex: () => 9001 } };
    pop.getDefaultOption().onShow(instance);
    assert.equal(layers.at(-1), 9001);
  } finally {
    if (previous === undefined) delete globalThis.window;
    else globalThis.window = previous;
  }
});
test('shared popover merges retain lifecycle order, veto and reference positioning callback', () => {
  const registry = new OverlayRegistry();
  const { default: Popover } = loadTypeScript(new URL('../src/shared/global/pop-instance-util.ts', import.meta.url), {
    vue: Vue,
    'lodash-es': { debounce: (fn) => fn },
    'tippy.js': () => {},
    './overlay/overlay-registry': { overlayRegistry: registry },
    './overlay/z-index-manager.js': overlayLayers,
    './pop-instance-util.scss': {},
  });
  const events = [];
  const rect = () => ({ width: 10, height: 20 });
  const pop = new Popover({
    refContent: 'fixture',
    onHiddenFn: () => {
      events.push('owner');
      return false;
    },
    tippyOptions: { onHide: () => events.push('custom'), getReferenceClientRect: rect, zIndex: 123 },
  });
  const merged = pop.getMergeTippyOptions();
  assert.equal(merged.onHide(), false);
  assert.deepEqual(events, ['custom', 'owner']);
  assert.equal(merged.getReferenceClientRect, rect);
  assert.deepEqual(merged.getReferenceClientRect(), { width: 10, height: 20 });
  assert.equal(merged.zIndex, 123);
});

test('save-as template validates before writes and preserves full fields and explicit/default sorts', async () => {
  store.state.indexFieldInfo = { default_sort_list: [['level', undefined]] };
  const calls = [];
  const props = { sortList: [], displayFields: ['host', 'log'], confirmHandler: async (...args) => calls.push(args) };
  const { model, scope } = setup('update/children/save-as-popover.vue', props);
  let cleared = 0;
  model.visible.value = true;
  model.formRef.value = { validate: async () => ({ editStr: [{ result: false }] }), clearValidate: () => cleared++ };
  await model.handleConfirm();
  assert.equal(calls.length, 0);
  assert.equal(model.visible.value, true);
  model.formRef.value.validate = async () => true;
  model.formModel.editStr = 'test-draft';
  await model.handleConfirm();
  assert.deepEqual(calls[0], [
    { editStr: 'test-draft', display_fields: ['host', 'log'], sort_list: [['level', 'desc']] },
    true,
    '模板保存成功，请在字段模板中查看。',
  ]);
  assert.equal(model.visible.value, false);
  assert.equal(model.formModel.editStr, '');
  assert.equal(cleared, 1);
  props.sortList = [['host', 'asc']];
  model.formModel.editStr = 'explicit';
  await model.handleConfirm();
  assert.deepEqual(calls[1][0].sort_list, [['host', 'asc']]);
  scope.stop();
  delete store.state.indexFieldInfo;
});

test('save-as failure keeps the draft open for retry; cancel clears form validation', async () => {
  const { model, scope } = setup('update/children/save-as-popover.vue', {
    sortList: [['host', 'asc']],
    displayFields: ['host'],
    confirmHandler: async () => {
      throw new Error('test failure');
    },
  });
  let cleared = 0;
  model.formRef.value = { validate: async () => true, clearValidate: () => cleared++ };
  model.visible.value = true;
  model.formModel.editStr = 'retry';
  await assert.rejects(model.handleConfirm(), /test failure/);
  assert.equal(model.visible.value, true);
  assert.equal(model.formModel.editStr, 'retry');
  model.handleCancel();
  assert.equal(model.visible.value, false);
  assert.equal(model.formModel.editStr, '');
  assert.equal(cleared, 1);
  scope.stop();
});

test('overlay retains inside-click identity when Vue removes the clicked field row before document handling', () => {
  const removedRow = { closest: () => null };
  const overlay = { closest: (selector) => (selector === '.field-overlay' ? overlay : null) };
  const event = { target: removedRow, composedPath: () => [removedRow, overlay, {}] };
  assert.equal(shouldHideOnOutsideClick(event, { rootSelector: '.field-overlay' }), false);
  assert.equal(
    shouldHideOnOutsideClick(
      { target: removedRow, composedPath: () => [removedRow] },
      { rootSelector: '.field-overlay' },
    ),
    true,
  );
  const registry = new OverlayRegistry();
  registry.register('fields', { rootSelector: '.field-overlay', hide() {} });
  assert.equal(registry.isClickInsideRecord(event, 'fields'), true);
});

test('template list keeps ordinary, union, scene and embedded request contracts', async () => {
  const source = new URL(
    '../src/features/retrieval/workbench/field-filter-comp/update/field-list.vue',
    import.meta.url,
  );
  const previous = globalThis.window;
  const previousDocument = globalThis.document;
  globalThis.document = { body: {} };
  try {
    for (const mode of ['single', 'union', 'scene', 'embedded']) {
      globalThis.window = { __IS_MONITOR_COMPONENT__: mode === 'embedded' };
      const calls = [];
      const localStore = {
        state: {
          bkBizId: 900001,
          indexItem: { scene_active: 'test-scene' },
          unionIndexList: [900101, 900105],
          isUnionSearch: mode === 'union',
          storage: {},
        },
        getters: { isSceneMode: mode === 'scene', isUnionSearch: mode === 'union' },
      };
      const component = loadScriptSetup(source, {
        useStore: () => localStore,
        useLocale: () => ({ $t: (value) => value }),
        useRoute: () => ({ params: { indexId: '900101' }, query: { indexId: '900105' } }),
        ServicesInstance: {
          retrieve: {
            sceneListConfig: async (options) => {
              calls.push(['scene', options]);
              return { data: [] };
            },
            getFieldsListConfig: async (options) => {
              calls.push(['normal', options]);
              return { data: [] };
            },
          },
        },
      });
      const model = component.setup({}, { expose() {}, emit() {} });
      await model.getFiledConfigList();
      const expected =
        mode === 'scene'
          ? { bk_biz_id: 900001, scene_id: 'test-scene', scope: 'default' }
          : {
              ...(mode === 'union'
                ? { index_set_ids: [900101, 900105] }
                : { index_set_id: mode === 'embedded' ? '900105' : '900101' }),
              scope: 'default',
              index_set_type: mode === 'union' ? 'union' : 'single',
            };
      assert.deepEqual(calls, [[mode === 'scene' ? 'scene' : 'normal', { data: expected }]]);
      assert.equal(model.isLoading.value, false);
    }
  } finally {
    if (previous === undefined) delete globalThis.window;
    else globalThis.window = previous;
    if (previousDocument === undefined) delete globalThis.document;
    else globalThis.document = previousDocument;
  }
});

test('native template delete confirmation remains local until explicit confirmation', () => {
  const component = loadScriptSetup(new URL('update/fields-setting-operate.vue', root), bindings);
  const operations = [];
  const vm = { deleteVisible: false, emitOperate: (type) => operations.push(type) };
  vm.handleDeleteTipPopoverHide = () => component.methods.handleDeleteTipPopoverHide.call(vm);
  component.methods.handleDeleteTipPopoverShow.call(vm);
  assert.equal(vm.deleteVisible, true);
  assert.deepEqual(operations, []);
  vm.handleDeleteTipPopoverHide();
  assert.equal(vm.deleteVisible, false);
  assert.deepEqual(operations, []);
  component.methods.handleDeleteTipPopoverShow.call(vm);
  component.methods.handleDeleteVerify.call(vm);
  assert.equal(vm.deleteVisible, false);
  assert.deepEqual(operations, ['delete']);
});

function setupAliases() {
  const original = Vue.reactive([
    { field_name: '__ext', field_type: 'object' },
    { field_name: '__ext.pod', field_type: 'keyword', query_alias: 'pod', metadata: { fixed: true } },
    { field_name: 'log', field_type: 'text', query_alias: 'message' },
    { field_name: 'virtual', field_type: '__virtual__' },
  ]);
  const calls = [];
  const events = new Map();
  const component = loadScriptSetup(
    new URL('../src/features/retrieval/workbench/field-filter-comp/update/field-alias.vue', import.meta.url),
    {
      useStore: () => ({
        getters: { rawFieldList: original },
        dispatch: async (name) => calls.push(['dispatch', name]),
      }),
      useRoute: () => ({ params: { indexId: '900101' } }),
      useLocale: () => ({ t: (value) => value }),
      useRetrieveEvent: () => ({ addEvent: (name, fn) => events.set(name, fn) }),
      RetrieveEvent: { ALIAS_CONFIG_OPEN: 'alias-open' },
      ServicesInstance: {
        retrieve: {
          updateFieldsAlias: async (options) => {
            calls.push(['save', options]);
            return { code: 0 };
          },
        },
      },
      toWorkerMessage,
      overlayRegistry: new OverlayRegistry(),
    },
  );
  const model = component.setup({}, { expose() {}, emit: (...args) => calls.push(['emit', ...args]) });
  return { model, original, calls, events };
}

test('alias drafts retain nested field metadata, expand/collapse without duplicating children and never mutate source', async () => {
  const { model, original } = setupAliases();
  await model.handleOpenSidebar();
  assert.equal(model.showSlider.value, true);
  const object = model.formData.value.find((row) => row.field_type === 'object' && row.children?.length);
  assert.equal(object.field_name, 'ext');
  assert.deepEqual(
    object.children.map((row) => row.field_name),
    ['__ext.pod'],
  );
  assert.ok(!model.formData.value.some((row) => row.field_type === '__virtual__'));
  const length = model.formData.value.length;
  model.expandObject(object, true);
  assert.equal(model.formData.value.length, length + 1);
  model.expandObject(object, false);
  assert.equal(model.formData.value.length, length);
  object.children[0].query_alias = 'draft_pod';
  assert.equal(original[1].query_alias, 'pod');
  model.handleCancel();
  assert.equal(model.showSlider.value, false);
  assert.deepEqual(model.formData.value, []);
});

test('alias validation preserves V2 naming restrictions and submission includes collapsed object children', async () => {
  const { model, calls } = setupAliases();
  await model.handleOpenSidebar();
  const log = model.formData.value.find((row) => row.field_name === 'log');
  for (const name of ['1bad', 'bad-name', 'log']) {
    log.query_alias = name;
    assert.equal(model.checkQueryAliasItem(log), false);
    assert.ok(log.aliasErr);
  }
  log.query_alias = 'message';
  assert.equal(model.checkQueryAliasItem(log), true);
  assert.equal(log.aliasErr, '');
  await model.submit();
  assert.deepEqual(calls.find((row) => row[0] === 'save')[1], {
    params: { index_set_id: '900101' },
    data: {
      alias_settings: [
        { field_name: '__ext.pod', query_alias: 'pod', path_type: 'keyword' },
        { field_name: 'log', query_alias: 'message', path_type: 'text' },
      ],
    },
  });
  assert.equal(model.showSlider.value, false);
  assert.ok(calls.some((row) => row[0] === 'dispatch' && row[1] === 'requestIndexSetFieldInfo'));
});


test('global alias-open event opens an untouched draft before the field Popup has ever opened', () => {
  const { model, original, calls, events } = setupAliases();
  assert.equal(model.showSlider.value, false);
  assert.equal(events.size, 1);
  events.get('alias-open')(false);
  assert.equal(model.showSlider.value, false);
  events.get('alias-open')(true);
  assert.equal(model.showSlider.value, true);
  assert.ok(model.formData.value.length > 0);
  model.formData.value.find(field => field.field_name === 'log').query_alias = 'local_draft';
  model.handleCancel();
  assert.equal(model.showSlider.value, false);
  assert.equal(original.find(field => field.field_name === 'log').query_alias, 'message');
  assert.equal(calls.some(([name]) => name === 'save'), false);
});

test('context field settings retain the draft through failed saves and submit it on retry', async () => {
  const requests = [];
  const messages = [];
  const events = [];
  const savedFields = ['sample_primary'];
  const { default: component } = loadTypeScript(
    new URL('../src/features/retrieval/workspace/search-result/original-log/components/data-filter/fields-config/index.tsx', import.meta.url),
    {
      vue: Vue,
      'tdesign-vue-next': { Button: 'test-button' },
      'vuedraggable-vue3': {},
      '@/platform/compat/vue3-component-model': { preserveVue3ComponentModel() {} },
      '@/app/state/domains/application-store': {
        useApplicationStore: () => ({
          filteredFieldList: [...savedFields, 'sample_extra'].map(field_name => ({ field_name })),
          userFieldConfigChange: ({ contextDisplayFields }) => {
            const index = requests.push(contextDisplayFields);
            if (index === 1) return Promise.resolve({ code: 1, message: 'Synthetic failure' });
            if (index === 2) return Promise.reject(new Error('Synthetic transport failure'));
            return Promise.resolve({ code: 0 });
          },
        }),
      },
      '@/app/state/domains/retrieve-store': {
        useRetrieveStore: () => ({ $state: { catchFieldCustomConfig: {} } }),
      },
      '@/shared/composables/use-locale': () => ({ t: value => value }),
      '@/shared/lib/message': { messageError: value => messages.push(value), messageSuccess: value => messages.push(value) },
      './default-display-fields': { getDefaultDisplayFields: () => savedFields },
    },
    { jsx: 4, jsxImportSource: 'vue' },
  );
  const scope = Vue.effectScope();
  try {
    let exposed;
    const render = scope.run(() => component.setup({}, {
      emit: (...args) => events.push(args),
      expose: value => { exposed = value; },
    }));
    await new Promise(resolve => setTimeout(resolve, 0));
    events.length = 0;
    const body = () => render().children[0].children;
    const availableFields = () => {
      const list = body().find(node => node.props?.class === 'field-list-container');
      return list.children.find(node => node.children[1]?.type === 'ul').children[1].children;
    };
    const addField = () => availableFields()[0].children[1].props.onClick();
    addField();
    assert.equal(availableFields().length, 0);
    assert.equal(exposed.prepareOpen(), true);
    assert.equal(availableFields().length, 1);
    addField();
    const save = () => body().find(node => node.props?.class === 'config-buttons').children[0].props;
    const first = save().onClick();
    assert.equal(save().loading, true);
    assert.equal(exposed.prepareOpen(), false);
    await save().onClick();
    await first;
    assert.equal(save().loading, false);
    await save().onClick();
    assert.equal(save().loading, false);
    assert.deepEqual(events, []);
    await save().onClick();
    assert.deepEqual(requests, Array.from({ length: 3 }, () => ['sample_primary', 'sample_extra']));
    assert.deepEqual(events, [['success', ['sample_primary', 'sample_extra']]]);
    assert.deepEqual(messages, ['Synthetic failure', '设置成功']);
    assert.equal(exposed.prepareOpen(), true);
    assert.equal(availableFields().length, 0);
  } finally {
    scope.stop();
  }
});

test('only repeated default aliases include the field name across the full field list', () => {
  const fields = [
    { field_name: 'a', field_alias: 'ip' },
    { field_name: 'obj.b', field_alias: 'ip' },
    { field_name: 'c', field_alias: 'host' },
    { field_name: 'd', field_alias: 'host', query_alias: 'custom' },
    { field_name: 'e' },
  ];
  const names = buildDisplayFieldAliasMap(fields);
  assert.deepEqual(fields.map(field => getFieldDisplayName(field, names)), ['ip(a)', 'ip(obj.b)', 'host', 'custom', 'e']);
  assert.equal(getFieldLabel(fields[0]), 'ip(a)');
  assert.equal(getFieldDisplayName(fields[0]), 'ip');
  assert.equal(buildDisplayFieldAliasMap([fields[0]]).a, 'ip');

  const sameName = buildDisplayFieldAliasMap([fields[0], { field_name: 'ip', field_alias: 'ip' }]);
  assert.equal(sameName.ip, 'ip');
  assert.equal(sameName.a, 'ip(a)');
});

test('resident filters keep duplicate titles short and expose each raw key on hover', async () => {
  const rawFieldList = [
    { field_name: 'a', field_alias: '同名' },
    { field_name: 'b', field_alias: '同名' },
    { field_name: 'c', field_alias: '默认', query_alias: '自定义' },
    { field_name: 'd' },
  ];
  const saved = rawFieldList.map(({ field_name }) => ({ field_name, field_alias: '旧名称' }));
  const component = loadScriptSetup(new URL('../search-bar/components/common-filter-select.vue', root), {
    ...bindings,
    useApplicationStore: () => ({ rawFieldList, displayFieldAliasMap: buildDisplayFieldAliasMap(rawFieldList) }),
    getCommonFilterFieldsList: () => saved,
    getCommonFilterAddition: () => saved.map(() => ({ operator: 'exists' })),
    withoutValueConditionList: ['exists'],
    useFieldEgges: () => ({}),
  }, { inlineTemplate: true });
  const app = Vue.createSSRApp(component);
  const titles = [];
  app.directive('log-tooltip', {
    getSSRProps({ value }, vnode) {
      titles.push([value, vnode.children[0].children]);
      return {};
    },
  });
  await renderToString(app);
  assert.deepEqual(titles, [
    ['a', '同名'],
    ['b', '同名'],
    ['c', '自定义'],
    ['d', 'd'],
  ]);
});

test('display aliases never become query aliases or field identifiers', () => {
  const field = Object.freeze({ field_name: 'sample.key', field_alias: '样例', query_alias: '' });
  assert.equal(getFieldDisplayName(field), '样例');
  assert.equal(getFieldLabel(field), '样例(sample.key)');
  assert.equal(getFieldLabel({ field_name: 'raw', field_alias: null }), 'raw');
  assert.equal(getFieldDisplayName({ ...field, query_alias: 'custom' }), 'custom');
  assert.equal(getFieldLabel(field, { 'sample.key': '最新' }), '最新(sample.key)');
  assert.equal(getFieldDisplayName({ ...field, query_alias: 'old' }, { 'sample.key': '样例' }), '样例');
  assert.equal(field.query_alias, '');
  assert.equal(field.field_name, 'sample.key');
});

test('field search matches all three names independently and ranks exact matches first', () => {
  const field = { field_name: 'sample.key', field_alias: '样例', query_alias: 'Custom' };
  for (const keyword of ['sample.key', '样例', 'custom']) {
    const pattern = new RegExp(keyword, 'ig');
    assert.equal(matchesField(field, pattern), true);
    assert.equal(matchesField(field, pattern), true);
    assert.deepEqual(getFieldMatch(field, keyword), { matchIndex: 0, matchType: 2 });
  }
  assert.deepEqual(getFieldMatch(field, '例'), { matchIndex: 1, matchType: 1 });
  assert.equal(getFieldMatch(field, 'absent').matchIndex, -1);
  assert.equal(matchesField(field, /Customsample/), false);
  assert.equal(matchesField({ field_name: 'raw' }, /undefined/), false);
});

test('SQL field suggestions match Chinese aliases and insert the raw field name', () => {
  const fields = [
    { field_name: 'sample.key', field_alias: '样例', query_alias: '' },
    { field_name: 'other', query_alias: 'Custom' },
  ];
  const props = { value: '', focusPosition: null };
  const changes = [];
  const storeRuntimeCacheService = { getFieldNameIndex: () => Object.fromEntries(fields.map(f => [f.field_name, f])) };
  const component = loadScriptSetup(new URL('../search-bar/sql-mode/sql-query-options.vue', root), {
    ...bindings,
    useApplicationStore: () => ({ indexFieldInfo: {}, filteredFieldList: fields }),
    useFieldNameHook: () => ({}),
    useFieldEgges: () => ({ cancelPendingFieldEgges() {} }),
    debounce: fn => fn,
    excludesFields: [],
    storeRuntimeCacheService,
  });
  const scope = Vue.effectScope();
  const model = scope.run(() => component.setup(Vue.reactive(props), {
    expose() {},
    emit: (...args) => changes.push(args),
  }));

  for (const [value, expected] of [
    ['样', ['sample.key']],
    ['样例', ['sample.key']],
    ['SAMPLE.k', ['sample.key']],
    ['custom', ['other']],
    ['other:样', []],
    ['"样"', []],
    ['other:1 AND 样', ['sample.key']],
  ]) {
    props.value = value;
    model.calculateDropdown();
    assert.deepEqual(model.fieldList.value, expected, value);
  }
  model.handleClickField(model.fieldList.value[0]);
  assert.deepEqual(changes.at(-1).slice(0, 2), ['change', 'other:1 AND sample.key']);
  scope.stop();
});

test('expand KV shows distinct aliases with raw names only when enabled', () => {
  const component = loadScriptSetup(new URL('kv-list.vue', root), {
    getFieldLabel, mapPiniaState: () => ({}), JsonFormatter: {},
  });
  const vm = { showFieldAlias: true };
  const name = field => component.methods.getFieldName.call(vm, field);
  const field = { field_name: 'a', field_alias: '默认', query_alias: '自定义' };
  assert.equal(name(field), '自定义(a)');
  assert.equal(name({ field_name: 'a', field_alias: '默认' }), '默认(a)');
  assert.equal(name({ ...field, query_alias: 'a' }), 'a');
  assert.equal(name({ field_name: 'a' }), 'a');
  vm.showFieldAlias = false;
  assert.equal(name(field), 'a');
});

test('expand JSON always uses raw keys regardless of alias settings', () => {
  const perfMeasure = (_, run) => run();
  const component = loadScriptSetup(new URL('../components/result-cell-element/expand-view.vue', root), {
    perfMeasure,
    TABLE_LOG_FIELDS_SORT_REGULAR: /^_/,
  });
  const vm = {
    ...component.data(),
    showFieldAlias: true,
    kvListData: [
      { field_name: 'a', field_alias: '同名' },
      { field_name: 'obj.b', query_alias: '同名' },
      { field_name: 'obj', field_alias: '时间' },
      { field_name: 'created', field_type: 'date', field_alias: '时间' },
      { field_name: 'plain' },
      { field_name: 'same', field_alias: 'same' },
    ],
    jsonList: { a: 1, obj: { b: 2 }, created: 3, plain: 4, same: 6 },
    shouldHideExpandableObjectParent: field => field.field_name === 'obj',
    tableRowDeepView: (row, key) => key === 'obj.b' ? row.obj.b : row[key],
  };
  const render = () => component.computed.jsonShowData.call(vm);
  const sorted = component.computed.kvListData.call({
    totalFields: [{ field_name: 'b', query_alias: 'a' }, { field_name: 'a', field_alias: 'z' }],
    kvShowFieldsList: ['b', 'a'],
    kvShowFieldsSet: new Set(['b', 'a']),
    showFieldAlias: true,
  });
  assert.deepEqual(sorted.map(field => field.field_name), ['a', 'b']);
  const expected = { a: 1, 'obj.b': 2, created: 3, plain: 4, same: 6 };
  assert.deepEqual(render(), expected);
  vm.showFieldAlias = false;
  vm.jsonShowDataCache = null;
  assert.deepEqual(render(), expected);

  vm.showFieldAlias = true;
  vm.kvListData = [{ field_name: 'a', field_alias: 'ip' }, { field_name: 'ip(a)' }];
  vm.jsonList = { a: 1, 'ip(a)': 2 };
  vm.jsonShowDataCache = null;
  assert.deepEqual(render(), { a: 1, 'ip(a)': 2 });
});
