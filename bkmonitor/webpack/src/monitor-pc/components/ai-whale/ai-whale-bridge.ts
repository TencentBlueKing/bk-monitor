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
/**
 * 主站持有的唯一小鲸实例的代理：首次使用时才加载打包好的 Vue3 库，加载前的调用按顺序补上。
 * 子应用通过 __BK_WEWEB_DATA__.aiWhale、同页的 Vue3 组件通过 window.__MONITOR_AI_WHALE__ 调用它，
 * 会话数据只有这一份。
 */
import { fetchRobotInfo } from 'monitor-api/modules/commons';

import aiWhaleStore from '../../store/modules/ai-whale';
import store from '../../store/store';
// 快捷指令文案要在库加载前用主站的 i18n 初始化
import './types';

import type {
  AiWhaleAgentInfo,
  AiWhaleDockHandle,
  AiWhaleEventListener,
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
const eventListeners = new Set<AiWhaleEventListener>();
const enabled = () => available && entryEnabled && aiWhaleStore.enableAiAssistant;
const publish: AiWhaleEventListener = event => {
  if (!enabled()) return;
  for (const listener of eventListeners) {
    try {
      listener(event);
    } catch {
      // 一个子应用的回调失败不能阻断共享会话或其余订阅者。
    }
  }
};
let getRouteName = () => '';
const getBizId = () => store.getters.bizId || window.cc_biz_id;

// 接口会记录告警拉取时间。同一业务复用请求和成功结果（含空配置），失败后等下次打开再重试。
let assistantLinkRequest: null | Promise<string> = null;
const loadAssistantLink = async () => {
  if (!enabled()) return;
  const version = entryVersion;
  if (!assistantLinkRequest) {
    const request: Promise<string> = fetchRobotInfo({ bk_biz_id: getBizId() }, { needMessage: false, reject403: true })
      .then(data => {
        const links: { icon_name?: string; link?: string }[] = Array.isArray(data?.link) ? data.link : [];
        return links.find(item => item?.icon_name === 'icon-kefu')?.link || '';
      })
      .catch(() => {
        if (assistantLinkRequest === request) assistantLinkRequest = null;
        return '';
      });
    assistantLinkRequest = request;
  }
  const link = await assistantLinkRequest;
  if (link && version === entryVersion && enabled()) instance?.setAssistantLink(link);
};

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
      canToggle: enabled,
      entryEnabled: entryEnabled && aiWhaleStore.enableAiAssistant,
      getBizId,
      getRouteName: () => getRouteName(),
      onEvent: publish,
      onVisibleChange: visible => {
        aiWhaleStore.setShowAIBlueking(visible);
        if (visible) void loadAssistantLink();
      },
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

const run = async (task: (whale: AiWhaleInstance) => Promise<void> | void) => {
  if (!enabled()) return;
  const version = entryVersion;
  try {
    const whale = instance || (await load());
    if (whale && version === entryVersion && enabled()) await task(whale);
  } catch {
    if (version === entryVersion) {
      publish({ type: 'sdk-error', action: 'init', source: 'business', bizId: null, sessionCode: '' });
    }
  }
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
  open: options => run(whale => whale.open(options)),
  subscribe: listener => {
    eventListeners.add(listener);
    return () => eventListeners.delete(listener);
  },
  registerSelectionAction: action => {
    let unregister: (() => void) | undefined;
    let cancelled = false;
    void run(whale => {
      if (!cancelled) unregister = whale.registerSelectionAction(action);
    });
    return () => {
      cancelled = true;
      unregister?.();
    };
  },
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
  selectShortcut: (shortcut, text) => run(whale => whale.selectShortcut(shortcut, text)),
  sendShortcut: (shortcut, text) => run(whale => whale.sendShortcut(shortcut, text)),
  setInputContent: value => run(whale => whale.setInputContent(value)),
  setCiteText: text => run(whale => whale.setCiteText(text)),
  focusInput: () => run(whale => whale.focusInput()),
  stopGeneration: () => run(whale => whale.stopGeneration()),
  addNewSession: options => run(whale => whale.addNewSession(options)),
  switchToSession: code => run(whale => whale.switchToSession(code)),
  updateSessionName: (code, name) => run(whale => whale.updateSessionName(code, name)),
  updateAgentInfo: async () => {
    const version = entryVersion;
    let info: AiWhaleAgentInfo | null = null;
    await run(async whale => {
      info = await whale.updateAgentInfo();
    });
    return enabled() && version === entryVersion ? info : null;
  },
  updatePosition: (x, y) => run(whale => whale.updatePosition(x, y)),
  updateSize: (width, height) => run(whale => whale.updateSize(width, height)),
  updatePositionAndSize: (x, y, width, height) => run(whale => whale.updatePositionAndSize(x, y, width, height)),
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

export const setAiWhaleRouteNameGetter = (getter: () => string = () => '') => {
  getRouteName = getter;
};

if (available) window.__MONITOR_AI_WHALE__ = aiWhale;

store.watch(
  (_state, getters) => getters.bizId,
  () => {
    // 懒加载期间切空间，排队的页面指令不得进入新业务。
    entryVersion += 1;
    if (assistantLinkRequest) {
      assistantLinkRequest = null;
      instance?.setAssistantLink('');
    }
    instance?.reset();
  }
);

export default aiWhale;
