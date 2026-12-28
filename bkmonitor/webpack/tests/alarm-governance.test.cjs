const assert = require('node:assert/strict');
const { getEventListeners } = require('node:events');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const ts = require('typescript');

const root = path.resolve(__dirname, '../src/trace/pages/alarm-governance');
const trace = id => require(require.resolve(id, { paths: [root] }));
const modules = new Map();
function load(filename, dependencies = {}, cache = modules) {
  const file = path.resolve(root, filename.endsWith('.tsx') ? filename : `${filename}.ts`);
  if (cache.has(file)) return cache.get(file);
  const { outputText, diagnostics } = ts.transpileModule(fs.readFileSync(file, 'utf8'), {
    fileName: file,
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      jsx: ts.JsxEmit.React,
      jsxFactory: 'vue.h',
      jsxFragmentFactory: 'vue.Fragment',
    },
    reportDiagnostics: true,
  });
  assert.equal(diagnostics.length, 0);
  const exports = {};
  cache.set(file, exports);
  new Function('require', 'exports', 'window', 'process', 'vue', outputText)(
    id => {
      if (dependencies[id]) return dependencies[id];
      if (id.startsWith('.') && id.endsWith('.scss')) {
        assert.ok(fs.existsSync(path.resolve(path.dirname(file), id)), `Missing stylesheet ${id}`);
        return {};
      }
      if (id === 'tippy.js') return trace(id);
      if (id === '@/hooks/use-match-rule-fields') {
        return load(
          '../../hooks/use-match-rule-fields',
          {
            vue: require(require.resolve('vue', { paths: [root] })),
            'trace/components/retrieval-filter/typing': { EFieldType: { keyword: 'keyword' } },
            'trace/components/time-range/utils': { handleTransformToTimestamp: () => [0, 3000000000] },
            ...dependencies,
          },
          cache
        );
      }
      if (id.startsWith('monitor-api/modules/'))
        return new Proxy(
          {},
          {
            get: (_, name) => () => {
              throw new Error(`Unexpected API request ${id}.${name}`);
            },
          }
        );
      if (id === 'lodash') return require('lodash');
      if (!id.startsWith('.')) throw new Error(`Unexpected dependency ${id}`);
      return load(path.resolve(path.dirname(file), id), dependencies, cache);
    },
    exports,
    dependencies.window,
    dependencies.process ?? process,
    dependencies.vue
  );
  return exports;
}

const { cloneRule, parseTags, readMatches, readRule, readSample, tagText, writeDraft, writeRule, newRule } =
  load('transform');
const { batchReason, patchRule, ruleErrors, toggleMode, validateChange, validateGroup, validateRule } =
  load('utils/rules');
const { countAlerts, groupMatches, resultRows, sampleStats } = load('utils/matches');
const { catalog, errorText, readFieldErrors, readGroupData } = load('services/source');
const { createEntry, commitEntry, previewEntry, mergeRows } = load('services/save');
const t = (text, params) => text.replace(/\{(\w+)\}/g, (_, key) => params[key]);
const time = [0, 3000000000];

// 测试只给出待操作的表单输入。没有指定写入预期时，保存必须失败，避免用请求体自动生成成功结果。
function context({ size = 3, version = 2 } = {}) {
  const groups = [1, 2].map(id => ({
    id,
    bizId: 2,
    name: String(id),
    priority: id,
    settings: { public_conditions: false },
    editable: true,
    version,
  }));
  const row = (id, groupId, config) =>
    readRule({
      id,
      assign_group_id: groupId,
      bk_biz_id: 2,
      is_enabled: true,
      conditions: [{ field: 'ip', value: [''] }],
      ...config,
    });
  const ai = { ai_analysis: { alert_chat_ids: ['a'], incident_chat_ids: ['b'] } };
  const rules = [
    row(1, 1, {
      user_groups: [1],
      dispatch_config: ai,
      actions: [{ action_type: 'notice', upgrade_config: { is_enabled: true, upgrade_interval: 1, user_groups: [2] } }],
    }),
    row(2, 1, { user_groups: [1], actions: [{ action_type: 'notice' }] }),
    row(3, 1, { dispatch_config: { noise: true } }),
    ...Array.from({ length: size - 3 }, (_, i) => row(i + 4, 1, { is_enabled: false, user_groups: [1] })),
    row(size + 1, 2, { dispatch_config: ai }),
  ];
  const source = {
    group: id => structuredClone(groups.find(item => item.id === id)),
    groups: () => structuredClone(groups),
    rules: ids => structuredClone(rules.filter(item => ids.includes(item.groupId))),
    debug: () => [],
    save: () => assert.fail('Unexpected write'),
  };
  return { source, bizId: 2, t, active: () => true, groups, rules };
}

async function entryFor(ctx, id = 1) {
  const row = ctx.rules.find(item => item.groupId === id);
  return createEntry((await mergeRows(ctx, [row], [{ ...row, enabled: !row.enabled }]))[0]);
}

// 回读值由各用例独立指定，不从待测的 A6 传参推导，便于发现遗漏、误删和重复写入。
function expectWrite(ctx, groupId, expected, removed = []) {
  const read = ctx.source.rules;
  const snapshot = structuredClone(expected);
  const originalIds = new Set(ctx.rules.filter(row => row.groupId === groupId).map(row => row.id));
  // 新增规则只在回读时有 ID；请求必须包含其余所有已保存的行，包括停用行。
  const submitted = snapshot.map(row => writeRule(originalIds.has(row.id) ? row : { ...row, id: undefined }));
  return body => {
    assert.equal(body.assign_group_id, groupId);
    assert.equal(body.bk_biz_id, ctx.bizId);
    assert.deepEqual(body.rules, submitted);
    ctx.source.rules = ids => {
      const other = read(ids.filter(id => id !== groupId));
      return ids.includes(groupId) ? [...structuredClone(snapshot), ...other] : other;
    };
    return {
      bk_biz_id: ctx.bizId,
      assign_group_id: groupId,
      rules: snapshot.map(row => row.id),
      aborted_rules: removed,
    };
  };
}

test('R2 round-trip preserves disabled ITSM, old AI, join order, empty strings and only submits writable fields', () => {
  for (const legacy of [{}, { user_groups: [] }, { user_groups: [6] }]) {
    const input = {
      id: 1,
      user_type: 'follower',
      assign_group_id: 2,
      is_enabled: false,
      user_groups: [1],
      actions: [{ action_id: 7, action_type: 'itsm', is_enabled: false }],
      conditions: [
        { field: 'tags.a_b', method: 'eq', condition: '', value: [''] },
        { field: 'x', method: 'nreg', condition: 'or', value: ['x'] },
      ],
      dispatch_config: { ai_analysis: legacy, noise: false },
      alert_severity: 0,
      additional_tags: [{ key: 'env', value: 'prod:canary', display_key: '环境', display_value: '生产' }],
    };
    const rule = readRule(input);
    const { user_type, assign_group_id, ...expected } = input;
    assert.deepEqual(writeRule(rule), expected);
    assert.equal(validateRule(rule, t), '');
    assert.match(validateRule(cloneRule(rule), t), /企微群/);
  }
});

test('匹配条件只挂载一层提示，保留完整值、空值和 AND 关系，检索仍使用原有提示', async () => {
  const vue = trace('vue');
  const { renderToString } = trace('vue/server-renderer');
  const filter = '../../components/retrieval-filter';
  const cache = new Map();
  const deps = {
    vue,
    window: { i18n: { t } },
    '@vueuse/core': trace('@vueuse/core'),
    './kv-tag.scss': {},
    'vue-i18n': { useI18n: () => ({ t }) },
    'vue-tippy': {},
    'bkui-vue': {},
    '../store/governance': { useGovernanceStore: () => ({ fieldMap: new Map(), valueNames: new Map() }) },
    '@/components/retrieval-filter/ui-selector-options': {},
    '@/hooks/use-match-rule-fields': {},
  };
  const KvTag = load(`${filter}/kv-tag.tsx`, deps, cache).default;
  const Conditions = load(
    'components/rule-conditions.tsx',
    {
      ...deps,
      '@/components/retrieval-filter/kv-tag': { default: KvTag },
      '@/components/retrieval-filter/typing': load(`${filter}/typing`, deps, cache),
    },
    cache
  ).default;
  const values = ['alpha', '', 'beta', '<b>gamma</b>'];
  const app = vue.createSSRApp({
    render: () =>
      vue.h('main', [
        vue.h(Conditions, { value: [{ field: 'tags', method: 'issuperset', values }] }),
        vue.h(KvTag, {
          value: {
            key: { id: 'count', name: 'count' },
            method: { id: 'eq', name: 'in' },
            value: [
              { id: 0, name: 0 },
              { id: 1, name: 1 },
            ],
          },
        }),
      ]),
  });
  const defaults = [],
    tips = [];
  app.directive('tippy', {
    getSSRProps: ({ value }) => {
      tips.push(value);
    },
  });
  app.directive('bkTooltips', {
    getSSRProps: ({ value }) => {
      defaults.push(value);
    },
  });
  const html = await renderToString(app);
  assert.ok(html.includes('+1'));
  assert.match(html, />0</);
  assert.equal(tips.length, 1);
  assert.equal(tips[0].content, 'tags issuperset alpha AND - 空 - AND beta AND <b>gamma</b>');
  assert.equal(tips[0].allowHTML, false);
  assert.ok(tips[0].theme.split(' ').includes('dark'));
  assert.equal(defaults.length, 1);
  assert.match(await renderToString(defaults[0].content), /count eq 0 OR 1/);
});

test('各处优先级标签保留原值，只有规则组选择框的文件夹标签省略 P', async () => {
  const vue = trace('vue');
  const { renderToString } = trace('vue/server-renderer');
  const Badge = load('components/priority-badge.tsx', { vue }).default;
  for (const value of [-999, 0, 1, 150, 10000]) {
    for (const variant of [undefined, 'emphasis', 'folder']) {
      const html = await renderToString(vue.h(Badge, { value, variant }));
      assert.equal(html.replace(/<[^>]+>/g, ''), variant === 'folder' ? String(value) : `P${value}`);
    }
  }
});

test('通知群和追加标签复制等待实际结果，失败允许重试，空值不触发写入', async () => {
  const messages = [],
    writes = [];
  const vue = trace('vue');
  const TagInput = load(
    'components/rule-tag-input.tsx',
    {
      vue: { ...vue, useTemplateRef: () => vue.shallowRef(null) },
      '@vueuse/core': trace('@vueuse/core'),
      'vue-i18n': { useI18n: () => ({ t }) },
      'bkui-vue': { Message: value => messages.push(value) },
      'bkui-vue/lib/icon': {},
      '@/components/selection-decoder/utils/clipboard': {
        copyText: text => new Promise((resolve, reject) => writes.push({ text, resolve, reject })),
      },
    },
    new Map()
  ).default;
  const props = { value: ['001', 'WXIM900719925474099312'] };
  const field = TagInput.setup(props);
  const first = field.copy();
  await field.copy();
  assert.equal(writes.length, 1);
  assert.equal(writes[0].text, props.value.join('\n'));
  assert.deepEqual(messages, []);
  writes[0].reject(new Error('Permission denied'));
  await first;
  assert.deepEqual(messages, [{ theme: 'error', message: '复制失败，请手动复制' }]);
  const second = field.copy();
  writes[1].resolve();
  await second;
  assert.deepEqual(messages[1], { theme: 'success', message: '复制成功' });
  props.value = [];
  await field.copy();
  assert.equal(writes.length, 2);
  assert.equal(field.copying.value, false);
});

test('列表气泡区分启用、停用和删除，取消、重复触发或目标变化均不提交', async ctx => {
  const vue = trace('vue');
  const scope = vue.effectScope();
  const originalNode = globalThis.Node;
  globalThis.Node = class {};
  ctx.after(() => {
    scope.stop();
    if (originalNode) globalThis.Node = originalNode;
    else delete globalThis.Node;
  });
  const events = [];
  let focused = 0;
  const button = Object.assign(new Node(), { isConnected: true, focus: () => focused++ });
  const content = new Node();
  const box = new Node();
  const popup = { contains: target => target === content || target === box };
  const panel = {
    contains: target => target === content,
  };
  const refs = { control: { $el: button }, panel };
  const popups = new Set();
  const Confirm = load(
    'components/rule-confirm.tsx',
    {
      vue: { ...vue, useTemplateRef: name => vue.shallowRef(refs[name]) },
      'vue-i18n': { useI18n: () => ({ t }) },
      'bkui-vue': { Button: 'button', Switcher: 'switcher' },
      'vue-tippy': {
        useTippy: (target, options) => {
          assert.equal(target, button);
          assert.equal(options.content(), refs.panel);
          options.onCreate({ popper: popup });
          return {
            show: () => popups.add(options),
            destroy: () => {
              options.onDestroy();
              popups.delete(options);
            },
          };
        },
      },
      '../hooks/use-popup-trigger': { usePopupTrigger: () => vue.shallowRef() },
    },
    new Map()
  ).default;
  const props = vue.shallowReactive({ row: { enabled: true }, action: 'toggle', disabled: false });
  const state = scope.run(() => Confirm.setup(props, { emit: event => events.push(event) }));
  const render = () => Confirm.render.call({ ...props, ...vue.proxyRefs(state) }).children;
  const getPanel = () => render()[1].children[0];
  const actions = () => getPanel().children.find(child => child.props?.class === 'ag-confirm-footer').children;
  for (const [action, enabled, label] of [
    ['toggle', false, '启用'],
    ['toggle', true, '停用'],
    ['remove', true, '删除'],
  ]) {
    props.action = action;
    props.row = { enabled };
    await vue.nextTick();
    const control = render()[0].props;
    const open = control.beforeChange || control.onClick;
    assert.equal(open(), false);
    await vue.nextTick();
    assert.equal(popups.size, 1);
    const [{ offset }] = popups;
    const reference = { width: action === 'toggle' ? 36 : 24 };
    assert.deepEqual(offset({ placement: 'bottom-start', reference }), [reference.width / 2 - 34, 8]);
    assert.deepEqual(offset({ placement: 'top-end', reference }), [34 - reference.width / 2, 8]);
    if (action === 'toggle') assert.equal(render()[0].props.modelValue, enabled);
    assert.equal(getPanel().props['aria-label'], `确定${label}该规则？`);
    const [submit, cancel] = actions();
    assert.equal(submit.children, label);
    assert.equal(state.trigger.value, button);
    const focusout = next => getPanel().props.onFocusout({ currentTarget: panel, relatedTarget: next });
    for (const next of [content, box, button, null]) {
      focusout(next);
      assert.equal(state.trigger.value, button, '点击内容或空白处后，焦点移到弹层外壳时应保持打开');
    }
    focusout(new Node());
    assert.equal(state.trigger.value, undefined, 'Tab 将焦点移到弹层外部时应关闭');
    open();
    await vue.nextTick();
    cancel.props.onClick();
    await vue.nextTick();
    assert.equal(popups.size, 0);
    assert.equal(state.trigger.value, undefined);
    open();
    open();
    assert.equal(state.trigger.value, undefined);
    open();
    props.row = { enabled };
    await vue.nextTick();
    assert.equal(state.trigger.value, undefined);
  }
  assert.equal(focused, 3);
  assert.deepEqual(events, []);
  state.toggle();
  const [submit] = actions();
  submit.props.onClick();
  submit.props.onClick();
  assert.deepEqual(events, ['confirm']);
  props.disabled = true;
  state.toggle();
  assert.equal(state.trigger.value, undefined);
});

test('浮层识别微前端内的按钮和内容，空白点击关闭，Esc 还原焦点，卸载移除全部监听', ctx => {
  const vue = trace('vue');
  const core = trace('@vueuse/core');
  const win = new EventTarget();
  const scope = vue.effectScope();
  const original = globalThis.Element;
  globalThis.Element = class {};
  ctx.after(() => {
    scope.stop();
    if (original) globalThis.Element = original;
    else delete globalThis.Element;
  });
  const { usePopupTrigger } = load(
    'hooks/use-popup-trigger',
    {
      vue,
      window: win,
      '@vueuse/core': {
        ...core,
        onClickOutside: (target, handler, options) => core.onClickOutside(target, handler, { ...options, window: win }),
      },
    },
    new Map()
  );
  const panel = vue.shallowRef(new Element());
  let focused = 0;
  const button = Object.assign(new Element(), { isConnected: true, focus: () => focused++ });
  const dismissed = [];
  const trigger = scope.run(() =>
    usePopupTrigger(panel, reason => {
      dismissed.push(reason);
      trigger.value = undefined;
    })
  );
  const click = target => {
    // Shadow DOM 会重定向 event.target，真实点击对象只能从 composedPath 取得。
    const path = [new Element(), target, win];
    for (const type of ['pointerdown', 'click']) {
      win.dispatchEvent(Object.assign(new Event(type), { detail: 1, composedPath: () => path }));
    }
  };
  const escape = isComposing =>
    win.dispatchEvent(
      Object.assign(new Event('keydown', { cancelable: true }), {
        key: 'Escape',
        isComposing,
      })
    );
  trigger.value = button;
  click(panel.value);
  escape(true);
  assert.deepEqual(dismissed, []);
  assert.equal(escape(false), false);
  assert.deepEqual(dismissed, ['escape']);
  assert.equal(focused, 1);
  trigger.value = button;
  click(button);
  assert.equal(trigger.value, button);
  trigger.value = undefined;
  trigger.value = button;
  click(new Element());
  assert.deepEqual(dismissed, ['escape', 'outside']);
  assert.equal(focused, 1);
  trigger.value = button;
  scope.stop();
  for (const type of ['keydown', 'pointerdown', 'click']) assert.equal(getEventListeners(win, type).length, 0);
});

test('告警详情重开后可点击内容，旧监听不会关闭新浮层且实例只销毁一次', async ctx => {
  ctx.mock.timers.enable({ apis: ['setTimeout'] });
  const vue = trace('vue');
  const core = trace('@vueuse/core');
  const win = new EventTarget();
  const scope = vue.effectScope();
  const original = globalThis.Element;
  globalThis.Element = class {};
  ctx.after(() => {
    scope.stop();
    if (original) globalThis.Element = original;
    else delete globalThis.Element;
  });

  const instances = [];
  const outsideHandlers = [];
  const createTippy = (anchor, options) => {
    const instance = {
      anchor,
      options,
      popper: new Element(),
      state: { isDestroyed: false },
      show() {
        assert.equal(this.state.isDestroyed, false);
      },
      destroy() {
        assert.equal(this.state.isDestroyed, false);
        this.state.isDestroyed = true;
      },
    };
    instances.push(instance);
    return instance;
  };
  const { useResultAlertPopover } = load(
    'hooks/use-result-alert-popover.tsx',
    {
      vue: { ...vue, onBeforeUnmount: vue.onScopeDispose },
      'vue-i18n': { useI18n: () => ({ t }) },
      'bkui-vue': {},
      'tippy.js': { default: createTippy },
      '../components/result-alert-detail': { default: () => null },
      '@vueuse/core': {
        onClickOutside(target, handler, options) {
          outsideHandlers.push(handler);
          return core.onClickOutside(target, handler, { ...options, window: win });
        },
      },
    },
    new Map()
  );
  const { show, close, renderPopover } = scope.run(() =>
    useResultAlertPopover({ getAlert: () => ({ status: 'ready', detail: {} }) })
  );
  const anchor = Object.assign(new Element(), {
    isConnected: true,
    ownerDocument: { createElement: () => new Element() },
  });
  const event = { currentTarget: anchor };
  const row = { key: 'row', sample: { id: '179660162000000001' } };
  const click = target => {
    const path = [new Element(), target, win];
    for (const type of ['pointerdown', 'click']) {
      win.dispatchEvent(Object.assign(new Event(type), { detail: 1, composedPath: () => path }));
    }
    ctx.mock.timers.tick(0);
  };

  await show(event, row);
  assert.equal(renderPopover().type, vue.Teleport);
  assert.equal(renderPopover().props.to, instances[0].options.content);
  click(instances[0].popper);
  assert.equal(instances[0].state.isDestroyed, false);
  click(new Element());
  assert.equal(instances[0].state.isDestroyed, true);
  assert.equal(renderPopover(), null);

  await show(event, row);
  assert.notEqual(instances[1].options.content, instances[0].options.content);
  assert.equal(renderPopover().props.to, instances[1].options.content);
  outsideHandlers[0]();
  click(instances[1].popper);
  click(anchor);
  assert.equal(instances[1].state.isDestroyed, false);
  await show(event, row);
  assert.equal(instances[1].state.isDestroyed, true);
  assert.equal(instances.length, 2);

  await show(event, row);
  instances[2].destroy();
  close();
  close();
  assert.equal(renderPopover(), null);
  assert.equal(getEventListeners(win, 'pointerdown').length, 0);
  assert.equal(getEventListeners(win, 'click').length, 0);
});

test('自定义维度在同一面板内切换到取值，确认前不写入，保留原条件关系与空字符串', async ctx => {
  const vue = trace('vue');
  const scope = vue.effectScope();
  ctx.after(() => scope.stop());
  const cache = new Map(),
    changes = [];
  const filter = '../../components/retrieval-filter';
  let focused = 0;
  const deps = {
    vue: {
      ...vue,
      onBeforeUnmount: vue.onScopeDispose,
      onUnmounted: vue.onScopeDispose,
      useTemplateRef: key => vue.shallowRef(key === 'valueSelector' ? { focusFn: () => focused++ } : null),
    },
    window: Object.assign(new EventTarget(), { i18n: { t } }),
    '@vueuse/core': trace('@vueuse/core'),
    'vue-i18n': { useI18n: () => ({ t }) },
    'vue-tippy': {},
    'bkui-vue': {},
    'monitor-common/utils': { random: () => 'key' },
    'monitor-common/utils/navigator': { detectOperatingSystem: () => 'macOS' },
    'trace/directive/overflow-tips': {},
    '../empty-status/empty-status': {},
    './cascade-selector': {},
    './scope-input': {},
    './value-tag-selector': {},
    './ui-selector-options.scss': {},
    '../store/governance': { useGovernanceStore: () => ({ fieldMap: new Map(), valueNames: new Map() }) },
    '@/components/retrieval-filter/kv-tag': {},
  };
  const Options = load(`${filter}/ui-selector-options.tsx`, deps, cache).default;
  const Conditions = load(
    'components/rule-conditions.tsx',
    {
      ...deps,
      '@/components/retrieval-filter/ui-selector-options': { default: Options },
      '@/components/retrieval-filter/typing': load(`${filter}/typing`, deps, cache),
    },
    cache
  ).default;
  const value = [
    { field: 'alert.metric', method: 'eq', join: '', values: ['cpu'] },
    { field: 'tags.env', method: 'eq', join: 'or', values: ['prod'] },
  ];
  const form = scope.run(() => Conditions.setup({ value, editable: true }, { emit: (_, rows) => changes.push(rows) }));
  form.open.value = true;
  form.editing.value = 1;
  const selector = scope.run(() =>
    Options.setup(
      {
        get fields() {
          return form.fields.value;
        },
        get show() {
          return form.open.value;
        },
        value: form.selected.value,
        noValueOfMethods: [],
      },
      { emit: (_, result) => form.confirm(result) }
    )
  );
  await vue.nextTick();
  deps.window.dispatchEvent(Object.assign(new Event('keydown'), { key: 'Escape', isComposing: true }));
  assert.equal(form.open.value, true);
  focused = 0;
  selector.searchValue.value = 'no results';
  form.custom.value = '  tags.自定义  ';
  await form.useCustom(selector.selectField);
  assert.equal(form.open.value, true);
  assert.equal(form.custom.value, '');
  assert.equal(selector.searchValue.value, '');
  assert.equal(selector.checkedItem.value.name, 'tags.自定义');
  assert.equal(focused, 1);
  assert.equal(changes.length, 0);
  selector.handleValueChange([
    { id: '', name: '空字符串' },
    { id: 'x', name: 'x' },
  ]);
  await selector.handleConfirm();
  assert.equal(form.open.value, false);
  assert.deepEqual(changes, [[value[0], { field: 'tags.自定义', method: 'eq', join: 'or', values: ['', 'x'] }]]);
  assert.equal(value[1].field, 'tags.env');
});

test('快速切换字段时关闭的候选面板不能在请求返回后重新监听键盘', async ctx => {
  const vue = trace('vue');
  const scope = vue.effectScope();
  ctx.after(() => scope.stop());
  const win = Object.assign(new EventTarget(), { i18n: { t } });
  const requests = [];
  const Options = load(
    '../../components/retrieval-filter/value-options.tsx',
    {
      vue: { ...vue, useTemplateRef: () => vue.shallowRef(null) },
      window: win,
      '@vueuse/core': trace('@vueuse/core'),
      'vue-i18n': { useI18n: () => ({ t }) },
      'trace/directive/overflow-tips': {},
      '../../static/img/spinner.svg': {},
      '../empty-status/empty-status': {},
      './text-highlighter': {},
      './value-options.scss': {},
    },
    new Map()
  ).default;
  const props = vue.shallowReactive({
    isPopover: true,
    show: false,
    fieldInfo: { field: 'tags.env', isEnableOptions: true },
    selected: [],
    search: '',
    limit: 20,
    getValueFn: () => new Promise(resolve => requests.push(resolve)),
  });
  const options = [];
  const view = scope.run(() =>
    Options.setup(props, {
      emit(event, list) {
        if (event === 'getOptions') options.push(list);
      },
    })
  );
  for (const show of [true, false, true]) {
    props.show = show;
    await vue.nextTick();
  }
  requests[1]({ list: [{ id: 'new' }], count: 1 });
  await new Promise(setImmediate);
  requests[0]({ list: [{ id: 'old' }], count: 1 });
  await new Promise(setImmediate);
  assert.deepEqual(view.localOptions.value, [{ id: 'new' }]);
  assert.deepEqual(options, [[{ id: 'new' }]]);
  assert.equal(getEventListeners(win, 'keydown').length, 1);
  scope.stop();
  assert.equal(getEventListeners(win, 'keydown').length, 0);
});

test('AI and notice coexist, toggling noise clears dispatch effects and requires a direction', async () => {
  const { rules } = context();
  const copy = cloneRule(rules[0]);
  copy.ai.alertChatIds = [' 001 ', '001', '900719925474099312'];
  assert.deepEqual(writeRule(copy).dispatch_config.ai_analysis.alert_chat_ids, ['001', '900719925474099312']);
  assert.equal('id' in writeRule(copy), false);
  assert.equal(rules[0].ai.alertChatIds.length, 1);
  const noise = toggleMode(copy, 'noise', true);
  assert.deepEqual(noise.noise.scopes, ['dispatch', 'ai']);
  assert.equal(noise.ai, undefined);
  assert.deepEqual(writeRule(noise).actions, []);
  noise.noise.scopes = [];
  assert.match(validateRule(noise, t), /降噪方向/);
  assert.equal(toggleMode(noise, 'ai', true).noise, undefined);
});

test('R3 取消标噪只恢复编辑中的动作，不覆盖其间的状态或匹配条件，也不把快照带入请求和克隆', async () => {
  const { rules } = context();
  const row = rules[0];
  const noise = toggleMode(row, 'noise', true);
  const payload = writeRule(noise);
  assert.deepEqual(payload.actions, []);
  assert.deepEqual(payload.user_groups, []);
  assert.deepEqual(payload.dispatch_config, {
    noise: true,
    noise_scopes: ['dispatch', 'ai'],
    noise_remark: '',
    ai_analysis: null,
  });
  assert.equal(cloneRule(noise).noise.previous, undefined);
  noise.enabled = false;
  noise.conditions = [{ field: 'ip', method: 'eq', values: [''], join: '' }];
  const restored = toggleMode(noise, 'noise', false);
  assert.deepEqual(writeRule(restored), writeRule({ ...row, enabled: false, conditions: noise.conditions }));
  assert.equal(validateRule(restored, t), '');
  const aiOnly = toggleMode(noise, 'ai', true);
  assert.equal(aiOnly.dispatch, false);
  assert.deepEqual(aiOnly.ai, row.ai);
  assert.equal(toggleMode(noise, 'dispatch', true).ai, undefined);
});

test('编辑时取消再重新开启告警分派或 AI 分析，恢复打开编辑时的初始配置', () => {
  const { rules } = context();
  const row = rules[0];
  const cleared = toggleMode(toggleMode(row, 'dispatch', false, row), 'ai', false, row);
  assert.equal(cleared.dispatch, false);
  assert.deepEqual(cleared.teams, []);
  assert.equal(cleared.ai, undefined);
  const dispatch = toggleMode(cleared, 'dispatch', true, row);
  assert.deepEqual(writeRule(dispatch).actions, writeRule(row).actions);
  assert.deepEqual(dispatch.teams, row.teams);
  assert.equal(dispatch.ai, undefined);
  const restored = toggleMode(dispatch, 'ai', true, row);
  assert.deepEqual(writeRule(restored), writeRule(row));
  restored.teams.push(9);
  restored.ai.alertChatIds.push('x');
  assert.deepEqual(row.teams, [1]);
  assert.deepEqual(row.ai.alertChatIds, ['a']);
  const created = newRule(1);
  assert.deepEqual(toggleMode(created, 'dispatch', true, created).notice, { enabled: true });
  assert.deepEqual(toggleMode(created, 'ai', true, created).ai, toggleMode(created, 'ai', true).ai);
});

test('仅 ITSM 规则取消再重勾告警分派，恢复流程且不偷偷开启普通通知', () => {
  const row = readRule({
    user_groups: [1],
    actions: [{ action_type: 'itsm', action_id: 2, is_enabled: true }],
    conditions: [{ field: 'ip', value: [''] }],
  });
  assert.equal(row.notice, undefined);
  const restored = toggleMode(toggleMode(row, 'dispatch', false, row), 'dispatch', true, row);
  assert.equal(restored.notice, undefined);
  assert.deepEqual(writeRule(restored).actions, [{ action_type: 'itsm', action_id: 2, is_enabled: true }]);
  assert.equal(validateRule(restored, t), '');
});

test('重新标噪时沿用快照中的降噪方向与备注，快照缺失时使用默认值', () => {
  const { rules } = context();
  const row = { ...rules[0], noise: undefined };
  const origin = { ...row, noise: { scopes: ['ai'], remark: '历史备注' } };
  const noise = toggleMode(row, 'noise', true, origin);
  assert.deepEqual(noise.noise.scopes, ['ai']);
  assert.equal(noise.noise.remark, '历史备注');
  noise.noise.scopes.push('dispatch');
  assert.deepEqual(origin.noise.scopes, ['ai']);
  const restored = toggleMode(noise, 'noise', false, origin);
  assert.equal(restored.noise, undefined);
  assert.deepEqual(writeRule(restored), writeRule(row));
  const fallback = toggleMode(row, 'noise', true, { ...origin, noise: { scopes: [], remark: '' } });
  assert.deepEqual(fallback.noise.scopes, ['dispatch', 'ai']);
  assert.equal(toggleMode(row, 'noise', true).noise.remark, '');
});

test('仅 ITSM 的草稿保留普通组，恢复后不偷偷开启普通通知，禁用的通知不参与升级校验', () => {
  const row = readRule({
    user_groups: [1],
    actions: [{ action_type: 'itsm', action_id: 2, is_enabled: true }],
    conditions: [{ field: 'ip', value: [''] }],
  });
  const restored = toggleMode(toggleMode(row, 'noise', true), 'dispatch', true);
  assert.deepEqual(writeRule(restored).actions, [{ action_type: 'itsm', action_id: 2, is_enabled: true }]);
  assert.equal(validateRule(restored, t), '');
  restored.notice = { enabled: false, upgrade: { enabled: true, teams: [1], interval: 1 } };
  assert.equal(validateRule(restored, t), '');
  assert.equal(writeRule(restored).actions[0].is_enabled, false);
  restored.notice.enabled = true;
  assert.match(validateRule(restored, t), /重复/);
  restored.teams = [];
  assert.match(validateRule(restored, t), /请选择告警组/);
});

test('R3 历史标签原样回写，新标签只解析第一个分隔符，批量修改不共用对象', () => {
  const original = [
    { key: 'clock', value: '08:00', display_key: '时间', display_value: '早上' },
    { key: 'key:part', value: ' a=b ' },
  ];
  const row = readRule({ additional_tags: original, user_groups: [1] });
  row.tags = parseTags([...row.tags.map(tagText), 'url=https://test.invalid/x?v=1'], row.tags);
  assert.deepEqual(writeRule(row).additional_tags, [...original, { key: 'url', value: 'https://test.invalid/x?v=1' }]);
  assert.deepEqual(ruleErrors(row, t, 'tags'), {});
  const copy = patchRule(newRule(), 'tags', row);
  copy.tags[0].value = '12:30';
  assert.equal(row.tags[0].value, '08:00');
  assert.match(ruleErrors({ ...row, tags: parseTags(['k:a&b']) }, t, 'tags').tags, /标签格式/);
});

test('校验提示位于控件右侧，支持键盘、纯文本内容和局部定位，恢复后不再输出错误态', () => {
  const vue = trace('vue');
  const { default: Field, focusFirstError } = load(
    'components/validation-field.tsx',
    {
      vue: { ...vue, useId: () => 'id' },
      'bkui-vue/lib/icon': { ExclamationCircleShape: 'i' },
    },
    new Map()
  );
  const control = vue.h('input');
  const render = message => Field.render.call({ ...Field.setup(), message, $slots: { default: () => [control] } });
  const message = '组名 <test> · 请检查规则';
  const wrapper = render(message);
  const tip = wrapper.children.at(-1);
  assert.equal(wrapper.props['aria-invalid'], 'true');
  assert.equal(tip.type, 'button');
  assert.equal(tip.props.type, 'button');
  assert.equal(tip.props['aria-label'], message);
  assert.equal(tip.children.at(-1).props.id, wrapper.props['aria-describedby']);
  assert.equal(tip.props['v-tippy'].content, message);
  assert.equal(tip.props['v-tippy'].allowHTML, false);
  assert.equal(tip.props['v-tippy'].placement, 'right');
  assert.match(tip.props['v-tippy'].trigger, /focus/);
  const calls = [];
  focusFirstError({
    querySelector: selector => {
      assert.equal(selector, '.ag-validation-tip');
      return { scrollIntoView: () => calls.push('scroll'), focus: () => calls.push('focus') };
    },
  });
  assert.deepEqual(calls, ['scroll', 'focus']);
  const valid = render();
  assert.equal(valid.props['aria-invalid'], undefined);
  assert.equal(valid.children.at(-1), undefined);
});

test('规则校验按控件返回原因，独立检查通知升级、标签、双群和降噪方向', () => {
  const row = {
    ...newRule(1),
    dispatch: true,
    tags: parseTags(['key:a', 'key=b']),
    notice: { enabled: true, upgrade: { enabled: true, interval: 0, teams: [] } },
    ai: { alertChatIds: ['a,b'], incidentChatIds: [] },
  };
  const issues = ruleErrors(row, t);
  assert.deepEqual(Object.keys(issues).sort(), [
    'alertChatIds',
    'conditions',
    'incidentChatIds',
    'tags',
    'teams',
    'upgradeInterval',
    'upgradeTeams',
  ]);
  assert.match(issues.alertChatIds, /告警分析/);
  assert.match(issues.incidentChatIds, /故障分析/);
  assert.equal(ruleErrors(row, t, 'actions').conditions, undefined);
  assert.deepEqual(ruleErrors(row, t, 'upgrade'), {
    upgradeInterval: '升级间隔必须为正整数',
    upgradeTeams: '请选择升级告警组',
  });
  assert.deepEqual(ruleErrors(row, t, 'teams'), { teams: '请选择告警组' });
  row.notice.upgrade.enabled = false;
  assert.deepEqual(ruleErrors(row, t, 'upgrade'), {});
  const noise = toggleMode(row, 'noise', true);
  assert.deepEqual(ruleErrors(noise, t, 'actions'), {});
  noise.noise.scopes = [];
  assert.deepEqual(ruleErrors(noise, t, 'actions'), { scopes: '请至少选择一个降噪方向' });
});

function formHarness() {
  const vue = trace('vue');
  const group = { id: 1, name: '测试组' };
  const store = { groupMap: new Map([[1, group]]), editable: g => !!g, data: { groups: [group] } };
  const events = [],
    focused = [];
  const dependencies = {
    vue: { ...vue, useTemplateRef: () => vue.shallowRef('form') },
    'vue-i18n': { useI18n: () => ({ t }) },
    'bkui-vue': {},
    './rule-fields': {},
    './priority-badge': {},
    './select-options': {},
    './action-menu': {},
    './validation-field': { focusFirstError: target => focused.push(target) },
    '../store/governance': { useGovernanceStore: () => store },
  };
  const scope = vue.effectScope();
  const setup = (file, props) =>
    scope.run(() =>
      load(`components/${file}.tsx`, dependencies, new Map()).default.setup(props, {
        emit: (...args) => events.push(args),
      })
    );
  return { vue, setup, events, focused, stop: () => scope.stop() };
}

test('抽屉首次提交才标错，展开出错区块，连续提交重新定位，修改后只清除相关提示', async ctx => {
  const { vue, setup, events, focused, stop } = formHarness();
  ctx.after(stop);
  const initial = { ...newRule(), dispatch: true, ai: { alertChatIds: [], incidentChatIds: [] } };
  const props = vue.shallowReactive({ initial });
  const form = setup('rule-editor', props);
  form.collapsed.value = ['dispatch', 'ai'];
  assert.deepEqual(form.errors.value, {});
  form.submit();
  await vue.nextTick();
  assert.deepEqual(form.collapsed.value, []);
  assert.deepEqual(Object.keys(form.errors.value).sort(), [
    'alertChatIds',
    'conditions',
    'groupId',
    'incidentChatIds',
    'teams',
  ]);
  form.patch({ ...initial, groupId: 1, teams: [2], conditions: [{ field: 'ip', method: 'eq', values: [''] }] });
  assert.deepEqual(Object.keys(form.errors.value), ['alertChatIds', 'incidentChatIds']);
  form.collapsed.value = ['dispatch', 'ai'];
  form.submit();
  await vue.nextTick();
  assert.deepEqual(form.collapsed.value, ['dispatch']);
  assert.deepEqual(focused, ['form', 'form']);
  assert.ok(events.every(([name]) => name !== 'save'));
  form.patch({ ...form.row.value, ai: { alertChatIds: ['001'], incidentChatIds: ['002'] } });
  form.submit();
  assert.equal(events.at(-1)[0], 'save');
  assert.deepEqual(form.errors.value, {});
  props.fieldErrors = { teams: '无效组', alertChatIds: '无效群' };
  await vue.nextTick();
  assert.deepEqual(form.collapsed.value, []);
  form.patch({ ...form.row.value, teams: [3] });
  assert.deepEqual(form.errors.value, { alertChatIds: '无效群' });
  const actions = setup('rule-editor', {
    initial: { ...newRule(), dispatch: true },
    actionsOnly: true,
    showErrors: true,
  });
  assert.deepEqual(actions.errors.value, { teams: '请选择告警组' });
  const historical = setup('rule-editor', {
    initial: { ...newRule(), id: 1, ai: { alertChatIds: ['001'], incidentChatIds: ['002'] }, tags: parseTags(['bad']) },
    actionsOnly: true,
  });
  historical.submit();
  assert.equal(historical.standaloneAttributes.value, true);
  assert.equal(historical.errors.value.modes, undefined);
  assert.match(historical.errors.value.tags, /标签格式/);
  historical.patch(toggleMode(historical.row.value, 'dispatch', true));
  assert.equal(historical.errors.value.modes, undefined);
  assert.match(historical.errors.value.tags, /标签格式/);
});

test('批量校验只检查实际变更行，冲突定位到正在批改的控件，并保留规则组及行标识', async ctx => {
  const { vue, setup, events, focused, stop } = formHarness();
  ctx.after(stop);
  const row = {
    ...newRule(1),
    id: 123,
    dispatch: true,
    teams: [1],
    notice: { enabled: true, upgrade: { enabled: true, interval: 5, teams: [2] } },
  };
  const noise = toggleMode({ ...newRule(1), id: 99 }, 'noise', true);
  const rows = [noise, row];
  const form = setup('batch-edit', { field: 'teams', rows });
  form.form.value = { ...form.form.value, teams: [2] };
  assert.deepEqual(form.errors.value, {});
  form.save();
  await vue.nextTick();
  assert.equal(form.targets.value.length, 1);
  assert.match(form.errors.value.teams, /测试组 · #123 · .*重复/);
  assert.deepEqual(focused, ['form']);
  assert.equal(events.length, 0);
  form.form.value = { ...form.form.value, teams: [1] };
  form.save();
  assert.deepEqual(form.errors.value, {});
  assert.equal(events.length, 0);
  form.form.value = { ...form.form.value, teams: [3] };
  form.save();
  assert.deepEqual(events[0][1], [row]);
  assert.deepEqual(events[0][2][0].teams, [3]);
  const ai = setup('batch-edit', { field: 'ai', rows });
  ai.save();
  assert.deepEqual(Object.keys(ai.errors.value), ['alertChatIds', 'incidentChatIds']);
});

test('batch edit replaces only the requested field and never converts mixed actions implicitly', async () => {
  const { rules } = context();
  assert.ok(batchReason(rules[2], 'teams', t));
  assert.ok(batchReason(rules[3], 'teams', t));
  assert.equal(batchReason(rules[2], 'enabled', t), '');
  const edit = patchRule(rules[0], 'conditions', rules[1]);
  assert.equal(edit.conditions.length, 1);
  assert.notEqual(edit.conditions, rules[1].conditions);
  assert.deepEqual(edit.ai, rules[0].ai);
  edit.notice.upgrade.teams = [1];
  assert.match(validateRule(edit, t), /重复/);
  edit.notice.upgrade.teams = [3];
  edit.enabled = false;
  edit.conditions = [];
  assert.match(validateRule(edit, t), /匹配规则/);
});

test('batch preview skips identical writes and preserves individual escalation settings when disabling', async () => {
  const { previewPatch } = load('utils/rules');
  const { rules } = context();
  const [row, , noise, onlyAI] = rules;
  const form = { ...newRule(), notice: { enabled: true } };
  assert.match(previewPatch(row, 'enabled', form, t).reason, /当前值一致/);
  assert.match(previewPatch(noise, 'upgrade', form, t).reason, /标噪/);
  assert.match(previewPatch(onlyAI, 'ai', form, t).reason, /没有其他/);
  const { next, reason } = previewPatch(row, 'upgrade', form, t);
  assert.equal(reason, '');
  assert.equal(row.notice.upgrade.enabled, true);
  assert.deepEqual(next.notice.upgrade, { ...row.notice.upgrade, enabled: false });
  assert.match(previewPatch(next, 'upgrade', form, t).reason, /当前值一致/);
  const normalized = { ...row.ai, alertChatIds: [` ${row.ai.alertChatIds[0]} `] };
  assert.match(previewPatch(row, 'ai', { ...form, ai: normalized }, t).reason, /当前值一致/);
});

test('筛选后修改单行仍包含同组超过千条规则、停用行和组设置', async () => {
  const ctx = context({ size: 1001 });
  const entry = await entryFor(ctx);
  const body = writeDraft(entry.change.draft);
  assert.equal(body.rules.length, 1001);
  assert.ok(body.rules.some(row => !row.is_enabled));
  assert.deepEqual(body.settings, { public_conditions: false });
  assert.equal(validateChange(entry.change, 2, ctx.groups, t), '');
  entry.change.draft.rules.pop();
  assert.match(validateChange(entry.change, 2, ctx.groups, t), /删除/);
});

test('reject duplicate, foreign and unconfirmed deletion, accept explicit deletions', async () => {
  const ctx = context();
  const { change } = await entryFor(ctx);
  const validate = () => validateChange(change, 2, ctx.groups, t);
  const first = change.draft.rules[0];
  change.draft.rules.push(first);
  assert.match(validate(), /重复/);
  change.draft.rules.pop();
  first.groupId = 17;
  assert.match(validate(), /归属/);
  first.groupId = 1;
  change.draft.rules = [];
  assert.match(validate(), /删除/);
  change.deleted = change.base.rules.map(row => row.id);
  assert.equal(validate(), '');
});

test('previews never write, stale data invalidates confirmation and protects concurrent edits', async () => {
  const ctx = context();
  const a = await entryFor(ctx);
  const b = await entryFor(ctx);
  await previewEntry(ctx, a, time);
  await previewEntry(ctx, b, time);
  assert.equal((await ctx.source.rules([1]))[0].enabled, true);
  ctx.source.save = expectWrite(ctx, 1, a.change.draft.rules);
  await commitEntry(ctx, a);
  await commitEntry(ctx, b);
  assert.equal(a.state, 'confirmed');
  assert.equal(b.state, 'failed');
  assert.match(b.error, /其他人/);
  await assert.rejects(entryFor(ctx), /其他人/);
});

test('写入超时后通过回读确认新增行，不重复提交', async () => {
  const ctx = context();
  const entry = await entryFor(ctx);
  const rows = entry.change.draft.rules;
  rows.push(cloneRule(rows[0]));
  const confirm = expectWrite(ctx, 1, [...rows.slice(0, -1), { ...rows.at(-1), id: 5 }]);
  let writes = 0;
  ctx.source.save = body => {
    writes++;
    confirm(body);
    throw new Error('timeout');
  };
  await previewEntry(ctx, entry, time);
  await commitEntry(ctx, entry);
  assert.equal(entry.state, 'uncertain');
  await previewEntry(ctx, entry, time);
  await commitEntry(ctx, entry);
  assert.equal(entry.state, 'confirmed');
  assert.equal(entry.saved.rules.length, 4);
  assert.equal(writes, 1);
});

test('confirmation applies only to the previewed body and rejects conflicting deletion intents', async () => {
  const ctx = context();
  const row = ctx.rules[0];
  await assert.rejects(mergeRows(ctx, [row], [row], [row.id]), /归属/);
  await assert.rejects(mergeRows(ctx, [row], [], [row.id + 1]), /归属/);
  await assert.rejects(mergeRows(ctx, [row], [row, row]), /重复/);
  const entry = await entryFor(ctx);
  await previewEntry(ctx, entry, time);
  entry.change.draft.rules[0].tags = parseTags(['team:changed']);
  await commitEntry(ctx, entry);
  assert.equal(entry.state, 'failed');
  assert.match(entry.error, /重新预览/);
  assert.equal((await ctx.source.rules([1]))[0].enabled, row.enabled);
  await previewEntry(ctx, entry, time);
  ctx.source.save = expectWrite(ctx, 1, entry.change.draft.rules);
  await commitEntry(ctx, entry);
  assert.equal(entry.state, 'confirmed');
});

test('A3 occurs only on confirmation and recovery uses the same ID after A6 failure', async () => {
  const ctx = context();
  const group = { name: 'test', priority: 42, bizId: 2, settings: {}, editable: true };
  const row = cloneRule(ctx.rules[0]);
  row.groupId = undefined;
  const entry = createEntry({ base: { group, rules: [] }, draft: { group, rules: [row] }, deleted: [] });
  let created;
  ctx.source.create = input => {
    assert.equal(created, undefined);
    created = { ...input, id: 3, version: 2 };
    return created;
  };
  ctx.source.group = () => created;
  await previewEntry(ctx, entry, time);
  assert.equal(created, undefined);
  ctx.source.save = () => Promise.reject(new Error('timeout'));
  await commitEntry(ctx, entry);
  assert.equal(entry.createdId, 3);
  assert.equal(entry.state, 'uncertain');
  ctx.source.save = expectWrite(ctx, 3, [{ ...row, groupId: 3, id: 5 }]);
  await previewEntry(ctx, entry, time);
  await commitEntry(ctx, entry);
  assert.equal(entry.state, 'confirmed', entry.error);
  assert.equal(entry.saved.group.id, 3);
});

test('unsupported version forbids preview and save, failed reads never manufacture a blank row', async () => {
  const ctx = context({ version: 1 });
  await assert.rejects(entryFor(ctx), /R2/);
  ctx.source.rules = () => Promise.reject(new Error('offline'));
  await assert.rejects(readGroupData(ctx.source, 1, t), /offline/);
  assert.equal(newRule().enabled, true);
});

test('missing extensions stay omitted, explicit deactivation is serialized, invalid AI IDs cannot be coerced', async () => {
  const { rules } = context();
  const previous = writeRule(rules[0]);
  delete previous.dispatch_config;
  const rule = readRule(previous);
  assert.equal('dispatch_config' in writeRule(rule), false);
  assert.deepEqual(writeRule(cloneRule(rule)).dispatch_config, { ai_analysis: null, noise: false });
  assert.deepEqual(writeRule(toggleMode(rules[0], 'ai', false)).dispatch_config, { ai_analysis: null, noise: false });
  for (const ids of [[], [' '], ['x,y'], ['x，y'], [12], [null]]) {
    rule.ai = { alertChatIds: ids, incidentChatIds: ['b'] };
    assert.match(validateRule(rule, t), /企微群/);
  }
});

test('unchanged legacy priority is preserved, group renames and priorities respect R2 constraints', () => {
  const original = { id: 1, name: 'Existing', priority: -999 };
  const groups = [original, { id: 3, name: 'Taken', priority: 61 }];
  const check = patch => validateGroup({ ...original, ...patch }, groups, original, t);
  assert.equal(check({ name: 'Renamed' }), '');
  for (const name of ['  ', 'Taken ', 'Datalink BuiltIn Test', 'a'.repeat(129)]) assert.ok(check({ name }));
  for (const priority of [0, -1, 1.1, 61, 10001]) assert.ok(check({ priority }));
  assert.equal(check({ priority: 10000 }), '');
});

test('server validation messages reference submitted rows even if the list has a different order', async () => {
  const { change } = await entryFor(context());
  const draft = change.draft;
  const e = {
    data: { message: 'failed', data: { rules: [{}, { dispatch_config: { ai_analysis: ['missing IDs'] } }] } },
  };
  assert.equal(errorText(e, 'error', draft, t), `第 2 行，#${draft.rules[1].id} · missing IDs`);
  assert.equal(errorText({ data: { error_details: { popup_message: 'popup', detail: 'detail' } } }, 'error'), 'popup');
  assert.equal(errorText({ data: { user_groups: ['missing team'] } }, 'error'), 'missing team');
  assert.equal(errorText({}, 'error'), 'error');
});

test('popup style tokens fall back to readable error details', () => {
  for (const theme of ['error', 'primary', 'warning', 'danger']) {
    assert.equal(
      errorText({ data: { error_details: { popup_message: theme, detail: '真实错误详情' } } }, 'fallback'),
      '真实错误详情'
    );
  }
  assert.equal(
    errorText(
      {
        result: false,
        code: 500,
        message: '服务器内部错误',
        error_details: { type: 'UnknownError', overview: '服务内部异常', detail: 'None', popup_message: 'danger' },
      },
      'fallback'
    ),
    '服务内部异常'
  );
  assert.equal(
    errorText({ message: '服务器内部错误', error_details: { popup_message: 'danger' } }, 'fallback'),
    '服务器内部错误'
  );
});

test('接口按提交时规则顺序定位嵌套字段，不把异常消息或未知下标标在输入控件上', async () => {
  const {
    change: { draft },
  } = await entryFor(context());
  const fields = readFieldErrors(
    {
      data: {
        data: {
          group_name: ['重名'],
          priority: ['已占用'],
          rules: [
            {},
            {
              user_groups: ['请选择告警组'],
              conditions: [{ field: ['字段无效'] }],
              additional_tags: ['标签重复'],
              actions: [
                { upgrade_config: { upgrade_interval: ['间隔无效'], user_groups: ['通知组重复'] } },
                { action_id: ['流程不存在'] },
              ],
              dispatch_config: { ai_analysis: { incident_chat_ids: ['故障群不存在'] } },
            },
          ],
        },
      },
    },
    draft
  );
  assert.deepEqual(fields.group, { name: '重名', priority: '已占用' });
  assert.equal(fields.rows.size, 1);
  assert.deepEqual(fields.rows.get(draft.rules[1].key), {
    teams: '请选择告警组',
    conditions: '字段无效',
    tags: '标签重复',
    process: '流程不存在',
    upgradeInterval: '间隔无效',
    upgradeTeams: '通知组重复',
    incidentChatIds: '故障群不存在',
  });
  assert.equal(readFieldErrors(new TypeError('request timeout'), draft), undefined);
  assert.equal(readFieldErrors({ name: 'TimeoutError', message: 'request timeout' }, draft), undefined);
  assert.equal(
    readFieldErrors({ message: '无权限', data: { rules: [{}, {}, {}, { conditions: ['错误'] }] } }, draft),
    undefined
  );
  assert.equal(readFieldErrors({ data: { error_details: { popup_message: '名称冲突' } } }, draft), undefined);
});

test('preview associates new rows with temporary keys when a disabled existing rule is missing', async () => {
  const { groups, rules } = context();
  const copy = cloneRule(rules[1]);
  const group = groups.find(item => item.id === 1);
  const draft = { group, rules: [{ ...rules[0], enabled: false }, copy, rules[1]] };
  const [preview] = readMatches(
    [
      {
        group_id: 1,
        group_name: group.name,
        priority: group.priority,
        alerts_count: 0,
        rules: [
          { ...writeRule(copy), alerts: [] },
          { ...writeRule(rules[1]), alerts: [] },
        ],
      },
    ],
    draft
  );
  assert.deepEqual(
    preview.matches.map(item => item.rule.key),
    [copy.key, rules[1].key]
  );
});

test('new unknown actions between preview and commit invalidate the snapshot without writing', async () => {
  const ctx = context();
  const entry = await entryFor(ctx);
  await previewEntry(ctx, entry, time);
  const rules = ctx.source.rules;
  ctx.source.rules = async ids => {
    const rows = await rules(ids);
    rows[0].unsupported = true;
    return rows;
  };
  await commitEntry(ctx, entry);
  assert.equal(entry.state, 'failed');
  assert.match(entry.error, /其他人/);
  assert.equal((await rules([1]))[0].enabled, true);
});

test('preview distinguishes hit count, distinct alerts and partially or fully suppressed actions', async () => {
  const ctx = context();
  const sample = { id: '90071992547409931234', alert_name: 'Critical CPU', severity: 2, content: 'CPU', time: 1796601620 };
  const first = {
    ...writeRule(ctx.rules[0]),
    alerts: [
      {
        ...sample,
        action_types: ['ai_analysis'],
        suppressed_actions: { notice: 'noise_won' },
      },
    ],
  };
  const noise = {
    ...writeRule(ctx.rules[2]),
    alerts: [
      {
        ...sample,
        action_types: ['noise'],
        noise_scopes: ['dispatch'],
        suppressed_noise_scopes: { ai: 'ordinary_at_same_priority' },
      },
    ],
  };
  const low = {
    ...writeRule(ctx.rules[1]),
    alerts: [],
    suppressed_alerts: [
      {
        ...sample,
        action_types: [],
        suppressed_actions: { notice: 'noise_won' },
      },
    ],
  };
  const groups = readMatches([
    { group_id: 2, group_name: 'abc', priority: 200, alerts_count: 2, rules: [first, noise] },
    { group_id: 3, group_name: 'def', priority: 199, alerts_count: 0, rules: [low] },
  ]);
  assert.deepEqual(sampleStats(groups), { count: 2, unique: 1, suppressed: 1 });
  assert.equal(countAlerts(resultRows(groups, 'ai', 'cpu')), 1);
  assert.equal(resultRows(groups, 'ai', 'missing').length, 0);
  assert.equal(resultRows(groups, 'noise')[0].sample.id, sample.id);
  assert.equal(resultRows(groups, 'noise')[0].sample.time, 1796601620);
  assert.equal(readSample({ ...sample, action_types: [], time: undefined }, false).time, undefined);
  assert.deepEqual(resultRows(groups, 'noise')[0].sample.blockedScopes, { ai: 'ordinary_at_same_priority' });
  const rows = resultRows(groups, 'dispatch');
  assert.equal(countAlerts(rows), 0);
  const dispatchGroups = groupMatches(groups, rows, 'dispatch', '');
  assert.equal(dispatchGroups.length, 2);
  assert.deepEqual(
    dispatchGroups.map(group => group.rowCount),
    [1, 1]
  );
  assert.equal(resultRows(groups, 'dispatch', 'def')[0].effective, false);
});

test('group row count matches expanded records when one alert hits multiple rules', () => {
  const ctx = context();
  const sample = { id: '1', alert_name: 'CPU', severity: 2, content: 'CPU' };
  const alert = { ...sample, action_types: ['ai_analysis'] };
  const first = { ...writeRule(ctx.rules[0]), alerts: [alert] };
  const second = { ...writeRule(ctx.rules[0]), id: 2, alerts: [alert] };
  const groups = readMatches([
    { group_id: 1, group_name: '1', priority: 1, alerts_count: 2, rules: [first, second] },
  ]);
  const rows = resultRows(groups, 'ai');
  assert.equal(countAlerts(rows), 1);
  assert.equal(groupMatches(groups, rows, 'ai', '')[0].rowCount, 2);
});

test('本地追加等待 300 毫秒，重复操作、切换结果和卸载均不会追加旧批次', ctx => {
  const vue = trace('vue');
  const { useResultLimit } = load(
    'hooks/use-result-limit',
    {
      vue,
      '@vueuse/core': trace('@vueuse/core'),
    },
    new Map()
  );
  ctx.mock.timers.enable({ apis: ['setTimeout'] });
  const scope = vue.effectScope();
  ctx.after(() => scope.stop());
  const [rows, rules] = scope.run(() => [useResultLimit(50), useResultLimit(10)]);

  rows.loadMore();
  ctx.mock.timers.tick(299);
  assert.equal(rows.loading.value, true);
  assert.equal(rows.limit.value, 50);
  rows.loadMore();
  ctx.mock.timers.tick(1);
  assert.equal(rows.loading.value, false);
  assert.equal(rows.limit.value, 100);

  rules.loadMore();
  rules.reset();
  ctx.mock.timers.tick(300);
  assert.equal(rules.loading.value, false);
  assert.equal(rules.limit.value, 10);
  rules.loadMore();
  ctx.mock.timers.tick(300);
  assert.equal(rules.limit.value, 20);

  rules.loadMore();
  scope.stop();
  ctx.mock.timers.tick(300);
  assert.equal(rules.loading.value, false);
  assert.equal(rules.limit.value, 20);
});

test('告警治理语言包包含规则 ID 英文文案', () => {
  const lang = load('../../../monitor-pc/lang/alarm-governance').default;
  assert.equal(lang['规则 ID'], 'Rule ID');
});

test('调试和历史结果保留原有数据列，补数时占稳图标位并禁用正文', async () => {
  const vue = trace('vue');
  const { renderToString } = trace('vue/server-renderer');
  const jsx = { vue, 'vue/jsx-runtime': trace('vue/jsx-runtime') };
  const hoverActions = [];
  const ResultAlertCell = load(
    'components/result-alert-cell.tsx',
    {
      ...jsx,
      'bkui-vue': { Loading: ({ mode }) => vue.h('i', { 'data-mode': mode }) },
      'tippy.js': {
        default: (anchor, options) => ({
          state: { isDestroyed: false },
          show: () => hoverActions.push({ anchor, text: options.content, allowHTML: options.allowHTML }),
          destroy: () => hoverActions.push('close'),
        }),
      },
    },
    new Map()
  ).default;
  const ResultTable = load(
    'components/result-table.tsx',
    {
      ...jsx,
      '@vueuse/core': trace('@vueuse/core'),
      'vue-i18n': { useI18n: () => ({ t }) },
      '@blueking/date-picker': {},
      'monitor-common/utils/alarm-center-router': {},
      '../store/governance': { useGovernanceStore: () => ({}) },
      './result-load-more': {},
      './rule-conditions': {},
      '@/components/empty-status/empty-status': {},
      './result-alert-cell': { default: ResultAlertCell },
      '@blueking/tdesign-ui': {
        PrimaryTable({ columns, data }) {
          const [row] = data;
          assert.equal(columns.find(col => col.colKey === 'time').sorter, !!row.history);
          const cells = columns.filter(col => ['content', 'match'].includes(col.colKey));
          return vue.h(
            'div',

            { 'data-columns': columns.map(col => col.colKey).join(',') },
            cells.map(col => col.cell(null, { row }))
          );
        },
      },
    },
    new Map()
  ).default;

  const sample = { id: '179660162000000001', content: '告警正文' };
  const render = ({ alert, history = false, flat = history } = {}) =>
    renderToString(
      vue.h(ResultTable, {
        alertDetails: { getAlert: () => alert },
        flat,
        history,
        rows: [history ? { history, rule: { id: 19 }, sample: { ...sample, time: 1796601620 } } : { sample }],
      })
    );

  const queued = await render();
  assert.match(queued, /data-columns="name,time,content"/);
  assert.match(queued, /aria-busy="true"/);
  assert.match(queued, /class="ag-result-alert-icon-slot"[^>]*><i data-mode="spin"/);
  assert.match(queued, /<button[^>]* disabled/);

  const loading = await render({ flat: true, alert: { status: 'loading', dataType: 'event' } });
  assert.match(loading, /data-columns="name,time,content,groupName"/);
  assert.match(loading, /<button[^>]* disabled/);
  assert.doesNotMatch(loading, /icon-shijianjiansuo/);

  const ready = await render({ history: true, alert: { status: 'ready', dataType: 'event' } });
  assert.match(ready, /data-columns="name,time,content,groupName,match"/);
  assert.match(ready, /class="ag-result-alert-icon-slot"[^>]*><i[^>]*icon-shijianjiansuo/);
  assert.match(ready, /规则 ID · 19/);
  assert.doesNotMatch(ready, /disabled|data-mode="spin"/);

  const empty = await render({ alert: { status: 'empty' } });
  assert.match(empty, /class="ag-result-alert-icon-slot"/);
  assert.doesNotMatch(empty, /disabled|data-mode="spin"/);

  const props = { content: '告警 <原文>', loading: false };
  let actions;
  const Harness = vue.defineComponent({
    setup() {
      actions = ResultAlertCell.setup(props, { emit: event => hoverActions.push(event) });
      return () => null;
    },
  });
  await renderToString(vue.h(Harness));
  const wrapper = {};
  const target = { clientWidth: 120, scrollWidth: 120, getAttribute: () => null, parentElement: wrapper };
  const event = { currentTarget: target };
  actions.showTooltip(event);
  target.scrollWidth = 180;
  props.loading = true;
  actions.showTooltip(event);
  assert.deepEqual(hoverActions, []);

  props.loading = false;
  actions.showTooltip(event);
  actions.openContent(event);
  actions.hideTooltip();
  assert.deepEqual(hoverActions, [{ anchor: wrapper, text: props.content, allowHTML: false }, 'close', 'click']);
});

test('结果表加载更多接入 useResultLimit 并透传 loading 与 load 事件', async () => {
  const vue = trace('vue');
  const { renderToString } = trace('vue/server-renderer');
  const jsx = { vue, 'vue/jsx-runtime': trace('vue/jsx-runtime') };
  const loading = vue.shallowRef(false);
  const limit = vue.shallowRef(50);
  let requestedPageSize;
  let loadMoreCalls = 0;
  const captured = [];
  const ResultLoadMore = vue.defineComponent({
    name: 'ResultLoadMoreStub',
    props: { hasMore: Boolean, loading: Boolean },
    setup(props, { attrs }) {
      captured.push({ hasMore: props.hasMore, loading: props.loading, onLoad: attrs.onLoad });
      return () => vue.h('div', { class: 'ag-result-load-more-stub', 'data-loading': String(props.loading) });
    },
  });
  const ResultTable = load(
    'components/result-table.tsx',
    {
      ...jsx,
      'vue-i18n': { useI18n: () => ({ t }) },
      '@blueking/date-picker': {},
      'monitor-common/utils/alarm-center-router': {},
      '../store/governance': { useGovernanceStore: () => ({}) },
      '../hooks/use-result-limit': {
        useResultLimit(size) {
          requestedPageSize = size;
          return {
            limit,
            loading,
            loadMore: () => {
              loadMoreCalls += 1;
            },
            reset: () => {
              limit.value = size;
            },
          };
        },
      },
      './result-load-more': { default: ResultLoadMore },
      './rule-conditions': {},
      '@/components/empty-status/empty-status': {},
      './result-alert-cell': { default: vue.defineComponent({ render: () => vue.h('span') }) },
      '@blueking/tdesign-ui': { PrimaryTable: () => vue.h('div', { class: 'ag-table-stub' }) },
    },
    new Map()
  ).default;
  const rows = Array.from({ length: 60 }, (_, index) => ({
    sample: { id: String(index + 1), time: 1796601620 + index },
  }));
  const render = () =>
    renderToString(
      vue.h(ResultTable, {
        alertDetails: { getAlert: () => undefined },
        rows,
      })
    );

  const first = await render();
  assert.equal(requestedPageSize, 50);
  assert.match(first, /data-loading="false"/);
  assert.equal(captured.length, 1);
  assert.equal(captured[0].hasMore, true);
  assert.equal(captured[0].loading, false);
  assert.equal(typeof captured[0].onLoad, 'function');
  captured[0].onLoad();
  assert.equal(loadMoreCalls, 1);

  loading.value = true;
  const second = await render();
  assert.match(second, /data-loading="true"/);
  assert.equal(captured.at(-1).loading, true);
});

test('抽屉按已渲染行分批补查，同告警去重，折叠后只查询剩余表格的新增 ID', async ctx => {
  const vue = trace('vue');
  const batches = [];
  const { useResultAlertDetails } = load(
    'hooks/use-result-alert-details',
    {
      vue,
      '../services/result-alert-content': {
        fetchResultAlertContent: (bizId, samples, range, signal) =>
          new Promise((resolve, reject) => batches.push({ bizId, samples, range, signal, resolve, reject })),
      },
    },
    new Map()
  );
  const scope = vue.effectScope();
  ctx.after(() => scope.stop());
  const queryLoading = vue.shallowRef(false);
  const details = scope.run(() => useResultAlertDetails({ bizId: 11, range: [1700000000, 1700005000], queryLoading }));
  const row = number => ({ sample: { id: String(number) } });
  const settle = () => new Promise(resolve => setImmediate(resolve));
  const main = Symbol();
  const collapsed = Symbol();
  const initial = Array.from({ length: 50 }, (_, index) => row(index + 1));
  details.setRows(main, initial);
  details.setRows(collapsed, [row(1), row(51)]);
  await settle();
  assert.equal(batches.length, 1);
  assert.deepEqual(
    batches[0].samples,
    initial.map(entry => entry.sample)
  );

  details.setRows(collapsed, []);
  details.setRows(main, [...initial, row(52)]);
  batches[0].resolve(new Map([['1', { dataType: 'event', detail: { name: '只读告警' } }]]));
  await settle();
  assert.equal(details.getAlert('1').status, 'ready');
  assert.equal(details.getAlert('2').status, 'empty');
  assert.equal(batches.length, 2);
  assert.deepEqual(batches[1].samples, [row(52).sample]);

  batches[1].reject({ status: 500 });
  await settle();
  assert.equal(details.getAlert('52').status, 'error');
  details.setRows(main, [row(52), row(1)]);
  await settle();
  assert.equal(batches.length, 2);
  details.retry('52');
  assert.deepEqual(batches[2].samples, [row(52).sample]);

  queryLoading.value = true;
  assert.equal(batches[2].signal.aborted, true);
  batches[2].resolve(new Map([['52', { detail: { name: '过期结果' } }]]));
  await settle();
  assert.equal(details.getAlert('52'), undefined);
  details.setRows(main, []);
  queryLoading.value = false;
  await settle();
  assert.equal(batches.length, 3);
});

test('告警详情批量查询保留字符串 ID，时间覆盖建档与发生，回包按当前业务和 ID 匹配', async () => {
  const id = '179660162000000002';
  const old = '179650161000000001';
  const modelCache = new Map();
  const { MetricDetailV2 } = load(
    '../../../monitor-pc/pages/query-template/typings/metric',
    { '../../../constant/constant': {}, 'monitor-common/utils': { random: () => 'metric' } },
    modelCache
  );
  const { QueryConfig } = load(
    '../../../monitor-pc/pages/query-template/typings/query-config',
    { 'monitor-common/utils': { random: () => 'query' } },
    modelCache
  );
  const picked = {
    name: '数据含义',
    expression: 'a / b',
    query_configs: [
      null,
      {
        alias: 'a',
        metric_id: 'metric-id',
        agg_method: 'COUNT',
        agg_interval: 120,
        agg_dimension: { host: { display_name: '主机' } },
        agg_condition: [{ key: 'host', method: 'eq', value: ['sample', 10] }],
        functions: [{ id: 'offset', params: [{ value: 30 }] }],
      },
      { alias: 'b', agg_interval: '2m', agg_dimension: ['namespace'] },
    ],
  };
  const signal = new AbortController().signal;
  const { fetchResultAlertContent } = load(
    'services/result-alert-content',
    {
      'monitor-pc/pages/query-template/components/utils/utils': { getMethodIdForLowerCase: method => method },
      'monitor-pc/pages/query-template/typings': { MetricDetailV2, QueryConfig },
      'monitor-api/modules/alert_v2': {
        async searchAlert(params, options) {
          assert.deepEqual(params.bk_biz_ids, [11]);
          assert.deepEqual(params.conditions, [{ key: 'id', method: 'eq', value: [id, old] }]);
          assert.equal(params.page_size, 2);
          assert.equal(params.start_time, 1796501610 - 3600);
          assert.equal(params.end_time, 1796601700 + 3600);
          assert.equal(params.show_overview, false);
          assert.equal(params.show_aggs, false);
          assert.equal(options.signal, signal);
          assert.equal(options.reject403, true);
          return {
            alerts: [
              { id: old, bk_biz_id: 17, items: [{ name: '其他业务' }] },
              {
                id,
                bk_biz_id: '11',
                data_type: 'time_series',
                metric_display: [{ id: 'metric-id', name: '指标名称' }],
                items: [picked],
              },
              { id: '179660162000000003', bk_biz_id: 11 },
            ],
          };
        },
      },
    },
    new Map()
  );
  const result = await fetchResultAlertContent(11, [{ id, time: 1796601700 }, { id: old }], [1, 2], signal);
  assert.deepEqual([...result.keys()], [id]);
  const { dataType, detail } = result.get(id);
  const { queries, ...heading } = detail;
  assert.equal(dataType, 'time_series');
  assert.deepEqual(heading, { name: '数据含义', expression: 'a / b', originSql: undefined });
  assert.equal(queries.length, 2);
  const [query, legacyQuery] = queries;
  assert.ok(query instanceof QueryConfig);
  assert.ok(query.metricDetail instanceof MetricDetailV2);
  assert.equal(query.alias, 'a');
  assert.equal(query.metricDetail.metric_field_name, '指标名称');
  assert.equal(query.metricDetail.metric_id, 'metric-id');
  assert.equal(query.agg_method, 'COUNT');
  assert.equal(query.agg_interval, 120);
  assert.deepEqual(query.agg_dimension, ['host']);
  assert.deepEqual(query.metricDetail.dimensionList, [{ id: 'host', name: '主机' }]);
  assert.deepEqual(query.agg_condition, [{ key: 'host', method: 'eq', value: ['sample', '10'] }]);
  assert.deepEqual(query.functions, [{ id: 'offset', params: [{ id: '', value: '30' }] }]);
  assert.equal(legacyQuery.metric_id, undefined);
  assert.equal(legacyQuery.agg_interval, 120);
  assert.deepEqual(legacyQuery.agg_dimension, ['namespace']);

  const vue = trace('vue');
  const Detail = load('components/result-alert-detail.tsx', {
    vue,
    'vue/jsx-runtime': trace('vue/jsx-runtime'),
    'vue-i18n': { useI18n: () => ({ t }) },
    '@/components/promql-editor/promql-editor': {
      default: ({ readonly, value }) => vue.h('pre', { 'data-readonly': readonly }, value),
    },
    '@/pages/alarm-center/components/alarm-table/components/query-config-viewer/query-config-viewer': {
      default: ({ expression, queryConfigs }) => vue.h('div', { 'data-queries': queryConfigs.length }, expression),
    },
  }).default;
  const { renderToString } = trace('vue/server-renderer');
  const detailMarkup = await renderToString(vue.h(Detail, { detail }));
  assert.match(detailMarkup, /数据含义/);
  assert.match(detailMarkup, /data-queries="2">a \/ b/);
  assert.doesNotMatch(detailMarkup, /<input|icon-bianji/);
  const queryMarkup = await renderToString(vue.h(Detail, { detail: { ...detail, originSql: 'sum(metric)' } }));
  assert.match(queryMarkup, /data-readonly="true">sum\(metric\)/);
  assert.doesNotMatch(queryMarkup, /data-queries/);
});

test('rejects unverified receipt IDs, mismatched readback and changed business context', async () => {
  const ctx = context();
  const entry = await entryFor(ctx);
  const save = expectWrite(ctx, 1, entry.change.draft.rules);
  let writes = 0;
  ctx.source.save = async body => {
    writes++;
    return { ...(await save(body)), rules: [100000] };
  };
  await previewEntry(ctx, entry, time);
  await commitEntry(ctx, entry);
  assert.equal(entry.state, 'uncertain');
  await previewEntry(ctx, entry, time);
  await commitEntry(ctx, entry);
  assert.equal(writes, 1);
  assert.notEqual(entry.state, 'confirmed');
  const second = await entryFor(ctx, 2);
  await previewEntry(ctx, second, time);
  ctx.active = () => false;
  await commitEntry(ctx, second);
  assert.equal(second.state, 'failed');
  assert.equal(writes, 1);
});

test('real adapter requests complete groups and keeps sample parameters out of R2 writes', async () => {
  const {
    rules: [row],
    groups: [group],
  } = context();
  const rule = { ...writeRule(row), assign_group_id: group.id, bk_biz_id: group.bizId };
  const requests = [];
  let response = { data: [rule], result: true };
  let debugResponse = [];
  let historyResponse = {
    groups: [],
    meta: {
      start_time: 1,
      end_time: 100,
      returned_alert_count: 0,
      scanned_alert_count: 0,
      truncated: false,
      history_complete: true,
      partial_reasons: [],
    },
  };
  let settings;
  function record(method, result) {
    return async (data, options) => {
      requests.push({ method, data, options });
      return result();
    };
  }
  const { realSource } = load('services/real', {
    'monitor-api/modules/assign': {
      matchDebugV2: record('debug', () => debugResponse),
      matchHistoryV2: record('history', () => historyResponse),
      batchUpdateV2: record('save', () => ({ rules: [rule.id] })),
    },
    'monitor-api/modules/iam': {
      checkAllowedByActionIds: record('permissions', () => [{ action_id: 'view_rule_v2', is_allowed: true }]),
    },
    'monitor-api/modules/model': {
      listAssignRule: record('rules', () => response),
      retrieveAssignGroup: async () => ({ id: 1, bk_biz_id: 2, settings }),
      listUsersUser: record('users', () => ({ count: 1, results: [{ username: 'user_1', display_name: 'User' }] })),
    },
  });
  const controller = new AbortController();
  const source = realSource(2, t, controller.signal);
  assert.deepEqual(await source.permissions(), { view: true, manage: false, teams: false });
  assert.deepEqual(await source.rules([]), []);
  await source.rules([1, 3]);
  await source.rules([1]);
  assert.deepEqual(requests[1].data, { bk_biz_id: 2, assign_group_ids: '[1,3]' });
  assert.deepEqual(requests[2].data, { bk_biz_id: 2, assign_group_id: 1 });
  assert.equal(requests[2].options.needRes, true);
  const historySignal = new AbortController();
  assert.deepEqual(await source.history([1, 100], historySignal.signal), historyResponse);
  assert.deepEqual(requests.at(-1).data, { bk_biz_id: 2, start_time: 1, end_time: 100, max_alert_count: 1000 });
  historySignal.abort();
  assert.equal(requests.at(-1).options.signal.aborted, true);
  historyResponse = { groups: [] };
  await assert.rejects(source.history([1, 100], new AbortController().signal), /历史命中结果不可用/);
  await assert.rejects(source.group(1), /设置不完整/);
  settings = { public_conditions: true, extra: { preserve_me: 'yes' } };
  const returned = await source.group(1);
  assert.deepEqual(returned.settings, settings);
  assert.notEqual(returned.settings, settings);
  assert.deepEqual(await source.users('d e+m', 20), { count: 1, list: [{ id: 'user_1', name: 'User' }] });
  assert.deepEqual(requests.at(-1).data, {
    bk_biz_id: 2,
    app_code: 'bk-magicbox',
    page: 1,
    page_size: 20,
    fuzzy_lookups: 'd e+m',
  });
  for (response of [
    { data: [rule], _meta: { count: 9999 } },
    { data: [], result: false },
    { data: [rule, rule] },
    { data: [{ ...rule, id: -1 }] },
    { data: [{ ...rule, actions: undefined }] },
    { data: [{ ...rule, assign_group_id: 2 }] },
    { data: [{ ...rule, bk_biz_id: 3 }] },
  ])
    await assert.rejects(source.rules([1]), /不完整/);
  const draft = { group, rules: [row] };
  await source.debug(time);
  await source.debug(time, draft);
  await source.save(writeDraft(draft));
  const preview = { start_time: time[0], end_time: time[1], max_alert_count: 1000 };
  assert.deepEqual(requests.at(-3).data, { ...preview, bk_biz_id: 2 });
  assert.deepEqual(requests.at(-2).data, { ...preview, ...writeDraft(draft) });
  assert.deepEqual(requests.at(-1).data, writeDraft(draft));
  assert.ok(requests.every(req => !req.options.needBiz));
  assert.ok(requests.filter(req => req.method !== 'history').every(req => req.options.signal === controller.signal));

  const sample = {
    id: '9007199254740993',
    alert_name: 'Example alert',
    origin_severity: 2,
    action_types: ['notice'],
  };
  const debugGroup = { group_id: 1, group_name: 'Group', priority: 1, alerts_count: 1 };
  debugResponse = [{ ...debugGroup, rules: [{ ...rule, alerts: [sample], suppressed_alerts: [] }] }];
  const [debugGroupResult] = await source.debug(time, draft);
  const [mapped] = debugGroupResult.matches[0].samples;
  assert.equal(mapped.id, sample.id);
  assert.equal(mapped.severity, sample.origin_severity);
  assert.deepEqual(mapped.actions, sample.action_types);

  for (debugResponse of [
    [{ ...debugGroup, rules: null }],
    [{ ...debugGroup, rules: [{ ...rule, alerts: {} }] }],
    [{ ...debugGroup, rules: [{ ...rule, alerts: [], suppressed_alerts: {} }] }],
    [{ ...debugGroup, rules: [{ ...rule, alerts: [null] }] }],
  ]) {
    await assert.rejects(source.debug(time, draft), /调试结果不可用/);
  }
});

test('resource parameter errors are rejected and empty detail falls back to the actual reason', () => {
  const { errorText, isWriteRejected } = load('services/source');
  const overview =
    '自定义异常：Resource[fta_web.assign.resources.BatchUpdateResource] 请求参数格式错误：(rules) invalid list';
  const failure = {
    result: false,
    code: 3300002,
    message: overview,
    error_details: { type: 'CustomException', code: 3300002, overview, detail: 'None', popup_message: 'warning' },
  };
  assert.equal(isWriteRejected(failure), true);
  assert.equal(errorText(failure, 'fallback'), overview);
  assert.equal(
    isWriteRejected({
      ...failure,
      error_details: { type: 'CustomException', code: 3300002 },
      message: 'Unknown failure',
    }),
    false
  );
  for (const detail of ['None', 'null', 'undefined', ' ']) {
    assert.equal(errorText({ message: detail, error_details: { detail } }, 'fallback'), 'fallback');
  }
});

test('save distinguishes rejection from an unknown outcome and checks readback before retrying', async suite => {
  const { commitEntry, createEntry, previewEntry } = load('services/save');
  const group = { id: 1, bizId: 2, name: 'Group', priority: 1, settings: {}, version: 2, editable: true };
  const row = readRule({
    id: 1,
    assign_group_id: group.id,
    bk_biz_id: group.bizId,
    conditions: [{ field: 'alert.name', value: ['example'] }],
    user_groups: [1],
    is_enabled: true,
  });
  const base = { group, rules: [row] };
  const draft = { group, rules: [{ ...row, enabled: false }] };
  const rejection = {
    result: false,
    error_details: { popup_message: 'Server validation failed' },
    message: { priority: ['Priority rejected'], user_groups: ['Groups conflict'] },
    data: { rules: [{ is_enabled: ['State rejected'] }] },
  };
  const formattedRejection = {
    result: false,
    message: 'Invalid rule configuration',
    error_details: { type: 'ValidationError', popup_message: 'warning', detail: 'Invalid rule configuration' },
  };
  const receipt = { assign_group_id: group.id, bk_biz_id: group.bizId, rules: [row.id], aborted_rules: [] };
  for (const [kind, expected] of [
    ['rejected', 'failed'],
    ['http rejection', 'failed'],
    ['formatted rejection', 'failed'],
    ['timeout after write', 'uncertain'],
    ['timeout before write', 'uncertain'],
    ['readback', 'uncertain'],
    ['conflicting readback', 'uncertain'],
  ]) {
    await suite.test(kind, async () => {
      let groupReads = 0;
      let writes = 0;
      let previews = 0;
      let storedRules = base.rules;
      const source = {
        async group() {
          groupReads++;
          // A8 的 400 出现在 A6 已返回回执之后，仍需保留待确认状态。
          if (groupReads === 2 && kind === 'readback') throw { status: 400, data: { message: 'Readback failed' } };
          return group;
        },
        rules: async () => storedRules,
        async debug() {
          previews++;
          return [];
        },
        async save() {
          writes++;
          if (kind === 'rejected') throw rejection;
          if (kind === 'http rejection') throw { status: 422, data: rejection };
          if (kind === 'formatted rejection') throw formattedRejection;
          if (kind === 'timeout before write' && writes === 1) throw { status: 504 };
          storedRules = kind === 'conflicting readback' ? [{ ...draft.rules[0], teams: [2] }] : draft.rules;
          // 请求层将没有响应的客户端超时折叠为空错误值，服务端仍可能已保存。
          if (kind === 'timeout after write') throw '';
          return receipt;
        },
      };
      const ctx = { source, t, bizId: group.bizId, groups: [group], active: () => true };
      const entry = createEntry({ base, draft, deleted: [] });
      entry.state = 'ready';
      entry.reviewed = writeDraft(draft);
      await commitEntry(ctx, entry);
      assert.equal(entry.state, expected);
      assert.equal(entry.attempted, expected === 'uncertain');
      assert.deepEqual(entry.change.draft, draft);
      if (kind === 'rejected' || kind === 'http rejection') {
        assert.equal(entry.error, 'Server validation failed');
        assert.deepEqual(entry.fieldErrors.group, { priority: 'Priority rejected' });
        assert.equal(entry.fieldErrors.form, 'Groups conflict');
        assert.deepEqual(entry.fieldErrors.rows.get(row.key), { enabled: 'State rejected' });
        assert.equal(groupReads, 1);
        return;
      }
      if (kind === 'formatted rejection') {
        assert.equal(entry.error, formattedRejection.error_details.detail);
        assert.equal(groupReads, 1);
        return;
      }
      if (kind === 'readback') assert.deepEqual(entry.receipt, receipt);

      const beforeRetryReads = groupReads;
      await previewEntry(ctx, entry, time);
      assert.ok(groupReads > beforeRetryReads);
      assert.equal(writes, 1);
      if (kind === 'timeout before write') {
        assert.equal(entry.state, 'ready');
        assert.equal(previews, 1);
        await commitEntry(ctx, entry);
        assert.equal(entry.state, 'confirmed');
        assert.equal(writes, 2);
      } else if (kind === 'conflicting readback') {
        assert.equal(entry.state, 'uncertain');
        assert.match(entry.error, /规则已被其他人修改/);
        assert.equal(previews, 0);
      } else {
        assert.equal(entry.state, 'confirmed');
        assert.equal(previews, 0);
      }
    });
  }
});

test('first group uses the server-assigned group ID only after creation confirms R2', async () => {
  const { commitEntry, createEntry, previewEntry } = load('services/save');
  const group = { bizId: 2, name: 'Group', priority: 1, settings: {}, editable: true };
  const row = readRule({
    is_enabled: true,
    conditions: [{ field: 'alert.name', value: ['example'] }],
    user_groups: [1],
  });
  const base = { group, rules: [] };
  const draft = { group, rules: [row] };
  for (const version of [undefined, 2]) {
    const created = { ...group, id: 7, version };
    const calls = [];
    let storedRules = [];
    const source = {
      async debug(_range, data) {
        calls.push('preview');
        assert.equal(data.group.id, undefined);
        return [];
      },
      async create() {
        calls.push('create');
        return created;
      },
      group: async () => created,
      rules: async () => storedRules,
      async save(body) {
        calls.push('save');
        assert.equal(body.assign_group_id, created.id);
        storedRules = body.rules.map(rule => readRule({ ...rule, id: 1, assign_group_id: created.id, bk_biz_id: 2 }));
        return { rules: [1], aborted_rules: [], assign_group_id: created.id, bk_biz_id: 2 };
      },
    };
    const ctx = { source, t, bizId: group.bizId, groups: [], active: () => true };
    const entry = createEntry({ base, draft, deleted: [] });
    await previewEntry(ctx, entry, time);
    assert.deepEqual(calls, ['preview']);
    assert.equal(entry.state, 'ready');
    await commitEntry(ctx, entry);
    assert.equal(entry.createdId, created.id);
    assert.equal(entry.state, version === 2 ? 'confirmed' : 'failed');
    assert.deepEqual(calls, version === 2 ? ['preview', 'create', 'save'] : ['preview', 'create']);
  }
});

test('condition keys use the explicit governance space and retain the default lookup for shared callers', async () => {
  const keyRequests = [];
  const emptyList = async () => [];
  const emptyObject = async () => ({});
  const { useMatchRuleFields } = load(
    '../../hooks/use-match-rule-fields',
    {
      vue: trace('vue'),
      window: { bk_biz_id: 3, i18n: { t } },
      'trace/components/retrieval-filter/typing': { EFieldType: { keyword: 'keyword' } },
      'trace/components/time-range/utils': {},
      'monitor-api/modules/assign': {
        async getAssignConditionKeys(...args) {
          keyRequests.push(args);
          return [{ key: 'alert.name', display_key: 'Alert name' }];
        },
        searchObjectAttribute: emptyList,
      },
      'monitor-api/modules/alert': { alertTopN: emptyObject, listAlertTags: emptyList },
      'monitor-api/modules/event_plugin': { listEventPlugin: emptyObject },
      'monitor-api/modules/grafana': {},
      'monitor-api/modules/model': { groupsIpChooserDynamicGroup: emptyList, listUsersUser: emptyObject },
      'monitor-api/modules/strategies': {
        getMetricListV2: emptyObject,
        getScenarioList: emptyList,
        plainStrategyList: emptyList,
      },
    },
    new Map()
  );
  const fields = useMatchRuleFields(2);
  await fields.fetchAllData(time);
  assert.equal(fields.fields.value.find(field => field.name === 'alert.name').alias, 'Alert name');
  await useMatchRuleFields().fetchAllData(time);
  assert.deepEqual(keyRequests, [[{ bk_biz_id: 2 }, { needBiz: false }], []]);
});

test('condition adapter retains OR boundaries on editing and deleting within an expression', () => {
  const { replaceCondition, removeCondition, validateConditions } = load('utils/rules');
  const a = { field: 'tags.custom', method: 'eq', values: [''], join: '' };
  const b = { ...a, field: 'dynamic_group', values: ['dynamic-1'], join: 'or' };
  const c = { ...a, field: 'ip', values: ['192.0.2.64'], join: 'and' };
  const conditions = [a, b, c];
  assert.equal(validateConditions(conditions, t), '');
  assert.ok(validateConditions([{ ...b, method: 'neq' }], t));
  assert.equal(replaceCondition(conditions, 1, { ...c, join: 'and' })[1].join, 'or');
  assert.equal(removeCondition(conditions, 1)[1].join, 'or');
  assert.equal(removeCondition(conditions, 0)[0].join, '');
  assert.deepEqual(
    conditions.map(item => item.join),
    ['', 'or', 'and']
  );
  assert.deepEqual(replaceCondition([], 0, a), [a]);
});

// 引用 trace 实际安装的 Vue3 执行响应式逻辑，桩只隔离路由、弹层和外层微应用。
async function workflowHarness({ routeName = 'alarm-governance-edit', ...options } = {}) {
  const ctx = context(options);
  const vue = require(require.resolve('vue', { paths: [root] }));
  const events = { leave: null, messages: [], dialogs: [], routes: [], stopped: false };
  const store = {
    source: ctx.source,
    bizId: ctx.bizId,
    data: ctx,
    supportsR2: true,
    access: { manage: true },
    fieldMap: new Map(),
    valueNames: new Map(),
    teams: new Map(),
    processes: new Map(),
    groupMap: new Map(ctx.groups.map(row => [row.id, row])),
    editable: group => group.editable,
    saveContext: () => ctx,
    refresh: async () => {
      store.data = await catalog(ctx.source);
    },
    stop: () => {
      events.stopped = true;
    },
  };
  const cleanup = [];
  const dependencies = {
    vue: { ...vue, onBeforeUnmount: callback => cleanup.push(callback), onMounted: callback => callback() },
    'vue-i18n': { useI18n: () => ({ t }) },
    'vue-router': {
      useRoute: () => ({ name: routeName, query: {} }),
      useRouter: () => ({ push: route => events.routes.push(route) }),
      onBeforeRouteLeave: callback => {
        events.leave = callback;
      },
      onBeforeRouteUpdate: callback => {
        events.update = callback;
      },
    },
    'bkui-vue': { InfoBox: config => events.dialogs.push(config), Message: event => events.messages.push(event) },
    '../store/governance': { useGovernanceStore: () => store },
    '@/components/time-range/utils': {
      handleTransformToTimestamp: value => (typeof value[0] === 'number' ? value : time),
    },
    '@/i18n/dayjs': { getDefaultTimezone: () => 'Asia/Shanghai' },
    '@/store/modules/authority': { useAuthorityStore: () => ({ getIntanceAuthDetail: () => {} }) },
    window: {
      __BK_WEWEB_DATA__: {
        registerBeforeLeave: callback => {
          events.parentGuard = callback;
        },
      },
      addEventListener: () => {},
      removeEventListener: () => {},
    },
  };
  const cache = new Map();
  const { useWorkflow } = load('hooks/use-workflow', dependencies, cache);
  const { useGroupEditor } = load('hooks/use-group-editor', dependencies, cache);
  const { useResults } = load('hooks/use-results', dependencies, cache);
  const flow = useWorkflow();
  const flush = () => new Promise(resolve => setImmediate(resolve));
  return { ctx, flow, events, useGroupEditor, useResults, flush, store, unmount: () => cleanup.forEach(fn => fn()) };
}

test('新建组保存与调试标记同一批字段，空表、补全和调试恢复均不会提前写入', async ctx => {
  const { flow, useGroupEditor, unmount } = await workflowHarness();
  ctx.after(unmount);
  const editor = useGroupEditor(undefined, flow);
  const row = editor.rows.value[0];
  editor.editGroup({ priority: 0 });
  assert.deepEqual(editor.fields.value, {});
  assert.equal(editor.rowErrors.value.size, 0);
  assert.deepEqual(editor.submit(false), { basic: true });
  assert.deepEqual(Object.keys(editor.fields.value), ['name', 'priority']);
  assert.deepEqual(editor.rowErrors.value.get(row.key), {
    conditions: '请设置匹配规则',
    actions: '请至少选择一种处理方式',
    enabled: undefined,
  });
  editor.editGroup({ name: '新建校验用例' });
  assert.deepEqual(Object.keys(editor.fields.value), ['priority']);
  editor.editGroup({ priority: 8001 });
  assert.deepEqual(editor.submit(true), { rowKey: row.key });
  editor.operate('remove', row);
  editor.submit(false);
  assert.equal(editor.rowErrors.value.size, 0);
  assert.equal(editor.fields.value.rules, '新建规则组至少需要一条规则');
  assert.equal(flow.results.value, undefined);
  assert.equal(flow.error.value, '');
  editor.insert([
    { ...toggleMode(newRule(), 'noise', true), conditions: [{ field: 'ip', method: 'eq', values: [''] }] },
  ]);
  assert.deepEqual(editor.fields.value, {});
  editor.submit(true);
  assert.equal(flow.results.value.draft.rules.length, 1);
});

test('千行草稿按键定位多行错误，前插、删除、撤销不串行，重复提交能再次定位', async ctx => {
  const { flow, useGroupEditor, flush, unmount } = await workflowHarness({ size: 1001 });
  ctx.after(unmount);
  const editor = useGroupEditor(1, flow);
  await flush();
  const last = editor.rows.value.at(-1);
  assert.equal(editor.rows.value.length, 1001);
  editor.update([{ ...last, conditions: [] }]);
  assert.deepEqual(editor.submit(true), { rowKey: last.key });
  assert.deepEqual(editor.submit(false), { rowKey: last.key });
  const added = newRule(1);
  editor.insert([added], 0);
  assert.deepEqual([...editor.rowErrors.value.keys()], [added.key, last.key]);
  editor.operate('remove', last);
  assert.deepEqual([...editor.rowErrors.value.keys()], [added.key]);
  editor.operate('undo', last);
  editor.operate('remove', added);
  assert.deepEqual(editor.submit(false), { rowKey: last.key });
  editor.operate('undo', last);
  assert.equal(editor.rowErrors.value.size, 0);
  assert.equal(flow.error.value, '');
  assert.equal(flow.results.value, undefined);
});

test('保存字段错误返回原草稿，修正一项不抹掉其他提示，重试不残留旧错误', async ctx => {
  const { flow, useGroupEditor, flush, unmount, store, events } = await workflowHarness();
  ctx.after(unmount);
  const editor = useGroupEditor(1, flow);
  await flush();
  const first = editor.rows.value[0];
  const save = store.source.save;
  store.source.save = async () => {
    throw {
      status: 400,
      data: {
        data: {
          group_name: ['已存在'],
          priority: ['优先级冲突'],
          rules: [{ user_groups: ['组已失效'], conditions: ['字段冲突'] }],
        },
      },
    };
  };
  editor.editGroup({ name: '新名称' });
  editor.submit(false);
  const entry = await editor.confirmSave();
  assert.equal(entry.state, 'failed');
  assert.ok(entry.fieldErrors);
  assert.equal(events.messages.at(-1).theme, 'error');
  assert.deepEqual(editor.fields.value, { name: '已存在', priority: '优先级冲突' });
  assert.equal(editor.rowErrors.value.get(first.key).actions, '组已失效');
  editor.editGroup({ name: '另一名称' });
  assert.deepEqual(editor.fields.value, { priority: '优先级冲突' });
  editor.update([{ ...first, teams: [11] }]);
  assert.equal(editor.rowErrors.value.get(first.key).conditions, '字段冲突');
  assert.equal(editor.rowErrors.value.get(first.key).actions, '');
  store.source.save = save;
  editor.submit(false);
  assert.equal(editor.confirming.value, true);
  assert.deepEqual(editor.fields.value, {});
  assert.equal(editor.rowErrors.value.size, 0);
});

test('group controller supports undo, insertion, cloning, unsaved leave and cleanup across space changes', async () => {
  const { flow, events, useGroupEditor, flush, unmount } = await workflowHarness();
  const editor = useGroupEditor(1, flow);
  await flush();
  assert.equal(editor.loading.value, false);
  const [first, second] = editor.rows.value;
  assert.equal(editor.changed.value, false);
  editor.operate('remove', first);
  assert.deepEqual(editor.removed.value, [first.key]);
  editor.operate('undo', first);
  assert.equal(editor.changed.value, false);
  editor.operate('toggle', first);
  assert.equal(editor.rows.value[0].enabled, !first.enabled);
  editor.operate('undo', editor.rows.value[0]);
  editor.operate('insert', first);
  assert.equal(editor.rows.value[1].id, undefined);
  editor.operate('remove', editor.rows.value[1]);
  editor.selected.value = [first.key, second.key];
  editor.cloneSelected();
  assert.equal(editor.rows.value.length, 5);
  assert.equal(editor.rows.value[3].id, undefined);
  assert.notEqual(editor.rows.value[3].key, first.key);
  await flush();
  const cancel = events.parentGuard(true);
  const leave = events.leave();
  assert.equal(events.dialogs.length, 1);
  events.dialogs[0].onCancel();
  assert.equal(await cancel, false);
  assert.equal(await leave, false);
  assert.equal(events.stopped, false);
  assert.equal(flow.dirty.value, true);
  const confirm = events.parentGuard(true);
  events.dialogs[1].onConfirm();
  assert.equal(await confirm, true);
  assert.equal(events.stopped, true);
  unmount();
  assert.equal(events.parentGuard, undefined);
});

test('列表单行气泡确认后只提交一次，直接整组保存并回读且不再调试，保留其他规则', async testContext => {
  const { ctx, flow, store, events, unmount } = await workflowHarness({ routeName: 'alarm-governance' });
  testContext.after(unmount);
  const calls = [];
  ctx.source.debug = () => {
    calls.push('debug');
    return [];
  };
  const [rule, ...others] = ctx.rules.filter(item => item.groupId === 1);
  const current = () => store.data.rules.find(item => item.id === rule.id);
  for (const action of ['toggle', 'toggle', 'remove']) {
    const before = current();
    const expected = action === 'remove' ? others : [{ ...before, enabled: !before.enabled }, ...others];
    const save = expectWrite(ctx, 1, expected, action === 'remove' ? [rule.id] : []);
    ctx.source.save = body => {
      calls.push('save');
      return save(body);
    };
    const task = flow.confirmRow(action, before);
    assert.equal(flow.busy.value, true);
    await flow.confirmRow(action, before);
    await task;
    assert.deepEqual(calls.splice(0), ['save']);
    assert.equal(current()?.enabled, action === 'remove' ? undefined : !before.enabled);
    const remaining = store.data.rules.filter(item => item.groupId === 1 && item.id !== rule.id);
    assert.deepEqual(remaining.map(writeRule), others.map(writeRule));
    assert.equal(flow.busy.value, false);
  }
  assert.equal(events.messages.length, 3);
  assert.deepEqual(events.routes, []);
  assert.deepEqual(events.dialogs, []);
});

test('气泡确认后写入超时只提示错误并保持空闲，再次确认复用原条目回读发现已删除时直接收尾且不重复写入', async testContext => {
  const { ctx, flow, store, events, unmount } = await workflowHarness({ routeName: 'alarm-governance' });
  testContext.after(unmount);
  const rule = ctx.rules[0];
  const save = expectWrite(ctx, 1, ctx.rules.slice(1, 3), [rule.id]);
  let writes = 0;
  ctx.source.save = body => {
    writes++;
    save(body);
    throw new Error('timeout');
  };
  await flow.confirmRow('remove', rule);
  assert.equal(writes, 1);
  assert.equal(flow.busy.value, false);
  assert.deepEqual(
    events.messages.map(item => item.theme),
    ['error']
  );
  await flow.confirmRow('remove', rule);
  assert.equal(writes, 1);
  assert.equal(flow.error.value, '');
  assert.equal(flow.busy.value, false);
  assert.deepEqual(
    events.messages.map(item => item.theme),
    ['error', 'success']
  );
  assert.equal(
    store.data.rules.some(item => item.id === rule.id),
    false
  );
});

test('列表新增规则写入超时后重试复用原条目回读核验，已生效时不重复追加', async testContext => {
  const { ctx, flow, store, events, flush, unmount } = await workflowHarness({ routeName: 'alarm-governance' });
  testContext.after(unmount);
  const draft = {
    ...toggleMode(newRule(1), 'noise', true),
    bizId: 2,
    conditions: [{ field: 'ip', method: 'eq', values: [''], join: '' }],
  };
  const saved = { ...draft, id: 9001 };
  const save = expectWrite(ctx, 1, [...ctx.rules.filter(item => item.groupId === 1), saved]);
  let writes = 0;
  ctx.source.save = body => {
    writes++;
    save(body);
    throw new Error('timeout');
  };
  flow.openEditor(draft);
  flow.saveEditor(draft);
  await flush();
  assert.equal(writes, 1);
  assert.ok(flow.editor.value);
  assert.equal(flow.busy.value, false);
  flow.saveEditor(draft);
  await flush();
  assert.equal(writes, 1);
  assert.equal(flow.error.value, '');
  assert.equal(flow.editor.value, undefined);
  assert.deepEqual(
    events.messages.map(item => item.theme),
    ['error', 'success']
  );
  assert.equal(store.data.rules.filter(item => item.id === 9001).length, 1);
  assert.equal(
    store.data.rules.filter(item => item.groupId === 1).length,
    ctx.rules.filter(item => item.groupId === 1).length + 1
  );
});

test('R3 的双群联合错误定位到 AI 区域，顶层错误不冒充第一行，网关错误仍需回读', async () => {
  const ctx = context();
  const entry = await entryFor(ctx);
  const draft = entry.change.draft;
  const rules = [{ dispatch_config: { ai_analysis: { non_field_errors: ['双群校验失败'] } } }, {}];
  const feedback = readFieldErrors({ result: false, message: { rules }, data: {} }, draft);
  assert.deepEqual(feedback.rows.get(draft.rules[0].key), { analysis: '双群校验失败' });
  assert.equal(feedback.rows.size, 1);
  const top = readFieldErrors({ data: { dispatch_config: ['配置互斥'], user_groups: ['组冲突'] } }, draft);
  assert.equal(top.form, '配置互斥 · 组冲突');
  assert.equal(top.rows.size, 0);
  await previewEntry(ctx, entry, time);
  ctx.source.save = async () => {
    throw { status: 502, data: { rules } };
  };
  await commitEntry(ctx, entry);
  assert.equal(entry.state, 'uncertain');
  assert.equal(entry.fieldErrors, undefined);
});

test('错误详情优先展示，字段仍保留原始定位，网络异常不能误认为组名被拒', async () => {
  const {
    change: { draft },
  } = await entryFor(context());
  const rejection = {
    result: false,
    code: 400,
    message: { rules: [{ user_groups: ['失效的组'] }] },
    error_details: { popup_message: '请检查权限范围', detail: 'detail' },
  };
  assert.equal(errorText(rejection, 'error', draft, t), '请检查权限范围');
  assert.equal(readFieldErrors(rejection, draft).rows.get(draft.rules[0].key).teams, '失效的组');
  assert.equal(readFieldErrors({ result: false, code: 422, message: '请检查配置' }, draft).form, '请检查配置');
  assert.equal(readFieldErrors({ ...rejection, code: 503 }, draft), undefined);
  const timeout = Object.assign(new Error('网络超时'), { name: 'TimeoutError' });
  assert.equal(readFieldErrors(timeout, draft), undefined);
  assert.equal(errorText(timeout, 'error', draft, t), '网络超时');
});

test('整组校验指向未编辑行或非批改字段，在顶部保留出错规则及原因并保持面板打开', async testContext => {
  const { ctx, flow, flush, unmount } = await workflowHarness();
  testContext.after(unmount);
  const [row, other] = ctx.rules;
  ctx.source.save = async () => {
    throw { status: 400, data: { rules: [{}, { conditions: ['匹配条件已失效'] }] } };
  };
  flow.openEditor(row);
  flow.saveEditor({ ...row, enabled: false });
  await flush();
  assert.ok(flow.editor.value);
  assert.ok(flow.error.value.includes(`第 2 行，#${other.id} · 匹配条件已失效`));
  assert.equal(flow.fieldErrors.value.rows.has(row.key), false);
  flow.closePanels();
  ctx.source.save = async () => {
    throw { status: 400, data: { rules: [{ user_groups: ['旧告警组无效'] }] } };
  };
  flow.openBatch('enabled', [row]);
  flow.saveBatch([row], [{ ...row, enabled: false }]);
  await flush();
  assert.ok(flow.batch.value);
  assert.ok(flow.error.value.includes(`第 1 行，#${row.id} · 旧告警组无效`));
  assert.equal(flow.fieldErrors.value.rows.get(row.key).enabled, undefined);
});

test('写入成功后回读即使返回校验错误也不得判定为未写入', async () => {
  const ctx = context();
  const entry = await entryFor(ctx);
  await previewEntry(ctx, entry, time);
  const save = expectWrite(ctx, 1, entry.change.draft.rules);
  ctx.source.save = async body => {
    const receipt = await save(body);
    ctx.source.rules = async () => {
      throw { status: 400, data: { user_groups: ['查询失败'] } };
    };
    return receipt;
  };
  await commitEntry(ctx, entry);
  assert.equal(entry.state, 'uncertain');
  assert.equal(entry.fieldErrors, undefined);
});

test('建组后保存校验失败回到同一份草稿，纠正后沿用已分配的组 ID', async testContext => {
  const { flow, useGroupEditor, flush, unmount, ctx, events } = await workflowHarness();
  testContext.after(unmount);
  const editor = useGroupEditor(undefined, flow);
  editor.editGroup({ name: '新增校验', priority: 101 });
  const row = toggleMode(editor.rows.value[0], 'noise', true);
  editor.update([{ ...row, conditions: [{ field: 'ip', method: 'eq', values: [''], join: '' }] }]);
  let creates = 0;
  let created;
  ctx.source.create = input => {
    creates++;
    created = { ...input, id: 3, version: 2 };
    return created;
  };
  ctx.source.group = () => created;
  ctx.source.save = async () => {
    throw { status: 400, data: { dispatch_config: ['请检查配置'] } };
  };
  editor.submit(false);
  await editor.confirmSave();
  const createdId = editor.group.value.id;
  assert.ok(createdId);
  assert.equal(flow.error.value, '请检查配置');
  assert.equal(editor.group.value.id, createdId);
  assert.equal(editor.rows.value[0].key, row.key);
  assert.equal(events.dialogs.length, 0);
  ctx.source.save = expectWrite(ctx, createdId, [{ ...editor.rows.value[0], groupId: createdId, bizId: 2, id: 5 }]);
  editor.submit(false);
  await editor.confirmSave();
  assert.equal(creates, 1);
  assert.equal((await ctx.source.rules([createdId])).length, 1);
  assert.deepEqual(
    events.messages.map(item => item.theme),
    ['error', 'success']
  );
});

function expectDisabled(ctx, selected) {
  return body => {
    const id = body.assign_group_id;
    const expected = ctx.rules
      .filter(row => row.groupId === id)
      .map(row => (selected.includes(row) ? { ...row, enabled: false } : row));
    return expectWrite(ctx, id, expected)(body);
  };
}

test('跨组批改一组校验被拒后保持窗口打开，只重提未成功组', async testContext => {
  const { ctx, flow, flush, unmount } = await workflowHarness({ routeName: 'alarm-governance' });
  testContext.after(unmount);
  const rows = [ctx.rules[0], ctx.rules[3]];
  const saved = [];
  const save = expectDisabled(ctx, rows);
  ctx.source.save = async body => {
    saved.push(body.assign_group_id);
    if (saved.length === 2) throw { status: 400, data: { rules: [{ is_enabled: ['该规则暂时锁定'] }] } };
    return save(body);
  };
  flow.openBatch('enabled', rows);
  flow.saveBatch(
    rows,
    rows.map(row => ({ ...row, enabled: false }))
  );
  await flush();
  assert.deepEqual(saved, [1, 2]);
  assert.deepEqual(flow.batch.value.rows, [rows[1]]);
  assert.equal(flow.fieldErrors.value.rows.get(rows[1].key).enabled, '该规则暂时锁定');
  flow.saveBatch(flow.batch.value.rows, [{ ...rows[1], enabled: false }]);
  await flush();
  assert.deepEqual(saved, [1, 2, 2]);
  assert.equal(flow.batch.value, undefined);
});

test('cross-group batch keeps successful groups and retries only the timed-out group', async () => {
  const { ctx, flow, events, flush, store } = await workflowHarness({ routeName: 'alarm-governance' });
  const originals = [ctx.rules[0], ctx.rules[3]];
  const attempted = [];
  const save = expectDisabled(ctx, originals);
  ctx.source.save = body => {
    attempted.push(body.assign_group_id);
    if (attempted.length === 2) throw new Error('timeout');
    return save(body);
  };
  flow.openBatch('enabled', originals);
  flow.saveBatch(
    originals,
    originals.map(row => ({ ...row, enabled: false }))
  );
  await flush();
  assert.deepEqual(attempted, [1, 2]);
  assert.deepEqual(flow.batch.value.rows, [originals[1]]);
  assert.equal(flow.dirty.value, true);
  flow.saveBatch(flow.batch.value.rows, [{ ...originals[1], enabled: false }]);
  await flush();
  assert.deepEqual(attempted, [1, 2, 2]);
  assert.deepEqual(
    events.messages.map(item => item.theme),
    ['error', 'success']
  );
  assert.equal(flow.dirty.value, false);
  assert.ok(originals.every(row => !store.data.rules.find(item => item.id === row.id).enabled));
});

test('跨组批改部分成功后超时组实际已写入，重试复用原变更集回读核验且不重复写入', async () => {
  const { ctx, flow, events, flush, store } = await workflowHarness({ routeName: 'alarm-governance' });
  const originals = [ctx.rules[0], ctx.rules[3]];
  const attempted = [];
  const save = expectDisabled(ctx, originals);
  ctx.source.save = body => {
    attempted.push(body.assign_group_id);
    const receipt = save(body);
    if (attempted.length === 2) throw new Error('timeout');
    return receipt;
  };
  flow.openBatch('enabled', originals);
  flow.saveBatch(
    originals,
    originals.map(row => ({ ...row, enabled: false }))
  );
  await flush();
  assert.deepEqual(attempted, [1, 2]);
  assert.deepEqual(flow.batch.value.rows, [originals[1]]);
  assert.equal(flow.dirty.value, true);
  flow.saveBatch(flow.batch.value.rows, [{ ...originals[1], enabled: false }]);
  await flush();
  assert.deepEqual(attempted, [1, 2]);
  assert.deepEqual(
    events.messages.map(item => item.theme),
    ['error', 'success']
  );
  assert.equal(flow.batch.value, undefined);
  assert.equal(flow.dirty.value, false);
  assert.ok(originals.every(row => !store.data.rules.find(item => item.id === row.id).enabled));
});

test('批改超时关闭窗口后对同组单行启停不复用未确认批改变更', async () => {
  const { ctx, flow, flush, store } = await workflowHarness({ routeName: 'alarm-governance' });
  const rows = [ctx.rules[0], ctx.rules[1]];
  const writes = [];
  const save = expectWrite(
    ctx,
    1,
    ctx.rules.filter(row => row.groupId === 1).map(row => (row.id === rows[0].id ? { ...row, enabled: false } : row))
  );
  ctx.source.save = async body => {
    writes.push(body);
    if (writes.length === 1) throw new Error('timeout');
    return save(body);
  };
  flow.openBatch('enabled', rows);
  flow.saveBatch(
    rows,
    rows.map(row => ({ ...row, enabled: false }))
  );
  await flush();
  assert.equal(flow.batch.value.rows.length, 2);
  flow.closePanels();
  assert.equal(flow.batch.value, undefined);
  assert.equal(flow.dirty.value, false);
  await flow.confirmRow('toggle', rows[0]);
  await flush();
  assert.equal(writes.length, 2);
  assert.equal(writes[1].rules.find(row => row.id === rows[0].id).is_enabled, false);
  assert.equal(writes[1].rules.find(row => row.id === rows[1].id).is_enabled, true);
  assert.equal(store.data.rules.find(row => row.id === rows[1].id).enabled, true);
});

test('批改超时关闭窗口后只重选同组部分行批量保存不复用未确认批改变更', async () => {
  const { ctx, flow, flush, store } = await workflowHarness({ routeName: 'alarm-governance' });
  const rows = [ctx.rules[0], ctx.rules[1]];
  const writes = [];
  const save = expectWrite(
    ctx,
    1,
    ctx.rules.filter(row => row.groupId === 1).map(row => (row.id === rows[0].id ? { ...row, enabled: false } : row))
  );
  ctx.source.save = async body => {
    writes.push(body);
    if (writes.length === 1) throw new Error('timeout');
    return save(body);
  };
  flow.openBatch('enabled', rows);
  flow.saveBatch(
    rows,
    rows.map(row => ({ ...row, enabled: false }))
  );
  await flush();
  flow.closePanels();
  flow.openBatch('enabled', [rows[0]]);
  flow.saveBatch([rows[0]], [{ ...rows[0], enabled: false }]);
  await flush();
  assert.equal(writes.length, 2);
  assert.equal(writes[1].rules.find(row => row.id === rows[1].id).is_enabled, true);
  assert.equal(store.data.rules.find(row => row.id === rows[1].id).enabled, true);
});

test('全局调试按草稿展示后端字段反馈，普通故障和无草稿的调试不产生错误标记', async ctx => {
  const { store, useResults, useGroupEditor, flow, flush, unmount } = await workflowHarness();
  ctx.after(unmount);
  const editor = useGroupEditor(1, flow);
  await flush();
  store.source.debug = async () => {
    throw {
      data: {
        message: '无效输入',
        data: { group_name: ['名称已存在'], rules: [{}, { additional_tags: ['格式错误'] }] },
      },
    };
  };
  editor.submit(true);
  const draft = useResults(flow.results.value);
  const saved = useResults({});
  await flush();
  assert.equal(draft.draftErrors.value.group.name, '名称已存在');
  assert.deepEqual(draft.draftErrors.value.rows.get(editor.rows.value[1].key), { tags: '格式错误' });
  assert.match(draft.error.value, /名称已存在.*第 2 行.*格式错误/);
  assert.equal(saved.draftErrors.value, undefined);
  store.source.debug = async () => {
    throw new Error('离线');
  };
  await draft.query();
  assert.equal(draft.draftErrors.value, undefined);
  assert.equal(draft.error.value, '离线');
});

test('调试及历史的时间输入错误不触发请求，不清空上次有效结果，也不显示请求故障', async ctx => {
  const { store, useResults, unmount } = await workflowHarness();
  ctx.after(unmount);
  let calls = 0;
  const initial = await store.source.debug(time);
  store.source.debug = async () => {
    calls++;
    return [];
  };
  store.source.history = async () => {
    calls++;
    return { groups: [], meta: { history_complete: true } };
  };
  for (const history of [true, false]) {
    const result = useResults({ history, initial });
    const before = result.rows.value;
    const prior = calls;
    for (const value of [[], [1, 1], [100, 1], [NaN, 100]]) {
      await result.query(value);
      assert.ok(result.timeError.value);
      assert.equal(result.error.value, '');
      assert.equal(result.loading.value, false);
      assert.equal(result.rows.value, before);
    }
    assert.equal(calls, prior);
    await result.query([1, 100]);
    assert.equal(calls, prior + 1);
    assert.equal(result.timeError.value, '');
  }
});

test('debug controller focuses the current group, isolates history and ignores stale range responses', async () => {
  const { ctx, flow, useGroupEditor, useResults, flush } = await workflowHarness();
  const editor = useGroupEditor(2, flow);
  await flush();
  editor.editGroup({ name: 'Draft group' });
  editor.submit(true);
  const request = flow.results.value;
  const initial = readMatches(
    [
      {
        group_id: 2,
        group_name: request.draft.group.name,
        priority: 2,
        alerts_count: 0,
        rules: [{ ...writeRule(request.draft.rules[0]), alerts: [] }],
      },
    ],
    request.draft
  );
  const debug = useResults({ ...request, initial });
  ctx.source.history = async () => ({ groups: [], meta: { history_complete: true } });
  const history = useResults({ history: true, range: [1, 100] });
  await flush();
  assert.equal(debug.aggregate.value, true);
  assert.equal(history.aggregate.value, false);
  assert.equal(debug.panels.value[debug.expanded.value[0]].name, 'Draft group');
  assert.equal(history.completeEmpty.value, true);
  history.search.value = 'Draft group';
  assert.equal(history.rows.value.length, 0);
  assert.equal(debug.search.value, '');
  let finish;
  ctx.source.debug = () =>
    new Promise(resolve => {
      finish = resolve;
    });
  const previous = debug.query([100, 200]);
  ctx.source.debug = async () => {
    throw new Error('query failed');
  };
  await debug.query([300, 400]);
  finish([]);
  await previous;
  assert.equal(debug.error.value, 'query failed');
  assert.deepEqual(debug.time.value, [300, 400]);
  assert.equal(history.error.value, '');
});

test('页签计数与当前页签展示的命中记录数一致', async ctx => {
  const { useResults, unmount } = await workflowHarness();
  ctx.after(unmount);
  const sample = {
    id: '1',
    alert_name: 'CPU',
    severity: 2,
    content: 'CPU',
    action_types: ['ai_analysis'],
  };
  const rule = {
    id: 1,
    dispatch_config: { ai_analysis: { alert_chat_ids: ['a'], incident_chat_ids: ['b'] } },
    alerts: [sample],
  };
  const groups = readMatches([
    { group_id: 1, group_name: '1', priority: 1, alerts_count: 2, rules: [rule, { ...rule, id: 2 }] },
  ]);
  const result = useResults({ history: false, initial: groups });
  assert.equal(result.rows.value.length, 2);
  assert.equal(result.totals.value.get('ai'), 2);
});

async function verifyStore(environment) {
  const vue = require(require.resolve('vue', { paths: [root] }));
  const pinia = require(require.resolve('pinia', { paths: [root] }));
  const requests = [];
  const catalogs = [];
  let release;
  const deps = {
    vue,
    pinia,
    process: { env: { NODE_ENV: environment } },
    '@/hooks/use-match-rule-fields': {
      useMatchRuleFields: () => ({
        fields: vue.shallowRef([]),
        valueMap: vue.shallowRef(new Map()),
        fetchAllData: async () => {},
      }),
    },
    'monitor-api/modules/iam': {
      checkAllowedByActionIds({ bk_biz_id: id, action_ids }, { signal }) {
        requests.push({ id, signal });
        assert.deepEqual(action_ids, ['view_rule_v2', 'manage_rule_v2', 'view_notify_team_v2']);
        const reply = action_ids.map(action_id => ({ action_id, is_allowed: id !== 32 }));
        if (id === 31)
          return new Promise(resolve => {
            release = () => resolve(reply);
          });
        return reply;
      },
    },
    'monitor-api/modules/model': {
      listUserGroup: () => [],
      listActionConfig: () => [],
      listAssignGroup({ bk_biz_id }) {
        catalogs.push(bk_biz_id);
        if (bk_biz_id === 33) throw new Error('offline');
        if (bk_biz_id === 35) return [];
        return [{ id: 1, bk_biz_id, edit_allowed: true, dispatch_config_version: bk_biz_id === 36 ? 1 : 2 }];
      },
      listAssignRule: () => ({ data: [] }),
    },
  };
  const { useGovernanceStore } = load('store/governance', deps, new Map());
  const store = useGovernanceStore(pinia.createPinia());
  await store.start(0, t, false);
  assert.equal(requests.length, 0);
  const first = store.start(31, t, false);
  await store.start(32, t, false);
  assert.equal(requests[0].signal.aborted, true);
  release();
  await first;
  assert.equal(store.access.view, false);
  assert.equal(store.data.groups.length, 0);
  await store.start(33, t, false);
  assert.equal(store.error, 'offline');
  assert.equal(store.data.groups.length, 0);
  assert.equal(typeof store.source.history, 'function');
  await store.start(34, t, true);
  assert.equal(store.access.view, true);
  assert.equal(store.access.manage, false);
  assert.equal(store.data.groups[0].bizId, 34);
  assert.equal(store.editable(store.data.groups[0]), false);
  assert.equal(store.supportsR2, true);
  await store.start(35, t, false);
  assert.equal(store.data.groups.length, 0);
  assert.equal(store.supportsR2, true);
  await store.start(36, t, false);
  assert.equal(store.supportsR2, false);
  assert.deepEqual(
    requests.map(request => request.id),
    [31, 32, 33, 34, 35, 36]
  );
  assert.deepEqual(catalogs, [33, 34, 35, 36]);
  store.stop();
  assert.equal(requests.at(-1).signal.aborted, true);
  assert.equal(store.source, undefined);
}

for (const environment of ['development', 'production']) {
  test(`Pinia 在 ${environment} 下校验当前空间权限、忽略旧响应并保留加载错误`, () => verifyStore(environment));
}

test('development entry requests governance APIs and recovers from candidate failures without reloading the catalog', async () => {
  const vue = require(require.resolve('vue', { paths: [root] }));
  const pinia = require(require.resolve('pinia', { paths: [root] }));
  const catalogRequests = [];
  let finishLookups;
  let finishFields;
  let lookupAttempts = 0;
  let fieldAttempts = 0;
  let releaseGroups;
  const { useGovernanceStore } = load(
    'store/governance',
    {
      vue,
      pinia,
      process: { env: { NODE_ENV: 'development' } },
      '@/hooks/use-match-rule-fields': {
        useMatchRuleFields(bizId) {
          assert.equal(bizId, 51);
          return {
            fields: vue.shallowRef([]),
            valueMap: vue.shallowRef(new Map()),
            fetchAllData: () => {
              fieldAttempts++;
              if (fieldAttempts === 1) {
                return new Promise((_, reject) => {
                  finishFields = () => reject(new Error('fields unavailable'));
                });
              }
              return Promise.resolve();
            },
          };
        },
      },
      'monitor-api/modules/iam': {
        async checkAllowedByActionIds(params) {
          catalogRequests.push(['permissions', params.bk_biz_id]);
          return [{ action_id: 'view_rule_v2', is_allowed: true }];
        },
      },
      'monitor-api/modules/model': {
        listAssignGroup(params) {
          catalogRequests.push(['groups', params.bk_biz_id]);
          return new Promise(resolve => {
            releaseGroups = () =>
              resolve([{ id: 1, bk_biz_id: 51, name: 'Group', priority: 1, dispatch_config_version: 2 }]);
          });
        },
        async listAssignRule(params) {
          catalogRequests.push(['rules', params.bk_biz_id, params.assign_group_id]);
          return { result: true, data: [] };
        },
        listActionConfig() {
          lookupAttempts++;
          if (lookupAttempts === 1) {
            return new Promise((_, reject) => {
              finishLookups = () => reject({ data: { message: 'workflows unavailable' } });
            });
          }
          return Promise.resolve([{ id: 1, name: 'Workflow', plugin_type: 'itsm' }]);
        },
      },
    },
    new Map()
  );
  const store = useGovernanceStore(pinia.createPinia());
  const starting = store.start(51, t, false);
  assert.equal(store.loading, true);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(store.lookupsLoading, true);
  assert.equal(store.fieldsLoading, true);
  releaseGroups();
  await starting;
  assert.equal(store.loading, false);
  assert.equal(store.access.manage, false);
  assert.equal(store.data.groups[0].name, 'Group');
  assert.deepEqual(catalogRequests, [
    ['permissions', 51],
    ['groups', 51],
    ['rules', 51, 1],
  ]);
  assert.equal(store.lookupsLoading, true);
  assert.equal(store.fieldsLoading, true);

  finishLookups();
  finishFields();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(store.error, '');
  assert.equal(store.lookupError, 'workflows unavailable');
  assert.equal(store.fieldError, 'fields unavailable');
  assert.equal(store.lookupsLoading, false);
  assert.equal(store.fieldsLoading, false);
  const retries = [store.loadLookups(), store.loadFields()];
  assert.equal(store.lookupsLoading, true);
  assert.equal(store.fieldsLoading, true);
  await Promise.all(retries);
  assert.equal(store.lookupError, '');
  assert.equal(store.fieldError, '');
  assert.equal(store.processes.get(1), 'Workflow');
  assert.equal(catalogRequests.length, 3);
  store.stop();
});

test('开发、测试和生产构建均校验列表查看权限与配置管理权限', () => {
  for (const env of ['production', 'development', 'test']) {
    const routes = load(
      '../../../monitor-pc/router/manager/alarm-governance',
      {
        process: { env: { NODE_ENV: env } },
      },
      new Map()
    ).default;
    assert.deepEqual(
      routes.map(route => route.meta.authority?.page),
      ['view_rule_v2', 'manage_rule_v2', 'manage_rule_v2']
    );
  }
});

// Vue2 主站的加载周期与 trace 的页面周期不同。分别控制 HTML 请求和后续异步 mount 的完成顺序。
function createHost(loadApp) {
  const fileName = path.resolve(__dirname, '../src/monitor-pc/pages/alarm-governance/alarm-governance.tsx');
  const { outputText, diagnostics } = ts.transpileModule(fs.readFileSync(fileName, 'utf8'), {
    fileName,
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      esModuleInterop: true,
      experimentalDecorators: true,
      jsx: ts.JsxEmit.React,
      jsxFactory: 'h',
    },
    reportDiagnostics: true,
  });
  assert.equal(diagnostics.length, 0);
  const calls = { loaded: [], mounted: [], unmounted: [], unloaded: [], committed: [] };
  const dependencies = {
    'vue-property-decorator': {
      Component: Object.assign(component => component, { registerHooks() {} }),
      Ref: () => () => {},
    },
    'vue-tsx-support': { Component: class {} },
    '@blueking/bk-weweb': {
      loadApp(options) {
        calls.loaded.push(options);
        return loadApp(options);
      },
      mount: (id, container, ready) => calls.mounted.push({ id, container, ready }),
      unmount: id => calls.unmounted.push(id),
      unload: url => calls.unloaded.push(url),
    },
    '@/components/ai-whale/ai-whale-bridge': { getAiWhaleHandle: () => ({}) },
    '@/store/modules/ai-whale': { enableAiAssistant: false },
    './alarm-governance.scss': {},
  };
  const output = {};
  new Function('require', 'exports', 'location', 'process', outputText)(
    id => dependencies[id],
    output,
    { hash: '#/trace/alarm-governance' },
    { env: { NODE_ENV: 'development', devHost: 'localhost' } }
  );
  const page = new output.default();
  page.$nextTick = () => Promise.resolve();
  page.container = { shadowRoot: {} };
  page.$store = { getters: { bizId: 7 }, commit: (...args) => calls.committed.push(args) };
  return { calls, page };
}

test('leaving the host while loading releases the cache and cannot mount the stale application', async () => {
  let release;
  const { calls, page } = createHost(
    () =>
      new Promise(resolve => {
        release = resolve;
      })
  );
  const loading = page.load();
  await Promise.resolve();
  const [request] = calls.loaded;
  assert.equal(request.url, 'http://localhost:7002/?bizId=7#/trace/alarm-governance');
  page.beforeDestroy();
  release();
  await loading;
  let cleaned = 0;
  request.data.setUnmountCallback(() => cleaned++);
  assert.equal(cleaned, 1);
  assert.deepEqual(calls.unmounted, [request.id]);
  assert.deepEqual(calls.unloaded, [request.url]);
  assert.equal(calls.mounted.length, 0);
  assert.equal(calls.committed.length, 0);
});

test('host retry installs fresh guards and a late mount tears down only its own sandbox', async () => {
  let attempts = 0;
  const { calls, page } = createHost(async () => {
    if (!attempts++) throw new Error('unavailable');
  });
  await page.load();
  assert.equal(page.failed, true);
  const [failed] = calls.loaded;
  assert.deepEqual(calls.unloaded, [failed.url]);
  await Promise.all([page.load(), page.load()]);
  const [, current] = calls.loaded;
  assert.equal(page.failed, false);
  assert.equal(calls.loaded.length, 2);
  assert.notEqual(failed.id, current.id);
  assert.equal(calls.mounted.length, 1);
  assert.equal(calls.mounted[0].container, page.container.shadowRoot);
  const guards = [];
  current.data.registerBeforeLeave(async (space = false) => {
    guards.push(space);
    return false;
  });
  failed.data.registerBeforeLeave(async () => true);
  let next;
  await page.beforeRouteLeave({}, {}, value => {
    next = value;
  });
  assert.equal(next, false);
  assert.equal(await page.beforeSpaceChange(), false);
  assert.deepEqual(guards, [false, true]);
  let cleaned = 0;
  current.data.setUnmountCallback(() => cleaned++);
  page.beforeDestroy();
  page.beforeDestroy();
  let stopped = 0;
  calls.mounted[0].ready({ unmount: () => stopped++ });
  assert.equal(stopped, 1);
  assert.equal(cleaned, 1);
  assert.deepEqual(calls.unmounted, [failed.id, current.id]);
  assert.deepEqual(calls.unloaded, [failed.url, current.url]);
});

test('realSource 按当前空间生成 BKFARA 资源管理地址，缺失 host 或空间信息时返回 undefined', () => {
  const spaces = [
    { id: 11, bk_biz_id: 11, space_type_id: 'bkcc', space_id: '11' },
    { id: -2, bk_biz_id: -2, space_type_id: 'bkci', space_id: 'demo/a b' },
    { id: 99, bk_biz_id: 99, space_type_id: 'bkcc', space_id: '' },
  ];
  const { bkfaraResourceUrl, realSource } = load(
    'services/real',
    {
      window: {
        bk_incident_saas_host: 'https://paas.example.com/o/bk_incident/',
        space_list: spaces,
      },
      'monitor-api/modules/assign': {},
      'monitor-api/modules/iam': {},
      'monitor-api/modules/model': {},
    },
    new Map()
  );

  assert.equal(
    bkfaraResourceUrl(11, 'https://paas.example.com/o/bk_incident/', spaces),
    'https://paas.example.com/o/bk_incident/bkcc_11/space/resource'
  );
  assert.equal(
    bkfaraResourceUrl(-2, 'https://paas.example.com/o/bk_incident///', spaces),
    'https://paas.example.com/o/bk_incident/bkci_demo%2Fa%20b/space/resource'
  );
  assert.equal(bkfaraResourceUrl(99, 'https://paas.example.com/o/bk_incident/', spaces), undefined);
  assert.equal(bkfaraResourceUrl(11, '', spaces), undefined);
  assert.equal(bkfaraResourceUrl(404, 'https://paas.example.com/o/bk_incident/', spaces), undefined);

  const controller = new AbortController();
  assert.equal(
    realSource(11, t, controller.signal).resourceUrl,
    'https://paas.example.com/o/bk_incident/bkcc_11/space/resource'
  );
  assert.equal(
    realSource(-2, t, controller.signal).resourceUrl,
    'https://paas.example.com/o/bk_incident/bkci_demo%2Fa%20b/space/resource'
  );
  assert.equal(realSource(99, t, controller.signal).resourceUrl, undefined);
});
