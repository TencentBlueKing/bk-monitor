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
import { type PropType, computed, defineComponent, watch } from 'vue';

import { MessageContainer, MessageLoading, MessageRole, MessageToolsStatus } from '@blueking/chat-x';
import { useI18n } from 'vue-i18n';

import EmptyStatus from '../empty-status/empty-status';
import { useSessionMessages } from './hooks/use-session-messages';
import SessionTurnView from './session-turn';
import { getSessionStatus, toSessionGroups } from './utils/transform';

import type { SessionContext, SessionStatus } from './mount-options';
import type { SessionMessageGroup } from './typings';

import './llm-session.scss';
import '@blueking/chat-x/dist/index.css';

export default defineComponent({
  name: 'LlmSession',
  props: {
    context: { type: Object as PropType<SessionContext>, required: true },
  },
  emits: {
    sessionStatus: (_status: SessionStatus) => true,
    viewTrace: (_traceId: string) => true,
  },
  setup(props, { emit }) {
    const { t } = useI18n();
    const { data: turns, failed, loading, load } = useSessionMessages({ context: props.context });
    const session = computed(() => toSessionGroups(turns.value ?? []));
    watch(turns, value => emit('sessionStatus', getSessionStatus(value)));
    const handleViewTrace = (traceId: string) => emit('viewTrace', traceId);
    const renderGroup = ({ group }: { group: SessionMessageGroup }) => {
      // 提问使用默认插槽内容，保留原生气泡、展开与轮次内吸顶。
      if (group.type === MessageRole.User) return;
      return (
        <SessionTurnView
          key={group.turn.traceId}
          context={props.context}
          turn={group.turn}
          onViewTrace={handleViewTrace}
        />
      );
    };
    return { session, failed, loading, load, renderGroup, t };
  },
  render() {
    if (this.failed)
      return (
        <EmptyStatus
          type='500'
          onOperation={this.load}
        />
      );
    if (!this.loading && !this.session.groups.length)
      return <EmptyStatus textMap={{ empty: this.t('暂无会话记录') }} />;
    // 容器挂载时有消息会自动贴底。先挂载空容器，历史会话加载完毕后从首轮开始阅读。
    return (
      <>
        {this.loading && (
          <div
            class='llm-session-loading'
            role='status'
          >
            <MessageLoading text={this.t('加载中')} />
          </div>
        )}
        <MessageContainer
          class='llm-session-messages'
          v-show={!this.loading}
          v-slots={{ group: this.renderGroup }}
          data-ai-size='small'
          enableMessageCollapse={false}
          messageGroups={this.session.groups}
          messages={this.session.messages}
          messageToolsStatus={MessageToolsStatus.Hidden}
        />
      </>
    );
  },
});
