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
import {
  type ComponentPublicInstance,
  type HTMLAttributes,
  type PropType,
  computed,
  defineComponent,
  useTemplateRef,
  watch,
} from 'vue';

import { Button, Switcher } from 'bkui-vue';
import { useI18n } from 'vue-i18n';
import { useTippy } from 'vue-tippy';

import { usePopupTrigger } from '../hooks/use-popup-trigger';

import type { Rule } from '../typings';

import './rule-confirm.scss';

export default defineComponent({
  name: 'GovernanceRuleConfirm',
  props: {
    /** 待确认的操作类型：remove 删除、toggle 启停切换 */
    action: { type: String as PropType<'remove' | 'toggle'>, required: true },
    /** 当前行规则数据，用于按启用状态生成启停确认文案 */
    row: { type: Object as PropType<Rule>, required: true },
    /** 是否禁用交互，禁用时不弹出确认面板 */
    disabled: Boolean,
  },
  emits: {
    /** 用户确认操作（无载荷），校验器始终放行 */
    confirm: () => true,
  },
  setup(props, { emit }) {
    const { t } = useI18n();
    /** 确认面板触发控件（按钮或开关）的实例引用 */
    const control = useTemplateRef<ComponentPublicInstance>('control');
    /** 确认面板 DOM 引用，作为气泡内容 */
    const panel = useTemplateRef<HTMLElement>('panel');
    /** 取消按钮实例引用，用于气泡打开时默认聚焦 */
    const cancel = useTemplateRef<ComponentPublicInstance>('cancel');
    /** 当前作为气泡定位基准的触发元素，为空表示气泡关闭 */
    const trigger = usePopupTrigger(panel, close);
    /** 当前确认气泡实例的根元素，包含内容面板与 Tippy 外壳 */
    let popup: HTMLElement | undefined;
    /** 按操作类型与规则启用状态计算的确认文案（标题、内容、按钮） */
    const message = computed(() => {
      if (props.action === 'remove')
        return { title: t('确定删除该规则？'), content: t('删除后无法恢复，请谨慎操作！'), label: t('删除') };
      return props.row.enabled
        ? { title: t('确定停用该规则？'), content: t('停用后马上失效，将离开告警治理队列。'), label: t('停用') }
        : { title: t('确定启用该规则？'), content: t('启用后马上生效，进入告警治理队列。'), label: t('启用') };
    });

    /**
     * 关闭确认面板
     * @description 清空触发元素引用，由 trigger 监听清理气泡定位实例
     */
    function close() {
      trigger.value = undefined;
    }
    /**
     * 处理确认气泡的焦点离开事件
     * @description 焦点移至当前气泡外壳、内容或触发器时保持打开，仅移至外部节点时关闭
     * @param {FocusEvent} event - 失焦事件，通过 relatedTarget 获取下一个焦点目标
     */
    function focusout(event: FocusEvent) {
      /** 失焦后的焦点目标；为空时不主动关闭气泡 */
      const next = event.relatedTarget;
      /** 当前实例的完整焦点边界；实例尚未创建时回退到内容面板 */
      const boundary = popup ?? panel.value;
      if (next instanceof Node && next !== trigger.value && !boundary?.contains(next)) close();
    }
    /**
     * 切换确认面板的打开状态
     * @description 接管开关的鼠标与键盘操作，禁用时不响应；回读成功前保持原开关值
     * @returns {boolean} 始终返回 false，阻止开关组件自身变更
     */
    function toggle() {
      // Switcher 会拦截点击，统一从 beforeChange 接管鼠标和键盘操作。回读成功前保持原开关值。
      if (!props.disabled) trigger.value = trigger.value ? undefined : control.value?.$el;
      return false;
    }
    /**
     * 确认或取消本次操作并关闭面板
     * @description 先关闭面板；触发元素已卸载或操作被禁用时直接返回，取消时把焦点还给触发元素
     * @param {boolean} confirmed - 用户是否确认执行操作
     */
    function finish(confirmed: boolean) {
      /** 关闭面板前记录的触发元素，用于判断其是否仍在文档中 */
      const button = trigger.value;
      close();
      if (!button?.isConnected || props.disabled) return;
      if (confirmed) emit('confirm');
      else button.focus({ preventScroll: true });
    }
    // 表格只为打开的气泡创建定位实例；关闭、切换行或卸载时释放滚动和窗口监听。
    watch(
      trigger,
      (button, _, cleanup) => {
        if (!button || !panel.value) return;
        /** 当前触发元素对应的气泡定位实例 */
        const tip = useTippy(button, {
          content: () => panel.value,
          appendTo: () => document.body,
          trigger: 'manual',
          interactive: true,
          hideOnClick: false,
          role: 'presentation',
          theme: 'light common-monitor padding-0 ag-rule-confirm',
          placement: 'bottom-start',
          // 设计稿箭头中心距起始边 34px。靠右翻转为 end 对齐时，水平偏移也要反向。
          offset: ({ placement, reference }) => {
            const shift = reference.width / 2 - 34;
            return [placement.endsWith('end') ? -shift : shift, 8];
          },
          arrow: true,
          duration: 0,
          zIndex: 3000,
          /** 保存当前实例的根元素，用于识别内容面板及外壳内的焦点 */
          onCreate: instance => {
            popup = instance.popper;
          },
          /** 实例销毁时清空根元素引用，避免后续焦点判断使用已销毁的弹层 */
          onDestroy: () => {
            popup = undefined;
          },
          // 默认聚焦取消，避免连续按回车直接执行删除。
          onMount: () => cancel.value?.$el.focus({ preventScroll: true }),
        });
        cleanup(tip.destroy);
        tip.show();
      },
      { flush: 'post' }
    );
    watch([() => props.row, () => props.disabled, () => props.action], close);
    return { t, message, trigger, toggle, finish, close, focusout };
  },
  render() {
    const { action, row, disabled, message, trigger, t } = this;
    /** 当前是否为删除操作 */
    const remove = action === 'remove';
    /** 开关控件的无障碍与键盘交互属性（空格键触发确认） */
    const switchAttrs = {
      role: 'switch',
      'aria-label': t('是否启用'),
      'aria-checked': row.enabled,
      'aria-disabled': disabled,
      tabindex: disabled ? -1 : 0,
      onKeydown: event => {
        if (event.key === ' ' && !event.repeat) {
          event.preventDefault();
          this.toggle();
        }
      },
    } satisfies HTMLAttributes;
    return (
      <>
        {remove ? (
          <Button
            ref='control'
            aria-expanded={!!trigger}
            aria-haspopup='dialog'
            disabled={disabled}
            theme='primary'
            text
            onClick={this.toggle}
          >
            {message.label}
          </Button>
        ) : (
          <Switcher
            {...switchAttrs}
            ref='control'
            aria-expanded={!!trigger}
            aria-haspopup='dialog'
            beforeChange={this.toggle}
            disabled={disabled}
            modelValue={row.enabled}
            size='small'
            theme='primary'
          />
        )}
        {trigger && (
          <div style='display:none'>
            <div
              ref='panel'
              class='ag-confirm-panel'
              aria-description={message.content}
              aria-label={message.title}
              role='alertdialog'
              onFocusout={this.focusout}
            >
              <i
                class={['icon-monitor', 'icon-warning', 'ag-confirm-icon', { 'is-danger': remove }]}
                aria-hidden='true'
              />
              <div>
                <div class='ag-confirm-title'>{message.title}</div>
                <div>{message.content}</div>
              </div>
              <div class='ag-confirm-footer'>
                <Button
                  theme='primary'
                  onClick={() => this.finish(true)}
                >
                  {message.label}
                </Button>
                <Button
                  ref='cancel'
                  onClick={() => this.finish(false)}
                >
                  {t('取消')}
                </Button>
              </div>
            </div>
          </div>
        )}
      </>
    );
  },
});
