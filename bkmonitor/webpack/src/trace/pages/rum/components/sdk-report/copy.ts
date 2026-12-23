import { Message } from 'bkui-vue';
import { copyText } from 'monitor-common/utils';

export function copyAccessText(text: string) {
  let copied = false;
  try {
    // 接口未返回可用的值时保留剪贴板原内容，并提供失败反馈。
    if (text) copied = copyText(text, undefined);
  } catch {
    // 某些浏览器会直接拒绝复制，避免同时提示成功和失败。
  }
  Message({
    theme: copied ? 'success' : 'error',
    message: copied ? window.i18n.t('复制成功') : window.i18n.t('复制失败'),
  });
}
