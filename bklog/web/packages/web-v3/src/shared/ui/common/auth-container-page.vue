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
  <div class="auth-page">
    <div class="auth-page-container">
      <img
        class="lock-icon"
        alt="lock"
        src="../../assets/images/lock-radius.svg"
      />
      <div class="flex-jsb">
        <div class="detail">{{ $t('您没有相应资源的访问权限') }}</div>
        <t-button
          v-if="target"
          class="king-button"
          theme="primary"
          @click="confirmPageApply"
        >
          {{ $t(target.exact ? 'permission_apply' : 'permission_center') }}
        </t-button>
        <span v-else>{{ $t('permission_contact') }}</span>
      </div>
      <div v-if="rows.length" class="permission-container">
        <table class="permission-table table-header">
          <thead>
            <tr>
              <th width="30%">{{ $t('需要申请的权限') }}</th>
              <th width="50%">{{ $t('关联的资源实例') }}</th>
            </tr>
          </thead>
        </table>
        <div class="table-content">
          <table class="permission-table">
            <tbody>
              <tr v-for="row in rows" :key="row.rowKey">
                <td width="30%">{{ row.permission }}</td>
                <td width="50%">
                  <p v-for="(source, index) in row.sources" :key="index" class="resource-type-item">
                    {{ source }}
                  </p>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>
  </div>
</template>

<script>
  import { openPermission, permissionRows, permissionTarget } from '@/shared/lib/permission-actions';
  export default {
    props: {
      info: {
        type: Object,
        default: () => ({}),
      },
    },
    computed: {
      rows() {
        return permissionRows(this.info, true);
      },
      target() {
        return permissionTarget(this.info);
      },
    },
    methods: {
      confirmPageApply() {
        openPermission(this.info);
      },
    },
  };
</script>

<style lang="scss" scoped>
@use '@/shared/styles/mixins/flex.scss' as *;
  .flex-jsb {
    align-items: center;

    @include flex-justify(space-between);
  }

  .auth-page {
    height: 100%;
    min-height: 50%;

    @include flex-center();
  }

  .auth-page-container {
    display: flex;
    flex-flow: column;
    align-items: center;
    width: 800px;
    transform: translateY(-30%);

    .lock-icon {
      width: 160px;
      margin-top: 128px;
    }

    .title {
      margin-top: 26px;
      font-size: 20px;
      font-weight: 500;
      line-height: 28px;
      color: var(--bk-text-strong);
    }

    .detail {
      margin: 30px 10px 0 0;
      font-size: 14px;
      line-height: 20px;
      color: var(--bk-text-body);
    }

    .king-button {
      margin-top: 30px;
    }

    .permission-container {
      margin-top: 20px;
      border: 1px solid var(--bk-border-weak);
      border-bottom: 0;
      box-shadow: 1px -1px 2px var(--bk-border-weak);
    }

    .permission-table {
      width: 100%;
      color: var(--bk-text-body);
      table-layout: fixed;
      border-collapse: collapse;
      border-bottom: 1px solid #e7e8ed;

      th,
      td {
        padding: 12px 18px;
        font-size: 12px;
        text-align: left;
        word-break: break-all;
        border-bottom: 1px solid var(--bk-border-weak);
      }

      th {
        color: var(--bk-text-strong);
        background: var(--bk-bg-weak);
      }
    }

    .table-content {
      max-height: 260px;
      overflow: auto;
      border-top: 0;
      border-bottom: 1px solid var(--bk-border-weak);

      .permission-table {
        border-top: 0;
        border-bottom: 0;

        td:last-child {
          border-right: 0;
        }

        tr:last-child td {
          border-bottom: 0;
        }

        .resource-type-item {
          padding: 0;
          margin: 0;
        }
      }

    }
  }
</style>
