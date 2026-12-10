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

import './script-list-panel.scss';

/** 脚本列表悬浮面板的 tippy 主题 */
export const SCRIPT_PANEL_THEME = 'light padding-0 rum-script-panel-popover';

/** 脚本列表面板的一项：脚本文件名与耗时文本 */
export interface IRumScriptItem {
  /** 耗时文本，已按单位格式化 */
  duration: string;
  /** 脚本文件名（取 source_url 的末段） */
  name: string;
}

/**
 * 脚本列表悬浮面板：长任务的「脚本耗时 | 脚本」两列表格，逐条展示归因脚本的文件名与耗时。
 * 面板由 tippy content 在独立容器中渲染，不依赖组件实例上下文，文案取全局 i18n。
 */
export const ScriptListPanel = defineComponent({
  name: 'RumScriptListPanel',
  props: {
    scripts: {
      type: Array as PropType<IRumScriptItem[]>,
      default: () => [],
    },
  },
  setup(props) {
    function renderRow(script: IRumScriptItem, index: number) {
      return (
        <div
          key={`${index}:${script.name}`}
          class='script-panel-row'
        >
          <span class='script-panel-cell is-duration'>{script.duration}</span>
          <span class='script-panel-cell is-name'>{script.name}</span>
        </div>
      );
    }

    return () => (
      <div class='rum-script-panel'>
        <div class='script-panel-title'>{window.i18n.t('脚本列表')}</div>
        <div class='script-panel-table'>
          <div class='script-panel-row is-head'>
            <span class='script-panel-cell is-duration'>{window.i18n.t('脚本耗时')}</span>
            <span class='script-panel-cell is-name'>{window.i18n.t('脚本')}</span>
          </div>
          {props.scripts.map(renderRow)}
        </div>
      </div>
    );
  },
});
