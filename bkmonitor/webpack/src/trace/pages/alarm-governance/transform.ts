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
import { cloneDeep } from 'lodash';

import type {
  Analysis,
  AnalysisDTO,
  ConditionDTO,
  DebugAlertDTO,
  DebugGroupDTO,
  DraftDTO,
  GroupData,
  GroupDTO,
  HistoryAlertDTO,
  HistoryGroup,
  HistoryGroupDTO,
  HistorySample,
  HistorySampleState,
  MatchGroup,
  Rule,
  RuleDTO,
  RuleGroup,
  RuleTag,
  Sample,
  SavedRuleDTO,
} from './typings';

/** 新增草稿行的自增序号，用于生成稳定行标识 */
let nextRow = 0;
/**
 * 生成新增草稿行的稳定标识
 * @description 序号只在模块生命周期内递增，不依赖后端 ID
 * @returns {string} 新建行的唯一标识
 */
export const newKey = () => `new-${++nextRow}`;
/**
 * 创建空的 AI 分析配置
 * @description 两类通知群均为空数组，仍需通过双群校验
 * @returns {Analysis} 空的 AI 分析配置
 */
export const emptyAnalysis = (): Analysis => ({ alertChatIds: [], incidentChatIds: [] });

export const tagText = ({ key, value }: RuleTag) => `${key}:${value}`;

/**
 * 复制一条草稿规则
 * @description 清除原 ID 与省略标记，并为新行生成独立标识；历史 AI 配置改为可编辑的空配置
 * @param {Rule} source - 待复制的规则
 * @returns {Rule} 复制后的新规则
 */
export function cloneRule(source: Rule): Rule {
  const rule = cloneDeep(source);
  // 只有原 ID 可以沿用历史配置。复制产生新规则，历史 AI 配置需在新行补齐两类通知群。
  delete rule.id;
  delete rule.omitDispatchConfig;
  if (rule.noise) delete rule.noise.previous;
  rule.key = newKey();
  if (rule.ai?.legacy) rule.ai = emptyAnalysis();
  return rule;
}

/**
 * 创建一条默认草稿规则
 * @description 初始为启用状态，处理方式与匹配条件均留空
 * @param {number} [groupId] - 所属规则组 ID
 * @returns {Rule} 默认规则
 */
export function newRule(groupId?: number): Rule {
  return {
    key: newKey(),
    groupId,
    enabled: true,
    conditions: [],
    dispatch: false,
    teams: [],
    severity: 0,
    tags: [],
  };
}

/** 复用仍在输入框中的存量标签，新增项只拆分第一个分隔符。 */
export function parseTags(values: string[], original: RuleTag[] = []): RuleTag[] {
  const remaining = [...original];
  return values.map(text => {
    const existing = remaining.findIndex(tag => tagText(tag) === text);
    if (existing !== -1) return remaining.splice(existing, 1)[0];
    const separator = text.search(/[:=]/);
    if (separator === -1) return { key: text.trim(), value: '' };
    return { key: text.slice(0, separator).trim(), value: text.slice(separator + 1).trim() };
  });
}

/**
 * 将规则组接口数据转换为前端结构
 * @description settings 缺省时归一为空对象并独立克隆；edit_allowed 严格为 true 才可编辑
 * @param {GroupDTO} raw - 规则组接口数据
 * @returns {RuleGroup} 前端规则组
 */
export function readGroup(raw: GroupDTO): RuleGroup {
  return {
    id: raw.id,
    bizId: raw.bk_biz_id,
    name: raw.name,
    priority: raw.priority,
    settings: cloneDeep(raw.settings ?? {}),
    editable: raw.edit_allowed === true,
    version: raw.dispatch_config_version,
  };
}

/**
 * 将规则接口数据转换为草稿行
 * @description 拆解动作、条件、标签与扩展配置并推断分派标记；多动作结构或新版 AI 配置夹带 user_groups 时标为不支持
 * @param {Partial<SavedRuleDTO>} raw - 规则接口数据，允许字段缺失
 * @param {number} [groupId] - 所属规则组 ID，默认取原数据中的组 ID
 * @returns {Rule} 草稿规则
 */
export function readRule(raw: Partial<SavedRuleDTO>, groupId = raw.assign_group_id): Rule {
  const actions = raw.actions || [];
  const notice = actions.find(action => action.action_type === 'notice');
  const process = actions.find(action => action.action_type === 'itsm');
  const upgrade = notice?.upgrade_config;
  const config = raw.dispatch_config;
  const tags = raw.additional_tags ?? [];
  const ai = readAnalysis(config?.ai_analysis);
  const noise = config?.noise
    ? { scopes: config.noise_scopes?.slice() ?? (['dispatch', 'ai'] as const), remark: config.noise_remark ?? '' }
    : undefined;
  return {
    id: raw.id,
    key: raw.id == null ? newKey() : `rule-${groupId}-${raw.id}`,
    groupId,
    bizId: raw.bk_biz_id,
    enabled: raw.is_enabled ?? false,
    conditions: readConditions(raw.conditions ?? []),
    // 接口没有独立的分派开关。无 AI、无降噪的旧规则仍归入分派，包括只调整等级或标签的规则。
    dispatch: !noise && (!ai || !!raw.user_groups?.length || actions.some(a => a.is_enabled !== false)),
    teams: [...(raw.user_groups || [])],
    ...(raw.user_type && { userType: raw.user_type }),
    notice: notice && {
      enabled: notice.is_enabled !== false,
      upgrade: upgrade && {
        enabled: upgrade.is_enabled === true,
        teams: [...(upgrade.user_groups ?? [])],
        interval: upgrade.upgrade_interval ?? 0,
      },
    },
    process: process?.action_id ? { id: process.action_id, enabled: process.is_enabled !== false } : undefined,
    severity: raw.alert_severity ?? 0,
    tags: tags.map(({ key, value, display_key, display_value }) => ({
      key,
      value,
      ...(display_key && { displayKey: display_key }),
      ...(display_value && { displayValue: display_value }),
    })),
    ai,
    omitDispatchConfig: raw.id != null && config === undefined,
    noise: noise && { scopes: [...noise.scopes], remark: noise.remark },
    // 避免暂未支持的多动作结构在整组保存时被静默截断。
    unsupported:
      actions.length !== Number(!!notice) + Number(!!process) || !!(config?.ai_analysis?.user_groups && !ai?.legacy),
  };
}

/**
 * 将接口 AI 分析配置解析为前端结构
 * @description 按字段是否存在识别历史结构，新版空数组仍按双群校验处理，不视为历史配置
 * @param {AnalysisDTO | null} [raw] - 接口中的 AI 分析配置
 * @returns {Analysis | undefined} 前端配置，无配置时返回 undefined
 */
function readAnalysis(raw?: AnalysisDTO | null): Analysis | undefined {
  if (!raw) return undefined;
  // 按字段是否存在识别历史结构。新版空数组仍要走双群校验，不能回退为历史配置。
  if (!('alert_chat_ids' in raw) && !('incident_chat_ids' in raw)) {
    return { ...emptyAnalysis(), legacy: cloneDeep(raw) };
  }
  return { alertChatIds: [...(raw.alert_chat_ids || [])], incidentChatIds: [...(raw.incident_chat_ids || [])] };
}

/**
 * 将接口条件转换为规则展示与编辑共用的结构
 * @description 保留条件顺序和连接关系，统一将条件值转为字符串。
 * @param {ConditionDTO[]} conditions - 规则配置或历史快照中的条件
 * @returns {Rule['conditions']} 转换后的规则条件
 */
function readConditions(conditions: ConditionDTO[]): Rule['conditions'] {
  return conditions.map(item => ({
    field: item.field,
    method: item.method ?? 'eq',
    values: item.value.map(String),
    join: item.condition ?? '',
  }));
}

/**
 * 规整通知群 ID 列表
 * @description 去除首尾空白并按首次出现顺序去重
 * @param {string[]} values - 待规整的 ID 列表
 * @returns {string[]} 规整后的 ID 列表
 */
export const normalizeIds = (values: string[]) => [
  ...new Set(values.map(id => (typeof id === 'string' ? id.trim() : id))),
];

/**
 * 将历史规则组转换为侧栏模型
 * @description 按响应顺序保留组与规则版本，同一规则 ID 可对应多份快照。快照缺失时保留规则 ID 和样本。
 * @param {HistoryGroupDTO[]} groups - 接口返回的历史规则组
 * @returns {HistoryGroup[]} 按历史版本归集的前端数据
 */
export function readHistoryGroups(groups: HistoryGroupDTO[]): HistoryGroup[] {
  return groups.map(group => ({
    id: group.group_id,
    name: group.group_name || String(group.group_id),
    priority: group.priority,
    matches: group.rules.map(({ alerts, suppressed_alerts, unknown_alerts, history_missing, ...snapshot }) => ({
      id: snapshot.id,
      conditions: !history_missing && snapshot.conditions ? readConditions(snapshot.conditions) : undefined,
      snapshot: history_missing ? undefined : snapshot,
      samples: [
        ...alerts.map(sample => readHistorySample(sample, 'effective')),
        ...suppressed_alerts.map(sample => readHistorySample(sample, 'suppressed')),
        ...unknown_alerts.map(sample => readHistorySample(sample, 'unknown')),
      ],
    })),
  }));
}

/**
 * 将调试预览规则组转换为前端命中明细
 * @description 仅草稿所属组复用草稿规则：既有行按 ID 关联、新增行按草稿顺序关联；样本按生效与被压制分别读取
 * @param {DebugGroupDTO[]} raw - 调试预览的规则组列表
 * @param {GroupData} [draft] - 当前草稿，提供时其所属组优先复用草稿规则对象
 * @returns {MatchGroup[]} 前端规则组命中明细
 */
export function readMatches(raw: DebugGroupDTO[], draft?: GroupData): MatchGroup[] {
  // 既有行按 ID 关联；停用行可能没有命中明细，不能按返回顺序对应。新增行按新增草稿自身的顺序关联。
  /** 已有规则按 ID 建立的关联表 */
  const originals = new Map(draft?.rules.filter(rule => rule.id != null).map(rule => [rule.id, rule]));
  /** 尚无 ID 的新增草稿行，按出现顺序关联 */
  const pending = draft?.rules.filter(rule => rule.id == null) ?? [];
  /** 新增行的关联游标 */
  let next = 0;
  return raw.map(group => ({
    id: group.group_id,
    name: group.group_name,
    priority: group.priority,
    count: group.alerts_count,
    matches: group.rules.map(item => {
      const source =
        draft && (draft.group.id ?? null) === group.group_id
          ? item.id == null
            ? pending[next++]
            : originals.get(item.id)
          : undefined;
      return {
        rule: source || readRule(item, group.group_id),
        changed: !!item.is_changed,
        samples: [
          ...item.alerts.map(sample => readSample(sample, false)),
          ...(item.suppressed_alerts || []).map(sample => readSample(sample, true)),
        ],
      };
    }),
  }));
}

/**
 * 将调试预览告警转换为前端样本
 * @description 等级优先取调整后的值。缺失的动作和压制信息使用空数组或空对象。
 * @param {DebugAlertDTO} raw - 调试预览告警数据
 * @param {boolean} inactive - 是否被本规则完全压制
 * @returns {Sample} 前端告警样本
 */
export function readSample(raw: DebugAlertDTO, inactive: boolean): Sample {
  return {
    id: String(raw.id),
    name: raw.alert_name,
    content: raw.content ?? '',
    severity: raw.severity ?? raw.origin_severity,
    actions: raw.action_types ?? [],
    suppressed: raw.suppressed_actions ?? {},
    noiseScopes: raw.noise_scopes ?? [],
    blockedScopes: raw.suppressed_noise_scopes ?? {},
    inactive,
    time: raw.time,
  };
}

/**
 * 构造调试预览与整组保存的请求主体
 * @description 仅写入白名单内的组与规则配置，样本与本地行键不参与写入；组名去除首尾空白，新建组省略组 ID
 * @param {GroupData} data - 待写入的组与其规则列表
 * @returns {DraftDTO} 调试预览或整组保存的请求主体
 */
export function writeDraft({ group, rules }: GroupData): DraftDTO {
  return {
    bk_biz_id: group.bizId,
    ...(group.id == null ? {} : { assign_group_id: group.id }),
    priority: group.priority,
    group_name: group.name.trim(),
    settings: cloneDeep(group.settings),
    rules: rules.map(writeRule),
  };
}

/**
 * 将草稿规则转换为整组写入的规则结构
 * @description 仅写入白名单字段；停用动作也保留参数；标签直接使用原键值并保留可选的展示名称；
 *              已有 ID 且 omitDispatchConfig 为 true、未新增 AI 或降噪时省略 dispatch_config
 * @param {Rule} rule - 待转换的草稿规则
 * @returns {RuleDTO} 写入用的规则结构
 */
export function writeRule(rule: Rule): RuleDTO {
  const { notice, process, ai, noise } = rule;
  const upgrade = notice?.upgrade;
  /** 写入动作列表的累加器，按通知、流程顺序填充 */
  const actions: RuleDTO['actions'] = [];
  // 动作停用时保留参数。若只写启用的动作，整组保存会丢失原有的升级顺序和 ITSM 流程。
  if (notice) {
    actions.push({
      action_type: 'notice',
      is_enabled: notice.enabled,
      ...(upgrade
        ? {
            upgrade_config: {
              is_enabled: upgrade.enabled,
              user_groups: [...upgrade.teams],
              upgrade_interval: upgrade.interval,
            },
          }
        : {}),
    });
  }
  if (process?.id) actions.push({ action_type: 'itsm', is_enabled: process.enabled, action_id: process.id });
  return {
    ...(rule.id == null ? {} : { id: rule.id }),
    is_enabled: rule.enabled,
    user_groups: [...rule.teams],
    conditions: rule.conditions.map(c => ({
      field: c.field,
      method: c.method,
      value: c.values.map(String),
      condition: c.join,
    })),
    actions,
    additional_tags: rule.tags.map(({ key, value, displayKey, displayValue }) => ({
      key,
      value,
      ...(displayKey && { display_key: displayKey }),
      ...(displayValue && { display_value: displayValue }),
    })),
    alert_severity: rule.severity,
    ...(!rule.omitDispatchConfig || rule.id == null || ai || noise
      ? {
          dispatch_config: {
            ai_analysis: ai
              ? (ai.legacy ?? {
                  alert_chat_ids: normalizeIds(ai.alertChatIds),
                  incident_chat_ids: normalizeIds(ai.incidentChatIds),
                })
              : null,
            noise: !!noise,
            ...(noise && { noise_scopes: [...noise.scopes], noise_remark: noise.remark.trim() }),
          },
        }
      : {}),
  };
}

/**
 * 将建档时的历史样本转换为前端结构
 * @description 可选的告警数据类型供列表选择图标。
 * @param {HistoryAlertDTO} raw - 接口返回的告警样本
 * @param {HistorySampleState} state - 根据样本所在数组确定的历史状态
 * @returns {HistorySample} 用于列表展示和页签归类的样本
 */
function readHistorySample(raw: HistoryAlertDTO, state: HistorySampleState): HistorySample {
  return {
    id: raw.id,
    name: raw.alert_name,
    content: raw.content,
    dataType: raw.data_type ?? undefined,
    time: raw.time,
    severity: raw.severity,
    state,
    attributesSelected: raw.attributes_selected,
    actions: raw.action_types,
    suppressed: raw.suppressed_actions,
    noiseScopes: raw.noise_scopes,
    blockedScopes: raw.suppressed_noise_scopes,
  };
}
