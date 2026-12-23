/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2017-2025 THL A29 Limited, a Tencent company.  All rights reserved.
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

import { computed, defineComponent, onScopeDispose, shallowRef, watch } from 'vue';

import { Button, Dialog, Message, Radio } from 'bkui-vue';
import dayjs from 'dayjs';
import { alertIssues, issueShields, linkAlert } from 'monitor-api/modules/issue';
import { getReceiver } from 'monitor-api/modules/notice_group';
import { useI18n } from 'vue-i18n';

import { ISSUES_STATUS_MAP, IssueStatusEnum } from '../../../alarm-issues/constant';
import LinkExistingIssue from '../../../components/link-existing-issue/link-existing-issue';
import AlarmFollowUpResultDialog from './alarm-follow-up-result-dialog';

import type { IssueStatusType } from '../../../alarm-issues/typing/constants';
import type {
  LinkExistingIssueItem,
  LinkExistingIssueRemindReceiver,
} from '../../../components/link-existing-issue/link-existing-issue';

import './alarm-follow-up-dialog.scss';

/** 告警屏蔽覆盖项 */
interface AlertCoverageItem {
  alert_id?: number | string;
  effective_shield_status?: boolean | null | number | string;
}

/** 告警已关联 Issue 项 */
interface AlertIssueItem {
  assignee?: string[];
  expected_resolve_time?: null | number;
  id: string;
  is_overdue?: boolean;
  name: string;
  redirected_from?: null | string;
  remind_receivers?: LinkExistingIssueRemindReceiver[];
  status: IssueStatusType;
  status_display?: string;
}

/** 告警已关联 Issue 响应 */
interface AlertIssuesResponse {
  alert_found?: boolean;
  issues?: AlertIssueItem[];
  partial_errors?: string[];
  read_partial?: boolean;
}

/** 跟进方式 */
type FollowMode = 'create' | 'link';

/** 屏蔽查询响应 */
interface IssueShieldsResponse {
  alerts_coverage?: AlertCoverageItem[];
}

/** 关联告警响应 */
interface LinkAlertResponse {
  already_linked?: boolean;
  associated?: boolean;
  status?: string;
}

/** 视图模式 */
type ViewMode = 'form' | 'summary';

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

/**
 * @description 将未知异常转为对象
 * @param {unknown} value - 异常对象
 * @returns {Record<string, unknown>} 对象
 */
function toRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' ? (value as Record<string, unknown>) : {};
}

export default defineComponent({
  name: 'AlarmFollowUpDialog',
  props: {
    /** 弹窗是否显示 */
    isShow: {
      type: Boolean,
      default: false,
    },
    /** 业务 ID */
    bizId: {
      type: [Number, String],
      default: '',
    },
    /** 告警 ID */
    alertId: {
      type: String,
      default: '',
    },
  },
  emits: {
    'update:isShow': (val: boolean) => typeof val === 'boolean',
    openIssueDetail: (issueId: string) => typeof issueId === 'string',
  },
  setup(props, { emit }) {
    const { t } = useI18n();

    /** 视图模式（默认表单态；关联成功关闭结果弹窗后进入摘要态） */
    const viewMode = shallowRef<ViewMode>('form');
    /** 是否从摘要态进入表单态 */
    const fromSummary = shallowRef(false);
    /** 摘要态内是否处于「关联已有 Issue」选择模式 */
    const summaryLinkMode = shallowRef(false);
    /** 已关联列表加载态 */
    const relatedLoading = shallowRef(false);
    /** 已关联 Issue 列表 */
    const relatedIssues = shallowRef<AlertIssueItem[]>([]);
    /** 是否能定位到告警 */
    const alertFound = shallowRef(true);
    /** 关系信息是否不完整 */
    const readPartial = shallowRef(false);
    /** 摘要态当前展示的 Issue ID */
    const activeSummaryIssueId = shallowRef('');
    /** 跟进方式 */
    const followMode = shallowRef<FollowMode>('create');
    /** 顶部已关联提示条是否展示 */
    const bannerVisible = shallowRef(true);
    /** 选中的 Issue ID */
    const selectedId = shallowRef('');
    /** 选中的 Issue 完整对象 */
    const selectedIssue = shallowRef<LinkExistingIssueItem | null>(null);
    /** 提交中 */
    const submitLoading = shallowRef(false);
    /** 结果弹窗是否显示 */
    const resultShow = shallowRef(false);
    /** 结果 Issue ID */
    const resultIssueId = shallowRef('');
    /** 结果 Issue 名称 */
    const resultIssueName = shallowRef('');

    /** 屏蔽查询加载态 */
    const shieldsLoading = shallowRef(false);
    /** 屏蔽查询失败 */
    const shieldsError = shallowRef(false);
    /** 当前告警覆盖态 */
    const alertCoverageList = shallowRef<AlertCoverageItem[]>([]);
    /** 用户组名称映射 */
    const groupNameMap = shallowRef(new Map<string, string>());

    /** 选择模块实例 */
    let selectRef: null | { validate: () => boolean } = null;
    /** 用户组名称是否已请求 */
    let groupLoaded = false;
    /** 已关联 Issue 请求序号 */
    let relatedRequestId = 0;
    /** 屏蔽请求序号 */
    let shieldsRequestId = 0;

    /** 已关联 Issue ID 列表 */
    const relatedIssueIds = computed(() => relatedIssues.value.map(item => String(item.id)));

    /** 摘要态当前展示的 Issue */
    const activeSummaryIssue = computed<AlertIssueItem | null>(() => {
      const list = relatedIssues.value;
      if (!list.length) return null;
      return list.find(item => String(item.id) === String(activeSummaryIssueId.value)) || list[0];
    });

    /** 摘要态预期解决时间文案 */
    const expectedResolveTimeText = computed(() => {
      const timestamp = activeSummaryIssue.value?.expected_resolve_time;
      if (!timestamp) return t('未设置');
      return dayjs.tz(timestamp * 1000, window.timezone).format('YYYY-MM-DD HH:mm ZZ');
    });

    /** 摘要态是否超时 */
    const summaryIsOverdue = computed(() => {
      const item = activeSummaryIssue.value;
      if (!item?.is_overdue) return false;
      return item.status !== IssueStatusEnum.RESOLVED && item.status !== IssueStatusEnum.ARCHIVED;
    });

    /** 摘要态跟进处理人 */
    const summaryAssigneeList = computed(() => {
      const assignee = activeSummaryIssue.value?.assignee;
      return Array.isArray(assignee) ? assignee.map(item => String(item)) : [];
    });

    /** 摘要态超时通知提醒人名称 */
    const summaryRemindReceiverNames = computed(() => {
      const receivers = activeSummaryIssue.value?.remind_receivers || [];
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
    });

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
     * @description 获取 Issue 状态文案
     * @param {AlertIssueItem} item - Issue 项
     * @returns {string} 状态文案
     */
    function getStatusText(item: AlertIssueItem) {
      return item.status_display || ISSUES_STATUS_MAP[item.status]?.alias || '--';
    }

    /**
     * @description 用已选 Issue 构造摘要态兜底展示数据（alert_issues 刷新失败时保底展示刚关联的 Issue）
     * @param {LinkExistingIssueItem | null} item - 选择模块回传的 Issue
     * @param {string} issueId - 关联成功 Issue ID
     * @param {string} issueName - 关联成功 Issue 名称
     * @returns {AlertIssueItem | null} 摘要项
     */
    function buildLinkedIssueFallback(
      item: LinkExistingIssueItem | null,
      issueId: string,
      issueName: string
    ): AlertIssueItem | null {
      if (!item && !issueId) return null;
      return {
        id: issueId || String(item?.id || ''),
        name: issueName || item?.name || String(issueId),
        status: (item?.status || IssueStatusEnum.UNRESOLVED) as IssueStatusType,
        status_display: item?.status_display,
        assignee: item?.assignee,
        expected_resolve_time: item?.expected_resolve_time ?? null,
        is_overdue: item?.is_overdue,
        remind_receivers: item?.remind_receivers,
      };
    }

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

    /**
     * @description 查询告警已关联 Issue；查询失败不影响后续跟进流程，仅不展示已关联 Issue 状态栏
     * @param {{ summary?: boolean }} options - 是否进入摘要态
     * @returns {Promise<void>} 无返回值
     */
    async function fetchAlertIssues(options: { summary?: boolean } = {}) {
      if (!props.bizId || !props.alertId) {
        relatedRequestId += 1;
        relatedIssues.value = [];
        alertFound.value = false;
        readPartial.value = false;
        relatedLoading.value = false;
        viewMode.value = 'form';
        fromSummary.value = false;
        followMode.value = 'create';
        resetShields();
        return;
      }
      const current = ++relatedRequestId;
      relatedLoading.value = true;
      try {
        const res = await alertIssues<{ alert_id: string; bk_biz_id: number }, AlertIssuesResponse>(
          {
            bk_biz_id: Number(props.bizId),
            alert_id: props.alertId,
          },
          { needMessage: false }
        );
        if (current !== relatedRequestId) return;
        const found = res?.alert_found !== false;
        alertFound.value = found;
        readPartial.value = !!res?.read_partial;
        const issues = (res?.issues || []) as AlertIssueItem[];
        if (!(options.summary && issues.length === 0 && relatedIssues.value.length > 0)) {
          relatedIssues.value = issues;
        }
        if (!found) {
          relatedIssues.value = [];
          viewMode.value = 'form';
          fromSummary.value = false;
          followMode.value = 'create';
          activeSummaryIssueId.value = '';
          resetShields();
          return;
        }
        if (options.summary) {
          viewMode.value = 'summary';
          fromSummary.value = true;
          const ids = relatedIssues.value.map(item => String(item.id));
          if (!ids.includes(String(activeSummaryIssueId.value))) {
            activeSummaryIssueId.value = ids[0] || '';
          }
          if (!readPartial.value && activeSummaryIssueId.value) {
            fetchShields(activeSummaryIssueId.value);
          } else {
            resetShields();
          }
          return;
        }
        if (issues.length) {
          activeSummaryIssueId.value = String(issues[0].id);
        } else {
          activeSummaryIssueId.value = '';
        }
        resetShields();
      } catch {
        if (current !== relatedRequestId) return;
        if (options.summary) {
          // 详情/摘要态刷新失败不影响已关联结果展示，保留刚关联的 Issue 兜底数据
          viewMode.value = 'summary';
          fromSummary.value = true;
          if (activeSummaryIssueId.value && !readPartial.value) {
            fetchShields(activeSummaryIssueId.value);
          } else {
            resetShields();
          }
          return;
        }
        // 默认态查询失败：不展示已关联状态栏，也不阻塞默认表单流程
        relatedIssues.value = [];
        readPartial.value = false;
        activeSummaryIssueId.value = '';
        viewMode.value = 'form';
        fromSummary.value = false;
        followMode.value = 'create';
        bannerVisible.value = true;
        resetShields();
      } finally {
        if (current === relatedRequestId) {
          relatedLoading.value = false;
        }
      }
    }

    /** 重置当前弹窗状态 */
    function resetDialogState() {
      relatedRequestId += 1;
      shieldsRequestId += 1;
      viewMode.value = 'form';
      fromSummary.value = false;
      summaryLinkMode.value = false;
      relatedLoading.value = false;
      relatedIssues.value = [];
      alertFound.value = true;
      readPartial.value = false;
      activeSummaryIssueId.value = '';
      followMode.value = 'create';
      bannerVisible.value = true;
      selectedId.value = '';
      selectedIssue.value = null;
      submitLoading.value = false;
      resultShow.value = false;
      resultIssueId.value = '';
      resultIssueName.value = '';
      clearShieldsData();
    }

    /** 打开弹窗时初始化并拉取数据 */
    function openDialog() {
      resetDialogState();
      loadReceiverGroup();
      fetchAlertIssues();
    }

    /** 回到摘要态 */
    function returnToSummary() {
      viewMode.value = 'summary';
      fromSummary.value = true;
      summaryLinkMode.value = false;
      bannerVisible.value = true;
      selectedId.value = '';
      selectedIssue.value = null;
    }

    /** 摘要态内进入「关联已有 Issue」选择模式：保留原弹窗与已关联 Issue 模块，仅替换下方内容 */
    function enterSummaryLinkMode() {
      summaryLinkMode.value = true;
      followMode.value = 'link';
      selectedId.value = '';
      selectedIssue.value = null;
    }

    /** 退出摘要态内选择模式，回到关联结果摘要 */
    function exitSummaryLinkMode() {
      if (submitLoading.value) return;
      summaryLinkMode.value = false;
      selectedId.value = '';
      selectedIssue.value = null;
    }

    /** 主弹窗显隐变化（右上角关闭 / ESC） */
    function handleMainShowChange(val: boolean) {
      if (val) return;
      if (submitLoading.value) return;
      if (viewMode.value === 'summary' && summaryLinkMode.value) {
        exitSummaryLinkMode();
        return;
      }
      if (viewMode.value === 'form' && fromSummary.value) {
        returnToSummary();
        return;
      }
      emit('update:isShow', false);
    }

    /** 表单态取消 */
    function handleCancel() {
      if (submitLoading.value) return;
      if (viewMode.value === 'summary' && summaryLinkMode.value) {
        exitSummaryLinkMode();
        return;
      }
      if (fromSummary.value) {
        returnToSummary();
        return;
      }
      emit('update:isShow', false);
    }

    /** 跟进方式切换 */
    function handleFormModeChange(mode: string) {
      if (mode === 'create' || mode === 'link') {
        followMode.value = mode;
      }
    }

    /** 记录选择模块实例 */
    function setSelectRef(el: unknown) {
      selectRef = (el as null | { validate: () => boolean }) || null;
    }

    /** 选择 Issue ID 变化 */
    function handleSelectedIdChange(val: string) {
      selectedId.value = val;
    }

    /** 选择 Issue 对象变化 */
    function handleSelectedIssueChange(val: LinkExistingIssueItem | null) {
      selectedIssue.value = val;
    }

    /** 隐藏顶部已关联提示条 */
    function handleCloseBanner() {
      bannerVisible.value = false;
    }

    /** 摘要态点击已关联 Issue：切换当前展示的跟进信息 */
    function handleSummaryIssueClick(issue: AlertIssueItem) {
      if (summaryLinkMode.value) return;
      const id = String(issue.id);
      const changed = id !== String(activeSummaryIssueId.value);
      activeSummaryIssueId.value = id;
      if (!readPartial.value && (changed || shieldsError.value)) {
        fetchShields(id);
      }
    }

    /** 摘要态点击「查看 Issue 详情」：打开当前展示 Issue 的详情侧滑 */
    function handleViewActiveIssueDetail() {
      const issueId = activeSummaryIssue.value?.id || activeSummaryIssueId.value;
      if (!issueId) return;
      emit('openIssueDetail', String(issueId));
    }

    /** 顶部提示条点击 Issue 名称查看详情 */
    function handleBannerIssueClick(issue: AlertIssueItem) {
      emit('openIssueDetail', String(issue.id));
    }

    /** 打开 Issue 详情侧滑 */
    function handleOpenIssueDetail(issueId: string) {
      if (!issueId) return;
      emit('openIssueDetail', String(issueId));
    }

    /**
     * @description 关联失败提示
     * @param {unknown} error - 异常
     * @returns {void}
     */
    function handleLinkError(error: unknown) {
      const errorObj = toRecord(error);
      const data = toRecord(errorObj.data);
      const response = toRecord(errorObj.response);
      const responseData = toRecord(response.data);
      const code = errorObj.code ?? data.code ?? responseData.code;
      if (Number(code) === 3337109) {
        Message({ theme: 'error', message: t('该 Issue 已合并，请关联主 Issue') });
        return;
      }
      const serverMessage = data.message ?? responseData.message ?? errorObj.message;
      Message({
        theme: 'error',
        message:
          typeof serverMessage === 'string' && serverMessage ? `${t('关联失败')}：${serverMessage}` : t('关联失败'),
      });
    }

    /** 确认关联 / 新建 Issue */
    async function handleConfirm() {
      if (submitLoading.value || !alertFound.value) return;
      if (followMode.value === 'create') {
        Message({ theme: 'warning', message: t('功能建设中') });
        return;
      }
      if (!selectedId.value) {
        selectRef?.validate();
        return;
      }
      submitLoading.value = true;
      try {
        await linkAlert<{ alert_id: string; bk_biz_id: number; issue_id: string }, LinkAlertResponse>(
          {
            bk_biz_id: Number(props.bizId),
            alert_id: props.alertId,
            issue_id: selectedId.value,
          },
          { needMessage: false }
        );
        resultIssueId.value = selectedId.value;
        resultIssueName.value = selectedIssue.value?.name || selectedId.value;
        resultShow.value = true;
      } catch (error) {
        handleLinkError(error);
      } finally {
        submitLoading.value = false;
      }
    }

    /** 结果弹窗显隐变化 */
    function handleResultShowChange(val: boolean) {
      if (val) return;
      handleResultClose();
    }

    /** 关闭结果弹窗，进入详情/摘要态并重新拉取已关联 Issue */
    function handleResultClose() {
      if (!resultShow.value) return;
      const linkedIssueId = resultIssueId.value;
      const linkedIssueFallback = buildLinkedIssueFallback(selectedIssue.value, linkedIssueId, resultIssueName.value);
      resultShow.value = false;
      resultIssueId.value = '';
      resultIssueName.value = '';
      selectedId.value = '';
      selectedIssue.value = null;
      followMode.value = 'create';
      bannerVisible.value = true;
      viewMode.value = 'summary';
      fromSummary.value = true;
      summaryLinkMode.value = false;
      if (linkedIssueId) {
        activeSummaryIssueId.value = linkedIssueId;
        if (linkedIssueFallback) {
          const exists = relatedIssues.value.some(item => String(item.id) === linkedIssueId);
          relatedIssues.value = exists
            ? relatedIssues.value.map(item =>
                String(item.id) === linkedIssueId ? { ...item, ...linkedIssueFallback } : item
              )
            : [...relatedIssues.value, linkedIssueFallback];
        }
      }
      fetchAlertIssues({ summary: true });
    }

    /** 渲染摘要态顶部「已关联 Issue」链接行 */
    const renderSummaryLinks = () => (
      <div class='follow-up-summary__links-row'>
        <span class='follow-up-summary__links-label'>{t('已关联 Issue')}</span>
        <div class='follow-up-summary__links'>
          {relatedIssues.value.map(item => (
            <span
              key={String(item.id)}
              class='follow-up-summary__link'
              onClick={() => handleSummaryIssueClick(item)}
            >
              {`${item.name} · ${getStatusText(item)}`}
            </span>
          ))}
        </div>
      </div>
    );

    /** 渲染摘要态内容 */
    const renderSummary = () => {
      if (relatedLoading.value && !relatedIssues.value.length && !summaryLinkMode.value) {
        return <div class='follow-up-summary follow-up-summary--status'>{t('加载中...')}</div>;
      }
      if (!alertFound.value) {
        return (
          <div class='follow-up-summary'>
            <div class='follow-up-summary__error'>{t('无法定位该告警')}</div>
          </div>
        );
      }
      if (summaryLinkMode.value) {
        return (
          <div class='follow-up-summary'>
            {renderSummaryLinks()}
            <div class='follow-up-summary__selector'>
              <LinkExistingIssue
                ref={setSelectRef}
                bizId={props.bizId}
                modelValue={selectedId.value}
                relatedIssueIds={relatedIssueIds.value}
                onChange={handleSelectedIssueChange}
                onUpdate:modelValue={handleSelectedIdChange}
              />
            </div>
          </div>
        );
      }
      if (readPartial.value) {
        return (
          <div class='follow-up-summary'>
            <div class='follow-up-summary__partial'>
              <div>{t('部分已有 Issue 信息无法读取，可能存在其他跟进。')}</div>
              <div class='follow-up-summary__partial-title'>{t('关联信息读取不完整')}</div>
              <div class='follow-up-summary__partial-sub'>{t('有权限时可继续新建或关联。')}</div>
            </div>
          </div>
        );
      }
      const active = activeSummaryIssue.value;
      if (!active) {
        return (
          <div class='follow-up-summary'>
            <div class='follow-up-summary__empty'>{t('无数据')}</div>
          </div>
        );
      }
      return (
        <div class='follow-up-summary'>
          {renderSummaryLinks()}
          <div class='follow-up-summary__issue-title'>{t('{name} 的跟进信息', { name: active.name })}</div>
          <div class='follow-up-summary__detail'>
            <div class='follow-up-summary__row'>
              <span class='follow-up-summary__label'>{t('预期解决时间')}</span>
              <span class='follow-up-summary__value'>
                {expectedResolveTimeText.value}
                {summaryIsOverdue.value ? <span class='follow-up-summary__overdue'>{t('已超时')}</span> : undefined}
              </span>
            </div>
            <div class='follow-up-summary__row'>
              <span class='follow-up-summary__label'>{t('当前告警屏蔽')}</span>
              <span class={['follow-up-summary__value', currentShieldView.value.className]}>
                {currentShieldView.value.text}
              </span>
            </div>
            <div class='follow-up-summary__row'>
              <span class='follow-up-summary__label'>{t('负责人')}</span>
              <span class='follow-up-summary__value'>
                {summaryAssigneeList.value.length
                  ? summaryAssigneeList.value.map(name => (
                      <span
                        key={name}
                        class='follow-up-summary__tag'
                      >
                        <i class='icon-monitor icon-mc-user-group follow-up-summary__tag-icon' />
                        {name}
                      </span>
                    ))
                  : t('未指派')}
              </span>
            </div>
            <div class='follow-up-summary__row'>
              <span class='follow-up-summary__label'>{t('超时通知提醒人')}</span>
              <span
                class='follow-up-summary__value follow-up-summary__value--remind'
                title={summaryRemindReceiverNames.value}
              >
                {summaryRemindReceiverNames.value || t('未设置')}
              </span>
            </div>
          </div>
          <span
            class='follow-up-summary__view-link'
            onClick={handleViewActiveIssueDetail}
          >
            {t('查看 {name} 详情', { name: active.name })}
          </span>
        </div>
      );
    };

    /** 渲染表单态内容 */
    const renderForm = () => {
      const showBanner =
        bannerVisible.value && relatedIssues.value.length > 0 && !readPartial.value && alertFound.value;
      const isLink = followMode.value === 'link';
      return (
        <div class='follow-up-form'>
          {showBanner ? (
            <div class='follow-up-banner'>
              <i class='icon-monitor icon-tips follow-up-banner__icon' />
              <span class='follow-up-banner__label'>{t('已关联 Issue')}：</span>
              <div class='follow-up-banner__names'>
                {relatedIssues.value.map(item => (
                  <span
                    key={String(item.id)}
                    class='follow-up-banner__name'
                    onClick={() => handleBannerIssueClick(item)}
                  >
                    {item.name}
                  </span>
                ))}
              </div>
              <i
                class='icon-monitor icon-mc-close follow-up-banner__close'
                onClick={handleCloseBanner}
              />
            </div>
          ) : undefined}
          {!alertFound.value ? <div class='follow-up-form__error'>{t('无法定位该告警')}</div> : undefined}
          {readPartial.value ? <div class='follow-up-form__notice'>{t('关联信息读取不完整')}</div> : undefined}
          <div class='follow-up-mode'>
            <div class='follow-up-mode__label'>{t('跟进方式')}</div>
            <div class='follow-up-mode__options'>
              <Radio
                label='create'
                modelValue={followMode.value}
                onUpdate:modelValue={handleFormModeChange}
              >
                {t('新建 Issue')}
              </Radio>
              <Radio
                label='link'
                modelValue={followMode.value}
                onUpdate:modelValue={handleFormModeChange}
              >
                {t('关联已有 Issue')}
              </Radio>
            </div>
          </div>
          <div class='follow-up-form__content'>
            <div style={{ display: isLink ? '' : 'none' }}>
              <LinkExistingIssue
                ref={setSelectRef}
                bizId={props.bizId}
                modelValue={selectedId.value}
                relatedIssueIds={relatedIssueIds.value}
                onChange={handleSelectedIssueChange}
                onUpdate:modelValue={handleSelectedIdChange}
              />
            </div>
            {followMode.value === 'create' ? <div class='follow-up-building'>{t('功能建设中')}</div> : undefined}
          </div>
        </div>
      );
    };

    /** 渲染底部操作栏 */
    const renderFooter = () => {
      if (viewMode.value === 'summary') {
        if (summaryLinkMode.value) {
          const disabled = !alertFound.value || submitLoading.value || relatedLoading.value || !selectedId.value;
          return (
            <div class='alarm-follow-up-dialog__footer'>
              <Button
                disabled={disabled}
                loading={submitLoading.value}
                theme='primary'
                onClick={handleConfirm}
              >
                {t('确认关联')}
              </Button>
              <Button
                disabled={submitLoading.value}
                onClick={exitSummaryLinkMode}
              >
                {t('取消')}
              </Button>
            </div>
          );
        }
        const disabled = !alertFound.value || relatedLoading.value;
        return (
          <div class='alarm-follow-up-dialog__footer'>
            <Button
              class='is-no-interaction'
              disabled={disabled}
              theme='primary'
            >
              {t('新建 Issue')}
            </Button>
            <Button
              disabled={disabled}
              onClick={enterSummaryLinkMode}
            >
              {t('关联已有')}
            </Button>
          </div>
        );
      }
      const isLink = followMode.value === 'link';
      const primaryDisabled = !alertFound.value || submitLoading.value || (isLink && !selectedId.value);
      return (
        <div class='alarm-follow-up-dialog__footer'>
          <Button
            disabled={primaryDisabled}
            loading={submitLoading.value}
            theme='primary'
            onClick={handleConfirm}
          >
            {isLink ? t('确认关联') : t('新建 Issue')}
          </Button>
          <Button
            disabled={submitLoading.value}
            onClick={handleCancel}
          >
            {t('取消')}
          </Button>
        </div>
      );
    };

    watch(
      () => props.isShow,
      val => {
        if (val) {
          openDialog();
        } else {
          relatedRequestId += 1;
          shieldsRequestId += 1;
          resultShow.value = false;
        }
      },
      { immediate: true }
    );

    watch(
      () => [props.bizId, props.alertId],
      () => {
        if (props.isShow) {
          openDialog();
        }
      }
    );

    onScopeDispose(() => {
      relatedRequestId += 1;
      shieldsRequestId += 1;
    });

    return {
      t,
      viewMode,
      resultShow,
      resultIssueId,
      resultIssueName,
      renderSummary,
      renderForm,
      renderFooter,
      handleMainShowChange,
      handleResultShowChange,
      handleOpenIssueDetail,
    };
  },
  render() {
    const isSummary = this.viewMode === 'summary';
    return [
      <Dialog
        key='alarm-follow-up-dialog'
        width={isSummary ? 640 : 804}
        class='alarm-follow-up-dialog'
        v-slots={{
          default: () => (isSummary ? this.renderSummary() : this.renderForm()),
          footer: () => this.renderFooter(),
        }}
        header-position='left'
        isShow={this.isShow && !this.resultShow}
        title={this.t('告警跟进')}
        onUpdate:isShow={this.handleMainShowChange}
      />,
      <AlarmFollowUpResultDialog
        key='alarm-follow-up-result-dialog'
        isShow={this.isShow && this.resultShow}
        issueId={this.resultIssueId}
        issueName={this.resultIssueName}
        onOpenIssueDetail={this.handleOpenIssueDetail}
        onUpdate:isShow={this.handleResultShowChange}
      />,
    ];
  },
});
