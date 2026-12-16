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

import type { ComponentOptions } from 'vue';
import createIpSelector from '@blueking/ip-selector-vue3/dist/index.js';

import { allocateOverlayZIndex } from '@/shared/global/overlay';
import { showMessage } from '@/shared/lib/message';

/**
 * 原生 Vue3 IP 选择器工厂封装。
 *
 * `@blueking/ip-selector-vue3/dist/index.esm.js` 是带 webpack 异步 chunk 与 miniCss 动态加载的产物，
 * 经 Vite 打包后相对路径 `chunks/*.js` 与 `styles/*.css` 会 404；
 * 这里统一导入完整单文件产物 `dist/index.js`，并显式声明 Vue3 `compatConfig.MODE = 3`。
 */
export default (options: Record<string, unknown>) => {
  const definition = createIpSelector({
    messageHandler: showMessage,
    paginationZIndex: () => allocateOverlayZIndex('DROPDOWN'),
    ...options,
  });

  return {
    ...definition,
    name: definition.name || 'bk-ip-selector',
    compatConfig: { ...definition.compatConfig, MODE: 3 },
  } satisfies ComponentOptions;
};
