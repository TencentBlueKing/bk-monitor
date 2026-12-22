import { test } from 'node:test';
import assert from 'node:assert/strict';
import ts from 'typescript';
import * as Vue from 'vue';
import { loadTypeScript } from './helpers/load-typescript.mjs';

test('template picker retries the failed page and ignores responses after closing', async () => {
  const requests = [];
  const selections = [];
  const EmptyStatus = { name: 'EmptyStatus' };
  const Button = { name: 'Button' };
  const picker = loadTypeScript(
    new URL('../src/features/collection/current/components/business-comp/step3/clean-template-picker.tsx', import.meta.url),
    {
      vue: Vue,
      'tdesign-vue-next': { Button },
      '@/shared/ui/empty-status/index.vue': EmptyStatus,
      '@/platform/services': {
        ServicesInstance: {
          clean: {
            cleanTemplate: ({ query }) => new Promise((resolve, reject) => requests.push({ query, resolve, reject })),
          },
        },
      },
      '@/features/management/manage-v2/utils/clean-template': {},
      '@/shared/composables/use-locale': () => ({ t: value => value }),
      './clean-type': { getCleanTypeIcon: () => '' },
    },
    { jsx: ts.JsxEmit.ReactJSX, jsxImportSource: 'vue' },
  ).default;
  const props = Vue.reactive({ visible: true, bkBizId: 1, selectFirstOnLoad: true });
  const scope = Vue.effectScope();
  const nodes = node => Array.isArray(node)
    ? node.flatMap(nodes)
    : node && typeof node === 'object' ? [node, ...nodes(node.children)] : [];
  try {
    const render = scope.run(() => picker.setup(props, { emit: (...args) => selections.push(args) }));
    const find = predicate => nodes(render()).find(predicate);
    const input = () => find(node => node.type === 't-input');
    assert.ok(input());
    assert.equal(find(node => node.type === EmptyStatus), undefined);

    input().props.onChange('sample');
    input().props.onEnter();
    requests[1].reject(new Error('synthetic first-page failure'));
    await Vue.nextTick();
    find(node => node.type === EmptyStatus).props.onOperation();
    assert.equal(requests[2].query.page, 1);
    assert.equal(requests[2].query.keyword, 'sample');

    const first = { clean_template_id: 1, name: 'Template A' };
    requests[2].resolve({ data: { list: [first], total: 2 } });
    requests[0].resolve({ data: { list: [], total: 0 } });
    await Vue.nextTick();
    assert.deepEqual(selections.at(-1), ['select', first]);

    const list = find(node => node.props?.class === 'template-list');
    list.props.onScroll({ target: { scrollTop: 50, clientHeight: 50, scrollHeight: 100 } });
    requests[3].reject(new Error('synthetic second-page failure'));
    await Vue.nextTick();
    assert.ok(find(node => node.props?.title === first.name));
    find(node => node.type === Button).props.onClick();
    assert.deepEqual(requests[4].query, requests[3].query);
    assert.equal(requests[4].query.page, 2);

    props.visible = false;
    await Vue.nextTick();
    requests[4].resolve({ data: { list: [{ clean_template_id: 2, name: 'Template B' }], total: 2 } });
    await Vue.nextTick();
    assert.equal(find(node => node.props?.title === 'Template B'), undefined);
  } finally {
    scope.stop();
  }
});
