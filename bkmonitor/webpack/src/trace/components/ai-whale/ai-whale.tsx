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
  type AlertConclusionData,
  type ChatDraft,
  type DetailEvent,
  appendDiagnosisReference,
  createDefaultServices,
  createFormatTime,
  whaleCardsServicesKey,
  zhCnMessages,
} from '@blueking/ai-whale-cards';
import { createWhaleCardsGenerativeUi } from '@blueking/ai-whale-cards/generative-ui/vue';
import {
  type IToolBtn,
  type MessageSlotProps,
  type Shortcut,
  type TagSchema,
  AiSelection,
  CHAT_Z_INDEX,
  ChatContainer,
  EditIcon,
  MessageRender,
  RebuildIcon,
} from '@blueking/chat-x';
import { Message as BkMessage, Input, Loading, Popover } from 'bkui-vue';
import { Close as CloseLineIcon, Done as DoneIcon } from 'bkui-vue/lib/icon';
import { getTimezone } from 'monitor-common/utils/timezone';
import {
  type AIBluekingShortcut,
  type AiWhaleAlertOptions,
  type AiWhaleDockHandle,
  type AiWhaleDockOptions,
  type AiWhaleInstance,
  type AiWhaleSidebarHandle,
  type AiWhaleSidebarTarget,
  AI_BLUEKING_SHORTCUTS,
} from 'monitor-pc/components/ai-whale/types';
import { useI18n } from 'vue-i18n';

import whaleLogo from '../../static/img/ai-whale/whale-logo.svg';
import {
  AsideIcon,
  CloseIcon,
  CompressIcon,
  FloatModeIcon,
  FullScreenModeIcon,
  HistoryIcon,
  ModeIcon,
  MoreIcon,
  NewChatIcon,
  ResizeHintIcon,
  RestoreSizeIcon,
  SidebarModeIcon,
} from './icons';
import { createLogPreview } from './log-records-preview';
import Nimbus from './nimbus';
import SessionHistory from './session-history';
import { fillSelectedText, getSelectionShortcuts, toChatShortcut } from './shortcuts';
import ToolCallDetail from './tool-call-detail';
import { useAiWhaleChat } from './use-ai-whale-chat';
import { type ResizeEdge, useWindowFrame } from './use-window-frame';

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

const CITE_SHORTCUT_ID = 'ai-whale-cite';
const RESIZE_EDGES: ResizeEdge[] = ['left', 'right', 'bottom', 'bottom-left', 'bottom-right'];
/** 对话侧栏（文件产物等）的默认宽度与最小宽度，与 ai-blueking 一致 */
const ASIDE_RESIZE_PROPS = { initialDivide: 560, min: 400 };
/** 提示浮层挂在 body 上，需要盖在小鲸窗口之上 */
const TOOLTIP_Z_INDEX = CHAT_Z_INDEX + 1;
/** 历史面板与图标之间的间距，与 ai-blueking 一致 */
const HISTORY_OFFSET = 8;

/** 与 ai-blueking 的 v-bk-tooltips 外观一致的深色提示 */
const tooltip = (content: string, options: Record<string, unknown> = {}) => ({
  content,
  theme: 'ai-whale-tooltip',
  zIndex: TOOLTIP_Z_INDEX,
  // 内容为空时不弹出
  onShow: (instance: { props: { content: unknown } }) => Boolean(instance.props.content),
  ...options,
});
/** 当前后端没有分享和分叉接口 */
const HIDDEN_AGENT_TOOLS = [
  { hidden: true, id: 'share' },
  { hidden: true, id: 'fork' },
] as unknown as IToolBtn[];

/** 卡片里的跳转只允许站内路径、hash 路由和 http(s) 地址 */
const SAFE_LINK = /^(https?:\/\/|\/(?!\/)|#)/;

/** 输入框草稿统一成按行的节点结构，卡片引用以标签追加 */
const toChatDraft = (value: string | TagSchema): ChatDraft => {
  if (typeof value !== 'string') return value as unknown as ChatDraft;
  return value ? [[{ text: value, type: 'text' }]] : [];
};

export default defineComponent({
  name: 'AiWhale',
  props: {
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
  },
  emits: {
    visibleChange: (_visible: boolean) => true,
  },
  setup(props, { emit, expose }) {
    const { t, te } = useI18n();
    const chat = useAiWhaleChat({
      getBizId: props.getBizId,
      getRouteName: props.getRouteName,
      onError: message => BkMessage({ message, theme: 'error' }),
    });
    const frame = useWindowFrame();

    const conclusionLabels: Record<string, string> = {
      'conclusion.unlinkedBefore': '',
      'conclusion.unlinkedStrong': t('告警分析'),
      'conclusion.unlinkedAfter': t('以下结论基于告警自身的观测数据：'),
    };

    // 卡片文案先走项目 i18n，没有翻译时用卡片包自带的中文
    const formatCardText = (key: string, params?: Record<string, number | string>) => {
      if (key in conclusionLabels) return conclusionLabels[key];
      const source = zhCnMessages[key] ?? key;
      if (te(source)) return t(source, params ?? {});
      if (!params) return source;
      return source.replace(/\{(\w+)\}/g, (match, name: string) => (name in params ? String(params[name]) : match));
    };
    const cardServices = {
      ...createDefaultServices(),
      formatTime: createFormatTime(getTimezone()),
      t: formatCardText,
    };
    provide(whaleCardsServicesKey, cardServices);

    const windowRef = shallowRef<HTMLElement>();
    const visible = shallowRef(false);
    /** 首次打开前不渲染对话组件 */
    const rendered = shallowRef(false);
    const historyVisible = shallowRef(false);
    const isEntryEnabled = shallowRef(props.entryEnabled);
    const selectionVisible = shallowRef(false);
    const selectionText = shallowRef('');
    const dock = shallowRef<DockState | null>(null);
    const asideCollapsed = shallowRef(true);
    const modeMenuVisible = shallowRef(false);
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
    // 浮层挂到 body，避免被窗口裁剪
    const commonTippyOptions = { appendTo: () => document.body };

    watch(visible, value => {
      if (value) rendered.value = true;
      emit('visibleChange', value);
    });

    const hide = () => {
      visible.value = false;
      // 跨业务诊断结束，恢复页面业务的划词配置；同业务收起时仍保留会话。
      if (chat.restoreHost() && isEntryEnabled.value) void chat.session.warmup();
    };

    const undock = (token: symbol) => {
      const current = dock.value;
      if (current?.token !== token) return;
      dock.value = null;
      chat.setDockContext(null);
      frame.stopFollow();
      if (current.previousVisible) visible.value = true;
      else hide();
    };

    /** 占位节点已不在页面上时退出内嵌，宿主销毁子应用时可能来不及通知 */
    const releaseStaleDock = () => {
      const current = dock.value;
      if (current && !current.options.el.isConnected) undock(current.token);
    };

    const open = () => {
      releaseStaleDock();
      if (!visible.value) chat.restoreHost();
      visible.value = true;
      void chat.session.init();
    };

    /** 告警详情挂载占位节点后调用 */
    const dockWindow = (options: AiWhaleDockOptions): AiWhaleDockHandle => {
      const token = Symbol('ai-whale-dock');
      const previousVisible = dock.value ? dock.value.previousVisible : visible.value;
      dock.value = { options, previousVisible, token };
      chat.setDockContext({ alarmId: options.alarmId, bizId: options.bizId });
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

    const diagnoseAlert = ({ alarmId, bizId }: AiWhaleAlertOptions) => {
      releaseStaleDock();
      visible.value = true;
      chat.ask(t('帮我分析告警ID为{alarmId}的告警事件', { alarmId }), { alarmId, bizId });
    };

    const toggle = () => {
      releaseStaleDock();
      if (visible.value) close();
      else open();
    };

    // 首页提问、仪表盘指令属于页面业务。窗口里的输入和卡片追问仍属于正在查看的会话。
    const openForPage = () => {
      releaseStaleDock();
      if (chat.restoreHost()) {
        historyVisible.value = false;
        renameVisible.value = false;
        exitDock(true);
      }
      open();
    };

    const sendMessage = (content: string) => {
      openForPage();
      chat.session.sendExternal(content);
    };

    const sendShortcut = (shortcut: AIBluekingShortcut) => {
      openForPage();
      chat.session.openShortcut(shortcut);
    };

    const selectionShortcuts = computed<Shortcut[]>(() => [
      { components: [], id: CITE_SHORTCUT_ID, name: t('添加到聊天') } as unknown as Shortcut,
      ...getSelectionShortcuts(selectionText.value).map(toChatShortcut),
    ]);

    const handleSelectionShortcut = (shortcut: Shortcut, text: string) => {
      selectionVisible.value = false;
      if (shortcut.id === CITE_SHORTCUT_ID) {
        open();
        chat.session.cite.value = text;
        return;
      }
      const target = AI_BLUEKING_SHORTCUTS.find(item => item.id === shortcut.id);
      if (target) sendShortcut(fillSelectedText(target, text));
    };

    // 历史 Markdown 的追问锚点不是 Trace 路由。新追问只走「你可能想问」。
    const handleLegacyFollowup = (event: MouseEvent) => {
      if (!(event.target instanceof Element)) return;
      const link = event.target.closest<HTMLAnchorElement>('a[href]');
      if (
        !link?.hash.startsWith('#whale-followup=') ||
        link.origin !== location.origin ||
        link.pathname !== location.pathname ||
        link.search !== location.search
      )
        return;
      event.preventDefault();
      event.stopPropagation();
    };

    const generativeUi = createWhaleCardsGenerativeUi({
      onAddToChat: (event: AddToChatEvent) => {
        chat.session.inputValue.value = appendDiagnosisReference(
          toChatDraft(chat.session.inputValue.value),
          event
        ) as unknown as TagSchema;
      },
      onDetail: ({ interaction }: DetailEvent) => {
        if (interaction.type === 'link') {
          if (SAFE_LINK.test(interaction.target)) window.open(interaction.target, '_blank', 'noopener,noreferrer');
          return;
        }
        if (interaction.type === 'error') BkMessage({ message: interaction.message, theme: 'error' });
      },
      services: cardServices,
    });

    // 旧会话也可能含有故障诊断的实体引用。只格式化可见文本，保留动作和已保存的卡片。
    const conclusionCard = generativeUi.registry['alert.conclusion'];
    type ConclusionElement = { props: { data: AlertConclusionData } };
    const entityName = (text: string) =>
      text.replace(
        /\$\{(?:APMService|BcsCluster|BcsNamespace|BcsWorkload|BcsService|BcsPod|BkNodeHost|Alert|Strategy):([^{}\n]+)\}/g,
        '$1'
      );
    const displayConclusion: FunctionalComponent<{ element: ConclusionElement }> = (props, { attrs, slots }) => {
      const { element } = props;
      const { data } = element.props;
      const fields = data.fields.map(field => {
        const value = field.value;
        if (typeof value === 'string') return { ...field, value: entityName(value) };
        return { ...field, value: { ...value, content: entityName(value.content) } };
      });
      return h(
        conclusionCard,
        { ...attrs, element: { ...element, props: { ...element.props, data: { ...data, fields } } } },
        slots
      );
    };
    generativeUi.registry['alert.conclusion'] = displayConclusion;

    generativeUi.registry['alert.log_records'] = createLogPreview(generativeUi.registry['alert.log_records']);

    const handleSelectSession = (sessionCode: string) => {
      historyVisible.value = false;
      chat.session.switchSession(sessionCode);
    };

    const hasSessionContents = computed(() =>
      Boolean(chat.session.currentSessionCode.value && chat.session.messages.value.length)
    );

    /** 当前已是新会话或正在创建时不再新建 */
    const handleNewChat = async () => {
      if (creatingChat.value || !hasSessionContents.value) return;
      historyVisible.value = false;
      creatingChat.value = true;
      try {
        await chat.session.newChat();
      } finally {
        creatingChat.value = false;
      }
    };

    const toggleHistory = (event: MouseEvent) => {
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
      void chat.session.loadHistory();
      historyVisible.value = true;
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

    const switchMode = (mode: WindowMode) => {
      if (mode === windowMode.value) return;
      historyVisible.value = false;
      if (mode === 'sidebar') {
        // 告警详情渲染占位节点后再调用 dock
        frame.fullScreen.value = false;
        sidebar.value?.target.onOpen();
        return;
      }
      frame.fullScreen.value = mode === 'fullScreen';
      // 内嵌时切到悬浮或全屏，退出内嵌后窗口继续显示
      exitDock(true);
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
      if (!hasSessionContents.value) return;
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
      if (!hasSessionContents.value || autoRenaming.value || !sessionCode) return;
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

    onBeforeUnmount(() => {
      window.clearTimeout(renameListenTimer);
      document.removeEventListener('click', handleRenameOutside);
      document.removeEventListener('pointerdown', handleHistoryOutside, true);
    });

    const setEntryEnabled = (enabled: boolean) => {
      isEntryEnabled.value = enabled;
      if (enabled) {
        void chat.session.warmup();
        return;
      }
      selectionVisible.value = false;
      historyVisible.value = false;
      if (dock.value) exitDock(false);
      visible.value = false;
      chat.reset();
    };

    const reset = () => {
      historyVisible.value = false;
      if (dock.value) exitDock(false);
      visible.value = false;
      chat.reset();
      // 划词弹窗依赖智能体配置，清空后重新拉取
      if (isEntryEnabled.value) void chat.session.warmup();
    };

    onMounted(() => {
      // 划词弹窗是否可用取决于智能体配置
      if (isEntryEnabled.value) void chat.session.warmup();
    });

    const exposed: AiWhaleExposed = {
      close,
      diagnoseAlert,
      dock: dockWindow,
      open,
      registerSidebar,
      reset,
      sendMessage,
      sendShortcut,
      setEntryEnabled,
      toggle,
    };
    expose(exposed);

    return {
      asideCollapsed,
      autoRename,
      autoRenaming,
      cancelRename,
      chat,
      close,
      commonTippyOptions,
      confirmRename,
      creatingChat,
      dock,
      isEntryEnabled,
      frame,
      generativeUi,
      handleAsideResize,
      handleLegacyFollowup,
      handleNewChat,
      handleSelectSession,
      handleSelectionShortcut,
      hasSessionContents,
      historyPosition,
      historyVisible,
      modeMenuVisible,
      moreMenuRef,
      moreMenuVisible,
      renameDraft,
      renameInputRef,
      renameVisible,
      rendered,
      sessionTitle,
      setAsideCollapsed,
      sidebarAvailable,
      startRename,
      switchMode,
      toggle,
      toggleHistory,
      windowMode,
      selectionShortcuts,
      selectionText,
      selectionVisible,
      t,
      visible,
      windowRef,
    };
  },
  render() {
    const { frame } = this;
    const chat = this.chat.session;
    const fullScreen = frame.fullScreen.value;

    const renderIconButton = (options: {
      active?: boolean;
      dataAttrs?: Record<string, string>;
      disabled?: boolean;
      icon: FunctionalComponent;
      onClick?: (event: MouseEvent) => void;
      tips?: string;
    }) => {
      const Icon = options.icon;
      return (
        <button
          class={['ai-whale-header__button', { 'is-active': options.active, 'is-disabled': options.disabled }]}
          v-tippy={tooltip(options.tips || '')}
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
                {renderMenuItem({
                  disabled: !this.hasSessionContents,
                  icon: <span class='ai-whale-menu__icon'>{EditIcon}</span>,
                  label: this.t('重命名'),
                  tips,
                  onClick: this.startRename,
                })}
                {renderMenuItem({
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
          {renderMoreMenu()}
          {renderRename()}
        </div>
        <div
          class='ai-whale-header__actions'
          data-no-drag
        >
          {renderIconButton({
            disabled: this.creatingChat || !this.hasSessionContents,
            icon: NewChatIcon,
            tips: newChatTips(),
            onClick: this.handleNewChat,
          })}
          {renderIconButton({
            active: this.historyVisible,
            dataAttrs: { 'data-history-trigger': '' },
            icon: HistoryIcon,
            tips: this.t('历史会话'),
            onClick: this.toggleHistory,
          })}
          {this.windowMode === 'float' &&
            renderIconButton({
              icon: frame.compressed.value ? RestoreSizeIcon : CompressIcon,
              tips: frame.compressed.value ? this.t('恢复默认尺寸') : this.t('缩小高度'),
              onClick: frame.toggleCompression,
            })}
          {renderModeMenu()}
          {renderIconButton({ icon: CloseIcon, tips: this.t('关闭'), onClick: this.close })}
          <span class='ai-whale-header__divider' />
          {renderIconButton({
            icon: AsideIcon,
            tips: this.asideCollapsed ? this.t('展开侧栏') : this.t('收起侧栏'),
            onClick: () => this.setAsideCollapsed(!this.asideCollapsed),
          })}
        </div>
      </header>
    );

    const editorSelector = '.ai-chat-input-container .ai-slash-input[contenteditable="true"]';
    const handleSuggestionTab = (event: KeyboardEvent) => {
      const question = chat.suggestions.value[0];
      if (
        !question ||
        !chat.canFillSuggestion.value ||
        event.key !== 'Tab' ||
        event.defaultPrevented ||
        event.isComposing ||
        event.shiftKey ||
        event.ctrlKey ||
        event.altKey ||
        event.metaKey ||
        !(event.target instanceof HTMLElement) ||
        !event.target.matches(editorSelector)
      )
        return;
      event.preventDefault();
      event.stopPropagation();
      chat.inputValue.value = question;
    };
    // 在编辑器处理 Tab 前接收按键。Vue 支持 Capture 后缀，JSX 的 HTMLAttributes 只列出冒泡事件。
    const messageEvents = { onClickCapture: this.handleLegacyFollowup, onKeydownCapture: handleSuggestionTab };
    const renderMessage = (slotProps: MessageSlotProps) => {
      const { message } = slotProps;
      // chat-x 已按调用 ID 关联结果。仅接管普通工具，保留正文、附件和 SDK 的过程折叠。
      const calls = message.role === 'assistant' ? message.toolCalls : undefined;
      const custom =
        calls?.length &&
        calls.every(
          ({ function: fn }) => fn?.name && !fn.mcpName && (!fn.function_type || fn.function_type === 'function')
        );
      const last = chat.displayMessages.value.at(-1);
      const isLast = last === message || (!!last?.messageId && last.messageId === message.messageId);
      const showSuggestions = isLast && chat.canFillSuggestion.value && chat.suggestions.value.length > 0;
      return (
        <>
          {custom && message.role === 'assistant' ? (
            <>
              <MessageRender
                {...slotProps}
                message={{ ...message, toolCalls: [] }}
              />
              {calls.map(call => (
                <ToolCallDetail
                  key={call.id}
                  call={call}
                  pending={isLast && chat.messageStatus.value === 'streaming'}
                  status={message.status}
                />
              ))}
            </>
          ) : (
            <MessageRender {...slotProps} />
          )}
          {showSuggestions && (
            <fieldset class='ai-whale-suggestions'>
              <legend>{this.t('你可能想问')}</legend>
              <div class='ai-whale-suggestions__options'>
                {chat.suggestions.value.map((question, index) => (
                  <button
                    key={question}
                    aria-keyshortcuts={index === 0 ? 'Tab' : undefined}
                    aria-label={question}
                    type='button'
                    onClick={() => chat.sendSuggestion(question)}
                  >
                    {question}
                    {index === 0 && <kbd>Tab</kbd>}
                  </button>
                ))}
              </div>
            </fieldset>
          )}
        </>
      );
    };

    return (
      <div class='ai-whale-app'>
        {this.rendered && (
          <div
            ref='windowRef'
            style={frame.style.value}
            class={[
              'ai-whale-window',
              {
                'has-messages': chat.messages.value.length > 0,
                'is-animating': frame.animating.value,
                'is-docked': this.dock,
                'is-full-screen': !this.dock && fullScreen,
              },
            ]}
            v-show={this.visible}
          >
            {renderHeader()}
            <div
              class='ai-whale-window__body'
              {...messageEvents}
            >
              <ChatContainer
                v-slots={{ message: renderMessage }}
                asideCollapsed={this.asideCollapsed}
                chatLoading={chat.loading.value}
                cite={chat.cite.value}
                commonTippyOptions={this.commonTippyOptions}
                generativeUi={this.generativeUi}
                menuSources={[]}
                messages={chat.displayMessages.value}
                messageStatus={chat.messageStatus.value}
                messageTools={HIDDEN_AGENT_TOOLS}
                models={[]}
                modelValue={chat.inputValue.value}
                openingRemark={chat.conversationSettings.value?.openingRemark}
                placeholder={this.dock ? this.t('在页面上划词，可添加至聊天继续追问...') : undefined}
                resizeProps={ASIDE_RESIZE_PROPS}
                selectedShortcut={chat.selectedShortcut.value}
                shortcuts={[]}
                supportUpload={false}
                onAgentAction={chat.handleAgentAction}
                onAgentFeedback={chat.handleAgentFeedback}
                onCollapseChange={this.handleAsideResize}
                onDeleteShortcut={chat.closeShortcut}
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
                  chat.inputValue.value = value;
                }}
                onUpdate:selectedShortcut={(value: null | Shortcut | undefined) => {
                  chat.selectedShortcut.value = value || null;
                }}
                onUserAction={chat.handleUserAction}
                onUserInputConfirm={chat.editMessage}
                onUserShortcutConfirm={chat.editShortcutMessage}
              />
            </div>
            {this.historyVisible && (
              <SessionHistory
                style={{ right: `${this.historyPosition.right}px`, top: `${this.historyPosition.top}px` }}
                currentHasContents={this.hasSessionContents}
                currentSessionCode={chat.currentSessionCode.value}
                hasMore={chat.hasMoreSessions.value}
                loadingMore={chat.isLoadingMoreSessions.value}
                sessions={chat.sessions.value}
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
        {this.isEntryEnabled && !this.dock && (
          <Nimbus
            zIndex={CHAT_Z_INDEX - 1}
            onClick={this.toggle}
          />
        )}
        {this.isEntryEnabled && chat.conversationSettings.value?.enableWordSelectionPopup && (
          <AiSelection
            shortcuts={this.selectionShortcuts}
            visible={this.selectionVisible}
            onSelectionChange={(text: string) => {
              this.selectionText = text;
            }}
            onSelectShortcut={this.handleSelectionShortcut}
            onUpdate:visible={(value: boolean) => {
              this.selectionVisible = value;
            }}
          />
        )}
      </div>
    );
  },
});
