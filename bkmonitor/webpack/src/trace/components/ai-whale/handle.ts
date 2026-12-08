import type { AiWhaleHandle, AiWhaleInstance } from 'monitor-pc/components/ai-whale/types';

/** 主站提供的小鲸：子应用经 weweb 数据拿到，与主站同页的组件读全局变量 */
export const getHostAiWhale = () => window.__BK_WEWEB_DATA__?.aiWhale || window.__MONITOR_AI_WHALE__;

let local: null | { el: HTMLElement; whale: Promise<AiWhaleInstance> } = null;

/** 没有主站小鲸时（独立访问、分享页等）在当前应用内挂载一个 */
const mountLocalWhale = () => {
  // 子应用卸载后节点会脱离页面，需要重新挂载
  if (local?.el.isConnected) return local.whale;
  local?.whale.then(whale => whale.unmount());
  const el = document.createElement('div');
  document.body.appendChild(el);
  const whale = import('./mount-ai-whale').then(({ mountAiWhale }) =>
    mountAiWhale(el, { getBizId: () => window.cc_biz_id || window.bk_biz_id })
  );
  local = { el, whale };
  return whale;
};

export const getAiWhale = (): Promise<AiWhaleHandle> => {
  const host = getHostAiWhale();
  return host ? Promise.resolve(host) : mountLocalWhale();
};

/** 已有的小鲸实例；应用内还没挂载时返回 null，不触发挂载 */
export const getExistingAiWhale = (): null | Promise<AiWhaleHandle> => {
  const host = getHostAiWhale();
  if (host) return Promise.resolve(host);
  return local?.el.isConnected ? local.whale : null;
};