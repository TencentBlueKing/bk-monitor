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

import { Button, Loading } from 'bkui-vue';
import { useI18n } from 'vue-i18n';

import './result-load-more.scss';

export default defineComponent({
  name: 'GovernanceResultLoadMore',
  props: {
    /** 当前结果是否还有可追加的条目。 */
    hasMore: Boolean,
    /** 调用方传入的加载状态，用于控制 Spin 和按钮可用性。 */
    loading: Boolean,
  },
  emits: {
    /** 请求调用方追加一批结果。 */
    load: () => true,
  },
  setup(props, { emit }) {
    const { t } = useI18n();

    /** 有待追加结果且处于空闲状态时通知调用方。 */
    function loadMore() {
      if (props.hasMore && !props.loading) emit('load');
    }

    return { t, loadMore };
  },
  render() {
    const { t, loading, hasMore } = this;
    return (
      <div
        class='ag-result-load-more'
        aria-busy={loading}
        aria-live='polite'
      >
        {hasMore || loading ? (
          <Button
            class='ag-result-load-more-button'
            aria-disabled={loading ? 'true' : undefined}
            onClick={this.loadMore}
          >
            {t(loading ? '加载中…' : '加载更多')}
            {loading && (
              <Loading
                class='ag-result-load-more-spin'
                aria-hidden='true'
                mode='spin'
                size='mini'
                theme='primary'
                loading
              />
            )}
          </Button>
        ) : (
          <span class='ag-result-load-more-end'>{t('当前结果已全部显示')}</span>
        )}
      </div>
    );
  },
});
