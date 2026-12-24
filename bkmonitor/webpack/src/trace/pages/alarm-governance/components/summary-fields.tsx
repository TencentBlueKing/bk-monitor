import { severityIcons, severityNames } from '../utils/rules';

import type { Translate } from '../typings';

import './summary-fields.scss';

export interface SummaryNames {
  teams: ReadonlyMap<number, string>;
  processes: ReadonlyMap<number, string>;
}

/** 配置摘要和详情最终结果共用字段样式。数据由各自的业务空间提供，不在展示层查询。 */
export function summaryFields(t: Translate, names: SummaryNames, fatalIcon?: string) {
  const label = (name: string, values: (number | string)[], prefix = '') =>
    values.length > 0 && (
      <div class='ag-summary-line'>
        <span class='ag-summary-label'>{t(name)}</span>
        <div class='ag-values'>
          {prefix && <span>{prefix}</span>}
          {values.map((value, index) => (
            <span key={index} class='ag-summary-value'>{value}</span>
          ))}
        </div>
      </div>
    );

  const severityField = (level: number, name = '等级调整') => !!level && (
    <div class='ag-summary-line'>
      <span class='ag-summary-label'>{t(name)}</span>
      <span class={`ag-summary-severity level-${level}`}>
        {level === 1 && fatalIcon ? <img alt='' src={fatalIcon} /> : (
          <i
            class={['icon-monitor', 'ag-summary-severity-icon', severityIcons[level] ?? 'icon-mc-alarm-abnormal']}
            aria-hidden='true'
          />
        )}
        {severityNames[level] ? t(severityNames[level]) : level}
      </span>
    </div>
  );

  const teamNames = (ids: number[]) => ids.map(id => names.teams.get(id) ?? id);
  return { label, severityField, teamNames };
}
