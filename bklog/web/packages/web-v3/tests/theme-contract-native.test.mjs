import test from 'node:test';
import assert from 'node:assert/strict';
import { compile } from 'sass';
import postcss from 'postcss';
import { readFileSync } from 'node:fs';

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
    if (rule.selector.includes('.bklog-drawer-close')) {
      rules.set(rule.selector, Object.fromEntries(rule.nodes.map(node => [node.prop, node.value])));
    }
  });
  const panel = '.t-drawer--right > .t-drawer__content-wrapper';
  const button = rules.get(panel + ' > .t-drawer__close-btn:has(> .bklog-drawer-close)');
  assert.equal(button.inset, '0 auto auto 0');
  assert.equal(button.width, '30px');
  assert.equal(button.height, '52px');
  const header = rules.get(panel + ':has(> .t-drawer__close-btn > .bklog-drawer-close) > .t-drawer__header');
  assert.equal(header['padding-left'], '46px');
  assert.equal(rules.get('.bklog-drawer-close').background, 'var(--bklog-brand-primary)');
  assert.equal(rules.get('.bklog-drawer-close::after').transform, 'rotate(45deg)');
});
