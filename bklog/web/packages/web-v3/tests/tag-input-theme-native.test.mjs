/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 *
 * License for 蓝鲸智云PaaS平台 (BlueKing PaaS):
 *
 * ---------------------------------------------------
 * Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
 * documentation files (the "Software"), to deal in the Software without restriction, including without limitation
 * the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and
 * to permit persons to whom the Software is furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all copies or substantial portions of
 * the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO
 * THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF
 * CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS
 * IN THE SOFTWARE.
 */

import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { compile } from 'sass';
import postcss from 'postcss';
import * as vue from 'vue';
import ts from 'typescript';
import { loadTypeScript } from './helpers/load-typescript.mjs';
import { sharedComponentLiteralViolations } from '../tools/theme-style-coverage.mjs';

const TagInput = { name: 'TagInput' };
const jsx = { jsx: ts.JsxEmit.ReactJSX, jsxImportSource: 'vue' };
const dependencies = {
  vue: { ...vue, getCurrentInstance: () => null, onMounted: () => {}, onBeforeUnmount: () => {} },
  'tdesign-vue-next': { TagInput, Popup: 'popup', Tag: 'tag', Tooltip: 'tooltip' },
  'tdesign-icons-vue-next': { CloseCircleFilledIcon: 'close-icon' },
  '@/shared/global/overlay/overlay-registry.js': { overlayRegistry: { nextZIndex: () => 1 } },
};
const { default: BkTagInput } = loadTypeScript(new URL('../src/shared/ui/bk-tag-input/index.tsx', import.meta.url), {
  ...dependencies,
  '@/shared/ui/tag-collapse': loadTypeScript(new URL('../src/shared/ui/tag-collapse/index.tsx', import.meta.url), {
    ...dependencies,
    './visible-count': loadTypeScript(new URL('../src/shared/ui/tag-collapse/visible-count.ts', import.meta.url)),
  }, jsx),
  './helpers': loadTypeScript(new URL('../src/shared/ui/bk-tag-input/helpers.ts', import.meta.url)),
  './index.scss': {},
}, jsx);

function setupTagInput(props, context) {
  const defaults = Object.fromEntries(Object.entries(BkTagInput.props).map(([name, prop]) =>
    [name, typeof prop.default === 'function' ? prop.default() : prop.default]));
  const render = BkTagInput.setup({ ...defaults, ...props }, context);
  return () => {
    function find(node) {
      if (node?.type === TagInput) return node;
      const children = typeof node?.children?.default === 'function' ? node.children.default() : node?.children;
      return Array.isArray(children) ? children.map(find).find(Boolean) : undefined;
    }
    return find(render());
  };
}

test('shared theme defines unified .t-tag-input geometry and light-mode chip colors without literal violations', () => {
  const formsScss = readFileSync(new URL('../src/shared/styles/theme/components/forms.scss', import.meta.url), 'utf8');
  assert.deepEqual(sharedComponentLiteralViolations('shared/styles/theme/components/forms.scss', formsScss), []);

  const css = compile('src/shared/styles/theme/tdesign-bklog.scss').css;
  const root = postcss.parse(css);
  const matchingRules = [];
  root.walkRules(rule => {
    if (rule.selector.includes('.t-tag-input')) matchingRules.push(rule);
  });

  const findRule = predicate => matchingRules.find(rule => predicate(rule.selector));
  const hasDecl = (rule, prop, valueRe) =>
    Boolean(rule?.nodes?.some(node => node.prop === prop && valueRe.test(node.value)));

  const emptyInsetRule = findRule(
    s => s.includes('.t-tag-input.t-is-empty') && s.includes('> .t-input > .t-input__inner'),
  );
  assert.ok(hasDecl(emptyInsetRule, 'margin-inline-start', /^0$/));

  const nonEmptyRule = findRule(
    s => s.includes('.t-tag-input:where(:not(.t-is-empty))') && s.endsWith('> .t-input:where(:not(.t-input--borderless))'),
  );
  assert.ok(hasDecl(nonEmptyRule, 'padding-block', /--bklog-border-width/));
  assert.ok(hasDecl(nonEmptyRule, 'padding-inline-start', /--bklog-space-4/));

  const defaultTagRule = findRule(
    s => s === ':root .t-tag-input .t-tag:not([data-v2-display=tag], [data-bklog-tag=number])'
      || s === ":root .t-tag-input .t-tag:not([data-v2-display='tag'], [data-bklog-tag='number'])"
      || s === ':root .t-tag-input .t-tag:not([data-v2-display="tag"], [data-bklog-tag="number"])',
  );
  assert.ok(hasDecl(defaultTagRule, 'height', /--bklog-tag-size-large/));
  assert.ok(hasDecl(defaultTagRule, 'border-radius', /--bklog-radius-control/));
  assert.ok(hasDecl(defaultTagRule, 'font-size', /--bklog-font-body/));

  const lightTagRule = findRule(
    s => s.includes(':root:not([theme-mode=dark]) .t-tag-input')
      && s.includes('.t-tag.t-tag--default:not(.t-tag--disabled)'),
  );
  assert.ok(hasDecl(lightTagRule, 'color', /--bklog-text-secondary/));
  assert.ok(hasDecl(lightTagRule, 'background-color', /--bklog-surface-component/));

  const disabledTagRule = findRule(
    s => s.includes(':root:not([theme-mode=dark]) .t-tag-input')
      && s.includes('.t-tag.t-tag--default.t-tag--disabled'),
  );
  assert.ok(hasDecl(disabledTagRule, 'color', /--bklog-text-disabled/));
  assert.ok(hasDecl(disabledTagRule, 'background-color', /--bklog-surface-component/));

  // Ensure light-mode color rules are guarded by :not([theme-mode=dark]) and never target dark mode directly
  assert.equal(
    matchingRules.some(
      rule =>
        (rule.selector.includes("[theme-mode='dark']") || rule.selector.includes('[theme-mode=dark]'))
        && !rule.selector.includes(':not([theme-mode=dark])'),
    ),
    false,
  );
});

test('normalized V3 TagInput business styles contain no stale .bk-tag-input/.bk-tag-selector overrides or grade workaround', () => {
  const gradeScss = readFileSync(new URL('../src/features/charts/components/grade-option.scss', import.meta.url), 'utf8');
  assert.doesNotMatch(gradeScss, /\.grade-value-tag-input\s+\.t-tag/);

  const migratedFiles = [
    '../src/features/retrieval/workspace/search-bar/scene-filter/filter-panel.scss',
    '../src/features/retrieval/workspace/search-result/log-clustering/log-table/content-table/index.scss',
    '../src/features/retrieval/workbench/search-result-panel/log-clustering/data-fingerprint.vue',
    '../src/features/collection/current/components/business-comp/step2/container-collection/config-cluster-box.scss',
    '../src/features/collection/access/components/step-add/configs-select.vue',
    '../src/features/collection/current/components/business-comp/step2/container-collection/label-item-choose.scss',
    '../src/features/collection/access/components/step-add/match-label-item.vue',
    '../src/features/collection/access/step-add.vue',
    '../src/features/collection/current/components/create-operation/step2-configuration.scss',
    '../src/features/collection/filter-rule/index.scss',
    '../src/features/retrieval/workbench/search-result-panel/log-clustering/components/quick-open-cluster-step/filter-rule.scss',
    '../src/features/client-logs/search/log-detail-panel/toolbar/index.scss',
  ];

  for (const rel of migratedFiles) {
    const text = readFileSync(new URL(rel, import.meta.url), 'utf8');
    assert.doesNotMatch(text, /\.bk-tag-(?:input|selector)\b/, `stale V2 TagInput selector in ${rel}`);
  }
});

test('shared BkTagInput retains its public props, events, clearInput and paste handling', async (t) => {
  const { HTMLElement, document } = globalThis;
  globalThis.HTMLElement = class HTMLElement {};
  globalThis.document = { addEventListener() {}, removeEventListener() {} };
  t.after(() => {
    if (HTMLElement === undefined) delete globalThis.HTMLElement;
    else globalThis.HTMLElement = HTMLElement;
    if (document === undefined) delete globalThis.document;
    else globalThis.document = document;
  });

  const events = [];
  let exposed = null;
  const render = setupTagInput(
    {
      value: ['alpha'],
      placeholder: 'Synthetic placeholder',
      disabled: false,
      clearable: false,
      extCls: 'ext-camel',
      hasDeleteIcon: false,
      maxData: 3,
      separator: ';',
      allowCreate: true,
      allowAutoMatch: true,
      freePaste: true,
      contentWidth: 232,
      trigger: 'focus',
      list: [{ id: 'a', name: 'Option A' }],
      tagProps: { maxWidth: '100%' },
    },
    {
      attrs: {
        'ext-cls': 'ext-kebab',
        class: ['extra-cls'],
      },
      slots: {},
      expose: api => { exposed = api; },
      emit: (...args) => events.push(args),
    },
  );

  const vnode = render();
  assert.equal(vnode.props.class, 'bklog-tag-input__control ext-camel ext-kebab extra-cls');
  assert.deepEqual(vnode.props.value, ['alpha']);
  assert.equal(vnode.props.clearable, false);
  assert.equal(vnode.props.max, 3);
  assert.deepEqual(vnode.props.tagProps, { maxWidth: '100%', closable: false });
  for (const leaked of ['allowCreate', 'allow-auto-match', 'freePaste', 'contentWidth', 'trigger', 'list', 'saveKey', 'displayKey']) {
    assert.equal(vnode.props[leaked], undefined);
  }

  vnode.props.onInputChange('draft', { trigger: 'input' });
  assert.equal(render().props.inputValue, 'draft');
  vnode.props.onFocus(['alpha']);
  vnode.props.onBlur(['alpha'], { inputValue: 'draft' });
  assert.deepEqual(events.find(item => item[0] === 'blur'), ['blur', 'draft', ['alpha', 'draft']]);

  vnode.props.onInputChange('another draft', { trigger: 'input' });
  exposed.clearInput();
  assert.equal(render().props.inputValue, '');

  vnode.props.onClear({});
  assert.ok(events.some(item => item[0] === 'removeAll'));
  assert.ok(events.some(item => item[0] === 'remove-all'));
  assert.ok(events.some(item => item[0] === 'clear'));

  let prevented = false;
  vnode.props.onPaste({ e: { preventDefault: () => { prevented = true; } }, pasteValue: 'alpha; beta; gamma; delta' });
  assert.equal(prevented, true);
  assert.deepEqual(events.filter(item => item[0] === 'change').pop(), ['change', ['alpha', 'beta', 'gamma']]);
  await vue.nextTick();
});

test('BkTagInput respects explicit pasteFn and escaped newline separator', () => {
  const eventsA = [];
  const vnodeA = setupTagInput(
    {
      value: ['one'],
      clearable: true,
      pasteFn: val => val.split(',').map(s => s.trim()),
    },
    {
      attrs: {},
      slots: {},
      expose: () => {},
      emit: (...args) => eventsA.push(args),
    },
  )();
  vnodeA.props.onPaste({ e: { preventDefault: () => {} }, pasteValue: 'one, two, three' });
  assert.deepEqual(eventsA.filter(item => item[0] === 'change').pop(), ['change', ['one', 'two', 'three']]);

  const eventsB = [];
  const vnodeB = setupTagInput(
    {
      value: [],
      clearable: true,
      separator: '\\n',
    },
    {
      attrs: {},
      slots: {},
      expose: () => {},
      emit: (...args) => eventsB.push(args),
    },
  )();
  vnodeB.props.onPaste({ e: { preventDefault: () => {} }, pasteValue: 'line1\nline2\r\nline1' });
  assert.deepEqual(eventsB.filter(item => item[0] === 'change').pop(), ['change', ['line1', 'line2']]);
});
