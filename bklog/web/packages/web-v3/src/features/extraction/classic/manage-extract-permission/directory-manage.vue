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
  <div
    class="directory-manage-container"
    data-test-id="addNewExtractAuthManage_div_addNewExtractBox"
  >
    <div class="directory-manage">
      <div class="row-container">
        <div class="title">
          {{ $t('名称') }}
          <span class="required">*</span>
          <span
            v-log-tooltip="{ width: 200, content: $t('不同类别的授权用户，通过用户组名区分，单业务下唯一') }"
            class="bklog-icon bklog-info-fill"
          >
          </span>
        </div>
        <div class="content">
          <validate-input
            v-model:value.trim="manageStrategyData.strategy_name"
            style="width: 400px"
          />
        </div>
      </div>

      <div class="row-container">
        <div class="title">
          {{ $t('用户列表') }}
          <span class="required">*</span>
          <span
            v-if="allowCreate"
            v-log-tooltip="{
              width: 200,
              content: $t('多个QQ号粘贴请使用英文分号 “ ; ” 分隔 ，手动输入QQ号请键入 Enter 保存'),
            }"
            class="bklog-icon bklog-info-fill"
          ></span>
          <span
            v-else
            v-log-tooltip="{
              width: 200,
              content: $t('多个用户名粘贴请使用英文分号 “ ; ” 分隔 ，手动输入用户名请键入 Enter 保存'),
            }"
            class="bklog-icon bklog-info-fill"
          ></span>
        </div>
        <div class="content">
          <!-- <validate-user-selector
            v-model:value="manageStrategyData.user_list"
            :allow-create="allowCreate"
            :api="userApi"
            :placeholder="allowCreate ? $t('请输入QQ并按Enter结束（可多次添加）') : ''"
          /> -->
          <bk-user-selector
            style="width: 400px"
            :class="isError && 'is-error'"
            :placeholder="$t('请选择群成员')"
            :disabled="isExternal"
            :api="userApi"
            :empty-text="$t('无匹配人员')"
            :value="manageStrategyData.user_list"
            @blur="handleBlur()"
            @change="val => handleChangePrincipal(val)"
          >
          </bk-user-selector>
        </div>
      </div>

      <div class="row-container">
        <div class="title">
          {{ $t('授权目录') }}
          <span class="required">*</span>
          <span
            v-log-tooltip="{ width: 200, content: $t('目录以 / 结尾，windows 服务器以 /cygdrive/ 开头') }"
            class="bklog-icon bklog-info-fill"
          ></span>
        </div>
        <div class="content">
          <div
            v-for="(item, index) in manageStrategyData.visible_dir"
            :key="index"
            class="flex-box add-minus-component visible-dir"
          >
            <validate-input
              v-model:value.trim="manageStrategyData.visible_dir[index]"
              style="width: 256px; margin-right: 4px"
              :validator="validateVisibleDir"
            />
            <span
              class="bk-icon icon-plus-circle"
              @click="handleAddVisibleDir"
            ></span>
            <span
              v-show="manageStrategyData.visible_dir.length > 1"
              class="bk-icon icon-minus-circle"
              @click="manageStrategyData.visible_dir.splice(index, 1)"
            ></span>
          </div>
        </div>
      </div>

      <div class="row-container">
        <div class="title">
          {{ $t('文件后缀') }}
          <span class="required">*</span>
          <span
            v-log-tooltip="$t('请输入不带点号(.)的后缀名，匹配任意文件可填写星号(*)')"
            class="bklog-icon bklog-info-fill"
          ></span>
        </div>
        <div class="content">
          <div
            v-for="(item, index) in manageStrategyData.file_type"
            :key="index"
            class="flex-box add-minus-component file-type"
          >
            <validate-input
              v-model:value.trim="manageStrategyData.file_type[index]"
              style="width: 256px; margin-right: 4px"
              :validator="validateFileExtension"
            />
            <span
              class="bk-icon icon-plus-circle"
              @click="handleAddFileType"
            ></span>
            <span
              v-show="manageStrategyData.file_type.length > 1"
              class="bk-icon icon-minus-circle"
              @click="manageStrategyData.file_type.splice(index, 1)"
            ></span>
          </div>
        </div>
      </div>

      <div class="row-container">
        <div class="title">
          {{ $t('授权目标') }}
          <span class="required">*</span>
        </div>
        <div class="content">
          <div class="flex-box">
            <t-button
              size="small"
              @click="showSelectDialog = true"
              >+ {{ $t('选择目标') }}</t-button
            >
            <div class="select-text">
              <i18n path="已选择{0}个节点">
                <span
                  v-if="manageStrategyData.modules.length"
                  class="primary"
                >
                  {{ manageStrategyData.modules.length }}
                </span>
                <span
                  v-else
                  class="error"
                  >{{ manageStrategyData.modules.length }}</span
                >
              </i18n>
            </div>
          </div>
          <!-- <log-ip-selector
            mode="dialog"
            :height="670"
            v-model:show-dialog="showSelectDialog"
            :value="{}"
            :panel-list="['dynamicTopo']"
            @change="handleConfirmSelect"
          /> -->
          <module-select
            :selected-modules="manageStrategyData.modules"
            :selected-type="manageStrategyData.select_type"
            v-model:show-select-dialog="showSelectDialog"
            @confirm="handleConfirmSelect"
          />
        </div>
      </div>

      <div class="row-container">
        <div class="title">
          {{ $t('执行人') }}
          <span class="required">*</span>
          <span
            v-log-tooltip="{
              width: 200,
              content: $t('全局设置，下载过程中需使用job传输，将以执行人身份进行，请确保执行人拥有业务权限'),
            }"
            class="bklog-icon bklog-info-fill"
          >
          </span>
        </div>
        <div class="content">
          <div class="flex-box">
            <t-input
              style="width: 256px; margin-right: 10px"
              :class="!manageStrategyData.operator && 'is-input-error'"
              :value="manageStrategyData.operator"
              readonly
            >
            </t-input>
            <t-button
              :loading="isChangeOperatorLoading"
              size="small"
              @click="changeOperator"
              >{{ $t('改为我') }}</t-button
            >
          </div>
        </div>
      </div>
    </div>
    <div class="button-container">
      <t-button
        style="margin-right: 24px"
        :disabled="!isValidated"
        theme="primary"
        @click="handleConfirm"
      >
        {{ $t('确认') }}
      </t-button>
      <t-button theme="default" @click="handleCancel">
        {{ $t('取消') }}
      </t-button>
    </div>
  </div>
</template>

<script>
import { useApplicationStore } from '@/app/state/domains/application-store';
import { ServicesInstance } from '@/platform/services';

  import { getCurrentInstance } from 'vue';
  import { useSidebarDiff } from '@/shared/composables/use-sidebar-diff';

  // import LogIpSelector from '@/features/collection/ip-selector/log-ip-selector';
  import ModuleSelect from './module-select';
  import ValidateInput from './validate-input';
  // import ValidateUserSelector from './validate-user-selector';
  import BkUserSelector from '@/shared/ui/user-selector/legacy-contract';

  export default {
    setup() {
      const instance = getCurrentInstance();
      const sidebar = useSidebarDiff(() => ({ manageStrategyData: instance.proxy.manageStrategyData }));
      return {
        initSidebarFormData: sidebar.initSidebarFormData,
        handleCloseSidebar: sidebar.handleCloseSidebar,
        $isSidebarClosed: sidebar.isSidebarClosed,
      };
    },
  emits: ["confirm"],

    components: {
      // LogIpSelector,
      ModuleSelect,
      ValidateInput,
      // ValidateUserSelector,
      BkUserSelector,
    },

    props: {
      strategyData: {
        type: Object,
        default: () => ({
          strategy_name: '',
          user_list: [],
          visible_dir: [''],
          file_type: [''],
          select_type: '',
          modules: [],
          operator: '',
        }),
      },
      userApi: {
        type: String,
        required: true,
      },
      allowCreate: {
        type: Boolean,
        required: true,
      },
    },
    data() {
      // 避免后台造的数据为空数组
      const strategyData = structuredClone(this.strategyData);
      if (!strategyData.visible_dir?.length) {
        strategyData.visible_dir = [''];
      }
      if (!strategyData.file_type?.length) {
        strategyData.file_type = [''];
      }

      return {
        isChangeOperatorLoading: false,
        showSelectDialog: false,
        manageStrategyData: strategyData,
        isError: false,
      };
    },
    computed: {
      isValidated() {
        return (
          this.manageStrategyData.strategy_name &&
          this.manageStrategyData.user_list.length &&
          this.manageStrategyData.visible_dir.every(item => Boolean(this.validateVisibleDir(item))) &&
          this.manageStrategyData.file_type.every(item => Boolean(this.validateFileExtension(item))) &&
          this.manageStrategyData.modules.length &&
          this.manageStrategyData.operator
        );
      },
      isExternal() {
        return useApplicationStore().isExternal;
      },
    },
    mounted() {
      this.initSidebarFormData();
    },
    methods: {
      // 校验授权目录
      validateVisibleDir(val) {
        // 只允许：数字 字母 _-./
        // 不得出现 ./
        // 必须以 / 开头
        // 必须以 / 结尾

        return !/[^\w\-./]/.test(val) && !/\.\//.test(val) && val.startsWith('/') && val.endsWith('/');
      },
      // 校验文件后缀
      validateFileExtension(val) {
        return !val.startsWith('.') && val;
      },
      handleAddVisibleDir() {
        this.manageStrategyData.visible_dir.push('');
        this.$nextTick(() => {
          const inputList = this.$el.querySelectorAll('.visible-dir input');
          inputList[inputList.length - 1].focus();
        });
      },
      handleAddFileType() {
        this.manageStrategyData.file_type.push('');
        this.$nextTick(() => {
          const inputList = this.$el.querySelectorAll('.file-type input');
          inputList[inputList.length - 1].focus();
        });
      },
      // handleConfirmSelect(value) {
      //   const { node_list: nodeList, service_template_list: serviceTemplateList } = value;
      //   let selectType = '';
      //   let modules = [];
      //   if (nodeList.length) {
      //     selectType = 'topo';
      //     modules = nodeList;
      //   } else if (serviceTemplateList.length) {
      //     selectType = 'module';
      //     modules = serviceTemplateList;
      //   }
      //   this.manageStrategyData.select_type = selectType;
      //   this.manageStrategyData.modules = modules;
      // },
      handleConfirmSelect(selectType, modules) {
        this.manageStrategyData.select_type = selectType;
        this.manageStrategyData.modules = modules;
      },
      async changeOperator() {
        const { operator } = useApplicationStore().userMeta;
        if (operator) {
          this.manageStrategyData.operator = operator;
          return;
        }

        try {
          this.isChangeOperatorLoading = true;
          const res = await ServicesInstance.userInfo.getUsername();
          useApplicationStore().updateState({ userMeta: res.data });
          this.manageStrategyData.operator = res.data.operator;
        } catch (e) {
          console.warn(e);
        } finally {
          this.isChangeOperatorLoading = false;
        }
      },
      handleCancel() {
        this.$emit('confirm', null);
      },
      handleConfirm() {
        this.$emit('confirm', this.manageStrategyData);
      },
      handleChangePrincipal(val) {
        this.isError = !val.length;
        this.manageStrategyData.user_list = val;
      },
      handleBlur() {
        this.isError = !this.manageStrategyData.user_list.length;
      },
    },
  };
</script>

<style lang="scss" scoped>
  .directory-manage-container {
    position: relative;
    height: calc(100vh - 60px);
    padding: 0 0 50px;

    .directory-manage {
      height: 100%;
      padding: 0 0 20px;
      overflow: auto;

      .row-container {
        margin: 20px 24px 0;

        .title {
          margin-bottom: 8px;
          font-size: 12px;
          line-height: 20px;
          color: var(--bk-text-strong);

          .required {
            font-size: 16px;
            font-weight: bold;
            color: #ff5656;
          }

          .bklog-info-fill {
            font-size: 16px;
            color: var(--bk-text-caption);
            cursor: pointer;
          }
        }

        .flex-box {
          display: flex;
          align-items: center;

          .select-text {
            margin-left: 12px;
            font-size: 12px;
            line-height: 16px;

            .primary {
              color: var(--bklog-brand-primary);
            }

            .error {
              color: #ea3636;
            }
          }

          .is-input-error.t-input__wrap {
            :deep(.t-input__inner) {
              /* stylelint-disable-next-line declaration-no-important */
              border-color: var(--bklog-status-error-emphasis, #ff5656) !important;
            }
          }
        }

        .add-minus-component {
          margin-bottom: 8px;

          .bk-icon {
            padding: 4px;
            font-size: 20px;
            color: var(--bk-text-caption);
            cursor: pointer;
          }
        }
      }
    }

    .button-container {
      position: absolute;
      bottom: 0;
      display: flex;
      align-items: center;
      justify-content: flex-end;
      width: 100%;
      height: 50px;
      padding-right: 24px;
      background: var(--bklog-surface);
      border-top: 1px solid var(--bk-border-strong);
    }

    :deep(.is-error .user-selector-container) {
      border-color: #ff5656;
    }
  }
</style>
