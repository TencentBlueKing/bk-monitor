/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 * License for 蓝鲸智云PaaS平台 (BlueKing PaaS):
 * ---------------------------------------------------
 * Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
 * documentation files (the "Software"), to deal in the Software without restriction, including without limitation
 * the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and
 * to permit persons to whom the Software is furnished to do so, subject to the following conditions:
 * The above copyright notice and this permission notice shall be included in all copies or substantial portions of
 * the Software.
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO
 * THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF
 * CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS
 * IN THE SOFTWARE.
 */

import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { compile } from 'sass';
import postcss from 'postcss';
import {
  loadDesignTokensStandard,
  parseUnifiedDiffAddedLines,
  scanFileContent,
} from '../tools/check-design-tokens.mjs';

const pkgRoot = fileURLToPath(new URL('../', import.meta.url));
const standard = loadDesignTokensStandard(
  resolve(pkgRoot, 'ai-native/design-tokens-standard.json'),
);

test('design-tokens-standard.json matches compiled palette.scss and tokens.scss', () => {
  const compiled = compile(resolve(pkgRoot, 'src/shared/styles/theme/tdesign-bklog.scss')).css;
  const root = postcss.parse(compiled);
  const actualTokens = new Map();
  root.walkDecls(decl => {
    if (/^--bk(?:log)?-/.test(decl.prop)) {
      actualTokens.set(decl.prop, decl.value.trim().toLowerCase());
    }
  });

  for (const [groupName, group] of Object.entries(standard.palette)) {
    if (groupName === 'source' || typeof group !== 'object' || group === null) continue;
    for (const [token, spec] of Object.entries(group)) {
      const expectedHex = typeof spec === 'string' ? spec : spec.hex;
      assert.equal(
        actualTokens.get(token),
        expectedHex.toLowerCase(),
        `palette token ${token} mismatch between design-tokens-standard.json and palette.scss`,
      );
    }
  }

  for (const [groupName, group] of Object.entries(standard.semanticAliases)) {
    if (groupName === 'source' || typeof group !== 'object' || group === null) continue;
    for (const aliasExpr of Object.values(group)) {
      const match = String(aliasExpr).match(/^var\((--bk(?:log)?-[\w-]+)\)$/);
      assert.ok(match, `invalid semantic alias expression ${aliasExpr}`);
      assert.ok(actualTokens.has(match[1]), `semantic token ${match[1]} missing in compiled theme`);
    }
  }

  // Core standard tokens contract
  assert.equal(standard.palette.warning['--bk-color-warning-02'], '#f5a11d');
  assert.equal(standard.palette.text['--bk-text-icon'].hex, '#93a7cc');
  assert.equal(actualTokens.get('--bklog-font-special'), '13px');
});

test('retrieval uses the V2 log text colors without a version selector', () => {
  const css = compile(resolve(pkgRoot, 'src/shared/styles/theme/tokens.scss')).css;
  const root = postcss.parse(css);
  for (const [token, expected] of [
    ['--bklog-retrieve-log-text', '#16171a'],
    ['--bklog-retrieve-log-strong', '#313238'],
  ]) {
    const declarations = [];
    root.walkDecls(token, decl => declarations.push(decl));
    assert.deepEqual(declarations.map(decl => decl.value), [expected]);
    assert.equal(declarations[0].parent.selector, ':root:not([theme-mode=dark])');
  }
  assert.doesNotMatch(css, /data-bklog-log-color/);
});

test('check-design-tokens detects legacy MagicBox hex, raw font-family, bold weight, and 2px radius', () => {
  const dirtyScss = [
    '.demo-card {',
    '  color: #3a84ff;',
    '  background: #f5f7fa;',
    '  font-family: "PingFang SC", sans-serif;',
    '  font-weight: 700;',
    '  border-radius: 2px;',
    '}',
  ].join('\n');

  const violations = scanFileContent('src/features/demo/demo.scss', dirtyScss, standard);
  const rules = violations.map(item => item.rule);

  assert.equal(violations.filter(item => item.rule === 'legacy-magicbox-hex').length, 2);
  assert.ok(rules.includes('raw-font-family'));
  assert.ok(rules.includes('bold-font-weight'));
  assert.ok(rules.includes('legacy-2px-radius'));

  const brandHit = violations.find(item => item.found.toLowerCase() === '#3a84ff');
  assert.equal(brandHit.severity, 'error');
  assert.match(brandHit.suggestion, /--bklog-brand-primary/);
});

test('check-design-tokens passes compliant tokenized Vue SFC and ignores script/template & comments', () => {
  const cleanVue = [
    '<template>',
    '  <div class="demo-panel" data-legacy-color="#3a84ff">OK</div>',
    '</template>',
    '<script setup>',
    'const sampleHex = "#63656e";',
    '</script>',
    '<style lang="scss" scoped>',
    '/* legacy comment #3a84ff should be ignored */',
    '.demo-panel {',
    '  color: var(--bk-text-body);',
    '  background: var(--bk-bg-white);',
    '  border: 1px solid var(--bk-border-strong);',
    '  border-radius: var(--bklog-standard-control-radius);',
    '  font-weight: 500;',
    '  .kpi-num { font-weight: 700; /* design-token-ignore */ }',
    '  .code-line { font-family: Menlo, monospace; }',
    '}',
    '</style>',
  ].join('\n');

  const violations = scanFileContent('src/features/demo/demo.vue', cleanVue, standard);
  assert.deepEqual(violations, []);
});

test('parseUnifiedDiffAddedLines extracts only added line numbers per file', () => {
  const sampleDiff = [
    'diff --git a/bklog/web/packages/web-v3/src/features/a/a.scss b/bklog/web/packages/web-v3/src/features/a/a.scss',
    '--- a/bklog/web/packages/web-v3/src/features/a/a.scss',
    '+++ b/bklog/web/packages/web-v3/src/features/a/a.scss',
    '@@ -10,0 +11,2 @@',
    '+  color: #3a84ff;',
    '+  font-weight: 500;',
  ].join('\n');

  const parsed = parseUnifiedDiffAddedLines(sampleDiff);
  const lines = parsed.get('bklog/web/packages/web-v3/src/features/a/a.scss');
  assert.deepEqual([...lines], [11, 12]);
});

test('theme-design-spec.md references design-tokens-standard.json and core standard tokens', () => {
  const spec = readFileSync(resolve(pkgRoot, 'ai-native/theme-design-spec.md'), 'utf8');
  assert.match(spec, /design-tokens-standard\.json/);
  assert.match(spec, /--bk-text-icon/);
  assert.match(spec, /--bklog-font-special/);
  assert.match(spec, /check:design-tokens/);
});
