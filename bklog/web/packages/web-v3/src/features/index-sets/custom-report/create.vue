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
    ref="addNewCustomBoxRef"
    v-loading="{ loading: containerLoading, indicator: renderPageFormSkeleton, zIndex: pageSkeletonZIndex }"
    :style="`padding-right: ${introWidth + 20}px;`"
    class="custom-create-container"
    data-test-id="custom_div_addNewCustomBox"
  >
    <t-form
      required-mark-position="right"
      ref="validateForm"
      :inert="submitLoading"
      :label-width="getLabelWidth"
      :data="formData"
    >
      <div class="create-form">
        <div class="form-title">{{ $t('基础信息') }}</div>
        <!-- 数据ID -->
        <t-form-item
          v-if="isEdit"
          :label="$t('数据ID')"
          :name="'bk_data_id'"
          required-mark
        >
          <t-input
            v-model="formData.bk_data_id"
            class="form-input"
            disabled
          >
          </t-input>
        </t-form-item>
        <!-- <bk-form-item :label="$t('数据token')" required :property="'name'">
          <bk-input class="form-input" :disabled="true" v-model="formData.name"></bk-input>
        </bk-form-item> -->
        <!-- 数据名称 -->
        <t-form-item
          :disabled="submitLoading"
          :label="$t('数据名称')"
          :name="'collector_config_name'"
          :rules="baseRules.collector_config_name"
          required-mark
        >
          <t-input
            v-model="formData.collector_config_name"
            class="form-input"
            data-test-id="addNewCustomBox_input_dataName"
            maxlength="50"
            :show-limit-number="true"
          ></t-input>
        </t-form-item>
        <!-- 数据类型 -->
        <t-form-item
          :label="$t('数据类型')"
          :name="'name'"
          required-mark
        >
          <div style="min-width: 500px; margin-top: -4px">
            <div class="bk-button-group" data-bklog-button-group="connected">
              <t-button
                v-for="(item, index) of globalsData.databus_custom"
                :key="index"
                :aria-pressed="formData.custom_type === item.id"
                :data-test-id="`addNewCustomBox_button_typeTo${item.id}`"
                :disabled="isEdit"
                size="small"
                @click="handleChangeType(item.id)"
              >
                {{ item.name }}
              </t-button>
            </div>
            <p
              slot="tip"
              class="group-tip"
            >
              {{
                $t(
                  '自定义上报数据，可以通过采集器，或者指定协议例如otlp等方式进行上报，自定义上报有一定的使用要求，具体可以查看使用说明',
                )
              }}
            </p>
          </div>
        </t-form-item>
        <t-form-item
          class="en-bk-form"
          :label="$t('数据名')"
          :name="'collector_config_name_en'"
          :rules="baseRules.collector_config_name_en"
          required-mark
        >
          <div class="en-name-box">
            <div>
              <t-input
                v-model="formData.collector_config_name_en"
                class="form-input"
                :disabled="submitLoading || isEdit"
                :placeholder="$t('支持数字、字母、下划线，长短5～50字符')"
                data-test-id="addNewCustomBox_input_englishName"
                maxlength="50"
                :show-limit-number="true"
              ></t-input>
              <span
                v-if="!isTextValid"
                class="text-error"
                >{{ formData.collector_config_name_en }}</span
              >
            </div>
            <span v-log-tooltip.top="$t('自动转换成正确的数据名格式')">
              <t-button :variant="(true) ? 'text' : ('base')"
                v-if="!isTextValid"

                @click="handleEnConvert"
                >{{ $t('自动转换') }}</t-button
              >
            </span>
          </div>
        </t-form-item>
        <!-- 数据分类 -->
        <t-form-item
          :label="$t('数据分类')"
          :name="'category_id'"
          :rules="baseRules.category_id"
          required-mark
        >
          <t-select
            clearable
            :popup-props="{ overlayClassName: 'bklog-native-select-popup' }"
            v-model:value="formData.category_id"
            style="width: 500px"
            :disabled="submitLoading"
            data-test-id="addNewCustomBox_select_selectDataCategory"
          >
            <t-option-group
              v-for="(item, index) in globalsData.category"
              :key="index"
              :label="item.name"
            >
              <t-option
                v-for="(option, key) in item.children"
                :value="option.id"
                :key="key"
                :label="`${item.name}-${option.name}`"
              >
                {{ option.name }}
              </t-option>
            </t-option-group>
          </t-select>
        </t-form-item>
        <t-form-item :required-mark="false" :label="$t('说明')">
          <t-textarea
            v-model="formData.description"
            class="form-input"
            :disabled="submitLoading"
            :maxlength="100"
            :placeholder="$t('未输入')"
            data-test-id="addNewCustomBox_input_description"
          ></t-textarea>
        </t-form-item>
      </div>
      <!-- 存储设置 -->
      <div class="create-form">
        <div class="form-title">{{ $t('存储设置') }}</div>
        <!-- 存储集群 -->
        <t-form-item
          :label="$t('存储集群')"
          :name="'data_link_id'"
          required-mark
        >
          <ClusterTypeTabs
            v-if="isDorisEnabled"
            :active-tab="clusterType"
            :is-doris-enabled="isDorisEnabled"
            @tab-click="handleClusterTypeChange"
          />
          <cluster-table
            :external-doris-mode="isDorisMode"
            :is-change-select="true"
            v-model:storage-cluster-id="formData.storage_cluster_id"
            :table-list="clusterList"
            :table-loading="clusterLoading"
          />
          <cluster-table
            style="margin-top: 20px"
            :external-doris-mode="isDorisMode"
            :is-change-select="true"
            v-model:storage-cluster-id="formData.storage_cluster_id"
            :table-list="exclusiveList"
            :table-loading="clusterLoading"
            table-type="exclusive"
          />
        </t-form-item>
        <!-- 数据链路 -->
        <t-form-item
          v-if="!isCloseDataLink"
          :label="$t('数据链路')"
          :name="'data_link_id'"
          :rules="storageRules.data_link_id"
          required-mark
        >
          <t-select
            :popup-props="{ overlayClassName: 'bklog-native-select-popup' }"
            v-model:value="formData.data_link_id"
            style="width: 500px"
            :clearable="false"
            :disabled="submitLoading || isEdit"
            data-test-id="addNewCustomBox_select_selectDataLink"
          >
            <t-option
              v-for="item in linkConfigurationList"
              :value="item.data_link_id"
              :key="item.data_link_id"
              :label="String(item.link_group_name ?? item.data_link_id ?? '')"
            >
            </t-option>
          </t-select>
        </t-form-item>
        <!-- 索引集名称 -->
        <t-form-item :required-mark="false"
          class="form-inline-div"
          :label="$t('索引名')"
          :name="'table_id'"
          :rules="storageRules.table_id"
        >
          <t-input-adornment style="width: 500px">
            <template #prepend>
              <span class="t-input-adornment__text">
                <div class="group-text">{{ showGroupText }}</div>
              </span>
            </template>
            <t-input
              v-model="formData.collector_config_name_en"
              :placeholder="$t('英文或者数字，5～50长度')"
              data-test-id="addNewCustomBox_input_configName"
              maxlength="50"
              disabled
              :style="{ flex: 1, minWidth: 0 }"
            />
          </t-input-adornment>
        </t-form-item>
        <!-- 过期时间 -->
        <t-form-item :required-mark="false" :label="$t('过期时间')">
          <t-select
            :popup-props="{ overlayClassName: 'bklog-native-select-popup' }"
            v-model:value="formData.retention"
            style="width: 500px"
            :clearable="false"
            :disabled="submitLoading"
            data-test-id="addNewCustomBox_select_expireDate"
          >
            <template #valueDisplay>
              <div class="bk-select-name">
                {{ formData.retention + $t('天') }}
              </div>
            </template>
            <t-option
              v-for="(option, index) in retentionDaysList"
              :value="option.id"
              :key="index"
              :label="String(option.name ?? option.id ?? '')"
            ></t-option>
            <template #panelBottomContent>
              <div style="padding: 8px 0">
                <t-input
                  v-model="customRetentionDay"
                  :placeholder="$t('输入自定义天数，按 Enter 确认')"
                  size="small"
                  type="number"
                  @enter="enterCustomDay(String($event ?? ''), 'retention')"
                ></t-input>
              </div>
            </template>
          </t-select>
        </t-form-item>
        <!-- 副本数 -->
        <t-form-item :required-mark="false"
          v-if="!isDorisMode"
          :label="$t('副本数')"
        >
          <t-input
            v-model="formData.storage_replies"
            class="copy-number-input"
            :clearable="false"
            :disabled="submitLoading"
            data-test-id="addNewCustomBox_input_copyNumber"
            type="number"
            @blur="changeCopyNumber($event ?? '')"
            placeholder=""
          ></t-input>
        </t-form-item>
        <!-- 分片数 -->
        <t-form-item :required-mark="false"
          v-if="!isDorisMode"
          :label="$t('分片数')"
        >
          <t-input
            v-model="formData.es_shards"
            class="copy-number-input"
            :clearable="false"
            :disabled="submitLoading"
            type="number"
            @blur="changeShardsNumber($event ?? '')"
            placeholder=""
          ></t-input>
        </t-form-item>
        <!-- 热数据\冷热集群存储期限 -->
        <t-form-item :required-mark="false"
          v-if="selectedStorageCluster.enable_hot_warm && !isDorisMode"
          class="hot-data-form-item"
          :label="$t('热数据天数')"
        >
          <t-select
            :popup-props="{ overlayClassName: 'bklog-native-select-popup' }"
            v-model:value="formData.allocation_min_days"
            style="width: 320px"
            :clearable="false"
            :disabled="!selectedStorageCluster.enable_hot_warm"
            data-test-id="addNewCustomBox_select_selectHotData"
          >
            <t-option
              v-for="(option, index) in hotDataDaysList"
              :value="option.id"
              :key="index"
              :label="String(option.name ?? option.id ?? '')"
            ></t-option>
            <template #panelBottomContent>
              <div style="padding: 8px 0">
                <t-input
                  v-model="customHotDataDay"
                  :placeholder="$t('输入自定义天数，按 Enter 确认')"
                  data-test-id="storageBox_input_customize"
                  size="small"
                  type="number"
                  @enter="enterCustomDay(String($event ?? ''), 'hot')"
                ></t-input>
              </div>
            </template>
          </t-select>
          <span
            v-if="!selectedStorageCluster.enable_hot_warm"
            class="disable-tips"
          >
            {{ $t('该集群未开启热数据设置') }}
            <a
              href="javascript:void(0);"
              @click="jumpToEsAccess"
              >{{ $t('前往ES源进行设置') }}</a
            >
          </span>
        </t-form-item>
      </div>
      <FieldSetting
        v-if="isEdit"
        ref="fieldSettingRef"
        v-model:value="fieldSettingData"
      ></FieldSetting>
    </t-form>
    <div
      :style="`width: ${introWidth}px`"
      :class="['intro-container', isDraging && 'draging-move']"
    >
      <div
        :style="`right: ${introWidth - 18}px`"
        :class="`drag-item ${!introWidth && 'hidden-drag'}`"
      >
        <span
          class="bk-icon icon-more"
          @mousedown.left="dragBegin"
        ></span>
      </div>
      <intro-panel
        :data="formData"
        :is-open-window="isOpenWindow"
        @handle-active-details="handleActiveDetails"
      />
    </div>

    <div class="submit-btn">
      <t-button
        style="margin-right: 20px"
        theme="primary"
        :loading="submitLoading"
        :disabled="containerLoading || submitLoading"
        @click="handleSubmitChange"
      >
        {{ $t('提交') }}
      </t-button>
      <t-button
        theme="default"
        :disabled="submitLoading"
        @click="cancel"
      >
        {{ $t('取消') }}
      </t-button>
    </div>
  </div>
</template>

<script>
  import { assertValidForm } from '@/shared/ui/form/validate';
  import { mapState as mapPiniaState } from 'pinia';


import { showConfirmation } from '@/shared/ui/dialog/show-confirmation';
import { useApplicationStore } from '@/app/state/domains/application-store';
import { MessagePlugin as TDesignMessage } from 'tdesign-vue-next';
import { ServicesInstance } from '@/platform/services';
import { Z_INDEX_LAYERS } from '@/shared/global/overlay/z-index-manager.js';
import { renderDrawerFormSkeleton } from '@/shared/ui/loading/drawer-skeleton';

  import clusterTable from '@/features/collection/access/components/cluster-table';
  import ClusterTypeTabs from '@/features/clusters/current/cluster-manage/cluster-type-tabs';
  import { isFeatureToggleOn } from '@/shared/composables/use-feature-toggle';
  import { useIntroResize } from '@/shared/composables/use-intro-resize';
  import { usePageChangeDetector } from '@/shared/composables/use-page-change-detector';
  import { createChangeDetector } from '@/shared/lib/change-detector';
  import { getCurrentInstance } from 'vue';
  import { useStorageClusterForm } from '@/features/collection/composables/use-storage-cluster-form';


  import IntroPanel from './components/intro-panel';
  import FieldSetting from './components/field-setting';

  export default {
    setup() {
      const { proxy } = getCurrentInstance();
      const formDetector = createChangeDetector(() => {
        const { data_link_id: _linkId, retention: _retention, ...fields } = proxy.formData;
        return {
          ...fields,
          storage_replies: String(fields.storage_replies),
          es_shards: String(fields.es_shards),
          allocation_min_days: String(fields.allocation_min_days),
          clusterType: proxy.clusterType,
          fieldSettingData: proxy.fieldSettingData,
          customRetentionDay: proxy.customRetentionDay,
          customHotDataDay: proxy.customHotDataDay || '',
        };
      });
      // 新建时链路和过期时间分别异步填充，不能重新采集其他已输入的字段。
      const linkDetector = createChangeDetector(() => proxy.formData.data_link_id ?? '');
      const retentionDetector = createChangeDetector(() => String(proxy.formData.retention || proxy.defaultRetention));
      const detector = {
        hasChanges: () => formDetector.hasChanges() || linkDetector.hasChanges() || retentionDetector.hasChanges(),
        captureBaseline() {
          formDetector.captureBaseline();
          linkDetector.captureBaseline();
          retentionDetector.captureBaseline();
        },
      };
      usePageChangeDetector(detector);
      return {
        ...useIntroResize(400),
        ...useStorageClusterForm(() => proxy),
        detector,
        linkDetector,
        retentionDetector,
      };
    },
    name: 'CustomReportCreate',
    components: {
      IntroPanel,
      clusterTable,
      ClusterTypeTabs,
      FieldSetting,
    },
    data() {
      return {
        isItsm: isFeatureToggleOn('collect_itsm', [
          String(useApplicationStore().bkBizId),
          String(useApplicationStore().spaceUid),
        ]),
        customRetentionDay: '', // 过期时间天数
        customHotDataDay: 0, // 热数据天数
        retentionDaysList: [], // 过期时间列表
        hotDataDaysList: [], // 热数据
        linkConfigurationList: [], // 数据链路
        storageList: [], // 存储集群
        selectedStorageCluster: {}, // 选择的es集群
        isOpenWindow: true, // 是否展开使用列表
        isSubmit: false, // 是否提交
        containerLoading: false, // 全局loading
        pageSkeletonZIndex: Z_INDEX_LAYERS.PAGE_TOP,
        isEdit: false, // 是否是编辑
        submitLoading: false,
        collectorId: null,
        formData: {
          bk_data_id: '',
          collector_config_name: '',
          collector_config_name_en: '',
          custom_type: 'log',
          data_link_id: '',
          storage_cluster_id: '',
          retention: '',
          allocation_min_days: '0',
          storage_replies: 0,
          category_id: '',
          description: '',
          es_shards: 0,
        },
        replicasMax: 7,
        shardsMax: 7,
        baseRules: {
          collector_config_name: [
            // 采集名称
            {
              required: true,
              trigger: 'blur',
            },
            {
              max: 50,
              trigger: 'blur',
            },
          ],
          collector_config_name_en: [
            // 采集数据名称
            {
              required: true,
              trigger: 'blur',
            },
            {
              max: 50,
              message: this.$t('不能多于{n}个字符', { n: 50 }),
              trigger: 'blur',
            },
            {
              min: 5,
              message: this.$t('不能少于5个字符'),
              trigger: 'blur',
            },
            {
              validator: this.checkEnNameValidator,
              message: this.$t('只支持输入字母，数字，下划线'),
              trigger: 'blur',
            },
          ],
          category_id: [
            // 数据分类
            {
              required: true,
              trigger: 'blur',
            },
          ],
        },
        storageRules: {
          data_link_id: [
            {
              required: true,
              trigger: 'blur',
            },
          ],
          table_id: [
            {
              required: true,
              trigger: 'blur',
            },
            {
              max: 50,
              trigger: 'blur',
            },
            {
              min: 5,
              trigger: 'blur',
            },
            {
              regex: /^[A-Za-z0-9_]+$/,
              trigger: 'blur',
            },
          ],
          cluster_id: [
            {
              validator(val) {
                return val !== '';
              },
              trigger: 'change',
            },
          ],
        },
        clusterList: [], // 共享集群
        exclusiveList: [], // 独享集群
        editStorageClusterID: null,
        isTextValid: true,
        isDorisMode: false, // 是否为doris集群模式
        clusterType: 'elasticsearch', // 当前集群类型
        clusterLoading: false, // 切换集群类型时的加载状态
        isDorisEnabled: false, // 是否启用doris集群
        fieldSettingData: {
          indexSetId: 0,
          targetFields: [],
          sortFields: [],
        },
      };
    },
    computed: {
      ...mapPiniaState(useApplicationStore, {
        bkBizId: 'bkBizId',
        spaceUid: 'spaceUid',
        globalsData: state => state.globals.globalsData,
      }),
      defaultRetention() {
        const { storage_duration_time: storageDurationTime } = this.globalsData;

        return storageDurationTime?.filter(item => item.default === true)[0].id;
      },
      isCloseDataLink() {
        // 没有可上报的链路时，编辑采集配置链路ID为0或null时，隐藏链路配置框，并且不做空值校验。
        return !this.linkConfigurationList.length || (this.isEdit && !this.formData.data_link_id);
      },
      showGroupText() {
        return Number(this.bkBizId) > 0 ? `${this.bkBizId}_bklog_` : `space_${Math.abs(Number(this.bkBizId))}_bklog_`;
      },
      getLabelWidth() {
        return useApplicationStore().isEnLanguage ? 133 : 103;
      },
    },
    watch: {
      linkConfigurationList: {
        deep: true,
        handler(val) {
          const {
            params: { collectorId },
          } = this.$route;
          if (val.length > 0 && !collectorId && !this.linkDetector.hasChanges()) {
            this.formData.data_link_id = val[0]?.data_link_id;
            this.linkDetector.captureBaseline();
          }
        },
      },
    },
    created() {
      this.startStorageWatching();
      const {
        params: { collectorId },
        name,
      } = this.$route;
      if (collectorId && name === 'custom-report-edit') {
        this.collectorId = collectorId;
        this.isEdit = true;
      }
    },
    mounted() {
      this.containerLoading = true;
      this.checkDorisAccess();
      if (this.isEdit) {
        // 编辑模式：先获取详情确定集群类型，再获取对应集群列表，最后回填表单
        this.initEditFlow();
      } else {
        // 新建模式：原有逻辑不变
        this.detector.captureBaseline();
        Promise.all([this.getLinkData(), this.getStorage()])
          .then(async () => {
            await this.initFormData();
          })
          .finally(() => {
            this.containerLoading = false;
          });
      }
      this.$nextTick(() => {
        this.maxIntroWidth = this.$refs.addNewCustomBoxRef.clientWidth - 380;
      });
    },
    methods: {
      renderPageFormSkeleton: renderDrawerFormSkeleton,
      checkDorisAccess() {
        const hasAccess = isFeatureToggleOn('doris_storage_cluster', [String(this.bkBizId), String(this.spaceUid)]);
        this.isDorisEnabled = hasAccess;
        if (hasAccess) {
          const tabQuery = this.$route.query.cluster_type;
          if (tabQuery === 'doris') {
            this.clusterType = 'doris';
            this.isDorisMode = true;
          }
        } else if (this.clusterType === 'doris') {
          this.clusterType = 'elasticsearch';
          this.isDorisMode = false;
          this.updateRouteClusterType('elasticsearch');
        }
      },
      updateRouteClusterType(type) {
        const currentQuery = { ...this.$route.query };
        currentQuery.cluster_type = type;
        this.$router.replace({
          name: this.$route.name,
          params: this.$route.params,
          query: currentQuery,
        });
      },
      async handleClusterTypeChange(type) {
        if (this.clusterType === type) return;
        this.clusterType = type;
        this.isDorisMode = type === 'doris';
        this.updateRouteClusterType(type);
        this.formData.storage_cluster_id = '';
        this.selectedStorageCluster = {};
        this.clusterList = [];
        this.exclusiveList = [];
        this.clusterLoading = true;
        try {
          await this.getStorage();
        } finally {
          this.clusterLoading = false;
        }
      },
      handleChangeType(id) {
        this.formData.custom_type = id;
      },
      handleSubmitChange() {
        if (this.containerLoading || this.submitLoading) return;

        if (this.formData.storage_cluster_id === '') {
          TDesignMessage("error", { content: this.$t('请选择集群') });
          return;
        }
        this.submitLoading = true;
        return assertValidForm(this.$refs.validateForm).then(
          () => {
            if (this.isCloseDataLink) delete this.formData.data_link_id;
            const submitData = {
              ...this.formData,
              storage_replies: Number(this.formData.storage_replies),
              allocation_min_days: Number(this.formData.allocation_min_days),
              es_shards: Number(this.formData.es_shards),
              bk_biz_id: Number(this.bkBizId),
              sort_fields: this.fieldSettingData.sortFields || [],
              target_fields: this.fieldSettingData.targetFields || [],
            };

            if (this.isDorisMode) {
              delete submitData.es_shards;
              delete submitData.storage_replies;
              delete submitData.allocation_min_days;
            }

            return ServicesInstance.custom[this.isEdit ? 'setCustom' : 'createCustom']({
                params: {
                  collector_config_id: this.collectorId,
                },
                data: submitData,
              })
              .then(res => {
                if (!res.result) return;
                this.messageSuccess(this.$t('保存成功'));
                this.isSubmit = true;
                this.cancel();
              });
          },
          () => {},
        ).finally(() => {
          this.submitLoading = false;
        });
      },
      // 数据链路
      async getLinkData() {
        try {
          this.tableLoading = true;
          const res = await ServicesInstance.linkConfiguration.getLinkList({
            query: {
              bk_biz_id: this.bkBizId,
            },
          });
          this.linkConfigurationList = res.data.filter(item => item.is_active);
        } catch (e) {
          console.warn(e);
        } finally {
          this.tableLoading = false;
        }
      },
      async initFormData() {
        // 仅用于新建模式
        const { retention } = this.formData;
        Object.assign(this.formData, {
          retention: retention ? `${retention}` : this.defaultRetention,
        });
        if (!retention) this.retentionDetector.captureBaseline();
      },
      async initEditFlow() {
        try {
          // 第一步：先获取详情，拿到 storage_cluster_type 确定集群类型
          const detailRes = await ServicesInstance.collect.details({
            params: {
              collector_config_id: this.collectorId,
            },
          });
          const detailData = detailRes?.data;

          // 第二步：根据详情中的 storage_cluster_type 设置集群类型
          if (this.isDorisEnabled && detailData?.storage_cluster_type === 'doris') {
            this.clusterType = 'doris';
            this.isDorisMode = true;
          } else {
            this.clusterType = 'elasticsearch';
            this.isDorisMode = false;
          }
          this.updateRouteClusterType(this.clusterType);

          // 第三步：用正确的集群类型获取集群列表和数据链路
          this.clusterList = [];
          this.exclusiveList = [];
          await Promise.all([this.getLinkData(), this.getStorage()]);

          // 第四步：集群列表已就绪，回填表单数据
          this.fillEditFormData(detailData);
          // 等待 watcher 自身的 nextTick 回调：先填充热数据天数，再修正上限。
          const afterStorageUpdate = () => new Promise(resolve => this.$nextTick(resolve));
          await afterStorageUpdate();
          await afterStorageUpdate();
          this.detector.captureBaseline();
        } catch (e) {
          console.warn(e);
        } finally {
          this.containerLoading = false;
        }
      },
      fillEditFormData(detailData) {
        const {
          index_set_id: indexSetId,
          collector_config_name,
          collector_config_name_en,
          custom_type,
          data_link_id,
          storage_cluster_id: storageClusterId,
          retention,
          allocation_min_days,
          storage_replies,
          category_id,
          description,
          bk_data_id,
          target_fields: targetFields,
          sort_fields: sortFields,
          storage_shards_nums: storageShardsNums,
        } = detailData;

        Object.assign(this.formData, {
          collector_config_name,
          collector_config_name_en,
          custom_type,
          data_link_id,
          storage_cluster_id: storageClusterId,
          retention: retention ? `${retention}` : this.defaultRetention,
          allocation_min_days,
          storage_replies,
          category_id,
          description,
          bk_data_id,
          es_shards: storageShardsNums,
        });
        // 缓存编辑时的集群ID
        this.editStorageClusterID = storageClusterId;
        this.fieldSettingData = {
          indexSetId: indexSetId || 0,
          targetFields: targetFields || [],
          sortFields: sortFields || [],
        };
      },
      cancel() {
        let routeName;
        const { backRoute, ...reset } = this.$route.query;
        if (backRoute) {
          routeName = backRoute;
        } else {
          routeName = 'custom-report';
        }
        this.$router.push({
          name: routeName,
          query: {
            ...reset,
            spaceUid: useApplicationStore().spaceUid,
          },
        });
      },
      handleActiveDetails(state) {
        this.isOpenWindow = state;
        this.introWidth = state ? 360 : 0;
      },
      checkEnNameValidator(val) {
        this.isTextValid = new RegExp(/^[A-Za-z0-9_]+$/).test(val);
        return this.isTextValid;
      },
      handleEnConvert() {
        const str = this.formData.collector_config_name_en;
        const convertStr = str.split('').reduce((pre, cur) => {
          if (cur === '-') cur = '_';
          if (!/\w/.test(cur)) cur = '';
          return (pre += cur);
        }, '');
        this.formData.collector_config_name_en = convertStr;
        assertValidForm(this.$refs.validateForm)
          .then(() => {
            this.isTextValid = true;
          })
          .catch(() => {
            if (convertStr.length < 5) this.isTextValid = true;
          });
      },
    },

    beforeRouteLeave(to, from, next) {
      if (!this.isSubmit && !useApplicationStore().showRouterLeaveTip && this.detector.hasChanges()) {
        showConfirmation({
          title: this.$t('是否放弃本次操作？'),
          cancelFn: () => next(false),
          confirmFn: () => {
            next();
          },
        });
        return;
      }
      next();
    },
  };
</script>

<style lang="scss">
@use '@/shared/styles/mixins/clearfix' as *;
  @use '@/shared/styles/mixins/flex' as *;
  @use '@/shared/styles/mixins/scroller' as *;
  @use '@/shared/styles/storage' as *;
  .custom-create-container {
    padding: 0 24px;

    .en-bk-form {
      width: 680px;

      .en-name-box {
        align-items: center;

        @include flex-justify(space-between);
      }

      .text-error {
        position: absolute;
        top: 6px;
        left: 12px;
        display: inline-block;
        font-size: 12px;
        color: transparent;

        /* stylelint-disable-next-line declaration-no-important */
        text-decoration: red wavy underline !important;
        pointer-events: none;
      }
    }

    .create-form {
      padding: 24px 37px;
      margin-top: 20px;
      overflow-x: hidden;
      background: var(--bklog-surface);
      border: 1px solid var(--bk-border-strong);
      border-radius: 2px;

      .form-title {
        margin-bottom: 24px;
        font-size: 14px;
        font-weight: 700;
        color: var(--bk-text-body);
      }

      .form-input {
        width: 500px;
      }

      .group-tip {
        font-size: 12px;
        color: var(--bk-text-caption);
      }
    }

    .submit-btn {
      margin: 20px 20px 100px;
    }

    .intro-container {
      position: fixed;
      top: 99px;
      right: 0;
      z-index: var(--bklog-z-dropdown);
      height: calc(100vh - 99px);
      overflow: hidden;

      .drag-item {
        position: absolute;
        top: 48%;
        right: 304px;
        z-index: var(--bklog-z-nav-top);
        display: inline-block;
        width: 20px;
        height: 40px;
        color: var(--bk-text-disabled);
        cursor: col-resize;
        user-select: none;

        &.hidden-drag {
          display: none;
        }

        .icon-more::after {
          position: absolute;
          top: 12px;
          left: 0;
          content: '\e189';
        }
      }

      &.draging-move {
        border-left-color: var(--bklog-brand-primary);
      }
    }
  }
</style>
