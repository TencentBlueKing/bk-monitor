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
import { type PropType, defineComponent, shallowRef } from 'vue';

import { DeleteIcon, EditIcon } from '@blueking/chat-x';
import { Input } from 'bkui-vue';
import dayjs from 'dayjs';
import { useI18n } from 'vue-i18n';

import type { ISession } from '@blueking/chat-helper';

export default defineComponent({
  name: 'AiWhaleSessionHistory',
  props: {
    sessions: {
      type: Array as PropType<ISession[]>,
      default: () => [],
    },
    currentSessionCode: {
      type: String,
      default: '',
    },
    hasMore: Boolean,
    loadingMore: Boolean,
  },
  emits: {
    loadMore: () => true,
    remove: (_sessionCode: string) => true,
    rename: (_sessionCode: string, _name: string) => true,
    select: (_sessionCode: string) => true,
  },
  setup(_, { emit }) {
    const { t } = useI18n();
    const editingCode = shallowRef('');
    const editingName = shallowRef('');
    const removingCode = shallowRef('');

    const startRename = (session: ISession) => {
      removingCode.value = '';
      editingCode.value = session.sessionCode;
      editingName.value = session.sessionName;
    };
    const submitRename = (session: ISession) => {
      if (editingCode.value !== session.sessionCode) return;
      editingCode.value = '';
      const name = editingName.value.trim();
      if (name && name !== session.sessionName) emit('rename', session.sessionCode, name);
    };
    const confirmRemove = (sessionCode: string) => {
      removingCode.value = '';
      emit('remove', sessionCode);
    };

    return {
      confirmRemove,
      editingCode,
      editingName,
      removingCode,
      startRename,
      submitRename,
      t,
    };
  },
  render() {
    const renderActions = (session: ISession) => {
      if (this.removingCode === session.sessionCode) {
        return (
          <span class='ai-whale-history__confirm'>
            <button
              type='button'
              onClick={() => this.confirmRemove(session.sessionCode)}
            >
              {this.t('删除')}
            </button>
            <button
              type='button'
              onClick={() => {
                this.removingCode = '';
              }}
            >
              {this.t('取消')}
            </button>
          </span>
        );
      }
      return (
        <span class='ai-whale-history__actions'>
          <button
            aria-label={this.t('重命名')}
            title={this.t('重命名')}
            type='button'
            onClick={() => this.startRename(session)}
          >
            {EditIcon}
          </button>
          <button
            aria-label={this.t('删除')}
            title={this.t('删除')}
            type='button'
            onClick={() => {
              this.removingCode = session.sessionCode;
            }}
          >
            {DeleteIcon}
          </button>
        </span>
      );
    };

    return (
      <div class='ai-whale-history'>
        {!this.sessions.length && <div class='ai-whale-history__empty'>{this.t('暂无历史会话')}</div>}
        <ul class='ai-whale-history__list'>
          {this.sessions.map(session => (
            <li
              key={session.sessionCode}
              class={['ai-whale-history__item', { 'is-active': session.sessionCode === this.currentSessionCode }]}
            >
              {this.editingCode === session.sessionCode ? (
                <Input
                  v-model={this.editingName}
                  maxlength={128}
                  size='small'
                  // 组件内部支持自动聚焦，但类型里没有声明
                  {...{ autofocus: true }}
                  onBlur={() => this.submitRename(session)}
                  onEnter={() => this.submitRename(session)}
                />
              ) : (
                <>
                  <button
                    class='ai-whale-history__name'
                    type='button'
                    onClick={() => this.$emit('select', session.sessionCode)}
                  >
                    <span title={session.sessionName}>{session.sessionName || this.t('新会话')}</span>
                    {session.updatedAt && <time>{dayjs(session.updatedAt).format('MM-DD HH:mm')}</time>}
                  </button>
                  {renderActions(session)}
                </>
              )}
            </li>
          ))}
        </ul>
        {this.hasMore && (
          <button
            class='ai-whale-history__more'
            disabled={this.loadingMore}
            type='button'
            onClick={() => this.$emit('loadMore')}
          >
            {this.loadingMore ? this.t('加载中') : this.t('加载更多')}
          </button>
        )}
      </div>
    );
  },
});
