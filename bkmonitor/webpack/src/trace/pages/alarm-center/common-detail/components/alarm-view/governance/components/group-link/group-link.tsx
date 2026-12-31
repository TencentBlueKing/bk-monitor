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

import openIcon from '../../assets/open.svg';
import { useDetailGovernance } from '../../hooks/use-governance';
import { groupTitle } from '../../utils/presentation';
import PriorityBadge from '@/pages/alarm-governance/components/priority-badge';

import type { RuleGroupResult } from '../../utils/model';

import './group-link.scss';

export default defineComponent({
  name: 'GovernanceGroupLink',
  props: {
    group: { type: Object as PropType<RuleGroupResult>, required: true },
    multiline: Boolean,
  },
  emits: { open: () => true },
  setup() {
    const { t } = useI18n();
    const { access } = useDetailGovernance();
    return { t, access };
  },
  render() {
    const { group, t } = this;
    const name = groupTitle(group, t);
    // 命中记录自带规则组 ID，无需再从规则反查归属；分享态和无查看权限时不提供入口。
    const canOpen = !!this.access?.view && Number.isSafeInteger(group.id) && group.id > 0;
    return (
      <span class={['adg-group', { 'is-multiline': this.multiline }]}>
        {group.priority != null && <PriorityBadge value={group.priority} />}
        {canOpen ? (
          <span
            class='adg-group-link'
            title={t('跳转至告警治理查看')}
            onClick={() => this.$emit('open')}
          >
            <span class='adg-group-name'>{name}</span>
            <img
              class='adg-open'
              alt=''
              src={openIcon}
            />
          </span>
        ) : (
          <span class='adg-group-name'>{name}</span>
        )}
      </span>
    );
  },
});
