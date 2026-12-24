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

import PromqlEditor from '@/components/promql-editor/promql-editor';
import QueryConfigViewer from '@/pages/alarm-center/components/alarm-table/components/query-config-viewer/query-config-viewer';

import type { ResultAlertDetail } from '../typings';

import './result-alert-detail.scss';

export default defineComponent({
  name: 'GovernanceResultAlertDetail',
  props: {
    /** 告警存档转换后的只读数据。 */
    detail: { type: Object as PropType<ResultAlertDetail>, required: true },
  },
  setup() {
    const { t } = useI18n();
    return { t };
  },
  render() {
    const { detail, t } = this;
    return (
      <div class='ag-result-alert-detail'>
        <div class='ag-result-detail-heading'>
          <span>{`${t('数据含义')} :`}</span>
          <span>{detail.name || '--'}</span>
        </div>
        {detail.originSql ? (
          <PromqlEditor
            options={{ fontSize: 12 }}
            resizable={false}
            value={detail.originSql}
            readonly
          />
        ) : (
          <QueryConfigViewer
            expression={detail.expression}
            queryConfigs={detail.queries}
          />
        )}
      </div>
    );
  },
});
