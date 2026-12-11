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
    :close-on-overlay-click="false"
    :close-on-esc-keydown="true"
    :close-btn="false"
    :width="800"
    :footer="true"
    :top="'120'"
    :attach="'body'"
    :visible="visible"
    :header="dialogTitle"
    @close="() => { (closeDialog)(); }"
    :confirm-loading="confirmLoading || isDialogConfirming(handleConfirm)"
    @confirm="() => !confirmLoading && runDialogConfirmation(handleConfirm)"
  >
    <div
      class="link-config-form"
      data-test-id="addNewLinkConfig_div_linkConfigForm"
    >
      <t-form
        required-mark-position="right"
        ref="form"
        class="king-form"
        :label-width="220"
        :data="formData"
        :rules="rules"
      >
        <t-form-item
          :label="$t('链路名称')"
          name="link_group_name"
          required-mark
        >
          <t-input
            v-model="formData.link_group_name"
            style="width: 380px"
            :clearable="true"
            data-test-id="linkConfigForm_div_linkName"
            placeholder=""
          ></t-input>
        </t-form-item>
        <t-form-item
          :label="$t('允许的空间')"
          name="bk_biz_id"
          required-mark
        >
          <t-select
            v-model:value="formData.bk_biz_id"
            style="width: 380px"
            :clearable="false"
            :options="nativeSpaceOptions(projectList, [formData.bk_biz_id])"
            :scroll="{ type: 'virtual' }"
            :popup-props="{ overlayClassName: 'bklog-native-select-popup' }"
            data-test-id="linkConfigForm_select_selectPermitted"
            filterable
          />
        </t-form-item>
        <t-form-item
          label="Kafka"
          name="kafka_cluster_id"
          required-mark
        >
          <t-select
            :popup-props="{ overlayClassName: 'bklog-native-select-popup' }"
            v-model:value="formData.kafka_cluster_id"
            style="width: 380px"
            :clearable="false"
            data-test-id="linkConfigForm_select_selectKafka"
          >
            <t-option
              v-for="item in selectData.kafka"
              :value="item.cluster_id"
              :key="item.cluster_id"
              :label="String(item.cluster_name ?? item.cluster_id ?? '')"
            >
            </t-option>
          </t-select>
        </t-form-item>
        <t-form-item
          label="Transfer"
          name="transfer_cluster_id"
          required-mark
        >
          <t-select
            :popup-props="{ overlayClassName: 'bklog-native-select-popup' }"
            v-model:value="formData.transfer_cluster_id"
            style="width: 380px"
            :clearable="false"
            data-test-id="linkConfigForm_select_selectTransfer"
          >
            <t-option
              v-for="item in selectData.transfer"
              :value="item.cluster_id"
              :key="item.cluster_id"
              :label="String(item.cluster_name ?? item.cluster_id ?? '')"
            >
            </t-option>
          </t-select>
        </t-form-item>
        <t-form-item
          :label="$t('ES集群')"
          name="es_cluster_ids"
          required-mark
        >
          <t-select
            :popup-props="{ overlayClassName: 'bklog-native-select-popup' }"
            v-model:value="formData.es_cluster_ids"
            style="width: 380px"
            :clearable="false"
            data-test-id="linkConfigForm_select_selectEsClusterIds"
            multiple
          >
            <t-option
              v-for="item in selectData.es"
              :value="item.cluster_id"
              :key="item.cluster_id"
              :label="String(item.cluster_name ?? item.cluster_id ?? '')"
            >
            </t-option>
          </t-select>
        </t-form-item>
        <t-form-item :required-mark="false"
          :label="$t('是否启用')"
          name="is_active"
        >
          <t-checkbox
            v-model="formData.is_active"
            data-test-id="linkConfigForm_checkbox_isEnable"
          ></t-checkbox>
        </t-form-item>
        <t-form-item :required-mark="false"
          :label="$t('备注')"
          name="description"
        >
          <t-textarea
            v-model="formData.description"
            style="width: 380px"
            :maxlength="64"
            data-test-id="linkConfigForm_input_Remark"
          >
          </t-textarea>
        </t-form-item>
      </t-form>
    </div>
  </t-dialog>
</template>

<script>
import { runDialogConfirmation, isDialogConfirming } from '@/shared/ui/dialog/run-dialog-confirmation';

  import { assertValidForm } from '@/shared/ui/form/validate';
  import { ServicesInstance } from '@/platform/services';

  import { ref } from 'vue';
  import { useSpaceSelector } from '@/shared/composables/use-space-selector';

  export default {
    setup() {
      const { nativeSpaceOptions } = useSpaceSelector(ref([]), { spaceMultiple: false, isUseMark: false });
      return { nativeSpaceOptions };
    },
  emits: ["show-update-list","showUpdateList","update:visible"],

    props: {
      visible: {
        type: Boolean,
        default: false,
      },
      type: {
        type: String,
        default: 'create',
      },
      projectList: {
        type: Array,
        required: true,
      },
      dataSource: {
        type: Object,
        default() {
          return {};
        },
      },
      selectData: {
        type: Object,
        required: true,
      },
    },
    data() {
      return {
        dialogTitle: '',
        confirmLoading: false,
        formData: {},
        rules: {
          link_group_name: [
            {
              required: true,
              message: this.$t('必填项'),
              trigger: 'blur',
            },
          ],
          bk_biz_id: [
            {
              required: true,
              message: this.$t('必填项'),
              trigger: 'blur',
            },
          ],
          kafka_cluster_id: [
            {
              required: true,
              message: this.$t('必填项'),
              trigger: 'blur',
            },
          ],
          transfer_cluster_id: [
            {
              required: true,
              message: this.$t('必填项'),
              trigger: 'blur',
            },
          ],
          es_cluster_ids: [
            {
              required: true,
              message: this.$t('必填项'),
              trigger: 'blur',
            },
          ],
        },
      };
    },
    watch: {
      visible(val) {
        if (val) {
          this.dialogTitle = this.type === 'create' ? this.$t('新建链路配置') : this.$t('编辑链路配置');
          this.formData = structuredClone(this.dataSource);
          this.$refs.form.clearValidate();
        }
      },
    },
    methods: {
    runDialogConfirmation,
    isDialogConfirming,
      async handleConfirm() {
        try {
          this.confirmLoading = true;
          await assertValidForm(this.$refs.form);
          const formData = { ...this.formData };
          formData.bk_biz_id = Number(formData.bk_biz_id);
          if (this.type === 'create') {
            // 新建
            await ServicesInstance.linkConfiguration.createLink({
              data: formData,
            });
            this.messageSuccess(this.$t('创建成功'));
          } else {
            // 编辑
            await ServicesInstance.linkConfiguration.updateLink({
              data: formData,
              params: {
                data_link_id: this.formData.data_link_id,
              },
            });
            this.messageSuccess(this.$t('修改成功'));
          }
          this.$emit('show-update-list');
          this.closeDialog();
        } catch (e) {
          console.warn(e);
          await this.$nextTick();
          this.$emit('update:visible', true);
        } finally {
          this.confirmLoading = false;
        }
      },
      closeDialog() {
        // 通过父组件关闭对话框
        this.$emit('update:visible', false);
      },
    },
  };
</script>

<style lang="scss" scoped>
  .link-config-form {
    :deep(.bk-form-content) {
      position: relative;

      .form-error-tip {
        position: absolute;
        top: 32px;
        margin: 0;
      }
    }
  }
</style>

<style lang="scss">
@use '@/shared/styles/space-tag-option' as *;
</style>
