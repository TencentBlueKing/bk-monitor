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

import { Alert as TAlert, Checkbox as TCheckbox, Button as TButton, Popup as TPopup } from 'tdesign-vue-next';

import { computed, defineComponent, ref, watch } from 'vue';
import useLocale from '@/shared/composables/use-locale';

import './index.scss';

export default defineComponent({
  emits: ["handle-finger-operate","handleFingerOperate","click-trigger","clickTrigger","open-dimension-split","openDimensionSplit"],

  name: 'TemporaryGroup',
  props: {
    fingerOperateData: {
      type: Object,
      require: true,
    },
    clusterSwitch: {
      type: Boolean,
      default: false,
    },
    indexId: {
      type: String,
      require: true,
    },
  },
  setup(props, { emit, expose }) {
    const { t } = useLocale();

    const group = ref<string[]>([]);
    const isShowPopoverInstance = ref(false);

    const groupList = computed(() =>
      props.fingerOperateData.groupList.filter(
(        item: { id: string; }) =>
          !props.fingerOperateData.dimensionList.includes(item.id) &&
          !['dtEventTimeStamp', 'time', 'iterationIndex', 'gseIndex'].includes(item.id),
      ),
    );

    watch(
      () => props.fingerOperateData,
      () => {
        initLocalValue();
      },
      {
        deep: true,
      },
    );

    const closePopover = () => {
      isShowPopoverInstance.value = false;
    };

    const openPopover = () => {
      initLocalValue();
      emit('click-trigger');
      isShowPopoverInstance.value = true;
    };

    const handleTriggerClick = () => {
      if (!props.clusterSwitch) return;
      if (isShowPopoverInstance.value) {
        closePopover();
        return;
      }
      openPopover();
    };

    const handleVisibleChange = (visible: boolean, context?: { trigger?: string; e?: Event }) => {
      if (!visible && context?.trigger === 'document') {
        const target = context.e?.target as HTMLElement | undefined;
        if (target?.closest?.('.quick-filter-selected-ext, .bk-select-dropdown, .t-select__dropdown')) {
          return;
        }
      }
      isShowPopoverInstance.value = visible;
    };

    const renderAlertMessage = () => (
      <i18n path='满足临时的分组需求，刷新不会保存（如需固化下来，请使用“{0}”功能)'>
        <span class='quick-filter-alert-phrase'>
          <button
            class='quick-filter-alert-link'
            type='button'
            onClick={() => emit('open-dimension-split')}
          >
            {t('维度拆分')}
          </button>
        </span>
      </i18n>
    );

    const handleConfirm = () => {
      emit('handle-finger-operate', 'fingerOperateData', {
        selectGroupList: group.value,
      });
      emit(
        'handle-finger-operate',
        'requestData',
        {
          group_by: [...group.value],
        },
        true,
      );
      closePopover();
    };

    const initLocalValue = () => {
      const finger = props.fingerOperateData;
      group.value = finger.selectGroupList;
    };

    expose({
      getValue: () => group.value,
      hide: closePopover,
      show: openPopover,
    });

    return () => (
      <TPopup
        v-slots={{
          content: () => (
            <div class='temporary-group-popover'>
                <div class='title-main'>{t('临时分组')}</div>
                <TAlert
                  v-slots={{
                    message: renderAlertMessage,
                  }}
                  theme={'info'}
                  style='color: var(--bklog-text-strong, var(--bk-text-body))' data-v2-display='alert'
                ></TAlert>
                <div class='piece-item'>
                  <span class='title'>{t('分组')}</span>
                  <t-select
                    clearable
                    value={group.value}
                    popupProps={{
                      overlayClassName: 'bklog-native-select-popup quick-filter-selected-ext',
                      overlayInnerStyle: { maxHeight: '140px', overflowY: 'auto' },
                    }}
                    multiple
                    filterable
                    onChange={(val: string[]) => (group.value = val)}
                  >
                    {groupList.value.map((option: { id: string; name: any; }) => (
                      <t-option
                        value={option.id}
                        key={option.id}
                        label={String(option.name ?? option.id ?? '')}
                      >
                        <TCheckbox
                          checked={group.value.includes(option.id)}
                          title={option.name}
                        >
                          {option.name}
                        </TCheckbox>
                      </t-option>
                    ))}
                  </t-select>
                </div>
                <div class='popover-button'>
                  <TButton
                    size='small'
                    theme='primary'
                    onClick={handleConfirm}
                  >
                    {t('确定')}
                  </TButton>
                  <TButton
                    size='small'
                    theme='default'
                    onClick={closePopover}
                  >
                    {t('取消')}
                  </TButton>
                </div>
              </div>
          ),
        }}
        overlayClassName='quick-filter-panel-popover'
        disabled={!props.clusterSwitch}
        showArrow={false}
        trigger='manual'
        visible={isShowPopoverInstance.value}
        placement='bottom-left'
        onVisibleChange={handleVisibleChange}
      >
        <div class='quick-filter-trigger-main' onClick={handleTriggerClick}>
          <log-icon
            type='group'
            class='trigger-icon'
          />
          <span>{t('临时分组')}</span>
        </div>
      </TPopup>
    );
  },
});
