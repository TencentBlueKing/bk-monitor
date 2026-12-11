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
  <t-dialog
    attach="body"
    :close-on-overlay-click="false"
    :confirm-btn="$t('保存')"
    :header="$t('行首正则调试')"
    :visible="showDialog"
    :width="getDialogWidth"
    :top="dialogTop"
    @confirm="handleSave"
    @close="handleValueChange(false)"
  >
    <div class="multiline-reg-dialog-content">
      <t-form
        required-mark-position="right"
        ref="formRef"
        :label-width="getLabelWidth"
        :data="formData"
      >
        <t-form-item
          style="margin-bottom: 20px"
          :label="$t('日志样例')"
          :required-mark="true"
          :rules="notEmptyRule"
          name="log_sample"
        >
          <t-textarea
            v-model.trim="formData.log_sample"
            :autosize="{ minRows: 6, maxRows: 6 }"
          ></t-textarea>
        </t-form-item>
        <t-form-item
          style="margin-bottom: 20px"
          :label="$t('行首正则表达式')"
          :required-mark="true"
          :rules="notEmptyRule"
          name="multiline_pattern"
        >
          <t-input v-model.trim="formData.multiline_pattern"></t-input>
        </t-form-item>
      </t-form>
      <div
        :style="`padding-left: ${getLabelWidth}px;`"
        class="test-container"
      >
        <t-button
          class="mr15"
          :loading="isMatchLoading"
          theme="primary"
          @click="handleMatch"
        >
          {{ $t('匹配验证') }}
        </t-button>
        <div
          v-if="matchLines !== null"
          class="test-result"
        >
          <span :class="matchLines ? 'bk-icon icon-check-circle-shape' : 'bk-icon icon-close-circle-shape'"></span>
          <template v-if="matchLines">
            <i18n path="成功匹配 {0} 条日志">
              <span class="match-counts">{{ matchLines }}</span>
            </i18n>
          </template>
          <template v-else>{{ $t('未成功匹配') }}</template>
        </div>
      </div>
    </div>
  </t-dialog>
</template>

<script>
  import { assertValidForm } from '@/shared/ui/form/validate';
  import { useApplicationStore } from '@/app/state/domains/application-store';
import { ServicesInstance } from '@/platform/services';

  export default {
  emits: ["update:show-dialog","update:showDialog","update:old-pattern","update:oldPattern"],

    props: {
      showDialog: {
        type: Boolean,
        default: false,
      },
      oldPattern: {
        // 父组件输入的行首正则内容
        type: String,
        default: '',
      },
    },
    data() {
      const top = (window.innerHeight - 380) / 2;
      const dialogTop = top < 70 ? 70 : top;
      return {
        dialogTop,
        isMatchLoading: false, // 匹配验证
        formData: {
          log_sample: '', // 日志样例
          multiline_pattern: '', // 行首正则表达式
        },
        notEmptyRule: [
          {
            required: true,
            trigger: 'blur',
          },
        ],
        matchLines: null, // 匹配条数
      };
    },
    computed: {
      getDialogWidth() {
        return useApplicationStore().isEnLanguage ? '800' : '680';
      },
      getLabelWidth() {
        return useApplicationStore().isEnLanguage ? 215 : 124;
      },
    },
    methods: {
      handleValueChange(val) {
        this.$emit('update:show-dialog', val);
        if (val) {
          // 打开时填入采集页行首正则内容
          this.formData.multiline_pattern = this.oldPattern;
        } else {
          // 关闭时重置数据
          this.formData.log_sample = '';
          this.formData.multiline_pattern = '';
          this.matchLines = null;
        }
      },
      // 匹配验证
      async handleMatch() {
        try {
          await assertValidForm(this.$refs.formRef);
          this.isMatchLoading = true;
          const res = await ServicesInstance.collect.regexDebug({
            params: {
              collector_id: Number(this.$route.params.collectorId),
            },
            data: this.formData,
          });
          this.matchLines = res.data.match_lines;
        } catch (e) {
          console.warn(e);
          this.matchLines = 0;
        } finally {
          this.isMatchLoading = false;
        }
      },
      handleSave() {
        this.$emit('update:old-pattern', this.formData.multiline_pattern);
      },
    },
  };
</script>

<style lang="scss" scoped>
@use '@/shared/styles/mixins/scroller' as *;
  .multiline-reg-dialog-content {
    .test-container {
      display: flex;
      align-items: center;

      .test-result {
        display: flex;
        align-items: center;
        line-height: 20px;

        .bk-icon {
          margin-right: 6px;
          font-size: 12px;
        }

        .icon-check-circle-shape {
          color: #2dcb56;
        }

        .icon-close-circle-shape {
          color: #ea3636;
        }

        .match-counts {
          margin: 0 4px;
          font-weight: bold;
          color: var(--bklog-brand-primary);
        }
      }
    }

    :deep(.bk-label-text) {
      color: var(--bk-text-strong);
    }

    :deep(.bk-form-textarea) {
      @include scroller($backgroundColor: var(--bk-border-weak), $width: 4px);
    }
  }

  :deep(.bk-dialog-wrapper .bk-dialog-header) {
    line-height: 1.3;
  }
</style>
