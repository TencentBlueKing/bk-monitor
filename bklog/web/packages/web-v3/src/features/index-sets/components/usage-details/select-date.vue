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
  <t-date-range-picker
    class="king-date-picker"
    :clearable="false"
    :disabled="disabled"
    :popup-props="popupProps"
    :value="datePickerValue"
    enable-time-picker
    format="YYYY-MM-DD HH:mm:ss"
    value-type="YYYY-MM-DD HH:mm:ss"
    @change="handleDateChange"
  />
</template>

<script>
  import { DateRangePicker as TDateRangePicker } from 'tdesign-vue-next';
  import { allocateOverlayZIndex } from '@/shared/global/overlay';

  export default {
    components: { TDateRangePicker },
    emits: ['update:datePickerValue', 'date-picker-change'],

    props: {
      disabled: {
        type: Boolean,
        default: false,
      },
      datePickerValue: {
        type: Array,
        required: true,
      },
    },
    data() {
      return {
        pickerZIndex: undefined,
      };
    },
    computed: {
      popupProps() {
        return {
          placement: 'bottom-right',
          zIndex: this.pickerZIndex,
          onVisibleChange: visible => {
            if (visible) this.pickerZIndex = allocateOverlayZIndex('DROPDOWN');
          },
        };
      },
    },
    methods: {
      async handleDateChange(date) {
        const [start, end] = this.datePickerValue;
        if (date.length !== 2 || (start === date[0] && end === date[1])) return;
        this.$emit('update:datePickerValue', date);
        await this.$nextTick();
        this.$emit('date-picker-change');
      },
    },
  };
</script>

<style lang="scss" scoped>
  .king-date-picker {
    width: 320px;
    font-weight: normal;

    :deep(.t-range-input) {
      line-height: 30px;
      background: var(--bklog-surface);

      &.is-focus {
        border-color: var(--bklog-brand-primary);
      }
    }
  }
</style>
