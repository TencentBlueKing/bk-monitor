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

const assert = require('node:assert/strict');
const test = require('node:test');

const { getBkdataIndexOptionName } = require('./bkdata-index-option-name');

const sampleTable = {
  result_table_name_alias: '示例_微服务日志_直播中心',
  result_table_id: '100001_demo_micro_log_livecenter',
};

const matches = (name, keyword) => name.toLowerCase().includes(String(keyword).trim().toLowerCase());

test('matches alias, full result table id and id fragment', () => {
  const name = getBkdataIndexOptionName(sampleTable);

  assert.equal(matches(name, '直播'), true);
  assert.equal(matches(name, '100001_demo_micro_log_livecenter'), true);
  assert.equal(matches(name, 'micro_log_livecenter'), true);
  assert.equal(matches(name, 'MICRO_LOG'), true);
});

test('does not match an unrelated keyword', () => {
  const name = getBkdataIndexOptionName(sampleTable);

  assert.equal(matches(name, '不存在的表'), false);
});

test('still matches the english id when alias is empty', () => {
  const name = getBkdataIndexOptionName({
    result_table_name_alias: '',
    result_table_id: '100001_demo_micro_log_livecenter',
  });

  assert.equal(matches(name, 'micro_log_livecenter'), true);
});

test('displays alias with result table id for dropdown options', () => {
  assert.equal(
    getBkdataIndexOptionName({ result_table_name_alias: '测试表', result_table_id: '2_test' }),
    '测试表(2_test)',
  );
  assert.equal(getBkdataIndexOptionName(livecenter), '王者_微服务日志_直播中心现网(639_sgame_micro_log_livecenter)');
});

test('displays only result table id when alias is empty', () => {
  assert.equal(getBkdataIndexOptionName({ result_table_name_alias: '', result_table_id: '2_test' }), '2_test');
  assert.equal(getBkdataIndexOptionName({ result_table_id: '2_test' }), '2_test');
  assert.equal(getBkdataIndexOptionName({ result_table_name_alias: '测试表', result_table_id: '' }), '测试表');
  assert.equal(getBkdataIndexOptionName({}), '');
  assert.equal(getBkdataIndexOptionName(undefined), '');
});
