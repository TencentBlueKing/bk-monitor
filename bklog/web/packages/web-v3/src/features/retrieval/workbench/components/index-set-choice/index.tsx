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
import {
  computed,
  defineComponent,
  inject,
  onBeforeUnmount,
  onMounted,
  ref,
  watch,
  type PropType,
  type Ref,
} from 'vue';

import { getOsCommandLabel } from '../../../../../shared/lib/util';
import BklogPopover from '../../../../../shared/ui/bklog-popover/index';
import EllipsisTagList from '../../../../../shared/ui/ellipsis-tag-list/index';
import { formatIndexSetDisplayName } from './format-display-name';
import Content from './content';


import type { IndexSetTabList, IndexSetType } from './use-choice';
import type { Props } from 'tippy.js';
import type { IndexSetOption } from '@/app/state/retrieval-state.type';

import './index.scss';

export default defineComponent({
  props: {
    indexSetLoading: Boolean,
    height: {
      type: Number,
      default: 32,
    },
    width: {
      type: [Number, String],
      default: 400,
    },
    maxWidth: {
      type: Number,
      default: 600,
    },
    minWidth: {
      type: Number,
      default: 400,
    },
    contentWidth: {
      type: Number,
      default: 800,
    },
    textDir: {
      type: String,
      default: 'ltr',
    },
    // 索引集类型：单选-single | 联合索引-union
    activeType: {
      type: String as PropType<IndexSetType>,
      default: 'single',
    },
    // 单选-single | 联合索引-union | history-历史记录 | favorite-收藏
    activeTab: {
      type: String as PropType<IndexSetTabList>,
      default: 'single',
    },
    // 索引集值
    indexSetValue: {
      type: Array as PropType<string[]>,
      default: () => [],
    },
    // 索引集列表
    indexSetList: {
      type: Array,
      default: () => [],
    },

    // 当前uid
    spaceUid: {
      type: String,
      default: '',
    },
    zIndex: {
      type: Number,
      default: 101,
    },
  },
  emits: ['type-change', 'value-change', 'auth-request', "valueChange", "typeChange", "authRequest"],
  setup(props, { emit }) {
    // #if MONITOR_APP === 'apm'
    const handleIndexSetChange = inject<((bizId: number | string, indexSetId: number | string) => void) | null>(
      'handleIndexSetChange',
      null,
    );
    // #endif
    const store = useApplicationStore();

    const isOpened = ref(false);
    const refRootElement: Ref<any | null> = ref(null);
    const shortcutKey = `${getOsCommandLabel()}+O`;
    const refContentObject: Ref<any | null> = ref(null);
    const selectedValues = ref<IndexSetOption[]>([]);

    let unionListValue: any[] = [];

    const tippyOptions: Props = {
      hideOnClick: false,
      arrow: false,
      // #if MONITOR_APP !== 'trace'
      zIndex: props.zIndex,
      // #endif
      appendTo: document.body,
      maxWidth: 900,

      onShow: () => {
        isOpened.value = true;
        refContentObject.value?.resetUnionList();
      },
      onHide: () => {
        isOpened.value = false;

        if (props.activeTab === 'union') {
          emit(
            'value-change',
            (unionListValue.length ? unionListValue : props.indexSetValue).map(v => v?.unique_id ?? v),
            'union',
          );
        }
      },
    } as any;

    const rootStyle = computed(() => {
      return {
        '--indexset-root-h': `${props.height}px`,
        '--indexset-root-w': /^\d+\.?\d*$/.test(`${props.width}`) ? `${props.width}px` : props.width,
        '--indexset-root-max-w': `${props.maxWidth}px`,
        '--indexset-root-min-w': `${props.minWidth}px`,
      };
    });

    /**
     * 扁平化树形列表
     */
    const getFlatList = () => (props.indexSetList ?? []).map((t: any) => [t, t.children ?? []]).flat(3);

    /**
     * 查询选中结果值，新版索引ID格式为： pid_childId, 如果为根节点，格式为： #_childId
     * 兼容旧版本索引ID格式, 旧版本只有 index_set_id, 适配逻辑为：v.split('_').at(-1) === index_set_id
     */
    const getSelectedValues = () => {
      const flatList = getFlatList();
      const values = props.indexSetValue.map(v => {
        const target = flatList.find((i: any) => `${i.unique_id}` === `${v}`);
        if (!target) {
          return flatList.find((i: any) => `${i.index_set_id}` === `${v.split('_').at(-1)}`);
        }

        return target;
      });

      // Metadata can arrive after the route value, or fail and be retried.
      // Keep the route selection intact while rendering only resolved items.
      return values.filter(value => value !== undefined);
    };

    watch(
      getSelectedValues,
      values => {
        selectedValues.value = values;
        // #if MONITOR_APP === 'apm'
        // 监控场景下的跨业务索引集变更使用
        if (handleIndexSetChange && selectedValues.value?.length) {
          handleIndexSetChange(
            Number(selectedValues.value[0].bk_biz_id),
            Number(selectedValues.value[0].index_set_id),
          );
        }
        // #endif
        if (selectedValues.value.length === 1 && window.__IS_MONITOR_APM__) {
          store.updateSpace(selectedValues.value[0]);
        }
      },
      { immediate: true },
    );

    /**
     * 处理tab切换事件
     */
    const handleTabChange = (type: string) => {
      emit('type-change', type);
    };

    /**
     * 处理索引选中事件
     * @param value
     * @returns
     */
    const handleValueChange = (value: any, type: 'single' | 'union', id: number | string) => {
      // 如果是单选操作直接抛出事件
      if (['single', 'history', 'favorite'].includes(props.activeTab)) {
        emit('value-change', value.unique_id ?? value, type, id);
        refRootElement.value?.hide();
        return;
      }

      // 如果是联合索引操作，暂时缓存选中结果
      // 在弹出关闭时抛出事件，触发外部事件监听
      if (props.activeTab === 'union') {
        unionListValue = value;
        const flatList = getFlatList();
        selectedValues.value = value
          .map((v: { unique_id: any; }) => flatList.find(i => i.unique_id === (v?.unique_id ?? v)))
          .filter((v: undefined) => v !== undefined);
      }
    };

    const handleKeyDown = (event: { ctrlKey: any; key: string; metaKey: any; preventDefault: () => void; }) => {
      // 检查是否按下了 ⌘/⌘/Ctrl + O 或 Cmd + O
      const isCtrlO = event.ctrlKey && event.key === 'o';
      const isCmdO = event.metaKey && event.key === 'o';

      if (isCtrlO || isCmdO) {
        event.preventDefault();
        if (isOpened.value) {
          refRootElement.value?.hide();
          return;
        }

        refRootElement.value?.show();
      }
    };

    onMounted(() => {
      document.addEventListener('keydown', handleKeyDown);
    });

    onBeforeUnmount(() => {
      document.removeEventListener('keydown', handleKeyDown);
      refRootElement.value?.hide();
    });

    const contentStyleVar = computed(() => {
      return {
        '--index-set-ctx-width': `${props.contentWidth}px`,
      };
    });

    const handleAuthRequest = (item: unknown) => {
      emit('auth-request', item);
      refRootElement.value?.hide();
    };

    return () => {
      return (
        <BklogPopover
          ref={refRootElement}
          style={rootStyle.value}
          class={[
            'bklog-v3-indexset-container',
            {
              'is-opened': isOpened.value,
              'is-multi': selectedValues.value.length > 1,
            },
          ]}
          data-shortcut-key={shortcutKey}
          options={tippyOptions}
          v-slots={{
              content: () => (
                <Content
                  ref={refContentObject}
                  style={contentStyleVar.value}
                  activeId={props.activeTab}
                  list={props.indexSetList}
                  loading={props.indexSetLoading}
                  spaceUid={props.spaceUid}
                  type={props.activeType}
                  value={selectedValues.value}
                  zIndex={props.zIndex}
                  onAuthRequest={handleAuthRequest}
                  onTypeChange={handleTabChange}
                  onValueChange={handleValueChange}
                />
              ),
            }}   >
          <EllipsisTagList
            class='indexset-value-list'
            activeEllipsisCount={selectedValues.value.length > 1}
            hiddenClassName='index-set-value-collapsed'
            list={selectedValues.value}
            placement='right'
            v-slots={{
                item: (v: { index_set_name: any; lightenName: any; }) => (
                  <span class='index-set-value-item'>
                    <span class='index-set-name'>{formatIndexSetDisplayName(v.index_set_name)}</span>
                    <span class='index-set-lighten-name'>{v.lightenName}</span>
                  </span>
                ),
              }}
          />
          <span class='indexset-shortcut'>{shortcutKey}</span>
          <span class='bklog-icon bklog-arrow-down-filled-2' />
        </BklogPopover>
      );
    };
  },
});
