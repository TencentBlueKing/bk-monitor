/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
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
import { defineComponent, nextTick, onMounted, ref } from 'vue';

import AIBlueking from '@blueking/ai-blueking';
import { configureNativeSdkComponent } from '@/platform/compat/native-sdk-vue';
configureNativeSdkComponent(AIBlueking);

import { random } from '@/shared/lib/util';
import { AI_BLUEKING_QUERY_STRING, AI_BLUEKING_SHORTCUTS } from './ai-type';

import '@blueking/ai-blueking/dist/vue3/style.css';
import './ai-assistant.scss';

// The Vue3 declarations require persisted agent-command fields for this method.
// Its shipped use-shortcut implementation also accepts the existing custom
// component shortcuts; keep that verified contract without inventing backend fields.
type NativeAiInstance = Omit<InstanceType<typeof AIBlueking>, 'handleShortcutClick'> & {
  handleShortcutClick(data: {
    shortcut: (typeof AI_BLUEKING_SHORTCUTS)[number] | (typeof AI_BLUEKING_QUERY_STRING)[number];
    source: 'popup' | 'main';
  }): void;
};

export interface IRowSendData {
  space_uid: string;
  index_set_id: string;
  log: string;
  query?: string;
  context_count?: number;
  index: number;
  type: string;
}

export interface IQueryStringSendData {
  index_set_id: string;
  description: string;
  domain: string;
  fields: string;
}

export interface IAssitantOptions {
  defaultWidth: number;
  defaultHeight: number;
  defaultTop: number;
  defaultLeft: number;
  draggable: boolean;
  title: string;
  maxWidth?: number | string;
  defaultChatInputPosition?: 'bottom' | undefined;
  showCompressionIcon?: boolean;
  showMoreIcon?: boolean;
  showNewChatIcon?: boolean;
  showHistoryIcon?: boolean;
}

export type IAssitantOptionsType = 'log_analysis' | 'query_string_generate';

export interface IAssitantInstance {
  open: (_sendMsg: boolean, _args: IRowSendData) => void;
  close: () => void;
  sendMessage: (_msg: string) => void;
  setCiteText: (_text: string) => void;
  show: () => void;
  updateOptions: (_options: Partial<IAssitantOptions>, _type: IAssitantOptionsType) => Promise<boolean>;
  getOptions: () => IAssitantOptions;
  isShown: () => boolean;
  setPosition: (_x?: number, _y?: number, _width?: number, _height?: number) => void;
  queryStringShowAiAssistant: (_args: IQueryStringSendData) => void;
}

export default defineComponent({
  emits: ["close","show"],

  name: 'BklogAiAssitant',
  setup(_props, { expose, emit }) {
    const aiBlueking = ref<NativeAiInstance | null>(null);

    let openSeq = 0;
    let needsNewSession = false;

    const isShow = ref(false);
    const isAutoSubmitting = ref(false);

    const defaultOptions = {
      defaultWidth: 400,
      defaultHeight: undefined,
      defaultTop: 0,
      defaultLeft: undefined,
      draggable: true,
      title: undefined,
      defaultChatInputPosition: 'bottom' as const,
      maxWidth: 1000,
      showCompressionIcon: true,
      showMoreIcon: true,
      showNewChatIcon: true,
      showHistoryIcon: true,
    };

    const aiAssitantOptions = ref<IAssitantOptions>({ ...defaultOptions });

    const apiUrl = `${window.AJAX_URL_PREFIX || '/api/v1'}ai_assistant`;
    // 初始先传空字符串，挂载后再切到 apiUrl，利用 SDK 的 watch(url) 在空闲期静默预热 initSession（不弹出面板）
    const activeApiUrl = ref('');
    const shortcuts = ref<any[]>([...AI_BLUEKING_SHORTCUTS]);

    const ensureApiUrlReady = async () => {
      if (!activeApiUrl.value) {
        activeApiUrl.value = apiUrl;
        await nextTick();
      }
    };

    onMounted(() => {
      nextTick(() => {
        if (!activeApiUrl.value) {
          activeApiUrl.value = apiUrl;
        }
      });
    });

    // 固定 requestOptions 对象引用，避免每次重渲染触发 SDK 内部 deep watch 重置配置
    const requestOptions = {
      beforeRequest: (data: Record<string, any>) => {
        return {
          ...data,
          headers: {
            // The shipped fetch runtime uses `headers`; its declaration
            // currently spells this field `header`.
            ...('headers' in data && data.headers && typeof data.headers === 'object' ? data.headers : {}),
            Traceparent: `00-${random(32, 'abcdef0123456789')}-${random(16, 'abcdef0123456789')}-01`,
          },
        };
      },
    };

    /** ai-blueking 内部 stop/abort 的已知噪音，不影响业务继续打开助手 */
    const isIgnorableAiBluekingError = (error: unknown) => {
      if (!error) {
        return false;
      }
      const name = (error as { name?: string }).name;
      if (name === 'AbortError') {
        return true;
      }
      const message = error instanceof Error ? error.message : String(error);
      return (
        message.includes('signal is aborted') ||
        message.includes("Cannot read properties of undefined (reading 'content')")
      );
    };

    // 暂停聊天。ai-blueking 在无有效流式消息时调用 stop 可能触发 AbortError / 空 content，业务侧兜底。
    const handleStop = async () => {
      try {
        await aiBlueking.value?.handleStop?.();
      } catch (error) {
        if (!isIgnorableAiBluekingError(error)) {
          console.warn('[bklog-ai-assistant] stop failed', error);
        }
      }
    };

    const hasVisibleSessionMessages = () => {
      const instance = aiBlueking.value as (NativeAiInstance & { sessionContents?: unknown }) | null;
      const contents = instance?.sessionContents as { value?: unknown[] } | unknown[] | undefined;
      const list = Array.isArray(contents)
        ? contents
        : contents && typeof contents === 'object' && Array.isArray(contents.value)
          ? contents.value
          : [];
      return list.length > 0;
    };

    /** 清空前端残留的引用文本与消息展示态，清空前先记录是否已有历史消息以保障新建独立会话 */
    const clearTransientState = () => {
      if (hasVisibleSessionMessages()) {
        needsNewSession = true;
      }
      try {
        aiBlueking.value?.setCiteText?.('');
      } catch {
        // ignore
      }
      const instance = aiBlueking.value as (NativeAiInstance & { sessionContents?: unknown }) | null;
      const contents = instance?.sessionContents as { value?: unknown[] } | unknown[] | undefined;
      if (Array.isArray(contents)) {
        contents.splice(0, contents.length);
      } else if (contents && typeof contents === 'object' && Array.isArray(contents.value)) {
        contents.value = [];
      }
    };

    /** 构造 shortcut：从静态模板深拷贝，仅在入参有效时覆写，保留模板预设必填默认值（如 context_count: 10） */
    const buildShortcut = (
      template: (typeof AI_BLUEKING_SHORTCUTS)[number] | (typeof AI_BLUEKING_QUERY_STRING)[number],
      args: Record<string, any>,
    ) => {
      const shortcut = structuredClone(template);
      shortcut.components.forEach(comp => {
        const value = args?.[comp.key];
        if (value !== undefined && value !== null && value !== '') {
          comp.default = typeof value === 'object' ? JSON.stringify(value).replace(/<\/?mark>/gim, '') : String(value);
        }
      });
      return shortcut;
    };

    const canShortcutAutoSubmit = (
      shortcut: (typeof AI_BLUEKING_SHORTCUTS)[number] | (typeof AI_BLUEKING_QUERY_STRING)[number],
    ) => {
      return shortcut.components.every(
        comp => !comp.required || (comp.default !== undefined && comp.default !== null && comp.default !== ''),
      );
    };

    /**
     * 秒开面板：走 handleShow() 默认快分支（第 0ms 同步显示面板），
     * 避免 handleShow(undefined, { isTemporary: true }) 把面板显示压在 7 个串行接口之后导致 5s+ 白等。
     * 若当前会话已有过对话或历史消息，则在面板已可见状态下新建独立空会话，确保上下文 0 污染。
     */
    const safeHandleShow = async (requireFreshSession = true, isStale?: () => boolean) => {
      await ensureApiUrlReady();
      if (isStale?.()) return;
      try {
        await Promise.resolve(aiBlueking.value?.handleShow?.());
      } catch (error) {
        if (!isIgnorableAiBluekingError(error)) {
          throw error;
        }
      }
      if (isStale?.()) return;
      if (requireFreshSession && (needsNewSession || hasVisibleSessionMessages())) {
        try {
          await aiBlueking.value?.addNewSession?.();
          if (!isStale?.()) {
            needsNewSession = false;
          }
        } catch (error) {
          if (!isIgnorableAiBluekingError(error)) {
            console.warn('[bklog-ai-assistant] addNewSession failed', error);
          }
        }
      }
    };

    const hiddenAiAssistant = () => {
      openSeq += 1;
      isAutoSubmitting.value = false;
      aiBlueking.value?.handleClose?.();
    };

    const handleClose = () => {
      openSeq += 1;
      isShow.value = false;
      isAutoSubmitting.value = false;
      clearTransientState();
      emit('close');
    };

    const clearAutoSubmitting = () => {
      isAutoSubmitting.value = false;
    };

    const markSessionUsed = () => {
      needsNewSession = true;
    };

    const handleShow = () => {
      isShow.value = true;
      emit('show');
    };

    /**
     * 设置AI助手开始（通过递增序号防连点串台，每次开启均停旧流、清残留态并新建独立临时会话）
     * @param sendMsg 是否发送消息
     * @param args 消息内容
     */
    const showAiAssistant = async (sendMsg = false, args: IRowSendData) => {
      const seq = ++openSeq;
      const isStale = () => seq !== openSeq;
      if (isShow.value) {
        await handleStop();
        if (isStale()) return;
      }
      clearTransientState();
      if (!sendMsg) {
        isAutoSubmitting.value = false;
        return;
      }
      isAutoSubmitting.value = true;
      try {
        await safeHandleShow(true, isStale);
        if (isStale()) return;
        const shortcut = buildShortcut(AI_BLUEKING_SHORTCUTS[0], args as Record<string, any>);
        if (!canShortcutAutoSubmit(shortcut)) {
          isAutoSubmitting.value = false;
        }
        needsNewSession = true;
        aiBlueking.value?.handleShortcutClick?.({
          shortcut,
          source: 'popup',
        });
      } catch (error) {
        if (!isStale()) {
          isAutoSubmitting.value = false;
        }
        throw error;
      }
    };

    const handleShortcutFilter = () => {
      return false;
    };

    /**
     * 推送消息
     * @param msg
     */
    const sendMessage = (msg: string) => {
      isAutoSubmitting.value = false;
      if (!isShow.value) {
        const seq = ++openSeq;
        const isStale = () => seq !== openSeq;
        safeHandleShow(true, isStale).then(() => {
          if (isStale()) return;
          needsNewSession = true;
          aiBlueking.value?.handleSendMessage(msg);
        });
        return;
      }

      needsNewSession = true;
      aiBlueking.value?.handleSendMessage(msg);
    };

    /**
     * 设置引用文本
     * @param text
     */
    const setCiteText = (text: string) => {
      isAutoSubmitting.value = false;
      if (!isShow.value) {
        const seq = ++openSeq;
        const isStale = () => seq !== openSeq;
        safeHandleShow(true, isStale).then(() => {
          if (isStale()) return;
          aiBlueking.value?.setCiteText(text);
        });
        return;
      }

      aiBlueking.value?.setCiteText(text);
    };

    const syncGeometry = (options: IAssitantOptions) => {
      const instance = aiBlueking.value as
        | (NativeAiInstance & {
            updatePositionAndSize?: (x: number, y: number, w: number, h: number) => void;
          })
        | null;
      if (!instance) return;
      const width = options.defaultWidth ?? defaultOptions.defaultWidth;
      const top = options.defaultTop ?? 0;
      const viewportWidth = typeof window !== 'undefined' ? window.innerWidth : 1440;
      const viewportHeight = typeof window !== 'undefined' ? window.innerHeight : 900;
      const left = options.defaultLeft !== undefined ? options.defaultLeft : Math.max(0, viewportWidth - width);
      const height = options.defaultHeight !== undefined ? options.defaultHeight : Math.max(400, viewportHeight - top);
      if (typeof instance.updatePositionAndSize === 'function') {
        instance.updatePositionAndSize(left, top, width, height);
      } else {
        instance.updatePosition?.(left, top);
        instance.updateSize?.(width, height);
      }
    };

    /**
     * 更新选项（复用 AIBlueking 实例，不再销毁重建，保留 SDK 初始化与 agentInfo 缓存）
     * @param options 选项
     * @param type 类型 log_analysis 日志解读，query_string_generate 自然语言转查询语句
     * @returns
     */
    const updateOptions = (options: Partial<IAssitantOptions> = {}, type: IAssitantOptionsType = 'log_analysis') => {
      if (type === 'query_string_generate') {
        shortcuts.value = [...AI_BLUEKING_QUERY_STRING];
      } else {
        shortcuts.value = [...AI_BLUEKING_SHORTCUTS];
      }

      const newOptions: IAssitantOptions = {
        ...defaultOptions,
        ...options,
      };
      aiAssitantOptions.value = newOptions;
      syncGeometry(newOptions);
      return Promise.resolve(true);
    };

    /**
     * 设置位置
     * @param x
     * @param y
     * @param width
     * @param height
     */
    const setPosition = (x?: number, y?: number, width?: number, height?: number) => {
      if (x !== undefined && y !== undefined) {
        aiBlueking.value?.updatePosition(x, y);
        aiAssitantOptions.value.defaultLeft = x;
        aiAssitantOptions.value.defaultTop = y;
      }

      if (width !== undefined && height !== undefined) {
        aiBlueking.value?.updateSize(width, height);
        aiAssitantOptions.value.defaultWidth = width;
        aiAssitantOptions.value.defaultHeight = height;
      }
    };

    /**
     * 自然语言转查询语句
     * @param args
     */
    const queryStringShowAiAssistant = async (args: IQueryStringSendData) => {
      const seq = ++openSeq;
      const isStale = () => seq !== openSeq;
      isAutoSubmitting.value = false;
      if (isShow.value) {
        await handleStop();
        if (isStale()) return;
      }
      clearTransientState();
      await safeHandleShow(true, isStale);
      if (isStale()) return;
      const shortcut = buildShortcut(AI_BLUEKING_QUERY_STRING[0], args as Record<string, any>);
      try {
        needsNewSession = true;
        aiBlueking.value?.handleShortcutClick?.({
          shortcut,
          source: 'popup',
        });
      } catch (error) {
        console.error(error);
      }
    };

    expose({
      open: showAiAssistant,
      close: hiddenAiAssistant,
      sendMessage,
      setCiteText,
      show: () => {
        const seq = ++openSeq;
        isAutoSubmitting.value = false;
        return safeHandleShow(true, () => seq !== openSeq);
      },
      updateOptions,
      getOptions: () => aiAssitantOptions.value,
      isShown: () => isShow.value,
      setPosition,
      queryStringShowAiAssistant,
      isShow,
      aiBluekingInstance: aiBlueking,
    });

    return () => (
      <div class='bklog-ai-blueking-container'>
        <AIBlueking
          ref={aiBlueking}
          requestOptions={requestOptions}
          enablePopup={false}
          hideNimbus={true}
          prompts={[]}
          shortcutFilter={handleShortcutFilter}
          shortcuts={shortcuts.value}
          showHistoryIcon={false}
          url={activeApiUrl.value}
          onClose={handleClose}
          onShow={handleShow}
          onSendMessage={markSessionUsed}
          onReceiveStart={clearAutoSubmitting}
          onReceiveText={clearAutoSubmitting}
          onReceiveEnd={clearAutoSubmitting}
          onStop={clearAutoSubmitting}
          onSdkError={clearAutoSubmitting}
          extCls={`bklog-ai-blueking-container${isAutoSubmitting.value ? ' is-auto-submitting' : ''}`}
          defaultWidth={aiAssitantOptions.value.defaultWidth}
          defaultHeight={aiAssitantOptions.value.defaultHeight}
          defaultTop={aiAssitantOptions.value.defaultTop}
          defaultLeft={aiAssitantOptions.value.defaultLeft}
          draggable={aiAssitantOptions.value.draggable}
          title={aiAssitantOptions.value.title}
          maxWidth={aiAssitantOptions.value.maxWidth}
          defaultChatInputPosition={aiAssitantOptions.value.defaultChatInputPosition}
          showCompressionIcon={aiAssitantOptions.value.showCompressionIcon}
          showMoreIcon={aiAssitantOptions.value.showMoreIcon}
          showNewChatIcon={aiAssitantOptions.value.showNewChatIcon}
        />
      </div>
    );
  },
});
