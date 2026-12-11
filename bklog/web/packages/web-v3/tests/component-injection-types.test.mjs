/* Copyright (C) 2021 THL A29 Limited, a Tencent company, MIT License. */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { fileURLToPath } from 'node:url';
import ts from 'typescript';

test('public Vue component injections expose the installed typed translator and Services instance', () => {
  const root = fileURLToPath(new URL('../', import.meta.url));
  const fixture = fileURLToPath(new URL('./.component-injections.contract.ts', import.meta.url));
  const source = `
    import { defineComponent, type ComponentCustomProperties } from 'vue';
    import type { ApplicationServices } from '@/platform/services';
    type Assert<T extends true> = T;
    type IsAny<T> = 0 extends (1 & T) ? true : false;
    type TranslatorHasType = Assert<IsAny<ComponentCustomProperties['$t']> extends false ? true : false>;
    type ServicesHaveType = Assert<IsAny<ComponentCustomProperties['$services']> extends false ? true : false>;
    export default defineComponent({ methods: { checkInstalledProperties() {
      const translated: string = this.$t('检索');
      const services: ApplicationServices = this.$services;
      // @ts-expect-error translation keys must be strings
      this.$t(123);
      // @ts-expect-error service module names must come from registered definitions
      this.$services.nonexistentService;
      return { translated, services };
    } } });
  `;
  const config = ts.readConfigFile(root + 'tsconfig.json', ts.sys.readFile);
  const parsed = ts.parseJsonConfigFileContent(config.config, ts.sys, root);
  const host = ts.createCompilerHost(parsed.options);
  const originalRead = host.readFile.bind(host),
    originalExists = host.fileExists.bind(host);
  host.readFile = path => (path === fixture ? source : originalRead(path));
  host.fileExists = path => path === fixture || originalExists(path);
  const program = ts.createProgram(
    [fixture, ...parsed.fileNames.filter(path => path.endsWith('.d.ts'))],
    parsed.options,
    host,
  );
  const diagnostics = program.getSemanticDiagnostics(program.getSourceFile(fixture));
  assert.deepEqual(
    diagnostics.map(d => ts.flattenDiagnosticMessageText(d.messageText, '\n')),
    [],
  );
});
