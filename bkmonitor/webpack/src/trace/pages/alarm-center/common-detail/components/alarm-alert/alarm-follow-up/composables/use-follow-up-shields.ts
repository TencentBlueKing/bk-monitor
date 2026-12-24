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

import { issueShields } from 'monitor-api/modules/issue';
import { getReceiver } from 'monitor-api/modules/notice_group';
import { useI18n } from 'vue-i18n';

import type { LinkExistingIssueRemindReceiver } from '../../../../../components/link-existing-issue/link-existing-issue';
import type { AlertCoverageItem, FollowUpDialogProps, IssueShieldsResponse } from '../types';

export function useFollowUpShields(props: FollowUpDialogProps) {
  const { t } = useI18n();

  /** 屏蔽查询加载态 */
  const shieldsLoading = shallowRef(false);
  /** 屏蔽查询失败 */
  const shieldsError = shallowRef(false);
  /** 当前告警覆盖态 */
  const alertCoverageList = shallowRef<AlertCoverageItem[]>([]);
  /** 用户组名称映射 */
  const groupNameMap = shallowRef(new Map<string, string>());

  /** 用户组名称是否已请求 */
  let groupLoaded = false;
  /** 屏蔽请求序号 */
  let shieldsRequestId = 0;

  /** 有效的屏蔽状态值 */
  const EFFECTIVE_SHIELD_STATUS = ['1', 'active', 'effective', 'enabled', 'in_effect', 'shielded', 'success', 'true'];

  /** 无效的屏蔽状态值 */
  const INACTIVE_SHIELD_STATUS = [
    '0',
    'disabled',
    'ended',
    'expired',
    'false',
    'inactive',
    'not_shielded',
    'none',
    'released',
    'unshielded',
  ];

  /** 状态值归一化 */
  const normalizeShieldStatus = (value: unknown) =>
    String(value ?? '')
      .trim()
      .toLowerCase();

  /**
   * @description 判断是否为生效状态
   * @param {unknown} value - 状态值
   * @returns {boolean} 是否生效
   */
  function isEffectiveStatus(value: unknown) {
    if (value === true) return true;
    if (value === false || value === null || value === undefined) return false;
    if (typeof value === 'number') return value === 1;
    return EFFECTIVE_SHIELD_STATUS.includes(normalizeShieldStatus(value));
  }

  /**
   * @description 判断是否为明确失效状态
   * @param {unknown} value - 状态值
   * @returns {boolean} 是否失效
   */
  function isInactiveStatus(value: unknown) {
    if (value === false) return true;
    if (value === null || value === undefined || value === true) return false;
    if (typeof value === 'number') return value === 0;
    return INACTIVE_SHIELD_STATUS.includes(normalizeShieldStatus(value));
  }

  /** 当前告警覆盖信息 */
  const currentAlertCoverage = computed(() => {
    const list = alertCoverageList.value || [];
    return (
      list.find(item => item && String(item.alert_id) === String(props.alertId)) ||
      (list.length === 1 && list[0]?.alert_id == null ? list[0] : null)
    );
  });

  /** 当前告警屏蔽展示 */
  const currentShieldView = computed(() => {
    if (shieldsLoading.value) return { text: t('加载中...'), className: 'is-plain' };
    if (shieldsError.value) return { text: t('待核验'), className: 'is-pending' };
    const raw = currentAlertCoverage.value?.effective_shield_status;
    if (isEffectiveStatus(raw)) return { text: t('屏蔽中'), className: 'is-success' };
    if (isInactiveStatus(raw)) return { text: t('未屏蔽'), className: 'is-muted' };
    return { text: t('待核验'), className: 'is-pending' };
  });

  /**
   * @description 加载用户组名称，用于提醒人名称兜底
   * @returns {void}
   */
  function loadReceiverGroup() {
    if (groupLoaded) return;
    groupLoaded = true;
    getReceiver()
      .then((data: Array<{ children?: Array<Record<string, unknown>>; id: string }>) => {
        const children = data?.find(item => item.id === 'group')?.children || [];
        const map = new Map<string, string>();
        for (const item of children) {
          const name = (item.display_name || item.name) as string;
          map.set(String(item.id), name || String(item.id));
        }
        groupNameMap.value = map;
      })
      .catch(() => {
        groupLoaded = false;
      });
  }

  /**
   * @description 构造超时通知提醒人名称展示文案
   * @param {LinkExistingIssueRemindReceiver[]} receivers - 提醒人列表
   * @returns {string} 显示名称
   */
  function buildRemindReceiverNames(receivers: LinkExistingIssueRemindReceiver[] = []) {
    return receivers
      .map(item => {
        if (item.display_name) return item.display_name;
        if (item.type === 'group') {
          const groupName = groupNameMap.value.get(String(item.id));
          if (groupName) return groupName;
        }
        return String(item.id);
      })
      .join('、');
  }

  /** 清空屏蔽数据 */
  function clearShieldsData() {
    shieldsLoading.value = false;
    shieldsError.value = false;
    alertCoverageList.value = [];
  }

  /** 清空屏蔽数据并丢弃过期响应 */
  function resetShields() {
    shieldsRequestId += 1;
    clearShieldsData();
  }

  /** 仅丢弃过期屏蔽请求，不改当前展示数据 */
  function cancelRequest() {
    shieldsRequestId += 1;
  }

  /**
   * @description 查询指定 Issue 的屏蔽状态
   * @param {string} issueId - Issue ID
   * @returns {Promise<void>} 无返回值
   */
  async function fetchShields(issueId: string) {
    if (!props.bizId || !props.alertId || !issueId) {
      resetShields();
      return;
    }
    const current = ++shieldsRequestId;
    shieldsLoading.value = true;
    shieldsError.value = false;
    alertCoverageList.value = [];
    try {
      const res = await issueShields<
        { alert_ids: string[]; bk_biz_id: number; issue_id: string },
        IssueShieldsResponse
      >(
        {
          bk_biz_id: Number(props.bizId),
          issue_id: issueId,
          alert_ids: [props.alertId],
        },
        { needMessage: false }
      );
      if (current !== shieldsRequestId) return;
      alertCoverageList.value = res?.alerts_coverage || [];
    } catch {
      if (current !== shieldsRequestId) return;
      shieldsError.value = true;
      alertCoverageList.value = [];
    } finally {
      if (current === shieldsRequestId) {
        shieldsLoading.value = false;
      }
    }
  }

  return {
    shieldsError,
    currentShieldView,
    loadReceiverGroup,
    buildRemindReceiverNames,
    resetShields,
    cancelRequest,
    fetchShields,
  };
}
