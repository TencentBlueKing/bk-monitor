<!--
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
-->
<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { Button as TButton } from 'tdesign-vue-next';
import { storageHealthService } from '@/platform/persistence/services/storage-health.service';
import {
  diagnoseIndexedDB,
  getStorageChecks,
  getStorageSteps,
  inspectStorageEnvironment,
  type IndexedDBFailure,
} from '@/platform/persistence/utils/indexeddb-diagnostic';
import useLocale from '@/shared/composables/use-locale';

const props = defineProps<{ failure?: IndexedDBFailure; message: string }>();
const emit = defineEmits<{ retry: [] }>();
const { t } = useLocale();
const environment = ref(inspectStorageEnvironment());
const result = ref<Awaited<ReturnType<typeof storageHealthService.diagnoseSearchStorage>>>();
const checks = computed(() => getStorageChecks(environment.value, result.value));
const diagnostic = computed(() => result.value?.failure ?? props.failure ?? diagnoseIndexedDB(props.message, 'open'));
const steps = computed(() => getStorageSteps(environment.value, diagnostic.value.category, result.value?.usage));
const groups = {
  storage: ['browser', 'api', 'open', 'transaction'],
  environment: ['secure', 'page', 'usage'],
} as const;
const failed = (value: string) => ['failed', 'denied', 'unavailable', 'missing'].includes(value);
function checkState(value: string) {
  if (failed(value)) return 'failed';
  if (['available', 'supported', 'passed', 'secure'].includes(value)) return 'passed';
  if (value === 'checking') return 'checking';
  if (value === 'unknown' || value === 'skipped') return 'neutral';
  return 'info';
}
const failedCheck = computed(() => groups.storage.find(key => failed(checks.value[key])));
const showMore = ref(false);
const state = computed(() => !result.value ? 'checking' : result.value.failure ? 'failed' : 'passed');
const title = computed(() => {
  if (!result.value) return t('indexeddb_checking');
  if (!result.value.failure) return t('indexeddb_ready');
  return t(`indexeddb_reason_${diagnostic.value.category.replace('-', '_')}`);
});
const outcome = computed(() => {
  const key = failedCheck.value;
  if (!result.value || !key) return t(`indexeddb_status_${state.value}`);
  return `${t(`indexeddb_check_${key}`)} · ${t(`indexeddb_status_${checks.value[key]}`)}`;
});

let generation = 0;
async function check(retry: boolean) {
  if (retry && !result.value) return;
  generation += 1;
  const current = generation;
  showMore.value = false;
  result.value = undefined;
  environment.value = inspectStorageEnvironment();
  const next = await storageHealthService.diagnoseSearchStorage(retry);
  if (current !== generation) return;
  result.value = next;
  if (retry && !next.failure) emit('retry');
}
watch(() => [props.failure, props.message], () => check(false), { immediate: true });
onBeforeUnmount(() => { generation += 1; });
</script>

<template>
  <section class="indexeddb-guide" data-testid="indexeddb-guide" :aria-label="t('indexeddb_title')">
    <div class="diagnosis">
      <svg class="storage-symbol" viewBox="0 0 56 56" fill="none" aria-hidden="true">
        <path d="M5 12v28a19 7 0 0 0 38 0V12" fill="var(--bk-color-brand-07)" />
        <path d="M5 25v15a19 7 0 0 0 38 0V25a19 7 0 0 1-38 0" fill="var(--bk-color-brand-06)" />
        <g stroke="currentColor" stroke-width="2">
          <ellipse cx="24" cy="12" rx="19" ry="7" fill="var(--bk-color-brand-06)" />
          <path d="M5 12v28a19 7 0 0 0 38 0V12M5 26a19 7 0 0 0 38 0" />
        </g>
        <circle cx="12" cy="24" r="1.6" fill="currentColor" />
        <circle cx="12" cy="38" r="1.6" fill="currentColor" />
        <circle cx="42" cy="41" r="12" :class="state" stroke="var(--bklog-surface)" stroke-width="2.5" />
        <path v-if="state === 'passed'" d="m37 41 3 3 6-7" />
        <path v-else-if="state === 'checking'" d="M42 35v6l4 2" />
        <path v-else d="M42 35.5v6M42 46v.2" />
      </svg>
      <div class="resolution">
        <div role="status">
          <h2>{{ title }}</h2>
          <p v-if="result">{{ result.failure ? t(`indexeddb_hint_${steps[0]}`) : t('indexeddb_probe_passed') }}</p>
        </div>
        <div class="actions">
          <TButton theme="primary" :loading="!result" :disabled="!result" @click="check(true)">
            {{ t('indexeddb_retry') }}
          </TButton>
          <button v-if="result" type="button" class="more-help" :aria-expanded="showMore" @click="showMore = !showMore">
            {{ t('indexeddb_manual') }}<i class="chevron" aria-hidden="true" />
          </button>
        </div>
        <ul v-if="showMore" class="suggestions">
          <li v-for="step in steps.slice(result?.failure ? 1 : 0)" :key="step">
            <strong>{{ t(`indexeddb_step_${step}`) }}</strong>
            <p>{{ t(`indexeddb_hint_${step}`) }}</p>
          </li>
        </ul>
      </div>
    </div>
    <details>
      <summary>
        <span>{{ t('indexeddb_auto') }}</span>
        <span class="outcome" :class="state">
          {{ outcome }}
          <i class="mark" aria-hidden="true" />
        </span>
        <i class="chevron" aria-hidden="true" />
      </summary>
      <div class="check-groups">
        <section v-for="(keys, group) in groups" :key="group" class="check-card">
          <h3>{{ t(`indexeddb_group_${group}`) }}</h3>
          <dl>
            <div v-for="key in keys" :key="key">
              <dt>{{ t(`indexeddb_check_${key}`) }}</dt>
              <dd :class="checkState(checks[key])">
                {{ checks[key].endsWith('%') ? checks[key] : t(`indexeddb_status_${checks[key]}`) }}
                <i class="mark" aria-hidden="true" />
              </dd>
            </div>
          </dl>
        </section>
      </div>
    </details>
  </section>
</template>

<style scoped lang="scss">
.indexeddb-guide {
  container-type: inline-size;
  box-sizing: border-box;
  width: 100%;
  max-width: 696px;
  min-width: 0;
  margin: 0 auto;
  padding: var(--bklog-space-32) var(--bklog-space-16);
  overflow: auto;
  color: var(--bk-text-body);
  font-size: var(--bklog-font-body);
  line-height: var(--bklog-line-height-body);
  text-align: start;
  white-space: normal;
  overflow-wrap: anywhere;
  cursor: default;

  .diagnosis {
    display: grid;
    grid-template-columns: auto minmax(0, 1fr);
    gap: var(--bklog-space-16);
  }

  .storage-symbol {
    width: 56px;
    height: 56px;
    color: var(--bklog-brand-primary);

    circle.failed { fill: var(--bk-color-warning-02); }
    circle.checking { fill: var(--bklog-brand-primary); }
    circle.passed { fill: var(--bk-color-success-02); }
    > path:last-child { stroke: var(--bk-text-reverse); stroke-width: 2.5; stroke-linecap: round; stroke-linejoin: round; }
  }

  .actions, .more-help, summary, .outcome, dd {
    display: flex;
    align-items: center;
    gap: var(--bklog-space-8);
  }

  .actions {
    flex-wrap: wrap;
    gap: var(--bklog-space-8) var(--bklog-space-20);
    margin-top: var(--bklog-space-16);
  }

  .more-help, summary {
    cursor: pointer;
    &:hover { color: var(--bk-color-brand-01); }
    &:focus-visible { outline: 2px solid var(--bklog-brand-primary); outline-offset: -2px; }
  }

  .more-help {
    padding: var(--bklog-space-4) 0;
    color: var(--bklog-brand-primary);
    font: inherit;
    background: none;
    border: none;
  }

  .chevron {
    flex: none;
    width: 7px;
    height: 7px;
    margin: 0 var(--bklog-space-2);
    border: solid currentColor;
    border-width: 0 1.5px 1.5px 0;
    transform: translateY(-2px) rotate(45deg);
  }

  [aria-expanded='true'] .chevron, details[open] .chevron {
    transform: translateY(2px) rotate(225deg);
  }

  h2, h3, strong {
    margin: 0;
    font-weight: 500;
    color: var(--bk-text-strong);
  }

  h2 { font-size: var(--bklog-font-large); line-height: var(--bklog-space-24); }
  h3, strong { font-size: var(--bklog-font-special); }
  p { margin: var(--bklog-space-4) 0 0; font-size: var(--bklog-font-special); line-height: var(--bklog-line-height-action); }
  .suggestions { margin: 0; padding: 0; list-style: none; }
  li { margin-top: var(--bklog-space-12); }

  details {
    margin-top: var(--bklog-space-20);
    border: 1px solid var(--bk-border-strong);
    border-radius: var(--bklog-panel-radius);
    overflow: hidden;
  }

  summary {
    padding: var(--bklog-space-12) var(--bklog-space-16);
    background: var(--bk-bg-weak);
    list-style: none;
    &::-webkit-details-marker { display: none; }
    > span:first-child { font-weight: 500; }
  }

  .outcome { margin-inline-start: auto; text-align: end; }
  @container (max-width: 440px) {
    .diagnosis { gap: var(--bklog-space-12); }
    .storage-symbol { width: 40px; height: 40px; }
    summary {
      display: grid;
      grid-template-columns: minmax(0, 1fr) auto;
      row-gap: var(--bklog-space-4);
    }
    summary .chevron { grid-area: 1 / 2 / 3; }
    .outcome { grid-column: 1; }
  }
  .check-groups {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(min(100%, 260px), 1fr));
    gap: var(--bklog-space-12);
    padding: 0 var(--bklog-space-12) var(--bklog-space-12);
    background: var(--bk-bg-weak);
  }

  .check-card {
    padding: var(--bklog-space-12) var(--bklog-space-16);
    border: 1px solid var(--bk-border-weak);
    border-radius: var(--bklog-panel-radius);
    background: var(--bklog-surface);

    h3 {
      padding-bottom: var(--bklog-space-8);
      border-bottom: 1px solid var(--bk-border-weak);
    }
  }

  dl, dd { margin: 0; }
  dl > div { display: flex; align-items: center; justify-content: space-between; gap: var(--bklog-space-12); margin-top: var(--bklog-space-8); }
  dd { flex: none; max-width: 52%; text-align: end; }
  .failed { color: var(--bk-color-danger-01); }
  .mark {
    display: inline-grid;
    flex: none;
    place-items: center;
    width: 14px;
    height: 14px;
    border-radius: 50%;
    color: var(--bk-text-reverse);
    font-style: normal;
    font-weight: 500;
    line-height: 1;
    background: var(--bk-text-caption);
  }
  .neutral .mark::before { content: '−'; }
  .checking .mark::before { content: '···'; }
  .info .mark {
    background: var(--bklog-brand-primary);
    &::before { content: 'i'; }
  }
  .passed .mark {
    background: var(--bk-color-success-02);
    &::before {
      content: '';
      width: 7px;
      height: 4px;
      border: solid var(--bk-text-reverse);
      border-width: 0 0 1.5px 1.5px;
      transform: translateY(-1px) rotate(-45deg);
    }
  }
  .failed .mark {
    background: var(--bk-color-danger-02);
    &::before, &::after {
      content: '';
      grid-area: 1 / 1;
      width: 8px;
      height: 1.5px;
      background: var(--bk-text-reverse);
      border: none;
      transform: rotate(45deg);
    }
    &::after { transform: rotate(-45deg); }
  }
}
</style>
