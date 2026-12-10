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
  <div class="match-container justify-sb">
    <div
      v-if="isEdit || onlyShowSelectEdit"
      class="customize-box"
    >
      <div class="customize-left justify-sb">
        <t-form
          required-mark-position="right"
          ref="keyRef"
          class="fill-key"
          :label-width="0"
          :data="verifyData"
          :rules="rules"
        >
          <t-form-item :required-mark="false" name="matchKey">
            <t-input
              v-model="verifyData.matchKey"
              clearable
              placeholder=""
            ></t-input>
          </t-form-item>
        </t-form>
        <t-select
          v-model:value="matchOperator"
          class="fill-operate"
          :clearable="false"
          :popup-props="{ overlayClassName: 'bklog-native-select-popup', overlayInnerStyle: { minWidth: '116px' } }"
          @change="() => handleOperateChange(false)"
        >
          <t-option
            v-for="item of expressOperatorList"
            :value="item.id"
            :key="item.id"
            :label="String(item.name ?? item.id ?? '')"
          >
          </t-option>
        </t-select>
      </div>
      <div class="customize-right justify-sb">
        <t-input
          v-show="!expressInputIsDisabled && !isHaveCompared"
          v-model.trim="matchValue"
          :class="`fill-value ${isValueError && 'input-error'}`"
          clearable
          placeholder=""
        >
        </t-input>
        <bk-tag-input
          v-show="isHaveCompared"
          v-model="matchValueArr"
          :ext-cls="`fill-value ${isValueError && 'tag-input-error'}`"
          allow-create
          free-paste
          has-delete-icon
          @blur="handleValueBlur"
        >
        </bk-tag-input>
        <div class="add-operate flex-ac">
          <span
            class="bk-icon icon-check-line"
            @click="handleAddMatch"
          ></span>
          <span
            class="bk-icon icon-close-line-2"
            @click="handleCancelMatch"
          ></span>
        </div>
      </div>
    </div>
    <template v-if="!onlyShowSelectEdit">
      <div
        v-show="!isEdit"
        class="specify-main match-container justify-sb"
      >
        <div :class="['specify-box', { 'is-edit': showEdit }]">
          <div class="specify-container">
            <span
              v-log-overflow-tips
              class="title-overflow"
              >{{ matchItem.key }}</span
            >
          </div>
          <div class="specify-container">
            <t-select
              v-if="!isDialogItem"
              v-model:value="matchOperator"
              class="select-operator"
              :clearable="false"
              :popup-props="{ overlayClassName: 'bklog-native-select-popup', overlayInnerStyle: { minWidth: '116px' } }"
              @change="() => handleOperateChange(true)"
            >
              <t-option
                v-for="item of expressOperatorList"
                :value="item.id"
                :key="item.id"
                :disabled="checkOperatorDisabled(item.id)"
                :label="String(item.name ?? item.id ?? '')"
              >
              </t-option>
            </t-select>
            <div
              v-else
              class="operator"
            >
              {{ matchItem.operator }}
            </div>
            <span
              v-log-overflow-tips
              class="title-overflow"
              >{{ matchItem.value || '-' }}</span
            >
          </div>
        </div>
        <div
          v-if="showEdit"
          class="edit flex-ac"
        >
          <span
            class="bk-icon icon-edit-line"
            @click="handleEditItem"
          ></span>
          <span
            class="bk-icon icon-close-line-2"
            @click="handleDeleteItem"
          ></span>
        </div>
      </div>
    </template>
  </div>
</template>
<script>
  import { assertValidForm } from '@/shared/ui/form/validate';

  export default {
  emits: ["cancel-edit","cancelEdit","delete-item","deleteItem"],

    props: {
      matchItem: {
        type: Object,
        default: () => ({
          key: '',
          operator: 'In',
          value: '',
        }),
      },
      onlyShowSelectEdit: {
        type: Boolean,
        default: false,
      },
      showEdit: {
        type: Boolean,
        default: false,
      },
      submitEdit: {
        type: Function,
      },
      activeLabelEditID: {
        type: String,
        default: '',
      },
      labelSelector: {
        type: Array,
        require: true,
      },
      isDialogItem: {
        type: Boolean,
        default: false,
      },
      isLabelEdit: {
        type: Boolean,
        default: true,
      },
    },
    data() {
      return {
        verifyData: {
          matchKey: '',
        },
        rules: {
          matchKey: [
            {
              validator: this.checkName,
              message: this.$t('标签名称不符合正则{n}', { n: '([A-Za-z0-9][-A-Za-z0-9_.]*)?[A-Za-z0-9]' }),
              trigger: 'blur',
            },
            {
              required: true,
              message: this.$t('必填项'),
              trigger: 'blur',
            },
          ],
        },
        matchValue: '', // 自定义匹配值
        matchValueArr: [],
        matchOperator: 'In', // 自定义匹配操作
        catchOperator: 'In',
        expressOperatorList: [
          {
            // 表达式操作选项
            id: '=',
            name: '=',
          },
          {
            id: 'In',
            name: 'In',
          },
          {
            id: 'NotIn',
            name: 'NotIn',
          },
          {
            id: 'Exists',
            name: 'Exists',
          },
          {
            id: 'DoesNotExist',
            name: 'DoesNotExist',
          },
        ],
        isValueError: false,
        matchExpressOption: [],
        isEdit: false, // select编辑
      };
    },
    computed: {
      expressInputIsDisabled() {
        return ['Exists', 'DoesNotExist'].includes(this.matchOperator);
      },
      isHaveCompared() {
        return ['In', 'NotIn'].includes(this.matchOperator);
      },
      labelKeyStrList() {
        return this.labelSelector.filter(item => this.matchItem.key !== item.key).map(item => item.key);
      },
      validateFrontCheck() {
        if (!this.expressInputIsDisabled) {
          const matchValueError = this.isHaveCompared ? !this.matchValueArr.length : !this.matchValue;
          // key value 不能为空
          if (matchValueError) {
            matchValueError && (this.isValueError = true);
            return false;
          }
        }
        return true;
      },
    },
    watch: {
      matchValue() {
        return (this.isValueError = false);
      },
      'matchValueArr.length': {
        handler() {
          return (this.isValueError = false);
        },
      },
      activeLabelEditID(val) {
        if (val !== this.matchItem?.id) this.isEdit = false;
      },
      matchItem: {
        immediate: true,
        handler(val) {
          if (val.operator) {
            this.matchOperator = val.operator || 'In';
          }
          if (!this.isLabelEdit) {
            this.expressOperatorList.shift();
          }
        },
      },
    },
    created() {},
    methods: {
      handleAddMatch() {
        assertValidForm(this.$refs.keyRef).then(() => {
          if (!this.validateFrontCheck) return;

          let goodJob = true;

          if (typeof this.submitEdit === 'function') {
            const value = this.expressInputIsDisabled
              ? ''
              : this.isHaveCompared
                ? this.matchValueArr.join(',')
                : this.matchValue;
            goodJob = this.submitEdit({
              key: this.verifyData.matchKey,
              operator: this.matchOperator,
              value,
            });
            if (typeof goodJob.then === 'function') {
              return goodJob.then(() => {
                this.resetStatus();
              });
            }
          }

          if (goodJob) {
            this.resetStatus();
          }
        });
      },
      handleCancelMatch() {
        if (!this.onlyShowSelectEdit) this.matchOperator = this.catchOperator;
        this.$emit('cancel-edit');
        this.isEdit = false;
      },
      handleEditItem() {
        const { key, operator, value } = this.matchItem;

        this.matchOperator = operator;
        this.catchOperator = operator;
        this.verifyData.matchKey = key;
        if (this.isHaveCompared) {
          const splitValue = value.split(',');
          this.matchValueArr = splitValue.length ? splitValue : [];
        } else {
          this.matchValue = value;
        }
        this.isEdit = true;
      },
      handleDeleteItem() {
        this.$emit('delete-item');
      },
      handleValueBlur(input, list) {
        if (!input) return;
        this.matchValueArr = !list.length ? [input] : [...new Set([...this.matchValueArr, input])];
      },
      checkName() {
        if (this.verifyData.matchKey === '') return true;

        return /^([A-Za-z0-9][-A-Za-z0-9_./]*)?[A-Za-z0-9]$/.test(this.verifyData.matchKey);
      },
      resetStatus() {
        this.isEdit = false;
        this.isValueError = false;
        this.matchValue = '';
        this.verifyData.matchKey = '';
        this.matchValueArr = [];
      },
      checkOperatorDisabled(id) {
        return !this.matchItem.value && ['=', 'In', 'NotIn'].includes(id);
      },
      handleOperateChange(isExternal = false) {
        if (isExternal) {
          const { key, value } = this.matchItem;
          if (this.isHaveCompared) {
            const splitValue = value.split(',');
            this.matchValueArr = splitValue[0] ? splitValue : [];
          } else {
            this.matchValue = value;
          }
          this.submitEdit({
            key,
            operator: this.matchOperator,
            value: this.expressInputIsDisabled ? '' : value,
            isExternal: true,
          });
        } else {
          if (this.isHaveCompared) {
            if (!this.matchValueArr.length && !!this.matchValue) {
              const splitValue = this.matchValue.split(',');
              this.matchValueArr = splitValue ? splitValue : [];
            }
          } else {
            if (!!this.matchValueArr.length && !this.matchValue) {
              this.matchValue = this.matchValueArr[0];
            }
          }
        }
      },
    },
  };
</script>
<style lang="scss" scoped>
@use '@/shared/styles/mixins/flex.scss' as *;
  /* stylelint-disable no-descending-specificity */
  .match-container {
    width: 100%;

    .is-disabled {
      cursor: no-drop;
      opacity: 0.6;

      .operator,
      .select-operator {
        /* stylelint-disable-next-line declaration-no-important */
        color: var(--bk-text-caption) !important;
      }
    }
  }

  .specify-main:hover .edit {
    visibility: visible;
  }

  .customize-box {
    display: flex;
    align-items: center;
    width: 100%;
    padding: 4px 0;

    .customize-left {
      flex-shrink: 0;
      width: 53%;
    }

    .customize-right {
      flex-shrink: 0;
      width: calc(47% - 60px);
    }

    .fill-key {
      position: relative;
      z-index: var(--bklog-z-dropdown);
      width: 100%;
      margin-right: -1px;

      :deep(.t-input__inner) {
        border-top-right-radius: 0;
        border-bottom-right-radius: 0;
      }
    }

    .fill-operate {
      min-width: 100px;
      margin-right: -1px;
      border-radius: 0;

      &.is-focus {
        z-index: var(--bklog-z-dropdown);
      }
    }

    .fill-value {
      flex-shrink: 0;
      width: 100%;

      .input {
        max-width: none;
      }

      :deep(.t-input__inner),
      :deep(> .t-input) {
        border-top-left-radius: var(--bklog-radius-none);
        border-bottom-left-radius: var(--bklog-radius-none);
      }
    }

    .add-operate {
      font-size: 18px;

      .bk-icon {
        cursor: pointer;
      }

      .icon-check-line {
        margin: 0 7px;
        color: #2dcb56;
      }

      .icon-close-line-2 {
        margin-right: 8px;
        color: var(--bk-text-disabled);
      }
    }
  }

  .flex-ac {
    @include flex-align();
  }

  .justify-sb {
    align-items: center;

    @include flex-justify(space-between);
  }

  :deep(.input-error .t-input__inner) {
    border-color: var(--bklog-status-error-emphasis, #ff5656);
  }

  :deep(.tag-input-error > .t-input:not(.t-input--focused, :focus-within)) {
    border-color: var(--bklog-status-error-emphasis, #ff5656);
  }

  .specify-box {
    display: flex;
    flex-flow: wrap;
    width: 100%;
    padding: 2px 8px;
    font-size: 12px;
    background: #f5f7fa;
    border-radius: 2px;

    .specify-container {
      display: flex;
      align-items: center;
      justify-content: flex-start;
      width: 50%;
      padding: 0 6px;
      overflow: hidden;
      line-height: 30px;

      .operator,
      %operator {
        height: 24px;
        padding: 0 6px;
        margin-right: 10px;
        font-weight: 700;
        line-height: 24px;
        color: #ff9c01;
        text-align: center;
        background: var(--bklog-surface);
        border-radius: 2px;
      }

      .select-operator {
        height: 24px;
        padding: 0;
        line-height: 24px;
        border: none;

        @extend %operator;

        :deep(.bk-select-angle) {
          display: none;
        }

        :deep(.bk-select-name) {
          padding: 0 6px;
        }
      }
    }
  }

  .is-edit {
    width: calc(100% - 60px);
  }

  .edit {
    font-size: 18px;
    color: var(--bk-text-caption);
    visibility: hidden;

    .bk-icon {
      cursor: pointer;
    }

    .icon-edit-line {
      margin: 0 8px;
      font-size: 16px;
    }

    .icon-close-line-2 {
      margin-right: 8px;
    }
  }
</style>
