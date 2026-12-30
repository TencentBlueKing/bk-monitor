import { type PropType, defineComponent } from 'vue';

import { useI18n } from 'vue-i18n';

import fatalIcon from '../../assets/fatal.svg';
import { useDetailGovernance } from '../../hooks/use-governance';
import { type GovernanceCard, isEffective } from '../../utils/model';
import { summaryFields } from '@/pages/alarm-governance/components/summary-fields';
import { tagText } from '@/pages/alarm-governance/transform';

import type { NoiseScope } from '@/pages/alarm-governance/typings';

import '../../styles/shared.scss';
import './action-result.scss';

export const scopeLabels: Record<NoiseScope, string> = { ai: '不执行 AI 分析', dispatch: '不执行告警分派' };

export const NotificationResult = defineComponent({
  name: 'GovernanceNotificationResult',
  props: { standalone: Boolean },
  setup() {
    const { t } = useI18n();
    const { model, names } = useDetailGovernance();
    return { t, model, names };
  },
  render() {
    const { t, model, names } = this;
    const { label, teamNames } = summaryFields(t, names);
    const { source, teams, followers } = model.notification;
    const fields = () => {
      if (source === 'suppressed') return <span>{t('普通通知已被降噪拦截')}</span>;
      if (source === 'none') return <span>{t('未选中普通通知来源')}</span>;
      if (source === 'strategy' && teams?.length === 0 && !followers?.length) {
        return <span>{t('策略未配置可用通知组')}</span>;
      }
      if (source === 'dispatch' && teams?.length === 0 && followers?.length === 0) {
        return <span>{t('分派已接管，未选中普通通知组')}</span>;
      }
      const missing = !teams && !followers?.length || (!teams?.length && !followers && source !== 'strategy');
      return (
        <>
          {(source === 'unknown' || missing) && <span class='adg-muted'>{t('当时通知配置不可用')}</span>}
          {teams?.length > 0 && label(
            source === 'strategy' ? '按告警策略配置的通知组' : source === 'dispatch' ? '分派告警组' : '告警组',
            teamNames(teams)
          )}
          {followers?.length > 0 && label(source === 'dispatch' ? '分派关注组' : '关注组', teamNames(followers))}
        </>
      );
    };
    return this.standalone ? <div class='adg-notice ag-summary adg-surface'>{fields()}</div> : fields();
  },
});

export const analysisLabels = {
  default: '沿用 BKFara 默认策略',
  legacy: '历史 AI 标签，无双群快照',
  blocked: '已被降噪拦截',
  unknown: '裁决结果未知',
};

/** 主卡展示后端的最终裁决，只有升级配置和降噪备注取自生效行，所有规则的原配置在展开区单独展示。 */
export default defineComponent({
  name: 'GovernanceActionResult',
  props: { card: { type: Object as PropType<GovernanceCard>, required: true } },
  setup() {
    const { t } = useI18n();
    const { model, names } = useDetailGovernance();
    return { t, model, names };
  },
  render() {
    const { card, model, names, t } = this;
    const { label, severityField, teamNames } = summaryFields(t, names, fatalIcon);
    const rows = card.groups.flatMap(group => group.rows.filter(row => isEffective(row.state)));
    const { ai, analysis, scopes } = model;
    const fields = () => {
      if (card.mode === 'ai') {
        if (analysis !== 'selected') return <span>{t(analysisLabels[analysis])}</span>;
        return [
          label('告警分析通知给', ai.alert_chat_ids ?? []),
          label('故障分析通知给', ai.incident_chat_ids ?? []),
          label('历史告警组配置', teamNames(ai.user_groups ?? [])),
          !ai.alert_chat_ids?.length && !ai.incident_chat_ids?.length && !ai.user_groups?.length &&
            <span>{t('分析群配置不可用')}</span>,
        ];
      }
      if (card.mode === 'noise') {
        return [
          model.globalNoise ? <span>{t('历史全局降噪')}</span> : scopes?.length
            ? label('降噪范围', scopes.map(scope => t(scopeLabels[scope])))
            : <span>{t(scopes ? '未拦截任何方向' : '裁决结果未知')}</span>,
          label('备注', rows.flatMap(row => row.rule?.noise?.remark ? [row.rule.noise.remark] : [])),
        ];
      }
      return [
        <NotificationResult />,
        label('流程套餐', model.processIds.map(id => names.processes.get(id) ?? id)),
        label('追加标签', model.tags.map(tagText)),
        ...rows.map(({ hit, rule }) => {
          const upgrade = rule?.notice?.upgrade;
          return hit.action_types?.includes('notice') && upgrade?.enabled &&
            label('通知升级', teamNames(upgrade.teams), t('告警时长超过 {minutes} 分钟，逐个通知', { minutes: upgrade.interval }));
        }),
        (model.adjusted || rows.some(row => row.attributes)) ? severityField(model.severity, '最终级别') : null,
      ];
    };
    return <div class='ag-summary'><div class='ag-summary-group'><div class='ag-summary-fields'>{fields()}</div></div></div>;
  },
});
