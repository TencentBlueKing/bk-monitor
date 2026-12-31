/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台社区版 (BlueKing PaaS Community Edition) available.
 *
 * Copyright (C) 2017-2025 Tencent.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台社区版 (BlueKing PaaS Community Edition) is licensed under the MIT License.
 *
 * License for 蓝鲸智云PaaS平台社区版 (BlueKing PaaS Community Edition):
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
import { Component } from 'vue-property-decorator';
import { Component as tsc } from 'vue-tsx-support';

import '@blueking/bk-weweb';
import { getAppOrigin } from 'monitor-common/utils/app-origin';
import { waitForDevApp } from '../../utils/wait-for-dev-app';

import './alarm-shield.scss';

const wewebId = 'alarmShield';
Component.registerHooks(['beforeRouteLeave']);
@Component
export default class TraceRetrieval extends tsc<object> {
  appReady = process.env.NODE_ENV !== 'development';
  get alarmShieldHost() {
    return getAppOrigin('trace');
  }
  get alarmShieldUrl() {
    return process.env.NODE_ENV === 'development'
      ? `${this.alarmShieldHost}/?bizId=${this.$store.getters.bizId}#/trace/alarm-shield`
      : `${location.origin}${window.site_url}trace/?bizId=${this.$store.getters.bizId}#/trace/alarm-shield`;
  }
  get alarmShieldData() {
    return JSON.stringify({
      host: this.alarmShieldHost,
      parentRoute: '/trace/',
    });
  }
  beforeRouteLeave(_to, _fromm, next) {
    next();
  }
  async mounted() {
    if (process.env.NODE_ENV === 'development') this.appReady = await waitForDevApp(this, 'trace', wewebId);
  }
  render() {
    return (
      <div class='alarm-shield-wrap'>
        {this.appReady && (
          <bk-weweb
            id={wewebId}
            class='alarm-shield-wrap-iframe'
            data={this.alarmShieldData}
            setShadowDom={true}
            showSourceCode={true}
            url={this.alarmShieldUrl}
          />
        )}
      </div>
    );
  }
}
