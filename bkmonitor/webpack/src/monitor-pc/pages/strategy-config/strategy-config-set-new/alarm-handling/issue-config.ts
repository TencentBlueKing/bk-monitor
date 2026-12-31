import type { IIssueConfig } from '../type';

/** 关闭的聚合也可能带有默认告警级别，未带开关的历史配置和表单草稿仍按内容判断。 */
export function getEnabledIssueConfig(config?: IIssueConfig | null): IIssueConfig | null {
  if (!config || config.is_enabled === false) return null;
  return config.alert_levels?.length || config.conditions?.length || config.aggregate_dimensions?.length ? config : null;
}

export function buildIssueConfigParams(config: IIssueConfig | null, wasDisabled: boolean) {
  const enabledConfig = getEnabledIssueConfig(config);
  if (!enabledConfig) {
    // 保存接口省略字段会保留原配置，显式传 null 会删除。普通处理套餐变更也可能回传空值。
    return wasDisabled ? {} : { issue_config: null };
  }
  const { aggregate_dimensions, alert_levels, conditions } = enabledConfig;
  return { issue_config: { is_enabled: true, aggregate_dimensions, alert_levels, conditions } };
}
