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

import { Switch as TSwitch, MessagePlugin as TDesignMessage, Button as TButton, Popup as TPopup } from 'tdesign-vue-next';

import { defineComponent, ref, watch } from 'vue';

import useLocale from '@/shared/composables/use-locale';

import './index.scss';

export default defineComponent({
  emits: ["handle-finger-operate","handleFingerOperate","click-trigger","clickTrigger"],

  name: 'TimeCompare',
  props: {
    fingerOperateData: {
      type: Object,
      require: true,
    },
    requestData: {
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

    const patternSize = ref(0);
    const yearOnYearHour = ref(1);
    const isNear24 = ref(false);
    const isShowPopoverInstance = ref(false);
    const yearSwitch = ref(false);

    watch(
      () => [props.fingerOperateData, props.requestData.show_new_pattern],
      () => {
        const finger = props.fingerOperateData;
        isNear24.value = props.requestData.show_new_pattern;
        patternSize.value = finger.patternSize;
        yearSwitch.value = finger.yearSwitch;
        yearOnYearHour.value = finger.yearOnYearHour;
      },
      {
        immediate: true,
        deep: true,
      },
    );

    const changeCustomizeState = (val: boolean) => {
      emit('handle-finger-operate', 'fingerOperateData', { isShowCustomize: val });
    };

    const cancelPopover = () => {
      isShowPopoverInstance.value = false;
    };

    const openPopover = () => {
      emit('click-trigger');
      isShowPopoverInstance.value = true;
    };

    const handleTriggerClick = () => {
      if (!props.clusterSwitch) return;
      if (isShowPopoverInstance.value) {
        cancelPopover();
        return;
      }
      openPopover();
    };

    const handleVisibleChange = (visible: boolean, context?: { trigger?: string; e?: Event }) => {
      if (!visible && context?.trigger === 'document') {
        const target = context.e?.target as HTMLElement | undefined;
        if (target?.closest?.('.compared-select-option, .bk-select-dropdown, .t-select__dropdown')) {
          return;
        }
      }
      isShowPopoverInstance.value = visible;
    };

    const handleConfirm = () => {
      emit('handle-finger-operate', 'fingerOperateData', {
        yearSwitch: yearSwitch.value,
        yearOnYearHour: yearOnYearHour.value,
      });
      emit(
        'handle-finger-operate',
        'requestData',
        {
          year_on_year_hour: yearSwitch.value ? yearOnYearHour.value : 0,
        },
        true,
      );
      cancelPopover();
    };

    // 同比自定义输入
    const handleEnterCompared = (val: string) => {
      const matchVal = val.match(/^(\d+)h$/);
      if (!matchVal) {
        TDesignMessage("warning", { content: t('请按照提示输入') });
        return;
      }
      changeCustomizeState(true);
      const { comparedList: propComparedList } = props.fingerOperateData;
      const isRepeat = propComparedList.some((el: { id: number; }) => el.id === Number(matchVal[1]));
      if (isRepeat) {
        yearOnYearHour.value = Number(matchVal[1]);
        return;
      }
      propComparedList.push({
        id: Number(matchVal[1]),
        name: t('{n} 小时前', { n: matchVal[1] }),
      });
      emit('handle-finger-operate', 'fingerOperateData', {
        comparedList: propComparedList,
      });
      yearOnYearHour.value = Number(matchVal[1]);
    };

    const toggleYearSelect = (isSelect: boolean) => {
      if (!isSelect) {
        changeCustomizeState(true);
      }
    };

    expose({
      getValue: () => ({
        year_on_year_hour: yearSwitch.value ? yearOnYearHour.value : 0,
      }),
      hide: cancelPopover,
      show: openPopover,
    });

    return () => (
      <TPopup
        v-slots={{
          content: () => (
            <div class='time-compare-popover'>
                <div class='title-main'>{t('时间对比')}</div>
                <div class='piece-item'>
                  <span class='title'>{t('同比')}</span>
                  <div class='year-on-year'>
                    <TSwitch
                      value={yearSwitch.value}
                      
                      onChange={(value) => { if (typeof value === 'boolean') ((val: boolean) => (yearSwitch.value = val))(value); }}
                    />
                    <t-select
                      v-slots={{
                        panelBottomContent: () => (
                          <div>
                            <div class='compared-customize'>
                              {props.fingerOperateData.isShowCustomize ? (
                                <div
                                  class='customize-option'
                                  onClick={() => changeCustomizeState(false)}
                                >
                                  <span>{t('自定义')}</span>
                                </div>
                              ) : (
                                <div>
                                  <t-input
                                    placeholder={t('输入自定义同比，按 Enter 确认')}
                                    onEnter={handleEnterCompared}
                                  />
                                  <div class='compared-select-icon'>
                                    <span
                                      class='top-end'
                                      v-log-tooltip={t('自定义输入格式: 如 1h 代表一小时 h小时')}
                                    >
                                      <i class='bklog-icon bklog-help'></i>
                                    </span>
                                  </div>
                                </div>
                              )}
                            </div>
                          </div>
                        ),
                      }}
                      class='compared-select'
                      value={yearOnYearHour.value}
                      clearable={false}
                      disabled={!yearSwitch.value}
                      popupProps={{ overlayClassName: 'bklog-native-select-popup compared-select-option' }}
                      onPopupVisibleChange={toggleYearSelect}
                      onChange={(val: number) => (yearOnYearHour.value = val)}
                    >
                      {props.fingerOperateData.comparedList.map((option: { id: any; name: any; }) => (
                        <t-option
                          value={option.id}
                          key={option.id}
                          label={String(option.name ?? option.id ?? '')}
                        />
                      ))}
                    </t-select>
                  </div>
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
                    onClick={cancelPopover}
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
            type='shijian'
            class='trigger-icon'
          />
          <span>{t('时间对比')}</span>
        </div>
      </TPopup>
    );
  },
});
