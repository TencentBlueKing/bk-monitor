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

<script setup lang="ts">
import { computed } from 'vue';
import type { PermissionFailure } from '@/platform/http/permission';
import { permissionDescription, permissionRows, permissionTarget } from '@/shared/lib/permission-actions';
import useLocale from '@/shared/composables/use-locale';

const props = defineProps<{ failure: PermissionFailure; onRetry?: () => void }>();
const { t } = useLocale();
const target = computed(() => permissionTarget(props.failure));
const rows = computed(() => permissionRows(props.failure));
</script>

<template>
  <div class="permission-notice" role="status">
    <span>{{ t(permissionDescription(failure)) }}</span>
    <span v-for="row in rows" :key="row.rowKey" class="permission-action">
      {{ [row.system, row.permission, ...row.sources].filter(Boolean).join(' · ') }}
    </span>
    <span v-if="!target && failure.subject === 'current'">{{ t('permission_contact') }}</span>
    <div v-if="target || onRetry" class="permission-options">
      <a v-if="target" :href="target.url" target="_blank" rel="noopener noreferrer">
        {{ t(target.exact ? 'permission_apply' : 'permission_center') }}
      </a>
      <button v-if="onRetry" type="button" @click="onRetry()">{{ t('permission_retry') }}</button>
    </div>
  </div>
</template>

<style scoped lang="scss">
.permission-notice {
  display: grid;
  gap: var(--bklog-space-4);
  padding: var(--bklog-space-8) var(--bklog-space-12);
  color: var(--bk-text-strong);
  font-size: var(--bklog-font-special);
  line-height: var(--bklog-line-height-action);
  text-align: center;
  white-space: normal;
  overflow-wrap: anywhere;
}

.permission-action { color: var(--bk-text-body); }

.permission-options {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: var(--bklog-space-4) var(--bklog-space-16);
  margin-top: var(--bklog-space-4);

  a, button {
    padding: 0;
    color: var(--bklog-brand-primary);
    font: inherit;
    text-decoration: none;
    background: none;
    border: none;
    cursor: pointer;
    &:hover { text-decoration: underline; }
    &:focus-visible { outline: 2px solid currentColor; outline-offset: 2px; }
  }
}
</style>
