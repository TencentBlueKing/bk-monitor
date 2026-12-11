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
import { Component, Ref, Watch } from 'vue-property-decorator';
import { Component as tsc } from 'vue-tsx-support';

import AIBlueking from '@blueking/ai-blueking/vue2';
import { getUrlHashValue } from 'monitor-common/utils/url';
import { getCookie, random } from 'monitor-common/utils/utils';

import aiWhaleStore from '../../store/modules/ai-whale';
import WhalePromptSuggestions from './prompt-suggestions';
import { type AIBluekingShortcut, AI_BLUEKING_SHORTCUTS, AI_BLUEKING_SHORTCUTS_ID } from './types';
import { isPromQL } from '@/utils/promql-detector';

import './prompt-suggestions.scss';
import '@blueking/ai-blueking/dist/vue2/style.css';

@Component
export default class AiBluekingWrapper extends tsc<object> {
  @Ref('aiBlueking') aiBluekingRef: typeof AIBlueking;
  // 是否处于临时会话
  isInTemporarySession = false;
  private promptSuggestions: null | WhalePromptSuggestions = null;

  get apiUrl() {
    return '/ai_whale/chat';
  }
  get showDialog() {
    return aiWhaleStore.showAIBlueking;
  }
  get message() {
    return aiWhaleStore.message;
  }
  get customFallbackShortcut() {
    return aiWhaleStore.customFallbackShortcut;
  }
  get shortcuts() {
    return [...AI_BLUEKING_SHORTCUTS];
  }
  get businessId() {
    return String(window.bk_biz_id || window.cc_biz_id || '');
  }
  get csrfHeaders(): Record<string, string> {
    const token = window.csrf_token || getCookie(window.csrf_cookie_name);
    return token ? { 'X-CSRFToken': token } : {};
  }
  mounted() {
    this.promptSuggestions = new WhalePromptSuggestions({
      active: () => this.showDialog && !this.aiBluekingRef?.currentSessionLoading()?.value,
      business: () => this.businessId,
      headers: () => ({ ...this.csrfHeaders, 'Monitor-Route-Name': this.$route.name || '' }),
      label: () => String(this.$t('你可能想问')),
      messages: () => this.aiBluekingRef?.sessionContents ?? [],
    });
    document.addEventListener('click', this.handleCardFollowup, true);
  }
  beforeDestroy() {
    this.promptSuggestions?.destroy();
    document.removeEventListener('click', this.handleCardFollowup, true);
  }
  handleCardFollowup = (event: Event) => {
    if (!(event.target instanceof Element)) return;
    const link = event.target.closest<HTMLAnchorElement>('a[href^="#whale-followup="]');
    if (!link?.closest('.monitor-whale-followup-host')) return;
    const match = /^#whale-followup=([a-f0-9]{32}\.[0-9]{1,2})$/.exec(link.hash);
    if (!match) return;
    event.preventDefault();
    event.stopPropagation();
    if (this.aiBluekingRef.currentSessionLoading()?.value) return;
    this.aiBluekingRef.handleSendMessage(
      `${link.textContent?.trim() || this.$t('追问')}\n\n[卡片上下文](#whale-context=${match[1]})`
    );
  };
  @Watch('showDialog')
  handleShowDialogChange(newVal: boolean) {
    if (newVal) {
      this.aiBluekingRef.handleShow();
      return;
    }
    this.aiBluekingRef.handleClose();
  }
  @Watch('message')
  handleMessageChange(newVal: string) {
    if (!newVal) {
      return;
    }
    this.aiBluekingRef.handleStop();
    this.aiBluekingRef.handleSendMessage(newVal);
  }
  @Watch('customFallbackShortcut')
  async handleCustomFallbackShortcutChange(shortcut: AIBluekingShortcut) {
    if (shortcut?.id) {
      const newSession = (
        [
          AI_BLUEKING_SHORTCUTS_ID.TRACING_ANALYSIS,
          AI_BLUEKING_SHORTCUTS_ID.PROFILING_ANALYSIS,
          AI_BLUEKING_SHORTCUTS_ID.GENERATE_DASHBOARD,
        ] as string[]
      ).includes(shortcut.id);
      await this.aiBluekingRef.handleShow(undefined, {
        isTemporary: newSession,
      });
      this.isInTemporarySession = newSession;
      this.aiBluekingRef.handleShortcutClick?.({ shortcut, source: 'popup' }, newSession);
    }
  }
  handleShortcutFilter(shortcut: AIBluekingShortcut, selectedText: string) {
    // trace 分析判断
    if (shortcut.id === AI_BLUEKING_SHORTCUTS_ID.TRACING_ANALYSIS) {
      return !!selectedText?.match(/^[0-9a-f]{32}$/);
    }
    if (
      ([AI_BLUEKING_SHORTCUTS_ID.PROFILING_ANALYSIS, AI_BLUEKING_SHORTCUTS_ID.GENERATE_DASHBOARD] as string[]).includes(
        shortcut.id
      )
    ) {
      return false;
    }
    if (shortcut.id === AI_BLUEKING_SHORTCUTS_ID.PROMQL_HELPER && selectedText?.length) {
      if (!isPromQL(selectedText)) {
        return false;
      }
    }
    return true;
  }
  handleShortcutClick(data: { shortcut: AIBluekingShortcut }) {
    // trace 分析点击后自动带入 url 上的 app_name 和 bizId
    if (data.shortcut.id === AI_BLUEKING_SHORTCUTS_ID.TRACING_ANALYSIS) {
      for (const component of data.shortcut.components) {
        if (component.key === 'app_name' && !component.default) {
          component.default = getUrlHashValue('app_name');
        } else if (component.key === 'bk_biz_id' && !component.default) {
          component.default = window.bk_biz_id || window.cc_biz_id;
        }
      }
    }
  }
  render() {
    return (
      <div class='ai-blueking-wrapper'>
        <AIBlueking
          ref='aiBlueking'
          extCls='monitor-whale-followup-host'
          requestOptions={{
            beforeRequest: data => {
              this.promptSuggestions?.beforeRequest(data);
              const url = new URL(data.url, window.location.origin);
              const bizId = this.businessId;
              if (/^-?[0-9]+$/.test(bizId) && url.origin === window.location.origin) {
                url.searchParams.set('bk_biz_id', bizId);
              }
              return {
                ...data,
                url: url.toString(),
                headers: {
                  ...(data?.headers || {}),
                  ...this.csrfHeaders,
                  Traceparent: `00-${random(32, 'abcdef0123456789')}-${random(16, 'abcdef0123456789')}-01`,
                  'Monitor-Route-Name': this.$route.name,
                },
              };
            },
            afterRequest: (data, response) => this.promptSuggestions?.afterRequest(data, response),
          }}
          enablePopup={true}
          hideDefaultTrigger={true}
          hideNimbus={true}
          loadRecentSessionOnMount={true}
          prompts={[]}
          shortcutFilter={this.handleShortcutFilter}
          shortcuts={this.shortcuts}
          url={this.apiUrl}
          on-shortcut-click={this.handleShortcutClick}
          onClose={() => {
            this.promptSuggestions?.clear();
            aiWhaleStore.setShowAIBlueking(false);
          }}
          onShow={() => {
            aiWhaleStore.setShowAIBlueking(true);
          }}
        />
      </div>
    );
  }
}
