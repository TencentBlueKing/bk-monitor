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
import { loadTypeScript } from './helpers/load-typescript.mjs';

test('IP selector Vue3 wrapper delegates to @blueking/ip-selector-vue3 with MODE 3 compatConfig', () => {
  const props = { mode: { type: String, default: 'dialog' } };
  const emits = ['change', 'close-dialog'];
  const setup = () => () => null;
  let receivedOptions = null;

  const factory = loadTypeScript(new URL('../src/features/collection/ip-selector/bk-ip-selector-vue3.ts', import.meta.url), {
    '@blueking/ip-selector-vue3/dist/index.js': options => {
      receivedOptions = options;
      return {
        __name: 'entry',
        props,
        emits,
        setup,
      };
    },
  }).default;

  const options = { version: '3', serviceConfigError: false };
  const component = factory(options);

  assert.equal(receivedOptions, options);
  assert.equal(component.name, 'bk-ip-selector');
  assert.equal(component.props, props);
  assert.equal(component.emits, emits);
  assert.equal(component.setup, setup);
  assert.deepEqual(component.compatConfig, { MODE: 3 });
});
