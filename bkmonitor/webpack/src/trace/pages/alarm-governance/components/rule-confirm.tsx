import { type ComponentPublicInstance, type HTMLAttributes, type PropType, computed, defineComponent, useTemplateRef, watch } from 'vue';

import { Button, Switcher } from 'bkui-vue';
import { useI18n } from 'vue-i18n';
import { useTippy } from 'vue-tippy';

import { usePopupTrigger } from '../hooks/use-popup-trigger';

import type { Rule } from '../typings';

export default defineComponent({
  name: 'GovernanceRuleConfirm',
  props: {
    action: { type: String as PropType<'remove' | 'toggle'>, required: true },
    row: { type: Object as PropType<Rule>, required: true },
    disabled: Boolean,
  },
  emits: { confirm: () => true },
  setup(props, { emit }) {
    const { t } = useI18n();
    const control = useTemplateRef<ComponentPublicInstance>('control');
    const panel = useTemplateRef<HTMLElement>('panel');
    const cancel = useTemplateRef<ComponentPublicInstance>('cancel');
    const trigger = usePopupTrigger(panel, close);
    const message = computed(() => {
      if (props.action === 'remove')
        return { title: t('确定删除该规则？'), content: t('删除后无法恢复，请谨慎操作！'), label: t('删除') };
      return props.row.enabled
        ? { title: t('确定停用该规则？'), content: t('停用后马上失效，将离开告警治理队列。'), label: t('停用') }
        : { title: t('确定启用该规则？'), content: t('启用后马上生效，进入告警治理队列。'), label: t('启用') };
    });

    function close() {
      trigger.value = undefined;
    }
    function toggle() {
      // Switcher 会拦截点击，统一从 beforeChange 接管鼠标和键盘操作。回读成功前保持原开关值。
      if (!props.disabled) trigger.value = trigger.value ? undefined : control.value?.$el;
      return false;
    }
    function finish(confirmed: boolean) {
      const button = trigger.value;
      close();
      if (!button?.isConnected || props.disabled) return;
      if (confirmed) emit('confirm');
      else button.focus({ preventScroll: true });
    }
    // 表格只为打开的气泡创建定位实例。关闭、换行或卸载时释放滚动和窗口监听。
    watch(trigger, (button, _, cleanup) => {
      if (!button || !panel.value) return;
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
        // 默认聚焦取消，避免连续按回车直接执行删除。
        onMount: () => cancel.value?.$el.focus({ preventScroll: true }),
      });
      cleanup(tip.destroy);
      tip.show();
    }, { flush: 'post' });
    watch([() => props.row, () => props.disabled, () => props.action], close);
    return { t, message, trigger, toggle, finish, close };
  },
  render() {
    const { action, row, disabled, message, trigger, t } = this;
    const remove = action === 'remove';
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
            theme='primary'
          />
        )}
        {trigger && (
          <div style='display:none'>
            <div
              ref='panel'
              class='ag-confirm-panel'
              aria-label={message.title}
              aria-description={message.content}
              role='alertdialog'
              onFocusout={event => {
                const next = event.relatedTarget;
                if (next instanceof Node && next !== trigger && !(event.currentTarget as HTMLElement).contains(next)) this.close();
              }}
            >
              <i class={['ag-confirm-icon', { 'is-danger': remove }]} aria-hidden='true' />
              <div>
                <div class='ag-confirm-title'>{message.title}</div>
                <div>{message.content}</div>
              </div>
              <div class='ag-confirm-footer'>
                <Button theme='primary' onClick={() => this.finish(true)}>
                  {message.label}
                </Button>
                <Button ref='cancel' onClick={() => this.finish(false)}>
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
