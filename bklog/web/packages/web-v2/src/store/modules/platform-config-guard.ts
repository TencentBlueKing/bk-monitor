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

export interface DocumentTitleI18n {
  name?: string;
  brandName?: string;
}

function readNonEmptyString(value: unknown): string {
  if (typeof value !== 'string') {
    return '';
  }
  return value.trim();
}

export function isPlatformConfigRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

/**
 * 远程 base.js 的图标字段是 favIcon，@blueking/platform-config 读取 favicon。
 * 空字符串、空白、null、undefined 和非字符串都不传给 setShortcutIcon。
 */
export function pickShortcutIcon(configData: unknown): string {
  if (!isPlatformConfigRecord(configData)) {
    return '';
  }
  return readNonEmptyString(configData.favicon) || readNonEmptyString(configData.favIcon);
}

/**
 * setDocumentTitle 会解构 i18n。null 会抛错，空对象会把标题写成分隔符。
 * 仅在 name 或 brandName 有可见文本时返回原对象。
 */
export function pickDocumentTitleI18n(configData: unknown): DocumentTitleI18n | null {
  if (!isPlatformConfigRecord(configData) || !isPlatformConfigRecord(configData.i18n)) {
    return null;
  }
  const { name, brandName } = configData.i18n;
  if (!readNonEmptyString(name) && !readNonEmptyString(brandName)) {
    return null;
  }
  return configData.i18n as DocumentTitleI18n;
}
