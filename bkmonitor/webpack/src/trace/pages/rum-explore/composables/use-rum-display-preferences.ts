/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2017-2025 Tencent.  All rights reserved.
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
import { computed, shallowRef } from 'vue';

import {
  type RumEllipsisModeType,
  RUM_DISPLAY_PREFERENCES_KEY,
  RUM_ELLIPSIS_MODE_LIST,
  RumEllipsisModeEnum,
} from '../constants';

import type { IRumDisplayPreferences } from '../typings';

/**
 * @description 校验链接或本地缓存里的省略方式。
 * @param value 待校验的省略方式
 * @returns 有效的省略方式，无效时返回 undefined
 */
const parseEllipsisMode = (value: unknown) => {
  return RUM_ELLIPSIS_MODE_LIST.find(item => item.value === value)?.value;
};

/**
 * @description 读取当前浏览器站点的展示偏好，按字段校验趋势图状态和省略方式。
 * @returns 已校验的展示偏好，读取失败时返回 undefined
 */
const readPreferences = (): IRumDisplayPreferences | undefined => {
  try {
    const raw = window.localStorage.getItem(RUM_DISPLAY_PREFERENCES_KEY);
    const stored = raw ? JSON.parse(raw) : null;
    return {
      trendExpanded: typeof stored?.trendExpanded === 'boolean' ? stored.trendExpanded : undefined,
      ellipsisMode: parseEllipsisMode(stored?.ellipsisMode),
    };
  } catch {
    return undefined;
  }
};

/**
 * @description 初始化并维护 RUM 检索的展示偏好，省略方式优先使用链接中的有效值。
 * @param urlEllipsisMode 链接中的省略方式参数
 * @returns 当前趋势图展开状态、省略方式及更新方法
 */
export const useRumDisplayPreferences = (urlEllipsisMode: unknown) => {
  /** 当前页面生效的展示偏好，初始从本地缓存读取并校验，读取失败时以空对象兜底。 */
  const preferences = shallowRef<IRumDisplayPreferences>(readPreferences() ?? {});
  /** 链接带入的有效省略方式，优先于本地偏好；用户主动修改后清空该值。 */
  const linkedEllipsisMode = shallowRef(parseEllipsisMode(urlEllipsisMode));
  /** 趋势图是否展开，尚未保存过偏好时默认展开。 */
  const trendExpanded = computed(() => preferences.value.trendExpanded ?? true);
  /** 当前生效的省略方式，按链接值、本地偏好、默认值的顺序取值。 */
  const ellipsisMode = computed(
    () => linkedEllipsisMode.value ?? preferences.value.ellipsisMode ?? RumEllipsisModeEnum.START
  );
  /** 写入本地缓存失败时暂存的操作，下次变更时与最新缓存合并后重试保存。 */
  let unsavedChanges: IRumDisplayPreferences = {};

  /**
   * @description 将本次变更和此前尚未写入的字段合并到最新本地配置，并立即更新界面。
   * @param patch 本次操作修改的偏好字段
   */
  const changePreferences = (patch: IRumDisplayPreferences) => {
    unsavedChanges = { ...unsavedChanges, ...patch };
    // 读取最新值，保留其他页面已保存的字段。
    const next = { ...(readPreferences() ?? preferences.value), ...unsavedChanges };
    preferences.value = next;
    try {
      window.localStorage.setItem(RUM_DISPLAY_PREFERENCES_KEY, JSON.stringify(next));
      unsavedChanges = {};
    } catch {
      // 存储不可用时保留当前操作，之后的操作会尝试一并保存。
    }
  };

  /**
   * @description 保存用户操作后的趋势图展开状态。
   * @param value 趋势图是否展开
   */
  const changeTrendExpanded = (value: boolean) => {
    changePreferences({ trendExpanded: value });
  };

  /**
   * @description 保存用户选中的省略方式，并用该选择替换链接带入的展示值。
   * @param value 用户选中的省略方式
   */
  const changeEllipsisMode = (value: RumEllipsisModeType) => {
    changePreferences({ ellipsisMode: value });
    linkedEllipsisMode.value = undefined;
  };

  return {
    trendExpanded,
    ellipsisMode,
    changeTrendExpanded,
    changeEllipsisMode,
  };
};
