import { type PropType, defineComponent } from 'vue';

import { useI18n } from 'vue-i18n';

import { useDetailGovernance } from './hooks/use-governance';
import KvTag from '@/components/retrieval-filter/kv-tag';
import { conditionTag } from '@/pages/alarm-governance/utils/condition-tag';

import type { Rule } from '@/pages/alarm-governance/typings';

import './shared.scss';
import './conditions.scss';

export default defineComponent({
  name: 'GovernanceConditions',
  props: { rule: Object as PropType<Rule> },
  setup() {
    const { t } = useI18n();
    const { names } = useDetailGovernance();
    return { t, names };
  },
  render() {
    const conditions = this.rule?.conditions;
    if (!conditions?.length) return <span class='adg-muted'>{this.t(this.rule ? '匹配条件不可用' : '当时配置不可用')}</span>;
    return (
      <div class='adg-conditions'>
        {conditions.map((item, index) => (
          <div key={index} class={['adg-condition', { 'adg-condition-any': item.method !== 'issuperset' }]}>
            {index > 0 && item.join === 'or' && <span class='adg-or'>OR</span>}
            <KvTag
              hasTagDelete={false}
              hasTagHidden={false}
              tooltipType='tippy'
              value={conditionTag(item, this.names.fields.get(item.field))}
            />
          </div>
        ))}
      </div>
    );
  },
});
