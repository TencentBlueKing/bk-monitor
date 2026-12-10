/**
 * 主站持有的唯一小鲸实例的代理：首次使用时才加载打包好的 Vue3 库，加载前的调用按顺序补上。
 * 子应用通过 __BK_WEWEB_DATA__.aiWhale、同页的 Vue3 组件通过 window.__MONITOR_AI_WHALE__ 调用它，
 * 会话数据只有这一份。
 */
import aiWhaleStore from '../../store/modules/ai-whale';
import store from '../../store/store';
// 快捷指令文案要在库加载前用主站的 i18n 初始化
import './types';

import type {
  AiWhaleDockHandle,
  AiWhaleHandle,
  AiWhaleInstance,
  AiWhaleSidebarHandle,
  AiWhaleSidebarTarget,
} from './types';

import './ai-whale-bridge.scss';

/** 外链版和被其他平台嵌入时不提供小鲸 */
const available = process.env.APP !== 'external' && !window.__POWERED_BY_BK_WEWEB__;

let instance: AiWhaleInstance | null = null;
let loading: null | Promise<AiWhaleInstance | null> = null;
let entryEnabled = false;
let entryVersion = 0;
const entryListeners = new Set<(enabled: boolean) => void>();
let getRouteName = () => '';
/** 侧边栏只记最后一次注册的位置，小鲸加载完再交给它，不为此提前加载小鲸 */
let sidebar: null | { registration: AiWhaleSidebarHandle | null; target: AiWhaleSidebarTarget } = null;

const createInstance = async () => {
  if (process.env.APP !== 'external') {
    await import(/* webpackChunkName: "AiWhale" */ '@blueking/apm-vue3-for-vue2/index.css');
    // 库内的 i18n 初始化会覆盖 window.i18n，加载完换回主站的
    const hostI18n = window.i18n;
    const { mountAiWhale } = await import(
      /* webpackChunkName: "AiWhale" */ '@blueking/apm-vue3-for-vue2/ai-whale'
    ).finally(() => {
      window.i18n = hostI18n;
    });
    const el = document.createElement('div');
    document.body.appendChild(el);
    return mountAiWhale(el, {
      entryEnabled: entryEnabled && aiWhaleStore.enableAiAssistant,
      getBizId: () => store.getters.bizId || window.cc_biz_id,
      getRouteName: () => getRouteName(),
      onVisibleChange: visible => aiWhaleStore.setShowAIBlueking(visible),
    });
  }
  return null;
};

const load = () => {
  loading ||= createInstance().then(
    whale => {
      instance = whale;
      if (whale && sidebar && !sidebar.registration) sidebar.registration = whale.registerSidebar(sidebar.target);
      return whale;
    },
    error => {
      loading = null;
      throw error;
    }
  );
  return loading;
};

const run = (task: (whale: AiWhaleInstance) => void) => {
  if (!available || !entryEnabled || !aiWhaleStore.enableAiAssistant) return;
  const version = entryVersion;
  if (instance) {
    task(instance);
    return;
  }
  load()
    .then(whale => {
      if (whale && version === entryVersion && entryEnabled && aiWhaleStore.enableAiAssistant) task(whale);
    })
    .catch(error => console.error(error));
};

const aiWhale: AiWhaleHandle = {
  close: () => instance?.close(),
  dock: options => {
    let handle: AiWhaleDockHandle | null = null;
    let cancelled = false;
    run(whale => {
      if (!cancelled) handle = whale.dock(options);
    });
    return {
      undock: () => {
        cancelled = true;
        handle?.undock();
      },
    };
  },
  diagnoseAlert: options => run(whale => whale.diagnoseAlert(options)),
  open: () => run(whale => whale.open()),
  registerSidebar: target => {
    const entry = { registration: instance?.registerSidebar(target) ?? null, target };
    sidebar = entry;
    return {
      unregister: () => {
        entry.registration?.unregister();
        if (sidebar === entry) sidebar = null;
      },
    };
  },
  sendMessage: content => run(whale => whale.sendMessage(content)),
  sendShortcut: shortcut => run(whale => whale.sendShortcut(shortcut)),
  subscribeEntryEnabled: listener => {
    listener(entryEnabled);
    entryListeners.add(listener);
    return () => entryListeners.delete(listener);
  },
  toggle: () => run(whale => whale.toggle()),
};

/** 传给子应用的调用入口；当前环境不提供小鲸时为空 */
export const getAiWhaleHandle = () => (available ? aiWhale : undefined);

/** 小鲸入口出现或收起时调用；出现后在空闲时预加载，划词弹窗才能生效 */
export const setAiWhaleEntryEnabled = (enabled: boolean) => {
  if (entryEnabled !== enabled) {
    entryEnabled = enabled;
    entryVersion += 1;
    for (const listener of entryListeners) listener(enabled);
  }
  if (instance) {
    instance.setEntryEnabled(enabled);
    return;
  }
  if (!enabled) return;
  window.requestIdleCallback(() => {
    if (entryEnabled) run(whale => whale.setEntryEnabled(entryEnabled));
  });
};

export const setAiWhaleRouteNameGetter = (getter: () => string) => {
  getRouteName = getter;
};

if (available) window.__MONITOR_AI_WHALE__ = aiWhale;

store.watch(
  (_state, getters) => getters.bizId,
  () => instance?.reset()
);

export default aiWhale;