import { h, type Ref, type SetupContext, type ComponentOptions, type VNodeRef } from 'vue';
import createIpSelector from '@blueking/ip-selector/dist/vue3.x';

type IpSelectorSdkState = {
  rootRef: Ref<HTMLElement | null>;
  app: { $el?: Node | null } | null;
};

/**
 * Official Vue3 factory wrapper.
 *
 * SDK `vue3.x` 内部仍 `new Vue2()`，并在 onMounted 里执行 `rootRef.value.appendChild(app.$el)`。
 *
 * 生产问题两层：
 * 1. rootRef 未就绪 → appendChild 空引用：sdkSetup 后立刻预填占位 DOM
 * 2. setup 若直接返回渲染函数，类组件 TSX（Vue2 `_c`）在生产态可能解析不到组件 →
 *    getTagNamespace(undefined).toLowerCase：setup 仍返回状态对象，保留 Options render
 */
export default (options: Record<string, unknown>) => {
  const definition = createIpSelector(options);
  const sdkSetup = definition.setup!;

  return {
    ...definition,
    name: definition.name || 'bk-ip-selector',
    compatConfig: { ...definition.compatConfig, MODE: 3 },
    setup(props: Record<string, unknown>, context: SetupContext) {
      const state = sdkSetup(props, context) as IpSelectorSdkState;

      // 在 SDK onMounted 触发前预填，避免生产环境 rootRef 仍为 undefined。
      const placeholder =
        typeof document !== 'undefined' ? document.createElement('div') : null;
      if (placeholder) {
        placeholder.setAttribute('data-bk-ip-selector-placeholder', '');
        state.rootRef.value = placeholder;
      }

      const relocateVue2App = (host: HTMLElement) => {
        const appEl = state.app?.$el ?? null;
        if (!appEl) {
          state.rootRef.value = host;
          return;
        }
        if (appEl.parentNode !== host) {
          host.appendChild(appEl);
        }
        state.rootRef.value = host;
      };

      const mountRoot = (element: Element | null) => {
        // 勿依赖 instanceof HTMLElement（跨 realm / 无 DOM 原型时会误判）
        if (!element || element.nodeType !== 1 || typeof (element as HTMLElement).appendChild !== 'function') {
          return;
        }
        relocateVue2App(element as HTMLElement);
      };

      // 必须返回状态对象（不能只返回 render 函数），否则生产态 Vue2 `_c` 解析会得到 undefined tag
      return {
        ...state,
        mountRoot,
        hostMode: () => props.mode,
      };
    },
    render(this: { mode?: string; mountRoot: VNodeRef; hostMode?: () => unknown }) {
      const mode = typeof this.hostMode === 'function' ? this.hostMode() : this.mode;
      return h('div', {
        role: 'bk-ip-selector',
        ref: this.mountRoot,
        style: {
          height: mode === 'dialog' ? 'auto' : 'inherit',
        },
      });
    },
  } satisfies ComponentOptions;
};
