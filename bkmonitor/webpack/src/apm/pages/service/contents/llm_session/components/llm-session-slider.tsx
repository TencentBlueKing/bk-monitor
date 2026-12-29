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
import { Component, InjectReactive, Prop, Watch } from 'vue-property-decorator';
import { Component as tsc } from 'vue-tsx-support';

import type { ILlmSessionDetail, LlmStatus } from '../typings';
import type { IDocLinkData } from '@/typings';
import type { LlmSessionHandle } from 'trace/components/llm-session/mount-options';

import './llm-session-slider.scss';
import '@blueking/apm-vue3-for-vue2/index.css';

interface SliderEvents {
  onClose: () => void;
  onTraceIdClick: (traceId: string) => void;
}

@Component
export default class LlmSessionSlider extends tsc<{ detail: ILlmSessionDetail | null }, SliderEvents> {
  @Prop({ type: Object, default: null }) readonly detail: ILlmSessionDetail | null;
  @InjectReactive('docUrlMap') readonly docUrlMap: Record<string, IDocLinkData>;

  private instance: LlmSessionHandle | null = null;
  private generation = 0;
  loading = false;
  failed = false;
  status: '' | LlmStatus = '';

  get skillsDocsUrl() {
    const value = this.docUrlMap?.apm_skills_docs?.value;
    if (typeof value !== 'string' || !value.trim()) return '';
    try {
      const url = new URL(value);
      return url.protocol === 'https:' || url.protocol === 'http:' ? url.href : '';
    } catch {
      return '';
    }
  }

  beforeDestroy() {
    this.dispose();
  }

  dispose() {
    this.generation++;
    this.instance?.unmount();
    this.instance = null;
  }

  @Watch('detail', { immediate: true })
  async mountSession() {
    this.dispose();
    if (!this.detail) return;
    const { appName, bizId, sessionId, status } = this.detail;
    this.status = status;
    this.loading = true;
    this.failed = false;
    const generation = this.generation;
    // 等待侧栏内容插槽挂载。动态入口返回前用户可能已经关闭或改看其他会话。
    await this.$nextTick();
    if (generation !== this.generation) return;
    const hostI18n = window.i18n;
    try {
      const { mountLlmSession } = await import(
        /* webpackChunkName: "ApmLlmSession" */ '@blueking/apm-vue3-for-vue2/llm-session'
      ).finally(() => {
        window.i18n = hostI18n;
      });
      if (generation !== this.generation) return;
      this.instance = mountLlmSession(this.$refs.content as HTMLElement, {
        props: { appName, bizId, sessionId },
        onEvent: (event, value) => {
          if (generation !== this.generation) return;
          if (event === 'viewTrace') this.$emit('traceIdClick', value);
          else if (!status) this.status = value;
        },
      });
    } catch {
      if (generation === this.generation) this.failed = true;
    } finally {
      if (generation === this.generation) this.loading = false;
    }
  }

  render() {
    const id = this.detail?.sessionId;
    const skillsLabel = this.$t('官方 skills');
    return (
      <bk-sideslider
        width='60%'
        extCls='llm-session-slider'
        isShow={!!this.detail}
        zIndex={2400}
        quickClose
        transfer
        {...{ on: { 'update:isShow': (show: boolean) => !show && this.$emit('close') } }}
      >
        <div
          class='llm-session-slider-header'
          slot='header'
        >
          <span class='session-title'>{this.$t('会话详情')}</span>
          <span
            class='session-id'
            title={id}
          >
            {this.$t('会话 ID：{id}', { id })}
          </span>
          {this.status && (
            <span class={['session-status', `is-${this.status}`]}>
              {this.status === 'success' ? this.$t('已完成') : this.$t('失败')}
            </span>
          )}
          {this.skillsDocsUrl && (
            <bk-link
              class='session-skills-link'
              aria-label={skillsLabel}
              href={this.skillsDocsUrl}
              icon='icon-monitor icon-fenxiang'
              iconPlacement='right'
              rel='noopener noreferrer'
              target='_blank'
              theme='primary'
            >
              {skillsLabel}
            </bk-link>
          )}
        </div>
        <div
          class='llm-session-slider-body'
          slot='content'
        >
          {this.loading && (
            <div
              class='session-load-status'
              role='status'
            >
              {this.$t('加载中…')}
            </div>
          )}
          {this.failed && (
            <div
              class='session-load-status'
              role='alert'
            >
              {this.$t('加载失败')}
              <bk-button
                theme='primary'
                text
                onClick={this.mountSession}
              >
                {this.$t('重试')}
              </bk-button>
            </div>
          )}
          <div
            key='renderer'
            ref='content'
            class='llm-session-mount'
          />
        </div>
      </bk-sideslider>
    );
  }
}
