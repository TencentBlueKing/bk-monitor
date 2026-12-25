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

import { nativeFixtureDependencies } from './native-state-fixture.mjs';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import ts from 'typescript';
/** Execute the real TS module under the same Node version used by pnpm/CI. */
export function loadTypeScript(file, dependencies = {}, compilerOptions = {}) {
  dependencies = nativeFixtureDependencies(dependencies);
  const require = createRequire(file);
  // JSX emitted by this Vue3 test compiler must use its own runtime, including when reading V2 source.
  const compilerRequire = createRequire(new URL('../../package.json', import.meta.url));
  const source = readFileSync(file, 'utf8');
  const { outputText, diagnostics } = ts.transpileModule(source, { reportDiagnostics: true, compilerOptions: {
    module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, esModuleInterop: true, ...compilerOptions,
  } });
  const errors = diagnostics?.filter(item => item.category === ts.DiagnosticCategory.Error) ?? [];
  if (errors.length) throw new Error(ts.formatDiagnosticsWithColorAndContext(errors, { getCanonicalFileName: name => name, getCurrentDirectory: () => process.cwd(), getNewLine: () => '\n' }));
  const exports = {};
  new Function('exports', 'require', outputText)(exports, id => {
    if (id in dependencies) return dependencies[id];
    if (/\.(scss|css)$/.test(id)) return {};
    if (id === '@/platform/http/permission' || id === '@/shared/lib/permission-actions') {
      return loadTypeScript(new URL(`../../src/${id.slice(2)}.ts`, import.meta.url), dependencies);
    }
    if (id === '@/shared/utils/runtime-flags') return loadTypeScript(new URL('../../src/shared/utils/runtime-flags.ts', import.meta.url));
    if (id === '@/shared/ui/form/feedback') return loadTypeScript(new URL('../../src/shared/ui/form/feedback.ts', import.meta.url), dependencies);
    if (id === './list-skeleton' || id === '@/shared/ui/loading/list-skeleton') return loadTypeScript(new URL('../../src/shared/ui/loading/list-skeleton.ts', import.meta.url), dependencies);
    if (id === '@/platform/compat/native-sdk-vue') return loadTypeScript(new URL('../../src/platform/compat/native-sdk-vue.ts', import.meta.url), { ...dependencies, '@vue/compat': compilerRequire('vue') });
    if (id === '@/shared/directives/log-tooltip') return loadTypeScript(new URL('../../src/shared/directives/log-tooltip.ts', import.meta.url), dependencies);
    if (id === './log-popup') return loadTypeScript(new URL('../../src/shared/directives/log-popup.ts', import.meta.url), dependencies);
    if (id === './presence' || id === '@/shared/ui/loading/presence') return loadTypeScript(new URL('../../src/shared/ui/loading/presence.ts', import.meta.url), dependencies);
    if (id === './skeleton' || id === '@/shared/ui/loading/skeleton') return loadTypeScript(new URL('../../src/shared/ui/loading/skeleton.ts', import.meta.url), dependencies);
    if (id === '@/shared/global/dropdown-width') return loadTypeScript(new URL('../../src/shared/global/dropdown-width.ts', import.meta.url), dependencies);
    if (id === '@/shared/ui/loading/native') {
      return loadTypeScript(new URL('../../src/shared/ui/loading/native.ts', import.meta.url), {
        ...dependencies,
        './skeleton': loadTypeScript(new URL('../../src/shared/ui/loading/skeleton.ts', import.meta.url), dependencies),
        'lodash-es': { isEqual: compilerRequire('lodash').isEqual },
      });
    }
    return id === 'vue/jsx-runtime' ? compilerRequire(id) : require(id);
  });
  return exports;
}
