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
  <DateRangePicker
    :class="['king-date-picker', { 'has-shortcut': shortText }]"
    :clearable="false"
    :label="shortText"
    :presets="presets"
    :value="timeValue"
    enable-time-picker
    format="YYYY-MM-DD HH:mm:ss"
    value-type="YYYY-MM-DD HH:mm:ss"
    presets-placement="left"
    @change="handleDateChange"
    @preset-click="handlePresetClick"
  />
</template>

<script>
  import { DateRangePicker } from 'tdesign-vue-next';

  export default {
  emits: ["update:time-value","update:timeValue","update:time-range","update:timeRange"],
    components: { DateRangePicker },

    props: {
      timeRange: {
        type: String,
        required: true,
      },
      timeValue: {
        type: Array,
        required: true,
      },
    },
    data() {
      const oneDay = 1000 * 60 * 60 * 24;
      const oneWeek = oneDay * 7;
      const oneMonth = oneDay * 30;
      return {
        shortcuts: [
          {
            text: this.$t('近一天'),
            value() {
              const end = new Date();
              const start = new Date();
              start.setTime(start.getTime() - oneDay);
              return [start, end];
            },
          },
          {
            text: this.$t('近一周'),
            value() {
              const end = new Date();
              const start = new Date();
              start.setTime(start.getTime() - oneWeek);
              return [start, end];
            },
          },
          {
            text: this.$t('近一月'),
            value() {
              const end = new Date();
              const start = new Date();
              start.setTime(start.getTime() - oneMonth);
              return [start, end];
            },
          },
          {
            text: this.$t('所有'),
            value() {
              const end = new Date();
              const start = new Date('2000-01-01');
              return [start, end];
            },
          },
        ],
        shortTextEnum: {
          [this.$t('近一天')]: '1d',
          [this.$t('近一周')]: '1w',
          [this.$t('近一月')]: '1m',
          [this.$t('所有')]: 'all',
          '1d': this.$t('近一天'),
          '1w': this.$t('近一周'),
          '1m': this.$t('近一月'),
          all: this.$t('所有'),
        },
      };
    },
    computed: {
      presets() {
        return Object.fromEntries(this.shortcuts.map(({ text, value }) => [text, value]));
      },
      shortText() {
        return this.shortTextEnum[this.timeRange];
      },
    },
    methods: {
      handleDateChange(date, { trigger }) {
        this.$emit('update:time-value', date);
        if (trigger !== 'preset') this.$emit('update:time-range', 'custom');
      },
      handlePresetClick({ preset }) {
        this.$emit('update:time-range', this.shortTextEnum[Object.keys(preset)[0]]);
      },
    },
  };
</script>

<style lang="scss" scoped>
  .king-date-picker {
    width: 300px;
    margin-right: 20px;
    background-color: var(--bklog-surface);

    :deep(.t-range-input.t-is-focused) {
      border-color: var(--bklog-brand-primary);
    }

    &.has-shortcut :deep(.t-range-input-popup) {
      .t-range-input__prefix {
        position: absolute;
        inset: 0 auto 0 var(--bklog-space-8);
        display: none;
        pointer-events: none;
      }

      &:not(.t-range-input-popup--visible) {
        .t-range-input__prefix {
          display: flex;
        }

        .t-range-input__inner-left,
        .t-range-input__inner-right,
        .t-range-input__inner-separator {
          opacity: 0;
        }
      }
    }
  }
</style>
