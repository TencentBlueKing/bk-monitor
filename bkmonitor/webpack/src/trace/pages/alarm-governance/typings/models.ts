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
import type { ActionType, AnalysisDTO, DebugAlertDTO, Method, NoiseScope, SavedRuleDTO } from './api';

/**
 * AI 分析配置的前端结构
 * @description 新版以两类通知群 ID 表达；legacy 原样保留无法解析的旧配置用于往返提交
 */
export interface Analysis {
  /** 告警分析通知群 ID 列表 */
  alertChatIds: string[];
  /** 故障分析通知群 ID 列表 */
  incidentChatIds: string[];
  /** 无法解析的历史配置原样保留并往返提交；空对象与空告警组含义不同，不能归一 */
  legacy?: AnalysisDTO;
}
/**
 * 批量编辑可作用的字段
 * @description 用于限定批改范围以及对应的校验分支
 */
export type BatchKey = 'ai' | 'conditions' | 'enabled' | 'process' | 'severity' | 'tags' | 'teams' | 'upgrade';
/**
 * 候选项的通用结构
 * @description 供流程、告警组等下拉候选复用
 */
export interface Candidate {
  /** 是否禁用该候选项 */
  disabled?: boolean;
  /** 候选项 ID */
  id: number;
  /** 候选项展示名称 */
  name: string;
}

/**
 * 规则组与规则的目录快照
 */
export interface Catalog {
  /** 规则组列表 */
  groups: RuleGroup[];
  /** 规则列表 */
  rules: Rule[];
}

/**
 * 整组替换所需的三份数据
 * @description base 为打开前基线，用于校验归属、删除清单与规则差异；draft 包含未改动和停用的规则，
 *              deleted 只记录明确删除的原规则 ID
 */
export interface ChangeSet {
  /** 打开前的基线组和规则 */
  base: GroupData;
  /** 明确删除的原规则 ID 列表 */
  deleted: number[];
  /** 当前草稿组和规则 */
  draft: GroupData;
}

/**
 * 匹配条件的前端结构
 * @description 条件顺序与连接符共同决定匹配范围，值统一为字符串数组
 */
export interface Condition {
  /** 匹配字段名 */
  field: string;
  /** 与前一条件的连接关系。首项可为空，字段内部多个值的组合方式由操作符决定。 */
  join: '' | 'and' | 'or';
  /** 匹配操作符 */
  method: Method;
  /** 匹配值列表 */
  values: string[];
}

/**
 * 规则组及其规则的完整数据
 * @description 作为基线、草稿和整组替换数据的统一载体
 */
export interface GroupData {
  /** 规则组本身 */
  group: RuleGroup;
  /** 组内规则列表 */
  rules: Rule[];
}

/**
 * 展示名称所需的候选项集合
 * @description 用于把流程 ID、告警组 ID 映射为可搜索的展示名称
 */
export interface Lookups {
  /** 流程候选项 */
  processes: Candidate[];
  /** 告警组候选项 */
  teams: Candidate[];
}

/**
 * 调试预览中的规则组前端结构
 * @description 保留组级统计信息与按规则聚合的命中明细
 */
export interface MatchGroup {
  /** 组内各规则的生效次数之和，同一告警可被多条规则重复计入。 */
  count: number;
  /** 规则组 ID，尚无 ID 的组为 null */
  id: null | number;
  /** 规则命中明细列表 */
  matches: MatchRule[];
  /** 规则组名称 */
  name: string;
  /** 规则组优先级 */
  priority: number;
}

/**
 * 单条规则的命中明细
 * @description 关联草稿规则对象与其生效、被压制的告警样本
 */
export interface MatchRule {
  /** 相对原配置是否发生变更 */
  changed: boolean;
  /** 关联的草稿规则 */
  rule: Rule;
  /** 生效与被压制的告警样本列表 */
  samples: Sample[];
}

/**
 * 处理方式
 * @description 区分结果视图的告警分派、AI 分析与标记为噪声
 */
export type Mode = 'ai' | 'dispatch' | 'noise';

/**
 * 结果抽屉的请求参数
 * @description 全局调试可携带编辑中的草稿；展开保存摘要时由 initial 与 range 共同还原用户确认前看到的那次预览；
 * 结果抽屉据此区分历史查询、草稿调试与已保存预览三类入口
 */
export interface ResultRequest {
  /** 可选草稿快照，用于按当前编辑内容调试 */
  draft?: GroupData;
  /** 需要聚焦展开的规则组标识，可空 */
  focus?: number;
  /** 是否为历史命中查询 */
  history?: boolean;
  /** 已有的命中样本，避免重新请求 */
  initial?: MatchGroup[];
  /** 预览实际使用的时间窗口（秒级），展开摘要时用于还原时间范围 */
  range?: TimeWindow;
}

/**
 * 草稿规则的前端结构
 * @description 以 key 作为稳定行标识，处理方式和关联配置分散在可选字段中
 */
export interface Rule {
  /** AI 分析配置 */
  ai?: Analysis;
  /** 业务 ID，草稿行可省略 */
  bizId?: number;
  /** 匹配条件列表 */
  conditions: Condition[];
  /** 是否启用告警分派 */
  dispatch: boolean;
  /** 是否启用该规则 */
  enabled: boolean;
  /** 所属规则组 ID */
  groupId?: number;
  /** 后端规则 ID，新增行不携带 */
  id?: number;
  /** 草稿行的稳定标识，用于勾选、撤销和定位校验错误。后端通过 id 识别已有规则。 */
  key: string;
  /** 通知配置，可选带升级配置 */
  notice?: { enabled: boolean; upgrade?: Upgrade };
  /** A2 回读未返回扩展配置时置 true；同 ID 编辑未新增 AI 或降噪时继续省略 dispatch_config */
  omitDispatchConfig?: boolean;
  /** 流程配置 */
  process?: { enabled: boolean; id: number };
  /** 等级调整值，0 表示不调整 */
  severity: number;
  /** 追加标签，保留原始键值及可选展示名称 */
  tags: RuleTag[];
  /** 首次通知的告警组 ID 列表 */
  teams: number[];
  /** 接口回读的通知角色，仅用于展示，不参与规则写入。 */
  readonly userType?: SavedRuleDTO['user_type'];
  /** 是否含有暂不支持的多动作结构 */
  unsupported?: boolean;
  /** 降噪配置，含方向与备注 */
  noise?: {
    /** 只在编辑抽屉内保留，取消标噪时恢复处理方式。 */
    previous?: Pick<Rule, 'ai' | 'dispatch' | 'notice' | 'process' | 'severity' | 'tags' | 'teams'>;
    remark: string;
    scopes: NoiseScope[];
  };
}

/**
 * 规则组的前端结构
 * @description 携带编辑权限、配置版本与组设置
 */
export interface RuleGroup {
  /** 业务 ID */
  bizId: number;
  /** 是否允许编辑 */
  editable: boolean;
  /** 规则组 ID，新建组不携带 */
  id?: number;
  /** 是否为默认组 */
  isDefault?: boolean;
  /** 规则组名称 */
  name: string;
  /** 规则组优先级 */
  priority: number;
  /** 组设置，原样保存 */
  settings: Record<string, unknown>;
  /** 接口的 dispatch_config_version 表示读写能力，不能用来判断配置是否被他人修改。 */
  version?: number;
}

/** 存量标签按原始键值保存，展示名不参与序列化时的拆分。 */
export interface RuleTag {
  displayKey?: string;
  displayValue?: string;
  key: string;
  value: string;
}

/**
 * 告警样本的前端结构
 * @description 由调试预览的告警数据转换，携带动作、压制原因与分派结果
 */
export interface Sample {
  /** 告警生效的动作类型列表；仅调整等级或标签时可为空 */
  actions: ActionType[];
  /** 本次模拟所用的历史样本通知来源 */
  assignMode: string[];
  /** 按降噪方向记录的压制原因 */
  blockedScopes: DebugAlertDTO['suppressed_noise_scopes'];
  /** 告警内容，缺失时为空串 */
  content: string;
  /** 告警 ID */
  id: string;
  /** 本规则在该告警上完全被压制。部分生效的样本仍在生效列表，压制原因按动作或方向记录。 */
  inactive: boolean;
  /** 样本关联的指标 */
  metrics: NonNullable<DebugAlertDTO['metrics']>;
  /** 告警名称 */
  name: string;
  /** 降噪方向列表 */
  noiseScopes: NoiseScope[];
  /** 模拟调整前的原始等级 */
  originSeverity?: number;
  /** 整条告警的最终裁决，缺失时不能推断是否阻断 */
  result?: DebugAlertDTO['dispatch_result'];
  /** 调整后的等级，缺失时回退原始等级 */
  severity?: number;
  /** 按动作类型记录的压制原因 */
  suppressed: DebugAlertDTO['suppressed_actions'];
  /** 告警发生时间，可省略 */
  time?: number;
}

/** 匹配规则子选项归一化后的结构 */
export type TChildOption = { id: string; name: string };

/**
 * 查询时间窗口，以起止两个时间点组成的元组
 * @description 调试和历史查询使用 Unix 秒，时间选择器的绝对时间使用毫秒
 */
export type TimeWindow = [number, number];

/**
 * 文案翻译函数
 * @description 按文案键取值，可传入插值参数替换占位内容
 * @param {string} key - 文案键
 * @param {Record<string, number | string>} [values] - 可选的插值参数
 * @returns {string} 翻译后的文案
 */
export type Translate = (key: string, values?: Record<string, number | string>) => string;

/**
 * 通知升级配置的前端结构
 */
export interface Upgrade {
  /** 是否启用通知升级 */
  enabled: boolean;
  /** 升级间隔 */
  interval: number;
  /** 升级通知的告警组 ID 列表 */
  teams: number[];
}
