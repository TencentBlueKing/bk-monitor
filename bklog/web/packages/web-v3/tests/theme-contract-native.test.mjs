import test from 'node:test';
import assert from 'node:assert/strict';
import { compile } from 'sass';
import postcss from 'postcss';
import { readFileSync } from 'node:fs';
import { renderToString } from 'vue/server-renderer';
import { loadTypeScript } from './helpers/load-typescript.mjs';

const css = compile('src/shared/styles/theme/tdesign-bklog.scss').css;
const root = postcss.parse(css);
test('semantic TDesign mapping resolves every business token and retains critical control contracts', () => {
  const declarations = new Map();
  root.walkDecls(decl => { if (/^--bk(?:log)?-/.test(decl.prop)) declarations.set(decl.prop, decl.value); });
  root.walkDecls(decl => {
    for (const [,token] of decl.value.matchAll(/var\((--bk(?:log)?-[\w-]+)/g)) assert.ok(declarations.has(token), `undefined semantic token ${token}`);
  });
  assert.equal(declarations.get('--bk-color-brand-02'), '#3974ff');
  assert.equal(declarations.get('--bklog-brand-primary'), 'var(--bk-color-brand-02)');
  assert.equal(declarations.get('--bklog-control-size-small'), '26px');
  assert.equal(declarations.get('--bklog-control-size-medium'), '32px');
  assert.equal(declarations.get('--bklog-control-size-large'), '38px');
  assert.equal(declarations.get('--bklog-space-8'), '8px');
  assert.equal(declarations.get('--bklog-border-width'), '1px');
  assert.equal(declarations.get('--bklog-radius-none'), '0');
  const selectorFor = prop => {
    const found = [];
    root.walkDecls(decl => { if (decl.prop === prop) found.push(decl.parent.selector); });
    return found;
  };
  assert.deepEqual(selectorFor('--bklog-space-8'), [':root']);
  assert.deepEqual(selectorFor('--bklog-brand-primary'), [':root:not([theme-mode=dark])']);
  assert.doesNotMatch(css, /t-button--size-medium/);
  assert.match(css, /:where\(\.t-button:not\(\.t-size-s\):not\(\.t-size-l\)\)/);
  assert.match(css, /--td-comp-size-xs: var\(--bklog-control-size-small\)/);
  assert.match(css, /--td-comp-size-xl: var\(--bklog-standard-control-size-large\)/);
  assert.equal(declarations.get('--bklog-standard-control-size-large'), '40px');
  assert.equal(declarations.get('--bklog-standard-control-radius'), '4px');
});
test('theme entry compiles form profiles without pulling business layouts into global controls', () => {
  const rules = [];
  root.walkRules(rule => { if (rule.selector.includes('bklog-form--drawer')) rules.push(rule); });
  assert.ok(rules.length >= 5);
  assert.ok(rules.some(rule => rule.selector.includes('.t-form.bklog-form--drawer-stack .t-form__item:last-child')));
  const adjacent = new Map();
  for (const rule of rules) {
    rule.walkDecls('--bklog-form-item-adjacent', decl => adjacent.set(rule.selector, decl.value));
  }
  assert.equal(adjacent.get('.bklog-form--drawer-compact'), 'var(--bklog-space-12)');
  assert.equal(adjacent.get('.bklog-form--drawer-stack'), '0px');
  assert.equal(adjacent.get('.bklog-form--drawer-cluster'), '0px');
  assert.ok(rules.some(rule => rule.selector.endsWith('.t-form__item + .t-form__item') &&
    rule.nodes.some(node => node.prop === 'margin-top' && node.value === 'var(--bklog-form-item-adjacent)')));
  assert.doesNotMatch(css, /repository-card|source-item|debug-result-table/);
  assert.doesNotThrow(() => compile('src/shared/styles/theme/compat-drawer.scss'));
  assert.doesNotThrow(() => compile('src/shared/styles/theme/management-lists.scss'));
  for (const entry of ['src/app/bootstrap/start.js','src/app/entries/monitor-bootstrap.ts']) {
    assert.match(readFileSync(entry,'utf8'), /tdesign-bklog.scss/);
  }
});

test('standard right drawers share a leading arrow without changing the footer layout', () => {
  const grok = readFileSync('src/features/grok/current/grok-slider.tsx', 'utf8');
  assert.match(grok, /<t-drawer\b/);
  assert.doesNotMatch(grok, /\b(?:close-btn|closeBtn)=/);
  assert.match(grok, /footer=\{false\}/);
  assert.match(grok, /class='slider-footer'/);

  const rules = new Map();
  root.walkRules(rule => {
    if (rule.selector.startsWith('.bklog-drawer-')) {
      rules.set(rule.selector, Object.fromEntries(rule.nodes.map(node => [node.prop, node.value])));
    }
  });
  const button = rules.get('.bklog-drawer-close');
  assert.equal(button.width, '30px');
  assert.equal(button.height, '52px');
  assert.equal(button.background, 'var(--bklog-brand-primary)');
  const header = rules.get('.bklog-drawer-header');
  assert.equal(header.display, 'flex');
  assert.equal(header.gap, 'var(--bklog-space-16)');
  assert.equal(button['place-items'], 'center');
  assert.equal(button['font-size'], '24px');
  assert.equal(rules.has('.bklog-drawer-close::after'), false);
  for (const state of ['hover', 'active']) {
    const declarations = rules.get('.bklog-drawer-close:' + state) ?? {};
    assert.equal(declarations.background, undefined);
    assert.equal(declarations['background-color'], undefined);
  }
  assert.doesNotMatch(css, /\.t-drawer__close-btn[^{}]*\.bklog-drawer-close/);
});

test('the right drawer renders its own button with a string, render function or slotted title', async () => {
  const { LogDrawer } = loadTypeScript(new URL('../src/shared/ui/log-drawer.ts', import.meta.url), {
    '@/shared/composables/use-locale': { t: key => key },
  });
  const footer = () => 'actions';
  for (const [attrs, slots, expected] of [
    [{ header: 'Title' }, {}, 'Title'],
    [{ header: h => h('strong', 'Title') }, {}, '<strong>Title</strong>'],
    [{}, { header: () => 'Actions' }, 'Actions'],
  ]) {
    const drawer = LogDrawer.setup({}, { attrs, slots: { ...slots, footer } })();
    assert.equal(drawer.props.closeBtn, false);
    assert.equal(drawer.children.footer, footer);
    const html = await renderToString(drawer.children.header());
    assert.equal(html.match(/<button\b/g)?.length, 1);
    assert.match(html, /class="bklog-drawer-close"/);
    assert.match(html, /<i class="bk-icon icon-angle-right" aria-hidden="true"><\/i>/);
    assert.ok(html.includes(expected), html);
  }
  for (const attrs of [{ header: false }, { placement: 'left' }]) {
    const drawer = LogDrawer.setup({}, { attrs, slots: { footer } })();
    assert.equal(drawer.children.header, undefined);
    assert.equal(drawer.children.footer, footer);
  }
});
