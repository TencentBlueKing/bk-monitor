/* Copyright (C) 2021 THL A29 Limited, a Tencent company, MIT License. */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, writeFileSync, cpSync, rmSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { tmpdir } from 'node:os';
import { resolve } from 'node:path';
import { rewriteLegacyEntry } from '../tools/legacy-static-entry.mjs';
import { verifyLegacyDeployment } from '../tools/verify-legacy-deployment.mjs';
test('deployment verification rejects missing SPA-fallback or modified sealed V1 files', () => {
  const root = mkdtempSync(resolve(tmpdir(), 'bklog-legacy-delivery-'));
  try {
    const expected = resolve(root, 'source'),
      output = resolve(root, 'dist'),
      deployed = resolve(output, 'legacy-v1');
    mkdirSync(resolve(expected, 'assets'), { recursive: true });
    const entries = [
      ['main.js', 'sealed script'],
      ['main.css', 'sealed style'],
    ];
    for (const [name, content] of entries) writeFileSync(resolve(expected, 'assets', name), content);
    writeFileSync(resolve(expected, 'index.html'), '<div id="app"></div><script src="./host.js"></script>');
    writeFileSync(resolve(expected, 'host.js'), '/* versioned same-origin host */');
    writeFileSync(
      resolve(expected, 'sealed-manifest.json'),
      JSON.stringify({
        hostReady: false,
        entry: { entryJs: 'main.js', entryCss: 'main.css' },
        files: entries.map(([path, content]) => ({ path, sha256: createHash('sha256').update(content).digest('hex') })),
      }),
    );
    assert.throws(() => verifyLegacyDeployment(output, expected), /Missing/);
    cpSync(expected, deployed, { recursive: true });
    assert.deepEqual(verifyLegacyDeployment(output, expected), {
      status: 'STATIC_DELIVERY_VERIFIED',
      files: 2,
      runtimeAccepted: false,
    });
    writeFileSync(resolve(deployed, 'index.html'), '<title>Vue3</title>');
    assert.throws(() => verifyLegacyDeployment(output, expected), /differs/);
    cpSync(expected, deployed, { recursive: true });
    writeFileSync(resolve(deployed, 'assets/main.js'), 'changed');
    assert.throws(() => verifyLegacyDeployment(output, expected), /Missing or changed/);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test('legacy directory entry is served before SPA fallback, including deployment subpaths', () => {
  assert.equal(rewriteLegacyEntry('/legacy-v1/'), '/legacy-v1/index.html');
  assert.equal(rewriteLegacyEntry('/logs/legacy-v1/?fixture=1', '/logs/'), '/logs/legacy-v1/index.html?fixture=1');
  assert.equal(rewriteLegacyEntry('/legacy-v1/host.js'), '/legacy-v1/host.js');
  assert.equal(rewriteLegacyEntry('/retrieve/900101'), '/retrieve/900101');
});
