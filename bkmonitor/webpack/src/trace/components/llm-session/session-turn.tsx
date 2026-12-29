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
import { type PropType, computed, defineComponent, h, provide } from 'vue';

import { CONTAINER_SCROLL_TOKEN, formatDuration, MessageRender, MessageToolsStatus } from '@blueking/chat-x';
import { Button } from 'bkui-vue';
import { useI18n } from 'vue-i18n';

import { useTurnProcess } from './hooks/use-session-messages';
import expandedIcon from './turn-expanded.svg';

import type { SessionContext } from './mount-options';
import type { SessionTurn } from './typings';
import type { Message } from '@blueking/chat-x';

import './session-turn.scss';

function renderMessage(message: Message) {
  return h(MessageRender, {
    key: message.messageId,
    message,
    messageToolsStatus: MessageToolsStatus.Hidden,
  });
}

export default defineComponent({
  name: 'LlmSessionTurn',
  props: {
    context: { type: Object as PropType<SessionContext>, required: true },
    turn: { type: Object as PropType<SessionTurn>, required: true },
  },
  emits: { viewTrace: (_traceId: string) => true },
  setup(props, { emit }) {
    const { t } = useI18n();
    // 历史回放不跟随流式输出。阻止 Markdown 分批挂载时触发贴底，保留外层容器的手动滚动与返回底部。
    provide(CONTAINER_SCROLL_TOKEN, undefined);
    const process = useTurnProcess({ context: props.context, traceId: props.turn.traceId });
    const label = computed(() => {
      const { answer, duration } = props.turn;
      if (!answer) return t('已取消');
      const failed = answer.status === 'error';
      if (duration == null) return failed ? t('失败') : t('已完成');
      const time = duration < 1000 ? '<1s' : formatDuration(Math.floor(duration / 1000) * 1000);
      return failed ? t('失败，耗时 {time}', { time }) : t('已完成，耗时 {time}', { time });
    });
    const viewTrace = () => emit('viewTrace', props.turn.traceId);
    return { ...process, label, viewTrace, t };
  },
  render() {
    const { answer } = this.turn;
    return (
      <section class='llm-session-turn'>
        <div class='turn-summary'>
          <Button
            class={['turn-toggle', { 'is-failed': answer?.status === 'error' }]}
            aria-expanded={this.expanded}
            text
            onClick={this.toggle}
          >
            <span class='turn-label'>
              {this.label}
              <img
                alt=''
                src={expandedIcon}
              />
            </span>
          </Button>
          <Button
            class='turn-trace'
            theme='primary'
            text
            onClick={this.viewTrace}
          >
            {this.t('查看 Trace')}
          </Button>
        </div>
        {(this.expanded || this.limit > 0) && (
          <div
            class='turn-process'
            v-show={this.expanded}
            aria-busy={this.loading || this.limit < (this.data?.length ?? 0)}
          >
            {this.loading ? (
              <div
                class='process-hint'
                role='status'
              >
                {this.t('加载中…')}
              </div>
            ) : this.failed ? (
              <div
                class='process-hint'
                role='alert'
              >
                {this.t('执行过程加载失败')}
                <Button
                  theme='primary'
                  text
                  onClick={this.load}
                >
                  {this.t('重试')}
                </Button>
              </div>
            ) : this.data?.length ? (
              this.data.slice(0, this.limit).map(renderMessage)
            ) : (
              <div class='process-hint'>{this.t('暂无执行记录')}</div>
            )}
          </div>
        )}
        {answer && renderMessage(answer)}
      </section>
    );
  },
});
