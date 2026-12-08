/**
 * `@blueking/apm-vue3-for-vue2/ai-whale` 的入口：给 Vue2 主站挂载全局唯一的 AI 小鲸。
 * 单独成入口，避免打开小鲸时连带加载告警中心、Trace 检索等整页模块。
 */
import { applyRuntimeClassPrefix, RUNTIME_CLASS_PREFIX } from './common/class-prefix';
import { mountAiWhale as mount } from './components/ai-whale/mount-ai-whale';

import type { AiWhaleMountOptions } from 'monitor-pc/components/ai-whale/types';

import 'monitor-static/icons/monitor-icons.css';
import 'monitor-static/styles/skeleton.scss';

applyRuntimeClassPrefix();

export const mountAiWhale = (el: HTMLElement, options: AiWhaleMountOptions) =>
  mount(el, { ...options, prefix: RUNTIME_CLASS_PREFIX });
