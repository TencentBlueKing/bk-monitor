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
import { type PropType, defineComponent } from 'vue';

import { useI18n } from 'vue-i18n';

import openIcon from './assets/open.svg';
import { useDetailGovernance } from './hooks/use-governance';
import { groupTitle } from './presentation';
import PriorityBadge from '@/pages/alarm-governance/components/priority-badge';

import type { RuleGroupResult } from './model';

import './group-link.scss';
import './shared.scss';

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
    // 多条历史规则可能已经分属不同组，需要从具体规则定位到当前所属组。
    const showLink =
      this.access?.view &&
      group.rows.length === 1 &&
      (!result || result.state === 'loading' || result.state === 'ready');
    return (
      <span class={['adg-group', { 'is-multiline': this.multiline }]}>
        {group.priority != null && <PriorityBadge value={group.priority} />}
        <button
          class='adg-button adg-group-name'
          aria-expanded={this.expanded}
          title={t('查看规则组 {name} 的详情', { name })}
          type='button'
          onClick={() => this.$emit('select')}
        >
          {name}
        </button>
        {showLink && (
          <button
            class='adg-button adg-open'
            aria-label={t('打开当前规则组 {name}', { name })}
            disabled={!!result && result.state === 'loading'}
            type='button'
            onClick={() => this.$emit('open')}
          >
            <img
              alt=''
              src={openIcon}
            />
          </button>
        )}
      </span>
    );
  },
});
