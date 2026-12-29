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
  <div class="no-authority">
    <t-dialog
      v-if="showApplyDialog"
      attach="body"
      dialog-class-name="bklog-authority-dialog"
      :visible="showApplyDialog"
      :z-index="applyDialogZIndex"
      :close-btn="false"
      :close-on-overlay-click="false"
      :confirm-btn="target ? $t(target.exact ? 'permission_apply' : 'permission_center') : false"
      :cancel-btn="target ? $t('取消') : $t('关闭')"
      :width="740"
      @close="closeAuth"
      @confirm="confirmSourceApply"
    >
      <div class="apply-authority-dialog-container">
        <img
          class="lock-icon"
          alt="lock"
          src="../../assets/images/lock-radius.svg"
        />
        <div class="title">
          {{ $t(description) }}
          <div v-if="!target && description === 'permission_action_required'">{{ $t('permission_contact') }}</div>
        </div>
        <TTable
          v-if="tableData.length"
          class="king-table bklog-legacy-table is-borderless"
          :data="tableData"
          :columns="[
            { colKey: 'system', title: $t('系统') },
            { colKey: 'sources', title: $t('关联的资源实例') },
            { colKey: 'permission', title: $t('需要申请的权限') },
          ]"
          row-key="rowKey"
          hover
        >
          <template #system="{ row }">
            <div>{{ row.system }}</div>
          </template>
          <template #sources="{ row }">
            <div class="related-resources-container">
              <span v-for="(source, index) in row.sources" :key="index">{{ source }}</span>
              <span v-if="!row.sources.length">--</span>
            </div>
          </template>
        </TTable>
      </div>
    </t-dialog>

    <t-dialog
      v-if="showConfirmDialog"
      attach="body"
      dialog-class-name="bklog-authority-dialog"
      :visible="showConfirmDialog"
      :z-index="confirmDialogZIndex"
      :confirm-btn="$t('刷新')"
      :header="$t('权限申请单已提交？')"
      @close="closeAuth"
      @confirm="confirmHasApply"
    >
      {{ $t('请在权限中心填写权限申请单') }}
    </t-dialog>
  </div>
</template>

<script>

import { useApplicationStore } from '@/app/state/domains/application-store';
import { closePermission, openPermission, permissionDescription, permissionRows, permissionTarget } from '@/shared/lib/permission-actions';
import { allocateOverlayZIndex, Z_INDEX_LAYERS } from '@/shared/global/overlay/index';
import { Dialog as TDialog, Table as TTable } from 'tdesign-vue-next';

  export default {
    components: { TDialog, TTable },
    data() {
      return {
        showApplyDialog: false,
        showConfirmDialog: false,
        applyDialogZIndex: Z_INDEX_LAYERS.DIALOG,
        confirmDialogZIndex: Z_INDEX_LAYERS.DIALOG,
      };
    },
    computed: {
      authDialogData() {
        return useApplicationStore().authDialogData;
      },
      tableData() {
        return permissionRows(this.authDialogData);
      },
      description() {
        return permissionDescription(this.authDialogData);
      },
      target() {
        return permissionTarget(this.authDialogData);
      },
      spaceUid() {
        return useApplicationStore().spaceUid;
      },
    },
    watch: {
      spaceUid() {
        if (this.authDialogData) this.closeAuth();
      },
      authDialogData: {
        handler(val) {
          const suppressed = typeof window !== 'undefined' && /[?&]hl=1(?:&|$)/.test(window.location?.hash ?? '');
          if (val && !suppressed) this.applyDialogZIndex = allocateOverlayZIndex('DIALOG');
          this.showApplyDialog = Boolean(val) && !suppressed;
          this.showConfirmDialog = false;
        },
        immediate: true,
      },
    },
    methods: {
      confirmSourceApply() {
        if (!this.target || !openPermission(this.authDialogData)) return;
        if (!this.target.exact) return this.closeAuth();
        this.showApplyDialog = false;
        this.confirmDialogZIndex = allocateOverlayZIndex('DIALOG');
        this.showConfirmDialog = true;
      },
      confirmHasApply() {
        this.closeAuth();
        location.reload();
      },
      closeAuth() {
        closePermission(useApplicationStore());
      },
    },
  };
</script>

<style lang="scss" scoped>
  .no-authority {
    position: fixed;
    top: 0;
    left: 0;
    width: 0;
    height: 0;
  }

  .apply-authority-dialog-container {
    display: flex;
    flex-flow: column;
    align-items: center;

    .lock-icon {
      margin-bottom: var(--bklog-space-8);
    }

    .title {
      margin-bottom: var(--bklog-space-24);
      font-size: var(--bklog-font-action);
      line-height: var(--bklog-line-height-action);
      color: var(--td-text-color-primary);
      text-align: center;
    }

    :deep(.king-table) {
      margin-bottom: var(--bklog-space-12);

      .t-table__content {
        max-block-size: 128px;
        overflow: auto;
      }

      td {
        white-space: normal;
        overflow-wrap: anywhere;
      }

      .related-resources-container {
        display: flex;
        flex-flow: column;
      }
    }
  }
</style>

<style lang="scss">
  .bklog-authority-dialog:has(.apply-authority-dialog-container) {
    max-inline-size: min(660px, calc(100vw - 2 * var(--bklog-space-16)));

    .king-table {
      align-self: stretch;
      min-width: 0;
    }
  }
</style>
