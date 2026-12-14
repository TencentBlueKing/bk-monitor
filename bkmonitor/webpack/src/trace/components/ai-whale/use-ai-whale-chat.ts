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
import { computed, effectScope, onScopeDispose, shallowReactive, shallowRef, watch } from 'vue';

import { type IUserMessage, MessageRole, MessageStatus } from '@blueking/chat-helper';
import { type Message, type Shortcut, type TagSchema, MessageStatus as ChatStatus } from '@blueking/chat-x';
import { type AIBluekingShortcut, AI_BLUEKING_SHORTCUTS } from 'monitor-pc/components/ai-whale/types';
import { useI18n } from 'vue-i18n';

import {
  type AiWhaleChatHelper,
  type ReportSuggestions,
  createAiWhaleChatHelper,
  createSessionCode,
  getSessionBizId,
  normalizeBizId,
} from './chat-client';
import { MAX_AUTO_HISTORY_PAGES } from './session-pagination';
import {
  type ShortcutValues,
  buildShortcutMessage,
  getShortcutValues,
  isTemporarySessionShortcut,
  toChatShortcut,
  withPageDefaults,
} from './shortcuts';

/** 内嵌到告警详情时，追问需要带上当前告警 */
export interface AiWhaleAlertContext {
  alarmId: string;
  bizId: number | string;
}

export interface UseAiWhaleChatOptions {
  getBizId: () => number | string;
  getRouteName?: () => string;
  onError: (message: string) => void;
}

type MessageProperty = IUserMessage['property'];

const LIKE_RATE = 5;
const UNLIKE_RATE = 0;
const PROMPT_SUGGESTION_URL = 'prompt_suggestion/';
const CARD_CONTEXT_SUFFIX = /\n\n\[卡片上下文\]\(#whale-context=[a-f0-9]{32}\.\d{1,2}\)\s*$/;
const noop = () => undefined;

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

const createChatSession = (
  bizId: null | number,
  restoreLatest: boolean,
  options: UseAiWhaleChatOptions,
  t: ReturnType<typeof useI18n>['t']
) => {
  let active = true;
  let draftContext: AiWhaleAlertContext | null = null;
  const alertContext = shallowRef<AiWhaleAlertContext | null>(null);
  let reportSuggestions: ReportSuggestions | undefined;
  const editStreams = shallowReactive(new Map<string, AiWhaleChatHelper>());
  const requestContext = {
    getBizId: () => bizId,
    getRouteName: options.getRouteName,
    isActive: () => active,
    pendingMessageIds: new Map<string, string>(),
  };
  const helper = createAiWhaleChatHelper({
    ...requestContext,
    onSuggestions: report => {
      if (active) reportSuggestions = report;
    },
  });
  const { agent, message, session } = helper;
  // 流式接口的错误会作为消息出现在对话里，不再额外提示
  helper.onError(
    error => {
      if (active) options.onError(error.message);
    },
    { ignoreErrors: ['chat_completion/', PROMPT_SUGGESTION_URL] }
  );

  const suggestions = shallowRef<string[]>([]);
  let suggestionRequest: AbortController | undefined;
  const clearSuggestions = () => {
    reportSuggestions = undefined;
    suggestionRequest?.abort();
    suggestionRequest = undefined;
    suggestions.value = [];
  };
  onScopeDispose(() => {
    active = false;
    clearSuggestions();
    agent.abortChat();
    for (const stream of editStreams.values()) stream.agent.abortChat();
    editStreams.clear();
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
  const sending = shallowRef(false);
  const stopping = shallowRef(false);
  const switching = shallowRef(false);

  /** 正在填写表单的指令 */
  let activeShortcut: AIBluekingShortcut | null = null;
  /** 临时会话结束后回到的常规会话 */
  let persistentSessionCode = '';
  /** 首轮回答完成后需要自动命名的会话 */
  const pendingRename = new Set<string>();
  let cancelRequested = false;
  let initPromise: null | Promise<void> = null;
  let configRequest: Promise<void> | undefined;
  let historyLoaded = false;
  let sessionQueue: Promise<unknown> = Promise.resolve();

  /** 会话的创建、切换、删除按顺序执行，避免消息列表被过期请求覆盖 */
  const enqueue = <T>(task: () => Promise<T> | T) => {
    const result = sessionQueue.then(task);
    sessionQueue = result.catch(noop);
    return result;
  };

  const currentSessionCode = computed(() => session.current.value?.sessionCode || '');
  // 只有从当前告警入口创建的会话才能继续诊断。历史标题可改名，不能用它判断归属。
  let alertSessionCode: null | string = null;
  // 停靠目标可以随页面变化，不能据此改写已有诊断会话的告警归属。
  const sessionAlarmId = shallowRef('');
  const isDiagnosis = () => !!alertSessionCode && currentSessionCode.value === alertSessionCode;
  // 首次从告警入口打开还没有会话。新建或删除后即使面板还停靠着，也不再是告警入口。
  const isAlertEntry = () => !!sessionAlarmId.value && !alertSessionCode && !currentSessionCode.value;
  const alertTitle = (alarmId: string) => t('分析告警 {alarmId}', { alarmId });
  const currentAlert = () =>
    isDiagnosis() && alertContext.value?.alarmId === sessionAlarmId.value ? alertContext.value : null;
  const currentEdit = computed(() => editStreams.get(currentSessionCode.value));
  // 展示和操作始终读取同一份原始消息，编辑流可能在切回后替换整个列表。
  const activeMessages = computed(() => (currentEdit.value ?? helper).message.list.value);
  const messages = computed(() => activeMessages.value as unknown as Message[]);
  // 仅处理展示字段，保留原始消息供鉴权追问、重发与历史持久化使用。
  const displayMessages = computed(() =>
    messages.value.map(item => {
      if (item.role === MessageRole.User && typeof item.content === 'string') {
        const content = item.content.replace(CARD_CONTEXT_SUFFIX, '');
        return content === item.content ? item : { ...item, content };
      }
      // chat-x 分组时会写入 status 和 toolMessage，不能改到历史与重发使用的原始消息。
      if (item.role === 'assistant' && item.toolCalls?.length) {
        return { ...item, toolCalls: item.toolCalls.map(call => ({ ...call })) };
      }
      // chat-x 按毫秒取余展示时长，先按毫秒舍入，避免浮点尾数和秒进位错误。
      if (
        'duration' in item &&
        typeof item.duration === 'number' &&
        item.duration > 0 &&
        !Number.isInteger(item.duration)
      ) {
        const duration = item.duration < 1 ? Number(item.duration.toFixed(3)) : Math.round(item.duration);
        return { ...item, duration };
      }
      return item;
    })
  );
  watch(currentSessionCode, clearSuggestions, { flush: 'sync' });

  const validSuggestions = (items: string[]) =>
    items.filter(item => typeof item === 'string' && item.trim() && item.length <= 60).slice(0, 3);

  const loadSuggestions = async (sessionCode: string) => {
    const last = message.list.value.at(-1);
    if (
      !active ||
      sessionCode !== currentSessionCode.value ||
      last?.role !== MessageRole.Assistant ||
      last.status !== MessageStatus.Complete
    )
      return;

    const report = reportSuggestions;
    clearSuggestions();
    if (report?.threadId === sessionCode && report.messageId && report.messageId === last.messageId) {
      suggestions.value = validSuggestions(report.questions);
      if (!report.questions.length || suggestions.value.length) return;
    }
    const request = new AbortController();
    suggestionRequest = request;
    try {
      const result = await helper.http.fetchClient.post<{ suggestions: string[] }>(
        PROMPT_SUGGESTION_URL,
        { session_code: sessionCode },
        { controller: request }
      );
      if (suggestionRequest === request && Array.isArray(result?.suggestions)) {
        suggestions.value = validSuggestions(result.suggestions);
      }
    } catch {
      // 追问建议加载失败时，保留正常聊天。
    } finally {
      if (suggestionRequest === request) suggestionRequest = undefined;
    }
  };
  const currentSession = computed(
    () => session.list.value.find(item => item.sessionCode === currentSessionCode.value) || session.current.value
  );
  // 旧会话没有业务字段，允许用户主动打开，由后端按当前业务复核历史卡片。
  const belongsHere = (code: string) => {
    const owner = getSessionBizId(code);
    return bizId !== null && (owner === null || owner === bizId);
  };
  const sessions = computed(() =>
    session.list.value.filter(item => !item.isTemporary && belongsHere(item.sessionCode))
  );
  const latestOwned = () => sessions.value.find(item => getSessionBizId(item.sessionCode) === bizId);
  // 调用方在会话队列中串行恢复，避免历史面板和自动恢复同时翻到同一页。
  const findLatestOwned = async () => {
    let latest = latestOwned();
    for (let added = 0; active && !latest && session.hasMore.value && added < MAX_AUTO_HISTORY_PAGES; added++) {
      const page = session.page.value;
      await session.loadMoreSessions();
      if (session.page.value <= page) break;
      latest = latestOwned();
    }
    return latest;
  };

  const loadMoreSessions = () => {
    const page = session.page.value;
    return enqueue(async () => {
      if (active && session.hasMore.value && session.page.value === page) await session.loadMoreSessions();
    }).catch(noop);
  };

  const isLastUserMessage = () => message.list.value.at(-1)?.role === MessageRole.User;
  const isStreaming = computed(() => Boolean(currentEdit.value) || agent.isChatting.value);
  const isGenerating = computed(() => sending.value || isStreaming.value || isLastUserMessage());
  const messageStatus = computed(() => {
    if (stopping.value) return ChatStatus.StopLoading;
    if (isStreaming.value) return ChatStatus.Streaming;
    return sending.value ? ChatStatus.Pending : ChatStatus.Complete;
  });
  const loading = computed(() => switching.value || message.isListLoading.value);
  const canFillSuggestion = computed(
    () =>
      !loading.value &&
      !message.isDeleteLoading.value &&
      !isGenerating.value &&
      !selectedShortcut.value &&
      !cite.value &&
      isEmptyDraft(inputValue.value)
  );

  const conversationSettings = computed(() => agent.info.value?.conversationSettings);
  const agentName = computed(() => agent.info.value?.agentName || '');
  /** 站点配置的指令与内置指令合并，同名以内置为准 */
  const shortcuts = computed<AIBluekingShortcut[]>(() => [
    ...AI_BLUEKING_SHORTCUTS,
    ...((conversationSettings.value?.commands || []) as unknown as AIBluekingShortcut[]).filter(
      command => !AI_BLUEKING_SHORTCUTS.some(item => item.id === command.id)
    ),
  ]);

  /** 本轮没有拿到任何回复时补一条提示，否则界面会一直处于等待状态 */
  const markUnanswered = () => {
    if (isStreaming.value || !isLastUserMessage()) return;
    message.plusMessage({
      content: t('暂未收到回复，可重新发送'),
      role: MessageRole.Assistant,
      sessionCode: currentSessionCode.value,
      status: MessageStatus.Error,
    });
  };

  const openSession = async (sessionCode: string) => {
    await session.chooseSession(sessionCode, { loadMessages: false });
    const editing = editStreams.get(sessionCode);
    if (editing) {
      message.list.value = editing.message.list.value;
      return;
    }
    await message.getMessages(sessionCode);
    markUnanswered();
    if (!sending.value) void loadSuggestions(sessionCode);
  };

  // 隐藏时只预取划词所需配置。会话和历史均按需加载，配置慢不应阻塞告警诊断。
  const warmup = () => {
    if (!active || bizId === null) return;
    configRequest ||= agent.getAgentInfo()?.catch(() => {
      configRequest = undefined;
    });
    return configRequest;
  };

  const refreshHistory = async () => {
    await session.getSessions();
    historyLoaded = true;
  };

  const loadHistory = () =>
    enqueue(async () => {
      if (active && bizId !== null && !historyLoaded) await refreshHistory();
    }).catch(noop);

  const init = (mode: 'alert' | 'normal' = 'normal') => {
    if (!active || bizId === null) return Promise.resolve();
    if (initPromise) return initPromise;
    const config = warmup();
    // 从告警进入时不恢复无关会话，历史面板首次展开再读取列表。
    if (mode === 'alert') {
      initPromise = Promise.resolve();
      return initPromise;
    }
    initPromise = enqueue(async () => {
      switching.value = true;
      try {
        await Promise.all([config, refreshHistory()]);
        const latest = active && restoreLatest && (await findLatestOwned());
        if (!active || !latest) return;
        await openSession(latest.sessionCode);
        persistentSessionCode = latest.sessionCode;
      } finally {
        switching.value = false;
      }
    }).catch(() => {
      initPromise = null;
    });
    return initPromise;
  };

  /** 清空当前视图，下一次发送时再创建或恢复会话 */
  const resetView = () => {
    agent.abortChat();
    session.current.value = null;
    alertSessionCode = null;
    sessionAlarmId.value = '';
    message.list.value = [];
  };

  const createSession = async (isTemporary: boolean, title?: string) => {
    if (!active || bizId === null) throw new Error(t('请选择空间'));
    const sessionCode = createSessionCode(bizId);
    await session.createSession({ isTemporary, sessionCode, sessionName: title || t('新会话') });
    if (!isTemporary) {
      persistentSessionCode = sessionCode;
      if (title) alertSessionCode = sessionCode;
      if (!title) pendingRename.add(sessionCode);
    }
    return sessionCode;
  };

  const ensureSession = (isTemporary: boolean, title?: string) =>
    enqueue(async () => {
      if (isTemporary) return createSession(true);
      const current = session.current.value;
      // 排队期间可能已经切换历史，诊断不能跟着写入新选中的会话。
      if (title && current && current.sessionCode !== alertSessionCode) return null;
      if (current && !current.isTemporary) return current.sessionCode;
      if (session.list.value.some(item => item.sessionCode === persistentSessionCode)) {
        await openSession(persistentSessionCode);
        return persistentSessionCode;
      }
      return createSession(false, title);
    });

  const stop = async () => {
    cancelRequested = true;
    // 用户消息还在保存时无法停止，等流开始后立即停止
    if (sending.value) return;
    const sessionCode = currentSessionCode.value;
    if (!sessionCode || stopping.value) return;
    stopping.value = true;
    try {
      await (currentEdit.value?.agent ?? agent).stopChat(sessionCode);
    } catch {
      // 错误已由全局处理器提示，界面上本轮已经封口
    } finally {
      stopping.value = false;
      if (active && sessionCode === currentSessionCode.value) markUnanswered();
    }
  };

  const runSend = async (send: () => Promise<boolean>) => {
    if (!active || bizId === null || sending.value) return false;
    clearSuggestions();
    sending.value = true;
    cancelRequested = false;
    try {
      await init();
      if (!active || cancelRequested || !(await send())) return false;
    } catch {
      if (active) markUnanswered();
      return false;
    } finally {
      sending.value = false;
    }
    if (cancelRequested) await stop();
    return true;
  };

  /** 保存用户消息并开始生成回答；prepare 返回本次使用的会话 */
  const dispatch = (content: string, property: MessageProperty, prepare: () => Promise<null | string>) =>
    runSend(async () => {
      const sessionCode = await prepare();
      if (!active || cancelRequested || !sessionCode) return false;
      await agent.chat(content, sessionCode, undefined, undefined, property);
      return true;
    });

  /** 输入框发送 */
  const sendInput = async (content: unknown, docSchema?: TagSchema, followupSession?: string) => {
    if (typeof content !== 'string' || !content.trim() || isGenerating.value) return;
    const extra: Record<string, unknown> = {};
    if (cite.value) extra.cite = cite.value;
    const entry = isAlertEntry() ? alertContext.value : null;
    const context = draftContext || currentAlert() || entry;
    if (context) extra.context = buildAlertExtraContext(context);
    const property: Record<string, unknown> = {};
    if (Object.keys(extra).length) property.extra = extra;
    if (hasTag(docSchema)) property.docSchema = docSchema;
    const draft = inputValue.value;
    const quoted = cite.value;
    const pendingContext = draftContext;
    draftContext = null;
    inputValue.value = '';
    cite.value = '';
    const sent = await dispatch(content, Object.keys(property).length ? property : undefined, () =>
      followupSession
        ? Promise.resolve(followupSession === currentSessionCode.value && !loading.value ? followupSession : null)
        : ensureSession(false, entry ? alertTitle(entry.alarmId) : undefined)
    );
    if (
      !sent &&
      active &&
      !inputValue.value &&
      !cite.value &&
      (!followupSession || followupSession === currentSessionCode.value)
    ) {
      draftContext = pendingContext;
      inputValue.value = followupSession ? content : draft;
      cite.value = quoted;
    }
  };

  const sendSuggestion = (question: string) => {
    const code = currentSessionCode.value;
    if (code && canFillSuggestion.value && suggestions.value.includes(question)) {
      return sendInput(question, undefined, code);
    }
  };

  /** 页面其他位置直接发起提问，会打断正在生成的回答 */
  const sendExternal = async (content: string) => {
    await init();
    if (isGenerating.value) await stop();
    const context = currentAlert();
    await dispatch(content, context ? { extra: { context: buildAlertExtraContext(context) } } : undefined, () =>
      ensureSession(false)
    );
  };

  /**
   * 业务侧发起提问，在当前会话继续对话：正在回复时只把内容填进输入框，
   * 不打断本轮回答，也不创建会话。
   */
  const ask = async (content: string, context: AiWhaleAlertContext) => {
    await init('alert');
    if (!active) return;
    if (isGenerating.value) {
      draftContext = context;
      inputValue.value = content;
      return;
    }
    const title = alertTitle(context.alarmId);
    await dispatch(content, { extra: { context: buildAlertExtraContext(context) } }, () => ensureSession(false, title));
  };

  const sendShortcut = async (shortcut: AIBluekingShortcut, values?: ShortcutValues) => {
    await init();
    if (isGenerating.value && !(currentEdit.value && isTemporarySessionShortcut(shortcut))) await stop();
    const { content, property } = buildShortcutMessage(shortcut, values);
    await dispatch(content, property, () => ensureSession(isTemporarySessionShortcut(shortcut)));
  };

  const closeShortcut = async () => {
    activeShortcut = null;
    selectedShortcut.value = null;
    if (!currentSessionCode.value && persistentSessionCode) {
      switching.value = true;
      try {
        await enqueue(() => openSession(persistentSessionCode));
      } finally {
        switching.value = false;
      }
    }
  };

  /** 打开指令表单；没有可填项的指令直接发送 */
  const openShortcut = async (shortcut: AIBluekingShortcut) => {
    await init();
    const target = withPageDefaults(shortcut);
    if (isGenerating.value && !(currentEdit.value && isTemporarySessionShortcut(target))) await stop();
    const chatShortcut = toChatShortcut(target);
    if (!chatShortcut.components?.length) {
      await sendShortcut(target);
      return;
    }
    // 一次性分析在空白的临时会话里进行
    if (isTemporarySessionShortcut(target)) await enqueue(resetView);
    activeShortcut = target;
    selectedShortcut.value = chatShortcut;
  };

  const selectShortcut = (shortcut: Shortcut) => {
    const target = shortcuts.value.find(item => item.id === shortcut.id);
    return target ? openShortcut(target) : undefined;
  };

  const submitShortcut = async (values: ShortcutValues) => {
    const shortcut = activeShortcut;
    if (!shortcut) return;
    activeShortcut = null;
    selectedShortcut.value = null;
    await sendShortcut(shortcut, values);
  };

  const indexOfMessage = (target: Message) =>
    messages.value.findIndex(
      item =>
        item === target ||
        (target.messageId && item.messageId === target.messageId) ||
        (target.id && item.id === target.id)
    );

  const userAt = (index: number) => {
    const item = activeMessages.value[index];
    if (item?.role !== MessageRole.User || (item.sessionCode && item.sessionCode !== currentSessionCode.value)) {
      return undefined;
    }
    return item;
  };

  /** 回复消息组所属的用户提问 */
  const findTurnUser = (group: Message[]) => {
    const index = group.length ? indexOfMessage(group[0]) : -1;
    for (let i = index; i >= 0; i--) {
      if (activeMessages.value[i].role === MessageRole.User) return userAt(i);
    }
    return undefined;
  };

  // SDK 切换会话时会中断同一 helper 的请求，流式事件也会直接写入它的消息列表。
  // 编辑已保存，使用独立的 helper 接收后续事件，允许用户立即离开或切回。
  const startEditStream = (sessionCode: string) => {
    const finish = () => {
      if (editStreams.get(sessionCode) !== stream) return;
      editStreams.delete(sessionCode);
      if (!active || currentSessionCode.value !== sessionCode) return;
      message.list.value = stream.message.list.value;
      finishTurn(sessionCode);
    };
    const stream = createAiWhaleChatHelper({
      ...requestContext,
      onStreamEnd: finish,
      onSuggestions: report => {
        if (active && currentEdit.value === stream) reportSuggestions = report;
      },
    });
    stream.session.current.value = session.current.value;
    stream.message.list.value = [...message.list.value];
    editStreams.set(sessionCode, stream);
    // 重连刷新不到原会话时 SDK 会静默退出，没有协议结束事件。移除流时一并解除监听。
    watch(
      () => editStreams.get(sessionCode) === stream && stream.session.current.value?.sessionCode === sessionCode,
      finish,
      { once: true }
    );
    // streamRequest 只等待发起请求，真正的流结束由协议回调通知。
    void Promise.resolve()
      .then(() => stream.agent.streamRequest({ sessionCode }))
      .catch(finish);
  };

  /** 先保存改写后的提问，再按旧轮次 ID 删除，避免停止或切换会话时丢失提问。 */
  const resend = async (target: IUserMessage, content: IUserMessage['content'], property?: MessageProperty) => {
    if (isGenerating.value || typeof content !== 'string') return;
    const index = message.list.value.indexOf(target);
    const sessionCode = currentSessionCode.value;
    if (index < 0 || !sessionCode || loading.value || message.isDeleteLoading.value) return;
    const isCurrent = () => active && sessionCode === currentSessionCode.value;
    await runSend(() =>
      enqueue(async () => {
        if (!isCurrent() || cancelRequested || loading.value || message.isDeleteLoading.value) return false;
        if (message.list.value[index] !== target) return false;

        // 与会话切换串行。只删除保存前的快照，补全直接使用这次保存的消息，不能再调用 chat 重复写入。
        const removed = message.list.value.slice(index);
        await message.createAndPlusMessage({
          content,
          property,
          role: MessageRole.User,
          sessionCode,
          status: MessageStatus.Complete,
        });
        if (!isCurrent()) return false;
        await message.deleteMessages(removed);
        if (!isCurrent()) return false;
        // 已提交的编辑必须启动一次补全，不能让删除期间的停止请求截断重发。
        cancelRequested = false;
        startEditStream(sessionCode);
        return true;
      })
    );
  };

  const deleteTurn = async (target: IUserMessage) => {
    const list = message.list.value;
    const start = list.indexOf(target);
    if (start < 0 || isGenerating.value) return;
    let end = start + 1;
    while (end < list.length && list[end].role !== MessageRole.User) end++;
    const code = currentSessionCode.value;
    const removed = list.slice(start, end);
    const removedLast = end === list.length;
    const previous = list[start - 1];
    try {
      await message.deleteMessages(removed);
    } catch {
      return;
    }
    if (removedLast && code === currentSessionCode.value && message.list.value.at(-1) === previous) {
      clearSuggestions();
      if (code) void loadSuggestions(code);
    }
  };

  const handleAgentAction = async (tool: { id?: string }, group: Message[]) => {
    if (tool.id === 'like' || tool.id === 'unlike') {
      return session.getSessionFeedbackReasons(tool.id === 'like' ? LIKE_RATE : UNLIKE_RATE)?.catch(() => []);
    }
    const user = findTurnUser(group);
    if (!user) return;
    if (tool.id === 'rebuild') await resend(user, user.content, toResendProperty(user.property));
    if (tool.id === 'delete') await deleteTurn(user);
  };

  const handleAgentFeedback = (tool: { id?: string }, group: Message[], labels: string[], comment: string) => {
    const user = findTurnUser(group);
    if (!user?.id || !currentSessionCode.value) return;
    session
      .postSessionFeedback({
        comment,
        labels,
        rate: tool.id === 'like' ? LIKE_RATE : UNLIKE_RATE,
        sessionCode: currentSessionCode.value,
        sessionContentIds: [user.id as unknown as number],
      })
      ?.catch(noop);
  };

  const handleUserAction = async (tool: { id?: string }, target: Message) => {
    if (tool.id !== 'delete') return;
    const user = userAt(indexOfMessage(target));
    if (user) await deleteTurn(user);
  };

  const editMessage = async (target: Message, content: unknown, docSchema?: TagSchema) => {
    const user = userAt(indexOfMessage(target));
    if (!user || typeof content !== 'string') return;
    // 编辑框只展示正文。历史卡片追问仍绑定原来的选区，由后端重新校验。
    const suffix = typeof user.content === 'string' ? user.content.match(CARD_CONTEXT_SUFFIX)?.[0] : undefined;
    const text = content.replace(CARD_CONTEXT_SUFFIX, '').trimEnd();
    if (!text) return;
    await resend(user, text + (suffix || ''), {
      ...toResendProperty(user.property),
      docSchema: hasTag(docSchema) ? docSchema : undefined,
    });
  };

  const editShortcutMessage = async (target: Message, values: ShortcutValues) => {
    const user = userAt(indexOfMessage(target));
    if (!user) return;
    const shortcut = shortcuts.value.find(item => item.id === user.property?.extra?.command);
    if (!shortcut) return;
    const { content, property } = buildShortcutMessage(shortcut, { ...getShortcutValues(user.property), ...values });
    await resend(user, content, property);
  };

  const clearDraft = () => {
    draftContext = null;
    inputValue.value = '';
    cite.value = '';
  };

  const newChat = async () => {
    await init();
    if (isGenerating.value && !currentEdit.value) await stop();
    activeShortcut = null;
    selectedShortcut.value = null;
    persistentSessionCode = '';
    clearDraft();
    await enqueue(resetView);
  };

  const switchSession = async (sessionCode: string) => {
    if (!belongsHere(sessionCode) || sessionCode === currentSessionCode.value) return;
    clearSuggestions();
    clearDraft();
    activeShortcut = null;
    selectedShortcut.value = null;
    switching.value = true;
    try {
      await enqueue(async () => {
        await openSession(sessionCode);
        persistentSessionCode = sessionCode;
      });
    } catch {
      // 错误已由全局处理器提示
    } finally {
      switching.value = false;
    }
  };

  const deleteSession = (sessionCode: string) =>
    enqueue(async () => {
      if (!belongsHere(sessionCode)) return;
      const isCurrent = sessionCode === currentSessionCode.value;
      // 先离开当前会话，否则 chat-helper 会自动选中并续传下一个会话
      if (isCurrent) {
        clearDraft();
        resetView();
      }
      if (persistentSessionCode === sessionCode) persistentSessionCode = '';
      await session.deleteSession(sessionCode);
      editStreams.get(sessionCode)?.agent.abortChat();
      editStreams.delete(sessionCode);
      if (!active || !isCurrent) return;
      let next = latestOwned();
      if (!next && session.hasMore.value) {
        // 删除会把后续记录向前移动一位，沿旧页码续拉会漏掉移动到上一页的会话。
        await refreshHistory();
        if (!active) return;
        next = await findLatestOwned();
      }
      if (!active || !next) return;
      await openSession(next.sessionCode);
      persistentSessionCode = next.sessionCode;
    }).catch(noop);

  const renameSession = (sessionCode: string, sessionName: string) =>
    belongsHere(sessionCode) ? session.updateSession({ sessionCode, sessionName })?.catch(noop) : undefined;

  const autoRename = async (sessionCode: string) => {
    if (!belongsHere(sessionCode)) return;
    try {
      await session.renameSession(sessionCode);
    } catch {
      // 命名失败保留默认名称
    }
    if (active) await refreshHistory().catch(noop);
  };

  const finishTurn = (sessionCode: string) => {
    if (!active || !sessionCode || sessionCode !== currentSessionCode.value || !message.list.value.length) return;
    // 连接中断且没有收到结束事件时，消息会停在生成中
    for (const item of message.list.value) {
      const unfinished = item.status === MessageStatus.Streaming || item.status === MessageStatus.Pending;
      if (unfinished && item.role !== MessageRole.Interrupt) item.status = MessageStatus.Error;
    }
    markUnanswered();
    // 删除、反馈都需要平台消息记录 ID
    if (message.list.value.some(item => item.role === MessageRole.User && !item.id)) {
      message.syncMessageIds(sessionCode)?.catch(noop);
    }
    if (pendingRename.delete(sessionCode)) autoRename(sessionCode);
    if (!cancelRequested && !switching.value) void loadSuggestions(sessionCode);
  };

  let streamingSession = '';
  watch(
    () => agent.isChatting.value,
    (chatting, wasChatting) => {
      if (chatting) streamingSession = currentSessionCode.value;
      else if (wasChatting && !currentEdit.value) finishTurn(streamingSession);
    }
  );

  return {
    agentName,
    alertContext,
    bizId,
    ask,
    canDiagnose: () => !initPromise || (!switching.value && (isDiagnosis() || isAlertEntry())),
    /** 按会话内容重新生成会话名称 */
    autoRenameSession: autoRename,
    canFillSuggestion,
    cite,
    closeShortcut,
    conversationSettings,
    currentSession,
    currentSessionCode,
    deleteSession,
    displayMessages,
    editMessage,
    editShortcutMessage,
    handleAgentAction,
    handleAgentFeedback,
    handleUserAction,
    hasMoreSessions: session.hasMore,
    init,
    inputValue,
    isLoadingMoreSessions: computed(() => session.isLoadingMore.value || session.isListLoading.value),
    loading,
    loadHistory,
    loadMoreSessions,
    messages,
    messageStatus,
    newChat,
    openShortcut,
    renameSession,
    selectedShortcut,
    selectShortcut,
    // SDK 第三个参数是中断选项，不能当成追问所属会话。
    send: (content: unknown, docSchema?: TagSchema) => sendInput(content, docSchema),
    sendExternal,
    sendShortcut,
    sendSuggestion,
    sessionAlarmId,
    sessions,
    shortcuts,
    stop,
    suggestions,
    submitShortcut,
    switchSession,
    warmup,
  };
};

export const useAiWhaleChat = (options: UseAiWhaleChatOptions) => {
  const { t } = useI18n();
  let scope = effectScope(true);
  const create = (bizId: null | number, restoreLatest: boolean) =>
    scope.run(() => createChatSession(bizId, restoreLatest, options, t))!;
  const active = shallowRef(create(normalizeBizId(options.getBizId()), true));

  // 每个业务/告警持有独立的请求器、队列和响应式状态。延迟返回的旧请求无法覆盖新会话。
  const replaceSession = (bizId: null | number, restoreLatest = false) => {
    scope.stop();
    scope = effectScope(true);
    active.value = create(bizId, restoreLatest);
  };
  onScopeDispose(() => scope.stop());

  const restoreHost = () => {
    const hostBizId = normalizeBizId(options.getBizId());
    if (active.value.bizId === hostBizId) return false;
    replaceSession(hostBizId, true);
    return true;
  };

  const selectAlert = ({ alarmId, bizId }: AiWhaleAlertContext, action: 'ask' | 'dock') => {
    const id = normalizeBizId(bizId);
    if (id === null || !alarmId) return null;
    const current = active.value;
    // 同业务普通会话手动停靠只更新面板位置。真正点击诊断时再隔离历史和正在进行的请求。
    const canDiagnose = current.canDiagnose();
    if (action === 'dock' && current.bizId === id && !canDiagnose) return { alarmId, bizId: id };
    const owner = current.sessionAlarmId.value;
    if (current.bizId !== id || (owner && alarmId !== owner) || !canDiagnose) {
      const docked = current.alertContext.value;
      replaceSession(id);
      if (docked?.alarmId === alarmId && docked.bizId === id) active.value.alertContext.value = docked;
    }
    active.value.sessionAlarmId.value = alarmId;
    return { alarmId, bizId: id };
  };

  const setDockContext = (context: AiWhaleAlertContext | null) => {
    if (!context) {
      active.value.alertContext.value = null;
      return;
    }
    const selected = selectAlert(context, 'dock');
    if (!selected) {
      replaceSession(null);
      return;
    }
    active.value.alertContext.value = selected;
    void active.value.init('alert');
  };

  const ask = (content: string, context: AiWhaleAlertContext) => {
    const selected = selectAlert(context, 'ask');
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
