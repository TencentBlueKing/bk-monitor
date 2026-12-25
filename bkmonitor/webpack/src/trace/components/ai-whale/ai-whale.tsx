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
import {
  type FunctionalComponent,
  type PropType,
  computed,
  defineComponent,
  h,
  nextTick,
  onBeforeUnmount,
  onMounted,
  provide,
  shallowRef,
  watch,
} from 'vue';

import {
  type AddToChatEvent,
  type DetailEvent,
  type PromptEvent,
  appendDiagnosisReference,
  createDefaultServices,
  createFormatTime,
  whaleCardsServicesKey,
  zhCnMessages,
} from '@blueking/ai-whale-cards';
import { createWhaleCardsGenerativeUi } from '@blueking/ai-whale-cards/generative-ui/vue';
import {
  type IInputMenuItem,
  type IToolBtn,
  type Message,
  type MessageSlotProps,
  type Shortcut,
  type TagSchema,
  AiSelection,
  CHAT_Z_INDEX,
  ChatContainer,
  EditIcon,
  MessageRender,
  MessageStatus,
  MessageToolsStatus,
  RebuildIcon,
  showToast,
  useToastContainerProvider,
} from '@blueking/chat-x';
import { Input, Loading, Popover } from 'bkui-vue';
import { Close as CloseLineIcon, Done as DoneIcon } from 'bkui-vue/lib/icon';
import { getTimezone } from 'monitor-common/utils/timezone';
import { useI18n } from 'vue-i18n';

import whaleLogo from '../../static/img/ai-logo.svg';
import { adaptDiagnosisCards, resolveCardLink } from './diagnosis-cards';
import { trackFileMention } from './file-mention-caret';
import {
  AsideIcon,
  BluekingAssistantIcon,
  CloseIcon,
  FloatModeIcon,
  FullScreenModeIcon,
  HistoryIcon,
  ModeIcon,
  MoreIcon,
  NewChatIcon,
  ResizeHintIcon,
  SidebarModeIcon,
} from './icons';
import Nimbus from './nimbus';
import { actionKey, collectVisibleTurns, getMessageTools } from './selection-tools';
import SessionHistory from './session-history';
import { CITE_SHORTCUT_ID, getSelectionShortcuts, toChatShortcut } from './shortcuts';
import { useAiSelection } from './use-ai-selection';
import { useAiWhaleChat } from './use-ai-whale-chat';
import { RESIZE_EDGES, useWindowFrame } from './use-window-frame';
import { createAsideFullscreen, isWhaleShortcut } from './window-preferences';

import type { AiWhaleRenderers } from './mount-options';
import type {
  AIBluekingShortcut,
  AiWhaleDockHandle,
  AiWhaleDockOptions,
  AiWhaleEventListener,
  AiWhaleInstance,
  AiWhaleMountOptions,
  AiWhaleSelectionAction,
  AiWhaleSessionOptions,
  AiWhaleSettings,
  AiWhaleSidebarHandle,
  AiWhaleSidebarTarget,
} from 'monitor-pc/components/ai-whale/types';
import type { Props as TippyProps } from 'tippy.js';

import './ai-whale.scss';
import '@blueking/ai-whale-cards/vue3/vue3.css';
import '@blueking/chat-x/dist/index.css';

/** 组件暴露给挂载方的实例方法 */
export type AiWhaleExposed = Omit<AiWhaleInstance, 'unmount'>;

interface DockState {
  options: AiWhaleDockOptions;
  /** 退出内嵌后恢复的浮窗显示状态 */
  previousVisible: boolean;
  token: symbol;
}

/** 侧边栏只在停靠到告警详情时出现 */
type WindowMode = 'float' | 'fullScreen' | 'sidebar';

/** 提示浮层挂在 body 上，需要盖在小鲸窗口之上 */
const TOOLTIP_Z_INDEX = CHAT_Z_INDEX + 1;
/** 历史面板与图标之间的间距，与 ai-blueking 一致 */
const HISTORY_OFFSET = 8;
const FULLSCREEN_HINT_DURATION = 2500;

/** 与 ai-blueking 的 v-bk-tooltips 外观一致的深色提示 */
const tooltip = (content: string, options: Partial<TippyProps> = {}) => ({
  content,
  theme: 'ai-whale-tooltip',
  zIndex: TOOLTIP_Z_INDEX,
  // 内容为空时不弹出
  onShow: (instance: { props: { content: unknown } }) => Boolean(instance.props.content),
  ...options,
});
const EDITOR_SELECTOR = '.ai-chat-input-container .ai-slash-input[contenteditable="true"]';
const MAIN_EDITOR_SELECTOR = '.ai-chat-input-container:not(.user-edit-input) .ai-slash-input[contenteditable="true"]';

/** 机器人配置既可能是客服网页，也可能直接唤起企业微信。只允许后者的指定联系人会话。 */
const getAssistantLink = (link: string) => {
  if (!link) return '';
  try {
    const url = new URL(link);
    if (url.protocol === 'https:' || url.protocol === 'http:') return url.href;
    if (url.protocol !== 'wxwork:' || url.host !== 'message' || url.username || url.password) return '';
    if (url.pathname && url.pathname !== '/') return '';
    // 机器人用 uin 标识客服，告警页使用 username。原样传递链接，避免改写客户端参数。
    const recipient = url.searchParams.get('uin')?.trim() || url.searchParams.get('username')?.trim();
    return recipient ? link.trim() : '';
  } catch {
    return '';
  }
};

/** 让卡片包生成标题、引用和追问。直接传入整份草稿会把同组字段拼回首次出现的标题下。 */
const appendCardReference = (value: string | TagSchema, event: AddToChatEvent): string | TagSchema => {
  const lines: TagSchema =
    typeof value === 'string' ? value.split(/\r\n?|\n/).map(text => [{ text, type: 'text' }]) : value;
  const [heading, entry] = appendDiagnosisReference([], event) as TagSchema;
  const tag = entry.find(node => node.type === 'tag');
  const reference = (node: TagSchema[number][number]) =>
    node.type === 'tag' && node.data.type === tag.data.type ? node.data : undefined;
  if (lines.some(line => line.some(node => reference(node)?.value === tag.data.value))) return value;

  // chat-x 清空或发送后可能留有空段落。仅去掉末尾空行，保留正文分段和文件等标签。
  const last = lines.findLastIndex(line => line.some(node => node.type === 'tag' || node.text.trim()));
  const draft = lines.slice(0, last + 1);
  // 只复用草稿末尾这一组的标题，不跨越用户新写的正文。
  const section = draft.findLast(line => !line.some(reference));
  const title = section?.length === 1 && section[0].type === 'text' ? section[0].text : undefined;
  if (heading[0].type !== 'text' || title !== heading[0].text) draft.push(heading);
  draft.push(entry);
  return draft;
};

export default defineComponent({
  name: 'AiWhale',
  props: {
    settings: Object as PropType<AiWhaleSettings>,
    renderers: Object as PropType<AiWhaleRenderers>,
    canToggle: Function as PropType<() => boolean>,
    onCardDrawer: Function as PropType<AiWhaleMountOptions['onCardDrawer']>,
    onEvent: Function as PropType<AiWhaleEventListener>,
    getBizId: {
      type: Function as PropType<() => number | string>,
      required: true,
    },
    getRouteName: {
      type: Function as PropType<() => string>,
      default: undefined,
    },
    /** 宿主是否已展示小鲸入口 */
    entryEnabled: Boolean,
    standalone: Boolean,
  },
  emits: {
    visibleChange: (_visible: boolean) => true,
  },
  setup(props, { emit, expose }) {
    const { t, te } = useI18n();
    const listeners = new Set<AiWhaleEventListener>();
    if (props.onEvent) listeners.add(props.onEvent);
    const publish: AiWhaleEventListener = event => {
      for (const listener of listeners) {
        try {
          listener(event);
        } catch {
          // 业务订阅回调不能中断协议事件处理。
        }
      }
    };
    const windowRef = shallowRef<HTMLElement>();
    const toastHost = shallowRef<HTMLElement>();
    const activeFullscreen = () => {
      const element = document.fullscreenElement;
      return element && windowRef.value?.contains(element) ? (element as HTMLElement) : undefined;
    };
    const toastContainer = () => activeFullscreen() || toastHost.value;
    useToastContainerProvider(toastContainer);
    const notify = (message: string) => showToast({ message, theme: 'error' }, toastContainer());
    const chat = useAiWhaleChat({
      getBizId: props.getBizId,
      getRouteName: props.getRouteName,
      settings: props.settings,
      onEvent: publish,
      onError: notify,
    });
    const frame = useWindowFrame(event =>
      publish({
        ...event,
        bizId: chat.session.bizId,
        sessionCode: chat.session.currentSessionCode.value,
      })
    );

    // 卡片文案先走项目 i18n，没有翻译时用卡片包自带的中文
    const formatCardText = (key: string, params?: Record<string, number | string>) => {
      const source = zhCnMessages[key] ?? key;
      if (te(source)) return t(source, params ?? {});
      if (!params) return source;
      return source.replace(/\{(\w+)\}/g, (match, name: string) => (name in params ? String(params[name]) : match));
    };
    const timezone = shallowRef(getTimezone());
    const refreshTimezone = () => {
      timezone.value = getTimezone();
    };
    const formatTime = computed(() => createFormatTime(timezone.value));
    const getOverlayContainer = () => activeFullscreen() || document.body;
    const cardServices = {
      ...createDefaultServices(),
      formatTime: (timestamp: number) => formatTime.value(timestamp),
      getOverlayContainer,
      t: formatCardText,
    };
    provide(whaleCardsServicesKey, cardServices);

    const chatRef = shallowRef<{ exitShareMode: () => void }>();
    const selectionActions = shallowRef<AiWhaleSelectionAction[]>([]);
    const visible = shallowRef(false);
    /** 首次打开前不渲染对话组件 */
    const rendered = shallowRef(false);
    const historyVisible = shallowRef(false);
    const assistantLink = shallowRef('');
    const isEntryEnabled = shallowRef(props.entryEnabled);
    const selectionEnabled = computed(() => isEntryEnabled.value && chat.session.enablePopup.value);
    const {
      dismissSelection, handleSelectionChange, handleSelectionVisible, selectionExcludes, selectionKey, selectionText, selectionVisible,
    } = useAiSelection(document, () => selectionEnabled.value);
    const prepareEntry = () => {
      if (!isEntryEnabled.value) return;
      if (props.standalone) chat.session.preparePopup();
      else void chat.session.init();
    };
    const dock = shallowRef<DockState | null>(null);
    const fullscreen = createAsideFullscreen(() => windowRef.value);
    const asideCollapsed = shallowRef(true);
    const modeMenuVisible = shallowRef(false);
    const modeMenuRef = shallowRef<{ hide: () => void }>();
    const moreMenuVisible = shallowRef(false);
    const moreMenuRef = shallowRef<{ hide: () => void }>();
    const renameVisible = shallowRef(false);
    const renameDraft = shallowRef('');
    const renameInputRef = shallowRef<{ $el?: HTMLElement }>();
    const autoRenaming = shallowRef(false);
    const creatingChat = shallowRef(false);
    /** 历史面板位置：右边缘与历史图标对齐，显示在图标下方 */
    const historyPosition = shallowRef({ right: 0, top: 0 });
    /** 告警详情注册的侧边栏位置，有它时模式菜单才出现「侧边栏」 */
    const sidebar = shallowRef<null | { target: AiWhaleSidebarTarget; token: symbol }>(null);
    let fullscreenSidebarToken: symbol | undefined;
    // 浮层挂到 body，避免被窗口裁剪
    const commonTippyOptions = { appendTo: getOverlayContainer };

    const registerSelectionAction = (action: AiWhaleSelectionAction) => {
      if (!action.id || !action.name || !action.onConfirm) return () => undefined;
      const entry = { ...action };
      selectionActions.value = [...selectionActions.value.filter(item => item.id !== entry.id), entry];
      return () => {
        selectionActions.value = selectionActions.value.filter(item => item !== entry);
      };
    };
    // 停靠的告警可能来自其他空间，当前页面注册的业务操作不能读取该空间的问答。
    const currentActions = computed(() => (chat.session.onHost() ? selectionActions.value : []));
    const messageTools = computed(() => getMessageTools(chat.session.features.value, currentActions.value));
    // 当前 chat-x 的底部指令表单没有提交禁用参数。只锁定提交按钮，保留填写和取消，
    // 不影响消息里的历史表单。异步校验结束时 submitShortcut 还会复核会话状态。
    watch(
      [
        windowRef,
        () => chat.session.selectedShortcut.value,
        () => chat.session.messageStatus.value,
        () => chat.session.canSteer.value,
      ],
      ([root, form, status, canSteer], _, cleanup) => {
        if (!root || !form?.components?.length || status === MessageStatus.Complete || canSteer) return;
        const button = root.querySelector<HTMLButtonElement>(
          '.ai-chat-container-resize-layout > main > .ai-shortcut-render .shortcut-footer > button:first-child'
        );
        if (!button || button.disabled) return;
        const previous = button.title;
        button.disabled = true;
        button.title = t('请等待本轮回复结束后再提交指令');
        cleanup(() => {
          button.disabled = false;
          button.title = previous;
        });
      },
      { flush: 'post' }
    );
    // chat-x 每次分组都会为每一行重新绑定用户操作。只给提问传工具状态，回调保持引用并转发到最新的插槽。
    const userBindings = new WeakMap<Message, (slot: MessageSlotProps) => MessageSlotProps>();
    const getMessageProps = (slot: MessageSlotProps): MessageSlotProps => {
      const { message, onForkSourceClick, onInterruptResume } = slot;
      if (message.role !== 'user') return { message, onForkSourceClick, onInterruptResume };
      let bind = userBindings.get(message);
      if (!bind) {
        let current = slot;
        const actions: Pick<MessageSlotProps, 'onAction' | 'onInputConfirm' | 'onShortcutConfirm'> = {
          onAction: (...args) => current.onAction?.(...args),
          onInputConfirm: async (...args) => current.onInputConfirm?.(...args),
          onShortcutConfirm: async (...args) => current.onShortcutConfirm?.(...args),
        };
        bind = next => {
          current = next;
          return { ...next, ...actions };
        };
        userBindings.set(message, bind);
      }
      return bind(slot);
    };
    const confirmSelection = async (selected: Message[], source?: IToolBtn) => {
      const current = chat.session;
      if (!source?.triggerSelection || current.toolsDisabled.value) return;
      const action = currentActions.value.find(item => actionKey(item) === source.id);
      if (!action) return;
      const turns = collectVisibleTurns(current.displayMessages.value, selected);
      const sessionCode = current.currentSessionCode.value;
      try {
        if (!turns.length) throw new Error(t('请先选择对话'));
        await action.onConfirm(turns);
        if (current === chat.session && current.currentSessionCode.value === sessionCode) {
          publish({
            type: 'selection',
            actionId: action.id,
            count: turns.length,
            bizId: current.bizId,
            sessionCode,
          });
        }
      } catch (error) {
        if (current === chat.session && current.currentSessionCode.value === sessionCode) {
          current.events.report(error, 'selection');
        }
      }
    };
    watch(
      [() => chat.session.bizId, () => chat.session.currentSessionCode.value, () => chat.session.loading.value],
      () => {
        chatRef.value?.exitShareMode();
      },
      { flush: 'sync' }
    );

    watch(
      visible,
      value => {
        if (value) {
          refreshTimezone();
          if (!dock.value) frame.restore();
          rendered.value = true;
        } else {
          chatRef.value?.exitShareMode();
          asideCollapsed.value = true;
          frame.hide();
        }
        emit('visibleChange', value);
        publish({
          type: 'visible-change',
          visible: value,
          bizId: chat.session.bizId,
          sessionCode: chat.session.currentSessionCode.value,
        });
      },
      { flush: 'sync' }
    );

    const hide = () => {
      visible.value = false;
      // 跨业务诊断结束，恢复页面业务的划词配置；同业务收起时仍保留会话。
      if (chat.restoreHost()) prepareEntry();
    };

    const undock = (token: symbol) => {
      const current = dock.value;
      if (current?.token !== token) return;
      dock.value = null;
      frame.stopFollow();
      if (current.previousVisible) visible.value = true;
      else hide();
    };

    /** 占位节点已不在页面上时退出内嵌，宿主销毁子应用时可能来不及通知 */
    const releaseStaleDock = () => {
      const current = dock.value;
      if (current && !current.options.el.isConnected) undock(current.token);
    };

    const open = (options?: AiWhaleSessionOptions, source?: 'popup') => {
      releaseStaleDock();
      if (!visible.value) chat.restoreHost();
      visible.value = true;
      return chat.session.init(options, source);
    };

    /** 告警详情渲染好侧栏占位节点后调用 */
    const dockWindow = (options: AiWhaleDockOptions): AiWhaleDockHandle => {
      const token = Symbol('ai-whale-dock');
      const previousVisible = dock.value ? dock.value.previousVisible : visible.value;
      dock.value = { options, previousVisible, token };
      void chat.initForBusiness(options.bizId);
      historyVisible.value = false;
      rendered.value = true;
      visible.value = true;
      frame.follow(options.el);
      return { undock: () => undock(token) };
    };

    /** 退出内嵌：由告警详情收起占位节点，keepVisible 决定退出后是否以浮窗继续显示 */
    const exitDock = (keepVisible: boolean) => {
      const current = dock.value;
      if (!current) return;
      dock.value = { ...current, previousVisible: keepVisible };
      current.options.onClose?.();
      // 告警详情可能下一帧才卸载。此处先释放旧句柄，避免卸载回调覆盖随后打开的浮窗。
      undock(current.token);
    };

    const close = () => {
      releaseStaleDock();
      historyVisible.value = false;
      renameVisible.value = false;
      if (dock.value) exitDock(false);
      else hide();
    };

    const registerSidebar = (target: AiWhaleSidebarTarget): AiWhaleSidebarHandle => {
      const token = Symbol('ai-whale-sidebar');
      sidebar.value = { target, token };
      return {
        unregister: () => {
          if (sidebar.value?.token === token) sidebar.value = null;
        },
      };
    };

    const toggle = () => {
      releaseStaleDock();
      if (visible.value) close();
      else open();
    };

    // 首页提问、仪表盘指令属于页面业务。窗口里的输入和卡片追问仍属于正在查看的会话。
    const openForPage = (options?: AiWhaleSessionOptions) => {
      releaseStaleDock();
      if (chat.restoreHost()) {
        historyVisible.value = false;
        renameVisible.value = false;
        exitDock(true);
      }
      return open(options);
    };

    const sendMessage = (content: string) => {
      openForPage();
      return chat.session.sendExternal(content);
    };

    const showShortcut = (shortcut: AIBluekingShortcut, text?: string, direct = false) => {
      openForPage();
      return chat.session.openShortcut(shortcut, direct, text);
    };

    const pageVersion = shallowRef(0);
    const pageChanged = () => {
      pageVersion.value++;
    };
    const availableShortcuts = computed(() => {
      // 主站用 hash 路由，应用名变化不会触发独立 Vue3 根组件重渲染。
      void pageVersion.value;
      return chat.session.inputShortcuts();
    });
    const inputShortcuts = computed(() => {
      const items = availableShortcuts.value.map(item => toChatShortcut(item));
      // 宿主可以临时选择一个不在常驻菜单里的无表单指令，chat-x 通过列表查找选中标签。
      const selected = chat.session.selectedShortcut.value;
      if (selected && !selected.components?.length && !items.some(item => item.id === selected.id))
        items.push(selected);
      return items;
    });
    const menuSources = computed<IInputMenuItem[]>(() => [
      ...chat.session.menuSources.value,
      ...chat.session.prompts.value.map((text, index) => ({
        type: 'prompt' as const,
        id: `prompt-${index}`,
        name: text,
        content: text,
      })),
    ]);
    const selectionShortcuts = computed<Shortcut[]>(() => [
      { components: [], id: CITE_SHORTCUT_ID, name: t('添加到聊天') },
      // 其他空间的告警只允许用户主动引用页面文本，不向页面过滤器传递该空间的指令。
      ...getSelectionShortcuts(selectionText.value, chat.session.onHost() ? availableShortcuts.value : [])
        .filter(item => props.settings?.shortcutFilter?.(item, selectionText.value) !== false)
        .map(item => toChatShortcut(item)),
    ]);

    const handleSelectionShortcut = async (shortcut: Shortcut, text: string, current: typeof chat.session) => {
      if (current !== chat.session || !selectionEnabled.value || !text.trim() || props.canToggle?.() === false) return;
      selectionVisible.value = false;
      const target = availableShortcuts.value.find(item => item.id === shortcut.id);
      if (shortcut.id !== CITE_SHORTCUT_ID && (!current.onHost() || !target)) return;
      await open(undefined, 'popup');
      // 首次唤起时先让 chat-x 完成快捷栏的挂载测量，再用选中的指令表单替换它。
      if (target) await nextTick();
      if (current !== chat.session || !visible.value || !selectionEnabled.value || props.canToggle?.() === false) return;
      if (shortcut.id === CITE_SHORTCUT_ID) current.cite.value = text;
      else await current.openShortcut(target, false, text, 'popup');
      await nextTick();
      if (current === chat.session && visible.value) {
        const selector = current.selectedShortcut.value?.components?.length
          ? '.ai-shortcut-render :is(input, textarea):not([disabled])'
          : MAIN_EDITOR_SELECTOR;
        windowRef.value?.querySelector<HTMLElement>(selector)?.focus();
      }
    };

    // 编辑历史消息使用独立的 ChatInput，两个入口都从实际输入 @ 的编辑器开始跟踪。
    let fileMention: AbortController | undefined;
    const handleBeforeInput = (event: Event) => {
      const editor = event.target;
      if (
        !('data' in event) ||
        event.data !== '@' ||
        !(editor instanceof HTMLElement) ||
        !editor.matches(EDITOR_SELECTOR)
      )
        return;
      fileMention?.abort();
      fileMention = trackFileMention(editor);
    };

    const handleCardFollowup = (event: MouseEvent) => {
      if (!(event.target instanceof Element)) return;
      const link = event.target.closest<HTMLAnchorElement>('a[href]');
      if (link?.origin !== location.origin || link.pathname !== location.pathname || link.search !== location.search)
        return;
      const match = /^#whale-followup=([a-f0-9]{32}\.[0-9]{1,2})$/.exec(link.hash);
      if (!match) return;
      event.preventDefault();
      event.stopPropagation();
      if (chat.session.loading.value || chat.session.messageStatus.value !== MessageStatus.Complete) return;
      chat.session.sendCardFollowup(
        `${link.textContent?.trim() || t('追问')}\n\n[卡片上下文](#whale-context=${match[1]})`
      );
    };

    const generativeUi = createWhaleCardsGenerativeUi({
      onAddToChat: (event: AddToChatEvent) => {
        chat.session.inputValue.value = appendCardReference(chat.session.inputValue.value, event);
      },
      onDetail: async ({ blockId, blockType, interaction }: DetailEvent) => {
        if (interaction.type === 'link') {
          const link = resolveCardLink(interaction.target, window.location.href);
          if (link) window.open(link, '_blank', 'noopener,noreferrer');
          else notify(t('卡片链接无效'));
          return;
        }
        if (interaction.type === 'drawer') {
          if (!props.onCardDrawer) return notify(t('卡片详情暂不可用'));
          try {
            await props.onCardDrawer({ blockId, blockType, interaction });
          } catch {
            notify(t('卡片详情暂不可用'));
          }
          return;
        }
        if (interaction.type === 'error') notify(interaction.message);
      },
      onPrompt: (event: PromptEvent) => {
        if (!chat.session.loading.value && chat.session.messageStatus.value === MessageStatus.Complete)
          chat.session.sendCardFollowup(event.text);
      },
      services: cardServices,
    });

    adaptDiagnosisCards(generativeUi.registry);

    const handleSelectSession = (sessionCode: string) => {
      historyVisible.value = false;
      chat.session.switchSession(sessionCode);
    };

    const hasSessionContents = computed(() =>
      Boolean(chat.session.currentSessionCode.value && chat.session.hasContents.value)
    );

    /** 当前已是新会话或正在创建时不再新建 */
    const handleNewChat = async () => {
      if (creatingChat.value || !hasSessionContents.value || !showNewChat.value) return;
      historyVisible.value = false;
      creatingChat.value = true;
      try {
        await chat.session.newChat();
      } finally {
        creatingChat.value = false;
      }
    };

    const showNewChat = computed(
      () => chat.session.enableChatSession.value && props.settings?.showNewChatIcon !== false
    );
    const showHistory = computed(
      () => chat.session.enableChatSession.value && props.settings?.showHistoryIcon !== false
    );
    const showRename = computed(
      () => props.settings?.showMoreIcon !== false && props.settings?.dropdownMenuConfig?.showRename !== false
    );
    const showAutoGenerate = computed(
      () => props.settings?.showMoreIcon !== false && props.settings?.dropdownMenuConfig?.showAutoGenerate !== false
    );
    watch(showHistory, enabled => {
      if (!enabled) historyVisible.value = false;
    });
    watch(
      [() => chat.session.bizId, selectionEnabled],
      ([biz, enabled], [previousBiz]) => {
        if (biz !== previousBiz || !enabled) {
          selectionText.value = '';
          selectionVisible.value = false;
        }
      },
      { flush: 'sync' }
    );

    const toggleHistory = (event: MouseEvent) => {
      if (!showHistory.value) return;
      if (historyVisible.value) {
        historyVisible.value = false;
        return;
      }
      const trigger = (event.currentTarget as HTMLElement).getBoundingClientRect();
      const frameRect = windowRef.value?.getBoundingClientRect();
      if (frameRect) {
        historyPosition.value = {
          right: Math.max(0, frameRect.right - trigger.right),
          top: trigger.bottom - frameRect.top + HISTORY_OFFSET,
        };
      }
      moreMenuRef.value?.hide();
      historyVisible.value = true;
      chat.session.events.emit('history-click');
    };

    /** 点击历史面板、触发按钮和面板里的确认框、提示以外的地方时收起 */
    const handleHistoryOutside = (event: PointerEvent) => {
      const target = event.target as Element | null;
      if (!target?.closest) return;
      if (target.closest('.ai-whale-history, [data-history-trigger], [class*="pop-confirm"], .tippy-box')) return;
      historyVisible.value = false;
    };
    watch(historyVisible, value => {
      if (value) document.addEventListener('pointerdown', handleHistoryOutside, true);
      else document.removeEventListener('pointerdown', handleHistoryOutside, true);
    });

    const windowMode = computed<WindowMode>(() => {
      if (dock.value) return 'sidebar';
      return frame.fullScreen.value ? 'fullScreen' : 'float';
    });

    const sidebarAvailable = computed(() => Boolean(dock.value || sidebar.value));
    const isWindowFullscreen = computed(() => visible.value && windowMode.value === 'fullScreen');
    const showFullscreenHint = shallowRef(false);

    watch(
      isWindowFullscreen,
      (active, _, onCleanup) => {
        showFullscreenHint.value = active;
        if (!active) {
          fullscreenSidebarToken = undefined;
          return;
        }
        const timer = setTimeout(() => {
          showFullscreenHint.value = false;
        }, FULLSCREEN_HINT_DURATION);
        onCleanup(() => clearTimeout(timer));
      },
      { flush: 'sync' }
    );

    const switchMode = (mode: WindowMode) => {
      if (mode === windowMode.value) return;
      historyVisible.value = false;
      modeMenuVisible.value = false;
      if (mode === 'sidebar') {
        // 告警详情渲染占位节点后再调用 dock
        frame.fullScreen.value = false;
        sidebar.value?.target.onOpen();
        return;
      }
      // 退出停靠会销毁占位节点。只记住原告警的注册标识，不复用旧 DOM 或新的告警位置。
      const origin = dock.value?.options;
      const registered = sidebar.value;
      // 普通浮窗可能同时缺少停靠来源和侧栏，不能把两个缺失的告警 ID 当成匹配。
      fullscreenSidebarToken =
        mode === 'fullScreen' &&
        origin !== undefined &&
        registered !== null &&
        registered.target.alarmId === origin.alarmId &&
        registered.target.bizId === origin.bizId
          ? registered.token
          : undefined;
      frame.fullScreen.value = mode === 'fullScreen';
      // 内嵌时切到悬浮或全屏，退出内嵌后窗口继续显示
      exitDock(true);
    };

    const diagnoseAlert: AiWhaleExposed['diagnoseAlert'] = ({ alarmId, bizId, openInSidebar }) => {
      releaseStaleDock();
      if (openInSidebar) {
        // 主站懒加载期间，详情可能已关闭或切换。过期的诊断不能占用其他告警的侧栏。
        const target = sidebar.value?.target;
        if (!target || target.alarmId !== alarmId || target.bizId !== bizId) return;
        // 由 dockWindow 首次显示，避免闪出浮窗或退出详情时误恢复浮窗。
        switchMode('sidebar');
      } else {
        visible.value = true;
      }
      chat.ask(t('帮我分析告警ID为{alarmId}的告警事件', { alarmId }), { alarmId, bizId });
    };

    /** 与 ai-blueking 一致：展开时侧栏随窗口加宽同时出现，收起时侧栏先消失再缩窄 */
    const setAsideCollapsed = (collapsed: boolean) => {
      if (asideCollapsed.value === collapsed) return;
      const apply = () => {
        asideCollapsed.value = collapsed;
      };
      if (collapsed) frame.collapseAside(apply);
      else frame.expandAside(apply);
    };

    // chat-x 加载中不会挂载侧栏。只在窗口首次就绪时恢复，切换模式、历史会话不重复申请全屏。
    let pendingRestore = false;
    watch(
      [visible, () => chat.session.initialized.value && !chat.session.loading.value],
      ([showing, ready], [wasShowing]) => {
        if (!showing) {
          pendingRestore = false;
          if (wasShowing) fullscreen.close();
          return;
        }
        if (!wasShowing) pendingRestore = true;
        if (!pendingRestore || !ready) return;
        pendingRestore = false;
        void fullscreen.restore(() => setAsideCollapsed(false));
      },
      { flush: 'post' }
    );

    /** 用户拖动侧栏分隔线时记住宽度 */
    const handleAsideResize = (collapsed: boolean, width: number) => {
      if (!collapsed) frame.setAsideWidth(width);
    };

    const sessionTitle = computed(
      () =>
        `${chat.session.agentName.value || t('AI 小鲸')}-${chat.session.currentSession.value?.sessionName || t('新会话')}`
    );

    const cancelRename = () => {
      renameVisible.value = false;
      renameDraft.value = '';
    };

    /** 重命名浮层显示在标题下方，打开后聚焦并选中原名称 */
    const startRename = () => {
      if (!hasSessionContents.value || !showRename.value) return;
      moreMenuRef.value?.hide();
      renameDraft.value = chat.session.currentSession.value?.sessionName || '';
      renameVisible.value = true;
      nextTick(() => {
        const input = renameInputRef.value?.$el?.querySelector('input');
        input?.focus();
        input?.select();
      });
    };

    const confirmRename = () => {
      const name = renameDraft.value.trim();
      const session = chat.session.currentSession.value;
      if (!name || !session) {
        cancelRename();
        return;
      }
      if (name !== session.sessionName) chat.session.renameSession(session.sessionCode, name);
      cancelRename();
    };

    const handleRenameOutside = (event: MouseEvent) => {
      const target = event.target as Element | null;
      if (target?.closest?.('.ai-whale-rename')) return;
      cancelRename();
    };
    let renameListenTimer = 0;
    watch(renameVisible, value => {
      window.clearTimeout(renameListenTimer);
      document.removeEventListener('click', handleRenameOutside);
      // 推迟注册，避免打开浮层的这次点击把它关掉
      if (value)
        renameListenTimer = window.setTimeout(() => document.addEventListener('click', handleRenameOutside), 100);
    });

    /** 自动命名期间菜单保持打开显示加载，完成后自动收起 */
    const autoRename = async () => {
      const sessionCode = chat.session.currentSessionCode.value;
      if (!hasSessionContents.value || autoRenaming.value || !sessionCode || !showAutoGenerate.value) return;
      autoRenaming.value = true;
      try {
        await chat.session.autoRenameSession(sessionCode);
      } finally {
        autoRenaming.value = false;
        moreMenuRef.value?.hide();
      }
    };

    watch([() => chat.session.currentSessionCode.value, hasSessionContents], () => {
      if (!hasSessionContents.value) cancelRename();
    });

    let openingNimbus = false;
    let disposed = false;
    const handleNimbusClick = async () => {
      if (openingNimbus || !isEntryEnabled.value || dock.value || props.canToggle?.() === false) return;
      const current = chat.session;
      openingNimbus = true;
      try {
        if (props.settings?.beforeNimbusClick && (await props.settings.beforeNimbusClick()) === false) return;
        if (
          disposed ||
          current !== chat.session ||
          !isEntryEnabled.value ||
          dock.value ||
          props.canToggle?.() === false
        )
          return;
        await open();
      } catch (error) {
        if (!disposed && current === chat.session) current.events.report(error, 'init');
      } finally {
        openingNimbus = false;
      }
    };

    const handleEscape = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || (!isWindowFullscreen.value && !selectionVisible.value)) return;
      if (event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return;

      // 先让编辑器和输入菜单消费 Esc，再拦住 window 上告警抽屉的关闭快捷键。
      event.stopPropagation();
      if (event.defaultPrevented || event.repeat || event.isComposing || event.keyCode === 229) return;
      if (document.fullscreenElement || ('webkitFullscreenElement' in document && document.webkitFullscreenElement))
        return;
      // chat-x 图片预览和诊断卡片菜单也在 document 处理 Esc，但不会标记 defaultPrevented。
      if (document.querySelector('.ai-image-preview, .ai-diagnosis-interactive-value__menu')) return;

      event.preventDefault();
      const target = (event.composedPath?.()[0] || event.target) as Element | null;
      if (target?.closest?.('.ai-whale-history__item.is-editing')) return;
      if (renameVisible.value) return cancelRename();
      if (moreMenuVisible.value) return moreMenuRef.value?.hide();
      if (modeMenuVisible.value) return modeMenuRef.value?.hide();
      if (historyVisible.value) {
        historyVisible.value = false;
        return;
      }
      if (selectionVisible.value) {
        dismissSelection();
        return;
      }
      const registered = sidebar.value;
      const restoreSidebar =
        registered !== null &&
        registered.token === fullscreenSidebarToken &&
        registered.target.bizId === chat.session.bizId;
      switchMode(restoreSidebar ? 'sidebar' : 'float');
    };

    const handleKeydown = (event: KeyboardEvent) => {
      if (props.standalone || !isEntryEnabled.value || props.canToggle?.() === false || !isWhaleShortcut(event)) return;
      event.preventDefault();
      toggle();
    };
    const focusInput = async () => {
      const ready = openForPage();
      const current = chat.session;
      await ready;
      await nextTick();
      if (current === chat.session && visible.value)
        windowRef.value?.querySelector<HTMLElement>(MAIN_EDITOR_SELECTOR)?.focus();
    };

    onBeforeUnmount(() => {
      disposed = true;
      fileMention?.abort();
      fullscreen.dispose();
      listeners.clear();
      document.removeEventListener('keydown', handleEscape);
      window.removeEventListener('keydown', handleKeydown);
      window.removeEventListener('hashchange', pageChanged);
      window.removeEventListener('popstate', pageChanged);
      window.clearTimeout(renameListenTimer);
      document.removeEventListener('click', handleRenameOutside);
      document.removeEventListener('pointerdown', handleHistoryOutside, true);
    });

    const setEntryEnabled = (enabled: boolean) => {
      isEntryEnabled.value = enabled;
      if (enabled) return prepareEntry();
      selectionVisible.value = false;
      selectionActions.value = [];
      historyVisible.value = false;
      if (dock.value) exitDock(false);
      visible.value = false;
      chat.reset();
    };

    const reset = () => {
      selectionActions.value = [];
      selectionVisible.value = false;
      historyVisible.value = false;
      if (dock.value) exitDock(false);
      visible.value = false;
      chat.reset();
      // 划词弹窗依赖智能体配置，清空后重新拉取
      prepareEntry();
    };

    onMounted(() => {
      fullscreen.start();
      document.addEventListener('keydown', handleEscape);
      window.addEventListener('keydown', handleKeydown);
      window.addEventListener('hashchange', pageChanged);
      window.addEventListener('popstate', pageChanged);
      // 划词弹窗是否可用取决于智能体配置
      prepareEntry();
    });

    const exposed: AiWhaleExposed = {
      close,
      diagnoseAlert,
      dock: dockWindow,
      open: options => (options ? openForPage(options) : open()),
      subscribe: listener => {
        listeners.add(listener);
        return () => listeners.delete(listener);
      },
      registerSelectionAction,
      registerSidebar,
      reset,
      sendMessage,
      selectShortcut: (shortcut, text) => showShortcut(shortcut, text),
      sendShortcut: (shortcut, text) => showShortcut(shortcut, text, true),
      setInputContent: value => {
        openForPage();
        chat.session.setInputContent(value);
      },
      setCiteText: text => {
        openForPage();
        chat.session.cite.value = text;
      },
      focusInput,
      stopGeneration: () => chat.session.stop(),
      addNewSession: settings => {
        openForPage({ loadRecentSessionOnMount: false });
        return chat.session.newChat(settings);
      },
      switchToSession: initialSessionCode => openForPage({ initialSessionCode }),
      updateSessionName: (code, name) => chat.session.renameSession(code, name, true),
      updateAgentInfo: () => chat.session.updateAgentInfo(),
      updatePosition: (left, top) => frame.updateFrame({ left, top }),
      updateSize: (width, height) => frame.updateFrame({ width, height }),
      updatePositionAndSize: (left, top, width, height) => frame.updateFrame({ left, top, width, height }),
      setAssistantLink: link => {
        assistantLink.value = getAssistantLink(link);
      },
      setEntryEnabled,
      toggle,
    };
    expose(exposed);

    return {
      asideCollapsed,
      assistantLink,
      autoRename,
      autoRenaming,
      cancelRename,
      chat,
      chatRef,
      close,
      commonTippyOptions,
      confirmRename,
      confirmSelection,
      creatingChat,
      dock,
      isEntryEnabled,
      frame,
      generativeUi,
      getMessageProps,
      handleAsideResize,
      handleCardFollowup,
      handleBeforeInput,
      handleNewChat,
      handleSelectSession,
      handleSelectionChange,
      handleSelectionShortcut,
      handleSelectionVisible,
      hasSessionContents,
      historyPosition,
      historyVisible,
      inputShortcuts,
      menuSources,
      messageTools,
      modeMenuRef,
      modeMenuVisible,
      moreMenuRef,
      moreMenuVisible,
      handleNimbusClick,
      toastHost,
      refreshTimezone,
      renameDraft,
      renameInputRef,
      renameVisible,
      rendered,
      sessionTitle,
      showAutoGenerate,
      showFullscreenHint,
      showHistory,
      showNewChat,
      showRename,
      setAsideCollapsed,
      sidebarAvailable,
      startRename,
      switchMode,
      toggle,
      toggleHistory,
      windowMode,
      selectionEnabled,
      selectionExcludes,
      selectionKey,
      selectionShortcuts,
      selectionText,
      selectionVisible,
      t,
      timezone,
      visible,
      windowRef,
    };
  },
  render() {
    const { frame } = this;
    const chat = this.chat.session;
    const unsent = chat.unsentEdit.value;
    const fullScreen = frame.fullScreen.value;
    // 切到其他空间的告警诊断时，禁止页面定制渲染器接触该空间的消息和侧栏内容。
    const renderers = chat.onHost() ? this.renderers : undefined;
    const codeHeader = renderers?.codeHeader
      ? (props: { language: string; token: unknown[] }) => renderers.codeHeader(h, props)
      : undefined;

    const renderIconButton = (options: {
      active?: boolean;
      dataAttrs?: Record<string, string>;
      disabled?: boolean;
      icon: FunctionalComponent;
      onClick?: (event: MouseEvent) => void;
      tipOptions?: Partial<TippyProps>;
      tips?: string;
    }) => {
      const Icon = options.icon;
      return (
        <button
          class={['ai-whale-header__button', { 'is-active': options.active, 'is-disabled': options.disabled }]}
          v-tippy={tooltip(options.tips || '', options.tipOptions)}
          aria-disabled={options.disabled}
          aria-label={options.tips}
          type='button'
          {...options.dataAttrs}
          onClick={(event: MouseEvent) => {
            if (!options.disabled) options.onClick?.(event);
          }}
        >
          <Icon />
        </button>
      );
    };

    const renderMenuItem = (options: {
      active?: boolean;
      disabled?: boolean;
      icon?: unknown;
      label: string;
      onClick: () => void;
      tips?: string;
    }) => (
      <li
        class={['ai-whale-menu__item', { 'is-active': options.active, 'is-disabled': options.disabled }]}
        v-tippy={tooltip(options.tips || '', { delay: [300, 0] })}
        onClick={() => {
          if (!options.disabled) options.onClick();
        }}
      >
        {options.icon}
        <span>{options.label}</span>
      </li>
    );

    const renderModeMenu = () => (
      <Popover
        ref='modeMenuRef'
        extCls='ai-whale-menu-popover'
        arrow={false}
        clickContentAutoHide={true}
        disableTeleport={true}
        offset={{ crossAxis: 75, mainAxis: 12 }}
        placement='bottom-end'
        theme='light'
        trigger='click'
        onAfterHidden={() => {
          this.modeMenuVisible = false;
        }}
        onAfterShow={() => {
          this.modeMenuVisible = true;
        }}
      >
        {{
          default: () =>
            renderIconButton({
              active: this.modeMenuVisible,
              icon: ModeIcon,
              tips: this.t('模式切换'),
            }),
          content: () => (
            <ul
              class='ai-whale-menu is-mode'
              data-no-drag
            >
              {this.sidebarAvailable &&
                renderMenuItem({
                  active: this.windowMode === 'sidebar',
                  icon: <SidebarModeIcon />,
                  label: this.t('侧边栏'),
                  onClick: () => this.switchMode('sidebar'),
                })}
              {renderMenuItem({
                active: this.windowMode === 'float',
                icon: <FloatModeIcon />,
                label: this.t('悬浮'),
                onClick: () => this.switchMode('float'),
              })}
              {renderMenuItem({
                active: this.windowMode === 'fullScreen',
                icon: <FullScreenModeIcon />,
                label: this.t('全屏'),
                onClick: () => this.switchMode('fullScreen'),
              })}
            </ul>
          ),
        }}
      </Popover>
    );

    /** 更多菜单：自动命名期间保持打开，完成后由 setup 收起 */
    const renderMoreMenu = () => {
      const tips = this.hasSessionContents ? '' : this.t('请先发起会话');
      return (
        <Popover
          ref='moreMenuRef'
          extCls='ai-whale-menu-popover is-more-menu'
          arrow={false}
          clickContentAutoHide={false}
          disableTeleport={true}
          offset={{ mainAxis: 4 }}
          placement='bottom-start'
          theme='light'
          trigger='click'
          onAfterHidden={() => {
            this.moreMenuVisible = false;
          }}
          onAfterShow={() => {
            this.moreMenuVisible = true;
          }}
        >
          {{
            default: () => (
              <button
                class={['ai-whale-header__button', 'is-more', { 'is-active': this.moreMenuVisible }]}
                aria-label={this.t('更多')}
                type='button'
              >
                <MoreIcon />
              </button>
            ),
            content: () => (
              <ul
                class='ai-whale-menu is-more'
                data-no-drag
              >
                {this.showRename &&
                  renderMenuItem({
                    disabled: !this.hasSessionContents,
                    icon: <span class='ai-whale-menu__icon'>{EditIcon}</span>,
                    label: this.t('重命名'),
                    tips,
                    onClick: this.startRename,
                  })}
                {this.showAutoGenerate &&
                  renderMenuItem({
                    disabled: !this.hasSessionContents || this.autoRenaming,
                    icon: this.autoRenaming ? (
                      <Loading
                        class='ai-whale-menu__loading'
                        mode='spin'
                        size='mini'
                        theme='primary'
                      />
                    ) : (
                      <span class='ai-whale-menu__icon'>{RebuildIcon}</span>
                    ),
                    label: this.t('自动生成命名'),
                    tips,
                    onClick: this.autoRename,
                  })}
              </ul>
            ),
          }}
        </Popover>
      );
    };

    /** 重命名浮层：标题下方的输入框，✓ 确认、✕ 取消，Enter / Esc 同效 */
    const renderRename = () =>
      this.renameVisible && (
        <div
          class='ai-whale-rename'
          data-no-drag
        >
          <Input
            ref='renameInputRef'
            class='ai-whale-rename__input'
            v-model={this.renameDraft}
            placeholder={this.t('请输入新的会话名称')}
            onKeyup={(_value: string, event: KeyboardEvent) => {
              if (event?.key === 'Enter') this.confirmRename();
              else if (event?.key === 'Escape') this.cancelRename();
            }}
          />
          <span
            class='ai-whale-rename__button is-confirm'
            onClick={this.confirmRename}
          >
            <DoneIcon />
          </span>
          <span
            class='ai-whale-rename__button is-cancel'
            onClick={this.cancelRename}
          >
            <CloseLineIcon />
          </span>
        </div>
      );

    const newChatTips = () => {
      if (this.creatingChat) return this.t('正在创建会话...');
      return this.hasSessionContents ? this.t('新增会话') : this.t('当前已是新会话');
    };

    const renderHeader = () => (
      <header
        class={['ai-whale-header', { 'is-docked': Boolean(this.dock), 'is-aside-expanded': !this.asideCollapsed }]}
        onPointerdown={this.dock ? undefined : frame.startDrag}
      >
        <div class='ai-whale-header__main'>
          {renderers?.headerLeft && <span data-no-drag>{renderers.headerLeft(h)}</span>}
          <img
            class='ai-whale-header__logo'
            alt=''
            draggable={false}
            src={whaleLogo}
          />
          <span
            class='ai-whale-header__title'
            title={this.sessionTitle}
          >
            {this.sessionTitle}
          </span>
          {(this.showRename || this.showAutoGenerate) && renderMoreMenu()}
          {this.showRename && renderRename()}
        </div>
        <div
          class='ai-whale-header__actions'
          data-no-drag
        >
          {renderers?.headerActions?.(h)}
          {this.showNewChat &&
            renderIconButton({
              disabled: this.creatingChat || !this.hasSessionContents,
              icon: NewChatIcon,
              tips: newChatTips(),
              onClick: this.handleNewChat,
            })}
          {this.showHistory &&
            renderIconButton({
              active: this.historyVisible,
              dataAttrs: { 'data-history-trigger': '' },
              icon: HistoryIcon,
              tips: this.t('历史会话'),
              onClick: this.toggleHistory,
            })}
          {renderModeMenu()}
          {renderIconButton({ icon: CloseIcon, tips: this.t('关闭'), onClick: this.close })}
          <span class='ai-whale-header__divider' />
          {this.assistantLink &&
            renderIconButton({
              icon: BluekingAssistantIcon,
              tips: this.t('联系蓝鲸助手'),
              tipOptions: {
                ...this.commonTippyOptions,
                arrow: false,
                delay: 0,
                duration: 0,
                offset: [-10, 8],
                placement: 'bottom',
                theme: 'ai-whale-tooltip ai-whale-assistant-tooltip',
              },
              onClick: () => window.open(this.assistantLink, '_blank', 'noopener,noreferrer'),
            })}
          {renderIconButton({
            icon: AsideIcon,
            tips: this.asideCollapsed ? this.t('展开侧栏') : this.t('收起侧栏'),
            onClick: () => this.setAsideCollapsed(!this.asideCollapsed),
          })}
        </div>
      </header>
    );

    const renderMessage = (slotProps: MessageSlotProps) => {
      const renderDefault = () =>
        h(MessageRender, this.getMessageProps(slotProps), codeHeader ? { codeHeader } : undefined);
      return renderers?.message?.(h, { ...slotProps, renderDefault }) ?? renderDefault();
    };

    return (
      <div class='ai-whale-app'>
        <div
          ref='toastHost'
          style={{ zIndex: Math.max(TOOLTIP_Z_INDEX, (frame.style.value.zIndex || 0) + 1) }}
          class='ai-whale-toast-host'
          aria-live='polite'
        />
        {this.rendered && (
          <div
            ref='windowRef'
            style={frame.style.value}
            class={[
              'ai-whale-window',
              {
                'has-messages': chat.displayMessages.value.length > 0,
                'is-animating': frame.animating.value,
                'is-docked': this.dock,
                'is-full-screen': !this.dock && fullScreen,
              },
            ]}
            v-show={this.visible}
            onBeforeinput={this.handleBeforeInput}
            onPointerenter={this.refreshTimezone}
          >
            {renderHeader()}
            {this.showFullscreenHint && (
              <div
                style={{ animationDuration: `${FULLSCREEN_HINT_DURATION}ms` }}
                class='ai-whale-window__fullscreen-hint'
                role='status'
              >
                <i18n-t keypath={'按 {0} 退出全屏模式'}>
                  <kbd>Esc</kbd>
                </i18n-t>
              </div>
            )}
            <div
              class='ai-whale-window__body'
              {...{ onClickCapture: this.handleCardFollowup }}
            >
              {unsent && (
                <div
                  class='ai-whale-window__unsent'
                  role='status'
                >
                  <span title={unsent.label}>
                    {unsent.action === 'send'
                      ? this.t('附件消息未发送，{message}', { message: unsent.label })
                      : this.t('重发未完成，{message}', { message: unsent.label })}
                  </span>
                  <button
                    disabled={chat.toolsDisabled.value || !chat.allowResend(unsent)}
                    type='button'
                    onClick={() => chat.retryEdit(unsent)}
                  >
                    {unsent.action === 'send' || unsent.deleted ? this.t('重试发送') : this.t('重试并替换后续对话')}
                  </button>
                  <button
                    type='button'
                    onClick={() => chat.discardEdit(unsent)}
                  >
                    {this.t('放弃')}
                  </button>
                </div>
              )}
              {chat.initFailed.value ? (
                <div
                  class='ai-whale-window__error'
                  role='alert'
                >
                  <span>{this.t('小鲸初始化失败，请重试')}</span>
                  <button
                    type='button'
                    onClick={() => chat.init()}
                  >
                    {this.t('重新加载小鲸')}
                  </button>
                </div>
              ) : (
                <ChatContainer
                  key={chat.files.inputKey.value}
                  ref='chatRef'
                  v-slots={{
                    message: renderMessage,
                    ...(codeHeader && { codeHeader }),
                    ...(renderers?.welcome && { welcome: props => renderers.welcome(h, props) }),
                  }}
                  getSideRenderComponent={renderers?.getSideRenderComponent}
                  getSideTabRenderComponent={renderers?.getSideTabRenderComponent}
                  onCustomTabChange={renderers?.onCustomTabChange}
                  {...this.messageTools}
                  asideCollapsed={this.asideCollapsed}
                  chatLoading={chat.chatLoading.value}
                  cite={chat.cite.value}
                  commonTippyOptions={this.commonTippyOptions}
                  enableMessageMinimap={true}
                  generativeUi={this.generativeUi}
                  menuSources={this.menuSources}
                  messages={chat.displayMessages.value}
                  messageStatus={chat.messageStatus.value}
                  messageToolsStatus={chat.toolsDisabled.value ? MessageToolsStatus.Disabled : undefined}
                  models={chat.modelSelection.models.value}
                  modelValue={chat.displayInputValue.value}
                  openingRemark={chat.conversationSettings.value?.openingRemark}
                  pendingSteers={chat.pendingSteers.value}
                  reasoningEffort={chat.modelSelection.reasoningEffort.value ?? undefined}
                  resizeProps={frame.resizeProps.value}
                  selectedModel={chat.modelSelection.selectedModel.value}
                  selectedShortcut={chat.selectedShortcut.value}
                  sendWhileStreaming={chat.canSteer.value}
                  shortcuts={this.inputShortcuts}
                  supportUpload={chat.files.enabled.value}
                  timezone={this.timezone}
                  onAgentAction={chat.handleAgentAction}
                  onAgentFeedback={chat.handleAgentFeedback}
                  onArtifactClick={chat.files.artifactClick}
                  onCollapseChange={this.handleAsideResize}
                  onConfirmShare={this.confirmSelection}
                  onDeleteFile={chat.files.deleteFile}
                  onDeleteShortcut={chat.closeShortcut}
                  onForkSourceClick={chat.openForkSource}
                  onModelChange={chat.modelSelection.selectModel}
                  onReasoningEffortChange={chat.modelSelection.selectEffort}
                  onSelectShortcut={chat.selectShortcut}
                  onSendMessage={chat.send}
                  onShortcutClose={chat.closeShortcut}
                  onShortcutSubmit={chat.submitShortcut}
                  onStopSending={chat.stop}
                  onStopStreaming={chat.stop}
                  onUpdate:asideCollapsed={this.setAsideCollapsed}
                  onUpdate:cite={(value: string) => {
                    chat.cite.value = value;
                  }}
                  onUpdate:modelValue={(value: string | TagSchema) => {
                    chat.files.removeTags(chat.inputValue.value, value);
                    chat.inputValue.value = value;
                  }}
                  onUpdate:selectedShortcut={(value: null | Shortcut | undefined) => {
                    chat.selectedShortcut.value = value || null;
                  }}
                  onUpload={chat.files.upload}
                  onUploadFilesChange={chat.files.update}
                  onUserAction={chat.handleUserAction}
                  onUserInputConfirm={chat.editMessage}
                  onUserShortcutConfirm={chat.editShortcutMessage}
                />
              )}
            </div>
            {this.historyVisible && this.showHistory && (
              <SessionHistory
                style={{ right: `${this.historyPosition.right}px`, top: `${this.historyPosition.top}px` }}
                currentHasContents={this.hasSessionContents}
                currentSessionCode={chat.currentSessionCode.value}
                hasMore={chat.hasMoreSessions.value}
                loadingMore={chat.isLoadingMoreSessions.value}
                sessions={chat.sessions.value}
                timezone={this.timezone}
                onClose={() => {
                  this.historyVisible = false;
                }}
                onLoadMore={chat.loadMoreSessions}
                onRemove={chat.deleteSession}
                onRename={chat.renameSession}
                onSelect={this.handleSelectSession}
              />
            )}
            {this.dock && (
              <div
                class='ai-whale-window__resize is-left is-dock'
                onPointerdown={frame.startDockResize}
              />
            )}
            {!this.dock &&
              !fullScreen && [
                ...RESIZE_EDGES.map(edge => (
                  <div
                    key={edge}
                    class={['ai-whale-window__resize', `is-${edge}`]}
                    onPointerdown={(event: PointerEvent) => frame.startResize(edge, event)}
                  />
                )),
                <span
                  key='resize-hint'
                  class='ai-whale-window__resize-hint'
                >
                  <ResizeHintIcon />
                </span>,
              ]}
          </div>
        )}
        {/* 内嵌到告警详情时悬浮球会被面板挡住，点击还会收起面板，先隐藏 */}
        {this.isEntryEnabled && !this.standalone && !this.dock && (
          <Nimbus
            defaultMinimize={this.settings?.defaultMinimize}
            position={this.settings?.nimbusPosition}
            size={this.settings?.nimbusSize}
            zIndex={CHAT_Z_INDEX - 1}
            onClick={this.handleNimbusClick}
          />
        )}
        {this.selectionEnabled && (
          <AiSelection
            key={`${chat.bizId}-${this.selectionKey}`}
            excludeSelectors={this.selectionExcludes}
            maxShortcutCount={this.settings?.shortcutLimit ?? 3}
            shortcuts={this.selectionShortcuts}
            visible={this.selectionVisible}
            onSelectionChange={this.handleSelectionChange}
            onSelectShortcut={(shortcut, text) => this.handleSelectionShortcut(shortcut, text, chat)}
            onUpdate:visible={this.handleSelectionVisible}
          />
        )}
      </div>
    );
  },
});
