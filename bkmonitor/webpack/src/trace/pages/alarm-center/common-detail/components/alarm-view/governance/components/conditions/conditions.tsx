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

import { useDetailGovernance } from '../../hooks/use-governance';
import KvTag from '@/components/retrieval-filter/kv-tag';
import { conditionTag } from '@/pages/alarm-governance/utils/condition-tag';

import type { Rule } from '@/pages/alarm-governance/typings';

import './conditions.scss';
import '../../styles/shared.scss';

export default defineComponent({
  name: 'GovernanceConditions',
  props: { rule: Object as PropType<Pick<Rule, 'conditions'>> },
  setup() {
    const { t } = useI18n();
    const { names } = useDetailGovernance();
    return { t, names };
  },
  render() {
    const conditions = this.rule?.conditions;
    if (!conditions?.length)
      return <span class='adg-muted'>{this.t(this.rule ? '匹配条件不可用' : '当时配置不可用')}</span>;
    return (
      <div class='adg-conditions'>
        {conditions.map((item, index) => (
          <div
            key={index}
            class={['adg-condition', { 'adg-condition-any': item.method !== 'issuperset' }]}
          >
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
