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
import { Component, Prop, Provide } from 'vue-property-decorator';
import { Component as tsc } from 'vue-tsx-support';

import OperateOptions from 'monitor-pc/pages/uptime-check/components/operate-options';

import authorityStore from '../../../store/modules/authority';
import { MANAGE_AUTH, VIEW_AUTH } from '../authority-map';
import { OPERATE_OPTIONS } from '../utils';

import type { IAppListItem } from '../typings/app';

@Component
export default class AppOperateOptions extends tsc<{ app: IAppListItem }, { onOptionClick: string }> {
  @Prop({ type: Object, required: true }) app: IAppListItem;

  // 共享菜单只传回动作，申请目标应始终是菜单所在行，即使右侧选中了其他应用。
  @Provide('handleShowAuthorityDetail')
  handleShowAuthorityDetail(actionId: string) {
    authorityStore.getAppAuthorityDetail({ actionId, applicationId: this.app.application_id });
  }

  get options() {
    const { permission } = this.app;
    const canView = permission?.[VIEW_AUTH];
    return {
      outside: [],
      popover: OPERATE_OPTIONS.map(option => {
        const actionId = option.id === 'delete' && canView ? MANAGE_AUTH : VIEW_AUTH;
        return { ...option, authority: permission?.[actionId], authorityDetail: actionId };
      }),
    };
  }

  render() {
    const isConnected = Boolean(this.app.metric_result_table_id || this.app.trace_result_table_id);
    return (
      <OperateOptions
        class={['operate', { 'more-btn-disabled': !isConnected }]}
        v-bk-tooltips={{ content: this.$t('接入中'), disabled: isConnected }}
        isClickShow={false}
        isMouseOverShow={isConnected}
        options={this.options}
        onOptionClick={id => this.$emit('optionClick', id)}
      >
        <div
          class='more-btn'
          slot='trigger'
        >
          <span class='icon-monitor icon-mc-more' />
        </div>
      </OperateOptions>
    );
  }
}
