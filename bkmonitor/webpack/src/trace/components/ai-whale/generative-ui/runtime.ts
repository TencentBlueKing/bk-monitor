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
import { type Component, h } from 'vue';

import {
  type AddToChatEvent,
  type DetailEvent,
  type PromptEvent,
  AlertConclusionCard,
  AlertDimensionCard,
  AlertEventCard,
  AlertListCard,
  AlertLogCard,
  AlertTraceCard,
  EventRecordsCard,
  LogRecordsCard,
  MetricSeriesCard,
} from '@blueking/ai-whale-cards';
import { createGenerativeUI, defineUIAdapter } from '@blueking/chat-x/generative-ui/vue';

import { type WhaleCardName, whaleCatalog } from './catalog';

/** 卡片事件由宿主处理：跳转、写入聊天草稿、追问 */
export interface WhaleCardHandlers {
  addToChat: (event: AddToChatEvent) => void;
  detail: (event: DetailEvent) => void;
  prompt: (event: PromptEvent) => void;
}

const CARDS: Record<WhaleCardName, Component> = {
  'whale.AlertConclusionCard': AlertConclusionCard,
  'whale.AlertDimensionCard': AlertDimensionCard,
  'whale.AlertEventCard': AlertEventCard,
  'whale.AlertListCard': AlertListCard,
  'whale.AlertLogCard': AlertLogCard,
  'whale.AlertTraceCard': AlertTraceCard,
  'whale.EventRecordsCard': EventRecordsCard,
  'whale.LogRecordsCard': LogRecordsCard,
  'whale.MetricSeriesCard': MetricSeriesCard,
};

/**
 * 卡片事件带有数据，spec 里的 on 绑定只传事件名，所以由适配层直接转给宿主。
 * 分享、只读或动作执行中 disabled 为 true，此时不响应卡片事件。
 */
const adaptCard = (card: Component, handlers: WhaleCardHandlers) =>
  defineUIAdapter(context =>
    h(card, {
      ...context.props,
      onAddToChat: (event: AddToChatEvent) => {
        if (!context.disabled) handlers.addToChat(event);
      },
      onDetail: (event: DetailEvent) => {
        if (!context.disabled) handlers.detail(event);
      },
      onPrompt: (event: PromptEvent) => {
        if (!context.disabled) handlers.prompt(event);
      },
    })
  );

export const createWhaleGenerativeUI = (handlers: WhaleCardHandlers) =>
  createGenerativeUI({
    catalog: whaleCatalog,
    components: Object.fromEntries(Object.entries(CARDS).map(([name, card]) => [name, adaptCard(card, handlers)])),
  });
