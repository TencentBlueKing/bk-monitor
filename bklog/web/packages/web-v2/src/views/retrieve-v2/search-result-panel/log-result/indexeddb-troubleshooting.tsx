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
import { defineComponent, onBeforeUnmount, ref, watch, type PropType } from 'vue';

import useLocale from '@/hooks/use-locale';
import { storageHealthService } from '@/storage/services/storage-health.service';
import {
  diagnoseIndexedDB,
  getStorageChecks,
  getStorageSteps,
  inspectStorageEnvironment,
  type IndexedDBFailure,
} from '@/storage/utils/indexeddb-diagnostic';

import './indexeddb-troubleshooting.scss';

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

const labels: Record<string, string> = {
  title: 'IndexedDB 检测',
  reason_unsupported: '当前页面无法使用 IndexedDB',
  reason_restricted: '浏览器已限制此站点存储日志',
  reason_quota: '日志写入失败，存储空间可能不足',
  reason_blocked: '本地数据库升级受阻',
  reason_open_failed: '无法连接本地数据库',
  reason_unknown: '无法读写本次检索结果',
  checking: '正在检测浏览器存储…',
  ready: '浏览器存储读写检测已通过',
  group_storage: '存储能力',
  group_environment: '运行环境',
  retry: '重新检测并查询',
  probe_passed: '上次日志加载失败。本次仅验证了少量数据的读写，请重新查询以加载日志。',
  auto: 'IndexedDB 检测详情',
  check_browser: '浏览器支持',
  check_api: 'IndexedDB API',
  check_secure: '安全上下文',
  check_page: '页面环境',
  check_open: '数据库连接',
  check_transaction: '读写与删除',
  check_usage: '站点配额用量（估算）',
  status_supported: '支持',
  status_missing: '未检测到支持',
  status_denied: '访问受限',
  status_unavailable: '接口不可用',
  status_available: '接口可用',
  status_secure: '是',
  status_insecure: '否',
  status_embedded: '嵌入页面',
  status_standalone: '独立页面',
  status_unknown: '无法检测',
  status_skipped: '未执行',
  status_checking: '检测中…',
  status_failed: '未通过',
  status_passed: '已通过',
  manual: '更多排查方法',
  step_reload: '重新连接',
  hint_reload: '浏览器接口已可用，但连接尚未恢复。请保存未提交的内容，刷新页面后重新查询。',
  step_frame: '嵌入限制',
  hint_frame: '在新标签页直接打开日志平台并重试。若独立页面正常，请联系管理员检查嵌入页的存储策略。',
  step_https: '访问地址',
  hint_https: '非安全上下文不一定会阻止 IndexedDB，但可能限制配额检测。如有 HTTPS 入口，请从该入口重试。',
  step_permissions: '站点权限',
  hint_permissions: '在普通窗口中打开浏览器设置，进入「隐私和安全 → 站点数据」，允许本站保存数据后刷新页面。',
  step_space: '可用空间',
  hint_space: '请检查系统磁盘剩余空间和浏览器中的站点数据用量。释放空间后，重新检测并查询。',
  step_tabs: '标签页占用',
  hint_tabs: '保存未提交的内容，关闭本站的其他标签页后重试。若仍失败，请重启浏览器并只打开此页面。',
  step_policy: '扩展与管理策略',
  hint_policy: '检查隐私扩展是否拦截本站存储。若设置由组织管理，请将检测详情提供给管理员。',
};

export default defineComponent({
  props: {
    failure: Object as PropType<IndexedDBFailure>,
    message: { type: String, required: true },
    retrySearch: { type: Function as PropType<() => void>, required: true },
  },
  setup(props) {
    const { t } = useLocale();
    const environment = ref(inspectStorageEnvironment());
    const result = ref<Awaited<ReturnType<typeof storageHealthService.diagnoseSearchStorage>>>();
    const showMore = ref(false);
    let generation = 0;

    const check = async (retry: boolean) => {
      if (retry && !result.value) return;
      generation += 1;
      const current = generation;
      showMore.value = false;
      result.value = undefined;
      environment.value = inspectStorageEnvironment();
      const next = await storageHealthService.diagnoseSearchStorage(retry);
      if (generation !== current) return;
      result.value = next;
      if (retry && !next.failure) props.retrySearch();
    };
    watch(
      () => [props.failure, props.message],
      () => check(false),
      { immediate: true },
    );
    onBeforeUnmount(() => {
      generation += 1;
    });

    return () => {
      const diagnostic = result.value?.failure ?? props.failure ?? diagnoseIndexedDB(props.message, 'open');
      const checks = getStorageChecks(environment.value, result.value);
      const steps = getStorageSteps(environment.value, diagnostic.category, result.value?.usage);
      const failedCheck = groups.storage.find(key => failed(checks[key]));
      const state = !result.value ? 'checking' : result.value.failure ? 'failed' : 'passed';
      const title = !result.value
        ? labels.checking
        : result.value.failure
          ? labels[`reason_${diagnostic.category.replace('-', '_')}`]
          : labels.ready;
      const outcome =
        failedCheck && result.value
          ? `${t(labels[`check_${failedCheck}`])} · ${t(labels[`status_${checks[failedCheck]}`])}`
          : t(labels[`status_${state}`]);
      return (
        <section
          class='bklog-indexeddb-guide'
          aria-label={t(labels.title)}
          data-testid='indexeddb-guide'
        >
          <div class='diagnosis'>
            <svg
              class='storage-symbol'
              viewBox='0 0 56 56'
              fill='none'
              aria-hidden='true'
            >
              <path
                d='M5 12v28a19 7 0 0 0 38 0V12'
                fill='#f0f5ff'
              />
              <path
                d='M5 25v15a19 7 0 0 0 38 0V25a19 7 0 0 1-38 0'
                fill='#e1ecff'
              />
              <g
                stroke='currentColor'
                stroke-width='2'
              >
                <ellipse
                  cx='24'
                  cy='12'
                  rx='19'
                  ry='7'
                  fill='#e1ecff'
                />
                <path d='M5 12v28a19 7 0 0 0 38 0V12M5 26a19 7 0 0 0 38 0' />
              </g>
              <circle
                cx='12'
                cy='24'
                r='1.6'
                fill='currentColor'
              />
              <circle
                cx='12'
                cy='38'
                r='1.6'
                fill='currentColor'
              />
              <circle
                cx='42'
                cy='41'
                r='12'
                class={state}
                stroke='white'
                stroke-width='2.5'
              />
              <path
                d={
                  state === 'passed' ? 'm37 41 3 3 6-7' : state === 'checking' ? 'M42 35v6l4 2' : 'M42 35.5v6M42 46v.2'
                }
              />
            </svg>
            <div class='resolution'>
              <div role='status'>
                <h2>{t(title)}</h2>
                {result.value && <p>{t(result.value.failure ? labels[`hint_${steps[0]}`] : labels.probe_passed)}</p>}
              </div>
              <div class='actions'>
                <bk-button
                  disabled={!result.value}
                  loading={!result.value}
                  theme='primary'
                  onClick={() => check(true)}
                >
                  {t(labels.retry)}
                </bk-button>
                {result.value && (
                  <button
                    class='more-help'
                    aria-expanded={String(showMore.value)}
                    type='button'
                    onClick={() => {
                      showMore.value = !showMore.value;
                    }}
                  >
                    {t(labels.manual)}
                    <i
                      class='chevron'
                      aria-hidden='true'
                    />
                  </button>
                )}
              </div>
              {showMore.value && (
                <ul class='suggestions'>
                  {steps.slice(result.value?.failure ? 1 : 0).map(step => (
                    <li key={step}>
                      <strong>{t(labels[`step_${step}`])}</strong>
                      <p>{t(labels[`hint_${step}`])}</p>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>
          <details>
            <summary>
              <span>{t(labels.auto)}</span>
              <span class={['outcome', state]}>
                {outcome}
                <i
                  class='mark'
                  aria-hidden='true'
                />
              </span>
              <i
                class='chevron'
                aria-hidden='true'
              />
            </summary>
            <div class='check-groups'>
              {Object.entries(groups).map(([group, keys]) => (
                <section
                  key={group}
                  class='check-card'
                >
                  <h3>{t(labels[`group_${group}`])}</h3>
                  <dl>
                    {keys.map(key => (
                      <div key={key}>
                        <dt>{t(labels[`check_${key}`])}</dt>
                        <dd class={checkState(checks[key])}>
                          {checks[key].endsWith('%') ? checks[key] : t(labels[`status_${checks[key]}`])}
                          <i
                            class='mark'
                            aria-hidden='true'
                          />
                        </dd>
                      </div>
                    ))}
                  </dl>
                </section>
              ))}
            </div>
          </details>
        </section>
      );
    };
  },
});
