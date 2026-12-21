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
/**
 * 规则动作的接口数据结构
 */
export interface ActionDTO {
  /** 动作 ID，仅已有动作携带 */
  action_id?: number;
  /** 动作类型：itsm 为流程，notice 为通知 */
  action_type: 'itsm' | 'notice';
  /** 是否启用该动作 */
  is_enabled?: boolean;
  /** 通知升级配置，仅在通知动作下可选 */
  upgrade_config?: {
    /** 是否启用升级 */
    is_enabled: boolean;
    /** 升级间隔 */
    upgrade_interval: number;
    /** 升级通知的告警组 ID 列表 */
    user_groups: number[];
  };
}
/**
 * 调试预览中告警命中的动作类型
 * @description notice 与 itsm 归入分派，ai_analysis 与 noise 分别对应 AI 分析和标记为噪声
 */
export type ActionType = 'ai_analysis' | 'itsm' | 'noise' | 'notice';
/**
 * AI 分析配置的接口数据结构
 * @description 新版以两类通知群 ID 列表表达，历史结构可能只含告警组字段
 */
export interface AnalysisDTO {
  /** 告警分析通知群 ID 列表 */
  alert_chat_ids?: string[];
  /** 故障分析通知群 ID 列表 */
  incident_chat_ids?: string[];
  /** 告警组 ID 列表，仅历史结构携带 */
  user_groups?: number[];
}

/**
 * 匹配条件的接口数据结构
 * @description 条件顺序与连接符共同决定匹配范围，值统一为字符串数组
 */
export interface ConditionDTO {
  /** 与前一条件的连接关系，首项可为空 */
  condition?: '' | 'and' | 'or';
  /** 匹配字段名 */
  field: string;
  /** 匹配操作符 */
  method?: Method;
  /** 匹配值列表 */
  value: string[];
}

/**
 * 调试预览中的告警样本
 * @description 携带命中动作、压制原因和分派结果，供结果列表与摘要统计使用
 */
export interface DebugAlertDTO {
  /** 告警生效的动作类型列表；仅调整等级或标签时可为空 */
  action_types: ActionType[];
  /** 告警名称 */
  alert_name: string;
  /** 样本的策略通知来源，不代表本次模拟选中的通知对象 */
  assign_mode?: string[];
  /** 告警内容，可省略 */
  content?: string;
  /** 告警 ID */
  id: string;
  /** 样本指标，部分数据仅提供指标 ID */
  metrics?: { id: string; name?: string }[];
  /** 降噪方向列表 */
  noise_scopes?: NoiseScope[];
  /** 原始等级，用于等级未调整时回退 */
  origin_severity?: number;
  /** 调整后的等级 */
  severity?: number;
  /** 按动作类型记录的压制原因 */
  suppressed_actions?: Partial<Record<ActionType, string>>;
  /** 按降噪方向记录的压制原因 */
  suppressed_noise_scopes?: Partial<Record<NoiseScope, string>>;
  /** 同一告警的最终裁决。告警详情上的负责人和流程属于 matched_rule_info，不在这里。 */
  dispatch_result?: {
    /** AI 分析配置，未配置时为 null */
    ai_analysis?: AnalysisDTO | null;
    /** 旧版全局阻断标志，只有无有效方向时才使用 */
    noise?: boolean;
    /** 降噪方向列表 */
    noise_scopes?: NoiseScope[];
  };
}

/**
 * 调试预览中的规则组
 * @description 命中明细以规则为单位，规则字段为保存结构的局部投影
 */
export interface DebugGroupDTO {
  /** 组内各规则生效次数之和，同一告警可重复计入 */
  alerts_count: number;
  /** 规则组 ID，尚无 ID 的组为 null */
  group_id: null | number;
  /** 规则组名称 */
  group_name: string;
  /** 规则组优先级 */
  priority: number;
  /** 规则命中明细列表 */
  rules: ({
    /** 生效的告警样本 */
    alerts: DebugAlertDTO[];
    /** 该规则相对原配置是否发生变更 */
    is_changed?: boolean;
    /** 被压制的告警样本 */
    suppressed_alerts?: DebugAlertDTO[];
  } & Partial<RuleDTO>)[];
}

/**
 * 规则的扩展分派配置
 * @description 同一结构承载 AI 分析与降噪设置；省略保留原配置，显式传空对象关闭扩展配置
 */
export interface DispatchDTO {
  /** AI 分析配置，未配置时为 null */
  ai_analysis?: AnalysisDTO | null;
  /** 是否标记为噪声 */
  noise?: boolean;
  /** 降噪备注 */
  noise_remark?: string;
  /** 降噪方向列表 */
  noise_scopes?: NoiseScope[];
}

/**
 * A5-v2 预览与 A6-v2 保存共用的请求主体
 * @description 仅携带白名单内的组与规则配置，不写入样本或本地行键；采样参数只在调用调试接口时追加
 */
export interface DraftDTO {
  /** 目标规则组 ID，新建组时省略 */
  assign_group_id?: number;
  /** 业务 ID */
  bk_biz_id: number;
  /** 规则组名称 */
  group_name: string;
  /** 规则组优先级 */
  priority: number;
  /** 整组提交写入的规则列表 */
  rules: RuleDTO[];
  /** 组设置 */
  settings: Record<string, unknown>;
}

/**
 * 规则组的接口数据结构
 * @description 用于列表展示以及编辑权限、配置版本判断
 */
export interface GroupDTO {
  /** 业务 ID */
  bk_biz_id: number;
  /** 配置版本，表示读写能力；不能用于判断配置是否被他人修改 */
  dispatch_config_version?: number;
  /** 是否允许编辑 */
  edit_allowed: boolean;
  /** 规则组 ID */
  id: number;
  /** 规则组名称 */
  name: string;
  /** 规则组优先级 */
  priority: number;
  /** 组设置，可省略 */
  settings?: Record<string, unknown>;
  /** 来源标识，可为空 */
  source?: null | string;
  /** 更新时间，可为空 */
  update_time?: null | string;
  /** 最近修改人，只读 */
  update_user?: null | string;
}

/**
 * 匹配操作符
 * @description 由后端约定，前端以受支持操作符白名单校验
 */
export type Method = 'eq' | 'exclude' | 'include' | 'issuperset' | 'neq' | 'nreg' | 'reg';

/**
 * 降噪方向
 * @description 限定噪声标记生效的方向：dispatch 为分派方向，ai 为 AI 分析方向
 */
export type NoiseScope = 'ai' | 'dispatch';

/**
 * 整组写入的规则结构
 * @description 动作、条件与标签均为完整替换，扩展配置的省略与显式空值含义不同
 */
export interface RuleDTO {
  /** 动作列表，停用动作也需保留参数 */
  actions: ActionDTO[];
  /** 追加标签列表，每项含键值及可选的展示名称 */
  additional_tags: { display_key?: string; display_value?: string; key: string; value: string }[];
  /** 等级调整值，0 表示不调整 */
  alert_severity: number;
  /** 匹配条件列表 */
  conditions: ConditionDTO[];
  /** 同组原规则省略此字段会保留原配置，显式传空对象会关闭扩展配置。 */
  dispatch_config?: DispatchDTO;
  /** 规则 ID，新增规则省略 */
  id?: number;
  /** 是否启用该规则 */
  is_enabled: boolean;
  /** 首次通知的告警组 ID 列表 */
  user_groups: number[];
}

/**
 * 已保存规则的回读结构
 * @description 在写入结构基础上补齐归属信息，并强制规则 ID 存在
 */
export interface SavedRuleDTO extends RuleDTO {
  /** 所属规则组 ID */
  assign_group_id: number;
  /** 业务 ID */
  bk_biz_id: number;
  /** 规则 ID */
  id: number;
  /** 回读的负责人或关注人角色，整组编辑不写此字段 */
  user_type?: 'follower' | 'main';
}

/**
 * 整组保存的回执，仅返回规则 ID 清单
 * @description 不含配置正文，实际落库内容需通过 A2、A8 回读；中止与成功写入的规则分别列出
 */
export interface SaveResultDTO {
  /** 被中止的规则 ID 列表 */
  aborted_rules: number[];
  /** 目标规则组 ID */
  assign_group_id: number;
  /** 业务 ID */
  bk_biz_id: number;
  /** 成功写入的规则 ID 列表 */
  rules: number[];
}
