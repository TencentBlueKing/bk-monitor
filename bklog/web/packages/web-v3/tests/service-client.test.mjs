/* Copyright (C) 2021 THL A29 Limited, a Tencent company.
 * 蓝鲸智云PaaS平台 (BlueKing PaaS), MIT License. */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import ts from 'typescript';
const source = readFileSync(new URL('../src/platform/services/runtime/service-client.ts', import.meta.url), 'utf8');
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext } });
const { createServices, defineEndpoint, installServiceTransport } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`);

test('named services preserve endpoint identity, request envelopes and cancellation options', async () => {
  const descriptor = { url: '/search/index_set/:index_set_id/search/', method: 'post' };
  assert.equal(defineEndpoint(descriptor), descriptor);
  const calls = [];
  const response = { result: true, code: 0, data: { hits: [] } };
  const client = { request(...args) { calls.push(args); return Promise.resolve(response); } };
  const services = createServices({ retrieve: { search: descriptor }, collect: { create: { url: '/collect/', method: 'post' } } }, () => client);
  const options = { params: { index_set_id: 900102 }, query: { space_uid: 'fixture' }, data: { keyword: 'status:200' } };
  const config = { requestId: 'fixture-query', cancelPrevious: true, headers: { 'X-Bk-Space-Uid': 'fixture' } };
  assert.equal(await services.retrieve.search(options, config), response);
  assert.deepEqual(calls[0], ['retrieve/search', options, config]);
  assert.equal(calls[0][1], options);
  assert.equal(calls[0][2], config);
  await services.collect.create();
  assert.equal(calls[1][0], 'collect/create');
  assert.equal(services.retrieve.missing, undefined);
  assert.ok(Object.isFrozen(services));
  assert.ok(Object.isFrozen(services.retrieve));
});

test('transport injection is lazy and propagates the original failure', async () => {
  const services = createServices({ retrieval: { query: { url: '/query/' } } });
  assert.throws(() => services.retrieval.query(), /not been initialized/);
  const failure = new Error('request cancelled');
  installServiceTransport({ request() { return Promise.reject(failure); } });
  await assert.rejects(services.retrieval.query(), error => error === failure);
});
