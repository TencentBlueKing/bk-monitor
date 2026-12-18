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
 * the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software,
 * and to permit persons to whom the Software is furnished to do so, subject to the following conditions:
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

import type { IRumTransferRowVM } from '../../typings';

import './resource-transfer-list.scss';

/**
 * 资源传输信息：请求时序区块右侧面板，逐行展示资源发起方式、获取方式、协议与大小。
 * 每行 label 居左、取值居右，行底 1px 分隔线；数据来源与格式化见 useDetailSections。
 */
export default defineComponent({
  name: 'RumResourceTransferList',
  props: {
    rows: {
      type: Array as PropType<IRumTransferRowVM[]>,
      default: () => [],
    },
  },
  setup(props) {
    return () =>
      props.rows.length ? (
        <div class='rum-resource-transfer'>
          {props.rows.map(row => (
            <div
              key={row.key}
              class='transfer-row'
            >
              <span class='transfer-label'>{row.label}</span>
              <span
                class='transfer-value'
                v-overflow-tips={{ placement: 'bottom' }}
              >
                {row.value}
              </span>
            </div>
          ))}
        </div>
      ) : null;
  },
});
