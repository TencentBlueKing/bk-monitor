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

import { type VNode, computed, defineComponent, resolveDirective, shallowRef, watch, withDirectives } from 'vue';

import { promiseTimeout } from '@vueuse/core';
import { useI18n } from 'vue-i18n';

import { type EMethod, type IFilterItem, EFieldType, KV_TAG_EMITS, KV_TAG_PROPS, NOT_TYPE_METHODS } from './typing';
import { getCascadeValueSplit, NULL_VALUE_NAME } from './utils';

import './kv-tag.scss';

export default defineComponent({
  name: 'KvTag',
  props: KV_TAG_PROPS,
  emits: KV_TAG_EMITS,
  setup(props, { emit }) {
    const { t } = useI18n();
    const localValue = shallowRef<IFilterItem>(null);
    const hideCount = shallowRef(0);
    const isSetting = shallowRef(false);
    const groupRelation = shallowRef('OR');

    const isHide = computed(() => {
      if (typeof localValue.value?.hide === 'boolean') {
        return localValue.value.hide;
      }
      return false;
    });
    const tipContent = computed(() => {
      return `${props.value.key.id} ${props.value.method.id} ${props.value.value
        .map(v => {
          let id = v.id;
          if (props.fieldInfo?.type === EFieldType.cascade) {
            id = getCascadeValueSplit(String(id))?.join('');
          }
          // 传入完整参数对象：value 为候选项，key 为字段 id，isTips 标记悬浮提示场景
          const text = props.tagValueDisplayFormatter(id, {
            value: v,
            key: props.value.key.id,
            isTips: true,
          });
          return v.id === '' && text === '' ? NULL_VALUE_NAME : text;
        })
        .join(` ${groupRelation.value} `)}`;
    });

    // 只挂载一种提示，避免微前端中两套浮层同时响应悬停。
    function withTooltip(tag: VNode) {
      const options =
        props.tooltipType === 'tippy'
          ? {
              content: tipContent.value,
              theme: 'dark text-wrap',
              allowHTML: false,
              maxWidth: 600,
              delay: [300, 0],
            }
          : {
              delay: [300, 0],
              allowHTML: true,
              content: (
                <div style='max-width: 600px; word-break: break-all; word-wrap: break-word; white-space: normal'>
                  {tipContent.value}
                </div>
              ),
            };
      return withDirectives(tag, [[resolveDirective(props.tooltipType), options]]);
    }

    // 悬停删除按钮时关闭整条标签的提示，否则它会盖住按钮自己的提示。
    function toggleTagTooltip(event: MouseEvent, enabled: boolean) {
      if (props.tooltipType !== 'tippy') return;
      const wrap = (event.currentTarget as HTMLElement).closest('.retrieval-filter__kv-tag-component-wrap') as
        | (HTMLElement & { _tippy?: { disable: () => void; enable: () => void; hide: () => void } })
        | null;
      const tip = wrap?._tippy;
      if (!tip) return;
      if (enabled) tip.enable();
      else {
        tip.hide();
        tip.disable();
      }
    }

    function withDeleteTooltip(btn: VNode) {
      if (props.tooltipType !== 'tippy') return btn;
      return withDirectives(btn, [
        [
          resolveDirective('tippy'),
          {
            content: t('移除该筛选项'),
            theme: 'dark',
            placement: 'top',
            allowHTML: false,
            delay: [300, 0],
          },
        ],
      ]);
    }

    watch(
      () => props.value,
      val => {
        if (val && JSON.stringify(localValue.value || {}) !== JSON.stringify(val)) {
          const localValueT = structuredClone(val);
          let count = 0;
          const valueT = [];
          for (const item of val.value) {
            if (count === 3) {
              break;
            }
            count += 1;
            valueT.push({
              ...item,
              name: nameStr(item),
            });
          }
          localValue.value = {
            ...localValueT,
            value: valueT,
          };
          hideCount.value = val.value.length - 3;
          groupRelation.value = val?.options?.group_relation || 'OR';
          flickerTag(!!val?.isSetting);
        }
      },
      { immediate: true }
    );

    async function flickerTag($isSetting: boolean) {
      if ($isSetting) {
        isSetting.value = true;
        await promiseTimeout(200);
        isSetting.value = false;
        await promiseTimeout(200);
        isSetting.value = true;
        await promiseTimeout(200);
        isSetting.value = false;
      } else {
        isSetting.value = false;
      }
    }
    function handleDelete(event: MouseEvent) {
      event.stopPropagation();
      emit('delete');
    }
    function handleClickComponent(event) {
      emit('update', event);
    }
    function handleHide(event: MouseEvent) {
      event.stopPropagation();
      emit('hide');
    }

    function nameStr(item: IFilterItem['value'][number]) {
      if (item.id === '') {
        return NULL_VALUE_NAME;
      }
      if (typeof item.name === 'number') return item.name;
      if (item.name) {
        return item?.name?.length > 20 ? `${item.name.slice(0, 20)}...` : item.name;
      }
    }

    return {
      localValue,
      withTooltip,
      withDeleteTooltip,
      toggleTagTooltip,
      isSetting,
      isHide,
      hideCount,
      groupRelation,
      handleClickComponent,
      handleHide,
      handleDelete,
    };
  },
  render() {
    return this.localValue ? (
      <div
        class='vue3_retrieval-filter__kv-tag-component'
        onClick={this.handleClickComponent}
      >
        {this.withTooltip(
          <div class={['retrieval-filter__kv-tag-component-wrap', { 'yellow-bg': this.isSetting }]}>
            <div class='key-wrap'>
              <span class='key-name'>
                {this.localValue.key.id === this.localValue.key.name
                  ? this.localValue.key.id
                  : `${this.localValue.key.name} (${this.localValue.key.id})`}
              </span>
              <span
                class={['key-method', { 'red-text': NOT_TYPE_METHODS.includes(this.localValue.method.id as EMethod) }]}
              >
                {this.localValue.method.name}
              </span>
            </div>
            <div class={['value-wrap', { 'hide-value': this.isHide }]}>
              {this.$slots?.value ? (
                this.$slots.value()
              ) : (
                <>
                  {this.localValue.value.map((item, index) => [
                    index > 0 && (
                      <span
                        key={`${index}_condition`}
                        class='value-condition'
                      >
                        {this.groupRelation}
                      </span>
                    ),
                    <span
                      key={`${index}_key`}
                      class='value-name'
                    >
                      {['string', 'number', 'boolean'].includes(typeof item.name)
                        ? // tag 展示场景：isTips=false，集群模块字段会被还原为可读名称路径
                          this.tagValueDisplayFormatter(item.name, {
                            key: this.localValue.key.id,
                            value: item,
                            isTips: false,
                          })
                        : NULL_VALUE_NAME}
                    </span>,
                  ])}
                  {this.hideCount > 0 && <span class='value-condition'>{`+${this.hideCount}`}</span>}
                </>
              )}
            </div>
            <div class='btn-wrap'>
              {this.hasTagHidden && (
                <div
                  class='hide-btn'
                  onClick={this.handleHide}
                >
                  {this.isHide ? (
                    <span class='icon-monitor icon-mc-invisible' />
                  ) : (
                    <span class='icon-monitor icon-guanchazhong' />
                  )}
                </div>
              )}

              {this.hasTagDelete &&
                this.withDeleteTooltip(
                  <div
                    class='delete-btn'
                    onClick={this.handleDelete}
                    onMouseenter={(event: MouseEvent) => this.toggleTagTooltip(event, false)}
                    onMouseleave={(event: MouseEvent) => this.toggleTagTooltip(event, true)}
                  >
                    <span class='icon-monitor icon-mc-close-fill' />
                  </div>
                )}
            </div>
          </div>
        )}
      </div>
    ) : undefined;
  },
});
