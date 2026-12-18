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

const { cloneRule, readMatches, readRule, writeDraft, writeRule, newRule } = load('transform');
const { batchReason, patchRule, ruleErrors, toggleMode, validateChange, validateGroup, validateRule } =
  load('utils/rules');
const { countAlerts, groupMatches, resultRows, sampleStats } = load('utils/matches');
const { catalog, errorText, readFieldErrors, readGroupData } = load('services/source');
const { createEntry, commitEntry, previewEntry, mergeRows } = load('services/save');
const { createMock } = load('mock/source');
const t = (text, params) => text.replace(/\{(\w+)\}/g, (_, key) => params[key]);
const time = [0, 3000000000];
async function context(scenario = 'demo') {
  const source = createMock(2, scenario, t);
  return { source, bizId: 2, t, active: () => true, ...(await catalog(source)) };
}
async function entryFor(ctx, id = 1) {
  const row = ctx.rules.find(item => item.groupId === id);
  return createEntry((await mergeRows(ctx, [row], [{ ...row, enabled: !row.enabled }]))[0]);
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
      additional_tags: [],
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
  ctx.after(() => scope.stop());
  const events = [];
  let focused = 0;
  const button = { isConnected: true, focus: () => focused++ };
  const refs = { control: { $el: button }, panel: {} };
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
          return { show: () => popups.add(options), destroy: () => popups.delete(options) };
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
  for (const [action, enabled, label] of [['toggle', false, '启用'], ['toggle', true, '停用'], ['remove', true, '删除']]) {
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
  const { rules } = await context();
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
    tags: ['key:a', 'key=b'],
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
  const mocks = {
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
      load(`components/${file}.tsx`, mocks, new Map()).default.setup(props, {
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
    initial: { ...newRule(), ai: { alertChatIds: ['001'], incidentChatIds: ['002'] }, tags: ['bad'] },
    actionsOnly: true,
  });
  historical.submit();
  assert.match(historical.errors.value.modes, /告警分派.*标签格式/);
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
  const { rules } = await context();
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
  const { rules } = await context();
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

test('a filtered edit loads all 1044 siblings including disabled rows and preserves settings', async () => {
  const ctx = await context('large');
  assert.equal(ctx.rules.length, 1050);
  const entry = await entryFor(ctx);
  const body = writeDraft(entry.change.draft);
  assert.equal(body.rules.length, 1044);
  assert.ok(body.rules.some(row => !row.is_enabled));
  assert.deepEqual(body.settings, { public_conditions: false });
  assert.equal(validateChange(entry.change, 2, ctx.groups, t), '');
  entry.change.draft.rules.pop();
  assert.match(validateChange(entry.change, 2, ctx.groups, t), /删除/);
});

test('reject duplicate, foreign and unconfirmed deletion, accept explicit deletions', async () => {
  const ctx = await context();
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
  const ctx = await context();
  const a = await entryFor(ctx);
  const b = await entryFor(ctx);
  await previewEntry(ctx, a, time);
  await previewEntry(ctx, b, time);
  assert.equal((await ctx.source.rules([1]))[0].enabled, true);
  await commitEntry(ctx, a);
  await commitEntry(ctx, b);
  assert.equal(a.state, 'confirmed');
  assert.equal(b.state, 'failed');
  assert.match(b.error, /其他人/);
  await assert.rejects(entryFor(ctx), /其他人/);
});

test('uncertain write is reconciled without re-submitting new rows or touching history', async () => {
  const ctx = await context('uncertain');
  const history = await ctx.source.history(time);
  const entry = await entryFor(ctx);
  entry.change.draft.rules.push(cloneRule(entry.change.draft.rules[0]));
  await previewEntry(ctx, entry, time);
  await commitEntry(ctx, entry);
  assert.equal(entry.state, 'uncertain');
  await previewEntry(ctx, entry, time);
  assert.equal(entry.state, 'confirmed');
  assert.equal((await ctx.source.rules([1])).length, 4);
  assert.deepEqual(await ctx.source.history(time), history);
});

test('confirmation applies only to the previewed body and rejects conflicting deletion intents', async () => {
  const ctx = await context();
  const row = ctx.rules[0];
  await assert.rejects(mergeRows(ctx, [row], [row], [row.id]), /归属/);
  await assert.rejects(mergeRows(ctx, [row], [], [row.id + 1]), /归属/);
  await assert.rejects(mergeRows(ctx, [row], [row, row]), /重复/);
  const entry = await entryFor(ctx);
  await previewEntry(ctx, entry, time);
  entry.change.draft.rules[0].tags = ['team:changed'];
  await commitEntry(ctx, entry);
  assert.equal(entry.state, 'failed');
  assert.match(entry.error, /重新预览/);
  assert.equal((await ctx.source.rules([1]))[0].enabled, row.enabled);
  await previewEntry(ctx, entry, time);
  await commitEntry(ctx, entry);
  assert.equal(entry.state, 'confirmed');
});

test('partial failures retry only unconfirmed groups', async () => {
  const ctx = await context('partial');
  const entries = await Promise.all([entryFor(ctx), entryFor(ctx, 2)]);
  const run = async () => {
    for (const entry of entries) {
      await previewEntry(ctx, entry, time);
      await commitEntry(ctx, entry);
    }
  };
  await run();
  assert.deepEqual(
    entries.map(entry => entry.state),
    ['confirmed', 'uncertain']
  );
  await run();
  assert.deepEqual(
    entries.map(entry => entry.state),
    ['confirmed', 'confirmed']
  );
});

test('A3 occurs only on confirmation and recovery uses the same ID after A6 failure', async () => {
  const ctx = await context();
  const group = { name: 'test', priority: 42, bizId: 2, settings: {}, editable: true };
  const row = cloneRule(ctx.rules[0]);
  row.groupId = undefined;
  const entry = createEntry({ base: { group, rules: [] }, draft: { group, rules: [row] }, deleted: [] });
  await previewEntry(ctx, entry, time);
  assert.equal((await ctx.source.groups()).length, 5);
  const save = ctx.source.save;
  ctx.source.save = () => Promise.reject(new Error('timeout'));
  await commitEntry(ctx, entry);
  assert.ok(entry.createdId);
  assert.equal(entry.state, 'uncertain');
  ctx.source.save = save;
  await previewEntry(ctx, entry, time);
  await commitEntry(ctx, entry);
  assert.equal(entry.state, 'confirmed', entry.error);
  assert.equal((await ctx.source.groups()).length, 6);
});

test('unsupported version forbids preview and save, failed reads never manufacture a blank row', async () => {
  const ctx = await context('legacy');
  await assert.rejects(entryFor(ctx), /R2/);
  ctx.source.rules = () => Promise.reject(new Error('offline'));
  await assert.rejects(readGroupData(ctx.source, 1, t), /offline/);
  assert.equal(newRule().enabled, true);
});

test('missing extensions stay omitted, explicit deactivation is serialized, invalid AI IDs cannot be coerced', async () => {
  const { rules } = await context();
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
  const { change } = await entryFor(await context());
  const draft = change.draft;
  const e = {
    data: { message: 'failed', data: { rules: [{}, { dispatch_config: { ai_analysis: ['missing IDs'] } }] } },
  };
  assert.equal(errorText(e, 'error', draft, t), `第 2 行，#${draft.rules[1].id} · missing IDs`);
  assert.equal(errorText({ data: { error_details: { popup_message: 'popup', detail: 'detail' } } }, 'error'), 'popup');
  assert.equal(errorText({ data: { user_groups: ['missing team'] } }, 'error'), 'missing team');
  assert.equal(errorText({}, 'error'), 'error');
});

test('接口按提交时规则顺序定位嵌套字段，不把异常消息或未知下标标在输入控件上', async () => {
  const {
    change: { draft },
  } = await entryFor(await context());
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
  const { groups, rules } = await context();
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
  const ctx = await context();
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
  const ctx = await context();
  const sample = { id: '90071992547409931234', alert_name: 'Critical CPU', severity: 2, content: 'CPU' };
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
        dispatch_result: { noise: false, noise_scopes: ['dispatch'], ai_analysis: { alert_chat_ids: ['1'] } },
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
  assert.equal(resultRows(groups, 'noise')[0].sample.time, undefined);
  assert.deepEqual(resultRows(groups, 'noise')[0].sample.blockedScopes, { ai: 'ordinary_at_same_priority' });
  const rows = resultRows(groups, 'dispatch');
  assert.equal(countAlerts(rows), 0);
  assert.equal(groupMatches(groups, rows, 'dispatch', '').length, 2);
  assert.equal(resultRows(groups, 'dispatch', 'def')[0].effective, false);
});

test('rejects unverified receipt IDs, mismatched readback and changed business context', async () => {
  const ctx = await context();
  const entry = await entryFor(ctx);
  const save = ctx.source.save;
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
  const { rules, groups } = await context();
  const rule = { ...writeRule(rules[0]), assign_group_id: 1, bk_biz_id: 2 };
  const requests = [];
  let response = { data: [rule], result: true };
  let settings;
  function record(method, result) {
    return async (data, options) => {
      requests.push({ method, data, options });
      return result();
    };
  }
  const { realSource } = load('services/real', {
    'monitor-api/modules/assign': {
      matchDebugV2: record('debug', () => []),
      batchUpdateV2: record('save', () => ({ rules: [rule.id] })),
    },
    'monitor-api/modules/iam': {
      checkAllowedByActionIds: record('permissions', () => [{ action_id: 'view_rule_v2', is_allowed: true }]),
    },
    'monitor-api/modules/model': {
      listAssignRule: record('rules', () => response),
      retrieveAssignGroup: async () => ({ id: 1, bk_biz_id: 2, settings }),
      listUsersUser: record('users', () => ({ count: 1, results: [{ username: 'demo_user', display_name: 'Demo' }] })),
    },
  });
  const controller = new AbortController();
  const source = realSource(2, t, controller.signal);
  assert.equal(source.mock, false);
  assert.equal(source.history, undefined);
  assert.deepEqual(await source.permissions(), { view: true, manage: false, teams: false });
  assert.deepEqual(await source.rules([]), []);
  await source.rules([1, 3]);
  await source.rules([1]);
  assert.deepEqual(requests[1].data, { bk_biz_id: 2, assign_group_ids: '[1,3]' });
  assert.deepEqual(requests[2].data, { bk_biz_id: 2, assign_group_id: 1 });
  assert.equal(requests[2].options.needRes, true);
  await assert.rejects(source.group(1), /设置不完整/);
  settings = { public_conditions: true, extra: { preserve_me: 'yes' } };
  const returned = await source.group(1);
  assert.deepEqual(returned.settings, settings);
  assert.notEqual(returned.settings, settings);
  assert.deepEqual(await source.users('d e+m', 20), { count: 1, list: [{ id: 'demo_user', name: 'Demo' }] });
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
  const group = groups.find(group => group.id === 1);
  const draft = { group, rules: [rules[0]] };
  await source.debug(time);
  await source.debug(time, draft);
  await source.save(writeDraft(draft));
  const preview = { start_time: time[0], end_time: time[1], max_alert_count: 1000 };
  assert.deepEqual(requests.at(-3).data, { ...preview, bk_biz_id: 2 });
  assert.deepEqual(requests.at(-2).data, { ...preview, ...writeDraft(draft) });
  assert.deepEqual(requests.at(-1).data, writeDraft(draft));
  assert.ok(requests.every(req => req.options.signal === controller.signal && !req.options.needBiz));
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
async function workflowHarness(scenario, routeName = 'alarm-governance-edit') {
  const ctx = await context(scenario);
  const vue = require(require.resolve('vue', { paths: [root] }));
  const events = { leave: null, messages: [], dialogs: [], routes: [], stopped: false };
  const store = {
    source: ctx.source,
    bizId: ctx.bizId,
    data: ctx,
    supportsR2: true,
    access: { manage: true },
    fieldMap: new Map([['alert.metric', { alias: '监控指标' }]]),
    valueNames: new Map([['alert.metric', new Map([['cpu', 'CPU 使用率']])]]),
    teams: new Map([[1, '采集负责人']]),
    processes: new Map([[9, '工单套餐']]),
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
  const mocks = {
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
  const { useWorkflow } = load('hooks/use-workflow', mocks, cache);
  const { useGroupEditor } = load('hooks/use-group-editor', mocks, cache);
  const { useResults } = load('hooks/use-results', mocks, cache);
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
  assert.equal(flow.entries.value.length, 0);
});

test('千行草稿按键定位多行错误，前插、删除、撤销不串行，重复提交能再次定位', async ctx => {
  const { flow, useGroupEditor, flush, unmount } = await workflowHarness('large');
  ctx.after(unmount);
  const editor = useGroupEditor(1, flow);
  await flush();
  const last = editor.rows.value.at(-1);
  assert.equal(editor.rows.value.length, 1044);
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
  assert.equal(flow.entries.value.length, 0);
  assert.equal(flow.results.value, undefined);
});

test('预览字段错误返回原草稿，修正一项不抹掉其他提示，重试不残留旧错误', async ctx => {
  const { flow, useGroupEditor, flush, unmount, store } = await workflowHarness();
  ctx.after(unmount);
  const editor = useGroupEditor(1, flow);
  await flush();
  const first = editor.rows.value[0];
  const debug = store.source.debug;
  store.source.debug = async () => {
    throw {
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
  await flush();
  assert.equal(flow.entries.value[0].state, 'failed');
  assert.ok(flow.entries.value[0].fieldErrors);
  await flow.dismissSummary();
  assert.deepEqual(editor.fields.value, { name: '已存在', priority: '优先级冲突' });
  assert.equal(editor.rowErrors.value.get(first.key).actions, '组已失效');
  editor.editGroup({ name: '另一名称' });
  assert.deepEqual(editor.fields.value, { priority: '优先级冲突' });
  editor.update([{ ...first, teams: [11] }]);
  assert.equal(editor.rowErrors.value.get(first.key).conditions, '字段冲突');
  assert.equal(editor.rowErrors.value.get(first.key).actions, '');
  store.source.debug = debug;
  editor.submit(false);
  await flush();
  assert.equal(flow.entries.value[0].state, 'ready');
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

test('列表单行气泡确认后只提交一次，先调试再整组保存并回读，保留其他规则', async testContext => {
  const { ctx, flow, store, events, unmount } = await workflowHarness('demo', 'alarm-governance');
  testContext.after(unmount);
  const calls = [];
  for (const method of ['debug', 'save']) {
    const original = ctx.source[method];
    ctx.source[method] = (...args) => {
      calls.push(method);
      return original(...args);
    };
  }
  const [rule, ...others] = ctx.rules.filter(item => item.groupId === 1);
  const current = () => store.data.rules.find(item => item.id === rule.id);
  for (const action of ['toggle', 'toggle', 'remove']) {
    const before = current();
    const task = flow.confirmRow(action, before);
    assert.equal(flow.busy.value, true);
    await flow.confirmRow(action, before);
    await task;
    assert.deepEqual(calls.splice(0), ['debug', 'save']);
    assert.equal(current()?.enabled, action === 'remove' ? undefined : !before.enabled);
    const remaining = store.data.rules.filter(item => item.groupId === 1 && item.id !== rule.id);
    assert.deepEqual(remaining.map(writeRule), others.map(writeRule));
    assert.deepEqual(flow.entries.value, []);
    assert.equal(flow.busy.value, false);
  }
  assert.equal(events.messages.length, 3);
  assert.deepEqual(events.routes, []);
  assert.deepEqual(events.dialogs, []);
});

test('气泡确认后调试失败不写入，重试需再次确认，写入超时回读成功后不重复删除', async testContext => {
  const { ctx, flow, store, events, unmount } = await workflowHarness('uncertain', 'alarm-governance');
  testContext.after(unmount);
  const rule = ctx.rules[0];
  const { debug, save } = ctx.source;
  let writes = 0;
  ctx.source.save = body => {
    writes++;
    return save(body);
  };
  ctx.source.debug = async () => { throw new Error('预览失败'); };
  await flow.confirmRow('remove', rule);
  assert.equal(flow.entries.value[0].state, 'failed');
  assert.equal(flow.busy.value, false);
  ctx.source.debug = debug;
  await flow.run('preview');
  assert.equal(flow.entries.value[0].state, 'ready');
  assert.equal(writes, 0);
  await flow.run('commit');
  assert.equal(flow.entries.value[0].state, 'uncertain');
  await flow.confirmRow('remove', rule);
  await flow.run('preview');
  assert.equal(writes, 1);
  assert.equal(flow.entries.value.length, 0);
  assert.equal(store.data.rules.some(item => item.id === rule.id), false);
  assert.equal(events.messages.length, 1);
});

test('cross-group workflow keeps successful groups, rechecks failed group and saves after confirmation only', async () => {
  const { ctx, flow, events, flush, store } = await workflowHarness('partial');
  const originals = [ctx.rules[0], ctx.rules[3]];
  const attempted = [];
  const save = ctx.source.save;
  ctx.source.save = body => {
    attempted.push(body.assign_group_id);
    return save(body);
  };
  flow.openBatch('enabled', originals);
  flow.saveBatch(
    originals,
    originals.map(row => ({ ...row, enabled: false }))
  );
  await flush();
  assert.deepEqual(attempted, []);
  assert.deepEqual(
    flow.entries.value.map(row => row.state),
    ['ready', 'ready']
  );
  flow.showPreview(flow.entries.value[0]);
  assert.equal(flow.results.value.focus, 1);
  flow.results.value = undefined;
  await flow.run('commit');
  assert.deepEqual(
    flow.entries.value.map(row => row.state),
    ['confirmed', 'uncertain']
  );
  await flow.run('preview');
  assert.deepEqual(attempted, [1, 2]);
  await flow.run('commit');
  assert.deepEqual(attempted, [1, 2, 2]);
  assert.equal(events.messages.length, 1);
  assert.equal(flow.dirty.value, false);
  assert.ok(originals.every(row => !store.data.rules.find(item => item.id === row.id).enabled));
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
  store.source.debug = store.source.history = async () => {
    calls++;
    return [];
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
  assert.equal(flow.entries.value.length, 0);
  const debug = useResults(flow.results.value);
  const history = useResults({ history: true });
  await flush();
  assert.equal(debug.aggregate.value, true);
  assert.equal(history.aggregate.value, false);
  assert.equal(debug.panels.value[debug.expanded.value[0]].name, 'Draft group');
  for (const keyword of ['CPU 使用率', '监控指标', '采集负责人', '工单套餐', 'alert.metric']) {
    history.search.value = keyword;
    assert.ok(history.rows.value.length > 0, keyword);
  }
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

test('mock previews react to conditions and time ranges and share a single result for each alert', async () => {
  const ctx = await context();
  const before = await ctx.source.debug(time);
  const outcomes = new Map();
  const samples = before.flatMap(group => group.matches.flatMap(match => match.samples));
  for (const row of samples) {
    if (outcomes.has(row.id)) assert.deepEqual(row.result, outcomes.get(row.id));
    outcomes.set(row.id, row.result);
  }
  assert.ok(samples.some(row => row.inactive));
  assert.ok(samples.some(row => !row.inactive && Object.keys(row.suppressed).length));
  assert.ok(samples.some(row => row.noiseScopes.length && Object.keys(row.blockedScopes).length));
  assert.ok(before.some(group => group.count === 0 && group.matches.some(match => match.samples.length)));
  for (const mode of ['ai', 'noise', 'dispatch']) assert.ok(countAlerts(resultRows(before, mode)) > 0, mode);
  const draft = await readGroupData(ctx.source, 1, t);
  const [first] = draft.rules;
  first.conditions = [{ field: 'alert.name', method: 'eq', values: ['missing-alert'], join: '' }];
  const preview = async () => (await ctx.source.debug(time, draft)).find(group => group.id === 1).matches[0];
  assert.equal((await preview()).samples.length, 0);
  first.conditions.push({ field: 'alert.name', method: 'eq', values: ['apm_trace_error_metric'], join: 'or' });
  first.ai.alertChatIds = ['demo-channel'];
  const hit = await preview();
  assert.deepEqual(
    hit.samples.map(row => row.name),
    ['apm_trace_error_metric']
  );
  assert.deepEqual(hit.samples[0].result.ai_analysis.alert_chat_ids, ['demo-channel']);
  assert.deepEqual(await ctx.source.debug(time), before);
  const historical = await ctx.source.history([1, 2]);
  assert.ok(historical.every(group => !group.count && group.matches.every(match => !match.samples.length)));
});

test('large mock simulates all rule rows and marks the changed row without truncating after ten', async () => {
  const ctx = await context('large');
  const last = ctx.rules.at(-1);
  const [change] = await mergeRows(ctx, [last], [{ ...last, enabled: !last.enabled }]);
  const entry = createEntry(change);
  await previewEntry(ctx, entry, time);
  assert.equal(entry.state, 'ready');
  const group = entry.preview.find(group => group.id === last.groupId);
  assert.equal(group.matches.length, 1044);
  assert.deepEqual(
    group.matches.filter(item => item.changed).map(item => item.rule.id),
    [last.id]
  );
  await commitEntry(ctx, entry);
  assert.equal(entry.state, 'confirmed');
  assert.equal(entry.saved.rules.length, 1044);
});

test('Pinia rejects old space responses, applies permissions and never falls back to mock on errors', async () => {
  const vue = require(require.resolve('vue', { paths: [root] }));
  const pinia = require(require.resolve('pinia', { paths: [root] }));
  const requests = [];
  let release;
  const deps = {
    vue,
    pinia,
    process: { env: { NODE_ENV: 'production' } },
    '@/hooks/use-match-rule-fields': {
      useMatchRuleFields: () => ({
        fields: vue.shallowRef([]),
        valueMap: vue.shallowRef(new Map()),
        fetchAllData: async () => {},
      }),
    },
    '../services/real': {
      realSource(id, _t, signal) {
        requests.push({ id, signal });
        const data = createMock(id, 'demo', t);
        const permissions = () =>
          id === 31
            ? new Promise(resolve => {
                release = resolve;
              })
            : Promise.resolve({ view: id !== 32, manage: true, teams: true });
        const groups = () => (id === 33 ? Promise.reject(new Error('offline')) : data.groups());
        return { ...data, permissions, groups, mock: false, history: undefined };
      },
    },
  };
  const { useGovernanceStore } = load('store/governance', deps, new Map());
  const store = useGovernanceStore(pinia.createPinia());
  const first = store.start(31, 'demo', t, false);
  await store.start(32, 'demo', t, false);
  assert.equal(requests[0].signal.aborted, true);
  release({ view: true, manage: true, teams: true });
  await first;
  assert.equal(store.access.view, false);
  assert.equal(store.data.groups.length, 0);
  await store.start(33, 'demo', t, false);
  assert.equal(store.error, 'offline');
  assert.equal(store.source.mock, false);
  await store.start(34, 'demo', t, true);
  assert.equal(store.access.view, true);
  assert.equal(store.access.manage, false);
  assert.equal(store.data.groups[0].bizId, 34);
  assert.equal(store.editable(store.data.groups[0]), false);
  assert.deepEqual(
    requests.map(request => request.id),
    [31, 32, 33, 34]
  );
  store.stop();
  assert.equal(requests.at(-1).signal.aborted, true);
  assert.equal(store.source, undefined);
});

test('development entry uses local governance data without flags, including search, dimensions and write verification', async () => {
  const vue = require(require.resolve('vue', { paths: [root] }));
  const pinia = require(require.resolve('pinia', { paths: [root] }));
  const calls = [];
  const fail = name => {
    calls.push(name);
    throw new Error(`Unexpected API call ${name}`);
  };
  const api = new Proxy({}, { get: (_, name) => () => fail(name) });
  const { useGovernanceStore } = load(
    'store/governance',
    {
      vue,
      pinia,
      process: { env: { NODE_ENV: 'development' } },
      '../services/real': { realSource: () => fail('realSource') },
      ...Object.fromEntries(
        ['alert', 'assign', 'event_plugin', 'grafana', 'model', 'strategies'].map(name => [
          `monitor-api/modules/${name}`,
          api,
        ])
      ),
    },
    new Map()
  );
  const store = useGovernanceStore(pinia.createPinia());
  await store.start(51, '', t, false);
  assert.equal(store.error, '');
  assert.equal(store.mockScenario, 'demo');
  assert.equal(store.source.mock, true);
  assert.equal(store.access.manage, true);
  assert.equal(store.data.rules.length, 9);
  assert.ok(store.teams.size && store.processes.size);
  assert.equal(store.fieldError, '');
  for (const key of [
    'alert.strategy_id',
    'alert.metric',
    'alert.event_source',
    'alert.scenario',
    'alert.name',
    'dynamic_group',
    'notice_users',
    'is_empty_users',
    'ip',
    'tags.env',
    'labels',
    'bk_cloud_id',
    'set.bk_set_name',
    'module.bk_module_name',
    'host.bk_os_type',
  ]) {
    assert.ok(store.fieldMap.has(key), key);
    assert.ok(store.valueNames.get(key)?.size, key);
  }
  const users = await store.source.users('DEMO-', 1);
  assert.equal(users.list.length, 1);
  assert.ok(users.count > 1);
  assert.equal(store.valueNames.get('notice_users').has('demo-reviewer'), false);
  assert.equal((await store.source.users('复核', 20)).list[0].id, 'demo-reviewer');
  assert.equal((await store.source.users('负责人', 20)).list[0].id, 'demo-owner');
  assert.deepEqual(await store.source.users('missing', 20), { count: 0, list: [] });
  const first = store.source.createFields();
  first.fetchStrategyDimensions(['812', '812', '913']);
  assert.equal((await first.getValueFn({ fields: ['hostname'], limit: 1 })).list.length, 1);
  assert.deepEqual(
    first.valueMap.value.get('zone').map(item => item.id),
    ['zone-a', 'zone-b', 'zone-c']
  );
  assert.equal(store.valueNames.has('hostname'), false);
  assert.equal(store.source.createFields().valueMap.value.size, 0);
  const ctx = store.saveContext();
  const initial = await ctx.source.history(time);
  const [row] = store.data.rules;
  const [change] = await mergeRows(ctx, [row], [{ ...row, enabled: false }]);
  const entry = createEntry(change);
  await previewEntry(ctx, entry, time);
  assert.equal(entry.state, 'ready');
  await commitEntry(ctx, entry);
  assert.equal(entry.state, 'confirmed');
  await store.refresh();
  assert.equal(store.data.rules.find(item => item.id === row.id).enabled, false);
  assert.deepEqual(await ctx.source.history(time), initial);
  await store.start(51, 'no-access', t, false);
  assert.equal(store.access.view, false);
  assert.equal(store.data.groups.length, 0);
  await store.start(51, 'invalid', t, false);
  assert.match(store.error, /未知/);
  assert.equal(store.source, undefined);
  assert.deepEqual(calls, []);
  store.stop();
});

test('governance route permissions come from the mock only in development', () => {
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
      env === 'development' ? [undefined, undefined, undefined] : ['view_rule_v2', 'manage_rule_v2', 'manage_rule_v2']
    );
  }
});

test('development mock recovers after failure and isolates business data and read-only cases', async () => {
  const { mockSource } = load('mock/source');
  const error = mockSource(21, 'error', t);
  await assert.rejects(catalog(error), /加载失败/);
  assert.equal((await catalog(error)).rules.length, 9);
  const demo = createMock(21, 'demo', t);
  await demo.destroy(1);
  assert.equal((await demo.groups()).length, 4);
  assert.equal((await createMock(22, 'demo', t).groups()).length, 5);
  assert.equal((await createMock(21, 'read-only', t).permissions()).manage, false);
  assert.equal((await createMock(21, 'no-access', t).permissions()).view, false);
  assert.deepEqual(await catalog(createMock(21, 'empty', t)), { groups: [], rules: [] });
  assert.throws(() => createMock(21, 'unknown', t), /未知/);
});

test('mock rejects writes to locked groups and keeps omitted extensions, disabled actions and settings', async () => {
  const source = createMock(54, 'demo', t);
  const data = await readGroupData(source, 1, t);
  const body = writeDraft(data);
  const ai = body.rules[0].dispatch_config;
  delete body.rules[0].dispatch_config;
  body.rules[0].actions.find(row => row.action_type === 'itsm').is_enabled = false;
  body.settings = { public_conditions: true, extra: { active: true } };
  await source.save(body);
  body.settings.extra.active = false;
  const written = writeDraft(await readGroupData(source, 1, t));
  assert.deepEqual(written.rules[0].dispatch_config, ai);
  assert.equal(written.rules[0].actions.find(row => row.action_type === 'itsm').is_enabled, false);
  assert.equal(written.settings.extra.active, true);
  await assert.rejects(source.save({ ...body, bk_biz_id: 55 }), /归属/);
  await assert.rejects(source.save({ ...body, rules: [body.rules[0], body.rules[0]] }), /重复/);
  await assert.rejects(source.save({ ...body, assign_group_id: 4 }), /不可编辑/);
  await assert.rejects(source.destroy(4), /不可编辑/);
  assert.deepEqual(writeDraft(await readGroupData(source, 1, t)), written);
  const readOnly = createMock(54, 'read-only', t);
  await assert.rejects(readOnly.save(body), /不可编辑/);
  await assert.rejects(readOnly.destroy(1), /不可编辑/);
  await assert.rejects(readOnly.create({ ...data.group, id: undefined }), /不可编辑/);
  await assert.rejects(readOnly.debug(time), /不可编辑/);
  assert.ok((await readOnly.history(time)).length);
  const denied = createMock(54, 'no-access', t);
  await assert.rejects(denied.groups(), /无权限/);
  await assert.rejects(denied.history(time), /无权限/);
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
