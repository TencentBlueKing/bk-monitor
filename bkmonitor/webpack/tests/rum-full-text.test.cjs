const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const ts = require('typescript');
const vue = require('../src/trace/node_modules/vue');

const i18n = { t: text => text };
const storage = { getItem: () => null, setItem() {} };
const filterDir = 'components/retrieval-filter';

function load(file, dependencies = {}) {
  const source = fs.readFileSync(path.resolve(__dirname, '../src/trace', file), 'utf8');
  const { outputText } = ts.transpileModule(source, {
    fileName: file,
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.React },
  });
  const exports = {};
  const modules = { vue, 'vue-i18n': { useI18n: () => i18n }, ...dependencies };
  new Function('require', 'exports', 'window', 'localStorage', outputText)(
    id => modules[id] || {},
    exports,
    { i18n },
    storage
  );
  return exports;
}

const typing = load(`${filterDir}/typing.ts`);
const utils = load(`${filterDir}/utils.ts`, { './typing': typing });
const selector = 'panel:nth-of-type(1) ::shadow button:nth-of-type(2)';
const fullText = value => ({ key: '*', operator: 'include', value: [value] });
const field = { key: 'span_name', operator: 'equal', value: ['click'] };

function createQuery(extra = [], generateQueryString) {
  const { useRumQuery } = load('pages/rum-explore/composables/use-rum-query.ts', {
    '../../../components/retrieval-filter/typing': typing,
    '../../../components/retrieval-filter/utils': utils,
    '../../../store/modules/rum-explore': { useRumExploreStore: () => ({ mode: 'span', timeRange: [] }) },
    'vue-router': { useRoute: () => ({ query: {} }), useRouter: () => ({ replace: async () => {} }) },
    '../constants': { RumModeEnum: { SPAN: 'span' } },
    '../services/rum-search': { generateQueryString },
  });
  return useRumQuery({ extraFilters: vue.shallowRef(extra), ellipsisMode: vue.shallowRef('') });
}

test('粘贴后回车和点击搜索都提交完整选择器，重复搜索不会追加第二个标签', () => {
  const query = createQuery();
  const refs = {};
  const dependencies = {
    './typing': typing,
    './utils': utils,
    './query-string-utils': { useQueryStringParseErrorState: () => ({ errorData: vue.shallowRef() }) },
    '@vueuse/core': { useResizeObserver() {} },
    'monitor-common/utils/utils': { deepClone: structuredClone },
    vue: { ...vue, onUnmounted() {}, useTemplateRef: key => (refs[key] = vue.shallowRef()) },
  };
  const props = {
    fields: [],
    where: [],
    filterMode: 'ui',
    submitInputOnSearch: typing.RETRIEVAL_FILTER_PROPS.submitInputOnSearch.default,
    whereFormatter: utils.traceWhereFormatter,
    changeWhereFormatter: utils.traceWhereChangeFormatter,
  };
  const filter = load(`${filterDir}/retrieval-filter.tsx`, dependencies).default.setup(props, {
    emit: (event, value) => event === 'whereChange' && query.whereChange(value),
  });
  const ui = load(`${filterDir}/ui-selector.tsx`, dependencies).default.setup(
    { fields: [], value: [] },
    { emit: (event, value) => event === 'change' && filter.handleUiValueChange(value) }
  );
  refs.uiSelector.value = vue.proxyRefs(ui);
  ui.handleInput(selector);
  // 未启用此选项的其他检索页仍只提交已确认的标签。
  filter.handleClickSearchBtn();
  assert.deepEqual(query.where.value, []);
  props.submitInputOnSearch = true;
  filter.handleClickSearchBtn();
  filter.handleClickSearchBtn();
  assert.deepEqual(query.where.value, [{ ...fullText(selector), options: undefined }]);
  assert.equal(query.commonParams.value.query_string, JSON.stringify(selector));
  assert.deepEqual(query.commonParams.value.filters, []);
  ui.handleInput('second');
  ui.handleEnter();
  assert.equal(query.commonParams.value.query_string, `${JSON.stringify(selector)} AND "second"`);
});

test('全文转义双引号和反斜杠，保留常驻及类型条件，复制和切换语句模式一致', async () => {
  const type = { key: 'attributes.span_type', operator: 'equal', value: ['action'] };
  const query = createQuery([type], async ({ filters }) => {
    assert.deepEqual(filters, [field, type]);
    return 'span_name:"click" AND attributes.span_type:"action"';
  });
  const text = 'button[name="a\\b"]';
  query.commonWhere.value = [field];
  query.whereChange([fullText(text)]);
  assert.deepEqual(query.commonParams.value.filters, [field, type]);
  assert.equal(query.commonParams.value.query_string, JSON.stringify(text));
  const expected = `${JSON.stringify(text)} AND span_name:"click" AND attributes.span_type:"action"`;
  assert.equal(await query.generateQueryStringFn(), expected);
  await query.modeChange('queryString');
  assert.equal(query.commonParams.value.query_string, expected);
  query.queryStringChange('span_name:raw*');
  assert.equal(query.commonParams.value.query_string, 'span_name:raw*');
});

test('全文不依赖当前视角的字段列表，删除后不从缓存恢复', async () => {
  const query = createQuery();
  query.whereChange([fullText(selector)]);
  assert.equal(await query.generateQueryStringFn(), JSON.stringify(selector));
  query.saveWhereValueCache([]);
  assert.deepEqual(query.projectWhere([]), [fullText(selector)]);
  query.whereChange([]);
  query.saveWhereValueCache([]);
  assert.deepEqual(query.projectWhere([]), []);
  assert.equal(query.commonParams.value.query_string, '');
});
