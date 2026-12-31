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
import { Component, Prop } from 'vue-property-decorator';
import { Component as tsc } from 'vue-tsx-support';

import { copyText } from 'monitor-common/utils/utils';

import './dev-app-waiting.scss';

@Component
export default class DevAppWaiting extends tsc<object> {
  @Prop({ required: true }) app: string;
  @Prop({ required: true }) retry: () => void;
  failed = false;

  get command() {
    return `pnpm ${this.app}:dev`;
  }

  copyCommand() {
    const copied = copyText(this.command, null);
    this.$bkMessage({
      theme: copied ? 'success' : 'error',
      message: copied ? this.$t('复制成功') : this.$t('请手动复制启动命令'),
    });
  }

  render() {
    return (
      <div
        class='dev-app-waiting'
        role='status'
      >
        <strong>
          {this.failed
            ? this.$t('无法查询本地开发服务')
            : this.$t('当前工作区的 {app} 子应用尚未启动', { app: this.app.toUpperCase() })}
        </strong>
        <span>{this.$t('服务就绪后会自动加载此页面')}</span>
        <code>{this.command}</code>
        <div class='dev-app-waiting-actions'>
          <bk-button
            theme='primary'
            onClick={this.copyCommand}
          >
            {this.$t('复制启动命令')}
          </bk-button>
          <bk-button onClick={this.retry}>{this.$t('重新检测')}</bk-button>
        </div>
      </div>
    );
  }
}
