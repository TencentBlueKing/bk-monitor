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
import { computed, defineComponent, ref, type PropType } from 'vue';

import useLocale from '@/hooks/use-locale';
import { formatIndexedDBDiagnosticReport, getIndexedDBCategoryMetadata, storageHealthService } from '@/storage';
import { bkMessage } from 'bk-magic-vue';

import './indexeddb-troubleshooting.scss';

const CONSOLE_PROBE_COMMAND = "Boolean(window.indexedDB) && indexedDB.open('__bklog_probe__')";

const writeTextToClipboard = async (text: string) => {
  if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      // Fallback to textarea copy when Clipboard API is unavailable or denied.
    }
  }

  if (typeof document === 'undefined') {
    return false;
  }

  const textarea = document.createElement('textarea');
  textarea.value = text;
  textarea.setAttribute('readonly', 'true');
  textarea.style.position = 'fixed';
  textarea.style.top = '-9999px';
  textarea.style.left = '-9999px';
  document.body.appendChild(textarea);
  textarea.select();
  try {
    return document.execCommand('copy');
  } catch {
    return false;
  } finally {
    document.body.removeChild(textarea);
  }
};

export default defineComponent({
  name: 'IndexeddbTroubleshooting',
  props: {
    rawMessage: {
      type: String,
      default: '',
    },
    compact: {
      type: Boolean,
      default: false,
    },
    onRetry: {
      type: Function as PropType<() => void>,
      default: undefined,
    },
  },
  setup(props, { emit }) {
    const { $t } = useLocale();
    const rechecking = ref(false);
    const showDetails = ref(false);
    const diagnosticTick = ref(0);

    const diagnostic = computed(() => {
      void diagnosticTick.value;
      return storageHealthService.getIndexedDBDiagnostic();
    });

    const categoryMeta = computed(() => getIndexedDBCategoryMetadata(diagnostic.value.category));
    const diagnosticReport = computed(() => formatIndexedDBDiagnosticReport(diagnostic.value, props.rawMessage));

    const copyWithFeedback = async (text: string) => {
      const copied = await writeTextToClipboard(text);
      bkMessage({
        theme: copied ? 'success' : 'error',
        message: copied ? $t('复制成功') : $t('复制失败'),
      });
    };

    const handleRecheck = async () => {
      if (rechecking.value) {
        return;
      }

      rechecking.value = true;
      try {
        const usable = await storageHealthService.recheckIndexedDBUsable();
        diagnosticTick.value += 1;
        if (usable) {
          if (props.onRetry) {
            props.onRetry();
          } else {
            emit('retry');
          }
          return;
        }

        bkMessage({
          theme: 'warning',
          message: $t('当前浏览器 IndexedDB 仍不可用，请参考下方排查方案处理后重试'),
        });
      } finally {
        rechecking.value = false;
      }
    };

    const handleReload = () => {
      if (typeof window !== 'undefined') {
        window.location.reload();
      }
    };

    const handleCopyDiagnostic = () => {
      void copyWithFeedback(diagnosticReport.value);
    };

    const handleCopyProbeCommand = () => {
      void copyWithFeedback(CONSOLE_PROBE_COMMAND);
    };

    const renderStepList = () => {
      const priorityIndex = categoryMeta.value.priorityStepIndex;
      const steps = [
        {
          title: $t('检查无痕模式与站点存储权限'),
          items: [
            $t('确认未使用浏览器的无痕 / 隐私浏览窗口；部分浏览器在该模式下会禁止或限制 IndexedDB 写入。'),
            $t('点击地址栏左侧图标，检查「网站设置 → Cookie 和网站数据」，确认未阻止当前站点保存本地数据。'),
            $t('若页面通过 iframe 嵌入其他系统访问，请确认未拦截第三方 Cookie 与存储分区，或尝试在新标签页独立打开。'),
            $t('若启用了隐私保护、脚本拦截或广告过滤插件，可尝试对当前域名暂时关闭后重试。'),
          ],
        },
        {
          title: $t('清理站点缓存并检查配额与标签页'),
          items: [
            $t('确认本机磁盘可用空间充足，避免存储空间耗尽触发配额限制（QuotaExceededError）。'),
            $t('若同时打开了多个日志平台标签页，请关闭其余同源标签页后重试，避免触发数据库版本阻塞（BlockedError）。'),
            $t(
              '按 F12 打开开发者工具 → Application（应用）→ Storage（存储），清理站点数据（Clear site data）或删除 bklog-web-storage 数据库后刷新。',
            ),
          ],
        },
        {
          title: $t('控制台命令定位与浏览器核验'),
          items: [
            $t(
              '打开浏览器 Console（控制台），排查是否存在 [bklog-storage]、SecurityError、UnknownError 或 QuotaExceededError 等具体报错。',
            ),
            $t('在控制台执行下方检测命令，确认当前上下文是否允许创建并打开本地数据库：'),
            $t('若接口返回 false 或报错 NotSupportedError / 内部内核异常，建议升级或改用最新版 Chrome / Edge 浏览器。'),
          ],
          hasProbeCommand: true,
        },
      ];

      return (
        <div class='bklog-indexeddb-guide__steps'>
          {steps.map((step, index) => (
            <div
              key={step.title}
              class={['bklog-indexeddb-guide__step-card', { 'is-priority': index === priorityIndex }]}
            >
              <div class='bklog-indexeddb-guide__step-header'>
                <span class='bklog-indexeddb-guide__step-index'>{index + 1}</span>
                <h3 class='bklog-indexeddb-guide__step-title'>{step.title}</h3>
                {index === priorityIndex && <span class='bklog-indexeddb-guide__priority-tag'>{$t('优先排查')}</span>}
              </div>
              <ol class='bklog-indexeddb-guide__step-list'>
                {step.items.map((text, itemIndex) => (
                  <li key={`${index}-${itemIndex}`}>
                    <span>{text}</span>
                    {step.hasProbeCommand && itemIndex === 1 && (
                      <div class='bklog-indexeddb-guide__code-block'>
                        <code>{CONSOLE_PROBE_COMMAND}</code>
                        <button
                          class='bklog-indexeddb-guide__code-copy'
                          type='button'
                          onClick={handleCopyProbeCommand}
                        >
                          {$t('复制')}
                        </button>
                      </div>
                    )}
                  </li>
                ))}
              </ol>
            </div>
          ))}
        </div>
      );
    };

    return () => (
      <div class={['bklog-indexeddb-guide', { 'is-compact': props.compact }]}>
        <div class='bklog-indexeddb-guide__hero'>
          <bk-exception
            class='exception-wrap-item exception-part bklog-indexeddb-guide__exception'
            scene='part'
            type='500'
          >
            <span />
          </bk-exception>
          <h2 class='bklog-indexeddb-guide__title'>{$t('当前浏览器 IndexedDB 不可用，无法缓存并展示日志结果')}</h2>
          <p class='bklog-indexeddb-guide__desc'>
            {$t(
              '日志检索结果依赖浏览器 IndexedDB 进行本地流式缓存与分页展示（上方趋势统计不受影响）。请按下方排查方案检查当前浏览器环境后重试。',
            )}
          </p>
        </div>

        <div class='bklog-indexeddb-guide__diag'>
          <i class='bk-icon icon-exclamation-circle-shape bklog-indexeddb-guide__diag-icon' />
          <div class='bklog-indexeddb-guide__diag-body'>
            <div class='bklog-indexeddb-guide__diag-heading'>
              <span>{$t('当前浏览器检测结果')}：</span>
              <strong>{$t(categoryMeta.value.labelKey)}</strong>
            </div>
            <div class='bklog-indexeddb-guide__diag-summary'>{$t(categoryMeta.value.summaryKey)}</div>
            <div class='bklog-indexeddb-guide__diag-tags'>
              <span class={['bklog-indexeddb-guide__tag', diagnostic.value.supported ? 'is-ok' : 'is-error']}>
                {`IndexedDB API: ${diagnostic.value.supported ? $t('支持') : $t('不支持')}`}
              </span>
              <span
                class={['bklog-indexeddb-guide__tag', diagnostic.value.isSecureContext === false ? 'is-error' : '']}
              >
                {`${$t('安全上下文')}: ${
                  diagnostic.value.isSecureContext === null
                    ? $t('未知')
                    : diagnostic.value.isSecureContext
                      ? $t('是')
                      : $t('否')
                }`}
              </span>
              <span class='bklog-indexeddb-guide__tag'>
                {`${$t('嵌套环境')}: ${diagnostic.value.isInIframe ? $t('iframe 嵌入') : $t('独立窗口')}`}
              </span>
              {diagnostic.value.errorName && (
                <span class='bklog-indexeddb-guide__tag is-error'>{`${$t('错误类型')}: ${diagnostic.value.errorName}`}</span>
              )}
            </div>
          </div>
        </div>

        <div class='bklog-indexeddb-guide__actions'>
          <bk-button
            loading={rechecking.value}
            size='small'
            theme='primary'
            onClick={handleRecheck}
          >
            {!rechecking.value && <i class='bklog-icon bklog-refresh-icon bklog-indexeddb-guide__btn-icon' />}
            {$t('重新检测并查询')}
          </bk-button>
          <bk-button
            size='small'
            onClick={handleReload}
          >
            {$t('刷新页面')}
          </bk-button>
          <bk-button
            size='small'
            onClick={handleCopyDiagnostic}
          >
            <i class='bklog-icon bklog-copy bklog-indexeddb-guide__btn-icon' />
            {$t('复制排查信息')}
          </bk-button>
          <a
            class='bklog-indexeddb-guide__assistant-link'
            href='wxwork://message/?username=BK助手'
          >
            {$t('联系BK助手')}
            <i class='bklog-icon bklog-jump' />
          </a>
        </div>

        {renderStepList()}

        <div class='bklog-indexeddb-guide__details-wrap'>
          <button
            class='bklog-indexeddb-guide__details-toggle'
            type='button'
            onClick={() => {
              showDetails.value = !showDetails.value;
            }}
          >
            <i class={['bk-icon', showDetails.value ? 'icon-angle-down' : 'icon-angle-right']} />
            <span>{showDetails.value ? $t('收起技术诊断详情') : $t('查看技术诊断详情')}</span>
          </button>
          {showDetails.value && <pre class='bklog-indexeddb-guide__details-pre'>{diagnosticReport.value}</pre>}
        </div>
      </div>
    );
  },
});
