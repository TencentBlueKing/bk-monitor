import { h, type Ref, type SetupContext, type ComponentOptions } from 'vue';
import createIpSelector from '@blueking/ip-selector/dist/vue3.x';

type IpSelectorSdkState = {
  rootRef: Ref<HTMLElement | null>;
  app: { $el?: Node | null } | null;
};

/**
 * Official Vue3 factory wrapper.
 *
 * SDK `vue3.x` 内部仍 `new Vue2()`，并在 onMounted 里执行 `rootRef.value.appendChild(app.$el)`。
 * 生产构建 + compat / 类组件 TSX 路径下，Options `render` 的 `this.mountRoot` 回调 ref
 * 经常晚于（甚至赶不上）SDK onMounted，导致线上 appendChild 空引用；本地 dev 时序碰巧可用。
 *
 * 策略：
 * 1. sdkSetup 返回后立刻用占位 DOM 填好 rootRef，保证 SDK onMounted 不崩
 * 2. setup 直接返回渲染函数（闭包 callback ref），不依赖 Options `this.mountRoot`
 * 3. 真实宿主节点就绪后，把 Vue2 `$el` 从占位节点挪到宿主
 */
export default (options: Record<string, unknown>) => {
  const definition = createIpSelector(options);
  const sdkSetup = definition.setup!;
  const { render: _sdkRender, ...definitionWithoutRender } = definition;

  return {
    ...definitionWithoutRender,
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
        // 生产/测试环境勿依赖 instanceof HTMLElement（跨 realm / 无 DOM 原型时会误判）
        if (!element || element.nodeType !== 1 || typeof (element as HTMLElement).appendChild !== 'function') {
          return;
        }
        relocateVue2App(element as HTMLElement);
      };

      // setup 返回渲染函数：callback ref 走闭包，避开生产态 Options this 绑定问题
      return () =>
        h('div', {
          role: 'bk-ip-selector',
          ref: mountRoot,
          style: {
            height: props.mode === 'dialog' ? 'auto' : 'inherit',
          },
        });
    },
  } satisfies ComponentOptions;
};
