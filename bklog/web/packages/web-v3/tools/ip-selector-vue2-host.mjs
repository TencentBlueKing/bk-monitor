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

import { createRequire } from 'node:module';
import { readFileSync } from 'node:fs';

const require = createRequire(import.meta.url);
const VIRTUAL_ID = '\0virtual:bk-ip-selector-vue2-host';
const ASSET_NAME = 'bk-ip-selector-vue2.6.x.esm.js';

const isVue2Esm = id => {
  const normalized = String(id).replaceAll('\\', '/');
  // 不要匹配带 ?url / 其他 query 的自身资源请求，否则会形成 virtual 自引用环。
  if (normalized.includes('?')) {
    return false;
  }
  return /@blueking\/ip-selector\/dist\/vue2\.6\.x\.esm(?:\.js)?$/.test(normalized);
};

const resolveVue2Abs = () => require.resolve('@blueking/ip-selector/dist/vue2.6.x.esm.js');

/**
 * @blueking/ip-selector 的 vue2.6.x.esm 是 webpack 产物。
 * Vite/Rollup 二次打包会弄坏内部 default 互操作，导致 SelectorBox 为 undefined，
 * 生产环境出现 getTagNamespace(undefined).toLowerCase。
 *
 * 策略：把该文件作为静态 asset 发出，运行时 native `import(url)`，
 * 避免 Rollup 解析 webpack 内部模块图。
 */
export function ipSelectorVue2HostPlugin() {
  let assetRefId = '';
  let vue2Abs = '';

  return {
    name: 'ip-selector-vue2-host',
    enforce: 'pre',
    buildStart() {
      vue2Abs = resolveVue2Abs();
      assetRefId = this.emitFile({
        type: 'asset',
        name: ASSET_NAME,
        source: readFileSync(vue2Abs),
      });
    },
    resolveId(source) {
      if (source === VIRTUAL_ID || isVue2Esm(source)) {
        return VIRTUAL_ID;
      }
      return null;
    },
    load(id) {
      if (id !== VIRTUAL_ID) {
        return null;
      }
      if (!vue2Abs) {
        vue2Abs = resolveVue2Abs();
      }

      // 开发态：经 /@fs 直出原文件，绕过 Vite 转换。
      // 构建态：import.meta.ROLLUP_FILE_URL_* 指向 emit 的静态资源。
      const urlExpr = assetRefId
        ? `import.meta.ROLLUP_FILE_URL_${assetRefId}`
        : JSON.stringify(`/@fs/${vue2Abs}`);

      return `
const __bkIpSelectorVue2AssetUrl = ${urlExpr};
const __bkIpSelectorVue2Mod = await import(/* @vite-ignore */ __bkIpSelectorVue2AssetUrl);
export const Component = __bkIpSelectorVue2Mod.Component;
export const Vue2 = __bkIpSelectorVue2Mod.Vue2;
export const merge = __bkIpSelectorVue2Mod.merge;
export default __bkIpSelectorVue2Mod.default;
`;
    },
    configureServer(server) {
      // 确保 monorepo node_modules 路径可被 /@fs 访问
      const abs = resolveVue2Abs();
      server.config.server.fs.allow.push(abs.replace(/\/node_modules\/.*/, '/node_modules'));
    },
  };
}
