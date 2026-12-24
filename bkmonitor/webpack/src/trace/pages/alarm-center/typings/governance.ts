import type {
  ActionDTO,
  ActionType,
  AnalysisDTO,
  ConditionDTO,
  NoiseScope,
  SavedRuleDTO,
} from '@/pages/alarm-governance/typings';

export type EvaluationStatus = 'failed' | 'matched' | 'not_executed' | 'unknown' | 'unmatched';
export type NotificationSource = 'dispatch' | 'none' | 'strategy' | 'suppressed';

export interface DispatchEvaluation {
  status?: EvaluationStatus;
  evaluated_at?: number | null;
  /** 建档时的普通通知选组，与通知实际投递互相独立。 */
  notification?: {
    source?: NotificationSource;
    user_groups?: number[];
    follow_groups?: number[];
  };
}

export interface MatchedRule {
  rule_id: number;
  group_id: number;
  group_name?: string;
  priority?: number;
  matched_at?: number;
  action_types?: ActionType[];
  suppressed_actions?: Partial<Record<ActionType, string>>;
  noise_scopes?: NoiseScope[];
  suppressed_noise_scopes?: Partial<Record<NoiseScope, string>>;
  attributes_selected?: boolean;
}

/** 历史快照把 AI 和降噪放在 actions 中，不能直接当作配置页的响应。 */
export interface RuleSnapshot extends Omit<Partial<SavedRuleDTO>, 'actions' | 'dispatch_config'> {
  group_name?: string;
  configured_conditions?: ConditionDTO[];
  actions?: (
    | ActionDTO
    | ({ action_type: 'ai_analysis'; is_enabled?: boolean } & AnalysisDTO)
    | { action_type: 'noise'; is_enabled?: boolean; noise_scopes?: NoiseScope[]; remark?: string }
  )[];
}

export interface IMatchedRuleInfo {
  history_complete?: boolean;
  matched_rules?: MatchedRule[];
  /** 建档时整条告警的最终裁决，和单条命中规则的生效动作分别记录。 */
  dispatch_result?: {
    ai_analysis?: AnalysisDTO | null;
    noise?: boolean;
    noise_scopes?: NoiseScope[];
  };
  rule_snaps?: Record<string, RuleSnapshot>;
  additional_tags?: SavedRuleDTO['additional_tags'];
  follow_groups?: number[];
  group_info?: { group_id?: number; group_name?: string };
  itsm_actions?: Record<string, number[]>;
  notice_appointees?: number[];
  notice_upgrade_user_groups?: number[];
  severity?: number;
}
