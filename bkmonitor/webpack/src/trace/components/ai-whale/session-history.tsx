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
import { type PropType, defineComponent, onMounted, shallowRef, watch } from 'vue';

import { CHAT_Z_INDEX, DeleteIcon, EditIcon } from '@blueking/chat-x';
import { Exception, Input, OverflowTitle, PopConfirm } from 'bkui-vue';
import { Search } from 'bkui-vue/lib/icon';
import { useI18n } from 'vue-i18n';

import { MAX_AUTO_HISTORY_PAGES } from './session-pagination';

import type { ISession } from '@blueking/chat-helper';

/** 历史面板里的浮层需要盖在小鲸窗口之上 */
const POPUP_Z_INDEX = CHAT_Z_INDEX + 1;
const POPOVER_OPTIONS = { zIndex: POPUP_Z_INDEX };
/** 类型要求完整的 Popover 属性，运行时只需覆盖层级 */
const CONFIRM_POPOVER_OPTIONS = POPOVER_OPTIONS as unknown as InstanceType<typeof PopConfirm>['$props']['popoverOptions'];
/** 距离底部小于该值时加载下一页 */
const SCROLL_THRESHOLD = 40;

type TimeBucketKey = '1week' | '3days' | '5days' | 'before' | 'today' | 'yesterday';

interface TimeBucket {
  key: TimeBucketKey;
  label: string;
  sessions: ISession[];
}

/** 与 ai-blueking 一致：按创建时间分到今天、昨天、3 天前、5 天前、1 周前、更早 */
export const groupSessions = (sessions: ISession[], t: (key: string) => string, timezone?: string): TimeBucket[] => {
  const buckets: Record<TimeBucketKey, TimeBucket> = {
    today: { key: 'today', label: t('今天'), sessions: [] },
    yesterday: { key: 'yesterday', label: t('昨天'), sessions: [] },
    '3days': { key: '3days', label: t('3天前'), sessions: [] },
    '5days': { key: '5days', label: t('5天前'), sessions: [] },
    '1week': { key: '1week', label: t('1周前'), sessions: [] },
    before: { key: 'before', label: t('更早'), sessions: [] },
  };
  // 比较同一时区的日历日期，跨夏令时的昨天也应只差一天。
  const formatter = new Intl.DateTimeFormat('en-US', { timeZone: timezone, year: 'numeric', month: 'numeric', day: 'numeric' });
  const calendarDay = (date: Date) => {
    if (!Number.isFinite(date.getTime())) return NaN;
    const parts = Object.fromEntries(formatter.formatToParts(date).map(part => [part.type, part.value]));
    return Date.UTC(Number(parts.year), Number(parts.month) - 1, Number(parts.day)) / 86400000;
  };
  const today = calendarDay(new Date());
  for (const session of sessions) {
    const age = today - calendarDay(new Date(session.createdAt || ''));
    if (age <= 0) buckets.today.sessions.push(session);
    else if (age === 1) buckets.yesterday.sessions.push(session);
    else if (age <= 3) buckets['3days'].sessions.push(session);
    else if (age <= 5) buckets['5days'].sessions.push(session);
    else if (age <= 7) buckets['1week'].sessions.push(session);
    else buckets.before.sessions.push(session);
  }
  const time = (session: ISession) => new Date(session.createdAt || 0).getTime();
  return Object.values(buckets)
    .map(bucket => ({ ...bucket, sessions: bucket.sessions.sort((a, b) => time(b) - time(a)) }))
    .filter(bucket => bucket.sessions.length);
};

/** 历史会话下拉面板，交互与样式对齐 ai-blueking */
export default defineComponent({
  name: 'AiWhaleSessionHistory',
  props: {
    timezone: String,
    sessions: {
      type: Array as PropType<ISession[]>,
      default: () => [],
    },
    currentSessionCode: {
      type: String,
      default: '',
    },
    /** 当前会话是否已有消息，空会话不能重命名 */
    currentHasContents: Boolean,
    hasMore: Boolean,
    loadingMore: Boolean,
  },
  emits: {
    close: () => true,
    loadMore: () => true,
    remove: (_sessionCode: string) => true,
    rename: (_sessionCode: string, _name: string) => true,
    select: (_sessionCode: string) => true,
  },
  setup(props, { emit }) {
    const { t } = useI18n();
    const panel = shallowRef<HTMLElement>();
    const searchKey = shallowRef('');
    // 历史按用户分页，过滤其他业务后可能不足一屏，此时无法通过滚动加载下一页。
    let autoPages = 0;
    const fillPanel = () => {
      const el = panel.value;
      if (!el?.clientHeight || el.scrollHeight > el.clientHeight || !props.hasMore || props.loadingMore) return;
      if (autoPages < MAX_AUTO_HISTORY_PAGES) {
        autoPages++;
        emit('loadMore');
      }
    };
    onMounted(fillPanel);
    watch([() => props.sessions, () => props.hasMore], fillPanel, { flush: 'post' });
    const editingCode = shallowRef('');
    const editingName = shallowRef('');

    const canRename = (session: ISession) => {
      if (session.sessionCode === props.currentSessionCode) return props.currentHasContents;
      return session.sessionContentCount !== 0;
    };

    const handleScroll = (event: Event) => {
      const el = event.target as HTMLElement;
      if (el.scrollHeight - el.scrollTop - el.clientHeight > SCROLL_THRESHOLD) return;
      if (props.hasMore && !props.loadingMore) emit('loadMore');
    };

    const handleSelect = (session: ISession) => {
      if (editingCode.value === session.sessionCode || session.sessionCode === props.currentSessionCode) return;
      emit('select', session.sessionCode);
      emit('close');
    };

    const startEdit = (session: ISession) => {
      if (!canRename(session)) return;
      editingCode.value = session.sessionCode;
      editingName.value = session.sessionName;
    };

    const cancelEdit = () => {
      editingCode.value = '';
    };

    const confirmEdit = (session: ISession) => {
      if (editingCode.value !== session.sessionCode) return;
      const name = editingName.value.trim();
      editingCode.value = '';
      if (name && name !== session.sessionName) emit('rename', session.sessionCode, name);
    };

    return {
      canRename,
      cancelEdit,
      confirmEdit,
      editingCode,
      editingName,
      handleScroll,
      handleSelect,
      panel,
      searchKey,
      startEdit,
      t,
    };
  },
  render() {
    const keyword = this.searchKey.trim().toLowerCase();
    const groups = groupSessions(
      this.sessions.filter(session => (session.sessionName || '').toLowerCase().includes(keyword)),
      this.t,
      this.timezone
    );

    const renderItem = (session: ISession) => {
      const active = session.sessionCode === this.currentSessionCode;
      const renamable = this.canRename(session);
      if (this.editingCode === session.sessionCode) {
        return (
          <div
            key={session.sessionCode}
            class='ai-whale-history__item is-editing'
          >
            <Input
              class='ai-whale-history__input'
              v-model={this.editingName}
              // 组件内部支持自动聚焦，但类型里没有声明
              {...{ autofocus: true }}
              onBlur={() => this.confirmEdit(session)}
              onEnter={() => this.confirmEdit(session)}
              onKeydown={(_value: string, event: KeyboardEvent) => {
                if (event?.key === 'Escape') this.cancelEdit();
              }}
            />
          </div>
        );
      }
      return (
        <div
          key={session.sessionCode}
          class={['ai-whale-history__item', { 'is-active': active }]}
          onClick={() => this.handleSelect(session)}
        >
          <OverflowTitle
            style={{ width: renamable ? 'calc(100% - 42px)' : 'calc(100% - 22px)' }}
            popoverOptions={POPOVER_OPTIONS}
          >
            {session.sessionName || this.t('新会话')}
          </OverflowTitle>
          <span class='ai-whale-history__actions'>
            {renamable && (
              <span
                class='ai-whale-history__action'
                v-tippy={{ content: this.t('编辑'), theme: 'ai-whale-tooltip', zIndex: POPUP_Z_INDEX }}
                onClick={(event: MouseEvent) => {
                  event.stopPropagation();
                  this.startEdit(session);
                }}
              >
                {EditIcon}
              </span>
            )}
            <PopConfirm
              width={280}
              confirmConfig={{ theme: 'danger' }}
              content={this.t('删除操作无法撤回，请谨慎操作!')}
              popoverOptions={CONFIRM_POPOVER_OPTIONS}
              title={this.t('确认删除会话 ?')}
              trigger='click'
              onConfirm={() => this.$emit('remove', session.sessionCode)}
            >
              <span
                class='ai-whale-history__action'
                v-tippy={{ content: this.t('删除'), theme: 'ai-whale-tooltip', zIndex: POPUP_Z_INDEX }}
                onClick={(event: MouseEvent) => event.stopPropagation()}
              >
                {DeleteIcon}
              </span>
            </PopConfirm>
          </span>
        </div>
      );
    };

    return (
      <div
        ref='panel'
        class='ai-whale-history'
        data-no-drag
        onScroll={this.handleScroll}
      >
        <div class='ai-whale-history__header'>
          <h3 class='ai-whale-history__title'>{this.t('历史会话')}</h3>
          <Input
            class='ai-whale-history__search'
            v-model={this.searchKey}
            v-slots={{
              suffix: () => (
                <span class='ai-whale-history__search-icon'>
                  <Search />
                </span>
              ),
            }}
            behavior='simplicity'
            placeholder={this.t('搜索会话名称')}
          />
        </div>
        <div class='ai-whale-history__content'>
          {groups.length ? (
            [
              ...groups.map(group => (
                <div
                  key={group.key}
                  class='ai-whale-history__group'
                >
                  <div class='ai-whale-history__group-title'>{group.label}</div>
                  <div class='ai-whale-history__list'>{group.sessions.map(renderItem)}</div>
                </div>
              )),
              this.loadingMore && (
                <div
                  key='loading'
                  class='ai-whale-history__loading'
                >
                  {[0, 1, 2].map(index => (
                    <i
                      key={index}
                      style={{ '--dot-index': index }}
                      class='ai-whale-history__dot'
                    />
                  ))}
                </div>
              ),
            ]
          ) : (
            <Exception
              style={{ marginTop: '100px' }}
              description={keyword ? this.t('搜索为空') : this.t('暂无对话')}
              scene='part'
              type={keyword ? 'search-empty' : 'empty'}
            />
          )}
          {this.hasMore && (
            <button
              class='ai-whale-history__load-more'
              disabled={this.loadingMore}
              type='button'
              onClick={() => this.$emit('loadMore')}
            >
              {this.t('加载更多')}
            </button>
          )}
        </div>
      </div>
    );
  },
});
