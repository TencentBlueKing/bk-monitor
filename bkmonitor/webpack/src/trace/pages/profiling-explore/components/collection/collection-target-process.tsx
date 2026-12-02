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
import { type PropType, computed, defineComponent, shallowRef } from 'vue';

import { Button } from 'bkui-vue';
import { useI18n } from 'vue-i18n';

import { getProcessSelectorDisplay, processLabels, ProcessSelectorDisplayKindEnum } from '../../utils/collection';
import CollectionInlineLoading from './collection-inline-loading';

import type { CollectionHost, ProcessSelector } from '../../types/collection';

import './collection-target-process.scss';

export default defineComponent({
  name: 'CollectionTargetProcess',
  props: {
    /** 主机信息是否加载中，加载时目标进程区域展示占位 */
    hostLoading: { type: Boolean, default: false },
    /** 已选主机列表，按主机分组展示时用于匹配 IP */
    hosts: { type: Array as PropType<CollectionHost[]>, required: true },
    /** 进程选择配置，决定按文本还是按主机分组展示 */
    selector: { type: Object as PropType<ProcessSelector>, required: true },
    /** 是否以标签样式展示纯文本形态 */
    tag: { type: Boolean, default: false },
  },
  setup(props) {
    const { t } = useI18n();
    /** 是否展开全部主机，折叠时只渲染第一组 */
    const expanded = shallowRef(false);
    /** 进程选择配置转换后的展示模型，只包含结构数据 */
    const display = computed(() => getProcessSelectorDisplay(props.selector, props.hosts));
    /** 非分组场景的展示文案，按模型 kind 在组件内组装 */
    const text = computed(() => {
      const model = display.value;
      if (model.kind === ProcessSelectorDisplayKindEnum.COMMAND) {
        const matched = `${t(processLabels.command)} - ${t('包含')}：${model.matchPattern}`;
        return model.excludePattern ? `${matched}；${t('排除')}：${model.excludePattern}` : matched;
      }
      if (model.kind === ProcessSelectorDisplayKindEnum.PID_FILE)
        return `${t(processLabels.pid_file)}：${model.pidPath}`;
      if (model.kind === ProcessSelectorDisplayKindEnum.PID) return `${t(processLabels.pid)}：${model.pids}`;
      return '--';
    });

    return { display, expanded, text, t };
  },
  render() {
    const model = this.display;
    if (model.kind !== ProcessSelectorDisplayKindEnum.HOSTS) {
      return (
        <span
          class={['collection-target-process-text', { 'is-tag': this.tag }]}
          title={this.text}
        >
          {this.text}
        </span>
      );
    }

    const groups = model.groups;
    const visibleGroups = this.expanded ? groups : groups.slice(0, 1);
    const processCount = groups.reduce((count, group) => count + group.pids.length, 0);
    return (
      <div class='collection-target-process'>
        <div class='collection-target-process-heading'>
          <span>
            {this.t('已选择 {processCount} 个进程，分布在 {hostCount} 台主机', {
              processCount,
              hostCount: groups.length,
            })}
          </span>
          {(groups.length > 1 || this.expanded) && (
            <Button
              class='collection-target-process-toggle'
              aria-expanded={this.expanded}
              theme='primary'
              text
              onClick={() => {
                this.expanded = !this.expanded;
              }}
            >
              {this.t(this.expanded ? '收起' : '展开全部')}
            </Button>
          )}
        </div>
        <ul
          class='collection-target-process-hosts'
          aria-busy={this.hostLoading}
        >
          {this.hostLoading ? (
            <li>
              <CollectionInlineLoading />
            </li>
          ) : (
            visibleGroups.map(({ hostId, ip, pids }) => {
              const label = this.t('{host}（PID: {pids}）', {
                host: ip || this.t('主机 ID：{id}（IP 暂不可用）', { id: hostId }),
                pids: pids.join(', '),
              });
              return <li key={hostId}>{label}</li>;
            })
          )}
        </ul>
      </div>
    );
  },
});
