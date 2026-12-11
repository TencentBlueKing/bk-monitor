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
const CONTENT_PATH = `${API_PATH}/session_content/`;
const HISTORY_PATH = `${CONTENT_PATH}content/`;
const SESSION_PATH = `${API_PATH}/session/`;
const CONTENT_SAVED_HEADER = 'X-AI-Whale-Content-Saved';

interface ChatRequest {
  data?: unknown;
  url: string;
}

interface SessionMessage {
  id?: number | string;
  role: string;
  sessionCode: string;
}

interface SuggestionContext {
  assistantId?: string;
  business: string;
  historyRequest?: ChatRequest;
  requested: boolean;
  session: string;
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
  private latest: null | SuggestionContext = null;

  private panel: HTMLElement | null = null;

  private pending: AbortController | null = null;

  private saveRequests = new WeakMap<ChatRequest, SuggestionContext>();

  private fill(suggestion: string) {
    const editor = this.editor;
    if (!editor || !this.canFill) return;
    editor.value = suggestion;
    editor.dispatchEvent(new Event('input', { bubbles: true }));
    editor.focus();
  }

  private async load(context: SuggestionContext) {
    const { business, session } = context;
    if (
      context.requested ||
      !this.options.active() ||
      this.options.business() !== business ||
      !/^-?[0-9]+$/.test(business)
    ) {
      return;
    }

    context.requested = true;
    const controller = new AbortController();
    this.pending = controller;
    try {
      const response = await fetch(`${API_PATH}/prompt_suggestion/?bk_biz_id=${business}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', ...this.options.headers() },
        body: JSON.stringify({ session_code: session }),
        signal: controller.signal,
      });
      if (!response.ok) return;
      const payload = await response.json();
      const items = payload?.data?.suggestions;
      if (
        this.pending === controller &&
        this.latest === context &&
        this.options.active() &&
        this.options.business() === business &&
        payload?.result === true &&
        Array.isArray(items)
      ) {
        this.render(items.filter(value => typeof value === 'string' && value.length <= 60).slice(0, 3));
      }
    } catch {
      // Suggestions are optional and must never affect chat completion.
    } finally {
      if (this.pending === controller) this.pending = null;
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
      messages: () => readonly SessionMessage[];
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

  afterRequest(request: ChatRequest, response?: Response) {
    const context = this.latest;
    if (!context || !response?.ok) return;
    // The SDK consumes the JSON body before calling this hook.
    if (
      context.historyRequest === request ||
      (this.saveRequests.get(request) === context && response.headers.get(CONTENT_SAVED_HEADER) === '1')
    ) {
      void this.load(context);
    }
  }

  beforeRequest(request: ChatRequest) {
    const url = new URL(request.url, window.location.origin);
    if (url.origin !== window.location.origin) return;
    const { pathname } = url;
    const data =
      typeof request.data === 'object' && request.data !== null ? (request.data as Record<string, unknown>) : {};
    const session = data.session_code ?? url.searchParams.get('session_code');
    if (typeof session !== 'string' || !session) return;

    if (pathname === SESSION_PATH || (pathname === CONTENT_PATH && data.role === 'user')) {
      this.clear();
    } else if (pathname === HISTORY_PATH) {
      this.clear();
      this.latest = { business: this.options.business(), historyRequest: request, requested: false, session };
    } else if (pathname === CHAT_PATH) {
      // The SDK gives the stream the user ID and creates its assistant placeholder before this hook.
      const messages = this.options.messages();
      const user = messages.at(-2);
      const assistant = messages.at(-1);
      const assistantId = contentId(assistant?.id);
      const userId = contentId(data.session_content_id);
      if (
        userId &&
        user?.sessionCode === session &&
        contentId(user.id) === userId &&
        assistantId &&
        assistant?.sessionCode === session &&
        isAssistant(assistant.role)
      ) {
        this.clear();
        this.latest = { assistantId, business: this.options.business(), requested: false, session };
      }
    } else {
      const context = this.latest;
      const assistantId = contentId(data.id);
      if (
        assistantId &&
        assistantId === context?.assistantId &&
        session === context.session &&
        pathname === `${CONTENT_PATH}${assistantId}/` &&
        isAssistant(data.role) &&
        data.status === 'success'
      ) {
        this.saveRequests.set(request, context);
      }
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

function contentId(value: unknown) {
  return typeof value === 'number' || typeof value === 'string' ? String(value) : undefined;
}

function isAssistant(role: unknown) {
  return role === 'ai' || role === 'assistant';
}
