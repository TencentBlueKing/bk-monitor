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
import { isEqual } from 'lodash';

import { writeRule } from '../transform';

import type { Catalog, GroupData, Lookups, MatchGroup, Rule, RuleGroup, TimeWindow, Translate } from '../typings';
import type { DraftDTO, SaveResultDTO } from '../typings/api';
import type { DraftErrors, RuleErrors } from '../utils/rules';
import type { useMatchRuleFields } from '@/hooks/use-match-rule-fields';

/**
 * 当前空间的操作权限集合
 * @description 分别控制规则查看、规则管理与告警组候选拉取
 */
export interface Access {
  /** 是否允许管理规则 */
  manage: boolean;
  /** 是否允许查看告警组 */
  teams: boolean;
  /** 是否允许查看规则 */
  view: boolean;
}

/**
 * 告警治理接口能力。未提供 history 时展示未接入提示，不能用当前规则调试代替历史。
 */
export interface GovernanceSource {
  /** 可选的资源管理页入口地址，缺失时不展示跳转链接 */
  resourceUrl?: string;
  /** 新建规则组 */
  create: (group: RuleGroup) => Promise<RuleGroup>;
  /** 创建匹配字段加载器 */
  createFields: () => MatchFields;
  /** 按时间窗口调试草稿或已保存配置 */
  debug: (range: TimeWindow, draft?: GroupData) => Promise<MatchGroup[]>;
  /** 删除规则组 */
  destroy: (id: number) => Promise<void>;
  /** 查询单个规则组详情 */
  group: (id: number) => Promise<RuleGroup>;
  /** 查询规则组列表 */
  groups: () => Promise<RuleGroup[]>;
  /** 查询历史命中结果，未实现时历史入口不可用 */
  history?: (range: TimeWindow) => Promise<MatchGroup[]>;
  /** 查询下拉候选数据 */
  lookups: (teams: boolean) => Promise<Lookups>;
  /** 查询当前空间的权限集合 */
  permissions: () => Promise<Access>;
  /** 批量查询规则组下的原始规则 */
  rules: (ids: number[]) => Promise<Rule[]>;
  /** 提交整组写入请求 */
  save: (body: DraftDTO) => Promise<SaveResultDTO>;
  /** 模糊查询用户候选 */
  users: (keyword: string, limit: number) => Promise<{ count: number; list: { id: string; name: string }[] }>;
}

/**
 * 匹配字段能力集合
 * @description 从字段加载 hook 的返回值中裁剪出配置页实际使用的字段与取值能力
 */
export type MatchFields = Pick<
  ReturnType<typeof useMatchRuleFields>,
  'fetchAllData' | 'fetchStrategyDimensions' | 'fields' | 'getValueFn' | 'valueMap'
>;

/**
 * 接口异常对象的可能结构
 * @description 仅按已知字段逐层解析，不从异常文本推断结构
 */
interface ApiFailure {
  status?: number;
  result?: boolean;
  code?: number;
  /** 嵌套的异常数据 */
  data?: ApiFailure;
  /** 错误详情，可为字符串或含提示信息的对象 */
  error_details?: string | { detail?: unknown; popup_message?: unknown };
  /** 错误文案 */
  message?: unknown;
  /** 按提交下标排列的规则级错误 */
  rules?: unknown[];
}

/**
 * 组装规则目录
 * @description 组按优先级降序排列；规则按组标识分块查询以限制请求长度，不截断组内规则
 * @param {GovernanceSource} source - 当前空间的数据源
 * @returns {Promise<Catalog>} 规则组与规则的完整目录
 */
export async function catalog(source: GovernanceSource): Promise<Catalog> {
  const groups = (await source.groups()).sort((a, b) => b.priority - a.priority);
  /** 汇总后的全部规则 */
  const rules: Rule[] = [];
  // 非空的 assign_group_ids 走无分页查询。分块限制 URL 长度，不截断组内规则。
  for (let i = 0; i < groups.length; i += 60) {
    const ids = groups.slice(i, i + 60).map(group => group.id);
    rules.push(...(await source.rules(ids)));
  }
  return { groups, rules };
}

/**
 * 将接口异常转换为可读文案
 * @description 优先取嵌套错误详情与提示信息；提供草稿与翻译函数时按提交下标把规则级错误标注到对应行，
 * 无命中再按已知字段拼装错误信息
 * @param {unknown} error - 捕获到的异常对象或字符串
 * @param {string} fallback - 无法解析时使用的兜底文案
 * @param {GroupData} [draft] - 可选草稿快照，用于定位规则级错误
 * @param {Translate} [t] - 可选国际化翻译函数
 * @returns {string} 可读的错误文案
 */
export function errorText(error: unknown, fallback: string, draft?: GroupData, t?: Translate) {
  const e = error as ApiFailure;
  const details = e?.data?.error_details ?? e?.error_details;
  const detail = typeof details === 'string' ? details : messages(details?.popup_message) || messages(details?.detail);
  if (detail) return detail;
  const message = e?.data?.message || e?.message || (typeof error === 'string' ? error : '');
  /** 服务端返回的规则级错误列表，按提交下标排列 */
  const form = validationBody(e);
  const issues = form.rules;
  if (draft && t) {
    const group = groupMessages(fieldMap(form));
    // 服务端下标属于实际提交数组，不能按筛选、排序后的表格下标定位。
    /** 按提交下标标注行号后的规则错误文案 */
    const rows = (Array.isArray(issues) ? issues : [])
      .map((issue, i) => {
        const reason = messages(issue);
        const id = draft.rules[i]?.id;
        return reason && t('第 {index} 行，{error}', { index: i + 1, error: (id ? `#${id} · ` : '') + reason });
      })
      .filter(Boolean);
    const reasons = [formMessage(form), ...Object.values(group), ...rows].filter(Boolean);
    if (reasons.length) return reasons.join(' / ');
  }
  /** 兜底解析时依次检查的已知字段 */
  const fields = [
    'name',
    'group_name',
    'priority',
    'settings',
    'dispatch_config',
    'conditions',
    'actions',
    'user_groups',
    'additional_tags',
  ];
  return (
    messages(message) ||
    fields
      .map(key => messages(form?.[key]))
      .filter(Boolean)
      .join(' · ') ||
    fallback
  );
}

/** HTTP 200 的业务错误和非 2xx 的响应包装不同，字段错误也可能放在 message 中。 */
function validationBody(error: ApiFailure) {
  // Error.name 是异常类型，展开后会丢失原型，不能把它作为规则组名称错误。
  if (!error?.data && error instanceof Error) return {};
  const body = fieldMap(error?.data?.data ?? error?.data ?? error);
  return {
    ...fieldMap(error?.message),
    ...fieldMap(error?.data?.message),
    ...fieldMap(body.message),
    ...body,
  };
}

function formMessage(body: Record<string, unknown>) {
  return [body.dispatch_config, body.user_groups, body.non_field_errors]
    .map(value => messages(value))
    .filter(Boolean)
    .join(' · ');
}

/**
 * 按提交下标提取组级与行级字段错误
 * @description 仅识别接口明示的字段，绝不从自然语言推断出错控件；下标必须在提交快照中解析；
 * 逐层展开流程与动作配置相关字段，无有效错误时返回 undefined
 * @param {unknown} error - 捕获到的异常对象
 * @param {GroupData} draft - 提交时的草稿快照
 * @returns {DraftErrors | undefined} 组级与行级字段错误集合
 */
export function readFieldErrors(error: unknown, draft: GroupData): DraftErrors | undefined {
  const e = error as ApiFailure;
  // 网关错误、超时和权限异常即使带回部分字段，也不能用来证明本次写入已被拒绝。
  if (e?.status != null && ![200, 400, 422].includes(e.status)) return;
  if (e?.status == null && error instanceof Error) return;
  if (e?.result === false && ([401, 403, 408].includes(e.code) || (e.code >= 500 && e.code < 600))) return;
  const body = validationBody(e);
  /** 汇总后的字段级错误集合 */
  const result: DraftErrors = { group: groupMessages(body), rows: new Map() };
  const form = formMessage(body);
  if (form) result.form = form;
  const rules = body.rules;
  if (Array.isArray(rules))
    rules.forEach((item, index) => {
      const row = draft.rules[index];
      if (!row || !item) return;
      const issue = fieldMap(item);
      const errors: RuleErrors = {};
      /**
       * 累加指定字段的错误文案
       * @param {keyof RuleErrors} key - 行级错误字段
       * @param {unknown} detail - 服务端返回的字段错误内容
       */
      const add = (key: keyof RuleErrors, detail: unknown) => {
        const message = messages(detail);
        if (message) errors[key] = [errors[key], message].filter(Boolean).join(' · ');
      };
      add('conditions', issue.conditions);
      add('enabled', issue.is_enabled);
      add('teams', issue.user_groups);
      add('tags', issue.additional_tags);
      add('severity', issue.alert_severity);
      const config = fieldMap(issue.dispatch_config);
      const ai = fieldMap(config.ai_analysis);
      add('analysis', ai.non_field_errors ?? (Array.isArray(config.ai_analysis) ? config.ai_analysis : undefined));
      add('alertChatIds', ai.alert_chat_ids);
      add('incidentChatIds', ai.incident_chat_ids);
      add('scopes', config.noise_scopes);
      add('remark', config.noise_remark);
      if (config.non_field_errors) add('modes', config.non_field_errors);
      else if (!errors.analysis && !errors.alertChatIds && !errors.incidentChatIds && !errors.scopes && !errors.remark)
        add('modes', issue.dispatch_config);
      if (Array.isArray(issue.actions)) {
        for (const action of issue.actions) {
          add('process', action?.action_id);
          add('upgradeInterval', action?.upgrade_config?.upgrade_interval);
          add('upgradeTeams', action?.upgrade_config?.user_groups);
        }
      }
      if (!errors.process && !errors.upgradeInterval && !errors.upgradeTeams) add('modes', issue.actions);
      if (Object.keys(errors).length) result.rows.set(row.key, errors);
    });
  if (result.form || result.rows.size || Object.keys(result.group).length) return result;
  // 序列化器有时把校验错误格式化为纯文字。没有行号时不猜测控件归属。
  if (e?.status === 400 || e?.status === 422 || (e?.result === false && [400, 422].includes(e.code))) {
    const text = errorText(error, '');
    if (text) return { ...result, form: text };
  }
}

/**
 * 回读整组基线数据
 * @description 并发查询组详情与组内规则，校验组标识与规则标识合法、规则归属及业务一致且不重复，不完整时拒绝作为基线
 * @param {GovernanceSource} source - 当前空间的数据源
 * @param {number} id - 规则组标识
 * @param {Translate} t - 国际化翻译函数，用于生成错误提示
 * @returns {Promise<GroupData>} 组信息与规则列表
 */
export async function readGroupData(source: GovernanceSource, id: number, t: Translate): Promise<GroupData> {
  const [group, rules] = await Promise.all([source.group(id), source.rules([id])]);
  if (
    group.id !== id ||
    !Number.isSafeInteger(id) ||
    id <= 0 ||
    rules.some(
      rule => rule.groupId !== id || rule.bizId !== group.bizId || !Number.isSafeInteger(rule.id) || rule.id <= 0
    ) ||
    new Set(rules.map(rule => rule.id)).size !== rules.length
  ) {
    throw new Error(t('原始规则不完整，请重新加载'));
  }
  return { group, rules };
}

/**
 * 比较两份规则组快照是否等价
 * @description 组设置整体比较，规则按 ID 比较可写内容（含不支持标记），忽略接口返回顺序和本地行键的变化
 * @param {GroupData} left - 基线快照
 * @param {GroupData} right - 待比较的快照
 * @returns {boolean} 两份快照是否等价
 */
export function sameSnapshot(left: GroupData, right: GroupData) {
  if (!isEqual(left.group, right.group) || left.rules.length !== right.rules.length) return false;
  /** 右侧规则按标识索引，用于忽略顺序比对 */
  const rows = new Map(right.rules.map(row => [row.id, row]));
  return left.rules.every(
    row =>
      rows.has(row.id) &&
      !!row.unsupported === !!rows.get(row.id).unsupported &&
      isEqual(writeRule(row), writeRule(rows.get(row.id)))
  );
}

/**
 * 将未知值安全转换为普通对象
 * @description 非对象或数组一律返回空对象，便于逐层读取异常字段
 * @param {unknown} value - 待转换的值
 * @returns {Record<string, unknown>} 可直接按字段读取的对象
 */
function fieldMap(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value) ? (value as Record<string, unknown>) : {};
}

/**
 * 提取规则组级错误文案
 * @description 区分异常对象自身的 name 属性与规则组名称字段，避免把异常类型误当作名称错误
 * @param {Record<string, unknown>} body - 按字段读取的异常对象
 * @returns 名称与优先级错误文案
 */
function groupMessages(body: Record<string, unknown>) {
  // 异常对象本身也有 name，不能把网络异常类型当成规则组名称错误。
  const name =
    messages(body.group_name) ||
    (!(body instanceof Error) &&
      (!body.message || Array.isArray(body.name)) &&
      Object.hasOwn(body, 'name') &&
      messages(body.name));
  const priority = messages(body.priority);
  return { ...(name && { name }), ...(priority && { priority }) };
}

/**
 * 递归拼装可读错误文案
 * @description 逐层展开对象各字段并过滤空值后拼接，限制递归深度防止异常结构导致无限展开
 * @param {unknown} value - 待解析的错误内容
 * @param {number} [depth] - 当前递归深度，默认 0，超过 5 层停止展开
 * @returns {string} 拼装后的错误文案
 */
function messages(value: unknown, depth = 0): string {
  if (typeof value === 'string') return value;
  if (!value || typeof value !== 'object' || depth > 5) return '';
  return Object.values(value)
    .map(item => messages(item, depth + 1))
    .filter(Boolean)
    .join(' · ');
}
