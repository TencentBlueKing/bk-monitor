import { checkAllowedByActionIds } from 'monitor-api/modules/iam';
import { listActionConfig, listUserGroup } from 'monitor-api/modules/model';

import type { Access, Candidate, SavedRuleDTO } from '../typings';

/** 配置和历史解释共用权限及名称来源。独立暴露两个字典，让只读详情能在单个字典失败时保留其余名称。 */
export function governanceReference(bizId: number, signal: AbortSignal) {
  const options = { needMessage: false, needBiz: false, reject403: true, signal };
  return {
    async permissions(): Promise<Access> {
      const rows: { action_id: string; is_allowed: boolean }[] = await checkAllowedByActionIds(
        { bk_biz_id: bizId, action_ids: ['view_rule_v2', 'manage_rule_v2', 'view_notify_team_v2'] },
        options
      );
      const allowed = (id: string) => rows.some(row => row.action_id === id && row.is_allowed === true);
      return { view: allowed('view_rule_v2'), manage: allowed('manage_rule_v2'), teams: allowed('view_notify_team_v2') };
    },
    async teams(): Promise<Candidate[]> {
      const groups = await listUserGroup({ bk_biz_id: bizId }, options);
      return groups.map(({ id, name }) => ({ id, name }));
    },
    async processes(): Promise<Candidate[]> {
      const actions = await listActionConfig({ bk_biz_id: bizId, with_advance_fields: 'no' }, options);
      return actions
        .filter(item => ['itsm', 'itsmv4'].includes(item.plugin_type))
        .map(({ id, name, is_enabled }) => ({ id, name, disabled: is_enabled === false }));
    },
  };
}

/**
 * 校验原始规则能否作为整组写入底稿
 * @description 校验标识、组归属、业务归属（允许业务标识为 0）、必需数组、条件结构与分发配置非空；
 * 任一不满足即判定不可用，避免把缺失数据解释成可提交的空数据
 * @param {SavedRuleDTO} row - 单条原始规则
 * @param {number[]} ids - 允许归属的规则组标识列表
 * @param {number} bizId - 当前业务空间标识
 * @returns {boolean} 是否可作为写入底稿
 */
export function validRule(row: SavedRuleDTO, ids: number[], bizId: number) {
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
