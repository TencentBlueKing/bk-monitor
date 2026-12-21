/* Copyright (C) 2026 Tencent. BlueKing PaaS, MIT License. */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { tmpdir } from 'node:os';
import { auditThirdPartyBoundary } from '../tools/third-party-boundary-audit.mjs';

test('boundary audit accepts approved Vue3 SDK entries and frozen debt owners', () => {
  const root = mkdtempSync(resolve(tmpdir(), 'bklog-third-party-boundary-'));
  try {
    mkdirSync(resolve(root, 'shared/ui/user-selector'), { recursive: true });
    mkdirSync(resolve(root, 'shared/types'), { recursive: true });
    mkdirSync(resolve(root, 'features/retrieval/workspace/monitor'), { recursive: true });
    writeFileSync(resolve(root, 'shared/ui/user-selector/index.tsx'), `import Selector from '@blueking/bk-user-selector';`);
    writeFileSync(resolve(root, 'shared/types/global-controls.d.ts'), `import type { bkTable } from 'bk-magic-vue';`);
    writeFileSync(resolve(root, 'features/retrieval/workspace/monitor/trace.ts'), `Vue.component('BkTable', Table);`);
    writeFileSync(resolve(root, 'component-lookup.ts'), `app.component('bk-table-column');`);
    const report = auditThirdPartyBoundary(root);
    assert.equal(report.status, 'FROZEN_WITH_TRACKED_DEBT');
    assert.equal(report.counts.violations, 0);
    assert.equal(report.counts.trackedDebt, 2);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test('boundary audit rejects Vue2 SDK entries, direct old UI packages, and new global registrations', () => {
  const root = mkdtempSync(resolve(tmpdir(), 'bklog-third-party-boundary-'));
  try {
    mkdirSync(resolve(root, 'shared/ui/user-selector'), { recursive: true });
    mkdirSync(resolve(root, 'features/example'), { recursive: true });
    writeFileSync(resolve(root, 'shared/ui/user-selector/index.tsx'), `import Selector from '@blueking/bk-user-selector/vue2';`);
    writeFileSync(resolve(root, 'features/example/page.tsx'), `import { Button } from 'bkui-vue'; app.component('BkTable', Table);`);
    const report = auditThirdPartyBoundary(root);
    assert.equal(report.status, 'FAILED');
    assert.deepEqual(
      report.violations.map(item => item.reason).sort(),
      [
        'bk-user-selector must use its Vue3 boundary',
        'direct old UI package import is forbidden',
        'legacy global registration is outside its frozen owner',
      ],
    );
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});
