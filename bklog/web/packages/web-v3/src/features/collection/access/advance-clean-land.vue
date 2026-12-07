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
    v-loading="{ loading: loading, indicator: renderDrawerInlineFormSkeleton }"
    class="advance-clean-land"
  >
    <span class="bklog-icon bklog-shijian"></span>
    <p class="title">{{ $t('高级清洗中') }}</p>
    <p class="remark">
      <span v-if="isInit">
        <span v-if="resultList.length">{{ `${resultList.join('、')}${$t('清洗已完成')}` }}</span>
        <span v-else>{{ $t('高级清洗仍在进行中') }}</span>
      </span>
      <span v-else>{{ $t('当前流程已跳转至计算平台进行清洗，若清洗完成可及时刷新页面更新状态') }}</span>
    </p>
    <div class="refresh-button">
      <span class="bk-icon icon-refresh-line"></span>
      <span @click="handleRefresh">{{ $t('刷新') }}</span>
    </div>
    <t-button
      class="back-list"
      @click="backToList"
      >{{ $t('返回列表') }}</t-button
    >
  </div>
</template>

<script>
  import { renderDrawerInlineFormSkeleton } from '@/shared/ui/loading/drawer-skeleton';
import { mapState as mapPiniaState } from 'pinia';

import { useApplicationStore } from '@/app/state/domains/application-store';
import { ServicesInstance } from '@/platform/services';



  export default {
    props: {
      collectorId: {
        type: String,
        dafault: '',
      },
      backRouter: {
        type: String,
        dafault: '',
      },
    },
    data() {
      return {
        loading: false,
        isInit: false,
        resultList: [], // 清洗结果
      };
    },
    computed: {
      ...mapPiniaState(useApplicationStore, {
        bkBizId: 'bkBizId',
        curCollect: state => state.collect.curCollect,
      }),
    },
    methods: {
      renderDrawerInlineFormSkeleton,
      backToList() {
        this.$router.push({
          name: this.backRouter,
          query: {
            spaceUid: useApplicationStore().spaceUid,
          },
        });
      },
      handleRefresh() {
        const { collector_config_id, bkdata_data_id: bkdataDataId } = this.curCollect;
        this.loading = true;
        ServicesInstance.clean.refreshClean({
            params: {
              collector_config_id,
            },
            query: {
              bk_biz_id: this.bkBizId,
              bk_data_id: bkdataDataId,
            },
          })
          .then(res => {
            this.isInit = true;
            this.resultList = res.data;
          })
          .finally(() => {
            this.loading = false;
          });
      },
    },
  };
</script>

<style lang="scss">
  .advance-clean-land {
    height: 100%;
    padding-top: 210px;
    text-align: center;
    background: var(--bklog-surface);
    border: 1px solid var(--bk-border-strong);

    .icon-shijian {
      font-size: 64px;
      color: var(--bk-text-disabled);
    }

    .title {
      margin-top: 18px;
      font-size: 16px;
      color: #000;
    }

    .remark {
      margin-top: 10px;
      font-size: 12px;
      color: var(--bk-text-body);
    }

    .refresh-button {
      margin: 18px 0 20px;
      font-size: 12px;
      color: var(--bklog-brand-primary);
      cursor: pointer;
    }
  }
</style>
