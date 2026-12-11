<!--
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
-->

<template>
  <div :class="{ 'log-date-picker': true, 'is-custom-picker': isShowCustom }">
    <span
      v-if="isShowCustom"
      class="bk-icon icon-clock custom-clock"
    ></span>
    <div v-if="showShortcutTrigger" :class="['king-date-picker', isHome ? 'is-retrieve-home' : 'is-retrieve-detail']">
      <t-popup
        v-bind="pickerPopupProps"
        trigger="click"
        :visible="isShowDatePicker"
        :overlay-inner-style="{ padding: 0 }"
      >
        <template #content>
          <t-date-range-picker-panel
            v-if="isShowDatePicker"
            :value="datePickerValue"
            :presets="presets"
            enable-time-picker
            format="YYYY-MM-DD HH:mm:ss"
            @change="handleDateChange"
            @preset-click="handlePresetClick"
          />
        </template>
        <button
          type="button"
          :class="['native-date-trigger', isHome ? 'home-date-trigger' : 'trigger']"
          :aria-expanded="isShowDatePicker"
          data-test-id="frontPageSearch_div_timeSelect"
        >
          <span :class="isHome ? 'bklog-icon bklog-date-picker' : 'bk-icon icon-clock'" aria-hidden="true" />
          <span>{{ shortText || `${datePickerValue[0]} - ${datePickerValue[1]}` }}</span>
          <span
            v-if="!isHome"
            class="bk-icon icon-angle-down"
            :class="{ active: isShowDatePicker }"
            aria-hidden="true"
          />
        </button>
      </t-popup>
    </div>
    <t-date-range-picker
      v-else
      :class="[
        'king-date-picker',
        isHome ? 'is-retrieve-home' : 'is-retrieve-detail',
        isShowCustom ? 'is-defalut-picker' : '',
      ]"
      :clearable="false"
      :popup-props="pickerPopupProps"
      :presets="presets"
      :value="datePickerValue"
      data-test-id="frontPageSearch_div_timeSelect"
      enable-time-picker
      format="YYYY-MM-DD HH:mm:ss"
      value-type="YYYY-MM-DD HH:mm:ss"
      @change="handleDateChange"
      @preset-click="handlePresetClick"
    />
    <span
      v-if="isShowCustom"
      class="bk-icon icon-angle-down"
      :class="isShowDatePicker && 'active'"
    ></span>
  </div>
</template>

<script>
  import {
    DateRangePicker as TDateRangePicker,
    DateRangePickerPanel as TDateRangePickerPanel,
    Popup as TPopup,
  } from 'tdesign-vue-next';
  import { useRetrieveStore } from '@/app/state/domains/retrieve-store';
  import { allocateOverlayZIndex } from '@/shared/global/overlay';

  export default {
    components: { TDateRangePicker, TDateRangePickerPanel, TPopup },
    emits: ['update:datePickerValue', 'update:timeRange', 'date-picker-change'],

    props: {
      isHome: {
        type: Boolean,
        default: true,
      },
      timeRange: {
        // 显示自定义时间范围，customized 显示组件默认选择范围
        type: String,
        required: true,
      },
      datePickerValue: {
        type: Array,
        required: true,
      },
    },
    data() {
      return {
        isShowDatePicker: false,
        pickerZIndex: undefined,
        presetDate: null,
        shortTextEnum: {
          customized: '',
          '5s': this.$t('近 5 秒'),
          '5m': this.$t('近 5 分钟'),
          '15m': this.$t('近 15 分钟'),
          '30m': this.$t('近 30 分钟'),
          '1h': this.$t('近 1 小时'),
          '4h': this.$t('近 4 小时'),
          '12h': this.$t('近 12 小时'),
          '1d': this.$t('近 1 天'),
          [this.$t('近 5 秒')]: '5s',
          [this.$t('近 5 分钟')]: '5m',
          [this.$t('近 15 分钟')]: '15m',
          [this.$t('近 30 分钟')]: '30m',
          [this.$t('近 1 小时')]: '1h',
          [this.$t('近 4 小时')]: '4h',
          [this.$t('近 12 小时')]: '12h',
          [this.$t('近 1 天')]: '1d',
        },
        shortcuts: [
          {
            text: this.$t('近 5 秒'),
            value() {
              const end = new Date();
              const start = new Date();
              start.setTime(start.getTime() - 5 * 1000);
              return [start, end];
            },
          },
          {
            text: this.$t('近 5 分钟'),
            value() {
              const end = new Date();
              const start = new Date();
              start.setTime(start.getTime() - 1000 * 5 * 60);
              return [start, end];
            },
          },
          {
            text: this.$t('近 15 分钟'),
            value() {
              const end = new Date();
              const start = new Date();
              start.setTime(start.getTime() - 1000 * 15 * 60);
              return [start, end];
            },
          },
          {
            text: this.$t('近 30 分钟'),
            value() {
              const end = new Date();
              const start = new Date();
              start.setTime(start.getTime() - 1000 * 30 * 60);
              return [start, end];
            },
          },
          {
            text: this.$t('近 1 小时'),
            value() {
              const end = new Date();
              const start = new Date();
              start.setTime(start.getTime() - 1000 * 60 * 60);
              return [start, end];
            },
          },
          {
            text: this.$t('近 4 小时'),
            value() {
              const end = new Date();
              const start = new Date();
              start.setTime(start.getTime() - 1000 * 60 * 60 * 4);
              return [start, end];
            },
          },
          {
            text: this.$t('近 12 小时'),
            value() {
              const end = new Date();
              const start = new Date();
              start.setTime(start.getTime() - 1000 * 60 * 60 * 12);
              return [start, end];
            },
          },
          {
            text: this.$t('近 1 天'),
            value() {
              const end = new Date();
              const start = new Date();
              start.setTime(start.getTime() - 1000 * 60 * 60 * 24);
              return [start, end];
            },
          },
        ],
      };
    },
    computed: {
      pickerPopupProps() {
        return {
          placement: this.isHome ? 'bottom-left' : 'bottom-right',
          zIndex: this.pickerZIndex,
          onVisibleChange: this.handleOpenChange,
        };
      },
      presets() {
        return Object.fromEntries(this.shortcuts.map(({ text, value }) => [text, value]));
      },
      showShortcutTrigger() {
        return !this.customTime && (!this.isHome || !!this.shortText);
      },
      shortText() {
        return this.shortTextEnum[this.timeRange];
      },
      customTime() {
        // 需要支持时间可编辑，当选择了具体时间时不展示slot内容
        return this.timeRange === 'customized';
      },
      isShowCustom() {
        return this.customTime && !this.isHome;
      },
    },
    mounted() {
      useRetrieveStore().updateCachePickerValue([...this.datePickerValue]);
      useRetrieveStore().updateCacheTimeRange(this.timeRange);
      window.bus.$on('changeTimeByChart', this.handleChangeTimeByChart);
    },
    beforeUnmount() {
      window.bus.$off('changeTimeByChart', this.handleChangeTimeByChart);
    },
    methods: {
      handleDateChange(date, { trigger } = {}) {
        if (date?.length !== 2) return;
        if (trigger === 'preset') {
          // TDesign emits change before it supplies the selected preset's label.
          this.presetDate = date;
          return;
        }
        if (trigger !== 'pick') return this.commitDate(date, 'customized');
      },
      handlePresetClick({ preset }) {
        const [label] = Object.keys(preset);
        const date = this.presetDate;
        this.presetDate = null;
        if (date) return this.commitDate(date, this.shortTextEnum[label] ?? 'customized');
      },
      handleOpenChange(state) {
        if (state && !this.isShowDatePicker) this.pickerZIndex = allocateOverlayZIndex('DROPDOWN');
        this.isShowDatePicker = state;
      },
      async commitDate(date, timeRange) {
        const changed = timeRange !== this.timeRange ||
          (timeRange === 'customized' && date.some((value, index) => value !== this.datePickerValue[index]));
        const store = useRetrieveStore();
        store.updateCachePickerValue(date);
        store.updateCacheTimeRange(timeRange);
        this.$emit('update:datePickerValue', date);
        this.$emit('update:timeRange', timeRange);
        this.isShowDatePicker = false;
        if (changed) {
          await this.$nextTick();
          this.$emit('date-picker-change');
        }
      },
      handleChangeTimeByChart(datePickerValue, timeRange) {
        this.$emit('update:datePickerValue', datePickerValue);
        this.$emit('update:timeRange', timeRange);
        window.bus.$emit('retrieveWhenChartChange');
      },
    },
  };
</script>

<style lang="scss" scoped>
  /* stylelint-disable no-descending-specificity */
  .log-date-picker {
    display: flex;
    align-items: center;

    &.is-custom-picker {
      height: 52px;
      padding-left: 17px;
      border-left: 1px solid var(--bklog-surface-component);
    }

    .king-date-picker {
      .native-date-trigger {
        padding: 0;
        font: inherit;
        color: inherit;
        background: transparent;
        border: 0;
        cursor: pointer;
      }

      &.is-retrieve-home {
        width: 320px;

        :deep(.t-range-input) {
          line-height: 30px;
          background: var(--bklog-surface);
          border-color: var(--bklog-surface);
        }

        .home-date-trigger {
          display: flex;
          gap: 8px;
          align-items: center;
          padding: 0 8px;
          line-height: 30px;
        }

        :deep(.icon-date-picker) {
          position: absolute;
          top: 7px;
          left: 7px;
          font-size: 18px;
        }
      }

      &.is-retrieve-detail {
        width: auto;

        .trigger {
          display: flex;
          align-items: center;
          height: 52px;
          line-height: 22px;
          white-space: nowrap;
          cursor: pointer;

          .icon-clock {
            padding: 0 5px 0 17px;
            font-size: 14px;
            color: var(--bk-text-body);
          }

          .icon-angle-down {
            margin: 0 10px;
            font-size: 22px;
            color: var(--bk-text-body);
            transition: transform 0.3s;

            &.active {
              transition: transform 0.3s;
              transform: rotate(-180deg);
            }
          }

          &::before {
            position: absolute;
            top: 20px;
            left: 0;
            width: 1px;
            height: 14px;
            content: '';
            background-color: var(--bk-border-strong);
          }

          &:hover {
            color: var(--bklog-brand-primary);

            .icon-clock,
            .icon-angle-down {
              color: var(--bklog-brand-primary);
            }
          }
        }
      }

      &.is-defalut-picker {
        min-width: 268px;

        :deep(.t-range-input) {
          padding-right: 0;
          padding-left: 5px;
          border: none;
        }

        :deep(.t-range-input__suffix) {
          display: none;
        }
      }
    }

    .custom-clock {
      font-size: 14px;
      color: var(--bk-text-body);
    }

    .icon-angle-down {
      margin: 0 10px 0 0;
      font-size: 22px;
      color: var(--bk-text-body);
      transition: transform 0.3s;

      &.active {
        transition: transform 0.3s;
        transform: rotate(-180deg);
      }
    }

    &.is-custom-picker:hover {
      .custom-clock,
      .icon-angle-down,
      :deep(.t-range-input) {
        color: var(--bklog-brand-primary);
      }
    }
  }
</style>
