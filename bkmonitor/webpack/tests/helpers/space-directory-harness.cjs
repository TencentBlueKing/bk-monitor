const { readFileSync } = require('node:fs');
const path = require('node:path');
const ts = require('typescript');

const root = path.join(__dirname, '../../src');
function transpile(file, modules, window) {
  const { outputText } = ts.transpileModule(readFileSync(path.join(root, file), 'utf8'), {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      jsx: ts.JsxEmit.React,
      experimentalDecorators: true,
    },
  });
  const exports = {};
  Function('require', 'exports', 'window', outputText)(id => modules[id] || {}, exports, window);
  return exports;
}
const space = (id, name = String(id)) => ({
  bk_biz_id: id,
  space_name: name,
  space_id: String(id),
  space_type_id: 'bkcc',
  space_uid: `bkcc__${id}`,
});
function requestQueue() {
  const requests = [];
  const send = (params, config) =>
    new Promise((resolve, reject) => {
      requests.push({ params, config, resolve, reject });
    });
  return { requests, send };
}
function setup(window = { space_list_page_supported: true, i18n: { tc: text => text } }) {
  const normal = requestQueue(),
    alerts = requestQueue();
  const directory = transpile(
    'monitor-common/utils/space-directory.ts',
    {
      'monitor-api/modules/commons': { listSpaces: normal.send },
      'monitor-api/modules/home': { bizWithAlertStatistics: alerts.send },
      'bk-magic-vue/lib/utils/pinyin': { default: { isSupported: () => false } },
    },
    window
  );
  return { directory, normal: normal.requests, alerts: alerts.requests, window };
}

module.exports = { setup, space, transpile };
