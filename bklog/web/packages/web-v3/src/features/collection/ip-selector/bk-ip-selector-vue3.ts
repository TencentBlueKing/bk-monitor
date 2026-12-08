import { h, type Ref, type SetupContext, type ComponentOptions, type VNodeRef } from 'vue';
import createIpSelector from '@blueking/ip-selector/dist/vue3.x';

/**
 * Official Vue3 factory wrapper.
 * 现状：SDK 的 vue3.x 入口内部仍 `new Vue2()` 挂到 rootRef（见 dist/vue3.x.js），
 * 因此业务侧必须同步挂载，不能对 LogIpSelector 做动态 import/按需挂载。
 * 后续：替换为真正的 Vue3 IP 选择器（无内嵌 Vue2 子应用）后，可恢复弹窗级懒加载。
 */
export default (options: Record<string, unknown>) => {
  const definition = createIpSelector(options);
  const sdkSetup = definition.setup!;
  return {
    ...definition,
    compatConfig: { ...definition.compatConfig, MODE: 3 },
    setup(props: Record<string, unknown>, context: SetupContext) {
      const state = sdkSetup(props, context) as { rootRef: Ref<HTMLElement | null>; app: unknown };
      // String refs through the compatibility runtime do not reliably update the SDK's closed-over ref.
      // A callback ref fills the official ref before its existing mounted hook executes.
      return { ...state, mountRoot: (element: HTMLElement | null) => { state.rootRef.value = element; } };
    },
    render(this: { mode?: string; mountRoot: VNodeRef }) {
      return h('div', {
        role: 'bk-ip-selector',
        ref: this.mountRoot,
        style: { height: this.mode === 'dialog' ? 'auto' : 'inherit' },
      });
    },
  } satisfies ComponentOptions;
};
