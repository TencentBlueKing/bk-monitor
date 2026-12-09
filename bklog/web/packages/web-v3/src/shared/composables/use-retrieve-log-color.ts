/*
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
 */
import { computed, onMounted, ref, type Ref } from 'vue';

export type RetrieveLogColorMode = 'v2' | 'v3';

const STORAGE_KEY = 'bklog-retrieve-log-color';
const ATTR_NAME = 'data-bklog-log-color';

const sharedMode: Ref<RetrieveLogColorMode> = ref('v3');
let applied = false;

function readStoredMode(): RetrieveLogColorMode {
  try {
    const value = window.localStorage.getItem(STORAGE_KEY);
    return value === 'v2' ? 'v2' : 'v3';
  } catch {
    return 'v3';
  }
}

function persistMode(mode: RetrieveLogColorMode) {
  try {
    window.localStorage.setItem(STORAGE_KEY, mode);
  } catch {
    // ignore quota / private mode failures
  }
}

function applyMode(mode: RetrieveLogColorMode) {
  sharedMode.value = mode;
  const root = document.documentElement;
  if (mode === 'v2') {
    root.setAttribute(ATTR_NAME, 'v2');
  } else {
    root.removeAttribute(ATTR_NAME);
  }
  persistMode(mode);
}

function ensureApplied() {
  if (applied || typeof document === 'undefined') {
    return;
  }
  applied = true;
  applyMode(readStoredMode());
}

export function useRetrieveLogColor() {
  ensureApplied();

  onMounted(() => {
    ensureApplied();
  });

  const logColorMode = computed(() => sharedMode.value);
  const isV2LogColor = computed(() => sharedMode.value === 'v2');
  const logColorLabel = computed(() => (sharedMode.value === 'v2' ? 'V2' : 'V3'));

  const setLogColorMode = (mode: RetrieveLogColorMode) => {
    applyMode(mode);
  };

  const toggleLogColor = () => {
    applyMode(sharedMode.value === 'v2' ? 'v3' : 'v2');
  };

  return {
    logColorMode,
    isV2LogColor,
    logColorLabel,
    setLogColorMode,
    toggleLogColor,
  };
}
