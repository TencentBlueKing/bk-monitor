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

import { useApplicationStore } from '@/app/state/domains/application-store';
import { defineComponent, ref, computed, watch, type PropType } from 'vue';
import { SPACE_TYPE_MAP } from '../../../app/state/constant';
import {
  getSpaceChoiceScrollTop,
  getSpaceChoiceWindow,
  SPACE_CHOICE_ROW_HEIGHT,
  type SpaceChoiceRows,
} from './space-choice-list';

import './list.scss';

interface IListItem {
  id: number | string;
  name: string;
  space_id?: string;
  tags?: Array<{ id?: string }>;
  is_hidden_tag?: boolean;
  space_uid?: string;
}

export type ThemeType = 'dark' | 'light';

// 骨架屏行数，按列表可视高度 240px / 行高 32px 铺满
const SKELETON_ROW_COUNT = 7;

export default defineComponent({
  name: 'BizList',
  props: {
    checked: {
      type: [Number, String],
      default: undefined,
      required: true, // 强制要求传递
    },
    canSetDefaultSpace: {
      type: Boolean,
      default: true,
    },
    rows: {
      type: Object as PropType<SpaceChoiceRows<IListItem>>,
      required: true,
    },
    theme: {
      type: String as () => ThemeType,
      default: 'dark',
      validator: (val: string) => ['dark', 'light'].includes(val),
    },
    selectedIndex: {
      type: Number,
      default: -1,
    },
    loading: {
      type: Boolean,
      default: false,
    },
  },
  emits: ['handleClickOutSide', 'handleClickMenuItem', 'openDialog'],
  setup(props, { emit }) {
    const store = useApplicationStore();
    const scrollerRef = ref<HTMLDivElement | null>(null);
    const scrollTop = ref(0);
    const defaultBizId = computed(() => store.defaultBizId); // 当前默认业务ID
    const selectedRow = computed(() => props.rows.rowIndexForItem(props.selectedIndex));
    const visibleWindow = computed<ReturnType<typeof getSpaceChoiceWindow>>(previous => {
      const current = getSpaceChoiceWindow(scrollTop.value, props.rows.rowCount);
      return previous?.start === current.start && previous.end === current.end && previous.height === current.height
        ? previous
        : current;
    });

    // 点击设置/取消默认
    const handleDefaultBizIdDialog = (e: MouseEvent, data: IListItem, isSetDefault: boolean) => {
      e.stopPropagation();
      setTimeout(() => {
        emit('openDialog', data, isSetDefault); // 打开弹窗
        emit('handleClickOutSide'); // 关闭下拉框
      });
    };

    watch(
      [() => props.rows, () => props.loading],
      () => {
        scrollTop.value = 0;
        if (scrollerRef.value) scrollerRef.value.scrollTop = 0;
      },
      { flush: 'post' },
    );
    watch(
      selectedRow,
      rowIndex => {
        const scroller = scrollerRef.value;
        if (rowIndex >= 0 && scroller) {
          scroller.scrollTop = getSpaceChoiceScrollTop(rowIndex, scroller.scrollTop, scroller.clientHeight);
          scrollTop.value = scroller.scrollTop;
        }
      },
      { flush: 'post' },
    );

    // 空间列表加载中的骨架占位，避免只渲染首屏预加载的单个空间造成误解
    const renderSkeleton = () => (
      <div class='list-skeleton'>
        {Array.from({ length: SKELETON_ROW_COUNT }).map((_, index) => (
          <div
            key={index}
            class='list-skeleton-item'
          >
            <span class='list-skeleton-bar' />
          </div>
        ))}
      </div>
    );

    const renderRow = (rowIndex: number) => {
      const item = props.rows.itemAtRow(rowIndex);
      if (!item) {
        return (
          <div
            key='common-heading'
            style={{ height: `${SPACE_CHOICE_ROW_HEIGHT}px` }}
            class={['list-group', props.theme]}
          >
            <div class={['list-group-title', props.theme]}>
              <span class='list-item-left'><span class='list-item-name'>常用的</span></span>
            </div>
          </div>
        );
      }

      return (
        <div
          key={`${rowIndex}-${item.space_uid || item.id || item.name}`}
          style={{ height: `${SPACE_CHOICE_ROW_HEIGHT}px` }}
          class={['list-group', props.theme]}
        >
          <div
            data-id={item.id}
            data-space-uid={item.space_uid}
            class={[
              'list-item',
              props.theme,
              {
                checked: item.space_uid === props.checked,
                'keyboard-selected': rowIndex === selectedRow.value,
                'last-common-item': rowIndex === props.rows.lastCommonRowIndex,
              },
            ]}
            onClick={() => emit('handleClickMenuItem', item)}
          >
            <span class='list-item-left'>
              <span class='list-item-name'>{item.name}</span>
              <span class={['list-item-id', props.theme]}>{`(#${item.space_id})`}</span>
              {props.canSetDefaultSpace && defaultBizId.value && Number(defaultBizId.value) === item.id && (
                <span class='item-default-icon'>
                  <span class='item-default-text'>默认</span>
                </span>
              )}
            </span>
            {!item.is_hidden_tag && (
              <span class='list-item-right'>
                {item.tags?.map(tag => {
                  const type = SPACE_TYPE_MAP[tag.id as keyof typeof SPACE_TYPE_MAP];
                  return (
                    <span
                      key={tag.id}
                      style={type?.[props.theme]}
                      class='list-item-tag'
                    >
                      {type?.name}
                    </span>
                  );
                })}
              </span>
            )}
            {props.canSetDefaultSpace && (
              <div class='set-default-button'>
                {defaultBizId.value && Number(defaultBizId.value) === Number(item.id) ? (
                  <div
                    class={`btn-style-${props.theme} remove`}
                    onClick={e => handleDefaultBizIdDialog(e as MouseEvent, item, false)}
                  >
                    取消默认
                  </div>
                ) : (
                  <div
                    class={`btn-style-${props.theme}`}
                    onClick={e => handleDefaultBizIdDialog(e as MouseEvent, item, true)}
                  >
                    设为默认
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      );
    };

    const renderWindow = () => {
      const { start, end, height, offset } = visibleWindow.value;
      const rows = [];
      for (let index = start; index < end; index++) rows.push(renderRow(index));
      return (
        <div
          ref={scrollerRef}
          class='list-scroller'
          onScroll={(event: Event) => {
            scrollTop.value = (event.currentTarget as HTMLDivElement).scrollTop;
          }}
        >
          <div style={{ height: `${height}px`, position: 'relative' }}>
            <div style={{ position: 'absolute', insetInline: '0', top: `${offset}px` }}>
              {rows}
            </div>
          </div>
        </div>
      );
    };

    return () => (
      <div class={['biz-list-wrap', props.theme]}>
        {props.loading ? renderSkeleton() : props.rows.rowCount ? renderWindow() : <div class='list-empty'>无匹配结果</div>}
      </div>
    );
  },
});
