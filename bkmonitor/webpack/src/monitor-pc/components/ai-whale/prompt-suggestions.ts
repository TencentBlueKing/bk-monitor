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
const HOST_SELECTOR = '.monitor-whale-followup-host';
const COMPOSER_SELECTOR = '.chat-input-wrapper';
const EDITOR_SELECTOR = 'textarea.input-area';
const API_PATH = '/ai_whale/chat';
const CHAT_PATH = `${API_PATH}/chat_completion/`;
const HISTORY_PATH = `${API_PATH}/session_content/content/`;
const SESSION_PATH = `${API_PATH}/session/`;

interface ChatRequest {
  data?: unknown;
  url: string;
}

/** The installed Vue 2 bridge exposes request hooks, but no setter or slot for its textarea. */
export default class WhalePromptSuggestions {
  private handleInput = (event: Event) => {
    if (event.target === this.editor) this.syncVisibility();
  };
  private handleTab = (event: KeyboardEvent) => {
    if (
      event.target !== this.editor ||
      event.key !== 'Tab' ||
      event.isComposing ||
      event.shiftKey ||
      event.ctrlKey ||
      event.altKey ||
      event.metaKey ||
      !this.canFill ||
      this.panel?.hidden
    )
      return;
    const first = this.panel?.querySelector('button');
    if (!first?.isConnected) return;
    event.preventDefault();
    event.stopPropagation();
    first.click();
  };
  private latest: ReturnType<typeof requestContext> = null;

  private panel: HTMLElement | null = null;

  private pending: AbortController | null = null;

  private fill(suggestion: string) {
    const editor = this.editor;
    if (!editor || !this.canFill) return;
    editor.value = suggestion;
    editor.dispatchEvent(new Event('input', { bubbles: true }));
    editor.focus();
  }

  private async load(context: NonNullable<ReturnType<typeof requestContext>>) {
    const biz = this.options.business();
    if (!this.options.active() || !/^[1-9][0-9]*$/.test(biz)) return;

    this.pending?.abort();
    const controller = new AbortController();
    this.pending = controller;
    try {
      const response = await fetch(`${API_PATH}/prompt_suggestion/?bk_biz_id=${biz}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', ...this.options.headers() },
        body: JSON.stringify({ session_code: context.session }),
        signal: controller.signal,
      });
      if (!response.ok) return;
      const payload = await response.json();
      const items = payload?.data?.suggestions;
      if (
        this.pending === controller &&
        this.latest?.key === context.key &&
        this.options.active() &&
        this.options.business() === biz &&
        payload?.result === true &&
        Array.isArray(items)
      ) {
        this.render(items.filter(value => typeof value === 'string' && value.length <= 60).slice(0, 3));
      }
    } catch {
      // Suggestions are optional and must never affect chat completion.
    }
  }

  private render(suggestions: string[]) {
    const composer = this.composer;
    if (!composer || !suggestions.length) return;
    const panel = document.createElement('div');
    panel.className = 'monitor-whale-prompt-suggestions';
    panel.setAttribute('role', 'group');
    panel.setAttribute('aria-label', this.options.label());
    const label = document.createElement('span');
    label.textContent = this.options.label();
    panel.append(label);
    suggestions.forEach((suggestion, index) => {
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = suggestion;
      if (index === 0) {
        button.setAttribute('aria-keyshortcuts', 'Tab');
        const shortcut = document.createElement('kbd');
        shortcut.textContent = 'Tab';
        shortcut.setAttribute('aria-hidden', 'true');
        button.append(shortcut);
      }
      button.addEventListener('click', () => this.fill(suggestion));
      panel.append(button);
    });
    this.panel?.remove();
    this.panel = panel;
    composer.prepend(panel);
    this.syncVisibility();
  }

  private syncVisibility() {
    if (this.panel) this.panel.hidden = !this.canFill;
  }

  constructor(
    private options: {
      active: () => boolean;
      business: () => string;
      headers: () => Record<string, string>;
      label: () => string;
    }
  ) {
    document.addEventListener('keydown', this.handleTab, true);
    document.addEventListener('input', this.handleInput, true);
  }

  private get canFill() {
    const editor = this.editor;
    return this.options.active() && editor && !editor.disabled && !editor.readOnly && !editor.value.trim();
  }

  private get composer() {
    return document.querySelector<HTMLElement>(`${HOST_SELECTOR} ${COMPOSER_SELECTOR}`);
  }

  private get editor() {
    return this.composer?.querySelector<HTMLTextAreaElement>(EDITOR_SELECTOR);
  }

  afterRequest(request: ChatRequest, response: Response) {
    const context = requestContext(request);
    if (
      !response.ok ||
      !context ||
      context.key !== this.latest?.key ||
      ![CHAT_PATH, HISTORY_PATH].includes(context.path)
    ) {
      return;
    }
    void this.load(context);
  }

  beforeRequest(request: ChatRequest) {
    const context = requestContext(request);
    if (context && [CHAT_PATH, HISTORY_PATH, SESSION_PATH].includes(context.path)) {
      this.clear();
      this.latest = context;
    }
  }

  clear() {
    this.latest = null;
    this.pending?.abort();
    this.pending = null;
    this.panel?.remove();
    this.panel = null;
  }

  destroy() {
    this.clear();
    document.removeEventListener('keydown', this.handleTab, true);
    document.removeEventListener('input', this.handleInput, true);
  }
}

function requestContext(request: ChatRequest) {
  const url = new URL(request.url, window.location.origin);
  if (url.origin !== window.location.origin) return null;
  const data =
    typeof request.data === 'object' && request.data !== null ? (request.data as Record<string, unknown>) : {};
  const session = data.session_code ?? url.searchParams.get('session_code');
  if (typeof session !== 'string' || !session) return null;
  return { session, path: url.pathname, key: JSON.stringify([url.pathname, session, data.session_content_id]) };
}
