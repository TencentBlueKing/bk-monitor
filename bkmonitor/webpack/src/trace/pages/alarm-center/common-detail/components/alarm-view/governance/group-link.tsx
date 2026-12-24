import { type PropType, defineComponent } from 'vue';

import { useI18n } from 'vue-i18n';

import openIcon from './assets/open.svg';
import { useDetailGovernance } from './hooks/use-governance';
import { groupTitle } from './presentation';
import PriorityBadge from '@/pages/alarm-governance/components/priority-badge';

import type { RuleGroupResult } from './model';

import './shared.scss';
import './group-link.scss';

export default defineComponent({
  name: 'GovernanceGroupLink',
  props: {
    group: { type: Object as PropType<RuleGroupResult>, required: true },
    expanded: Boolean,
    multiline: Boolean,
  },
  emits: { select: () => true, open: () => true },
  setup() {
    const { t } = useI18n();
    const { access, current } = useDetailGovernance();
    return { t, access, current };
  },
  render() {
    const { group, t } = this;
    const name = groupTitle(group, t);
    const result = group.rows.length === 1 && this.current.get(group.rows[0].hit.rule_id);
    // 多条历史规则可能已经分属不同组，需要从具体规则进入现配置。
    const showLink = this.access?.view && this.access.manage && group.rows.length === 1 &&
      (!result || result.state === 'loading' || (result.state === 'ready' && result.editable));
    return (
      <span class={['adg-group', { 'is-multiline': this.multiline }]}>
        {group.priority != null && <PriorityBadge value={group.priority} />}
        <button
          type='button'
          class='adg-button adg-group-name'
          aria-expanded={this.expanded}
          title={t('查看规则组 {name} 的详情', { name })}
          onClick={() => this.$emit('select')}
        >
          {name}
        </button>
        {showLink && (
          <button
            type='button'
            class='adg-button adg-open'
            aria-label={t('打开当前规则组 {name}', { name })}
            disabled={!!result && result.state === 'loading'}
            onClick={() => this.$emit('open')}
          >
            <img src={openIcon} alt='' />
          </button>
        )}
      </span>
    );
  },
});
