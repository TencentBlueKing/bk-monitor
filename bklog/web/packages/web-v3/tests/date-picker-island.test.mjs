import { test } from 'node:test';
import { mkdtempSync, mkdirSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { resolve } from 'node:path';
import { auditThirdPartyBoundary } from '../tools/third-party-boundary-audit.mjs';
import assert from 'node:assert/strict';
import { fileURLToPath } from 'node:url';
import { loadTypeScript } from './helpers/load-typescript.mjs';
const root = fileURLToPath(new URL('..', import.meta.url));

test('date-picker-js bundles without Vue, compatibility runtime or UI libraries', async () => {
  const { build } = await import('esbuild');
  const result = await build({ entryPoints: [resolve(root, 'src/platform/sdk/date-picker/native-entry.ts')],
    bundle: true, write: false, metafile: true, format: 'esm', platform: 'browser' });
  const inputs = Object.keys(result.metafile.inputs);
  assert.ok(inputs.some(path => path.includes('@blueking/date-picker-js/')));
  assert.ok(!inputs.some(path => /@vue|tdesign-vue-next|bkui-vue|@blueking\/date-picker\//.test(path)));
  assert.ok(result.outputFiles[0].text.includes('mountDatePicker'));
});

test('native JS bridge preserves controlled values, feedback, lifecycle and public methods', () => {
  const handlers = new Map(); const updates = []; let options; let mounted;
  let opened = 0, closed = 0, destroyed = 0, unsubscribed = 0;
  const { mountDatePicker } = loadTypeScript(new URL('../src/platform/sdk/date-picker/native-entry.ts', import.meta.url), {
    '@blueking/date-picker-js': { createDatePicker(host, initial) {
      mounted = host; options = initial;
      return {
        on(event, callback) { handlers.set(event, callback); return () => { handlers.delete(event); unsubscribed++; }; },
        update(value) { updates.push(value); },
        show() { opened++; }, hide() { closed++; }, destroy() { destroyed++; },
      };
    } },
  });
  const initial = { modelValue: ['now-15m', 'now'], behavior: 'simplicity', needTimezone: true,
    timezone: 'Asia/Shanghai', format: 'YYYY-MM-DD HH:mm:ss', maxDuration: 86400000 };
  const values = [], formats = [], timezones = []; const host = {};
  const handle = mountDatePicker(host, initial, {
    value: value => values.push(value),
    format: value => { assert.deepEqual(updates.at(-1), { format: value }); formats.push(value); },
    timezone: value => { assert.deepEqual(updates.at(-1), { timezone: value }); timezones.push(value); },
  });
  assert.equal(mounted, host);
  assert.deepEqual(options, { ...initial, enableFormatClick: true });
  assert.notEqual(options.modelValue, initial.modelValue);
  handlers.get('update:modelValue')([1000, 2000]);
  handlers.get('update:format')('x'); handlers.get('update:timezone')('UTC');
  assert.deepEqual(values, [[1000, 2000]]);
  assert.deepEqual(formats, ['x']); assert.deepEqual(timezones, ['UTC']);
  const next = { ...initial, modelValue: ['now-30m', 'now'], timezone: 'UTC' };
  handle.update(next);
  assert.deepEqual(updates.at(-1), next); assert.notEqual(updates.at(-1).modelValue, next.modelValue);
  handle.handleShowPanel(); handle.handleHidePanel();
  handle.destroy(); handle.destroy();
  const updateCount = updates.length;
  handle.handleShowPanel(); handle.handleHidePanel(); handle.update(initial);
  assert.equal(opened, 1); assert.equal(closed, 1); assert.equal(destroyed, 1);
  assert.equal(updates.length, updateCount); assert.equal(unsubscribed, 3); assert.equal(handlers.size, 0);
});

test('SDK Day.js preserves UTC calendar round trips in Shanghai and New York local time, in winter and summer', async () => {
  const sdk = await import('@blueking/date-picker-js');
  const oldTimezone = process.env.TZ;
  try {
    for (const local of ['Asia/Shanghai', 'America/New_York']) {
      process.env.TZ = local;
      for (const date of ['2025-01-02', '2025-07-02']) {
        for (const zone of ['UTC', 'Europe/London', 'Asia/Shanghai', 'America/New_York']) {
          const start = `${date} 09:30:00`;
          let value = [start, `${date} 10:30:00`];
          const expected = sdk.dayjs.tz(start, zone).valueOf();
          for (let i = 0; i < 3; i++) {
            const range = new sdk.DateRange(value, 'YYYY-MM-DD HH:mm:ss', zone);
            assert.equal(range.startDate.valueOf(), expected);
            assert.equal(range.startDate.format('YYYY-MM-DD HH:mm:ss'), start);
            const calendarValue = sdk.applySecondsOfDay(range.startDate.startOf('day'), 34200);
            assert.equal(calendarValue.valueOf(), expected);
            assert.equal(calendarValue.format('YYYY-MM-DD HH:mm:ss'), start);
            value = [range.startDate.format('YYYY-MM-DD HH:mm:ss'), range.endDate.format('YYYY-MM-DD HH:mm:ss')];
          }
        }
      }
    }
  } finally {
    if (oldTimezone === undefined) delete process.env.TZ; else process.env.TZ = oldTimezone;
  }
});

test('boundary allows the native entry and TimeRange styles but rejects direct business and legacy imports', () => {
  const root = mkdtempSync(resolve(tmpdir(), 'bklog-date-boundary-'));
  try {
    mkdirSync(resolve(root, 'platform/sdk/date-picker'), { recursive: true });
    mkdirSync(resolve(root, 'shared/ui/time-range'), { recursive: true });
    writeFileSync(resolve(root, 'shared/ui/time-range/time-range.tsx'), "import '@blueking/date-picker-js/style.css';");
    writeFileSync(
      resolve(root, 'platform/sdk/date-picker/native-entry.ts'),
      "import { createDatePicker } from '@blueking/date-picker-js';",
    );
    assert.equal(auditThirdPartyBoundary(root).counts.violations, 0);
    writeFileSync(resolve(root, 'business.ts'), "import { createDatePicker } from '@blueking/date-picker-js';");
    assert.equal(auditThirdPartyBoundary(root).counts.violations, 1);
    writeFileSync(
      resolve(root, 'platform/sdk/date-picker/native-entry.ts'),
      "import DatePicker from '@blueking/date-picker/vue2';",
    );
    writeFileSync(resolve(root, 'business.ts'), "import DatePicker from '@blueking/date-picker';");
    assert.equal(auditThirdPartyBoundary(root).counts.violations, 2);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});
