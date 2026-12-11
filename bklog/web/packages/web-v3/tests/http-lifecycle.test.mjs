/* Copyright (C) 2021 THL A29 Limited, a Tencent company, MIT License. */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { loadTypeScript } from './helpers/load-typescript.mjs';
const { default: CachedPromise } = loadTypeScript(new URL('../src/platform/http/cached-promise.ts', import.meta.url));
const { default: RequestQueue } = loadTypeScript(new URL('../src/platform/http/request-queue.ts', import.meta.url));

test('request cache retains promise identity and the source selective/all deletion results', async () => {
  const cache = new CachedPromise();
  const first = Promise.resolve({ value: 1 });
  const second = Promise.resolve({ value: 2 });
  cache.set('a', first);
  cache.set('b', second);
  assert.equal(cache.get('a'), first);
  assert.deepEqual(cache.get(), [first, second]);
  assert.equal(cache.get('missing'), undefined);
  const selection = ['a', 'missing'];
  assert.equal(await cache.delete(selection), selection);
  assert.equal(cache.get('a'), undefined);
  assert.deepEqual(cache.get(), [second]);
  assert.deepEqual(await cache.delete(), ['b']);
  assert.deepEqual(cache.get(), []);
});

test('queue preserves duplicate entries, filter removal and selective route cancellation', async () => {
  const queue = new RequestQueue();
  const first = { requestId: 'a', cancelWhenRouteChange: true };
  const duplicate = { requestId: 'a', cancelWhenRouteChange: false };
  const other = { requestId: 'b', cancelWhenRouteChange: true };
  queue.set(first);
  queue.set(duplicate);
  queue.set(other);
  assert.deepEqual(queue.get('a'), [first, duplicate]);
  assert.deepEqual(queue.get('missing'), []);
  assert.equal(await queue.cancel('a'), 'a');
  assert.deepEqual(queue.get(), [other]);
  assert.deepEqual(await queue.cancel(), ['b']);
  assert.deepEqual(queue.get(), []);
  queue.set(first);
  queue.set(duplicate);
  queue.delete('a');
  assert.deepEqual(queue.get(), []);
});
