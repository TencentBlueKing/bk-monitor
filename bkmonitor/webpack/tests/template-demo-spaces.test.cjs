const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const ts = require('typescript');
const { compileTemplate, parseComponent } = require('vue/compiler-sfc');

const sourceRoot = path.join(__dirname, '../src');
const templateRoot = 'monitor-pc/pages/query-template';
const row = (id, name, isDemo = false) => ({ bk_biz_id: id, space_name: name, is_demo: isDemo });
const tick = () => new Promise(resolve => setImmediate(resolve));
const h = (type, props, ...children) => ({ type, props, children: children.flat(Infinity) });
function find(node, predicate) {
  if (node && predicate(node)) return node;
  return node?.children?.map(child => find(child, predicate)).find(Boolean);
}

function fixture({ paged = true, known = [], listSpaces, scope = [17, 81] }) {
  const calls = [], opened = [];
  const location = new URL('https://example.test/monitor/?space_uid=default__denied#/no-business');
  const window = { space_list_page_supported: paged, space_list: known, open: url => opened.push(url) };
  const deps = {
    'vue-property-decorator': require('vue-property-decorator'),
    'vue-tsx-support': require('vue-tsx-support'),
    'monitor-api/modules/commons': {
      fetchBusinessInfo: async () => ({}),
      listSpaces: async params => {
        calls.push(params);
        return listSpaces(params);
      },
    },
    'monitor-common/utils': { getUrlParam: () => '' },
    '../constants': { TemplateDetailTabEnum: { CONFIG: 'config', CONSUME: 'consume' } },
    '../../constants': { TABLE_DEFAULT_DISPLAY_FIELDS: [], TABLE_FIXED_DISPLAY_FIELDS: [] },
    '../service': {
      fetchQueryTemplateDetail: async () => ({ bk_biz_id: 81, space_scope: scope, alias: '' }),
      fetchQueryTemplateRelation: async () => ({ total: 0 }),
    },
  };
  function load(file) {
    let source = fs.readFileSync(path.join(sourceRoot, file), 'utf8');
    const sfc = file.endsWith('.vue') && parseComponent(source);
    if (sfc) source = sfc.script.content;
    const js = ts.transpileModule(source, {
      fileName: sfc ? 'component.ts' : file,
      compilerOptions: {
        module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, useDefineForClassFields: false,
        experimentalDecorators: true, jsx: ts.JsxEmit.React, jsxFactory: 'h',
      },
    }).outputText;
    const exports = {};
    const dependency = id => id.endsWith('/service/space-names')
      ? load(templateRoot + '/service/space-names.ts')
      : deps[id] ?? {};
    new Function('exports', 'require', 'h', 'window', 'location', js)(exports, dependency, h, window, location);
    if (sfc) {
      const { code } = compileTemplate({ source: sfc.template.content, transformAssetUrls: false, isProd: true });
      Object.assign(exports.default.options, new Function(code + '\nreturn { render, staticRenderFns }')());
    }
    return exports;
  }
  deps['./space-directory'] = deps['monitor-common/utils/space-directory'] = load('monitor-common/utils/space-directory.ts');
  deps['monitor-common/utils/space-selection'] = load('monitor-common/utils/space-selection.ts');
  function mount(Component, propsData = {}) {
    const rows = known.map(space => ({ ...space, id: space.bk_biz_id, name: space.space_name }));
    return new Component({ propsData, beforeCreate() {
      this.$t = this.$tc = text => text;
      this.$store = { getters: { bizId: 2, bizList: rows, bizIdMap: new Map(rows.map(space => [space.id, space])) } };
    } });
  }
  return { calls, deps, load, mount, opened, window };
}

async function openTemplate(f) {
  const Config = f.load(templateRoot + '/detail/components/config-panel.tsx').default;
  f.deps['./components/config-panel'] = { default: Config };
  const Detail = f.load(templateRoot + '/detail/template-detail.tsx').default;
  const detail = f.mount(Detail, { templateId: 'template', sliderShow: true });
  await detail.getTemplateDetail();
  await tick();
  const panel = f.mount(Config, find(detail.$options.render.call(detail), node => node.type === Config).props);
  return { detail, panel };
}

test('template detail resolves the saved scope in order and labels both owner links', async () => {
  const f = fixture({ listSpaces: () => ({ items: [row(81, 'Eighty-one'), row(17, 'Seventeen')], next_cursor: null }) });
  const { detail, panel } = await openTemplate(f);
  const scope = find(panel.$options.render.call(panel), node => node.children?.[0]?.children?.[0] === '生效范围:');
  assert.equal(scope.children[1].children[0], 'Seventeen,Eighty-one');
  for (const tip of [detail.getDeleteTip(), detail.getEditTip()]) {
    const link = find(tip, node => node.type === 'a');
    assert.equal(link.children[0], 'Eighty-one');
    assert.equal(new URL(link.props.href).searchParams.get('bizId'), '81');
  }
  assert.equal(f.calls.length, 1);
  assert.deepEqual(f.calls[0].bk_biz_ids.split(',').sort(), ['17', '81']);
});

test('template list batches owner IDs, retaining an identifiable link for a missing record', async () => {
  const f = fixture({ listSpaces: () => ({ items: [row(17, 'Seventeen')], next_cursor: null, partial: true }) });
  const tableData = [{ bk_biz_id: 0 }, { bk_biz_id: 17 }, { bk_biz_id: 17 }, { bk_biz_id: 81 }];
  const table = f.mount(f.load(templateRoot + '/components/query-template-table/query-template-table.tsx').default, { tableData });
  await tick();
  for (const method of ['getEditTip', 'getDeleteTip']) {
    for (const [id, name] of [[17, 'Seventeen'], [81, '81']]) {
      const link = find(table[method]({ bk_biz_id: id }), node => node.type === 'a');
      assert.equal(String(link.children[0]), name);
      assert.equal(new URL(link.props.href).searchParams.get('bizId'), String(id));
    }
  }
  assert.deepEqual(f.calls.map(call => call.bk_biz_ids), ['17,81']);
});

test('template list ignores a late response from a previous page', async () => {
  let finishFirstPage;
  const f = fixture({ listSpaces: ({ bk_biz_ids }) => bk_biz_ids === '17'
    ? new Promise(resolve => { finishFirstPage = resolve; })
    : { items: [row(81, 'Second page')], next_cursor: null } });
  const Table = f.load(templateRoot + '/components/query-template-table/query-template-table.tsx').default;
  const table = f.mount(Table, { tableData: [{ bk_biz_id: 17 }] });
  await tick();
  table.tableData = [{ bk_biz_id: 81 }];
  await tick();
  finishFirstPage({ items: [row(17, 'Stale')], next_cursor: null });
  await tick();
  const link = find(table.getEditTip(table.tableData[0]), node => node.type === 'a');
  assert.equal(link.children[0], 'Second page');
});

test('template scope keeps known names and missing IDs when the page is partial', async () => {
  const f = fixture({
    known: [row(17, 'Known')],
    listSpaces: () => ({ items: [], next_cursor: null, partial: true }),
  });
  const { panel } = await openTemplate(f);
  assert.equal(panel.getSpaceScopeName(), 'Known,81');
  assert.deepEqual(f.calls.map(call => call.bk_biz_ids), ['81']);
  panel.templateInfo = { space_scope: [] };
  assert.equal(panel.getSpaceScopeName(), '全业务可见');
});

for (const mode of ['paged', 'denied', 'legacy', 'legacy-deferred', 'legacy-array']) {
  test('no-business demo card and click use the authorized demo in ' + mode + ' mode', async () => {
    const demo = row(-9, 'Demo', true);
    const f = fixture({
      paged: !['legacy', 'legacy-deferred'].includes(mode),
      known: ['legacy', 'denied'].includes(mode) ? [demo] : [row(2, 'Current')],
      listSpaces: () => mode === 'legacy-array' ? [row(2, 'Current'), demo] : {
        items: mode === 'denied' ? [] : [demo], next_cursor: null,
      },
    });
    let legacyLoads = 0;
    if (mode === 'legacy-deferred') {
      f.window.loadSpaceDirectory = async () => { legacyLoads++; return [demo]; };
    }
    assert.equal(f.calls.length, 0);
    const page = f.mount(f.load('monitor-pc/pages/no-business/no-business.vue').default);
    await tick();
    const button = find(page._render(), node => node.tag === 'bk-button' && node.children.some(child => child.text?.includes('我要体验')));
    assert.equal(!!button, mode !== 'denied');
    if (button) {
      button.data.on.click();
      const target = new URL(f.opened[0]);
      assert.equal(target.searchParams.get('bizId'), '-9');
      assert.equal(target.searchParams.has('space_uid'), false);
      assert.equal(target.hash, '#/');
    }
    assert.deepEqual(f.calls.map(call => [call.include_demo, call.page_size]),
      ['legacy', 'legacy-deferred'].includes(mode) ? [] : [[1, 1]]);
    assert.equal(legacyLoads, mode === 'legacy-deferred' ? 1 : 0);
  });
}
