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
import { type ComputedRef, computed, effectScope, onScopeDispose, shallowRef, watch } from 'vue';

import { type IRequestError, type IUserMessage, AGUIProtocol, MessageRole, MessageStatus } from '@blueking/chat-helper';
import { type Message, type Shortcut, type TagSchema, MessageStatus as ChatStatus } from '@blueking/chat-x';
import {
  type AIBluekingShortcut,
  type AiWhaleAgentInfo,
  type AiWhaleEventListener,
  type AiWhaleSessionOptions,
  type AiWhaleSettings,
  AI_BLUEKING_SHORTCUTS,
} from 'monitor-pc/components/ai-whale/types';
import { useI18n } from 'vue-i18n';

import { createAiWhaleChatHelper, createSessionCode, getSessionBizId, normalizeBizId } from './chat-client';
import { createChatEvents } from './chat-events';
import { type AgentMessageCapabilities, resolveMessageFeatures } from './selection-tools';
import { createSessionMemory } from './session-memory';
import { MAX_AUTO_HISTORY_PAGES } from './session-pagination';
import {
  type ShortcutValues,
  buildShortcutMessage,
  fillSelectedText,
  getInputShortcuts,
  getShortcutValues,
  invalidField,
  isTemporarySessionShortcut,
  resolveHistoricalShortcut,
  resolveShortcuts,
  toChatShortcut,
  toDraftShortcut,
  withPageDefaults,
} from './shortcuts';

/** 内嵌到告警详情时，追问需要带上当前告警 */
export interface AiWhaleAlertContext {
  alarmId: string;
  bizId: number | string;
}

export interface UseAiWhaleChatOptions {
  onEvent?: AiWhaleEventListener;
  settings?: AiWhaleSettings;
  getBizId: () => number | string;
  getRouteName?: () => string;
  onError: (message: string) => void;
}

type MessageProperty = IUserMessage['property'];

interface ResendDraft {
  action: 'edit' | 'rebuild';
  code: string;
  content: string;
  deleted: boolean;
  id: IUserMessage['id'];
  label: string;
  property?: MessageProperty;
}

interface PendingTurn {
  cancelled: boolean;
  code: string;
  done: Promise<void>;
  optimistic?: Message;
  requested: boolean;
  savedUserId?: Message['id'];
}

const LIKE_RATE = 5;
const UNLIKE_RATE = 0;
// 连续多条会话都被拒绝时，停止自动探测，交给初始化重试。
const MAX_RESTORE_ATTEMPTS = 3;
const noop = () => undefined;

const isUnavailableSession = (error: unknown) => {
  const request = error as IRequestError;
  return [403, 404, 410].some(status => request?.response?.status === status || Number(request?.code) === status);
};

const hasTag = (docSchema?: TagSchema) => Boolean(docSchema?.some(line => line.some(node => node.type === 'tag')));
const isEmptyDraft = (value: string | TagSchema) =>
  typeof value === 'string'
    ? !value.trim()
    : value.every(line => line.every(node => node.type === 'text' && !node.text?.trim()));

const buildAlertExtraContext = ({ alarmId, bizId }: AiWhaleAlertContext) =>
  [
    ['alert_id', String(alarmId)],
    ['bk_biz_id', String(bizId)],
  ].map(([key, value]) => ({ [key]: value, __key: key, __label: key, __value: value, context_type: 'input' }));

/** 重发时去掉后端写入的轮次字段 */
const toResendProperty = (property?: MessageProperty): MessageProperty => {
  if (!property) return undefined;
  const { turn_id: _turnId, builtin_property: _builtin, ...rest } = property;
  return rest;
};

// 流式响应和历史回放都会在最后单独追加执行链路。只过滤约定的尾段，保留正文里的业务 Trace 链接。
const withoutExecutionTrace = (content: string) => {
  if (!content.includes('小鲸执行链路')) return content;
  const footer = /(?:^|\r?\n\r?\n)(?:\[查看小鲸执行链路 ↗\]\((https?:\/\/[^\s()]+)\)|小鲸执行链路 ID：`[a-f0-9]{32}`)\s*$/.exec(content);
  if (!footer) return content;
  if (footer[1] && !/#\/trace\/home\?(?:[^#]*&)?trace_id=[a-f0-9]{32}(?:&|$)/.test(footer[1])) return content;
  return content.slice(0, footer.index);
};

const createChatSession = (
  bizId: null | number,
  loadRecent: boolean,
  options: UseAiWhaleChatOptions,
  t: ReturnType<typeof useI18n>['t']
) => {
  let active = true;
  let viewRevision = 0;
  let draftRevision = 0;
  let receiving = false;
  let protocolFailed = false;
  const memory = createSessionMemory(bizId);
  // 从准备会话到用户消息保存完成，都属于同一次可取消的发送。
  let pending: PendingTurn | undefined;
  const events = createChatEvents({
    ...options,
    bizId,
    currentCode: () => currentSessionCode.value,
    isActive: () => active,
    fallback: t('请求失败'),
  });
  const endReceive = () => {
    if (receiving) events.emit('receive-end');
    receiving = false;
  };
  const protocolError = (error: unknown) => {
    // 协议本身会把失败写进消息列表，宿主只接收分类事件。
    if (!protocolFailed) events.report(error, 'send', 'protocol', false);
    protocolFailed = true;
  };
  let draftContext: AiWhaleAlertContext | null = null;
  const alertContext = shallowRef<AiWhaleAlertContext | null>(null);
  const capabilities = shallowRef<AgentMessageCapabilities>({});
  const helper = createAiWhaleChatHelper({
    getBizId: () => bizId,
    isActive: () => active,
    getRouteName: options.getRouteName,
    invalidSessionMessage: t('返回的会话与当前请求不一致，请重新打开'),
    onCapabilities: value => {
      if (active) capabilities.value = value;
    },
    onUserMessageSaved: (code, id) => {
      if (pending && pending.code === code) pending.savedUserId = id;
    },
    onStreamRequest: (code, messageId) => {
      if (pending?.code !== code) return;
      pending.requested = true;
      if (!pending.cancelled) savePosition(code, messageId);
    },
    protocol: new AGUIProtocol({
      onStart: () => {
        if (!receiving) events.emit('receive-start');
        receiving = true;
      },
      onMessage: event => {
        if (event?.type === 'RUN_ERROR') protocolError(event);
        else if (event?.type === 'TEXT_MESSAGE_CONTENT' || event?.type === 'TEXT_MESSAGE_CHUNK')
          events.emit('receive-text');
      },
      onDone: endReceive,
      onError: error => {
        protocolError(error);
        endReceive();
      },
    }),
  });
  const { agent, message, session } = helper;
  helper.onError(error => {
    if (error.config?.url !== 'chat_completion/') {
      events.httpError(error);
      return;
    }
    // SDK 在断流后会查会话状态，监控关闭 attach 后可能直接收尾。保留这次失败的分类，
    // 用户侧仅展示协议错误消息或本地「未收到回复」，不再追加相同的浮层提示。
    if (!active || !agent.isChatting.value || cancelled || protocolFailed || error.config.controller?.signal.aborted)
      return;
    protocolFailed = true;
    events.report(error, 'send', 'http', false);
  });

  onScopeDispose(() => {
    endReceive();
    active = false;
    if (pending) pending.cancelled = true;
    events.dispose();
    agent.abortChat();
  });

  const inputValue = shallowRef<string | TagSchema>('');
  // 用户清空了诊断草稿后，新输入的普通问题不应再携带前一条告警。
  watch(
    inputValue,
    value => {
      if (isEmptyDraft(value)) draftContext = null;
    },
    { flush: 'sync' }
  );

  const cite = shallowRef('');
  const selectedShortcut = shallowRef<null | Shortcut>(null);
  watch([inputValue, cite, selectedShortcut], () => draftRevision++, { flush: 'sync' });
  const sending = shallowRef(false);
  const stopping = shallowRef(false);
  const switching = shallowRef(false);

  /** 选中的指令可能只有名称，用户仍可在普通输入框补充问题。 */
  let retryTemporaryCode = '';
  let activeShortcut: AIBluekingShortcut | null = null;
  /** 临时会话结束后回到的常规会话 */
  let persistentSessionCode = '';
  /** 首次用户消息保存成功后需要自动命名的会话 */
  const pendingRename = new Set<string>();
  let cancelled = false;
  const initialized = shallowRef(false);
  const initFailed = shallowRef(false);
  let initialChoiceStarted = false;
  let initPromise: null | Promise<void> = null;
  let sessionQueue: Promise<unknown> = Promise.resolve();

  /** 会话的创建、切换、删除按顺序执行，避免消息列表被过期请求覆盖 */
  const enqueue = <T>(task: () => Promise<T>) => {
    const result = sessionQueue.then(task);
    sessionQueue = result.catch(noop);
    return result;
  };

  const messages = computed(() => message.list.value as unknown as Message[]);
  const historicalShortcut = (property?: MessageProperty) =>
    resolveHistoricalShortcut(property, [...shortcuts.value, ...AI_BLUEKING_SHORTCUTS, ...agentShortcuts.value], bizId);
  // 编辑态也走可见字段的投影。原始消息只用于鉴权追问、重发与历史持久化。
  const projectMessage = (item: Message): Message => {
    if (typeof item.content !== 'string') return item;
    if (item.role === MessageRole.Assistant) {
      const content = withoutExecutionTrace(item.content);
      return content === item.content ? item : { ...item, content };
    }
    if (item.role !== MessageRole.User) return item;
    const content = item.content.replace(/\n\n\[卡片上下文\]\(#whale-context=[a-f0-9]{32}\.\d{1,2}\)\s*$/, '');
    const extra = item.property?.extra;
    if (extra?.shortcut || (extra?.command && typeof extra.cite === 'object' && extra.cite?.data?.length)) {
      const definition = historicalShortcut(item.property);
      const form = definition && toChatShortcut(definition, getShortcutValues(item.property));
      const shortcut = form?.components?.length ? form : undefined;
      return { ...item, content, property: { ...item.property, extra: { ...extra, shortcut } } };
    }
    return content === item.content ? item : { ...item, content };
  };
  // 按原始行追踪依赖，普通 SSE 增量直接更新该行，不让历史卡片和 Markdown 随整表重建。
  const projections = new WeakMap<Message, ComputedRef<Message>>();
  const displayMessage = (item: Message) => {
    let projection = projections.get(item);
    if (!projection) {
      projection = computed<Message>(previous => {
        const next = projectMessage(item);
        // chat-x 把渲染 key 写在首次收到的展示对象上。过滤内容或回填 id 后仍是同一行。
        return previous?.uid && !next.uid ? { ...next, uid: previous.uid } : next;
      });
      projections.set(item, projection);
    }
    return projection.value;
  };
  // 重发时 helper 会先移除原轮次，直至删除成功才允许落库。展示层用替代行填满这段间隙，
  // 不把它写入 helper 的列表，否则会干扰批删回滚、消息 ID 匹配和后续保存。
  const replacement = shallowRef<{ index: number; row: Message }>();
  const displayMessages = computed(() => {
    const preview = replacement.value;
    if (!preview) return messages.value.map(displayMessage);
    return [...messages.value.slice(0, preview.index).map(displayMessage), preview.row];
  });
  const currentSessionCode = computed(() => session.current.value?.sessionCode || '');
  // SDK 会用正式记录替换临时提问，两个 ID 都会变。在分组前沿用本轮的渲染标识，不依赖文本或位置。
  watch(
    messages,
    rows => {
      if (pending?.savedUserId == null || !pending.optimistic?.uid || pending.code !== currentSessionCode.value) return;
      const { savedUserId, optimistic } = pending;
      const saved = rows.findLast(row => row.role === MessageRole.User && row.id === savedUserId);
      if (!saved) return;
      pending.savedUserId = undefined;
      displayMessage(saved).uid = optimistic.uid;
    },
    { flush: 'sync' }
  );
  const currentSession = computed(
    () => session.list.value.find(item => item.sessionCode === currentSessionCode.value) || session.current.value
  );
  // 旧会话没有业务字段，允许用户主动打开，由后端按当前业务复核历史卡片。
  const belongsHere = (code: string) => {
    const owner = getSessionBizId(code);
    return bizId !== null && (owner === null || owner === bizId);
  };
  // 列表计数异步更新。保留本次亲自确认过的空/非空状态，切走后也不能把刚发过消息的会话复用为空会话。
  const knownContents = shallowRef(new Map<string, { nonempty: boolean; originalCount?: number }>());
  const rememberContents = (code: string, nonempty: boolean) => {
    if (!code) return;
    const originalCount = session.list.value.find(item => item.sessionCode === code)?.sessionContentCount;
    const known = knownContents.value.get(code);
    if (known?.nonempty === nonempty && known.originalCount === originalCount) return;
    knownContents.value = new Map(knownContents.value).set(code, { nonempty, originalCount });
  };
  const hasContents = computed(() => Boolean(replacement.value) || messages.value.some(item => !item.property?.extra?.pause));
  const sessions = computed(() =>
    session.list.value
      .filter(item => !item.isTemporary && belongsHere(item.sessionCode))
      .map(item => {
        const known = knownContents.value.get(item.sessionCode);
        if (!known) return item;
        // 删除最后一轮后，旧计数可能仍大于零。服务端返回新的正数时，优先采用其他页面写入的结果。
        if (item.sessionContentCount > 0 && (known.nonempty || item.sessionContentCount !== known.originalCount))
          return item;
        return { ...item, sessionContentCount: known.nonempty ? 1 : 0 };
      })
  );
  const owned = (code: string) => bizId !== null && getSessionBizId(code) === bizId;
  const latestOwned = (excluded?: ReadonlySet<string>) =>
    sessions.value.find(item => owned(item.sessionCode) && !excluded?.has(item.sessionCode));
  // 调用方在会话队列中串行恢复，避免历史面板和自动恢复同时翻到同一页。
  const findLatestOwned = async (excluded?: ReadonlySet<string>) => {
    const revision = viewRevision;
    let latest = latestOwned(excluded);
    // 从第一页开始计算，跳过无权访问的候选也不重新计算翻页额度。
    while (isCurrent(revision) && !latest && session.hasMore.value && session.page.value <= MAX_AUTO_HISTORY_PAGES) {
      const page = session.page.value;
      await session.loadMoreSessions();
      if (session.page.value <= page) break;
      latest = latestOwned(excluded);
    }
    return latest;
  };

  const loadMoreSessions = () => {
    const page = session.page.value;
    return enqueue(async () => {
      if (active && session.hasMore.value && session.page.value === page) await session.loadMoreSessions();
    }).catch(error => events.report(error, 'loadHistory'));
  };

  const isLastUserMessage = () => message.list.value.at(-1)?.role === MessageRole.User;
  const isGenerating = computed(() => sending.value || agent.isChatting.value || stopping.value);
  const deletingCode = shallowRef('');
  const deletingCurrent = computed(() => Boolean(deletingCode.value) && deletingCode.value === currentSessionCode.value);
  const messageStatus = computed(() => {
    if (stopping.value) return ChatStatus.StopLoading;
    if (agent.isChatting.value) return ChatStatus.Streaming;
    if (deletingCurrent.value) return ChatStatus.Disabled;
    return sending.value ? ChatStatus.Pending : ChatStatus.Complete;
  });
  // 等待删除结果时仅锁定提交。让当前会话留在原处，失败时无须重新拉取、挂载和恢复滚动位置。
  const chatLoading = computed(() => switching.value || message.isListLoading.value);
  const loading = computed(() => chatLoading.value || deletingCurrent.value);
  const toolsDisabled = computed(
    () => !initialized.value || isGenerating.value || loading.value || message.isDeleteLoading.value
  );
  const isClaw = computed(() => agent.info.value?.agentType === 'claw');
  const features = computed(() => resolveMessageFeatures(isClaw.value, capabilities.value, options.settings?.features));

  const conversationSettings = computed(() => agent.info.value?.conversationSettings);
  const agentName = computed(() => agent.info.value?.agentName || '');
  const agentShortcuts = computed(
    () => (conversationSettings.value?.commands || []) as unknown as AIBluekingShortcut[]
  );
  const onHost = () => bizId !== null && normalizeBizId(options.getBizId()) === bizId;
  const shortcuts = computed(() =>
    resolveShortcuts(agentShortcuts.value, onHost() ? options.settings?.shortcuts : undefined)
  );
  const inputShortcuts = () => getInputShortcuts(shortcuts.value, bizId, onHost());
  const enableChatSession = computed(
    () => options.settings?.enableChatSession !== false && conversationSettings.value?.enableChatSession !== false
  );
  const enablePopup = computed(
    () =>
      initialized.value &&
      options.settings?.enablePopup !== false &&
      conversationSettings.value?.enableWordSelectionPopup !== false
  );
  const prompts = computed(() => {
    const source =
      options.settings?.prompts?.length && onHost()
        ? options.settings.prompts
        : conversationSettings.value?.predefinedQuestions;
    return Array.isArray(source)
      ? Array.from(new Set(source.filter(item => typeof item === 'string' && item.trim())))
      : [];
  });
  const updateAgentInfo = async (): Promise<AiWhaleAgentInfo | null> => {
    if (!active || !onHost()) return null;
    try {
      await agent.getAgentInfo();
      if (!active || !onHost()) return null;
      return {
        agentName: agentName.value,
        agentType: agent.info.value?.agentType || '',
        enableChatSession: enableChatSession.value,
        enableWordSelectionPopup: enablePopup.value,
        shortcutIds: inputShortcuts().map(item => item.id),
      };
    } catch (error) {
      events.report(error, 'updateAgentInfo');
      return null;
    }
  };

  // 仅追加到 SDK 的本地视图，不保存、重发或发起新的生成。
  const appendNotice = (content: string) => {
    message.plusMessage({
      content,
      role: MessageRole.Assistant,
      sessionCode: currentSessionCode.value,
      status: MessageStatus.Error,
    });
  };

  /** 本轮没有拿到任何回复时补一条提示，否则界面会一直处于等待状态。 */
  const markUnanswered = () => {
    if (agent.isChatting.value || !isLastUserMessage() || message.list.value.at(-1)?.status === MessageStatus.Error)
      return;
    appendNotice(t('暂未收到回复，可重新发送'));
  };

  const settleHistory = (pendingMessageId?: string) => {
    const rows = message.list.value;
    const last = rows.at(-1);
    if (!last || last.role === MessageRole.Interrupt || last.status === MessageStatus.Stop) return;
    const user = rows.findLast(item => item.role === MessageRole.User);
    const builtin = user?.property?.builtin_property as { message_id?: string } | undefined;
    const wasGenerating = pendingMessageId && (builtin?.message_id || user?.messageId) === pendingMessageId;
    // 监控将中断的部分正文也保存为 error。只有同一轮的生成标记才能把它与普通业务错误区分开。
    const missingToolResult = last.role === MessageRole.Assistant && Boolean(last.toolCalls?.length);
    const unfinished = last.status === MessageStatus.Streaming || last.status === MessageStatus.Pending;
    const interrupted =
      wasGenerating &&
      (last.role === MessageRole.User ||
        last.role === MessageRole.Tool ||
        last.role === MessageRole.Reasoning ||
        last.status === MessageStatus.Error ||
        missingToolResult);
    if (!unfinished && !interrupted) {
      markUnanswered();
      return;
    }
    // stop 保留部分正文的 Markdown 排版，也能结束缺少结果的工具动画。错误提示独立展示一次。
    if (unfinished || last.role === MessageRole.Assistant) last.status = MessageStatus.Stop;
    appendNotice(t('回复已中断，可重新提问'));
    return wasGenerating ? pendingMessageId : undefined;
  };

  const isCurrent = (revision: number) => active && revision === viewRevision;
  const savePosition = (code: string, pendingMessageId?: string) => {
    if (active && code && code === persistentSessionCode && onHost()) memory.save(code, pendingMessageId);
  };
  const rememberSession = (code: string, pendingMessageId?: string) => {
    persistentSessionCode = code;
    savePosition(code, pendingMessageId);
  };
  const openSession = async (code: string, { loadMessages = true, revision = viewRevision, restore = false } = {}) => {
    if (!isCurrent(revision)) return;
    // 监控不支持 attach。让 SDK 建立列表归属，按需单独读取历史，禁止触发自动续传。
    await session.chooseSession(code, { loadMessages: false });
    if (!isCurrent(revision) || currentSessionCode.value !== code) return;
    // 分页外的编号由详情接口校验，临时会话不能作为刷新后的默认会话。
    if (restore && session.current.value?.isTemporary) {
      resetView();
      return;
    }
    if (loadMessages) {
      try {
        await message.getMessages(code);
      } catch (error) {
        // chooseSession 已选中目标。读取失败时不能将它当作空会话继续发送，
        // 也不能让下次重试被「当前会话无需切换」的判断拦住。
        if (isCurrent(revision) && currentSessionCode.value === code) {
          persistentSessionCode = '';
          resetView();
        }
        throw error;
      }
    }
    if (!isCurrent(revision) || currentSessionCode.value !== code) return;
    const hasHistory = loadMessages && hasContents.value;
    rememberContents(code, hasHistory);
    const saved = hasHistory && onHost() ? memory.read() : undefined;
    const pendingMessageId = hasHistory ? settleHistory(saved?.code === code ? saved.pendingMessageId : undefined) : undefined;
    if (!session.current.value?.isTemporary) rememberSession(code, pendingMessageId);
    if (!hasHistory) pendingRename.add(code);
    events.emit('session-change');
  };

  const resetView = () => {
    agent.abortChat();
    endReceive();
    session.current.value = null;
    message.reset();
  };

  const createSession = async (isTemporary: boolean, name?: string) => {
    if (!active || bizId === null) throw new Error(t('请选择空间'));
    const revision = viewRevision;
    const sessionCode = createSessionCode(bizId);
    try {
      await session.createSession({ isTemporary, sessionCode, sessionName: name || t('新会话') });
      if (currentSessionCode.value !== sessionCode) throw new Error(t('创建会话失败'));
    } catch (error) {
      events.report(error, 'createSession');
      throw error;
    }
    if (!isTemporary && isCurrent(revision)) {
      rememberSession(sessionCode);
      rememberContents(sessionCode, false);
      if (!name) pendingRename.add(sessionCode);
    }
    events.emit('new-chat-created');
    events.emit('session-change');
    return sessionCode;
  };

  const restoreRecent = async () => {
    const revision = viewRevision;
    const saved = onHost() && memory.read();
    const excluded = new Set<string>();
    const tryOpen = async (code: string, loadMessages: boolean) => {
      try {
        await openSession(code, { loadMessages, restore: true, revision });
      } catch (error) {
        // 网络失败仍保留原定位，交给初始化重试，避免悄悄切到另一条对话。
        if (isCurrent(revision) && (!isUnavailableSession(error) || excluded.size + 1 >= MAX_RESTORE_ATTEMPTS)) {
          throw error;
        }
        events.dismiss(error);
      }
      if (!isCurrent(revision)) {
        // 手动定位和新建在初始化队列之后执行，不能复用 SDK 已选中但还没读完历史的会话。
        if (active && currentSessionCode.value === code) resetView();
        return true;
      }
      if (currentSessionCode.value === code) return true;
      excluded.add(code);
      memory.forget(code);
      return false;
    };
    if (saved) {
      const listed = session.list.value.find(item => item.sessionCode === saved.code);
      // 刷新可能发生在计数回填前，即使列表显示为零也要读取上次选中的会话。
      if (listed ? !listed.isTemporary : session.hasMore.value) {
        if (await tryOpen(saved.code, true)) return;
      } else {
        memory.forget(saved.code);
      }
    }
    while (isCurrent(revision)) {
      const latest = await findLatestOwned(excluded);
      if (!isCurrent(revision)) return;
      if (!latest) {
        await createSession(false);
        return;
      }
      if (await tryOpen(latest.sessionCode, latest.sessionContentCount !== 0)) return;
    }
  };

  const ensureSession = (isTemporary: boolean) =>
    enqueue(async () => {
      if (!active || pending?.cancelled) return null;
      const current = session.current.value;
      if (isTemporary) {
        // 首次提交保存失败后重试，仍复用刚为该表单创建的临时会话。
        return current?.isTemporary ? current.sessionCode : createSession(true);
      }
      if (current && !current.isTemporary) return current.sessionCode;
      if (persistentSessionCode && belongsHere(persistentSessionCode)) {
        await openSession(persistentSessionCode);
        return currentSessionCode.value === persistentSessionCode ? persistentSessionCode : null;
      }
      return createSession(false);
    });

  const startup: AiWhaleSessionOptions = {
    initialSessionCode: loadRecent ? options.settings?.initialSessionCode : undefined,
    alwaysCreateNewSession: loadRecent && options.settings?.alwaysCreateNewSession,
    loadRecentSessionOnMount: loadRecent && options.settings?.loadRecentSessionOnMount !== false,
  };
  // 划词预加载和页面主动打开可发生在同一帧，共用初始化请求，明确指定的会话优先。
  const init = (settings?: AiWhaleSessionOptions): Promise<void> => {
    if (!active || bizId === null) return Promise.resolve();
    // 初始选择一旦发出，直接覆盖配置已来不及。把后到的定位交给普通切换流程，
    // 等当前创建落定后只执行最后一次选择，避免懒加载吞掉业务页传入的会话号。
    if ((initialized.value || initialChoiceStarted) && settings?.initialSessionCode) {
      return switchSession(settings.initialSessionCode, true);
    }
    if (settings?.alwaysCreateNewSession && (initialized.value || (initialChoiceStarted && !startup.alwaysCreateNewSession))) {
      return newChat({ force: true });
    }
    if (initialized.value) return Promise.resolve();
    if (settings) Object.assign(startup, settings);
    initPromise ||= enqueue(async () => {
      switching.value = true;
      initFailed.value = false;
      try {
        // 指令、会话开关和 Claw 工具权限都依赖智能体配置。两项请求收尾后才允许重试。
        const results = await Promise.allSettled([agent.getAgentInfo(), session.getSessions()]);
        const failure = results.find(result => result.status === 'rejected');
        if (failure) throw failure.reason;
        if (!active) return;
        initialChoiceStarted = true;
        if (startup.initialSessionCode) {
          const code = startup.initialSessionCode;
          if (!owned(code)) {
            events.report(new Error(t('该会话不属于当前空间')), 'switchSession');
          } else {
            const target = sessions.value.find(item => item.sessionCode === code);
            await openSession(code, { loadMessages: target?.sessionContentCount !== 0 });
          }
        } else if (startup.alwaysCreateNewSession) {
          await createSession(false);
        } else if (startup.loadRecentSessionOnMount) {
          await restoreRecent();
        }
        if (!active) return;
        initialized.value = true;
        options.onEvent?.({
          type: 'session-initialized',
          bizId,
          sessionCode: currentSessionCode.value,
          enableChatSession: enableChatSession.value,
          enableWordSelectionPopup: enablePopup.value,
        });
        events.emit('ready');
      } finally {
        switching.value = false;
      }
    }).catch(error => {
      initPromise = null;
      initFailed.value = true;
      initialChoiceStarted = false;
      startup.initialSessionCode = undefined;
      events.report(error, 'init');
    });
    return initPromise;
  };

  let stopPromise: Promise<void> | undefined;
  const stop = (): Promise<void> => {
    if (stopPromise) return stopPromise;
    if (!active || !isGenerating.value) return Promise.resolve();
    cancelled = true;
    stopping.value = true;
    const turn = pending;
    if (turn) turn.cancelled = true;
    const code = currentSessionCode.value;
    savePosition(code);
    events.emit('stop');
    stopPromise = (async () => {
      try {
        // 保存期间只作废启动凭证。stopChat 会立即追加取消提示，此刻落库仍可能失败。
        if (code && agent.isChatting.value) {
          if (turn && !turn.requested) agent.abortChat();
          else await agent.stopChat(code);
        }
        if (turn) await turn.done;
      } catch (error) {
        events.report(error, 'stop');
      } finally {
        if (active && code === currentSessionCode.value) endReceive();
        stopping.value = false;
      }
    })().finally(() => {
      stopPromise = undefined;
    });
    return stopPromise;
  };

  /** 只有用户消息尚未保存时才恢复草稿。已进入流阶段的错误由协议作为当前轮次显示。 */
  const dispatch = async (content: string, property: MessageProperty, prepare: () => Promise<null | string>) => {
    if (!active || bizId === null || isGenerating.value || (initialized.value && loading.value)) return false;
    sending.value = true;
    cancelled = false;
    protocolFailed = false;
    let finish: () => void;
    const turn: PendingTurn = {
      cancelled: false,
      code: '',
      requested: false,
      done: new Promise<void>(resolve => {
        finish = resolve;
      }),
    };
    pending = turn;
    const revision = viewRevision;
    try {
      if (!initialized.value) await init();
      if (!initialized.value || !isCurrent(revision) || turn.cancelled) return false;
      const code = await prepare();
      const preview = replacement.value;
      if (!active || !code || code !== currentSessionCode.value) return false;
      if (!preview && (!isCurrent(revision) || turn.cancelled)) return false;
      turn.code = code;
      events.emit('send-message', code);
      if (!active || (!preview && (turn.cancelled || !isCurrent(revision)))) return false;
      // 删除一旦成功，停止只取消生成。切换会话也会等本次保存和释放预占完成。
      const saveOnly = turn.cancelled;
      const request = saveOnly
        ? message.createAndPlusMessage({
            role: MessageRole.User,
            content,
            sessionCode: code,
            status: MessageStatus.Complete,
            property,
          })
        : agent.chat(content, code, undefined, undefined, property);
      const row = messages.value.at(-1);
      if (row?.role === MessageRole.User && String(row.id).startsWith('temp_')) {
        turn.optimistic = displayMessage(row);
        if (preview?.row.uid) turn.optimistic.uid = preview.row.uid;
      }
      replacement.value = undefined;
      await request;
      if (active) {
        rememberContents(code, true);
        if (turn.cancelled && !turn.requested) message.settleStoppedTurn(code);
        if (pendingRename.delete(code)) void autoRename(code, true);
      }
      if (active && turn.cancelled && !turn.requested) {
        // 监控的 AG-UI 保存成功即预占会话。待写入确认再释放；下一轮等待本次停止完成。
        try {
          await helper.http.message.stopChat(code);
        } catch (error) {
          events.report(error, 'stop');
        }
      }
      return true;
    } catch (error) {
      if (active && !turn.requested && turn.optimistic && turn.code === currentSessionCode.value) {
        // SDK 会保留未落库的错误行，而 chat-x 对末尾的 user 行无条件展示等待。
        // 仅撤销本次写入的占位，不能用发送前的整表快照覆盖并发操作。
        const index = message.list.value.findIndex(
          item => item.role === MessageRole.User && item.id === turn.optimistic.id && item.status === MessageStatus.Error
        );
        if (index >= 0) message.list.value.splice(index, 1);
      }
      if (isCurrent(revision) && !turn.cancelled) events.report(error, 'send');
      else events.dismiss(error);
      return turn.requested;
    } finally {
      if (pending === turn) {
        replacement.value = undefined;
        pending = undefined;
        sending.value = false;
      }
      finish?.();
    }
  };

  const clearShortcut = () => {
    activeShortcut = null;
    selectedShortcut.value = null;
    retryTemporaryCode = '';
  };

  const clearDraft = () => {
    draftContext = null;
    inputValue.value = '';
    cite.value = '';
  };

  // 草稿只属于当前小鲸实例和会话，不进 sessionStorage，也不随引用、临时任务或其他空间迁移。
  const drafts = new Map<string, {
    context: AiWhaleAlertContext | null;
    input: string | TagSchema;
    shortcut: AIBluekingShortcut | null;
    values?: ShortcutValues;
  }>();
  watch(
    () => session.current.value,
    (current, previous) => {
      const code = current?.sessionCode;
      if (code === previous?.sessionCode) return;
      if (previous) {
        if (!previous.isTemporary && (!isEmptyDraft(inputValue.value) || activeShortcut)) {
          drafts.set(previous.sessionCode, {
            context: draftContext,
            input: inputValue.value,
            shortcut: activeShortcut,
            values: selectedShortcut.value?.formModel,
          });
        }
        clearDraft();
        clearShortcut();
      }
      if (!code) return;
      const saved = drafts.get(code);
      if (!saved) return;
      drafts.delete(code);
      inputValue.value = saved.input;
      draftContext = saved.context;
      activeShortcut = saved.shortcut;
      selectedShortcut.value = saved.shortcut ? toDraftShortcut(saved.shortcut, saved.values) : null;
    },
    { flush: 'sync' }
  );

  /** 只消费本次提交时的输入。落库失败才恢复，迟到的响应不能覆盖用户的新草稿或新空间。 */
  const sendDraft = async (
    content: string,
    property: MessageProperty,
    shortcut?: AIBluekingShortcut,
    values?: ShortcutValues
  ) => {
    const draft = inputValue.value;
    const quoted = cite.value;
    const context = draftContext;
    const temporary = Boolean(shortcut && isTemporarySessionShortcut(shortcut));
    const retry = retryTemporaryCode && retryTemporaryCode === currentSessionCode.value;
    const originalCode = currentSessionCode.value;
    const revision = viewRevision;
    clearDraft();
    // 普通输入选中的无表单指令可以连续提问。直接执行和带表单的指令只消费一次。
    if (!shortcut || values || temporary || selectedShortcut.value?.components?.length) clearShortcut();
    const draftVersion = draftRevision;
    const sent = await dispatch(content, property, () => {
      if (temporary && !retry) resetView();
      return ensureSession(temporary);
    });
    if (sent || !active || draftVersion !== draftRevision) return;
    // 切换会话会先等当前保存完成。此时仍可还原原会话未写入的内容，随后由会话监听器暂存。
    if (!isCurrent(revision) && (!originalCode || originalCode !== currentSessionCode.value)) return;
    draftContext = context;
    inputValue.value = draft;
    cite.value = quoted;
    if (shortcut) {
      if (temporary && session.current.value?.isTemporary) retryTemporaryCode = currentSessionCode.value;
      activeShortcut = shortcut;
      selectedShortcut.value = toDraftShortcut(shortcut, values);
    }
  };

  const send = async (content: unknown, docSchema?: TagSchema) => {
    if (typeof content !== 'string' || !content.trim() || isGenerating.value || (initialized.value && loading.value))
      return;
    const extra: Record<string, unknown> = {};
    if (cite.value) extra.cite = cite.value;
    const context = draftContext || alertContext.value;
    const fields = context ? buildAlertExtraContext(context) : [];
    if (activeShortcut) {
      extra.command = activeShortcut.id;
      // 无可见表单的标签也可能携带业务字段，告警停靠时以实时的诊断上下文为准。
      const params = buildShortcutMessage(activeShortcut).property.extra.context;
      const keys = new Set(fields.map(field => field.__key));
      const merged = [...fields, ...params.filter(field => !keys.has(field.__key))];
      if (merged.length) extra.context = merged;
    } else if (fields.length) extra.context = fields;
    const property: MessageProperty = {};
    if (Object.keys(extra).length) property.extra = extra;
    if (hasTag(docSchema)) property.docSchema = docSchema.filter(line => line.length);
    await sendDraft(content, Object.keys(property).length ? property : undefined, activeShortcut);
  };

  /** 页面其他位置直接发起提问，会打断正在生成的回答 */
  const sendExternal = async (content: string) => {
    if (!content?.trim()) return;
    const revision = viewRevision;
    await init();
    if (!initialized.value || !isCurrent(revision)) return;
    if (isGenerating.value) await stop();
    if (!isCurrent(revision)) return;
    const context = alertContext.value;
    await dispatch(content, context ? { extra: { context: buildAlertExtraContext(context) } } : undefined, () =>
      ensureSession(false)
    );
  };

  // 链接和卡片按钮只在原会话追问，解析卡片所需的告警上下文由后端从发布记录恢复。
  const sendCardFollowup = async (content: string) => {
    const code = currentSessionCode.value;
    if (!code || loading.value || isGenerating.value) return;
    await dispatch(content, undefined, async () => (code === currentSessionCode.value && !loading.value ? code : null));
  };

  /**
   * 业务侧发起提问，在当前会话继续对话：正在回复时只把内容填进输入框，
   * 不打断本轮回答，也不创建会话。
   */
  const ask = async (content: string, context: AiWhaleAlertContext) => {
    const revision = viewRevision;
    await init();
    if (!initialized.value || !isCurrent(revision)) return;
    if (isGenerating.value) {
      draftContext = context;
      inputValue.value = content;
      return;
    }
    await dispatch(content, { extra: { context: buildAlertExtraContext(context) } }, () => ensureSession(false));
  };

  const closeShortcut = async () => {
    const restoreSession = retryTemporaryCode && retryTemporaryCode === currentSessionCode.value;
    clearShortcut();
    if (restoreSession && persistentSessionCode) {
      switching.value = true;
      try {
        await enqueue(() => openSession(persistentSessionCode));
      } catch (error) {
        events.report(error, 'switchSession');
      } finally {
        switching.value = false;
      }
    }
  };

  const validateShortcut = (shortcut: AIBluekingShortcut, values: ShortcutValues) => {
    const field = invalidField(shortcut, values);
    if (!field) return true;
    options.onError(t('请检查指令参数「{name}」', { name: String(field.name || field.key) }));
    return false;
  };

  const submitShortcut = async (values: ShortcutValues, selectedText?: string) => {
    const shortcut = activeShortcut;
    if (!shortcut || loading.value) return;
    if (isGenerating.value) {
      options.onError(t('请等待本轮回复结束后再提交指令'));
      return;
    }
    if (!validateShortcut(shortcut, values)) return;
    const { content, property } = buildShortcutMessage(shortcut, values, selectedText);
    await sendDraft(content, property, shortcut, { ...values });
  };

  const openShortcut = async (
    shortcut: AIBluekingShortcut,
    direct = false,
    text?: string,
    source: 'host' | 'main' | 'popup' = 'host'
  ) => {
    const revision = viewRevision;
    await init();
    if (!initialized.value || !isCurrent(revision)) return;
    const configured = withPageDefaults(shortcut, bizId);
    const target = text ? fillSelectedText(configured, text) : configured;
    const form = toDraftShortcut(target);
    retryTemporaryCode = '';
    activeShortcut = target;
    selectedShortcut.value = form;
    if (!form.components?.length && text) cite.value = text;
    options.onEvent?.({
      type: 'shortcut-click',
      shortcutId: target.id,
      source,
      bizId,
      sessionCode: currentSessionCode.value,
    });
    if (direct && !invalidField(target))
      await submitShortcut(form.formModel, form.components?.length ? undefined : text);
  };

  const selectShortcut = (shortcut: Shortcut) => {
    const target = inputShortcuts().find(item => item.id === shortcut.id);
    return target ? openShortcut(target, false, undefined, 'main') : undefined;
  };

  const indexOfMessage = (target: Message) => {
    if ('sessionCode' in target && target.sessionCode && target.sessionCode !== currentSessionCode.value) return -1;
    const rows = messages.value;
    const exact = rows.indexOf(target);
    if (exact >= 0) return exact;
    const matches = (row: Message) =>
      row.role === target.role &&
      (target.id != null ? row.id === target.id : Boolean(target.messageId && row.messageId === target.messageId));
    const index = rows.findIndex(matches);
    return index === rows.findLastIndex(matches) ? index : -1;
  };

  const canChangeTurn = (target: IUserMessage) =>
    active && !toolsDisabled.value && target.id != null && !String(target.id).startsWith('temp_');

  /** 回复消息组所属的用户提问 */
  const findTurnUser = (group: Message[]) => {
    const index = group.length ? indexOfMessage(group[0]) : -1;
    for (let i = index; i >= 0; i--) {
      if (messages.value[i].role === MessageRole.User) return message.list.value[i] as IUserMessage;
    }
    return undefined;
  };

  // chat-x 在提交时立即关闭行内编辑器。保留独立的重试内容，不覆盖底部正在编辑的另一份草稿。
  const unsent = shallowRef<ResendDraft[]>([]);
  const unsentEdit = computed(() => unsent.value.find(item => item.code === currentSessionCode.value));
  const discardEdit = (draft: ResendDraft) => {
    unsent.value = unsent.value.filter(item => item !== draft);
  };
  const forgetRemovedEdits = (code: string, removed: typeof message.list.value) => {
    if (!unsent.value.length) return;
    const ids = new Set(removed.filter(item => item.role === MessageRole.User).map(item => item.id));
    unsent.value = unsent.value.filter(item => item.code !== code || item.deleted || !ids.has(item.id));
  };
  const allowResend = (draft: ResendDraft) =>
    draft.action === 'edit' ? features.value.messageEdit : features.value.messageRebuild;

  const resend = async (
    target: IUserMessage,
    content: IUserMessage['content'],
    property?: MessageProperty,
    action: ResendDraft['action'] = 'edit'
  ) => {
    if (!active || typeof content !== 'string' || target.id == null || String(target.id).startsWith('temp_')) return;
    const index = message.list.value.indexOf(target);
    const code = currentSessionCode.value;
    if (index < 0 || !code) return;
    const original = displayMessage(target as unknown as Message);
    const id = `temp_resend_${target.id}`;
    const row = projectMessage({ ...original, id, messageId: id, content, property } as Message);
    const draft: ResendDraft = { action, code, id: target.id, content, property, label: String(row.content), deleted: false };
    const previous = unsent.value.find(item => item.code === code && item.id === target.id);
    if (previous) discardEdit(previous);
    if (!canChangeTurn(target) || !allowResend(draft)) {
      unsent.value = [draft, ...unsent.value];
      return;
    }
    const sent = await dispatch(content, property, async () => {
      replacement.value = { index, row };
      const removed = message.list.value.slice(index);
      try {
        await message.deleteMessages(removed);
        draft.deleted = true;
        forgetRemovedEdits(code, removed);
      } catch (error) {
        events.report(error, 'deleteMessages');
        throw error;
      }
      return code;
    });
    if (!sent && active) {
      if (draft.deleted && code === currentSessionCode.value) rememberContents(code, hasContents.value);
      unsent.value = [draft, ...unsent.value];
    }
  };

  const retryEdit = async (draft: ResendDraft) => {
    if (!active || toolsDisabled.value || draft !== unsentEdit.value || !allowResend(draft)) return;
    if (!draft.deleted) {
      const user = message.list.value.find(item => item.role === MessageRole.User && item.id === draft.id);
      if (user?.role === MessageRole.User) await resend(user, draft.content, draft.property, draft.action);
      return;
    }
    // 删除成功、写入失败时，后续重试只保存替代消息，不能再删一遍历史。
    const sent = await dispatch(draft.content, draft.property, async () => draft.code);
    if (sent) discardEdit(draft);
  };

  const deleteTurn = async (target: IUserMessage) => {
    const list = message.list.value;
    const start = list.indexOf(target);
    if (start < 0 || !canChangeTurn(target)) return;
    let end = start + 1;
    while (end < list.length && list[end].role !== MessageRole.User) end++;
    const code = currentSessionCode.value;
    const removed = list.slice(start, end);
    const revision = viewRevision;
    try {
      await message.deleteMessages(removed);
      forgetRemovedEdits(code, removed);
    } catch (error) {
      if (isCurrent(revision)) events.report(error, 'deleteMessages');
      else events.dismiss(error);
      return;
    }
    if (isCurrent(revision) && code === currentSessionCode.value) rememberContents(code, hasContents.value);
  };

  const handleAgentAction = async (tool: { id?: string }, group: Message[]) => {
    if (!active || toolsDisabled.value) return;
    if (tool.id === 'like' || tool.id === 'unlike') {
      if (!features.value.messageFeedback[tool.id]) return;
      return session.getSessionFeedbackReasons(tool.id === 'like' ? LIKE_RATE : UNLIKE_RATE)?.catch(error => {
        events.report(error, 'feedback');
        return [];
      });
    }
    const user = findTurnUser(group);
    if (!user) return;
    if (tool.id === 'rebuild' && features.value.messageRebuild)
      await resend(user, user.content, toResendProperty(user.property), 'rebuild');
    if (tool.id === 'delete' && features.value.messageDelete.assistant) await deleteTurn(user);
  };

  const handleAgentFeedback = (tool: { id?: string }, group: Message[], labels: string[], comment: string) => {
    if (!active || (tool.id !== 'like' && tool.id !== 'unlike') || !features.value.messageFeedback[tool.id]) return;
    const user = findTurnUser(group);
    if (toolsDisabled.value || !user?.id || String(user.id).startsWith('temp_') || !currentSessionCode.value) return;
    session
      .postSessionFeedback({
        comment,
        labels,
        rate: tool.id === 'like' ? LIKE_RATE : UNLIKE_RATE,
        sessionCode: currentSessionCode.value,
        sessionContentIds: [user.id as unknown as number],
      })
      ?.catch(error => events.report(error, 'feedback'));
  };

  const handleUserAction = async (tool: { id?: string }, target: Message) => {
    if (tool.id !== 'delete' || !features.value.messageDelete.user) return;
    const user = message.list.value[indexOfMessage(target)];
    if (user?.role === MessageRole.User) await deleteTurn(user);
  };

  const editMessage = async (target: Message, content: unknown, docSchema?: TagSchema) => {
    const user = message.list.value[indexOfMessage(target)];
    if (user?.role !== MessageRole.User) return;
    await resend(user, content as string, {
      ...toResendProperty(user.property),
      docSchema: hasTag(docSchema) ? docSchema : undefined,
    });
  };

  const editShortcutMessage = async (target: Message, values: ShortcutValues) => {
    const user = message.list.value[indexOfMessage(target)];
    if (user?.role !== MessageRole.User) return;
    const historical = historicalShortcut(user.property);
    if (!historical) {
      options.onError(t('该指令已不可用，无法重新提交'));
      return;
    }
    const merged = { ...getShortcutValues(user.property), ...values };
    if (!validateShortcut(historical, merged)) return;
    const { content, property } = buildShortcutMessage(historical, merged);
    await resend(user, content, property);
  };

  const beginViewChange = () => {
    const revision = ++viewRevision;
    switching.value = true;
    // 关闭自动加载时，页面可能在尚未分配会话前预填输入。手选历史不能带入这份内容。
    if (!currentSessionCode.value) {
      clearDraft();
      clearShortcut();
    }
    endReceive();
    return revision;
  };

  const newChat = async (settings?: { force?: boolean; isTemporary?: boolean; name?: string }): Promise<void> => {
    if (!active || bizId === null) return;
    const reuse = !settings?.force && !settings?.isTemporary && !settings?.name;
    if (
      reuse &&
      currentSessionCode.value &&
      !session.current.value?.isTemporary &&
      !hasContents.value &&
      !loading.value &&
      !isGenerating.value
    )
      return;
    const revision = beginViewChange();
    events.emit('new-chat');
    try {
      if (isGenerating.value) await stop();
      if (!initialized.value) await init({ loadRecentSessionOnMount: false });
      if (!initialized.value || !isCurrent(revision)) return;
      await enqueue(async () => {
        if (!isCurrent(revision)) return;
        if (reuse) {
          const current = session.current.value;
          if (current && !current.isTemporary && !hasContents.value && !message.isListLoading.value) return;
          await session.getSessions();
          const latest = await findLatestOwned();
          if (!isCurrent(revision)) return;
          if (latest && latest.sessionCode !== currentSessionCode.value && latest.sessionContentCount === 0) {
            await openSession(latest.sessionCode, { loadMessages: false, revision });
            return;
          }
        }
        await createSession(Boolean(settings?.isTemporary), settings?.name?.trim());
      });
    } catch (error) {
      events.report(error, 'createSession');
    } finally {
      if (isCurrent(revision)) switching.value = false;
    }
  };

  const switchSession = async (code: string, explicit = false): Promise<void> => {
    if (!active || !code) return;
    // 页面按编号定位只接受明确属于当前空间的编号。无业务标识的旧记录仅允许从已加载列表手选。
    if (!owned(code) && (explicit || !sessions.value.some(item => item.sessionCode === code))) {
      if (explicit) events.report(new Error(t('该会话不属于当前空间')), 'switchSession');
      return;
    }
    if (!switching.value && code === currentSessionCode.value) return;
    const revision = beginViewChange();
    try {
      if (pending || stopping.value) await stop();
      else agent.abortChat();
      if (!initialized.value) await init({ loadRecentSessionOnMount: false });
      // 等在途创建和删除完成。历史读取允许并行，交给 SDK 的选择序号和消息视图校验丢弃迟到结果。
      await sessionQueue;
      if (initialized.value && isCurrent(revision)) await openSession(code, { revision });
    } catch (error) {
      if (isCurrent(revision)) events.report(error, 'switchSession');
      else events.dismiss(error);
    } finally {
      if (isCurrent(revision)) switching.value = false;
    }
  };

  // helper 在删除确认事件之后会自动选择列表第一项。这里必须同步解除当前会话，
  // 防止它提前拉取另一个业务的历史或尝试续流。下一项仍由下面的业务筛选逻辑选择。
  watch(
    () => session.deletedSessionsEvent?.value,
    event => {
      if (event?.sessionCodes.includes(currentSessionCode.value)) resetView();
    },
    { flush: 'sync' }
  );
  const deleteSession = async (sessionCode: string) => {
    if (!active || deletingCode.value || !belongsHere(sessionCode) || !sessions.value.some(item => item.sessionCode === sessionCode))
      return;
    const current = sessionCode === currentSessionCode.value;
    const revision = current ? ++viewRevision : viewRevision;
    deletingCode.value = sessionCode;
    try {
      if (current && (pending || stopping.value)) await stop();
      await enqueue(async () => {
        if (!active) return;
        await session.deleteSession(sessionCode);
        if (sessionCode === currentSessionCode.value) resetView();
        if (persistentSessionCode === sessionCode) persistentSessionCode = '';
        drafts.delete(sessionCode);
        unsent.value = unsent.value.filter(item => item.code !== sessionCode);
        memory.forget(sessionCode);
        pendingRename.delete(sessionCode);
        knownContents.value.delete(sessionCode);
        if (!current || !isCurrent(revision)) return;
        switching.value = true;
        let next = latestOwned();
        if (!next && session.hasMore.value) {
          // 删除会把后续记录向前移动一位，沿旧页码续拉会漏掉移动到上一页的会话。
          await session.getSessions();
          if (!isCurrent(revision)) return;
          next = await findLatestOwned();
        }
        if (next) await openSession(next.sessionCode, { revision });
      });
    } catch (error) {
      events.report(error, 'deleteSession');
    } finally {
      deletingCode.value = '';
      if (current && isCurrent(revision)) switching.value = false;
    }
  };

  const renameSession = async (sessionCode: string, sessionName: string, explicit = false) => {
    if (!active || !sessionName.trim() || !belongsHere(sessionCode) || (explicit && !owned(sessionCode))) return;
    try {
      await session.updateSession({ sessionCode, sessionName: sessionName.trim() });
      pendingRename.delete(sessionCode);
      events.emit('rename', sessionCode);
    } catch (error) {
      events.report(error, 'renameSession');
    }
  };

  const autoRename = async (sessionCode: string, silent = false) => {
    if (!active || !belongsHere(sessionCode)) return;
    try {
      await session.renameSession(sessionCode);
      events.emit('auto-generate-name', sessionCode);
    } catch (error) {
      events.report(error, 'renameSession', undefined, !silent);
    }
    if (active) await session.getSessions()?.catch(error => events.report(error, 'loadHistory', undefined, false));
  };

  watch(
    () => agent.isChatting.value,
    (chatting, wasChatting) => {
      const sessionCode = currentSessionCode.value;
      if (chatting || !wasChatting || !sessionCode || !message.list.value.length || switching.value) return;
      if (pending && !pending.requested) return;
      savePosition(sessionCode);
      // 连接中断且没有收到结束事件时，消息会停在生成中
      for (const item of message.list.value) {
        const unfinished = item.status === MessageStatus.Streaming || item.status === MessageStatus.Pending;
        if (unfinished && item.role !== MessageRole.Interrupt) item.status = MessageStatus.Error;
      }
      if (cancelled) return;
      if (isLastUserMessage() && !protocolFailed) protocolError(new Error(t('暂未收到回复，可重新发送')));
      markUnanswered();
      // 多选工具定位问答组也依赖助手记录的持久化 ID。SDK 只回填发起读取时捕获的行。
      if (message.list.value.some(item => item.messageId && !item.id)) {
        message.syncMessageIds(sessionCode)?.catch(error => events.report(error, 'syncMessageIds', undefined, false));
      }
    }
  );

  return {
    agentName,
    allowResend,
    alertContext,
    bizId,
    ask,
    /** 按会话内容重新生成会话名称 */
    autoRenameSession: autoRename,
    chatLoading,
    cite,
    closeShortcut,
    conversationSettings,
    currentSession,
    currentSessionCode,
    deleteSession,
    discardEdit,
    displayMessages,
    enableChatSession,
    enablePopup,
    features,
    editMessage,
    editShortcutMessage,
    handleAgentAction,
    handleAgentFeedback,
    handleUserAction,
    hasContents,
    hasMoreSessions: session.hasMore,
    init,
    initFailed,
    initialized,
    inputShortcuts,
    inputValue,
    isClaw,
    isLoadingMoreSessions: session.isLoadingMore,
    loading,
    loadMoreSessions,
    messages,
    messageStatus,
    newChat,
    onHost,
    openShortcut,
    prompts,
    renameSession,
    retryEdit,
    selectedShortcut,
    selectShortcut,
    send,
    sendCardFollowup,
    sendExternal,
    setInputContent: (draft: string | TagSchema) => {
      draftContext = null;
      inputValue.value =
        typeof draft === 'string'
          ? draft
          : draft.map(line =>
              line.map(node => (node.type === 'tag' ? { ...node, data: { ...node.data } } : { ...node }))
            );
    },
    events,
    sessions,
    shortcuts,
    stop,
    submitShortcut,
    switchSession,
    toolsDisabled,
    unsentEdit,
    updateAgentInfo,
  };
};

export const useAiWhaleChat = (options: UseAiWhaleChatOptions) => {
  const { t } = useI18n();
  let scope = effectScope(true);
  const create = (bizId: null | number, restoreLatest: boolean) =>
    scope.run(() => createChatSession(bizId, restoreLatest, options, t))!;
  const active = shallowRef(create(normalizeBizId(options.getBizId()), true));
  let lastAlarmId = '';

  // 每个业务/告警持有独立的请求器、队列和响应式状态。延迟返回的旧请求无法覆盖新会话。
  const replaceSession = (bizId: null | number, restoreLatest = false) => {
    scope.stop();
    scope = effectScope(true);
    active.value = create(bizId, restoreLatest);
    lastAlarmId = '';
  };
  onScopeDispose(() => scope.stop());

  const restoreHost = () => {
    const hostBizId = normalizeBizId(options.getBizId());
    if (active.value.bizId === hostBizId) return false;
    replaceSession(hostBizId, true);
    return true;
  };

  const selectAlert = ({ alarmId, bizId }: AiWhaleAlertContext) => {
    const id = normalizeBizId(bizId);
    if (id === null || !alarmId) return null;
    if (active.value.bizId !== id || (lastAlarmId && alarmId !== lastAlarmId)) replaceSession(id);
    lastAlarmId = alarmId;
    return { alarmId, bizId: id };
  };

  const setDockContext = (context: AiWhaleAlertContext | null) => {
    if (!context) {
      active.value.alertContext.value = null;
      return;
    }
    const selected = selectAlert(context);
    if (!selected) {
      replaceSession(null);
      return;
    }
    active.value.alertContext.value = selected;
    void active.value.init();
  };

  const ask = (content: string, context: AiWhaleAlertContext) => {
    const selected = selectAlert(context);
    if (selected) return active.value.ask(content, selected);
    options.onError(t('请选择空间'));
  };

  return {
    get session() {
      return active.value;
    },
    ask,
    reset: () => replaceSession(normalizeBizId(options.getBizId())),
    restoreHost,
    setDockContext,
  };
};

export type AiWhaleChat = ReturnType<typeof useAiWhaleChat>;
