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

export default defineComponent({
  name: 'FollowUpErrorAlert',
  emits: {
    close: () => true,
  },
  setup(_, { emit }) {
    const { t } = useI18n();

    /** 关闭错误提示 */
    function handleClose() {
      emit('close');
    }

    return {
      t,
      handleClose,
    };
  },
  render() {
    return (
      <div
        class='alarm-follow-up-error-alert'
        role='alert'
      >
        <span class='alarm-follow-up-error-alert__icon'>
          <svg
            width='16'
            height='16'
            fill='none'
            viewBox='0 0 16 16'
            xmlns='http://www.w3.org/2000/svg'
          >
            <circle
              cx='8'
              cy='8'
              r='6.5'
              stroke='#ea3636'
              stroke-width='1.2'
            />
            <path
              d='M8 4.6V8.6'
              stroke='#ea3636'
              stroke-linecap='round'
              stroke-width='1.4'
            />
            <circle
              cx='8'
              cy='11.1'
              fill='#ea3636'
              r='.8'
            />
          </svg>
        </span>
        <span class='alarm-follow-up-error-alert__message'>{this.t('跟进处理失败，请重试')}</span>
        <button
          class='alarm-follow-up-error-alert__close'
          aria-label={this.t('关闭')}
          type='button'
          onClick={this.handleClose}
        >
          <svg
            width='12'
            height='12'
            fill='none'
            viewBox='0 0 12 12'
            xmlns='http://www.w3.org/2000/svg'
          >
            <path
              d='M2.5 2.5L9.5 9.5M9.5 2.5L2.5 9.5'
              stroke='#979ba5'
              stroke-linecap='round'
              stroke-width='1'
            />
          </svg>
        </button>
      </div>
    );
  },
});
