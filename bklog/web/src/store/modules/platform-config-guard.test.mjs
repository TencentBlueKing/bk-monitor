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
import { describe, it } from 'node:test';

import {
  isPlatformConfigRecord,
  pickDocumentTitleI18n,
  pickShortcutIcon,
} from './platform-config-guard.ts';
import {
  isPlatformConfigRecord as isWebV1Record,
  pickDocumentTitleI18n as pickWebV1Title,
  pickShortcutIcon as pickWebV1Icon,
} from '../../../packages/web-v1/src/store/modules/platform-config-guard.ts';

const remoteConfig = {
  bkAppCode: 'bk_log_search',
  name: '日志平台',
  nameEn: 'BK LOG',
  favIcon: 'https://example.com/icon.png',
  brandName: '蓝鲸',
  brandNameEn: 'BlueKing',
  i18n: {
    name: '日志平台',
    brandName: '蓝鲸',
  },
};

describe('platform-config-guard', () => {
  it('rejects null, undefined, blank and non-string favicon values', () => {
    assert.equal(pickShortcutIcon(null), '');
    assert.equal(pickShortcutIcon(undefined), '');
    assert.equal(pickShortcutIcon([]), '');
    assert.equal(pickShortcutIcon({ favicon: null, favIcon: undefined }), '');
    assert.equal(pickShortcutIcon({ favicon: '', favIcon: '   ' }), '');
    assert.equal(pickShortcutIcon({ favicon: 0, favIcon: false }), '');
  });

  it('prefers favicon and falls back to the remote favIcon field', () => {
    assert.equal(
      pickShortcutIcon({ favicon: ' https://example.com/a.ico ', favIcon: 'https://example.com/b.png' }),
      'https://example.com/a.ico',
    );
    assert.equal(pickShortcutIcon({ favIcon: ' https://example.com/icon.png ' }), 'https://example.com/icon.png');
    assert.equal(pickShortcutIcon(remoteConfig), 'https://example.com/icon.png');
  });

  it('returns i18n only when name or brandName has visible text', () => {
    assert.equal(pickDocumentTitleI18n(null), null);
    assert.equal(pickDocumentTitleI18n(undefined), null);
    assert.equal(pickDocumentTitleI18n({}), null);
    assert.equal(pickDocumentTitleI18n({ i18n: null }), null);
    assert.equal(pickDocumentTitleI18n({ i18n: undefined }), null);
    assert.equal(pickDocumentTitleI18n({ i18n: [] }), null);
    assert.equal(pickDocumentTitleI18n({ i18n: '日志平台' }), null);
    assert.equal(pickDocumentTitleI18n({ i18n: {} }), null);
    assert.equal(pickDocumentTitleI18n({ i18n: { name: '  ', brandName: null } }), null);

    const titleI18n = pickDocumentTitleI18n(remoteConfig);
    assert.equal(titleI18n, remoteConfig.i18n);
    assert.deepEqual(pickDocumentTitleI18n({ i18n: { brandName: ' BlueKing ' } }), { brandName: ' BlueKing ' });
  });

  it('treats only plain objects as platform config records', () => {
    assert.equal(isPlatformConfigRecord(remoteConfig), true);
    assert.equal(isPlatformConfigRecord(null), false);
    assert.equal(isPlatformConfigRecord(undefined), false);
    assert.equal(isPlatformConfigRecord([]), false);
  });

  it('keeps the web-v1 copy aligned', () => {
    assert.equal(pickWebV1Icon(remoteConfig), pickShortcutIcon(remoteConfig));
    assert.equal(pickWebV1Icon({ favicon: null }), '');
    assert.equal(pickWebV1Title({ i18n: null }), null);
    assert.equal(pickWebV1Title(remoteConfig), remoteConfig.i18n);
    assert.equal(isWebV1Record(null), false);
  });
});
