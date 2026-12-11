import { listGlobalConfig } from 'monitor-api/modules/model';

interface AccessContext {
  bizId: number;
  key: string;
  users: string[];
}

/** basic 上下文返回字符串，部分宿主提供布尔值。未下发开关时保持关闭。 */
export const getAiWhaleAccessContext = (bizId: number | string): AccessContext | null => {
  if (window.enable_ai_assistant !== true && window.enable_ai_assistant !== 'true') return null;
  if (typeof bizId !== 'number' && !(typeof bizId === 'string' && /^-?\d+$/.test(bizId.trim()))) return null;
  const id = Number(bizId);
  if (!Number.isSafeInteger(id) || id === 0 || id === -1) return null;
  const users = [window.username, window.user_name].filter(Boolean);
  return { bizId: id, key: JSON.stringify([id, ...users]), users };
};

async function readList(key: 'AI_BIZ_LIST' | 'AI_USER_LIST', bizId: number): Promise<string[]> {
  const rows = await listGlobalConfig({ key, bk_biz_id: bizId }, { reject403: true, needMessage: false });
  if (Array.isArray(rows) && rows.length === 0) return [];
  if (!Array.isArray(rows) || rows.length !== 1 || rows[0]?.key !== key) throw new Error('Invalid AI access configuration');
  const value = rows[0].value;
  const list: unknown = typeof value === 'string' ? JSON.parse(value) : value;
  if (!Array.isArray(list)) throw new Error('Invalid AI access list');
  return list.map((item: unknown) => {
    if (typeof item === 'string' && (key === 'AI_USER_LIST' ? !!item : /^-?\d+$/.test(item))) return item;
    if (key === 'AI_BIZ_LIST' && typeof item === 'number' && Number.isSafeInteger(item)) return String(item);
    throw new Error('Invalid AI access list item');
  });
}

let cached: { key: string; result: Promise<boolean> } | undefined;

/** 同一页面的按钮和调用入口共用名单结果。请求失败不能当作空名单，下次准入时重试。 */
export const resolveAiWhaleAccess = (context: AccessContext | null): Promise<boolean> => {
  if (!context) return Promise.resolve(false);
  if (cached?.key === context.key) return cached.result;
  const { bizId, key, users } = context;
  const result: Promise<boolean> = Promise.all([readList('AI_BIZ_LIST', bizId), readList('AI_USER_LIST', bizId)])
    .then(([businesses, usernames]) =>
      (!businesses.length && !usernames.length) ||
      businesses.some(value => Number(value) === bizId) ||
      usernames.some(value => users.includes(value))
    )
    .catch(() => {
      if (cached?.result === result) cached = undefined;
      return false;
    });
  cached = { key, result };
  return result;
};
