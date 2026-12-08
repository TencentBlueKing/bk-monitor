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
  onMounted,
  provide,
  shallowRef,
  watch,
} from 'vue';

import {
  type AddToChatEvent,
  type ChatDraft,
  type DetailEvent,
  type PromptEvent,
  appendDiagnosisReference,
  createDefaultServices,
  createFormatTime,
  whaleCardsServicesKey,
  zhCnMessages,
} from '@blueking/ai-whale-cards';
import {
  type IToolBtn,
  type MessageSlotProps,
  type Shortcut,
  type TagSchema,
  AiSelection,
  CHAT_Z_INDEX,
  ChatContainer,
  MessageRender,
  MessageStatus,
} from '@blueking/chat-x';
import { Message as BkMessage, Input, Popover } from 'bkui-vue';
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
import { createWhaleGenerativeUI } from './generative-ui/runtime';
import {
  AsideIcon,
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
import SessionHistory from './session-history';
import { fillSelectedText, getSelectionShortcuts, toChatShortcut } from './shortcuts';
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
/** 对话侧栏（文件产物等）展开时的宽度，与 ai-blueking 一致 */
const ASIDE_WIDTH = 560;
const ASIDE_RESIZE_PROPS = { initialDivide: ASIDE_WIDTH, min: 400 };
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

    // 卡片文案先走项目 i18n，没有翻译时用卡片包自带的中文
    const formatCardText = (key: string, params?: Record<string, number | string>) => {
      const source = zhCnMessages[key] ?? key;
      if (te(source)) return t(source, params ?? {});
      if (!params) return source;
      return source.replace(/\{(\w+)\}/g, (match, name: string) => (name in params ? String(params[name]) : match));
    };
    provide(whaleCardsServicesKey, {
      ...createDefaultServices(),
      formatTime: createFormatTime(getTimezone()),
      t: formatCardText,
    });

    const windowRef = shallowRef<HTMLElement>();
    const visible = shallowRef(false);
    /** 首次打开前不渲染对话组件 */
    const rendered = shallowRef(false);
    const historyVisible = shallowRef(false);
    const entryEnabled = shallowRef(props.entryEnabled);
    const selectionVisible = shallowRef(false);
    const selectionText = shallowRef('');
    const dock = shallowRef<DockState | null>(null);
    const asideCollapsed = shallowRef(true);
    const modeMenuVisible = shallowRef(false);
    const moreMenuVisible = shallowRef(false);
    const editingTitle = shallowRef(false);
    const titleDraft = shallowRef('');
    const autoRenaming = shallowRef(false);
    /** 告警详情注册的侧边栏位置，有它时模式菜单才出现「侧边栏」 */
    const sidebar = shallowRef<null | { target: AiWhaleSidebarTarget; token: symbol }>(null);
    // 浮层挂到 body，避免被窗口裁剪
    const commonTippyOptions = { appendTo: () => document.body };

    watch(visible, value => {
      if (value) rendered.value = true;
      emit('visibleChange', value);
    });

    const undock = (token: symbol) => {
      const current = dock.value;
      if (current?.token !== token) return;
      dock.value = null;
      chat.alertContext.value = null;
      frame.stopFollow();
      visible.value = current.previousVisible;
    };

    /** 占位节点已不在页面上时退出内嵌，宿主销毁子应用时可能来不及通知 */
    const releaseStaleDock = () => {
      const current = dock.value;
      if (current && !current.options.el.isConnected) undock(current.token);
    };

    const open = () => {
      releaseStaleDock();
      visible.value = true;
      chat.init();
    };

    /** 只在用户选择侧边栏模式后由告警详情调用 */
    const dockWindow = (options: AiWhaleDockOptions): AiWhaleDockHandle => {
      const token = Symbol('ai-whale-dock');
      const previousVisible = dock.value ? dock.value.previousVisible : visible.value;
      dock.value = { options, previousVisible, token };
      chat.alertContext.value = { alarmId: options.alarmId, bizId: options.bizId };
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
      if (current.options.onClose) current.options.onClose();
      else undock(current.token);
    };

    const close = () => {
      releaseStaleDock();
      historyVisible.value = false;
      editingTitle.value = false;
      if (dock.value) exitDock(false);
      else visible.value = false;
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
      open();
      chat.ask(t('帮我诊断分析这个告警，告警 id: {alarmId}，业务 id: {bizId}', { alarmId, bizId }), { alarmId, bizId });
    };

    const toggle = () => {
      releaseStaleDock();
      if (visible.value) close();
      else open();
    };

    const sendMessage = (content: string) => {
      open();
      chat.sendExternal(content);
    };

    const sendShortcut = (shortcut: AIBluekingShortcut) => {
      open();
      chat.openShortcut(shortcut);
    };

    const selectionShortcuts = computed<Shortcut[]>(() => [
      { components: [], id: CITE_SHORTCUT_ID, name: t('添加到聊天') } as unknown as Shortcut,
      ...getSelectionShortcuts(selectionText.value).map(toChatShortcut),
    ]);

    const handleSelectionShortcut = (shortcut: Shortcut, text: string) => {
      selectionVisible.value = false;
      if (shortcut.id === CITE_SHORTCUT_ID) {
        chat.cite.value = text;
        open();
        return;
      }
      const target = AI_BLUEKING_SHORTCUTS.find(item => item.id === shortcut.id);
      if (target) sendShortcut(fillSelectedText(target, text));
    };

    const generativeUi = createWhaleGenerativeUI({
      addToChat: (event: AddToChatEvent) => {
        chat.inputValue.value = appendDiagnosisReference(
          toChatDraft(chat.inputValue.value),
          event
        ) as unknown as TagSchema;
      },
      detail: ({ interaction }: DetailEvent) => {
        if (interaction.type === 'link') {
          if (SAFE_LINK.test(interaction.target)) window.open(interaction.target, '_blank', 'noopener,noreferrer');
          return;
        }
        if (interaction.type === 'error') BkMessage({ message: interaction.message, theme: 'error' });
      },
      prompt: (event: PromptEvent) => {
        if (chat.messageStatus.value === MessageStatus.Complete) chat.sendExternal(event.text);
      },
    });

    const handleSelectSession = (sessionCode: string) => {
      historyVisible.value = false;
      chat.switchSession(sessionCode);
    };

    const handleNewChat = () => {
      historyVisible.value = false;
      chat.newChat();
    };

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

    const setAsideCollapsed = (collapsed: boolean) => {
      if (asideCollapsed.value === collapsed) return;
      asideCollapsed.value = collapsed;
      if (collapsed) frame.collapseAside();
      else frame.expandAside(ASIDE_WIDTH);
    };

    const hasSessionContents = computed(() => Boolean(chat.currentSessionCode.value && chat.messages.value.length));
    const sessionTitle = computed(
      () => `${chat.agentName.value || t('AI 小鲸')}-${chat.currentSession.value?.sessionName || t('新会话')}`
    );

    const startRename = () => {
      if (!hasSessionContents.value) return;
      titleDraft.value = chat.currentSession.value?.sessionName || '';
      editingTitle.value = true;
    };

    const submitRename = () => {
      if (!editingTitle.value) return;
      editingTitle.value = false;
      const session = chat.currentSession.value;
      const name = titleDraft.value.trim();
      if (session && name && name !== session.sessionName) chat.renameSession(session.sessionCode, name);
    };

    const autoRename = async () => {
      const sessionCode = chat.currentSessionCode.value;
      if (!hasSessionContents.value || autoRenaming.value || !sessionCode) return;
      autoRenaming.value = true;
      try {
        await chat.autoRenameSession(sessionCode);
      } finally {
        autoRenaming.value = false;
      }
    };

    watch(chat.currentSessionCode, () => {
      editingTitle.value = false;
    });

    const setEntryEnabled = (enabled: boolean) => {
      entryEnabled.value = enabled;
      if (enabled) {
        chat.init();
        return;
      }
      selectionVisible.value = false;
      historyVisible.value = false;
      // 内嵌中的诊断面板由告警详情控制，这里只保证退出内嵌后不再弹出浮窗
      if (dock.value) dock.value = { ...dock.value, previousVisible: false };
      else visible.value = false;
    };

    const reset = () => {
      historyVisible.value = false;
      if (!dock.value) visible.value = false;
      chat.reset();
      // 划词弹窗依赖智能体配置，清空后重新拉取
      if (entryEnabled.value) chat.init();
    };

    onMounted(() => {
      // 划词弹窗是否可用取决于智能体配置
      if (entryEnabled.value) chat.init();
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
      chat,
      close,
      commonTippyOptions,
      dock,
      editingTitle,
      entryEnabled,
      frame,
      generativeUi,
      handleNewChat,
      handleSelectSession,
      handleSelectionShortcut,
      hasSessionContents,
      historyVisible,
      modeMenuVisible,
      moreMenuVisible,
      rendered,
      sessionTitle,
      setAsideCollapsed,
      sidebarAvailable,
      startRename,
      submitRename,
      switchMode,
      titleDraft,
      toggle,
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
    const { chat, frame } = this;
    const fullScreen = frame.fullScreen.value;

    const renderIconButton = (options: {
      active?: boolean;
      disabled?: boolean;
      icon: FunctionalComponent;
      label: string;
      onClick?: () => void;
    }) => {
      const Icon = options.icon;
      return (
        <button
          class={['ai-whale-header__button', { 'is-active': options.active }]}
          aria-label={options.label}
          disabled={options.disabled}
          title={options.label}
          type='button'
          onClick={options.onClick}
        >
          <Icon />
        </button>
      );
    };

    /** 菜单浮层渲染在窗口内，避免被窗口层级盖住 */
    const renderMenu = (options: {
      content: () => unknown;
      offset: { crossAxis?: number; mainAxis: number };
      onVisibleChange: (visible: boolean) => void;
      placement: 'bottom-end' | 'bottom-start';
      trigger: () => unknown;
    }) => (
      <Popover
        extCls='ai-whale-menu-popover'
        arrow={false}
        clickContentAutoHide={true}
        disableTeleport={true}
        offset={options.offset}
        placement={options.placement}
        theme='light'
        trigger='click'
        onAfterHidden={() => options.onVisibleChange(false)}
        onAfterShow={() => options.onVisibleChange(true)}
      >
        {{ default: options.trigger, content: options.content }}
      </Popover>
    );

    const renderMenuItem = (options: {
      active?: boolean;
      disabled?: boolean;
      icon?: FunctionalComponent;
      label: string;
      onClick: () => void;
      tips?: string;
    }) => {
      const Icon = options.icon;
      return (
        <li
          class={['ai-whale-menu__item', { 'is-active': options.active, 'is-disabled': options.disabled }]}
          title={options.tips}
          onClick={() => {
            if (!options.disabled) options.onClick();
          }}
        >
          {Icon && <Icon />}
          <span>{options.label}</span>
        </li>
      );
    };

    const renderModeMenu = () =>
      renderMenu({
        offset: { crossAxis: 75, mainAxis: 12 },
        placement: 'bottom-end',
        onVisibleChange: visible => {
          this.modeMenuVisible = visible;
        },
        trigger: () =>
          renderIconButton({
            active: this.modeMenuVisible,
            icon: ModeIcon,
            label: this.t('模式切换'),
          }),
        content: () => (
          <ul
            class='ai-whale-menu is-mode'
            data-no-drag
          >
            {this.sidebarAvailable &&
              renderMenuItem({
                active: this.windowMode === 'sidebar',
                icon: SidebarModeIcon,
                label: this.t('侧边栏'),
                onClick: () => this.switchMode('sidebar'),
              })}
            {renderMenuItem({
              active: this.windowMode === 'float',
              icon: FloatModeIcon,
              label: this.t('悬浮'),
              onClick: () => this.switchMode('float'),
            })}
            {renderMenuItem({
              active: this.windowMode === 'fullScreen',
              icon: FullScreenModeIcon,
              label: this.t('全屏'),
              onClick: () => this.switchMode('fullScreen'),
            })}
          </ul>
        ),
      });

    const renderMoreMenu = () => {
      const tips = this.hasSessionContents ? undefined : this.t('请先发起会话');
      return renderMenu({
        offset: { mainAxis: 4 },
        placement: 'bottom-start',
        onVisibleChange: visible => {
          this.moreMenuVisible = visible;
        },
        trigger: () =>
          renderIconButton({
            active: this.moreMenuVisible,
            icon: MoreIcon,
            label: this.t('更多'),
          }),
        content: () => (
          <ul
            class='ai-whale-menu'
            data-no-drag
          >
            {renderMenuItem({
              disabled: !this.hasSessionContents,
              label: this.t('重命名'),
              tips,
              onClick: this.startRename,
            })}
            {renderMenuItem({
              disabled: !this.hasSessionContents || this.autoRenaming,
              label: this.autoRenaming ? this.t('生成中...') : this.t('自动生成命名'),
              tips,
              onClick: this.autoRename,
            })}
          </ul>
        ),
      });
    };

    const renderTitle = () => {
      if (this.editingTitle) {
        return (
          <Input
            class='ai-whale-header__rename'
            v-model={this.titleDraft}
            maxlength={128}
            size='small'
            // 组件内部支持自动聚焦，但类型里没有声明
            {...{ autofocus: true }}
            onBlur={this.submitRename}
            onEnter={this.submitRename}
            onKeydown={(_value: string, event: KeyboardEvent) => {
              if (event?.key === 'Escape') this.editingTitle = false;
            }}
          />
        );
      }
      return (
        <span
          class='ai-whale-header__title'
          title={this.sessionTitle}
        >
          {this.sessionTitle}
        </span>
      );
    };

    const renderHeader = () => (
      <header
        class={['ai-whale-header', { 'is-docked': Boolean(this.dock) }]}
        onPointerdown={this.dock ? undefined : frame.startDrag}
      >
        <div class='ai-whale-header__main'>
          <img
            class='ai-whale-header__logo'
            alt=''
            draggable={false}
            src={whaleLogo}
          />
          {renderTitle()}
          {renderMoreMenu()}
        </div>
        <div
          class='ai-whale-header__actions'
          data-no-drag
        >
          {renderIconButton({
            disabled: !chat.messages.value.length,
            icon: NewChatIcon,
            label: this.t('新会话'),
            onClick: this.handleNewChat,
          })}
          {renderIconButton({
            active: this.historyVisible,
            icon: HistoryIcon,
            label: this.t('历史会话'),
            onClick: () => {
              this.historyVisible = !this.historyVisible;
            },
          })}
          <span class='ai-whale-header__gap' />
          {renderModeMenu()}
          {renderIconButton({ icon: CloseIcon, label: this.t('关闭'), onClick: this.close })}
          <span class='ai-whale-header__divider' />
          {renderIconButton({
            icon: AsideIcon,
            label: this.asideCollapsed ? this.t('展开侧栏') : this.t('收起侧栏'),
            onClick: () => this.setAsideCollapsed(!this.asideCollapsed),
          })}
        </div>
      </header>
    );

    const renderMessage = (slotProps: MessageSlotProps) => <MessageRender {...slotProps} />;

    return (
      <div class='ai-whale-app'>
        {this.rendered && (
          <div
            ref='windowRef'
            style={frame.style.value}
            class={['ai-whale-window', { 'is-docked': this.dock, 'is-full-screen': !this.dock && fullScreen }]}
            v-show={this.visible}
          >
            {renderHeader()}
            <div class='ai-whale-window__body'>
              <ChatContainer
                v-slots={{ message: renderMessage }}
                asideCollapsed={this.asideCollapsed}
                chatLoading={chat.loading.value}
                cite={chat.cite.value}
                commonTippyOptions={this.commonTippyOptions}
                generativeUi={this.generativeUi}
                menuSources={[]}
                messages={chat.messages.value}
                messageStatus={chat.messageStatus.value}
                messageTools={HIDDEN_AGENT_TOOLS}
                models={[]}
                modelValue={chat.inputValue.value}
                openingRemark={chat.conversationSettings.value?.openingRemark}
                placeholder={this.dock ? this.t('在页面上划词，可添加至聊天继续追问...') : undefined}
                resizeProps={ASIDE_RESIZE_PROPS}
                selectedShortcut={chat.selectedShortcut.value}
                shortcuts={chat.chatShortcuts.value}
                supportUpload={false}
                onAgentAction={chat.handleAgentAction}
                onAgentFeedback={chat.handleAgentFeedback}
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
                currentSessionCode={chat.currentSessionCode.value}
                hasMore={chat.hasMoreSessions.value}
                loadingMore={chat.isLoadingMoreSessions.value}
                sessions={chat.sessions.value}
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
        {this.entryEnabled && !this.dock && (
          <Nimbus
            zIndex={CHAT_Z_INDEX - 1}
            onClick={this.toggle}
          />
        )}
        {this.entryEnabled && chat.conversationSettings.value?.enableWordSelectionPopup && (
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
