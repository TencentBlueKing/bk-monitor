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
    class="repository-slider-container"
    data-test-id="archive_div_addNewStorehouse"
  >
    <t-drawer
      :size="typeof (676) === 'number' ? (676) + 'px' : (676)"
      :drawer-class-name="'bklog-compat-drawer'"
      :close-on-overlay-click="true"
      :close-on-esc-keydown="true"
      :footer="false"
      :attach="'body'"
      :visible="showSlider"
      :header="isEdit ? $t('编辑归档仓库') : $t('新建归档仓库')"
      @close="async () => { if (await (handleCloseSidebar)() === false) return; (updateIsShow)(); }"
    >
      <template #body v-if="showSlider">
        <div
          v-loading="{ loading: sliderLoading, indicator: renderDrawerInlineFormSkeleton }"
          class="repository-slider-content"
        >
          <t-form
            required-mark-position="right"
            v-if="!sliderLoading"
            ref="validateForm"
            class="king-form"
            :label-width="150"
            :data="formData"
            :rules="basicRules"
            label-align="top"
          >
            <h3 class="form-title">{{ $t('基础信息') }}</h3>
            <t-form-item
              class="es-cluster-item"
              :label="$t('ES集群')"
              :rules="basicRules.cluster_id"
              name="cluster_id"
              required-mark
            >
              <t-select
                clearable
                :popup-props="{ overlayClassName: 'bklog-native-select-popup' }"
                v-model:value="formData.cluster_id"
                data-test-id="addNewStorehouse_select_selectEsCluster"
                filterable
                @change="handleChangeCluster"
              >
                <t-option
                  v-for="option in esClusterList"
                  :value="option.storage_cluster_id"
                  :key="option.storage_cluster_id"
                  :label="String(option.storage_display_name ?? option.storage_cluster_id ?? '')"
                >
                  <div
                    v-if="!(option.permission && option.permission[authorityMap.MANAGE_ES_SOURCE_AUTH])"
                    class="option-slot-container no-authority"
                    @click.stop
                  >
                    <span class="text">
                      <span>{{ option.storage_display_name }}</span>
                    </span>
                    <span
                      class="apply-text"
                      @click="applyProjectAccess(option)"
                      >{{ $t('申请权限') }}</span
                    >
                  </div>
                  <div
                    v-else
                    v-log-overflow-tips
                    class="option-slot-container"
                  >
                    <span>{{ option.storage_display_name }}</span>
                  </div>
                </t-option>
              </t-select>
              <p
                v-if="esClusterSource"
                class="es-source"
              >
                <span>{{ $t('来源') }}：</span>
                <span>{{ esClusterSource }}</span>
              </p>
            </t-form-item>
            <h3 class="form-title">{{ $t('配置') }}</h3>
            <t-form-item
              class="repository-item"
              :label="$t('类型')"
              required-mark
            >
              <div
                v-for="card in repository"
                :key="card.name"
                :class="{ 'repository-card': true, 'is-active': formData.es_config.type === card.id }"
                :data-test-id="`addNewStorehouse_div_${card.id}`"
                @click="changeRepository(card)"
              >
                <span class="repository-name">{{ card.name }}</span>
                <img
                  class="card-image"
                  :src="card.image"
                />
              </div>
            </t-form-item>
            <t-alert data-v2-display="alert" :theme="'info'">
              <template #message>
                <div class="repository-alert">
                  <div v-if="formData.es_config.type === 'hdfs'">
                    <p>
                      {{ $t('1. 用户需要在hdfs设置的kerberos中创建给es使用的principal, 然后导出对应的keytab文件') }}
                    </p>
                    <p>{{ $t('2. 将keytab放es每个节点对应的目录中去') }}</p>
                  </div>
                  <div v-if="formData.es_config.type === 'fs'">
                    <p>{{ $t('本地目录配置说明') }}</p>
                  </div>
                  <div v-if="formData.es_config.type === 'cos'">
                    <p>{{ $t('COS的自动创建和关联，只能用于腾讯云') }}</p>
                  </div>
                </div>
              </template>
            </t-alert>
            <t-form-item
              :label="$t('仓库名称')"
              name="snapshot_repository_name"
              required-mark
            >
              <t-input
                v-model="formData.snapshot_repository_name"
                :placeholder="$t('只能输入英文、数字或者下划线')"
                data-test-id="addNewStorehouse_input_repoName"
              >
              </t-input>
            </t-form-item>
            <!-- HDFS -->
            <div
              v-if="formData.es_config.type === 'hdfs'"
              key="hdfs"
            >
              <t-form-item
                :label="$t('归档目录')"
                :name="formData.hdfsFormData.path"
                :rules="basicRules.path"
                required-mark
              >
                <t-input
                  v-model="formData.hdfsFormData.path"
                  data-test-id="addNewStorehouse_input_archiveCatalog"
                ></t-input>
              </t-form-item>
              <t-form-item
                :label="$t('HDFS地址')"
                :name="formData.hdfsFormData.uri"
                :rules="basicRules.uri"
                required-mark
              >
                <t-input
                  v-model="formData.hdfsFormData.uri"
                  data-test-id="addNewStorehouse_input_HDFSurl"
                >
                  <!-- <template slot="prepend">
                  <div class="group-text">hdfs://</div>
                </template> -->
                </t-input>
              </t-form-item>
              <t-form-item
                :name="formData.hdfsFormData.security.principal"
                :rules="basicRules.principal"
                label="Principal"
                required-mark
              >
                <div class="principal-item">
                  <t-switch
                    v-model="formData.hdfsFormData.isSecurity"
                    size="large"

                  >
                  </t-switch>
                  <t-input
                    v-model="formData.hdfsFormData.security.principal"
                    data-test-id="addNewStorehouse_input_principal"
                  ></t-input>
                </div>
              </t-form-item>
            </div>
            <!-- FS -->
            <div
              v-if="formData.es_config.type === 'fs'"
              key="fs"
            >
              <t-form-item
                :label="$t('归档目录')"
                :name="formData.fsFormData.location"
                :rules="basicRules.location"
                data-test-id="addNewStorehouse_input_archiveCatalog"
                required-mark
              >
                <t-input v-model="formData.fsFormData.location"></t-input>
              </t-form-item>
            </div>
            <!-- COS -->
            <div
              v-if="formData.es_config.type === 'cos'"
              key="cos"
            >
              <t-form-item
                :label="$t('归档目录')"
                :name="formData.cosFormData.base_path"
                :rules="basicRules.base_path"
                required-mark
              >
                <t-input
                  v-model="formData.cosFormData.base_path"
                  data-test-id="addNewStorehouse_input_archiveCatalog"
                ></t-input>
              </t-form-item>
              <t-form-item
                :label="$t('区域')"
                :name="formData.cosFormData.region"
                :rules="basicRules.region"
                required-mark
              >
                <t-input
                  v-model="formData.cosFormData.region"
                  data-test-id="addNewStorehouse_input_region"
                ></t-input>
              </t-form-item>
              <t-form-item
                :name="formData.cosFormData.access_key_id"
                :rules="basicRules.access_key_id"
                label="Secretld"
                required-mark
              >
                <t-input
                  v-model="formData.cosFormData.access_key_id"
                  data-test-id="addNewStorehouse_input_Secretld"
                ></t-input>
              </t-form-item>
              <t-form-item
                :name="formData.cosFormData.access_key_secret"
                :rules="basicRules.access_key_secret"
                label="SecretKey"
                required-mark
              >
                <t-input
                  v-model="formData.cosFormData.access_key_secret"
                  data-test-id="addNewStorehouse_input_SecretKey"
                  type="password"
                ></t-input>
              </t-form-item>
              <t-form-item
                :name="formData.cosFormData.app_id"
                :rules="basicRules.app_id"
                label="APPID"
                required-mark
              >
                <t-input
                  v-model="formData.cosFormData.app_id"
                  data-test-id="addNewStorehouse_input_APPID"
                ></t-input>
              </t-form-item>
              <t-form-item
                :label="$t('Bucket名字')"
                :name="formData.cosFormData.bucket"
                :rules="basicRules.bucket"
                required-mark
              >
                <t-input
                  v-model="formData.cosFormData.bucket"
                  data-test-id="addNewStorehouse_input_BucketName"
                ></t-input>
              </t-form-item>
            </div>
            <t-form-item :required-mark="false" style="margin-top: 40px">
              <t-button
                class="king-button mr10"
                :loading="confirmLoading"
                data-test-id="addNewStorehouse_button_submit"
                theme="primary"
                @click.stop.prevent="handleConfirm"
              >
                {{ $t('提交') }}
              </t-button>
              <t-button
                data-test-id="addNewStorehouse_button_cancel"
                @click="handleCancel"
                >{{ $t('取消') }}</t-button
              >
            </t-form-item>
          </t-form>
        </div>
      </template>
    </t-drawer>
  </div>
</template>

<script>
  import { assertValidForm } from '@/shared/ui/form/validate';
  import { renderDrawerInlineFormSkeleton } from '@/shared/ui/loading/drawer-skeleton';
import { mapState as mapPiniaState } from 'pinia';


import { useApplicationStore } from '@/app/state/domains/application-store';
import { requestPermission } from '@/shared/lib/permission-actions';
import { MessagePlugin as TDesignMessage } from 'tdesign-vue-next';
import { ServicesInstance } from '@/platform/services';

  import nativeAsset0 from '@/shared/assets/images/hdfs.png';
  import nativeAsset1 from '@/shared/assets/images/fs.png';
  import nativeAsset2 from '@/shared/assets/images/cos.png';
  import { getCurrentInstance } from 'vue';
  import { useSidebarDiff } from '@/shared/composables/use-sidebar-diff';
  import useFullscreenLoading from '@/shared/composables/use-fullscreen-loading';


  import * as authorityMap from '../../../../shared/lib/authority-map';

  const cosConfigForm = () => {
    return {
      app_id: '',
      access_key_id: '',
      access_key_secret: '',
      bucket: '',
      region: '',
      compress: true,
    };
  };

  const hdfsConfigForm = () => {
    return {
      uri: '',
      path: '',
      isSecurity: false,
      compress: true,
      security: {
        principal: '',
      },
    };
  };

  const fsConfigForm = () => {
    return {
      location: '',
    };
  };

  export default {
    setup() {
      const instance = getCurrentInstance();
      const sidebar = useSidebarDiff(() => ({ formData: instance.proxy.formData }));
      const { showFullscreenLoading } = useFullscreenLoading();
      return {
        initSidebarFormData: sidebar.initSidebarFormData,
        handleCloseSidebar: sidebar.handleCloseSidebar,
        $isSidebarClosed: sidebar.isSidebarClosed,
        showFullscreenLoading,
      };
    },
  emits: ["hidden","update:show-slider","update:showSlider","updated"],


    props: {
      showSlider: {
        type: Boolean,
        default: false,
      },
      editClusterId: {
        type: Number,
        default: null,
      },
    },
    data() {
      return {
        confirmLoading: false,
        sliderLoading: false,
        esClusterSource: '',
        esClusterList: [],
        repository: [
          { id: 'hdfs', name: 'HDFS', image: nativeAsset0 },
          { id: 'fs', name: this.$t('共享目录'), image: nativeAsset1 },
          { id: 'cos', name: 'COS', image: nativeAsset2 },
        ],
        formData: {
          cluster_id: '',
          snapshot_repository_name: '',
          es_config: {
            type: 'hdfs',
          },
          cosFormData: cosConfigForm(),
          hdfsFormData: hdfsConfigForm(),
          fsFormData: fsConfigForm(),
        },
        requiredRules: {
          required: true,
          trigger: 'blur',
        },
        basicRules: {},
      };
    },
    computed: {
      ...mapPiniaState(useApplicationStore, {
        bkBizId: 'bkBizId',
      }),
      authorityMap() {
        return authorityMap;
      },
      isEdit() {
        return this.editClusterId !== null;
      },
    },
    watch: {
      showSlider(val) {
        if (val) {
          this.getEsClusterList();
          this.initSidebarFormData();
        } else {
          // 清空表单数据
          this.formData = {
            cluster_id: '',
            snapshot_repository_name: '',
            es_config: {
              type: 'hdfs',
            },
            cosFormData: cosConfigForm(),
            hdfsFormData: hdfsConfigForm(),
            fsFormData: fsConfigForm(),
          };
        }
      },
    },
    created() {
      this.basicRules = {
        cluster_id: [this.requiredRules],
        snapshot_repository_name: [
          {
            regex: /^[A-Za-z0-9_]+$/,
            trigger: 'blur',
          },
        ],
        path: [this.requiredRules],
        uri: [this.requiredRules],
        principal: [
          {
            validator: () => {
              const { isSecurity, security } = this.formData.hdfsFormData;
              if (isSecurity && security.principal.trim() === '') {
                return false;
              }
              return true;
            },
            trigger: 'blur',
          },
        ],
        location: [this.requiredRules],
        base_path: [this.requiredRules],
        region: [this.requiredRules],
        access_key_id: [this.requiredRules],
        access_key_secret: [this.requiredRules],
        app_id: [this.requiredRules],
        bucket: [this.requiredRules],
      };
    },
    methods: {
      renderDrawerInlineFormSkeleton,
      async getEsClusterList() {
        const res = await ServicesInstance.source.getEsList({
          query: {
            bk_biz_id: this.bkBizId,
            enable_archive: 1,
          },
        });
        if (res.data) {
          this.esClusterList = res.data;
          // this.esClusterList = res.data.filter(item => !item.cluster_config.is_default_cluster);
        }
      },
      handleChangeCluster(value) {
        const curCluster = this.esClusterList.find(cluster => cluster.cluster_config.cluster_id === value);
        this.esClusterSource = curCluster.source_name || '';
      },
      updateIsShow() {
        this.$emit('hidden');
        this.$emit('update:show-slider', false);
      },
      handleCancel() {
        this.$emit('update:show-slider', false);
      },
      changeRepository(card) {
        if (this.formData.es_config.type !== card.id) {
          this.$refs.validateForm.clearValidate();
          this.formData.es_config.type = card.id;
        }
      },
      async handleConfirm() {
        try {
          await assertValidForm(this.$refs.validateForm);
          const url = ServicesInstance.archive.createRepository;
          const {
            cluster_id,
            snapshot_repository_name: snapshotRepositoryName,
            es_config: esConfig,
            hdfsFormData,
            fsFormData,
            cosFormData,
          } = this.formData;
          const paramsData = {
            cluster_id,
            snapshot_repository_name: snapshotRepositoryName,
            alias: snapshotRepositoryName,
            es_config: {
              type: esConfig.type,
            },
            bk_biz_id: this.bkBizId,
          };
          if (esConfig.type === 'hdfs') {
            const { uri, path, isSecurity, security, compress } = hdfsFormData;
            const principal = isSecurity ? security.principal : undefined;
            paramsData.es_config.settings = {
              uri,
              path,
              compress,
              'security.principal': principal,
            };
          }
          if (esConfig.type === 'fs') {
            paramsData.es_config.settings = { ...fsFormData };
          }
          if (esConfig.type === 'cos') {
            paramsData.es_config.settings = { ...cosFormData };
          }

          this.confirmLoading = true;
          await url({
            data: paramsData,
          });
          TDesignMessage("success", { content: this.$t('保存成功'), duration: 1500 });
          this.$emit('updated');
        } catch (e) {
          console.warn(e);
        } finally {
          this.confirmLoading = false;
        }
      },
      // es集群管理权限申请
      async applyProjectAccess(option) {
        this.$el.click(); // 手动关闭下拉
        const loading = this.showFullscreenLoading();
        try {
          const paramData = {
            action_ids: [authorityMap.MANAGE_ES_SOURCE_AUTH],
            resources: [
              {
                type: 'es_source',
                id: option.cluster_config.cluster_id,
              },
            ],
          };
          await requestPermission(useApplicationStore(), paramData, 'link');
        } catch (err) {
          console.warn(err);
        } finally {
          loading.hide();
        }
      },
    },
  };
</script>

<style lang="scss">
  .repository-slider-content {
    min-height: 394px;

    .bk-form.bk-form-vertical {
      padding: 0 0 26px 36px;

      .bk-form-content {
        width: 500px;
      }

      .bk-form-item {
        padding-left: 34px;
        margin-top: 12px;
      }

      .t-alert {
        width: 500px;
        margin: 10px 0 12px 34px;
      }

      .bk-select,
      .bk-date-picker {
        width: 300px;
      }

      .es-cluster-item {
        display: flex;
        margin-top: 16px;

        .bk-label {
          /* stylelint-disable-next-line declaration-no-important */
          width: auto !important;
        }

        .bk-form-content {
          display: flex;
        }

        .bk-select {
          width: 240px;
        }

        .es-source {
          margin-left: 10px;
          font-size: 14px;
          color: var(--bk-text-body);
        }
      }

      .repository-item {
        display: inline-block;
      }

      .repository-card {
        position: relative;
        float: left;
        width: 158px;
        height: 76px;
        padding: 12px;
        margin-right: 12px;
        font-size: 14px;
        color: var(--bk-text-body);
        cursor: pointer;
        background: #f5f7fa;
        border: 1px solid #f5f7fa;
        border-radius: 2px;

        &:last-child {
          margin-right: 0;
        }

        &.is-active {
          color: var(--bklog-brand-primary);
          background: #e1ecff;
          border: 1px solid #a3c5fd;
        }
      }

      .card-image {
        position: absolute;
        right: 20px;
        bottom: 10px;
      }
    }

    .form-title {
      padding: 0 0 8px 10px;
      margin: 24px 40px 0 0;
      font-size: 14px;
      font-weight: 600;
      line-height: 20px;
      color: var(--bk-text-body);
      border-bottom: 1px solid var(--bk-border-strong);
    }

    .repository-alert {
      padding-right: 10px;
    }

    .principal-item {
      display: flex;
      align-items: center;

      .t-switch {
        margin-right: 16px;
      }

      .t-input__wrap {
        flex: 1;
      }
    }
  }

  .option-slot-container {
    min-height: 32px;
    padding: 8px 0;
    line-height: 14px;

    &.no-authority {
      display: flex;
      align-items: center;
      justify-content: space-between;
      color: var(--bk-text-disabled);
      cursor: not-allowed;

      .text {
        width: calc(100% - 56px);
      }

      .apply-text {
        display: none;
        flex-shrink: 0;
        color: var(--bklog-brand-primary);
        cursor: pointer;
      }

      &:hover .apply-text {
        display: flex;
      }
    }
  }
</style>
