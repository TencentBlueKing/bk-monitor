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

import { Message } from 'bkui-vue';
import { copyText as copyToClipboard } from 'monitor-common/utils/utils';
import { useI18n } from 'vue-i18n';

import { EMPTY_TEXT } from '../../registry/card-registry';

import type { IRumScriptRowVM } from '../../typings';

import './script-table.scss';

/**
 * 归因脚本表格：长任务逐条展示归因脚本的线索、触发来源、源码字符位置与耗时。
 * 数据取自 record_detail.origin_data.events 的 long_task.script.* 字段，四列固定布局。
 */
export default defineComponent({
  name: 'RumScriptTable',
  props: {
    rows: {
      type: Array as PropType<IRumScriptRowVM[]>,
      default: () => [],
    },
  },
  setup(props) {
    const { t } = useI18n();

    /** 复制脚本线索：失败时提示错误，成功提示「复制成功」 */
    function handleCopy(value: string) {
      let success = true;
      copyToClipboard(value, msg => {
        Message({ message: msg, theme: 'error' });
        success = false;
      });
      success && Message({ theme: 'success', message: t('复制成功') });
    }

    return () =>
      props.rows.length ? (
        <div class='rum-script-table'>
          <div class='script-table-row is-head'>
            <span class='script-table-cell is-source'>{t('脚本线索')}</span>
            <span class='script-table-cell is-invoker'>{t('脚本触发来源')}</span>
            <span class='script-table-cell is-position'>{t('源码字符位置')}</span>
            <span class='script-table-cell is-duration'>{t('脚本耗时')}</span>
          </div>
          {props.rows.map((row, index) => (
            <div
              key={`${index}:${row.key}`}
              class='script-table-row'
            >
              <span class='script-table-cell is-source'>
                <span
                  class='script-source-value'
                  v-overflow-tips={{ placement: 'bottom' }}
                >
                  {row.sourceUrl || EMPTY_TEXT}
                </span>
                {row.sourceUrl ? (
                  <i
                    class='icon-monitor icon-mc-copy script-copy'
                    v-bk-tooltips={{ content: t('复制') }}
                    onClick={() => handleCopy(row.sourceUrl)}
                  />
                ) : null}
              </span>
              <span
                class='script-table-cell is-invoker'
                v-overflow-tips={{ placement: 'bottom' }}
              >
                {row.invoker || EMPTY_TEXT}
              </span>
              <span
                class='script-table-cell is-position'
                v-overflow-tips={{ placement: 'bottom' }}
              >
                {row.position || EMPTY_TEXT}
              </span>
              <span
                class='script-table-cell is-duration'
                v-overflow-tips={{ placement: 'bottom' }}
              >
                {row.duration || EMPTY_TEXT}
              </span>
            </div>
          ))}
        </div>
      ) : null;
  },
});
