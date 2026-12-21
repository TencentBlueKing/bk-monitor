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
    class="log-clean-create-container"
  >
    <article
      v-if="!isCleaning"
      class="article"
    >
      <step-field
        ref="fieldRef"
        :cur-step="curStep"
        :is-clean-field="true"
        @change-clean="isCleaning = true"
        @change-submit="changeSubmit"
        @step-change="stepChange"
      />
      <!-- <step-storage
        v-if="curStep === 2"
        :cur-step="curStep"
        :is-clean-field="true"
        @stepChange="stepChange"
        @changeSubmit="changeSubmit"
      /> -->
    </article>

    <article
      v-else
      class="article clean-landing"
    >
      <advance-clean-land back-router="log-clean-list" />
    </article>
  </div>
</template>

<script>
  import { renderDrawerInlineFormSkeleton } from '@/shared/ui/loading/drawer-skeleton';
import { showConfirmation } from '@/shared/ui/dialog/show-confirmation';
import { mapState as mapPiniaState } from 'pinia';

  // import stepStorage from '@/features/collection/access/step-storage';

import { useApplicationStore } from '@/app/state/domains/application-store';
import { usePageChangeDetector } from '@/shared/composables/use-page-change-detector';
import advanceCleanLand from '@/features/collection/access/advance-clean-land';
  import stepField from '@/features/collection/access/step-field';


  export default {
    name: 'LogCleanCreate',
    components: {
      stepField,
      // stepStorage,
      advanceCleanLand,
    },
    data() {
      return {
        curStep: 1,
        isCleaning: false,
        loading: false,
        isSubmit: false,
        collectItem: '',
      };
    },
    computed: {
      ...mapPiniaState(useApplicationStore, {
        showRouterLeaveTip: state => state.showRouterLeaveTip,
      }),
    },

    created() {
      usePageChangeDetector({ hasChanges: this.hasPageChanges });
    },
    beforeRouteLeave(to, from, next) {
      if (!this.isSubmit && !this.showRouterLeaveTip && this.hasPageChanges()) {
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
    methods: {
      renderDrawerInlineFormSkeleton,
      hasPageChanges() {
        return this.$refs.fieldRef?.getIsUpdateSubmitValue?.(true) !== false;
      },
      changeSubmit(isSubmit) {
        this.isSubmit = isSubmit;
      },
      stepChange(num) {
        if (num === 'back') {
          this.$router.push({
            name: 'log-clean-list',
            query: {
              spaceUid: useApplicationStore().spaceUid,
            },
          });
          return;
        }
      },
    },
  };
</script>

<style lang="scss" scoped>
@use '@/shared/styles/mixins/scroller' as *;
  .log-clean-create-container {
    height: 100%;
    padding: 20px 24px;
    overflow: auto;

    @include scroller($backgroundColor: #adadad, $width: 4px);

    .article {
      margin-bottom: 20px;
      background-color: var(--bklog-surface);
      border: 1px solid var(--bk-border-strong);
      border-radius: 3px;
    }

    .clean-landing {
      height: calc(100% - 24px);
      border: 0;
    }
  }
</style>
