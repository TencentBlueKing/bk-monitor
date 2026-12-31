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
import { type PropType, defineComponent, provide } from 'vue';

import { Button } from 'bkui-vue';
import { useI18n } from 'vue-i18n';

import { analysisLabels, NotificationResult } from './components/action-result/action-result';
import GovernanceCard from './components/governance-card/governance-card';
import RuleConfiguration from './components/rule-configuration/rule-configuration';
import { governanceKey, useGovernance } from './hooks/use-governance';
import { matchTime } from './utils/presentation';
import { useAlarmCenterStore } from '@/store/modules/alarm-center';

import type { AlarmDetail } from '@/pages/alarm-center/typings/detail';
import type { EvaluationStatus } from '@/pages/alarm-center/typings/governance';

import './governance.scss';
import './styles/shared.scss';

const statusLabels: Record<EvaluationStatus, string> = {
  matched: '已命中',
  unmatched: '未命中',
  failed: '匹配失败',
  not_executed: '未执行',
  unknown: '结果未知',
};

export default defineComponent({
  name: 'AlarmDetailGovernance',
  props: { detail: { type: Object as PropType<AlarmDetail>, required: true } },
  setup(props) {
    const { t } = useI18n();
    const alarmStore = useAlarmCenterStore();
    const context = window as Window & { __BK_WEWEB_DATA__?: { token?: string }; token?: string };
    const controller = useGovernance(props, t, !!(context.token || context.__BK_WEWEB_DATA__?.token));
    provide(governanceKey, controller);
    return { t, alarmStore, ...controller };
  },
  render() {
    const { model, t, alarmStore } = this;
    const time = matchTime(model.evaluatedAt, alarmStore.timezone);
    const cards = model.visibleCards;
    return (
      <section
        class='adg-panel'
        aria-label={t('告警治理')}
      >
        <div class='adg-title adg-heading'>
          {t('匹配结果')}：
          <span
            class={['adg-dot', model.status]}
            aria-hidden='true'
          />
          {t(statusLabels[model.status])}
          {time && <span class='adg-muted'>{t('整体评估时间：{time}', { time })}</span>}
        </div>
        {model.incomplete && <div class='adg-muted'>{t('部分规则历史不可用')}</div>}
        {this.accessError && (
          <div class='adg-line'>
            {t('当前配置权限加载失败')}
            <Button
              text
              onClick={this.retry}
            >
              {t('重试')}
            </Button>
          </div>
        )}
        {model.showNotification && <NotificationResult standalone />}
        {model.showAnalysis && (
          <div class='adg-muted'>
            {t('AI 分析')}：{t(analysisLabels[model.analysis])}
          </div>
        )}
        {model.status === 'matched' && !cards.length && !model.retained.length && (
          <div class='adg-muted'>{t('当时配置不可用')}</div>
        )}
        {cards.map(card => (
          <GovernanceCard
            key={card.mode}
            card={card}
            timezone={alarmStore.timezone}
          />
        ))}
        {model.retained.map(rule => (
          <div
            key={rule.id}
            class='adg-card adg-surface adg-retained'
          >
            <strong class='adg-heading'>
              {t('历史快照')} · {t('规则 #{id}', { id: rule.id })}
            </strong>
            <RuleConfiguration rule={rule} />
          </div>
        ))}
      </section>
    );
  },
});
