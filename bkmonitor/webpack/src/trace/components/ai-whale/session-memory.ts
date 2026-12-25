import { getSessionBizId } from './chat-client';

interface LastSession {
  code: string;
  pendingMessageId?: string;
}

/** 标签页之间独立定位。只记录编号，消息与访问权限始终由当前账号的历史接口确认。 */
export const createSessionMemory = (bizId: null | number) => {
  const user = window.username || window.user_name;
  const key = user && bizId !== null ? `monitor-ai-whale:last-session:${bizId}:${user}` : '';
  const read = (): LastSession | undefined => {
    if (!key) return;
    try {
      const value = window.sessionStorage.getItem(key);
      if (!value) return;
      const saved = JSON.parse(value);
      if (typeof saved?.code === 'string' && getSessionBizId(saved.code) === bizId) {
        return {
          code: saved.code,
          pendingMessageId: typeof saved.pendingMessageId === 'string' ? saved.pendingMessageId : undefined,
        };
      }
    } catch {
      // 浏览器禁用存储或记录损坏时，仍可使用服务端会话列表。
    }
  };
  const save = (code: string, pendingMessageId?: string) => {
    if (!key || getSessionBizId(code) !== bizId) return;
    try {
      window.sessionStorage.setItem(key, JSON.stringify({ code, pendingMessageId }));
    } catch {
      // 存储配额不足不能阻塞会话切换或发送。
    }
  };
  const forget = (code: string) => {
    if (read()?.code !== code) return;
    try {
      window.sessionStorage.removeItem(key);
    } catch {
      // 下次恢复还会校验会话是否可用。
    }
  };
  return { read, save, forget };
};
