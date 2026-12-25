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

import { useI18n } from 'vue-i18n';

import './session-status.scss';

/** 会话存活状态：活跃 / 关闭。与详情侧存活徽标同口径，未知状态由调用方不渲染。 */
export default defineComponent({
  name: 'RumSessionStatus',
  props: {
    /** true 活跃、false 关闭 */
    active: { type: Boolean, required: true },
  },
  /**
   * @description 按存活状态提供圆点样式与文案。
   * @param props 当前会话的存活状态
   * @returns 状态类名和本地化文案
   */
  setup(props) {
    const { t } = useI18n();
    return {
      t,
      statusClass: () => (props.active ? 'is-active' : 'is-closed'),
    };
  },
  render() {
    return (
      <span class='rum-session-status'>
        <span class={['rum-session-status-main', this.statusClass()]}>
          <i class='status-dot' />
          {this.t(this.active ? '活跃' : '关闭')}
        </span>
        <i class='rum-session-status-divider' />
      </span>
    );
  },
});
