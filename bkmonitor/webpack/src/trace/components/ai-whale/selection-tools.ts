import type { IToolBtn, Message } from '@blueking/chat-x';
import type { AiWhaleMessageFeatures, AiWhaleSelectionAction } from 'monitor-pc/components/ai-whale/types';

export const actionKey = (action: AiWhaleSelectionAction) => `whale-selection-${action.id}`;
const hide = (id: string): IToolBtn => ({ id, hidden: true });
const selection = (action: AiWhaleSelectionAction): IToolBtn => ({
  description: action.name,
  id: actionKey(action),
  name: action.name,
  triggerSelection: true,
});

export interface AgentMessageCapabilities {
  msg_delete?: boolean;
  msg_edit?: boolean;
  msg_rebuild?: boolean;
}

const sides = (config: AiWhaleMessageFeatures['messageCopy'], allowed = true) => ({
  assistant: allowed && (typeof config === 'boolean' ? config : config?.assistant !== false),
  user: allowed && (typeof config === 'boolean' ? config : config?.user !== false),
});

export const resolveMessageFeatures = (
  claw: boolean,
  capabilities: AgentMessageCapabilities,
  settings: AiWhaleMessageFeatures = {}
) => {
  const feedback = settings.messageFeedback;
  return {
    messageCopy: sides(settings.messageCopy),
    messageDelete: sides(settings.messageDelete, !claw && capabilities.msg_delete !== false),
    messageEdit: !claw && capabilities.msg_edit !== false && settings.messageEdit !== false,
    messageFeedback: {
      like: typeof feedback === 'boolean' ? feedback : feedback?.like !== false,
      unlike: typeof feedback === 'boolean' ? feedback : feedback?.unlike !== false,
    },
    messageRebuild: !claw && capabilities.msg_rebuild !== false && settings.messageRebuild !== false,
    messageShare: false,
    sessionFork: false,
    sessionSteer: false,
    fileUpload: false,
    modelSelector: false,
  };
};

// 继续使用组件的默认顺序与图标。只有声明了 features 的容器才接收该属性，避免透传到 DOM。
export const getMessageTools = (
  features: ReturnType<typeof resolveMessageFeatures>,
  actions: AiWhaleSelectionAction[],
  nativeFeatures = false
) => {
  const custom = actions.map(selection);
  if (nativeFeatures) return { features, messageTools: custom };
  const { messageCopy, messageDelete, messageEdit, messageFeedback, messageRebuild } = features;
  const userMessageTools = [
    ...(!messageCopy.user ? [hide('copy')] : []),
    ...(!messageEdit ? [hide('edit')] : []),
    ...(!messageDelete.user ? [hide('delete')] : []),
  ];
  const updateTools = [
    ...(!messageFeedback.like ? [hide('like')] : []),
    ...(!messageFeedback.unlike ? [hide('unlike')] : []),
    ...(!messageDelete.assistant ? [hide('delete')] : []),
  ];
  return {
    messageTools: [
      hide('share'),
      hide('fork'),
      ...(!messageCopy.assistant ? [hide('copy')] : []),
      ...(!messageRebuild ? [hide('rebuild')] : []),
      ...custom,
    ],
    updateTools: updateTools.length ? updateTools : undefined,
    userMessageTools: userMessageTools.length ? userMessageTools : undefined,
  };
};

/** 多选只提取可见文本。注释可嵌套，未闭合时忽略其后的内容。 */
const stripComments = (text: string) => {
  if (!text.includes('<!--')) return text;
  const visible: string[] = [];
  let depth = 0;
  for (let i = 0; i < text.length; i++) {
    if (depth > 0) {
      if (text.startsWith('<!--', i)) {
        depth++;
        i += 3;
      } else if (text.startsWith('-->', i)) {
        depth--;
        i += 2;
      }
      continue;
    }
    visible.push(text[i]);
    // 删除注释后，两侧的文本可能拼成新的起始标记，按输出末尾判断。
    if (text[i] === '-' && visible.slice(-4).join('') === '<!--') {
      visible.length -= 4;
      depth = 1;
    }
  }
  return visible.join('');
};

const visibleText = (value: unknown) => {
  if (typeof value !== 'string') return '';
  const text = value
    .replace(/^[ \t]*(`{3,}|~{3,})[ \t]*(?:generative[_-]ui|bk-monitor-ui|agui-card|json-render)\b[\s\S]*?(?:^[ \t]*\1[ \t]*$|(?![\s\S]))/gim, '')
    .replace(/\[([^\]]*)\]\(#whale-(context|followup)=[^)]+\)/g, (_match, label, kind) => kind === 'followup' ? label : '');
  return stripComments(text).trim();
};

/** 确认事件只有用户行。按当前展示顺序重新定位，不接受事件传入的正文、工具结果或卡片原始数据。 */
export const collectVisibleTurns = (messages: Message[], selected: Message[]) => {
  const keys = new Set(selected.filter(row => row.role === 'user' && row.id != null).map(row => String(row.id)));
  const turns: Array<{ question: string; answer: string }> = [];
  let turn: (typeof turns)[number] | undefined;
  for (const item of messages) {
    if (item.role === 'user') {
      turn = undefined;
      if (item.id == null || !keys.has(String(item.id))) continue;
      const body = Array.isArray(item.content)
        ? item.content.filter(part => part.type === 'text').map(part => visibleText(part.text)).join('\n')
        : visibleText(item.content);
      const cite = item.property?.extra?.cite;
      const fields = typeof cite === 'string' ? [visibleText(cite)] :
        (cite?.data || []).map(field => [visibleText(field.key), visibleText(field.value)].filter(Boolean).join(' '));
      const question = [body, ...fields].filter(Boolean).join('\n');
      if (!question) continue;
      turn = { question, answer: '' };
      turns.push(turn);
    } else if (turn && item.role === 'assistant') {
      const answer = visibleText(item.content);
      if (answer) turn.answer = [turn.answer, answer].filter(Boolean).join('\n');
    }
  }
  return turns;
};
