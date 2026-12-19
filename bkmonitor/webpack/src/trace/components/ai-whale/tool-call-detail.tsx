/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2017-2025 Tencent.  All rights reserved.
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
import { type PropType, computed, defineComponent, shallowRef } from 'vue';

import { useI18n } from 'vue-i18n';

import type { MessageStatus, ToolCall } from '@blueking/chat-x';

function asRecord(value: unknown): Record<string, unknown> {
  if (typeof value === 'string') {
    try {
      value = JSON.parse(value);
    } catch {
      // 流式参数还没收齐，或返回值是纯文本、已截断的 JSON。
      return {};
    }
  }
  return value && typeof value === 'object' && !Array.isArray(value) ? (value as Record<string, unknown>) : {};
}

function durationText(ms?: number) {
  if (!Number.isFinite(ms) || !ms || ms < 0) return '';
  if (ms < 1) return '< 1 ms';
  return ms < 1000 ? Math.round(ms) + ' ms' : Number((ms / 1000).toFixed(2)) + ' s';
}

// 保留原始字符串，避免将长整型 ID 解析为 JS 数字后丢失精度。
const detailText = (value: unknown) => (typeof value === 'string' ? value : JSON.stringify(value ?? ''));

export default defineComponent({
  name: 'WhaleToolCallDetail',
  props: {
    call: { required: true, type: Object as PropType<ToolCall> },
    pending: Boolean,
    status: String as PropType<MessageStatus>,
  },
  setup(props) {
    const { t } = useI18n();
    const expanded = shallowRef(false);
    const raw = shallowRef(false);
    const fn = computed(() => props.call.function);
    const result = computed(() => props.call.toolMessage);
    const data = computed(() => asRecord(result.value?.content));
    const schema = computed(() => fn.value.name === 'lookup_tool_schema');
    const target = computed(() => {
      const name = asRecord(fn.value.arguments).tool_name;
      return typeof name === 'string' && /^[\w.-]{1,128}$/.test(name) ? name : '';
    });
    const title = computed(() => {
      const { description, name } = fn.value;
      // 新消息由工具目录提供短标题。兼容没有描述或带大段说明的旧会话。
      if (
        typeof description === 'string' &&
        description.trim() &&
        description.length <= 48 &&
        !description.includes('\n')
      )
        return description;
      if (!schema.value && name !== 'execute_tool') return name;
      const action = schema.value ? t('查看参数') : t('执行查询');
      return target.value ? action + ' · ' + target.value : action;
    });
    const state = computed(() => {
      const message = result.value;
      const status = message?.status ?? props.status;
      if (message?.error || status === 'error' || data.value.isError === true || data.value.result === false)
        return 'error';
      if (status === 'stop') return 'stop';
      // TOOL_CALL_END 只代表参数接收完毕，结果要等 TOOL_CALL_RESULT。
      if (!message) return props.pending ? 'pending' : 'unknown';
      if (['complete', 'completed', 'success'].includes(status)) return 'success';
      return 'pending';
    });
    const summary = computed(() => {
      const body = data.value;
      const content = result.value?.content;
      if (state.value === 'error') {
        const reason = body.message || body.error || result.value?.error;
        if (typeof reason === 'string') return reason.length > 180 ? reason.slice(0, 180) + '…' : reason;
        if (typeof content === 'string' && content.length <= 180 && !/^\s*[[{]/.test(content) && content.trim())
          return content;
        return t('工具调用失败，请展开查看返回详情。');
      }
      if (state.value === 'stop') return t('调用已停止。');
      if (state.value === 'pending') return t('正在等待工具返回结果。');
      if (state.value === 'unknown') return t('未收到工具结果，无法确认是否成功。');
      if (body.host_truncation || (typeof content === 'string' && content.endsWith('[结果过长，已截断]')))
        return t('结果过长，仅展示部分内容。');
      if (schema.value) {
        const required = asRecord(body.input_schema).required;
        if (Array.isArray(required) && required.length && required.every(item => typeof item === 'string')) {
          const fields = required.slice(0, 6).map(key => {
            if (key === 'bk_biz_id') return t('业务 ID（自动填入）');
            if (key === 'alert_id') return t('告警 ID');
            return key;
          });
          if (required.length > fields.length) fields.push('…');
          return t('必填字段') + '：' + fields.join('、');
        }
        return t('已检查参数要求，此步未查询业务数据。');
      }
      const rows = asRecord(body.host_evidence).returned_rows;
      const count = typeof rows === 'number' ? rows : Array.isArray(body.data) ? body.data.length : null;
      if (count !== null) return t('本次返回') + ' ' + count + ' ' + t('条记录');
      if (typeof body.card_count === 'number') return t('已生成卡片数') + '：' + body.card_count;
      const duration = asRecord(asRecord(body.host_query).time_window).duration_seconds;
      if (typeof duration === 'number' && duration > 0) return t('查询时间跨度') + '：' + duration + ' s';
      return '';
    });

    return () => {
      const labels = {
        success: t('成功'),
        error: t('失败'),
        stop: t('已停止'),
        pending: t('进行中'),
        unknown: t('未确认'),
      };
      const args = fn.value.arguments;
      const content = result.value?.content;
      const elapsed = durationText(result.value?.duration);
      return (
        <div class={['whale-call', 'is-' + state.value]}>
          <button
            class='whale-call-head'
            aria-expanded={expanded.value}
            type='button'
            onClick={() => {
              expanded.value = !expanded.value;
              raw.value = false;
            }}
          >
            <span
              class='whale-call-title'
              title={title.value}
            >
              {title.value}
            </span>
            <span class='whale-call-state'>{labels[state.value]}</span>
            {elapsed && <span class='whale-call-time'>{elapsed}</span>}
          </button>
          {expanded.value && (
            <div class='whale-call-body'>
              <div class='whale-call-summary'>{summary.value || target.value || fn.value.name}</div>
              <button
                class='whale-call-toggle'
                aria-expanded={raw.value}
                type='button'
                onClick={() => {
                  raw.value = !raw.value;
                }}
              >
                {raw.value ? t('收起调用详情') : t('查看调用详情')}
              </button>
              {raw.value && (
                <div class='whale-call-raw'>
                  <code>
                    {fn.value.name}
                    {target.value && ' / ' + target.value}
                  </code>
                  {args && args !== '{}' && (
                    <div>
                      {t('调用参数')}
                      <pre>{detailText(args)}</pre>
                    </div>
                  )}
                  {content && (
                    <div>
                      {t('返回内容')}
                      <pre>{detailText(content)}</pre>
                    </div>
                  )}
                </div>
              )}
            </div>
          )}
        </div>
      );
    };
  },
});
