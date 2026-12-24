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
 * 接口异常对象的可能结构
 * @description 仅按已知字段逐层解析，不从异常文本推断结构
 */
export interface ApiFailure {
  /** 后端异常码，需结合异常类型和参数校验标记判断，不能单独表示写入被拒绝 */
  code?: number;
  /** 嵌套的异常数据 */
  data?: ApiFailure;
  /** 错误文案 */
  message?: unknown;
  /** HTTP 成功响应中的业务结果标记 */
  result?: boolean;
  /** 非 2xx 时请求层保留的 HTTP 状态码 */
  status?: number;
  /** 错误详情，接口可能返回文本，也可能保留后端异常类型和弹框样式 */
  error_details?:
    | string
    | { code?: number; detail?: unknown; overview?: unknown; popup_message?: unknown; type?: string };
}

/** 告警分派条件键接口返回的单项 */
export interface AssignConditionKey {
  /** 条件选择器中显示的字段名 */
  display_key: string;
  /** 匹配规则提交时使用的字段键 */
  key: string;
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
 * @description 携带命中动作和压制信息，供结果列表与摘要统计使用
 */
export interface DebugAlertDTO {
  /** 告警生效的动作类型列表；仅调整等级或标签时可为空 */
  action_types: ActionType[];
  /** 告警名称 */
  alert_name: string;
  /** 告警内容，可省略 */
  content?: string;
  /** 告警 ID */
  id: string;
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
  /** 告警发生时间，单位为秒，旧版本后端可能缺失 */
  time?: number;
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
 * 调试和保存共用的整组草稿
 * @description 仅携带组及规则配置。调试请求另加采样参数，保存时补齐已存在的组 ID。
 */
export interface DraftDTO {
  /** 目标规则组 ID，预览尚未创建的组时省略 */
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

/** 建档时保存的单条历史命中证据。 */
export interface HistoryAlertDTO {
  /** 本条规则实际生效的动作。仅调整属性时可为空。 */
  action_types: ActionType[];
  /** 告警名称。 */
  alert_name: string;
  /** 等级或标签调整是否入选。false 表示未入选，缺省表示无证据或不适用。 */
  attributes_selected?: boolean;
  /** 告警描述文本。 */
  content: string;
  /** 告警中心的数据类型，旧响应可能缺失。 */
  data_type?: null | string;
  /** 当前告警的建档证据是否完整。 */
  history_complete: boolean;
  /** 告警 ID，保留字符串以免丢失大整数精度。 */
  id: string;
  /** 本条规则实际拦截的降噪方向。 */
  noise_scopes: NoiseScope[];
  /** 告警文档中的级别。 */
  severity?: number;
  /** 本条规则按动作记录的压制原因，可与生效动作并存。 */
  suppressed_actions: Partial<Record<ActionType, string>>;
  /** 本条规则未能拦截的降噪方向及对应原因。 */
  suppressed_noise_scopes: Partial<Record<NoiseScope, string>>;
  /** 告警发生时间，缺省取建档时间，单位为秒。 */
  time: number;
}

/** 历史规则组。同一组 ID 的不同名称或优先级版本分别返回。 */
export interface HistoryGroupDTO {
  /** 组内各规则生效样本数之和，同一告警命中多条规则时可重复计入。 */
  alerts_count: number;
  /** 建档时的规则组 ID。 */
  group_id: number;
  /** 建档时的组名称，旧快照可能缺失。 */
  group_name: null | string;
  /** 建档时的组优先级，旧快照可能缺失。 */
  priority: null | number;
  /** 规则历史版本与各自的命中记录。 */
  rules: HistoryRuleDTO[];
}

/** 查询窗口与结果完整性，用于区分完整空窗和部分结果。 */
export interface HistoryMetaDTO {
  /** 查询结束时间，单位为秒，不包含该时间点。 */
  end_time: number;
  /** 整个查询窗口的历史结果是否完整。 */
  history_complete: boolean;
  /** 历史数据缺失、检索失败或达到上限等原因码。 */
  partial_reasons: string[];
  /** 本次返回涉及的去重告警数，包含仅有压制或未知记录的告警。 */
  returned_alert_count: number;
  /** 进入候选集的去重告警数，先于规则组筛选统计。 */
  scanned_alert_count: number;
  /** 查询开始时间，单位为秒，包含该时间点。 */
  start_time: number;
  /** 是否因候选扫描或返回数量上限而截断。 */
  truncated: boolean;
}

/** 公共请求客户端解包后的历史查询结果。 */
export interface HistoryResultDTO {
  /** 按历史配置版本归集的规则组。 */
  groups: HistoryGroupDTO[];
  /** 查询窗口、数量与完整性。 */
  meta: HistoryMetaDTO;
}

/** 单个历史规则版本及对应的三类告警样本。 */
export interface HistoryRuleDTO extends HistoryRuleSnapshot {
  /** 至少有一项动作、降噪方向或属性调整生效的样本。 */
  alerts: HistoryAlertDTO[];
  /** 建档时所属的规则组 ID。 */
  assign_group_id: number;
  /** 规则快照缺失，仍可查看规则 ID 与样本。 */
  history_missing?: boolean;
  /** 建档时的规则 ID。同一 ID 可有多个历史版本。 */
  id: number;
  /** 有证据确认整条规则未生效的样本。 */
  suppressed_alerts: HistoryAlertDTO[];
  /** 证据不足以判定规则整体是否生效的样本。 */
  unknown_alerts: HistoryAlertDTO[];
}

/** 建档时的规则展示配置。旧快照可能只包含部分字段。 */
export type HistoryRuleSnapshot = Partial<Omit<SavedRuleDTO, 'assign_group_id' | 'id'>>;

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
 * A6-v2 整组替换请求
 * @description 组 ID 来自编辑的规则组或 A3 新建组响应。rules 必须包含保存后要保留的全部规则。
 */
export interface SaveDraftDTO extends DraftDTO {
  /** 已存在的目标规则组 ID */
  assign_group_id: number;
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
