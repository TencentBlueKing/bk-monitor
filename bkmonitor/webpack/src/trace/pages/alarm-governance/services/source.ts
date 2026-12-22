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

import type {
  ApiFailure,
  Catalog,
  DraftErrors,
  GovernanceSource,
  GroupData,
  Rule,
  RuleErrors,
  Translate,
} from '../typings';

/** 无法关联到组名、优先级或单条规则的表单级校验字段 */
const formErrorKeys = [
  'settings',
  'dispatch_config',
  'conditions',
  'actions',
  'user_groups',
  'additional_tags',
  'non_field_errors',
] as const;

/** 错误详情用这些值表示弹框样式，正文取 detail 或 message。 */
const popupMessageThemes = new Set(['error', 'primary', 'warning', 'danger']);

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
 * @description 将可读错误详情放在摘要首位，再拼接表单级和组级反馈。提供草稿和翻译函数时按提交下标标注行级错误。
 * @param {unknown} error - 捕获到的异常对象或字符串
 * @param {string} fallback - 无法解析时使用的兜底文案
 * @param {GroupData} [draft] - 可选草稿快照，用于定位规则级错误
 * @param {Translate} [t] - 可选国际化翻译函数
 * @returns {string} 可读的错误文案
 */
export function errorText(error: unknown, fallback: string, draft?: GroupData, t?: Translate) {
  const { body, detail, message } = readApiFailure(error);
  if (detail) return detail;
  // 服务端下标属于实际提交数组，不能按筛选、排序后的表格下标定位。
  const rows =
    draft && t && Array.isArray(body.rules)
      ? body.rules.map((issue, i) => {
          const reason = messages(issue);
          const row = draft.rules[i];
          if (!reason) return '';
          return t('第 {index} 行，{error}', { index: i + 1, error: (row?.id ? `#${row.id} · ` : '') + reason });
        })
      : [messages(body.rules)];
  return joinMessages([formMessages(body), ...Object.values(groupMessages(body)), ...rows], ' / ') || message || fallback;
}

/**
 * 判断写入请求是否被明确拒绝
 * @description 非 2xx 响应按 HTTP 状态判断。HTTP 200 包装的失败需有后端参数校验标记或结构化字段错误。
 * @param {unknown} error - 建组或整组保存请求抛出的异常
 * @returns {boolean} 有明确拒绝证据时为 true，网络异常、超时和无明确类型的错误仍需回读核验
 */
export function isWriteRejected(error: unknown) {
  const failure = error as ApiFailure;
  const status = failure?.status;
  if (status != null && status !== 200) return [400, 401, 403, 404, 405, 409, 422].includes(status);
  if (hasNonValidationCode(failure)) return false;
  const { body, validationError } = readApiFailure(error);
  return !!(
    validationError ||
    hasValidationStatus(failure) ||
    formMessages(body) ||
    Object.keys(groupMessages(body)).length ||
    (Array.isArray(body.rules) && messages(body.rules))
  );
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
  const failure = error as ApiFailure;
  if (failure?.status != null && ![200, 400, 422].includes(failure.status)) return;
  if (hasNonValidationCode(failure)) return;
  const { body, detail, message, validationError } = readApiFailure(error);
  const confirmedValidation = validationError || hasValidationStatus(failure);
  /** 汇总后的字段级错误集合 */
  const form = formMessages(body);
  const result: DraftErrors = { group: groupMessages(body), rows: new Map(), ...(form && { form }) };
  const rules = body.rules;
  const unmatched: string[] = [];
  if (Array.isArray(rules))
    rules.forEach((item, index) => {
      const row = draft.rules[index];
      if (!item) return;
      if (!row) {
        unmatched.push(messages(item));
        return;
      }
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
      else unmatched.push(messages(item));
    });
  const hasFieldErrors = result.rows.size > 0 || Object.keys(result.group).length > 0;
  const formFeedback = form || hasFieldErrors || confirmedValidation ? joinMessages([form, ...unmatched], ' · ') : '';
  if (formFeedback) result.form = formFeedback;
  if (result.form || hasFieldErrors) return result;
  if (confirmedValidation && (detail || message)) {
    return { ...result, form: detail || message };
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
 * 汇总显示在表单顶部的校验反馈
 * @param {Record<string, unknown>} body - 归一化后的校验字段
 * @returns {string} 全表或跨字段的错误提示
 */
function formMessages(body: Record<string, unknown>) {
  return joinMessages(
    formErrorKeys.map(key => messages(body[key])),
    ' · '
  );
}

/**
 * 提取规则组级错误文案
 * @description 建组使用 name，整组保存使用 group_name。统一回填到组名称和优先级控件。
 * @param {Record<string, unknown>} body - 归一化后的校验字段
 * @returns 名称与优先级错误文案
 */
function groupMessages(body: Record<string, unknown>) {
  const name = messages(body.group_name) || messages(body.name);
  const priority = messages(body.priority);
  return { ...(name && { name }), ...(priority && { priority }) };
}

/** 权限、冲突、超时和网关错误不能作为可修正的字段错误。 */
function hasNonValidationCode(failure: ApiFailure) {
  return [failure?.code, failure?.data?.code].some(
    code => code != null && ([401, 403, 404, 405, 408, 409, 429].includes(code) || (code >= 500 && code < 600))
  );
}

function hasValidationStatus(failure: ApiFailure) {
  return (
    failure?.status === 400 ||
    failure?.status === 422 ||
    [failure, failure?.data].some(layer => layer?.result === false && (layer.code === 400 || layer.code === 422))
  );
}

/**
 * 去重并拼接展示文案，处理错误详情与字段反馈重复的情况
 * @param {(string | undefined)[]} parts - 按展示顺序排列的可选文案
 * @param {string} separator - 多条文案之间的分隔符
 * @returns {string} 合并后的文案
 */
function joinMessages(parts: (string | undefined)[], separator: string) {
  return [...new Set(parts.filter(Boolean))].join(separator);
}

/**
 * 递归拼装可读错误文案
 * @description 逐层展开对象各字段并过滤空值和空值占位文本后拼接，限制递归深度防止异常结构导致无限展开
 * @param {unknown} value - 待解析的错误内容
 * @param {number} [depth] - 当前递归深度，默认 0，超过 5 层停止展开
 * @returns {string} 拼装后的错误文案
 */
function messages(value: unknown, depth = 0): string {
  if (typeof value === 'string') return /^(none|null|undefined)?$/i.test(value.trim()) ? '' : value;
  if (!value || typeof value !== 'object' || depth > 5) return '';
  return Object.values(value)
    .map(item => messages(item, depth + 1))
    .filter(Boolean)
    .join(' · ');
}

/**
 * 归一化请求层抛出的失败响应
 * @description 兼容直接抛出的业务响应和 Axios 的非 2xx 响应，从响应主体及对象类型的 message 中提取校验字段。
 * 保留后端异常类型，区分被格式化为文本的校验失败和无法判断的写入结果。
 * @param {unknown} error - 请求层抛出的异常对象或错误文案
 * @returns 校验字段、可读摘要、回退文案及后端校验标记
 */
function readApiFailure(error: unknown) {
  const failure = error as ApiFailure;
  const layers = [failure?.data?.data, failure?.data, failure];
  // 原生 Error 的 name 是异常名称。业务包装中带 message 的字符串 name 也可能是错误类别。
  const forms = layers.flatMap(layer => [layer instanceof Error ? {} : fieldMap(layer), fieldMap(layer?.message)]);
  const body = Object.fromEntries(
    ['name', 'group_name', 'priority', 'rules', ...formErrorKeys].map(key => [
      key,
      forms.find(part => messages(part[key]) && (key !== 'name' || !part.message || Array.isArray(part.name)))?.[key],
    ])
  );
  const details = layers.map(layer => layer?.error_details);
  const detail = details
    .map(info => {
      if (typeof info === 'string') return info;
      const popup = messages(info?.popup_message);
      return (popupMessageThemes.has(popup) ? '' : popup) || messages(info?.detail) || messages(info?.overview);
    })
    .find(Boolean);
  const message =
    layers.map(layer => messages(layer?.message)).find(Boolean) || (typeof error === 'string' ? error : '');
  // Resource.validate_request_data 在执行写入前将参数错误包装成 CustomException。
  // 3300002 也用于其他自定义异常，必须同时核对异常类型和框架生成的参数校验标记。
  const validationError = details.some(
    info =>
      typeof info !== 'string' &&
      (info?.type === 'ValidationError' ||
        (info?.type === 'CustomException' &&
          info.code === 3300002 &&
          /Resource\[[^\]]+\] 请求参数格式错误[：:]/.test(messages(info.overview) || message)))
  );
  return { body, detail, message, validationError };
}
