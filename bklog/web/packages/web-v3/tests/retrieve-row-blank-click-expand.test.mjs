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

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

const logRowsSource = readFileSync(
  new URL('../src/features/retrieval/workbench/search-result-panel/log-result/log-rows.tsx', import.meta.url),
  'utf8',
);

const jsonViewSource = readFileSync(
  new URL('../src/shared/global/json-view/index.ts', import.meta.url),
  'utf8',
);

const extractSelectorList = (source, anchorPattern) => {
  const match = source.match(anchorPattern);
  assert.ok(match, `expected selector block matching ${anchorPattern}`);
  return Array.from(match[1].matchAll(/'([^']+)'/g), item => item[1]);
};

const createFakeElement = (tag, classNames = [], attrs = {}, parent = null) => {
  const el = {
    tagName: tag.toUpperCase(),
    classSet: new Set(classNames),
    attrs,
    parentElement: parent,
    matches(selector) {
      return selector.split(',').some(rawPart => {
        const part = rawPart.trim();
        if (!part) return false;
        if (part.startsWith('.')) {
          return this.classSet.has(part.slice(1));
        }
        const attrMatch = part.match(/^\[([^=\]]+)="([^"]*)"\]$/);
        if (attrMatch) {
          return this.attrs[attrMatch[1]] === attrMatch[2];
        }
        return this.tagName === part.toUpperCase();
      });
    },
    closest(selector) {
      let cur = this;
      while (cur) {
        if (cur.matches(selector)) return cur;
        cur = cur.parentElement;
      }
      return null;
    },
  };
  return el;
};

test('log-rows isRowContentClick excludes full-width containers so blank cell clicks toggle row expansion', () => {
  const selectors = extractSelectorList(
    logRowsSource,
    /const isRowContentClick = Boolean\(\s*target\.closest\(\s*\[([\s\S]*?)\]\.join\(', '\)/,
  );

  // Containers that stretch across the cell width must NOT block row expansion.
  for (const containerSelector of [
    '.bklog-root-field',
    '.field-value',
    '.segment-content',
    '.bklog-word-segment',
    '.bklog-json-view-node',
    '.bklog-json-view-row',
    '.bklog-json-view-object',
  ]) {
    assert.ok(
      !selectors.includes(containerSelector),
      `container selector ${containerSelector} must not be in isRowContentClick`,
    );
  }

  // Interactive / content leaf selectors must stay protected from triggering row expansion.
  for (const leafSelector of [
    '.valid-text',
    '.others-text',
    '.blob-text',
    '.field-name',
    '.black-mark',
    '.bklog-json-view-field',
    '.bklog-json-view-text',
    '.bklog-json-view-symbol',
    '.bklog-json-view-icon-expand',
    '.bklog-json-view-icon-text',
    '.bklog-json-view-copy',
    '.bklog-json-view-more-rows',
    '.btn-more-action',
    '.btn-json-leaf-more',
    '.btn-original-value-action',
    'a',
    'button',
    'input',
    'textarea',
    '[role="button"]',
    '.bk-link-text',
  ]) {
    assert.ok(
      selectors.includes(leafSelector),
      `leaf selector ${leafSelector} must remain in isRowContentClick`,
    );
  }

  const combinedSelector = selectors.join(', ');
  const listRow = createFakeElement('div', ['bklog-list-row']);
  const cell = createFakeElement('div', ['bklog-row-cell'], {}, listRow);
  const formatterRoot = createFakeElement('div', ['bklog-json-formatter-root', 'is-wrap-line'], {}, cell);
  const rootField = createFakeElement('span', ['bklog-root-field'], {}, formatterRoot);
  const fieldValue = createFakeElement('span', ['field-value'], {}, rootField);
  const segmentContent = createFakeElement('span', ['segment-content'], {}, fieldValue);
  const validText = createFakeElement('span', ['valid-text'], {}, segmentContent);
  const markInsideValidText = createFakeElement('mark', ['result-highlight'], {}, validText);
  const moreBtn = createFakeElement('button', ['btn-original-value-action'], {}, rootField);

  // Clicking blank area inside stretched containers should NOT match isRowContentClick.
  assert.equal(Boolean(rootField.closest(combinedSelector)), false);
  assert.equal(Boolean(fieldValue.closest(combinedSelector)), false);
  assert.equal(Boolean(segmentContent.closest(combinedSelector)), false);
  assert.equal(Boolean(cell.closest(combinedSelector)), false);

  // Clicking actual token / highlighted token / action button MUST match isRowContentClick.
  assert.equal(Boolean(validText.closest(combinedSelector)), true);
  assert.equal(Boolean(markInsideValidText.closest(combinedSelector)), true);
  assert.equal(Boolean(moreBtn.closest(combinedSelector)), true);
});

test('JsonView handleMouseUp only stops propagation on interactive/content leaves and allows blank-area bubble', () => {
  const selectors = extractSelectorList(
    jsonViewSource,
    /private handleMouseUp\(e: MouseEvent\)[\s\S]*?targetElement\?\.closest\(\s*\[([\s\S]*?)\]\.join\(', '\)/,
  );

  // Ensure handleMouseUp does not unconditionally stopPropagation on container elements.
  for (const containerSelector of [
    '.bklog-root-field',
    '.field-value',
    '.bklog-json-view-node',
    '.bklog-json-view-row',
    '.bklog-json-view-object',
  ]) {
    assert.ok(
      !selectors.includes(containerSelector),
      `container selector ${containerSelector} must not stop mouseup propagation in JsonView`,
    );
  }

  for (const leafSelector of [
    '.valid-text',
    '.others-text',
    '.blob-text',
    '.bklog-json-view-field',
    '.bklog-json-view-text',
    '.bklog-json-view-symbol',
    '.bklog-json-view-icon-expand',
    '.bklog-json-view-icon-text',
    '.bklog-json-view-copy',
    '.bklog-json-view-more-rows',
    '.btn-json-leaf-more',
    'a',
    'button',
    '[role="button"]',
  ]) {
    assert.ok(
      selectors.includes(leafSelector),
      `leaf selector ${leafSelector} must stop mouseup propagation in JsonView`,
    );
  }

  const combinedSelector = selectors.join(', ');
  const fieldValue = createFakeElement('span', ['field-value']);
  const jsonNode = createFakeElement('div', ['bklog-json-view-node'], {}, fieldValue);
  const jsonRow = createFakeElement('div', ['bklog-json-view-row'], {}, jsonNode);
  const jsonField = createFakeElement('span', ['bklog-json-view-field'], {}, jsonRow);
  const jsonExpandIcon = createFakeElement('span', ['bklog-json-view-icon-expand'], {}, jsonNode);
  const jsonCopyIcon = createFakeElement('span', ['bklog-json-view-copy'], {}, jsonNode);

  // Blank area inside JSON row / node / field-value bubbles up to RowRender.
  assert.equal(Boolean(jsonRow.closest(combinedSelector)), false);
  assert.equal(Boolean(jsonNode.closest(combinedSelector)), false);
  assert.equal(Boolean(fieldValue.closest(combinedSelector)), false);

  // Interactive JSON controls and field keys stop propagation so they don't toggle the row.
  assert.equal(Boolean(jsonField.closest(combinedSelector)), true);
  assert.equal(Boolean(jsonExpandIcon.closest(combinedSelector)), true);
  assert.equal(Boolean(jsonCopyIcon.closest(combinedSelector)), true);
});
