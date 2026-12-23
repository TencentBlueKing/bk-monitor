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
    v-loading="{ loading: basicLoading, indicator: renderDrawerDetailSkeleton }"
    class="access-manage-container"
  >
    <auth-container-page
      v-if="authPageInfo"
      :info="authPageInfo"
    ></auth-container-page>
    <template v-else-if="!basicLoading && !detailFailed && curIndexSet">
      <basic-tab
        v-model:active="activePanel"
        type="border-card"
      >
        <TabPanel
          v-for="panel in panels"
          :key="panel.name"
          :value="panel.name"
          :label="panel.label"
        />
        <template #setting>
          <div class="go-search">
            <div class="search-text">
              <span class="bk-icon icon-info" aria-hidden="true"></span>
              <i18n path="数据采集好了，去 {0}">
                <button type="button" class="search-button" @click="handleGoSearch">
                  {{ $t('查看数据') }}
                </button>
              </i18n>
            </div>
          </div>
        </template>
      </basic-tab>
      <keep-alive>
        <component
          :is="dynamicComponent"
          class="tab-content"
          :collector-data="curIndexSet"
          :index-set-data="curIndexSet"
          :index-set-id="curIndexSet.index_set_id"
          @update-active-panel="activePanel = $event"
        />
      </keep-alive>
    </template>
    <div v-else-if="!basicLoading" class="bklog-table-empty-region">
      <EmptyStatus empty-type="500" @operation="initPage" />
    </div>
  </div>
</template>

<script>
import EmptyStatus from '@/shared/ui/empty-status/index.vue';
import { renderDrawerDetailSkeleton } from '@/shared/ui/loading/drawer-skeleton';
import { mapState as mapPiniaState } from 'pinia';

import { useApplicationStore } from '@/app/state/domains/application-store';
import { checkPermission } from '@/shared/lib/permission-actions';
import { useCollectionStore } from '@/app/state/domains/collection-store';
import { ServicesInstance } from '@/platform/services';

  import BasicTab from '@/shared/ui/basic-tab/index';
  import { TabPanel } from 'tdesign-vue-next';
  import AuthContainerPage from '@/shared/ui/common/auth-container-page';
  import UsageDetails from '@/features/index-sets/components/usage-details/index';
  import FieldInfo from '@/features/index-sets/log-collection/collection-item/manage-collection/field-info.tsx';


  import * as authorityMap from '../../../../../shared/lib/authority-map';
  import BasicInfo from './basic-info';

  export default {
    name: 'IndexSetManage',
    components: {
      EmptyStatus,
      AuthContainerPage,
      BasicInfo,
      FieldInfo,
      UsageDetails,
      BasicTab,
      TabPanel,
    },
    data() {
      const scenarioId = this.$route.name.split('-')[0];
      return {
        scenarioId,
        basicLoading: true,
        detailFailed: false,
        authPageInfo: null,
        activePanel: this.$route.query.type || 'basicInfo',
        panels: [
          { name: 'basicInfo', label: this.$t('配置信息') },
          { name: 'usageDetails', label: this.$t('使用详情') },
          { name: 'fieldInfo', label: this.$t('字段信息') },
        ],
      };
    },
    computed: {
      ...mapPiniaState(useCollectionStore, ['curIndexSet', 'scenarioMap']),
      dynamicComponent() {
        const componentMaP = {
          basicInfo: 'BasicInfo',
          usageDetails: 'UsageDetails',
          fieldInfo: 'FieldInfo',
        };
        return componentMaP[this.activePanel] || 'BasicInfo';
      },
    },
    created() {
      this.initPage();
    },
    methods: {
      renderDrawerDetailSkeleton,
      async initPage() {
        this.basicLoading = true;
        this.detailFailed = false;
        // 进入路由需要先判断权限
        try {
          const indexSetId = this.$route.params.indexSetId.toString();
          const paramData = {
            action_ids: [authorityMap.MANAGE_INDICES_AUTH],
            resources: [
              {
                type: 'indices',
                id: indexSetId,
              },
            ],
          };
          const res = await checkPermission(useApplicationStore(), paramData, true);
          if (res.isAllowed === false) {
            this.authPageInfo = res.data;
            // 显示无权限页面
          } else {
            // 正常显示页面
            await Promise.all([this.fetchIndexSetData(indexSetId), this.fetchScenarioMap()]);
          }
        } catch (err) {
          this.detailFailed = true;
          console.warn(err);
        } finally {
          this.basicLoading = false;
        }
      },
      // 索引集详情
      async fetchIndexSetData(indexSetId) {
        if (!this.curIndexSet.index_set_id || this.curIndexSet.index_set_id.toString() !== indexSetId) {
          const { data: indexSetData } = await ServicesInstance.indexSet.info({
            params: {
              index_set_id: indexSetId,
            },
          });
          useCollectionStore().updateCurIndexSet(indexSetData);
        }
      },
      // 数据源(场景)映射关系
      async fetchScenarioMap() {
        if (!this.scenarioMap) {
          const { data } = await ServicesInstance.meta.scenario();
          const map = {};
          data.forEach(item => {
            map[item.scenario_id] = item.scenario_name;
          });
          useCollectionStore().updateScenarioMap(map);
        }
      },
      handleGoSearch() {
        const params = {
          indexId: this.curIndexSet.index_set_id
            ? this.curIndexSet.index_set_id
            : this.curIndexSet.bkdata_index_set_ids[0],
        };
        this.$router.push({
          name: 'retrieve',
          params,
          query: {
            spaceUid: useApplicationStore().spaceUid,
            bizId: useApplicationStore().bkBizId,
          },
        });
      },
    },
  };
</script>
