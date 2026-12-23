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
import { nextTick } from 'vue';

const STORAGE_KEY = 'monitor-ai-whale-preferences';
interface Preferences {
  asideFullscreen?: boolean;
  minimized?: boolean;
  nimbusOffsetY?: number;
}

export const readPreferences = (): Preferences => {
  try {
    const value = JSON.parse(window.localStorage.getItem(STORAGE_KEY) || '{}');
    return value && typeof value === 'object' ? value : {};
  } catch {
    return {};
  }
};

export const savePreferences = (patch: Preferences) => {
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify({ ...readPreferences(), ...patch }));
  } catch {
    // 隐私模式和存储配额不影响本次操作。
  }
};

export const isMac = () => /mac/i.test(navigator.platform || navigator.userAgent);

export const isWhaleShortcut = (event: KeyboardEvent) => {
  if (event.defaultPrevented || event.repeat || event.isComposing || event.shiftKey || event.altKey) return false;
  if (event.key?.toLowerCase() !== 'i' || event.metaKey !== isMac() || event.ctrlKey === isMac()) return false;
  // 从实际键盘目标判断，避免覆盖富文本斜体和代码编辑器的快捷键。
  const target = (event.composedPath?.()[0] || event.target) as HTMLElement;
  return (
    !target?.isContentEditable &&
    !target?.closest?.('input,textarea,select,[role="textbox"],.monaco-editor,.CodeMirror,.cm-editor')
  );
};

type FullscreenDocument = Document & { webkitExitFullscreen?: () => void; webkitFullscreenElement?: Element };
type FullscreenTarget = HTMLElement & { webkitRequestFullscreen?: () => void };

/** 浏览器全屏只属于 chat-x 内容侧栏，和宿主的整窗铺满、告警停靠分别处理。 */
export const createAsideFullscreen = (getRoot: () => HTMLElement | undefined, docked = () => false) => {
  const doc = document as FullscreenDocument;
  const current = () => doc.fullscreenElement || doc.webkitFullscreenElement;
  const target = () => getRoot()?.querySelector<FullscreenTarget>('.ai-full-screen-wrapper');
  let owner: Element | undefined;
  let open = false;
  let revision = 0;

  const exit = async (element: Element) => {
    if (element !== current()) return;
    try {
      if (doc.exitFullscreen) await doc.exitFullscreen();
      else doc.webkitExitFullscreen?.();
    } catch {
      // 浏览器可能正在自动退出全屏。
    }
  };
  const change = () => {
    const element = current();
    if (element && element === target()) {
      if (docked()) return;
      if (!open) {
        void exit(element);
        return;
      }
      owner = element;
      savePreferences({ asideFullscreen: true });
    } else if (owner && !element) {
      owner = undefined;
      if (open) savePreferences({ asideFullscreen: false });
    }
  };
  const close = () => {
    revision += 1;
    open = false;
    const element = current();
    if (element && (element === owner || element === target())) void exit(element);
    owner = undefined;
  };
  const restore = async (expand: () => void) => {
    open = true;
    const request = ++revision;
    if (readPreferences().asideFullscreen !== true || current()) return;
    expand();
    await nextTick();
    const element = target();
    if (!element || request !== revision || current()) return;
    try {
      if (element.requestFullscreen) await element.requestFullscreen();
      else element.webkitRequestFullscreen?.();
      if (request !== revision && !open) await exit(element);
    } catch {
      // 非用户手势触发的打开可能被浏览器拒绝，保留可用的侧栏。
    }
  };
  const events = ['fullscreenchange', 'webkitfullscreenchange'];
  return {
    close,
    restore,
    start: () => events.forEach(name => doc.addEventListener(name, change)),
    dispose: () => {
      close();
      events.forEach(name => doc.removeEventListener(name, change));
    },
  };
};
