const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const ts = require('typescript');
const vue = require('../src/trace/node_modules/vue');

// TSX 经 vue.h 转译，字符串标签不会像构建期 @vue/babel-plugin-jsx 那样解析全局组件，这里补齐 i18n-t。
const I18nT = {
  inheritAttrs: false,
  props: { keypath: { type: String, required: true }, tag: { type: String, default: 'span' } },
  setup(props, { slots }) {
    return () => {
      const parts = [];
      let last = 0;
      for (const match of props.keypath.matchAll(/\{(\w+)\}/g)) {
        parts.push(props.keypath.slice(last, match.index), slots[match[1]]?.() ?? match[0]);
        last = match.index + match[0].length;
      }
      parts.push(props.keypath.slice(last));
      return vue.h(props.tag, parts.flat().filter(part => part !== ''));
    };
  },
};
const jsx = new Proxy(vue, {
  get: (target, key) => (key === 'h'
    ? (type, ...rest) => target.h(type === 'i18n-t' ? I18nT : type, ...rest)
    : target[key]),
});

const trace = path.resolve(__dirname, '../src/trace');
const root = path.join(trace, 'pages/alarm-center/common-detail/components/alarm-view/governance');

test('告警详情和配置摘要各自加载组件私有样式，单独复用时不依赖外层页面', () => {
  const summary = path.join(trace, 'pages/alarm-governance/components');
  // 只约束确有私有样式的视图。状态转发组件和纯逻辑文件无需创建空样式。
  const components = path.join(root, 'components');
  const owners = [
    [root, 'governance', '.adg-panel'],
    [path.join(components, 'governance-card'), 'governance-card', '.adg-header', '.adg-popover-content'],
    [path.join(components, 'action-result'), 'action-result', '.adg-notice'],
    [path.join(components, 'group-link'), 'group-link', '.adg-group-name'],
    [path.join(components, 'governance-skeleton'), 'governance-skeleton', '.adg-skeleton'],
    [path.join(components, 'conditions'), 'conditions', '.adg-conditions'],
    [path.join(components, 'rule-diff'), 'rule-diff', '.adg-diff'],
    [path.join(components, 'rule-mode-config'), 'rule-mode-config', '.adg-mode-config'],
    [summary, 'action-summary', '.ag-mode'],
    [summary, 'summary-fields', '.ag-summary-line'],
  ];
  for (const [dir, name, ...selectors] of owners) {
    const file = path.join(dir, name + '.tsx');
    const source = ts.createSourceFile(file, fs.readFileSync(file, 'utf8'), ts.ScriptTarget.Latest);
    const style = './' + name + '.scss';
    assert.ok(source.statements.some(node => ts.isImportDeclaration(node) && node.moduleSpecifier.text === style),
      name + ' 应直接引入 ' + style);
    const sheet = fs.readFileSync(path.join(dir, style), 'utf8');
    for (const selector of selectors) assert.ok(sheet.includes(selector), style + ' 缺少 ' + selector);
  }
});

// 只替换网络和宿主边界，快照转换、裁决投影和治理配置页共用同一份源码。
function loader(mocks = {}) {
  const cache = new Map();
  function load(name, from = root) {
    if (name in mocks) return mocks[name];
    if (/\.(scss|svg)$/.test(name)) {
      assert.ok(fs.existsSync(path.resolve(from, name)), 'Missing asset ' + name);
      return { default: name };
    }
    if (name === 'bkui-vue/lib/shared') return { bkZIndexManager: { getModalNextIndex: () => 2001 } };
    if (name === 'lodash') return require(name);
    if (name === 'vue') return vue;
    if (!name.startsWith('.') && !name.startsWith('@/')) throw new Error('Unexpected dependency ' + name);
    const target = name.startsWith('@/') ? path.join(trace, name.slice(2)) : path.resolve(from, name);
    const file = fs.existsSync(target + '.ts') ? target + '.ts' : target + '.tsx';
    if (cache.has(file)) return cache.get(file);
    const { outputText, diagnostics } = ts.transpileModule(fs.readFileSync(file, 'utf8'), {
      fileName: file,
      reportDiagnostics: true,
      compilerOptions: {
        module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022,
        jsx: ts.JsxEmit.React, jsxFactory: 'vue.h', jsxFragmentFactory: 'vue.Fragment',
      },
    });
    assert.deepEqual(diagnostics, []);
    const exports = {};
    cache.set(file, exports);
    new Function('require', 'exports', 'vue', 'window', outputText)(id => load(id, path.dirname(file)), exports, jsx, mocks.window);
    return exports;
  }
  return load;
}

const load = loader();
const { buildGovernance } = load('./utils/model');
const { readSnapshot, compareRule, diffRule } = load('./utils/snapshot');
const { readRule } = load('@/pages/alarm-governance/transform');

const condition = { field: 'tags.team', method: 'eq', condition: '', value: ['orders'] };
const ai = { alert_chat_ids: ['chat-a', 'chat-shared'], incident_chat_ids: ['chat-i'] };
const notice = { action_type: 'notice', is_enabled: true };
const snapshot = (id, groupId, actions, extra = {}) => ({
  id, bk_biz_id: 2, assign_group_id: groupId, is_enabled: true, conditions: [condition],
  user_groups: [], actions, alert_severity: 0, additional_tags: [], user_type: 'main', ...extra,
});
const hit = (rule_id, group_id, priority, action_types, extra = {}) => ({
  rule_id, group_id, group_name: 'group ' + group_id, priority, action_types, suppressed_actions: {}, ...extra,
});
const detail = (info, evaluation = { status: 'matched' }, strategy) => ({
  id: '179720640000000001', bk_biz_id: 2, severity: 1,
  extra_info: { dispatch_evaluation: evaluation, matched_rule_info: { history_complete: true, ...info }, strategy },
});
const result = { ai_analysis: null, noise: false, noise_scopes: [] };

test('R3 订单演练保留被压制组的配置，通知拦截不影响 AI，按每组的历史时间展示', () => {
  const data = detail({
    matched_rules: [
      hit(11, 7, 100, ['ai_analysis'], { matched_at: 1797206400 }),
      hit(12, 7, 100, ['noise'], { matched_at: 1797206400, noise_scopes: ['dispatch'] }),
      hit(9, 8, 90, [], { matched_at: 1797206401, suppressed_actions: { notice: 'noise_won' } }),
    ],
    rule_snaps: {
      9: snapshot(9, 8, [notice], { user_groups: [10] }),
      11: snapshot(11, 7, [{ action_type: 'ai_analysis', ...ai }]),
      12: snapshot(12, 7, [{ action_type: 'noise', noise_scopes: ['dispatch'], remark: 'drill' }]),
    },
    dispatch_result: { ai_analysis: ai, noise: true, noise_scopes: ['dispatch'] },
  }, { status: 'matched', evaluated_at: 1797206402, notification: { source: 'suppressed', user_groups: [], follow_groups: [] } });
  const previous = structuredClone(data);
  const model = buildGovernance(data);
  const [dispatch, analysis, noise] = model.cards;
  assert.equal(model.status, 'matched');
  assert.equal(model.evaluatedAt, 1797206402);
  assert.equal(model.notification.source, 'suppressed');
  assert.equal(model.analysis, 'selected');
  assert.deepEqual(model.scopes, ['dispatch']);
  assert.equal(dispatch.inactiveCount, 1);
  assert.equal(dispatch.groups[0].matchedAt, 1797206401);
  assert.equal(dispatch.groups[0].state, 'inactive');
  assert.deepEqual(dispatch.groups[0].rows[0].rule.teams, [10]);
  assert.equal(dispatch.groups[0].rows[0].reasons[0].reason, 'noise_won');
  assert.deepEqual(analysis.groups.map(g => g.id), [7]);
  assert.deepEqual(noise.groups.map(g => g.id), [7]);
  assert.equal(noise.groups[0].matchedAt, 1797206400);
  assert.equal(noise.groups[0].rows[0].rule.noise.remark, 'drill');
  assert.deepEqual(data, previous);
});

test('R3 混合裁决按卡片归组，保留空流程、未入选属性和双向部分生效', () => {
  const model = buildGovernance(detail({
    dispatch_result: { ...result, noise_scopes: ['ai'] },
    itsm_actions: { 42: [] },
    matched_rules: [
      hit(34, 19, 80, ['itsm']),
      hit(31, 17, 100, ['notice'], { attributes_selected: true }),
      hit(32, 17, 100, ['noise'], {
        noise_scopes: ['ai'], suppressed_noise_scopes: { dispatch: 'ordinary_at_same_priority' },
      }),
      hit(33, 18, 90, [], { attributes_selected: false, suppressed_actions: { ai_analysis: 'noise_won' } }),
    ],
  }, { status: 'matched', notification: { source: 'dispatch', user_groups: [30], follow_groups: [] } }));
  const [dispatch, analysis, noise] = model.cards;
  assert.deepEqual(dispatch.groups.map(g => [g.id, g.state]), [[17, 'active'], [18, 'inactive'], [19, 'active']]);
  assert.equal(dispatch.groups[0].matchedAt, undefined);
  assert.equal(model.analysis, 'blocked');
  assert.equal(analysis.inactiveCount, 1);
  assert.equal(noise.inactiveCount, 0);
  assert.equal(noise.groups[0].state, 'partial');
  assert.deepEqual(noise.groups[0].rows[0].reasons, [{ action: 'dispatch', reason: 'ordinary_at_same_priority' }]);
  assert.deepEqual(model.processIds, [42]);
  assert.deepEqual(model.notification.teams, [30]);
});

test('只按明确全部未生效的组计数，同级保留，同组多行不重复，历史不完整不报总数', () => {
  const blocked = { notice: 'higher_priority_same_type' };
  const matched_rules = [
    hit(3, 2, 95, [], { suppressed_actions: blocked }),
    hit(4, 2, 95, [], { suppressed_actions: blocked }),
    hit(1, 1, 100, ['notice', 'ai_analysis']),
    hit(2, 1, 100, [], { suppressed_actions: blocked }),
    hit(5, 3, 100, ['notice']),
  ];
  const [card, analysis] = buildGovernance(detail({ matched_rules })).cards;
  assert.deepEqual(card.groups.map(g => g.id), [1, 3, 2]);
  assert.equal(card.groups[0].state, 'partial');
  assert.equal(card.groups[2].rows.length, 2);
  assert.equal(card.inactiveCount, 1);
  assert.equal(analysis.groups[0].state, 'active');
  assert.equal(buildGovernance(detail({ matched_rules, history_complete: false })).cards[0].inactiveCount, undefined);
});

test('未命中及缺失数据不自行补策略组，区分空数组、仅关注、失败、未执行和旧告警', () => {
  const strategy = { notice: { options: { assign_mode: ['only_notice', 'by_rule'] }, user_groups: [20] } };
  for (const source of ['none', 'strategy', 'dispatch', 'suppressed']) {
    const notification = { source, user_groups: [], follow_groups: source === 'dispatch' ? [7] : [] };
    const model = buildGovernance(detail({}, { status: 'unmatched', notification }, strategy));
    assert.equal(model.status, 'unmatched');
    assert.equal(model.notification.source, source);
    assert.deepEqual(model.notification.teams, []);
    assert.deepEqual(model.notification.followers, notification.follow_groups);
  }
  for (const status of ['failed', 'not_executed', 'unknown', undefined, 'other']) {
    const model = buildGovernance(detail({}, { status }, strategy));
    assert.equal(model.status, ['failed', 'not_executed'].includes(status) ? status : 'unknown');
    assert.equal(model.notification.source, 'unknown');
    assert.equal(model.analysis, 'unknown');
  }
  assert.equal(buildGovernance({}).status, 'unknown');
});

test('旧 AI 标签、全局阻断、默认分析和无裁决互不混淆', () => {
  const analysis = (dispatch_result, additional_tags) =>
    buildGovernance(detail({ dispatch_result, additional_tags })).analysis;
  const legacy = [{ key: 'is_ai_analyze', value: 'true' }];
  assert.equal(analysis(result, legacy), 'legacy');
  assert.equal(analysis(result), 'default');
  assert.equal(analysis({ ...result, noise: true }, legacy), 'blocked');
  assert.equal(analysis({ ...result, noise: true, noise_scopes: ['dispatch'] }, legacy), 'legacy');
  assert.equal(analysis(undefined, legacy), 'unknown');
  assert.equal(analysis({ noise: false }), 'unknown');
});

test('配置比较将历史扩展动作归一，忽略运行进度和展示名，动态展开不能证明配置变更', () => {
  const group = { id: 7, name: 'group 7', priority: 100 };
  const match = hit(11, 7, 100, ['ai_analysis']);
  const before = snapshot(11, 7, [{ action_type: 'ai_analysis', ...ai }], {
    configured_conditions: [condition], conditions: [{ field: 'ip', value: ['127.0.0.1'] }],
  });
  const now = snapshot(11, 7, [], { dispatch_config: { ai_analysis: ai, noise: false } });
  assert.equal(compareRule(before, now, match, group), 'unchanged');
  assert.equal(compareRule(before, { ...now, dispatch_config: {} }, match, group), 'changed');
  assert.equal(compareRule(before, now, match, { ...group, id: 12 }), 'changed');
  delete before.configured_conditions;
  now.conditions = [{ field: 'dynamic_group', value: ['orders'] }];
  assert.equal(compareRule(before, now, match, group), 'unknown');
  const upgrade = { is_enabled: true, upgrade_interval: 10, user_groups: [3, 4] };
  const rule = snapshot(11, 7, [{ ...notice, upgrade_config: upgrade }], { user_groups: [2] });
  const historical = structuredClone(rule);
  historical.actions[0].upgrade_config.current_index = 1;
  assert.equal(compareRule(historical, rule, match, group), 'unchanged');
  assert.equal(compareRule(undefined, rule, match, group), 'unknown');
  const disabled = readSnapshot(snapshot(1, 7, [{ action_type: 'noise', is_enabled: false }]), 1);
  assert.equal(disabled.noise, undefined);
});

test('旧通知仅按建档证据兼容，策略组不覆盖分派接管和未知来源', () => {
  function source(info, modes = ['only_notice', 'by_rule'], evaluation = { status: 'matched' }) {
    return buildGovernance(detail({ dispatch_result: result, ...info }, evaluation,
      { notice: { options: { assign_mode: modes }, user_groups: [10] } })).notification;
  }
  assert.equal(source({ matched_rules: [hit(11, 7, 100, ['ai_analysis'])] }).source, 'strategy');
  assert.equal(source({ itsm_actions: { 42: [] } }).source, 'dispatch');
  assert.equal(source({ matched_rules: [hit(11, 7, 100, [])] }).source, 'unknown');
  assert.equal(source({ dispatch_result: { noise: true } }, ['only_notice']).source, 'suppressed');
  assert.equal(source({ dispatch_result: undefined }, ['only_notice']).source, 'unknown');
  assert.equal(source({}, ['by_rule'], { status: 'unmatched' }).source, 'none');
  assert.equal(source({}, ['only_notice'], { notification: { source: 'unknown' } }).source, 'unknown');
});

const granted = { view: true, teams: true, manage: true };
const row = { hit: hit(11, 7, 100, ['notice']), snapshot: snapshot(11, 7, [notice]) };
function serviceModules(api, permissions = granted) {
  return {
    'monitor-api/modules/model': api,
    'monitor-api/modules/iam': {
      checkAllowedByActionIds: async () => [
        { action_id: 'view_rule_v2', is_allowed: permissions.view },
        { action_id: 'manage_rule_v2', is_allowed: permissions.manage },
        { action_id: 'view_notify_team_v2', is_allowed: permissions.teams },
      ],
    },
    'monitor-api/modules/assign': { getAssignConditionKeys: async () => [] },
  };
}

test('按现归属查组，同组请求合并，管理权限和组权限同时成立才允许跳转', async () => {
  const calls = [];
  const api = {
    async retrieveAssignRule(id, params, options) {
      calls.push([id, params.bk_biz_id, options.needBiz]);
      return snapshot(id, 8, [notice]);
    },
    async retrieveAssignGroup(id, params, options) {
      calls.push(['group', id, params.bk_biz_id, options.needBiz]);
      return { id, bk_biz_id: 2, name: 'moved', priority: 100, edit_allowed: true, dispatch_config_version: 2 };
    },
  };
  const { createDetailService } = loader(serviceModules(api))('./services/service');
  const service = createDetailService(2, new AbortController().signal);
  assert.equal((await service.current(row, { view: false })).state, 'forbidden');
  assert.deepEqual(calls, []);
  const [one, two] = await Promise.all([
    service.current(row, granted),
    service.current({ hit: hit(12, 7, 90, ['notice']) }, { view: true, manage: false }),
  ]);
  assert.deepEqual(calls, [[11, 2, false], [12, 2, false], ['group', 8, 2, false]]);
  assert.equal(one.comparison, 'changed');
  assert.equal(one.group.id, 8);
  assert.equal(one.editable, true);
  assert.equal(two.editable, false);
});

test('403、404/410 规则不存在与其他读取失败分别处理', async () => {
  let status;
  const api = { retrieveAssignRule: async id => {
    if (status) throw { status };
    return snapshot(id, 8, [notice], { bk_biz_id: 3 });
  } };
  const service = loader(serviceModules(api))('./services/service').createDetailService(2, new AbortController().signal);
  for (const [code, state] of [[403, 'forbidden'], [410, 'not-found'], [404, 'not-found'], [0, 'unavailable']]) {
    status = code;
    assert.equal((await service.current(row, granted)).state, state);
  }
});

test('404 展示规则不存在或已删除且不再提供重试，其他读取失败保留重试', async () => {
  const local = id => require(require.resolve(id, { paths: [trace] }));
  const t = (key, values = {}) => key.replace(/\{(\w+)\}/g, (_, k) => values[k] ?? '');
  const data = detail({
    matched_rules: [hit(11, 7, 100, ['notice']), hit(12, 7, 100, ['notice'])],
    rule_snaps: { 11: snapshot(11, 7, [notice]), 12: snapshot(12, 7, [notice]) },
  });
  const model = buildGovernance(data);
  const card = model.cards.find(item => item.mode === 'dispatch');
  const load = loader({
    '../../hooks/use-governance': {
      useDetailGovernance: () => ({
        model,
        bizId: { value: 2 },
        current: new Map([[11, { state: 'not-found' }], [12, { state: 'unavailable' }]]),
        access: { view: true },
        names: { teams: new Map(), processes: new Map(), fields: new Map() },
        compare: () => undefined,
      }),
    },
    'vue-i18n': { useI18n: () => ({ t }) },
    window: { i18n: { t } },
    'bkui-vue': { Button: 'button', Loading: 'span' },
    'vue-tippy': { Tippy: { inheritAttrs: false, render() { return [this.$slots.default?.(), this.$slots.content?.()]; } } },
    '@vueuse/core': local('@vueuse/core'),
    dayjs: { default: local('dayjs') },
  });
  const { renderToString } = local('vue/server-renderer');
  const html = await renderToString(vue.createSSRApp(load('./components/governance-card/governance-card').default, { card, timezone: 'Asia/Shanghai' }));
  const rows = html.split('<div class="adg-rule"').slice(1);
  const row11 = rows.find(item => item.includes('规则 #11'));
  const row12 = rows.find(item => item.includes('规则 #12'));
  assert.ok(row11 && row12);
  assert.ok(row11.includes('当前规则不存在或已删除'));
  assert.ok(row11.includes('adg-diff-invalid'));
  assert.ok(row11.includes('icon-mind-fill adg-diff-alert-icon'));
  assert.ok(!row11.includes('重试'));
  assert.ok(row12.includes('当前配置不可用'));
  assert.ok(!row12.includes('adg-diff-invalid'));
  assert.ok(row12.includes('重试'));
});

test('切换业务后丢弃旧告警的请求，分享和无查看权不请求现配置，权限不影响历史', async () => {
  const { setImmediate: flush } = require('node:timers/promises');
  let resolveRule;
  let calls = 0;
  const api = {
    retrieveAssignRule: () => { calls++; return new Promise(resolve => { resolveRule = resolve; }); },
    retrieveAssignGroup: () => assert.fail('stale group'),
  };
  const permissions = { ...granted };
  const { useGovernance } = loader(serviceModules(api, permissions))('./hooks/use-governance');
  const a = detail({ matched_rules: [row.hit], rule_snaps: { 11: row.snapshot } });
  const props = vue.shallowReactive({ detail: a });
  const scope = vue.effectScope();
  const controller = scope.run(() => useGovernance(props, key => key, false));
  const shared = scope.run(() => useGovernance(props, key => key, true));
  await flush();
  assert.equal(shared.access.value, undefined);
  assert.equal(calls, 1);
  assert.equal(controller.current.get(11).state, 'loading');
  assert.equal(await controller.compare(row), undefined);
  assert.equal(calls, 1);
  permissions.view = false;
  props.detail = { ...a, bk_biz_id: 3 };
  await flush();
  resolveRule(row.snapshot);
  await flush();
  assert.equal(controller.current.size, 0);
  assert.equal(controller.access.value.view, false);
  assert.equal(controller.model.value.cards[0].groups[0].rows[0].rule.id, 11);
  await controller.compare(row);
  assert.equal(calls, 1);
  scope.stop();
});

test('标噪与规则分派不能查询通知明细，普通通知保留完整父任务字符串', () => {
  const { noticeTaskId } = loader({
    'monitor-api/modules/alert_v2': {}, 'monitor-api/modules/notice_group': {},
  })('@/pages/alarm-center/services/notice-detail');
  const action = { operate: 'ACTION', action_plugin_type: 'notice', action_id: '179720652000000023' };
  assert.equal(noticeTaskId(action), action.action_id);
  assert.equal(noticeTaskId({ ...action, action_id: 23 }), '23');
  assert.equal(noticeTaskId({ ...action, action_id: null }), '');
  assert.equal(noticeTaskId({ ...action, action_plugin_type: 'assign' }), '');
  assert.equal(noticeTaskId({ ...action, operate: 'DISPATCH_NOISE' }), '');
});

test('通知明细按业务与父任务查询，保留联合接收人、未知渠道和原始状态，不将空响应标为成功', async () => {
  const calls = [];
  const data = {
    'member-a,member-b': {
      weixin: { status_display: '失败', status_tips: ['原因一', '原因二'] },
      previous: { status_display: '等待回执', status_tips: '待确认' },
    },
    'member-c': { weixin: { status_display: '成功' } },
  };
  let response = data;
  const { fetchNoticeDetail } = loader({
    'monitor-api/modules/alert_v2': { subActionDetail: async (p, o) => {
      calls.push([p, o.needBiz, o.reject403]);
      return response;
    } },
    'monitor-api/modules/notice_group': { getNoticeWay: async () => [{ type: 'weixin', label: '微信' }] },
  })('@/pages/alarm-center/services/notice-detail');
  const id = '179720652000000023';
  const table = await fetchNoticeDetail(2, id);
  assert.deepEqual(calls, [[{ bk_biz_id: 2, parent_action_id: id }, false, true]]);
  assert.deepEqual(table.tableColumns, [{ prop: 'weixin', label: '微信' }, { prop: 'previous', label: 'previous' }]);
  assert.equal(table.tableData[0].target, 'member-a,member-b');
  assert.deepEqual(table.tableData[0].channels.weixin, { label: '失败', tip: '原因一, 原因二' });
  assert.deepEqual(table.tableData[0].channels.previous, { label: '等待回执', tip: '待确认' });
  assert.equal(table.tableData[1].channels.weixin.label, '成功');
  response = {};
  const empty = await fetchNoticeDetail(2, id);
  assert.deepEqual(empty.tableData, []);
  assert.deepEqual(empty.tableColumns, []);
});

test('通知渠道与接收人或行键同名时仍保留各自的状态，渠道字典失败不丢失明细', async () => {
  const { fetchNoticeDetail } = loader({
    'monitor-api/modules/alert_v2': { subActionDetail: async () => ({
      'member-a': { target: { status_display: '等待中' }, _id: { status_display: '失败' } },
    }) },
    'monitor-api/modules/notice_group': { getNoticeWay: async () => { throw new Error('unavailable'); } },
  })('@/pages/alarm-center/services/notice-detail');
  const { tableColumns, tableData } = await fetchNoticeDetail(2, '12');
  assert.deepEqual(tableColumns, [{ prop: 'target', label: 'target' }, { prop: '_id', label: '_id' }]);
  assert.equal(tableData[0].target, 'member-a');
  assert.equal(tableData[0].channels.target.label, '等待中');
  assert.equal(tableData[0].channels._id.label, '失败');
});

test('快照缺字段、残缺条件和旧裁决不被解释成配置变更或未命中', () => {
  const match = hit(11, 7, 100, ['notice']);
  const group = { id: 7, name: 'group 7', priority: 100 };
  const current = snapshot(11, 7, [notice], { alert_severity: 2 });
  const partial = { ...current, conditions: [{ field: 'dynamic_group' }, null], alert_severity: undefined };
  assert.deepEqual(readSnapshot(partial, 11).conditions, []);
  assert.equal(compareRule(partial, current, match, group), 'unknown');
  assert.equal(compareRule({ ...current, additional_tags: undefined }, current, match, group), 'unknown');
  const old = buildGovernance({ extra_info: { matched_rule_info: {
    matched_rules: [match], rule_snaps: { 11: partial }, dispatch_result: result,
  } } });
  assert.equal(old.status, 'unknown');
  assert.equal(old.showAnalysis, true);
  assert.equal(old.incomplete, true);
  assert.equal(old.cards[0].inactiveCount, undefined);
  assert.equal(old.visibleCards[0].groups[0].matchedAt, undefined);
});

function viewModules() {
  const local = id => require(require.resolve(id, { paths: [trace] }));
  const dayjs = local('dayjs');
  dayjs.extend(local('dayjs/plugin/utc'));
  dayjs.extend(local('dayjs/plugin/timezone'));
  const t = (key, values = {}) => key.replace(/\{(\w+)\}/g, (_, k) => values[k] ?? '');
  const ui = loader({
    ...serviceModules({}, { teams: false, manage: false, view: false }),
    'vue-i18n': { useI18n: () => ({ t }) },
    window: { i18n: { t } },
    dayjs: { default: dayjs },
    '@vueuse/core': local('@vueuse/core'),
    'bkui-vue': { Button: 'button' },
    // 组件单测只读取插槽内容，真实悬停行为由浏览器验收。
    'vue-tippy': { Tippy: { inheritAttrs: false, render() { return [this.$slots.default(), this.$slots.content()]; } } },
    '@/store/modules/alarm-center': { useAlarmCenterStore: () => ({ timezone: 'Asia/Shanghai' }) },
    '../store/governance': { useGovernanceStore: () => assert.fail('详情不应初始化编辑器') },
  });
  const { renderToString } = local('vue/server-renderer');
  return async data => {
    const app = vue.createSSRApp(ui('./governance').default, { detail: data });
    app.directive('tippy', {});
    return renderToString(app);
  };
}

test('治理视图展示全部匹配组、独立组时间、方向、压制原因和合并后的 AI 结果', async () => {
  const render = viewModules();
  const info = {
    matched_rules: [
      hit(11, 7, 100, ['ai_analysis'], { matched_at: 1797206400 }),
      hit(12, 7, 100, ['noise'], { matched_at: 1797206400, noise_scopes: ['dispatch'] }),
      hit(9, 8, 90, [], { matched_at: 1797206401, suppressed_actions: { notice: 'noise_won' } }),
      hit(10, 9, 80, [], { suppressed_actions: { ai_analysis: 'higher_priority_same_type' } }),
    ],
    rule_snaps: {
      9: snapshot(9, 8, [notice], { user_groups: [10] }),
      10: snapshot(10, 9, [{ action_type: 'ai_analysis', alert_chat_ids: ['inactive-chat'] }]),
      11: snapshot(11, 7, [{ action_type: 'ai_analysis', ...ai }]),
      12: snapshot(12, 7, [{ action_type: 'noise', noise_scopes: ['dispatch'], remark: 'drill' }]),
    },
    dispatch_result: { ai_analysis: ai, noise: true, noise_scopes: ['dispatch'] },
  };
  const html = await render(detail(info, {
    status: 'matched', evaluated_at: 1797206402, notification: { source: 'suppressed', user_groups: [], follow_groups: [] },
  }));
  const text = html.replace(/<[^>]+>/g, '');
  for (const value of ['已命中', '告警分派已拦截', '普通通知已被降噪拦截', '另有：1 未生效规则组',
    'group 7', 'group 8', 'group 9', 'chat-i', 'chat-shared', '不执行告警分派', 'drill', 'tags.team',
    '08:00:00 UTC+08:00', '08:00:01 UTC+08:00', '08:00:02 UTC+08:00']) {
    assert.ok(text.includes(value), value);
  }
  assert.match(html, /<span class="adg-count">1<\/span>/);
  assert.doesNotMatch(html, /inactive-chat|不执行 AI 分析|已送达/);
  const incomplete = await render(detail({ ...info, history_complete: false }));
  assert.match(incomplete, /部分规则历史不可用/);
  assert.doesNotMatch(incomplete, /另有：/);
});

test('未命中及纯 AI 时，通知文案区分空配置、缺失、明确无来源、仅关注与策略组', async () => {
  const render = viewModules();
  for (const [notification, label] of [
    [undefined, '当时通知配置不可用'],
    [{ source: 'none', user_groups: [], follow_groups: [] }, '未选中普通通知来源'],
    [{ source: 'strategy', user_groups: [] }, '策略未配置可用通知组'],
    [{ source: 'strategy', user_groups: [20] }, '按告警策略配置的通知组'],
    [{ source: 'dispatch', user_groups: [], follow_groups: [] }, '分派已接管，未选中普通通知组'],
    [{ source: 'dispatch', user_groups: [], follow_groups: [4] }, '分派关注组'],
  ]) {
    const html = await render(detail({}, { status: 'unmatched', notification }));
    assert.ok(html.includes(label), label);
    assert.match(html, /未命中/);
    assert.doesNotMatch(html, /adg-header|已命中/);
  }
  const onlyAI = await render(detail({ dispatch_result: { ...result, ai_analysis: ai } },
    { status: 'matched', notification: { source: 'strategy', user_groups: [22] } }));
  assert.match(onlyAI, /按告警策略配置的通知组/);
  assert.match(onlyAI, /chat-shared/);
});

test('历史快照保留负责人和关注角色，读取原角色不向整组保存接口写回', async () => {
  const render = viewModules();
  const main = snapshot(41, 7, [notice], { user_groups: [201] });
  const follower = snapshot(42, 7, [notice], { user_type: 'follower', user_groups: [202] });
  const html = await render(detail({ rule_snaps: { 41: main, 42: follower } }, { status: 'unknown' }));
  assert.match(html, /负责人告警组/);
  assert.match(html, /关注组/);
  const { writeRule } = load('@/pages/alarm-governance/transform');
  const saved = writeRule(readSnapshot(follower, 42));
  assert.equal(Object.hasOwn(saved, 'user_type'), false);
  assert.equal(Object.hasOwn(saved, 'userType'), false);
});

test('缺少命中行仍可展示最终属性，不根据旧 AI 标记单独造出分派卡', async () => {
  const render = viewModules();
  const attributes = { history_complete: false, severity: 2, additional_tags: [{ key: 'area', value: 'demo' }] };
  const html = await render(detail(attributes));
  assert.match(html, /部分规则历史不可用/);
  assert.match(html, /最终级别/);
  assert.match(html, /致命/);
  assert.match(html, /area:demo/);
  assert.doesNotMatch(html, /未生效规则组/);
  const legacy = buildGovernance(detail({ dispatch_result: result, additional_tags: [{ key: 'is_ai_analyze', value: 'true' }] }));
  assert.equal(legacy.analysis, 'legacy');
  assert.equal(legacy.visibleCards.length, 0);
});

test('规则差异按字段返回匹配时与当前值，并标记变更项', () => {
  const group = { id: 7, name: 'group 7 current', priority: 120 };
  const match = hit(11, 7, 100, ['notice'], { group_name: 'group 7 original' });
  const before = snapshot(11, 7, [
    {
      action_type: 'notice',
      is_enabled: true,
      upgrade_config: { is_enabled: true, upgrade_interval: 10, user_groups: [10] },
    },
    { action_type: 'itsm', is_enabled: true, action_id: 42 },
  ], {
    user_groups: [10, 11],
    alert_severity: 1,
    additional_tags: [{ key: 'area', value: 'orders' }],
    conditions: [condition],
  });
  const after = snapshot(11, 7, [
    {
      action_type: 'notice',
      is_enabled: true,
      upgrade_config: { is_enabled: true, upgrade_interval: 10, user_groups: [10] },
    },
    { action_type: 'itsm', is_enabled: true, action_id: 43 },
  ], {
    user_groups: [10],
    alert_severity: 1,
    additional_tags: [{ key: 'area', value: 'orders' }],
    conditions: [condition],
  });
  const diff = diffRule(before, readRule(after), match, group);
  assert.equal(diff.groupName.changed, true);
  assert.equal(diff.groupName.before, 'group 7 original');
  assert.equal(diff.groupName.after, 'group 7 current');
  assert.equal(diff.priority.changed, true);
  assert.equal(diff.priority.before, 100);
  assert.equal(diff.priority.after, 120);
  assert.equal(diff.enabled.changed, false);
  assert.equal(diff.conditions.changed, false);
  assert.equal(diff.modes.changed, false);
  assert.deepEqual(diff.modes.before, ['dispatch']);
  assert.equal(diff.dispatch.teams.changed, true);
  assert.deepEqual(diff.dispatch.teams.before, [10, 11]);
  assert.deepEqual(diff.dispatch.teams.after, [10]);
  assert.equal(diff.dispatch.process.changed, true);
  assert.equal(diff.dispatch.process.before.id, 42);
  assert.equal(diff.dispatch.process.after.id, 43);
  assert.equal(diff.dispatch.tags.changed, false);
  assert.equal(diff.dispatch.upgrade.changed, false);
  assert.equal(diff.dispatch.severity.changed, false);
});

test('规则差异与配置比较保持动态分组展开、通知角色和旧标噪快照可比性一致', () => {
  const group = { id: 7, name: 'group 7', priority: 100 };
  const match = hit(11, 7, 100, ['notice'], { group_name: 'group 7' });
  const main = snapshot(11, 7, [notice], { user_groups: [10], user_type: 'main' });
  const follower = snapshot(11, 7, [notice], { user_groups: [10], user_type: 'follower' });
  assert.equal(compareRule(main, follower, match, group), 'changed');
  const roleDiff = diffRule(main, readRule(follower), match, group);
  assert.equal(roleDiff.dispatch.userType.changed, true);
  assert.equal(roleDiff.dispatch.userType.before, 'main');
  assert.equal(roleDiff.dispatch.userType.after, 'follower');
  assert.equal(roleDiff.dispatch.teams.changed, false);

  const before = snapshot(11, 7, [notice], { user_groups: [10], conditions: [condition] });
  const after = snapshot(11, 7, [notice], {
    user_groups: [11],
    conditions: [condition, { field: 'dynamic_group', method: 'eq', condition: '', value: ['orders'] }],
  });
  assert.equal(compareRule(before, after, match, group), 'changed');
  const groupDiff = diffRule(before, readRule(after), match, group);
  assert.equal(groupDiff.conditions.changed, false);
  assert.equal(groupDiff.dispatch.teams.changed, true);
  const configured = snapshot(11, 7, [notice], {
    user_groups: [10],
    conditions: [condition],
    configured_conditions: [condition],
  });
  const configuredAfter = snapshot(11, 7, [notice], {
    user_groups: [10],
    conditions: [condition, { field: 'dynamic_group', method: 'eq', condition: '', value: ['orders'] }],
  });
  assert.equal(diffRule(configured, readRule(configuredAfter), match, group).conditions.changed, true);

  const noiseGroup = { id: 7, name: 'group 7', priority: 120 };
  const noiseMatch = hit(11, 7, 100, ['noise'], { group_name: 'group 7' });
  const oldNoise = snapshot(11, 7, [{ action_type: 'noise', remark: 'old remark' }]);
  const newNoise = snapshot(11, 7, [], {
    dispatch_config: { noise: true, noise_scopes: ['dispatch'], noise_remark: 'new remark' },
  });
  assert.equal(compareRule(oldNoise, newNoise, noiseMatch, noiseGroup), 'changed');
  const noiseDiff = diffRule(oldNoise, readRule(newNoise), noiseMatch, noiseGroup);
  assert.equal(noiseDiff.priority.changed, true);
  assert.equal(noiseDiff.noise.scopes.changed, false);
  assert.equal(noiseDiff.noise.remark.changed, false);
});

test('规则差异覆盖启停状态、AI 通知群与降噪配置', () => {
  const group = { id: 7, name: 'group 7', priority: 100 };
  const match = hit(11, 7, 100, ['ai_analysis']);
  const beforeAI = snapshot(11, 7, [
    { action_type: 'ai_analysis', alert_chat_ids: ['chat-a'], incident_chat_ids: ['chat-b'] },
  ], { is_enabled: true });
  const afterAI = snapshot(11, 7, [], {
    is_enabled: false,
    dispatch_config: {
      ai_analysis: { alert_chat_ids: ['chat-a', 'chat-c'], incident_chat_ids: ['chat-b'] },
      noise: false,
    },
  });
  const aiDiff = diffRule(beforeAI, readRule(afterAI), match, group);
  assert.equal(aiDiff.enabled.changed, true);
  assert.equal(aiDiff.enabled.before, true);
  assert.equal(aiDiff.enabled.after, false);
  assert.equal(aiDiff.ai.active, true);
  assert.equal(aiDiff.ai.alertChatIds.changed, true);
  assert.deepEqual(aiDiff.ai.alertChatIds.before, ['chat-a']);
  assert.deepEqual(aiDiff.ai.alertChatIds.after, ['chat-a', 'chat-c']);
  assert.equal(aiDiff.ai.incidentChatIds.changed, false);

  const beforeNoise = snapshot(11, 7, [
    { action_type: 'noise', noise_scopes: ['dispatch'], remark: 'old note' },
  ]);
  const afterNoise = snapshot(11, 7, [], {
    dispatch_config: { noise: true, noise_scopes: ['dispatch', 'ai'], noise_remark: 'old note' },
  });
  const noiseDiff = diffRule(beforeNoise, readRule(afterNoise), hit(11, 7, 100, ['noise']), group);
  assert.equal(noiseDiff.noise.active, true);
  assert.equal(noiseDiff.noise.scopes.changed, true);
  assert.deepEqual(noiseDiff.noise.scopes.before, ['dispatch']);
  assert.deepEqual(noiseDiff.noise.scopes.after, ['dispatch', 'ai']);
  assert.equal(noiseDiff.noise.remark.changed, false);
});

test('卡片右列标题为匹配规则快照，不再展示旧的对比当前配置入口', async () => {
  const render = viewModules();
  const html = await render(detail({
    matched_rules: [hit(11, 7, 100, ['notice'])],
    rule_snaps: { 11: snapshot(11, 7, [notice]) },
  }));
  assert.match(html, /匹配规则快照/);
  assert.doesNotMatch(html, /对比当前配置|收起配置|当时规则组/);
});

function diffModules() {
  const local = id => require(require.resolve(id, { paths: [trace] }));
  const dayjs = local('dayjs');
  dayjs.extend(local('dayjs/plugin/utc'));
  dayjs.extend(local('dayjs/plugin/timezone'));
  const t = (key, values = {}) => key.replace(/\{(\w+)\}/g, (_, k) => values[k] ?? '');
  const Dialog = vue.defineComponent({
    inheritAttrs: false,
    props: { isShow: Boolean, title: String },
    setup(props, { slots }) {
      return () => vue.h('div', { class: 'mock-dialog' }, [
        vue.h('h3', props.title),
        slots.default?.(),
        slots.footer?.(),
      ]);
    },
  });
  const load = loader({
    '../../hooks/use-governance': {
      useDetailGovernance: () => ({
        names: {
          teams: new Map([[10, '采集负责人'], [11, '安全运营组']]),
          processes: new Map([[42, '数据库异常跟进流程']]),
          fields: new Map([['tags.team', '监控对象']]),
        },
      }),
    },
    'vue-i18n': { useI18n: () => ({ t }) },
    window: { i18n: { t } },
    dayjs: { default: dayjs },
    '@vueuse/core': local('@vueuse/core'),
    'bkui-vue': { Button: 'button', Dialog },
  });
  const { renderToString } = local('vue/server-renderer');
  return async props => {
    const app = vue.createSSRApp(load('./components/rule-diff/rule-diff').default, props);
    return renderToString(app);
  };
}

test('差异弹窗按三列表格展示字段、配置与变更高亮', async () => {
  const group = { id: 7, name: 'group 7', priority: 120 };
  const match = hit(11, 7, 100, ['notice']);
  const before = snapshot(11, 7, [
    {
      action_type: 'notice',
      is_enabled: true,
      upgrade_config: { is_enabled: true, upgrade_interval: 10, user_groups: [10] },
    },
    { action_type: 'itsm', is_enabled: true, action_id: 42 },
  ], { user_groups: [10, 11], alert_severity: 1, conditions: [condition] });
  const after = snapshot(11, 7, [
    {
      action_type: 'notice',
      is_enabled: true,
      upgrade_config: { is_enabled: true, upgrade_interval: 10, user_groups: [10] },
    },
    { action_type: 'itsm', is_enabled: true, action_id: 42 },
  ], { user_groups: [10], alert_severity: 1, conditions: [condition] });
  const html = await diffModules()({
    row: { hit: match, snapshot: before },
    rule: readRule(after),
    group,
    mode: 'dispatch',
  });
  for (const value of ['查看差异', '字段', '匹配时配置', '当前配置', '规则组名称', '规则组优先级', '规则启停状态',
    '匹配条件', '处理方式', '处理配置', '告警组', '流程套餐', '追加标签', '通知升级', '等级调整', '关闭',
    '100', '120', '采集负责人', '安全运营组', '数据库异常跟进流程', '致命']) {
    assert.ok(html.includes(value), value);
  }
  assert.ok(!html.includes('告警组角色'));
  assert.match(html, /adg-diff-field-name is-changed[^>]*>规则组优先级/);
  assert.match(html, /adg-diff-field-name is-changed[^>]*>告警组/);
  assert.doesNotMatch(html, /adg-diff-field-name is-changed[^>]*>流程套餐/);
});

test('差异弹窗在告警组角色变化时高亮角色行并移除弱提示', async () => {
  const group = { id: 7, name: 'group 7', priority: 100 };
  const match = hit(11, 7, 100, ['notice'], { group_name: 'group 7' });
  const before = snapshot(11, 7, [notice], { user_groups: [10], user_type: 'main' });
  const after = snapshot(11, 7, [notice], { user_groups: [10], user_type: 'follower' });
  const html = await diffModules()({
    row: { hit: match, snapshot: before },
    rule: readRule(after),
    group,
    mode: 'dispatch',
  });
  for (const value of ['告警组角色', '负责人告警组', '关注组', '告警组', '采集负责人']) {
    assert.ok(html.includes(value), value);
  }
  assert.match(html, /adg-diff-field-name is-changed[^>]*>告警组角色/);
  assert.ok(!html.includes('当前处理方式配置未变更，规则其他配置有变化'));
});

test('差异弹窗按入口处理方式过滤配置行，当前处理方式无变化时展示弱提示', async () => {
  const group = { id: 7, name: 'group 7', priority: 100 };
  const match = hit(11, 7, 100, ['notice', 'ai_analysis']);
  const ai = { alert_chat_ids: ['chat-a'], incident_chat_ids: ['chat-i'] };
  const noticeAction = {
    action_type: 'notice',
    is_enabled: true,
    upgrade_config: { is_enabled: true, upgrade_interval: 10, user_groups: [10] },
  };
  const itsmAction = { action_type: 'itsm', is_enabled: true, action_id: 42 };
  const before = snapshot(11, 7, [
    { action_type: 'ai_analysis', ...ai },
    noticeAction,
    itsmAction,
  ], { user_groups: [10, 11], alert_severity: 1, conditions: [condition] });
  const after = snapshot(11, 7, [noticeAction, itsmAction], {
    user_groups: [10],
    alert_severity: 1,
    conditions: [condition],
    dispatch_config: { ai_analysis: ai, noise: false },
  });
  const render = diffModules();
  const rule = readRule(after);
  const dispatchHtml = await render({ row: { hit: match, snapshot: before }, rule, group, mode: 'dispatch' });
  assert.match(dispatchHtml, /adg-diff-field-name is-changed[^>]*>告警组/);
  assert.ok(dispatchHtml.includes('告警分派'));
  assert.ok(!dispatchHtml.includes('AI 分析'));
  assert.ok(!dispatchHtml.includes('告警分析通知给'));

  const aiHtml = await render({ row: { hit: match, snapshot: before }, rule, group, mode: 'ai' });
  assert.ok(aiHtml.includes('告警分析通知给'));
  assert.ok(aiHtml.includes('故障分析通知给'));
  assert.ok(aiHtml.includes('AI 分析'));
  assert.ok(!aiHtml.includes('告警组'));
  assert.ok(!aiHtml.includes('流程套餐'));
  assert.ok(!aiHtml.includes('追加标签'));
  assert.ok(!aiHtml.includes('通知升级'));
  assert.ok(!aiHtml.includes('等级调整'));
  assert.ok(aiHtml.includes('当前处理方式配置未变更，规则其他配置有变化'));
  assert.doesNotMatch(aiHtml, /is-changed/);

  const noiseBefore = snapshot(11, 7, [
    { action_type: 'noise', noise_scopes: ['dispatch'], remark: 'old note' },
  ]);
  const noiseAfter = snapshot(11, 7, [], {
    dispatch_config: { noise: true, noise_scopes: ['dispatch', 'ai'], noise_remark: 'old note' },
  });
  const noiseHtml = await render({
    row: { hit: hit(11, 7, 100, ['noise']), snapshot: noiseBefore },
    rule: readRule(noiseAfter),
    group,
    mode: 'noise',
  });
  assert.ok(noiseHtml.includes('降噪范围'));
  assert.ok(noiseHtml.includes('备注'));
  assert.ok(noiseHtml.includes('标记为噪声'));
  assert.ok(!noiseHtml.includes('告警组'));
  assert.ok(!noiseHtml.includes('告警分析通知给'));
  assert.match(noiseHtml, /adg-diff-field-name is-changed[^>]*>降噪范围/);
});

test('governanceUrl 按独立入口与微前端宿主生成列表页和编辑页地址', () => {
  const prevLocation = globalThis.location;
  try {
    const { governanceUrl } = loader({ dayjs: { default: () => ({}) } })('./utils/presentation');
    globalThis.location = { origin: 'http://127.0.0.1:7002', pathname: '/', hash: '#/alarm-center' };
    assert.equal(governanceUrl(11), 'http://127.0.0.1:7002/?bizId=11#/alarm-governance');
    assert.equal(governanceUrl(11, '?groupId=497'), 'http://127.0.0.1:7002/?bizId=11#/alarm-governance?groupId=497');
    assert.equal(governanceUrl(11, '/edit/497'), 'http://127.0.0.1:7002/?bizId=11#/alarm-governance/edit/497');

    globalThis.location = { origin: 'http://127.0.0.1:7001', pathname: '/', hash: '#/trace/alarm-center' };
    assert.equal(governanceUrl(11, '?groupId=497'), 'http://127.0.0.1:7001/?bizId=11#/trace/alarm-governance?groupId=497');
    assert.equal(governanceUrl(11, '/edit/497'), 'http://127.0.0.1:7001/?bizId=11#/trace/alarm-governance/edit/497');
  } finally {
    if (prevLocation === undefined) delete globalThis.location;
    else globalThis.location = prevLocation;
  }
});

function configModules(access = { view: true }) {
  const local = id => require(require.resolve(id, { paths: [trace] }));
  const dayjs = local('dayjs');
  dayjs.extend(local('dayjs/plugin/utc'));
  dayjs.extend(local('dayjs/plugin/timezone'));
  const t = (key, values = {}) => key.replace(/\{(\w+)\}/g, (_, k) => values[k] ?? '');
  const names = {
    teams: new Map([[10, '采集负责人']]),
    processes: new Map([[42, '数据库异常跟进流程']]),
    fields: new Map(),
  };
  const load = loader({
    '../../hooks/use-governance': { useDetailGovernance: () => ({ access, names }) },
    'vue-i18n': { useI18n: () => ({ t }) },
    window: { i18n: { t } },
    dayjs: { default: dayjs },
    '@vueuse/core': local('@vueuse/core'),
    'bkui-vue': { Button: 'button' },
  });
  const { renderToString } = local('vue/server-renderer');
  return {
    load,
    t,
    render: (name, props) => {
      const app = vue.createSSRApp(load(name).default, props);
      // 悬浮内容写入 data-tip，便于断言提示文案。
      app.directive('tippy', { getSSRProps: ({ value }) => ({ 'data-tip': value.content }) });
      return renderToString(app);
    },
  };
}

const firstRow = (info, mode) => {
  const model = buildGovernance({ extra_info: { matched_rule_info: { history_complete: true, ...info } } });
  return model.cards.find(card => card.mode === mode).groups[0].rows[0];
};

test('配置项生效情况只在有明确证据时置灰，属性缺少裁决时标为未知', () => {
  const { load, t } = configModules();
  const { fieldState } = load('./utils/presentation');
  const row = {
    attributes: true,
    hit: { attributes_selected: false },
    reasons: [{ action: 'itsm', reason: 'noise_won' }, { action: 'dispatch', reason: 'custom reason' }],
  };
  assert.deepEqual(fieldState(row, 'itsm', t), { kind: 'muted', message: '更高优先级的噪声已拦截该方向' });
  assert.deepEqual(fieldState(row, 'dispatch', t), { kind: 'muted', message: 'custom reason' });
  assert.equal(fieldState(row, 'notice', t), undefined);
  assert.deepEqual(fieldState(row, 'attributes', t), { kind: 'muted', message: '未入选' });
  assert.equal(fieldState({ ...row, hit: { attributes_selected: true } }, 'attributes', t), undefined);
  assert.deepEqual(fieldState({ ...row, hit: {} }, 'attributes', t), { kind: 'unknown' });
  assert.equal(fieldState({ ...row, attributes: false }, 'attributes', t), undefined);
});

test('规则展开区只展示当前处理方式的配置，未生效项置灰并标注原因', async () => {
  const { render } = configModules();
  const info = {
    matched_rules: [
      hit(11, 7, 100, ['notice', 'ai_analysis'], {
        attributes_selected: false,
        suppressed_actions: { itsm: 'noise_won' },
      }),
    ],
    rule_snaps: {
      11: snapshot(11, 7, [
        { action_type: 'notice', is_enabled: true },
        { action_type: 'itsm', is_enabled: true, action_id: 42 },
        { action_type: 'ai_analysis', ...ai },
      ], { user_groups: [10], alert_severity: 1, additional_tags: [{ key: 'area', value: 'demo' }] }),
    },
    dispatch_result: { ai_analysis: ai, noise: false, noise_scopes: [] },
  };
  const dispatch = await render('./components/rule-mode-config/rule-mode-config', { row: firstRow(info, 'dispatch'), mode: 'dispatch' });
  for (const value of ['负责人告警组', '采集负责人', '流程套餐', '数据库异常跟进流程', '追加标签', 'area:demo', '致命']) {
    assert.ok(dispatch.includes(value), value);
  }
  assert.ok(!dispatch.includes('chat-a'));
  // 流程套餐被压制、级别和标签未入选，通知组正常展示。
  assert.equal(dispatch.match(/adg-field-state muted/g).length, 2);
  // 原因只放在悬浮提示中，正文不再直接展示。
  assert.match(dispatch, /data-tip="未生效 · 更高优先级的噪声已拦截该方向"/);
  assert.match(dispatch, /data-tip="未生效 · 未入选"/);
  assert.doesNotMatch(dispatch.replace(/data-tip="[^"]*"/g, ''), /未生效/);

  const aiHtml = await render('./components/rule-mode-config/rule-mode-config', { row: firstRow(info, 'ai'), mode: 'ai' });
  assert.ok(aiHtml.includes('chat-a') && aiHtml.includes('chat-i'));
  assert.ok(!aiHtml.includes('采集负责人') && !aiHtml.includes('流程套餐') && !aiHtml.includes('致命'));
  assert.ok(!aiHtml.includes('adg-field-state'));
});

test('属性是否入选缺少裁决时标为未知而不置灰，缺少快照时提示配置不可用', async () => {
  const { render } = configModules();
  const info = {
    matched_rules: [hit(11, 7, 100, ['notice'])],
    rule_snaps: { 11: snapshot(11, 7, [notice], { user_groups: [10], alert_severity: 2 }) },
  };
  const html = await render('./components/rule-mode-config/rule-mode-config', { row: firstRow(info, 'dispatch'), mode: 'dispatch' });
  assert.match(html, /adg-field-state unknown/);
  assert.match(html, /data-tip="是否入选未知"/);
  assert.doesNotMatch(html, /adg-field-state muted/);

  const missing = await render('./components/rule-mode-config/rule-mode-config', { row: { ...firstRow(info, 'dispatch'), rule: undefined }, mode: 'dispatch' });
  assert.ok(missing.includes('当时配置不可用'));
});

test('组名点击统一跳转治理页，无查看权限或组 ID 无效时降级为纯文本', async () => {
  const group = { id: 7, name: 'group 7', priority: 100, state: 'active', rows: [{}, {}] };
  const withView = await configModules({ view: true }).render('./components/group-link/group-link', { group });
  // 多规则组同样可跳转，且名称与打开图标共用一个可点击的父节点。
  assert.match(withView, /<span class="adg-group-link" title="跳转至告警治理查看"><span class="adg-group-name">group 7<\/span><img class="adg-open"/);
  assert.doesNotMatch(withView, /aria-expanded|<button/);
  for (const access of [{ view: false }, null]) {
    const html = await configModules(access).render('./components/group-link/group-link', { group });
    assert.match(html, /<span class="adg-group-name">group 7<\/span>/);
    assert.doesNotMatch(html, /adg-open|<button/);
  }
  const invalid = await configModules({ view: true }).render('./components/group-link/group-link', { group: { ...group, id: 0 } });
  assert.doesNotMatch(invalid, /adg-open|<button/);
});

test('单条命中规则与多条命中使用同一规则行样式，配置默认收起', async () => {
  const render = viewModules();
  const html = await render(detail({
    matched_rules: [hit(11, 7, 100, ['notice'])],
    rule_snaps: { 11: snapshot(11, 7, [notice]) },
  }));
  assert.match(html, /adg-rule-head/);
  assert.match(html.replace(/<[^>]+>/g, ''), /group 7 · 规则 #11/);
  assert.match(html, /aria-expanded="false"/);
  assert.match(html, /tags\.team/);
  assert.doesNotMatch(html, /adg-mode-config/);
});
