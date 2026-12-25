export const RUM_CHECK_MINUTES = 15;

/** 上报根地址可以包含网关前缀。SDK 会自行追加 /v1/rum。 */
export function getCollectorRoot(value?: string) {
  if (typeof value !== 'string') return '';
  const root = value.trim();
  if (!root || /[?#'\s]/.test(root)) return '';
  try {
    const url = new URL(root);
    if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password) return '';
    return url.href.replace(/\/+$/, '').replace(/\/v1\/rum$/, '').replace(/\/+$/, '');
  } catch {
    return '';
  }
}

