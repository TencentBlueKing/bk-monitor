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
import { type PropType, defineComponent, nextTick } from 'vue';

import { Button, Dialog, Input } from 'bkui-vue';
import { useI18n } from 'vue-i18n';

import { useDimensionTransfer } from '../composables/use-dimension-transfer';

import type { IDimension } from '../../../../../typings';

import './dimension-select-dialog.scss';

type DimensionPanelType = 'pending' | 'selected';

export default defineComponent({
  name: 'DimensionSelectDialog',
  props: {
    /** 弹窗是否展示 */
    show: {
      type: Boolean,
      default: false,
    },
    /** 当前告警的全部可选维度 */
    fields: {
      type: Array as PropType<IDimension[]>,
      default: () => [],
    },
    /** 当前已选维度 key 列表 */
    value: {
      type: Array as PropType<string[]>,
      default: () => [],
    },
    /** 弹窗标题 */
    title: {
      type: String,
      default: '',
    },
    /** 确定按钮文案 */
    confirmText: {
      type: String,
      default: '',
    },
    /** 取消按钮文案 */
    cancelText: {
      type: String,
      default: '',
    },
  },
  emits: {
    'update:show': (show: boolean) => typeof show === 'boolean',
    confirm: (selected: IDimension[]) => Array.isArray(selected),
    cancel: () => true,
  },
  setup(props, { emit }) {
    const { t } = useI18n();
    const transfer = useDimensionTransfer({
      fields: () => props.fields,
      value: () => props.value,
      show: () => props.show,
    });

    /** 内部主动关闭时忽略 Dialog 回传的关闭事件，避免重复触发 cancel */
    let closingByAction = false;

    /** 格式化维度展示文案 */
    function formatDimension(item: IDimension) {
      const key = item.display_key || item.key || '';
      const value = item.display_value || item.value || '';
      return `${key}（${value}）`;
    }

    /** 关闭弹窗 */
    function closeDialog(triggerCancel: boolean) {
      closingByAction = true;
      if (triggerCancel) {
        emit('cancel');
      }
      emit('update:show', false);
      nextTick(() => {
        closingByAction = false;
      });
    }

    /** Dialog 自身关闭事件（叉号 / 遮罩 / ESC） */
    function handleDialogShowChange(visible: boolean) {
      if (visible) {
        emit('update:show', true);
        return;
      }
      if (closingByAction) return;
      emit('cancel');
      emit('update:show', false);
    }

    /** 点击确定 */
    function handleConfirm() {
      emit(
        'confirm',
        transfer.selectedFields.value.map(item => ({ ...item }))
      );
      closeDialog(false);
    }

    /** 点击取消 */
    function handleCancel() {
      closeDialog(true);
    }

    /** 渲染维度选项行 */
    function renderOption(item: IDimension, isPending: boolean) {
      return (
        <div
          key={item.key}
          class='alarm-dimension-dialog__option'
          onClick={() => (isPending ? transfer.handleAdd(item) : transfer.handleRemove(item))}
        >
          <span
            class='alarm-dimension-dialog__option-name'
            v-overflow-tips
          >
            {formatDimension(item)}
          </span>
          <span
            class={[
              'icon-monitor',
              'alarm-dimension-dialog__option-icon',
              isPending ? 'icon-back-right' : 'icon-mc-close',
            ]}
          />
        </div>
      );
    }

    /** 渲染单侧维度面板 */
    function renderPanel(type: DimensionPanelType) {
      const isPending = type === 'pending';
      const title = isPending ? t('待选列表') : t('已选列表');
      const count = isPending ? transfer.pendingFields.value.length : transfer.selectedFields.value.length;
      const actionText = isPending ? t('全部添加') : t('全部移除');
      const keyword = isPending ? transfer.pendingKeyword.value : transfer.selectedKeyword.value;
      const handleAction = isPending ? transfer.handleAddAll : transfer.handleRemoveAll;
      const handleKeywordInput = isPending
        ? transfer.handlePendingSearchInput
        : transfer.handleSelectedSearchInput;

      return (
        <div class={['alarm-dimension-dialog__panel', isPending ? 'is-pending' : 'is-selected']}>
          <div class='alarm-dimension-dialog__panel-header'>
            <span class='alarm-dimension-dialog__panel-title'>{`${title}（${count}）`}</span>
            <span
              class='alarm-dimension-dialog__panel-action'
              onClick={handleAction}
            >
              {actionText}
            </span>
          </div>
          <div class='alarm-dimension-dialog__search'>
            <Input
              v-slots={{
                prefix: () => <i class='icon-monitor icon-mc-search alarm-dimension-dialog__search-icon' />,
              }}
              behavior='simplicity'
              modelValue={keyword}
              placeholder={t('请输入关键字')}
              size='small'
              onInput={handleKeywordInput}
            />
          </div>
          <div class='alarm-dimension-dialog__options'>
            {isPending
              ? transfer.filteredPendingFields.value.map(item => renderOption(item, true))
              : transfer.filteredSelectedSlots.value.map(slot =>
                  slot.item ? (
                    renderOption(slot.item, false)
                  ) : (
                    <div
                      key={`placeholder-${slot.key}`}
                      class='alarm-dimension-dialog__option is-placeholder'
                      aria-hidden='true'
                    />
                  )
                )}
          </div>
        </div>
      );
    }

    return {
      t,
      handleDialogShowChange,
      handleConfirm,
      handleCancel,
      renderPanel,
    };
  },
  render() {
    return (
      <Dialog
        width='min(640px, 100vw)'
        class='alarm-dimension-dialog'
        v-slots={{
          default: () => (
            <div class='alarm-dimension-dialog__body'>
              {this.renderPanel('pending')}
              <div class='alarm-dimension-dialog__operations'>
                <i class='icon-monitor icon-switch1' />
              </div>
              {this.renderPanel('selected')}
            </div>
          ),
          footer: () => (
            <div class='alarm-dimension-dialog__footer'>
              <Button
                theme='primary'
                onClick={this.handleConfirm}
              >
                {this.confirmText || this.t('确定')}
              </Button>
              <Button onClick={this.handleCancel}>{this.cancelText || this.t('取消')}</Button>
            </div>
          ),
        }}
        header-position='left'
        isShow={this.show}
        title={this.title || this.t('选择维度信息')}
        onUpdate:isShow={this.handleDialogShowChange}
      />
    );
  },
});
