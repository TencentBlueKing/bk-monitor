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
import { batchUpdateV2, matchDebugV2, matchHistoryV2 } from 'monitor-api/modules/assign';
import { checkAllowedByActionIds } from 'monitor-api/modules/iam';
import {
  createAssignGroup,
  destroyAssignGroup,
  listActionConfig,
  listAssignGroup,
  listAssignRule,
  listUserGroup,
  listUsersUser,
  retrieveAssignGroup,
} from 'monitor-api/modules/model';

import { readGroup, readHistoryGroups, readMatches, readRule, writeDraft } from '../transform';
import { useMatchRuleFields } from '@/hooks/use-match-rule-fields';

import type {
  DebugAlertDTO,
  DebugGroupDTO,
  GovernanceSource,
  GroupDTO,
  HistoryAlertDTO,
  HistoryGroupDTO,
  HistoryResultDTO,
  SavedRuleDTO,
  Translate,
} from '../typings';

/**
 * 构造真实接口数据源
 * @description 将业务空间上下文、翻译函数与取消信号绑定到各接口调用，返回满足统一能力边界的实现；
 * 组详情与原始规则需通过完整性校验，防止不完整数据成为整组写入的基线
 * @param {number} bizId - 当前业务空间标识
 * @param {Translate} t - 国际化翻译函数，用于生成错误提示
 * @param {AbortSignal} signal - 取消信号，随每次请求传入以中止过期任务
 * @returns {GovernanceSource} 真实接口实现
 */
export function realSource(bizId: number, t: Translate, signal: AbortSignal): GovernanceSource {
  /** 请求公共上下文，统一携带当前业务空间标识 */
  const context = { bk_biz_id: bizId };
  /** 请求公共选项：关闭默认消息与业务参数注入，403 正常抛错，并绑定取消信号 */
  const options = { needMessage: false, needBiz: false, reject403: true, signal };

  return {
    /** 创建匹配字段加载器，每次调用生成独立的字段能力集合 */
    createFields: () => useMatchRuleFields(bizId),
    /**
     * 查询当前空间的权限集合
     * @description 一次性取回所需动作的权限判定结果，再分别得出查看、管理与告警组查看权限
     * @returns 各类权限开关
     */
    async permissions() {
      const rows: { action_id: string; is_allowed: boolean }[] = await checkAllowedByActionIds(
        {
          ...context,
          action_ids: ['view_rule_v2', 'manage_rule_v2', 'view_notify_team_v2'],
        },
        options
      );
      /**
       * 判定指定动作是否已授权
       * @param {string} id - 动作标识
       * @returns {boolean} 是否允许
       */
      const allowed = (id: string) => rows.some(row => row.action_id === id && row.is_allowed === true);
      return {
        view: allowed('view_rule_v2'),
        manage: allowed('manage_rule_v2'),
        teams: allowed('view_notify_team_v2'),
      };
    },
    /**
     * 查询规则组列表
     * @description 将接口返回的组结构统一转换为页面使用的组结构
     * @returns 转换后的规则组列表
     */
    async groups() {
      const data: GroupDTO[] = await listAssignGroup({ ...context }, options);
      if (
        !Array.isArray(data) ||
        data.some(group => !group || !Number.isSafeInteger(group.id) || group.id <= 0) ||
        new Set(data.map(group => group.id)).size !== data.length
      ) {
        throw new Error(t('规则加载失败'));
      }
      return data.map(readGroup);
    },
    /**
     * 查询单个规则组详情
     * @description 组详情会作为下一次写入的基线，组设置缺失或类型异常时直接拒绝，不能按列表展示逻辑补齐
     * @param {number} id - 规则组标识
     * @returns 转换后的规则组
     */
    async group(id) {
      const group: GroupDTO = await retrieveAssignGroup(id, { ...context }, options);
      if (group?.id !== id || (group.bk_biz_id !== bizId && group.bk_biz_id !== 0)) {
        throw new Error(t('规则组归属不一致'));
      }
      // 组详情会成为下一次写入的基线，不能像列表展示那样用空对象补齐缺失的 settings。
      if (!group?.settings || typeof group.settings !== 'object' || Array.isArray(group.settings)) {
        throw new Error(t('规则组设置不完整，请重新加载'));
      }
      return readGroup(group);
    },
    /**
     * 批量查询规则组下的原始规则
     * @description 校验组标识合法性；保留响应外层检查分页元信息，带分页信息、响应不完整、归属不符或标识重复时
     * 拒绝返回，避免把某一页当作整组写入而遗漏其余页
     * @param {number[]} ids - 规则组标识列表
     * @returns 转换后的规则列表
     */
    async rules(ids) {
      if (!ids.length) return [];
      if (ids.some(id => !Number.isSafeInteger(id) || id <= 0)) throw new Error(t('规则组归属不一致'));
      /** 单个组与多个组分别使用不同的查询参数形式 */
      const filter = ids.length === 1 ? { assign_group_id: ids[0] } : { assign_group_ids: JSON.stringify(ids) };
      // 保留响应外层检查 _meta，避免把某一页当作整组交给 A6-v2，误删其余页的规则。
      const response: { _meta?: unknown; data: SavedRuleDTO[]; result?: boolean } = await listAssignRule(
        { ...context, ...filter },
        { ...options, needRes: true }
      );
      if (
        response?.result === false ||
        !Array.isArray(response?.data) ||
        response._meta ||
        response.data.some(row => !validRule(row, ids, bizId)) ||
        new Set(response.data.map(row => row.id)).size !== response.data.length
      ) {
        throw new Error(t('原始规则不完整，请重新加载'));
      }
      return response.data.map(row => readRule(row));
    },
    /**
     * 查询下拉候选数据
     * @description 依据是否有告警组查看权限决定是否拉取告警组；流程候选仅保留指定插件类型，并标记未启用项
     * @param {boolean} teams - 是否具备告警组查看权限
     * @returns 告警组与流程候选集合
     */
    async lookups(teams) {
      const [groups, actions] = await Promise.all([
        teams ? listUserGroup({ ...context }, options) : Promise.resolve([]),
        listActionConfig({ ...context, with_advance_fields: 'no' }, options),
      ]);
      return {
        teams: groups.map(({ id, name }) => ({ id, name })),
        processes: actions
          .filter(item => ['itsm', 'itsmv4'].includes(item.plugin_type))
          .map(({ id, name, is_enabled }) => ({ id, name, disabled: is_enabled === false })),
      };
    },
    /**
     * 模糊查询用户候选
     * @description 按固定首页分页返回候选项，展示名缺失时回退为账号标识
     * @param {string} keyword - 模糊匹配关键字
     * @param {number} limit - 单页返回数量
     * @returns 命中总数与用户候选项
     */
    async users(keyword, limit) {
      const data = await listUsersUser(
        {
          ...context,
          app_code: 'bk-magicbox',
          page: 1,
          page_size: limit,
          fuzzy_lookups: keyword,
        },
        options
      );
      return {
        count: data.count,
        list: data.results.map(item => ({ id: item.username, name: item.display_name || item.username })),
      };
    },
    /**
     * 新建规则组
     * @description 仅提交去除首尾空白的名称、优先级与组设置，并把返回结构转换为页面使用的组结构
     * @param {RuleGroup} group - 待创建的规则组
     * @returns 创建后的规则组
     */
    async create(group) {
      return readGroup(
        await createAssignGroup(
          {
            ...context,
            name: group.name.trim(),
            priority: group.priority,
            settings: group.settings,
          },
          options
        )
      );
    },
    /**
     * 删除规则组
     * @param {number} id - 规则组标识
     * @returns {Promise<void>} 删除请求完成的 Promise
     */
    async destroy(id) {
      await destroyAssignGroup(id, { ...context }, options);
    },
    /**
     * 按时间窗口调试命中情况
     * @description 未传草稿时按已保存配置调试；传入空规则数组表示模拟清空目标组，两者不能混同
     * @param {TimeWindow} range - 调试时间窗口，解构为起止时间
     * @param {GroupData} [draft] - 可选草稿快照
     * @returns 按组归集的命中样本
     */
    async debug([start, end], draft) {
      // 不传草稿时按已保存配置调试。传入空规则数组会模拟清空目标组，两者必须区分。
      /** 调试返回的按组归集结果 */
      const groups: DebugGroupDTO[] = await matchDebugV2(
        {
          ...(draft ? writeDraft(draft) : context),
          start_time: start,
          end_time: end,
          max_alert_count: 1000,
        },
        options
      );
      if (!Array.isArray(groups) || !groups.every(validDebugGroup)) throw new Error(t('调试结果不可用'));
      return readMatches(groups, draft);
    },
    /**
     * 查询当前业务在指定窗口内的历史命中
     * @description 全局历史入口查询业务内各规则组的建档快照。切换业务、切换查询窗口或关闭抽屉均可取消请求。
     * @param {TimeWindow} range - 左闭右开的秒级查询窗口
     * @param {AbortSignal} requestSignal - 当前抽屉查询的取消信号
     * @returns 按历史配置版本归集的规则组与窗口完整性
     */
    async history([start, end], requestSignal) {
      const result: HistoryResultDTO = await matchHistoryV2(
        { ...context, start_time: start, end_time: end, max_alert_count: 1000 },
        { ...options, signal: AbortSignal.any([signal, requestSignal]) }
      );
      // 完整性和窗口回显是判断空结果的依据。缺失字段或窗口不一致时按查询失败处理。
      const meta = result?.meta;
      if (
        !Array.isArray(result?.groups) ||
        !result.groups.every(validHistoryGroup) ||
        meta?.start_time !== start ||
        meta?.end_time !== end ||
        !Number.isSafeInteger(meta.returned_alert_count) ||
        !Number.isSafeInteger(meta.scanned_alert_count) ||
        typeof meta.history_complete !== 'boolean' ||
        typeof meta.truncated !== 'boolean' ||
        !Array.isArray(meta.partial_reasons) ||
        !meta.partial_reasons.every(reason => typeof reason === 'string')
      ) {
        throw new Error(t('历史命中结果不可用'));
      }
      return { groups: readHistoryGroups(result.groups), meta };
    },
    /** 提交由 writeDraft 生成的整组载荷，回读核验由调用方负责 */
    save: body => batchUpdateV2(body, options),
  };
}

/**
 * 校验调试规则和样本列表的结构
 * @description 规则必须包含生效样本数组。兼容省略压制样本的返回，样本 ID 必须保留为字符串，避免丢失大整数精度。
 * @param {DebugGroupDTO} group - 调试接口返回的规则组
 * @returns {boolean} 组内规则及样本列表可用于结果映射
 */
function validDebugGroup(group: DebugGroupDTO) {
  const validSample = (sample: DebugAlertDTO) => typeof sample?.id === 'string';
  return (
    Array.isArray(group?.rules) &&
    group.rules.every(
      rule =>
        Array.isArray(rule?.alerts) &&
        rule.alerts.every(validSample) &&
        (rule.suppressed_alerts === undefined ||
          (Array.isArray(rule.suppressed_alerts) && rule.suppressed_alerts.every(validSample)))
    )
  );
}

/**
 * 校验历史规则组及其命中记录
 * @description 允许历史组名、优先级及条件缺失，要求规则归属一致且三类样本列表结构齐全。
 * @param {HistoryGroupDTO} group - 接口返回的历史规则组
 * @returns {boolean} 该组可用于历史结果转换
 */
function validHistoryGroup(group: HistoryGroupDTO) {
  return (
    Number.isSafeInteger(group?.group_id) &&
    (group.group_name === null || typeof group.group_name === 'string') &&
    (group.priority === null || Number.isSafeInteger(group.priority)) &&
    Array.isArray(group.rules) &&
    group.rules.every(
      rule =>
        Number.isSafeInteger(rule?.id) &&
        rule.assign_group_id === group.group_id &&
        (rule.conditions == null ||
          (Array.isArray(rule.conditions) &&
            rule.conditions.every(
              condition => typeof condition?.field === 'string' && Array.isArray(condition.value)
            ))) &&
        [rule.alerts, rule.suppressed_alerts, rule.unknown_alerts].every(
          rows => Array.isArray(rows) && rows.every(validHistorySample)
        )
    )
  );
}

/**
 * 校验历史样本的必需字段
 * @description 检查列表展示和命中分类所需的字段。
 * @param {HistoryAlertDTO} sample - 接口返回的单条告警样本
 * @returns {boolean} 样本基本结构符合历史契约
 */
function validHistorySample(sample: HistoryAlertDTO) {
  return (
    typeof sample?.id === 'string' &&
    typeof sample.alert_name === 'string' &&
    typeof sample.content === 'string' &&
    Number.isSafeInteger(sample.time) &&
    typeof sample.history_complete === 'boolean' &&
    Array.isArray(sample.action_types) &&
    Array.isArray(sample.noise_scopes) &&
    !!sample.suppressed_actions &&
    typeof sample.suppressed_actions === 'object' &&
    !Array.isArray(sample.suppressed_actions) &&
    !!sample.suppressed_noise_scopes &&
    typeof sample.suppressed_noise_scopes === 'object' &&
    !Array.isArray(sample.suppressed_noise_scopes)
  );
}

// A2 是整组写入的底稿。缺失必需数组、错误归属或重复 ID 均不能解释为可提交的空数据。
/**
 * 校验原始规则能否作为整组写入底稿
 * @description 校验标识、组归属、业务归属（允许业务标识为 0）、必需数组、条件结构与分发配置非空；
 * 任一不满足即判定不可用，避免把缺失数据解释成可提交的空数据
 * @param {SavedRuleDTO} row - 单条原始规则
 * @param {number[]} ids - 允许归属的规则组标识列表
 * @param {number} bizId - 当前业务空间标识
 * @returns {boolean} 是否可作为写入底稿
 */
function validRule(row: SavedRuleDTO, ids: number[], bizId: number) {
  return (
    row &&
    Number.isSafeInteger(row.id) &&
    row.id > 0 &&
    ids.includes(row.assign_group_id) &&
    (row.bk_biz_id === bizId || row.bk_biz_id === 0) &&
    Array.isArray(row.actions) &&
    Array.isArray(row.user_groups) &&
    Array.isArray(row.conditions) &&
    row.conditions.every(item => typeof item?.field === 'string' && Array.isArray(item.value)) &&
    row.dispatch_config !== null
  );
}
