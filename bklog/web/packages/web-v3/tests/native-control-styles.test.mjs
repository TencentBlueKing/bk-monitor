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

import {test} from 'node:test';
import assert from 'node:assert/strict';
import {migrateControlSelectors} from '../tools/migrate-native-control-styles.mjs';
import {migrateButtonFeedback} from '../tools/migrate-native-button-feedback.mjs';
test('component selectors use native class names while business group classes stay intact',()=>{
 const source='.bk-button-group .bk-button.bk-button-small{height:100%}.bk-checkbox-text{color:red}.bk-checkbox.is-checked{color:blue}';
 assert.equal(migrateControlSelectors(source),'.bk-button-group .t-button.t-size-s{height:100%}.t-checkbox__label{color:red}.t-checkbox.t-is-checked{color:blue}');
 assert.equal(migrateControlSelectors('.business-bk-button, .bk-button-hint{}'),'.business-bk-button, .bk-button-hint{}');
});
test('button migration does not rename unrelated business class prefixes',()=>{
 const source='<template><bk-button>保存</bk-button></template><style>.bk-button-group .bk-button {height:50px}</style>';
 const {output}=migrateButtonFeedback(source,'sample.vue');assert.match(output,/\.bk-button-group \.t-button/);assert.doesNotMatch(output,/\.t-button-group/);
});
