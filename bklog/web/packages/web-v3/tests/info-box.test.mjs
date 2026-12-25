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

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { loadTypeScript } from './helpers/load-typescript.mjs';
const { createInfoService } = loadTypeScript(new URL('../src/platform/compat/tdesign/info-box-contract.ts', import.meta.url));
function fixture(input) {
  let options;
  const calls = [];
  const info = createInfoService(
    props => {
      options = props;
      return {
        hide: () => calls.push('hide'),
        show: () => calls.push('show'),
        destroy: () => calls.push('destroy'),
        update: p => calls.push(p),
        setConfirmLoading: x => calls.push(['loading', x]),
      };
    },
    x => x,
  );
  const instance = info(input);
  return {
    info,
    instance,
    calls,
    get options() {
      return options;
    },
  };
}
test('native confirmation preserves V2 callback instance and falsy retention', async () => {
  for (const result of [false, 0, null, '', undefined, true]) {
    let received;
    const f = fixture({
      confirmFn: instance => {
        received = instance;
        return result;
      },
    });
    assert.equal(await f.options.onConfirm(), result);
    assert.equal(received, f.instance);
    assert.equal(f.instance.value, !(result === undefined || result));
  }
});
test('native confirmation waits for async result, restores loading and stays open on rejection', async () => {
  let finish;
  const f = fixture({ confirmLoading: true, confirmFn: () => new Promise(resolve => (finish = resolve)) });
  const pending = f.options.onConfirm();
  assert.equal(f.instance.value, true);
  assert.equal(f.instance.buttonLoading, true);
  finish(false);
  await pending;
  assert.equal(f.instance.value, true);
  assert.equal(f.instance.buttonLoading, false);
  const failure = fixture({ confirmLoading: true, confirmFn: () => Promise.reject(new Error('request failed')) });
  await assert.rejects(failure.options.onConfirm(), /request failed/);
  assert.equal(failure.instance.value, true);
  assert.equal(failure.instance.buttonLoading, false);
});
test('cancel and close use source-specific callbacks and support programmatic cleanup', () => {
  const events = [];
  const f = fixture({
    title: 'title',
    subTitle: 'body',
    width: 50,
    showFooter: false,
    maskClose: false,
    cancelFn: () => events.push('cancel'),
    closeFn: () => events.push('close'),
    afterLeaveFn: () => events.push('after'),
    stateChangeFn: v => events.push(v),
  });
  assert.equal(f.options.width, '50%');
  assert.equal(f.options.body, 'body');
  assert.equal(f.options.footer, false);
  assert.equal(f.options.closeOnOverlayClick, false);
  f.options.onClose({ trigger: 'cancel' });
  f.options.onClosed();
  assert.deepEqual(events, [true, 'cancel', false, 'after']);
  const g = fixture({ closeFn: () => events.push('close') });
  g.options.onClose({ trigger: 'overlay' });
  assert.equal(events.at(-1), 'close');
  const h = fixture('title');
  h.info.close(h.instance.id);
  assert.equal(h.instance.value, false);
});
