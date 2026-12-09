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

/**
 * @blueking/ip-selector-vue3@0.0.7 结果预览「清除所有」在 Vue 3.5 下失效（对齐 V2 on.clear）。
 *
 * 两处断点：
 * 1) 面板 createBlock(ok) 使用 patchFlag=PROPS(8) + 仅数据字段 dynamicProps；slot 抬成 FULL_PROPS
 *    时按 dynamicProps 重建 props，onClear 等监听丢失。
 * 2) 结果预览外层 rk 设 inheritAttrs:false，且用 useAttrs()+toHandlers 转发；Vue 3.5 下
 *    onClear 落在 vnode.props 而非 attrs，内层 ek（真正 emit clear）收不到监听。
 *
 * 修复：createBlock 改为 FULL_PROPS(16) 去掉 dynamicProps；rk→ek 合并当前实例 vnode 上的 on*。
 */
function patchResultPreviewCreateBlock(code) {
  return code.replace(
    /onChange\s*:\s*(\w+)\s*,\s*onClear\s*:\s*(\w+)\s*,\s*onOutputFieldChange\s*:\s*(\w+)\s*,\s*onSyncDataDetail\s*:\s*(\w+)\s*\}\s*,\s*null\s*,\s*8\s*,\s*\[[^\]]*\]/g,
    'onChange:$1,onClear:$2,onOutputFieldChange:$3,onSyncDataDetail:$4},null,16 /* bklog: keep result-preview listeners */',
  );
}

function patchResultPreviewAttrForward(code) {
  // Webpack 压缩：setup(t){var n=(0,e.useAttrs)(),r=Ey(),o=V();return function(...){...createVNode)(ek,mergeProps({...},toHandlers(unref(r))),null,16,[data])}
  // Vite 预构建会插入空格/换行，用宽松匹配。
  const pattern =
    /setup\(t\)\{var n=\(0,e\.useAttrs\)\(\),r=Ey\(\),o=V\(\);return function\(i,a\)\{return\(0,e\.openBlock\)\(\),\(0,e\.createElementBlock\)\("div",tk,\[\(0,e\.createVNode\)\(ek,\(0,e\.mergeProps\)\(/;

  // Also match prettier/esbuild spaced form from optimized deps
  const spaced =
    /setup\(t\)\{\s*var n=\(0,\s*e\.useAttrs\)\(\),\s*r=Ey\(\),\s*o=V\(\);\s*return function\(i,\s*a\)\{\s*return\(0,\s*e\.openBlock\)\(\),\s*\(0,\s*e\.createElementBlock\)\("div",\s*tk,\s*\[\(0,\s*e\.createVNode\)\(ek,\s*\(0,\s*e\.mergeProps\)\(/;

  const inject =
    'setup(t){var n=(0,e.useAttrs)(),r=Ey(),o=V();return function(i,a){' +
    'var __bklogInst=(0,e.getCurrentInstance)(),__bklogL={},__bklogP=__bklogInst&&__bklogInst.vnode&&__bklogInst.vnode.props||{};' +
    'Object.keys(__bklogP).forEach(function(k){if(k.startsWith("on")&&typeof __bklogP[k]==="function")__bklogL[k]=__bklogP[k];});' +
    'return(0,e.openBlock)(),(0,e.createElementBlock)("div",tk,[(0,e.createVNode)(ek,(0,e.mergeProps)(';

  const injectSpaced =
    'setup(t){ var n=(0, e.useAttrs)(), r=Ey(), o=V(); return function(i, a){ ' +
    'var __bklogInst=(0, e.getCurrentInstance)(), __bklogL={}, __bklogP=__bklogInst&&__bklogInst.vnode&&__bklogInst.vnode.props||{}; ' +
    'Object.keys(__bklogP).forEach(function(k){ if(k.startsWith("on")&&typeof __bklogP[k]==="function") __bklogL[k]=__bklogP[k]; }); ' +
    'return(0, e.openBlock)(), (0, e.createElementBlock)("div", tk, [(0, e.createVNode)(ek, (0, e.mergeProps)(';

  let next = code;
  if (pattern.test(next)) {
    next = next.replace(pattern, inject);
  } else if (spaced.test(next)) {
    next = next.replace(spaced, injectSpaced);
  }

  // mergeProps({data}, toHandlers(r)), null, 16, [data...]
  // → mergeProps({data}, toHandlers(r), __bklogL), null, 16
  // 注意 toHandlers(...) 后还有 mergeProps 的闭合 ')'。
  next = next.replace(
    /(\(0,\s*e\.toHandlers\)\(\(0,\s*e\.unref\)\(r\)\))\),\s*null,\s*16,\s*\["container-filter-list"[^\]]*\]/g,
    '$1, __bklogL), null, 16 /* bklog: forward result-preview listeners */',
  );
  next = next.replace(
    /(\(0,e\.toHandlers\)\(\(0,e\.unref\)\(r\)\))\),null,16,\["container-filter-list"[^\]]*\]/g,
    '$1,__bklogL),null,16 /* bklog: forward result-preview listeners */',
  );

  return next;
}

function patchIpSelectorVue3(code) {
  if (!code.includes('onClear') || !code.includes('set-template-list')) {
    return code;
  }
  return patchResultPreviewAttrForward(patchResultPreviewCreateBlock(code));
}

function patchModule(id, code) {
  const path = String(id).replaceAll('\\', '/');
  if (!path.includes('@blueking/ip-selector-vue3') || !path.includes('/dist/index')) {
    return null;
  }
  if (!/\.(?:m?js|cjs)(?:\?|$)/.test(path) && !path.endsWith('/dist/index.js')) {
    return null;
  }
  const next = patchIpSelectorVue3(code);
  return next === code ? null : next;
}

export function ipSelectorVue3PatchesVitePlugin() {
  return {
    name: 'ip-selector-vue3-patches',
    enforce: 'pre',
    transform(code, id) {
      const next = patchModule(id, code);
      return next ? { code: next, map: null } : undefined;
    },
  };
}

export function ipSelectorVue3PatchesEsbuildPlugin() {
  return {
    name: 'ip-selector-vue3-patches',
    setup(build) {
      build.onLoad({ filter: /@blueking\+ip-selector-vue3|@blueking\/ip-selector-vue3/ }, async args => {
        if (!/dist[/\\]index\.(?:m?js|cjs)$/.test(args.path)) return null;
        const { readFile } = await import('node:fs/promises');
        const source = await readFile(args.path, 'utf8');
        const next = patchModule(args.path, source);
        if (!next) return null;
        return { contents: next, loader: 'js' };
      });
    },
  };
}
