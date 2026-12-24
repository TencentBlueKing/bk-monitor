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
import { defineComponent } from 'vue';
import type { PropType } from 'vue';

import { useI18n } from 'vue-i18n';

import type { IRumDetailHeaderVM, IRumOverviewItemVM } from '../../typings';

import './detail-header.scss';

/**
 * Span 详情标题区：类型图标 + 标题 + 关键指标徽标 + 公共信息。
 * 只消费 useDetailOverview 产出的视图模型，不关心 span 类型差异。
 */
export default defineComponent({
  name: 'RumDetailHeader',
  props: {
    data: {
      type: Object as PropType<IRumDetailHeaderVM | null>,
      default: null,
    },
  },
  emits: {
    /** 点击公共信息里的链接项（会话 / 视图 / View 详情） */
    itemClick: (_key: string, _value: string) => true,
    /** 复制当前记录的原始 Span JSON */
    copy: () => true,
  },
  setup(props, { emit }) {
    const { t } = useI18n();
    /** 点击公共信息项：回传检索字段与原始值，展示文本可能已经过单位换算或枚举别名 */
    const handleItemClick = (item: IRumOverviewItemVM) => {
      if (!item.isLink || !item.value) return;
      emit('itemClick', item.searchKey, String(item.rawValue ?? item.value));
    };
    return () => {
      const { data } = props;
      if (!data) return null;
      return (
        <div class='rum-detail-header'>
          {data.logo ? (
            <div
              class={['header-logo', { 'is-themed': !!data.themeColor }]}
              style={{ '--header-logo-color': data.themeColor || undefined }}
            >
              <i class={`logo-icon icon-monitor ${data.logo}`} />
            </div>
          ) : null}
          <div class='header-main'>
            <div class='header-title-row'>
              <span
                class='header-title'
                title={data.title}
              >
                {data.title}
              </span>
              <i
                class='icon-monitor icon-mc-copy header-copy'
                v-bk-tooltips={{ content: t('复制'), placement: 'bottom' }}
                onClick={() => emit('copy')}
              />
              {data.badges.map(badge => (
                <span
                  key={badge.key}
                  style={{ backgroundColor: badge.bgColor, color: badge.color }}
                  class={['header-badge', badge.className, { 'is-status': !!badge.status }]}
                >
                  {badge.status ? <i class={['status-dot', badge.status.active ? 'is-active' : 'is-closed']} /> : null}
                  {badge.icon ? <i class={`header-badge-icon ${badge.icon}`} /> : null}
                  {badge.text}
                </span>
              ))}
            </div>
            <div class='header-info-items'>
              {data.items.map(item => (
                <div
                  key={item.key}
                  class='header-item'
                >
                  <span class='item-label'>{item.label}：</span>
                  <span
                    class={{ 'item-value': true, 'is-link': item.isLink && !!item.value }}
                    v-overflow-tips={{ placement: 'bottom' }}
                    onClick={() => handleItemClick(item)}
                  >
                    {item.value || '--'}
                  </span>
                </div>
              ))}
            </div>
          </div>
        </div>
      );
    };
  },
});
