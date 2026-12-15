import vuePropertyDecorator from 'vue-property-decorator';

import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import ts from 'typescript';
import { parse } from 'vue/compiler-sfc';
import vuex from 'vuex';

function load(file, dependencies = {}) {
  const filename = path.join(import.meta.dirname, '../src/monitor-pc', file);
  const source = fs.readFileSync(filename, 'utf8');
  const script = file.endsWith('.vue') ? parse({ filename, source }).script.content : source;
  const { outputText } = ts.transpileModule(script, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      experimentalDecorators: true,
      useDefineForClassFields: false,
    },
  });
  const exports = {};
  new Function('require', 'exports', outputText)(id => dependencies[id] || { default: {} }, exports);
  return exports;
}

const target = load('pages/export-import/import-configuration/import-configuration-target.vue', { vuex }).default;

async function selectParent(modules) {
  const requests = [];
  const children = modules.map((hosts, i) => ({ bk_obj_id: 'module', bk_inst_id: i + 1, children: hosts }));
  const Selector = load('components/ip-selector/business/topo-selector-new.vue', {
    'vue-property-decorator': vuePropertyDecorator,
    '../common/util': load('components/ip-selector/common/util.ts'),
    'monitor-api/modules/commons': {
      getTopoTree: async () => [{ bk_obj_id: 'set', children }],
      getHostInstanceByIp: async ({ ip_list }) => {
        requests.push(JSON.parse(JSON.stringify(ip_list)));
        return ip_list.map((host, i) => ({ ...host, bk_host_id: i + 1 }));
      },
    },
  }).default;
  const selector = new Selector({ methods: { $t: text => text } });
  const page = { ...target.methods, targetType: 'HOST', historyId: 1 };
  selector.$on('check-change', data => page.handleCheckedChange(data));
  selector.active = 'static-topo';
  const [root] = await selector.handleGetDefaultData();
  const { data } = await selector.handleGetSearchTableData({ selections: root.children }, 'selection-change');
  return { requests, selector, page, data };
}

test('导入配置按云区域区分同 IP 主机，同一主机跨模块只查询一次', async () => {
  const first = { ip: '192.0.2.1', bk_cloud_id: 0 };
  const second = { ip: first.ip, bk_cloud_id: 2 };
  const { requests, selector, page, data } = await selectParent([[first], [{ ...first }, second]]);
  assert.deepEqual(requests, [[first, second]]);

  selector.handleCheckChange({ selections: data });
  const [condition] = page.getParams().target[0];
  assert.equal(condition.field, 'ip');
  assert.deepEqual(
    condition.value.map(host => host.bk_cloud_id),
    [0, 2]
  );

  selector.handleCheckChange({ selections: [data[1]], excludeData: [data[0]] });
  assert.deepEqual(
    page.getParams().target[0][0].value.map(host => host.bk_cloud_id),
    [2]
  );
  assert.equal(selector.getDefaultSelections(data[0]), false);
  assert.equal(selector.getDefaultSelections(data[1]), true);
});

test('缺少云区域的旧数据仍按 IP 去重和回显', async () => {
  const host = { ip: '192.0.2.2' };
  const inDefaultCloud = { ...host, bk_cloud_id: 0 };
  const { requests, selector, page } = await selectParent([[host], [{ ...host }, inDefaultCloud]]);
  assert.deepEqual(requests, [[host, inDefaultCloud]]);
  selector.handleCheckChange({ selections: [host] });
  selector.handleCheckChange({ selections: [inDefaultCloud] });
  assert.equal(page.checkedData.length, 1);
  assert.equal(selector.getDefaultSelections(inDefaultCloud), true);
});
