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

import { Message } from 'bkui-vue';
import { copyText } from 'monitor-common/utils/utils';

import CellIcon from '../cell-icon/cell-icon';

import './rum-span-name-tip.scss';

/**
 * 展示表格中可能被截断的 Span 名称，并提供 Span ID 复制入口。
 * Tippy 独立挂载悬浮内容，因此翻译使用 Trace 的全局 i18n 实例。
 */
export default defineComponent({
  name: 'RumSpanNameTip',
  props: {
    /** 字段别名。未提供时使用本地化的「Span 名称」。 */
    nameLabel: { type: String, default: undefined },
    /** 当前记录的 Span ID。为空时显示 `--` 并隐藏复制按钮。 */
    spanId: { type: String, default: '' },
    /** 经格式化的完整 Span 名称，用于查看单元格中可能被截断的文本。 */
    spanName: { type: String, required: true },
  },
  setup(props) {
    /**
     * @description 复制当前 Span ID，阻止点击向外冒泡，并提示复制结果。
     * @param event 复制按钮的点击事件
     */
    const handleCopy = (event: MouseEvent) => {
      event.stopPropagation();
      const copied = copyText(props.spanId, undefined);
      Message({
        theme: copied ? 'success' : 'error',
        message: window.i18n.t(copied ? '复制成功' : '复制失败，请手动复制'),
      });
    };

    return { handleCopy };
  },
  render() {
    const { nameLabel, spanId, spanName } = this;

    return (
      <div class='rum-span-name-tip'>
        <div class='rum-span-name-tip-item'>
          <span class='rum-span-name-tip-label'>{nameLabel ?? window.i18n.t('Span 名称')}:</span>
          <span class='rum-span-name-tip-value'>{spanName}</span>
        </div>
        <div class='rum-span-name-tip-item'>
          <span class='rum-span-name-tip-label'>Span ID:</span>
          <span class='rum-span-name-tip-value'>{spanId || '--'}</span>
          {spanId && (
            <button
              class='rum-span-name-tip-copy'
              aria-label={window.i18n.t('复制')}
              title={window.i18n.t('复制')}
              type='button'
              onClick={this.handleCopy}
            >
              <CellIcon icon='icon-mc-copy' />
            </button>
          )}
        </div>
      </div>
    );
  },
});
