import type { IUserMessage } from '@blueking/chat-helper';
import type { TagSchema } from '@blueking/chat-x';

const DIAGNOSIS_REFERENCE = 'diagnosis-reference';
type MessageProperty = NonNullable<IUserMessage['property']>;

// 输入编辑器和 UserMessage 共用字符串形式的 TagSchema 图标。只编码本地固定图形。
const icon = (path: string) =>
  'data:image/svg+xml,' +
  encodeURIComponent(
    `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="none" stroke="#3a84ff" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"><path d="${path}"/></svg>`
  );

const panelIcons = new Map([
  ['summary', icon('M6 2h6l4 4v10a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2ZM11 2v5h5M7.5 10.5h5M7.5 14h3')],
  ['suggestion', icon('M7 14c0-2-3-2.8-3-6a6 6 0 1 1 12 0c0 3.2-3 4-3 6H7ZM8 17.5h4M8 8.5l2 2 2-2M10 10.5V14')],
  ['trace_analysis', icon('M2 3h8v3H2ZM7 9h10v3H7ZM7 15h7v3H7ZM4 6v10.5h3M4 10.5h3')],
]);

const referenceIcon = (value: string) => {
  try {
    return panelIcons.get(JSON.parse(value)?.panel);
  } catch {
    // 引用缺少结构化信息时沿用 chat-x 默认图标。
    return undefined;
  }
};

/** 只在展示时补齐卡片未提供的图标。编辑器会回传展示文档，提交时移除本地补入的图形。 */
export const diagnosisIcons = (doc: TagSchema, mode: 'display' | 'submit'): TagSchema => {
  let changed = false;
  const result = doc.map(line =>
    line.map(node => {
      if (node.type !== 'tag' || node.data.type !== DIAGNOSIS_REFERENCE) return node;
      const { data } = node;
      if (mode === 'display' && data.icon) return node;
      const fallback = referenceIcon(data.value);
      if (!fallback || (mode === 'submit' && data.icon !== fallback)) return node;
      changed = true;
      return { ...node, data: { ...data, icon: mode === 'display' ? fallback : '' } };
    })
  );
  return changed ? result : doc;
};

/**
 * chat-x 已将标签的可见文字写入 content。诊断引用只参与展示，不能作为资源交给执行端鉴权。
 * 每次编辑都用本次草稿重新生成这两个字段，避免删掉的卡片或资源在重新打开会话时出现。
 */
export const buildInputProperty = (schema?: TagSchema, base: MessageProperty = {}): IUserMessage['property'] => {
  const { docSchema: _doc, extra: previous, ...rest } = base;
  const { diagnosisDraft: _draft, ...extra } = previous ?? {};
  const property: MessageProperty = rest;
  if (schema?.some(line => line.some(node => node.type === 'tag' && node.data.type === DIAGNOSIS_REFERENCE))) {
    extra.diagnosisDraft = diagnosisIcons(schema, 'submit');
    const resources = schema
      .map(line => line.filter(node => node.type === 'tag' && node.data.type !== DIAGNOSIS_REFERENCE))
      .filter(line => line.length);
    if (resources.length) property.docSchema = resources;
  } else if (schema?.some(line => line.some(node => node.type === 'tag'))) {
    property.docSchema = schema.filter(line => line.length);
  }
  if (Object.keys(extra).length) property.extra = extra;
  return Object.keys(property).length ? property : undefined;
};

/** 展示和编辑都使用原文档。只从消息本身恢复，避免把不同会话中内容相同的引用串在一起。 */
export const readDiagnosisDraft = (property?: MessageProperty): TagSchema | undefined => {
  const draft = property?.extra?.diagnosisDraft;
  if (!Array.isArray(draft) || !draft.every(line => Array.isArray(line) && line.every(node =>
    node?.type === 'text'
      ? typeof node.text === 'string'
      : node?.type === 'tag' && typeof node.data?.type === 'string' &&
        typeof node.data.label === 'string' && typeof node.data.value === 'string'
  ))) return undefined;
  return diagnosisIcons(draft, 'display');
};
