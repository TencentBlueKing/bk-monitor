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
import { defineUICatalog } from '@blueking/chat-x/generative-ui/catalog';
import { z } from 'zod';

/**
 * 小鲸消息里可用的业务卡片，组件来自 @blueking/ai-whale-cards。
 * Agent 在回复正文的 generative_ui 代码块中按这里的名称和 props 输出 spec，渲染前按此校验。
 * 只放纯声明，Node 端导出 Agent 契约时也能直接引用。
 */

/** 任意 JSON 值，由组件原样带回事件 */
const serializable = z.unknown();

const interaction = z.discriminatedUnion('type', [
  z.object({ payload: serializable.optional(), target: z.string(), type: z.literal('link') }),
  z.object({ detailRef: serializable, payload: serializable.optional(), type: z.literal('drawer') }),
  z.object({ message: z.string(), payload: serializable.optional(), type: z.literal('error') }),
  z.object({ payload: serializable.optional(), type: z.literal('none') }),
]);

const chatReference = z.object({
  detailRef: serializable.optional(),
  displayText: z.string(),
  fieldKey: z.string().optional(),
  itemId: z.string().optional(),
  panel: z.string().optional(),
});

const addToChatPrompt = z.object({ text: z.string() });

const promptAction = z.object({
  label: z.string().optional(),
  reference: chatReference.optional(),
  text: z.string(),
});

/** 单个值上的跳转、添加到聊天能力 */
const valueActions = {
  addToChat: z.boolean().optional(),
  addToChatPrompt: addToChatPrompt.optional(),
  interaction: interaction.optional(),
  reference: chatReference.optional(),
};

/** 条目级能力，比单个值多一个追问 */
const actionFields = {
  ...valueActions,
  promptAction: promptAction.optional(),
};

const contentValue = z.union([
  z.string(),
  z.object({
    ...actionFields,
    content: z.string(),
    format: z.enum(['json', 'markdown', 'text']).optional(),
  }),
]);

/** 按字段单独配置跳转，写了之后只有列出的字段可跳 */
const fieldInteractions = <const K extends string>(keys: readonly K[]) =>
  z.object(
    Object.fromEntries(keys.map(key => [key, interaction.optional()])) as Record<K, z.ZodOptional<typeof interaction>>
  );

/** [值, 时间戳] */
const datapoints = z.array(z.tuple([z.number(), z.number()]));

const alertConclusionData = z.object({
  fields: z.array(
    z.object({
      alertCount: z
        .object({
          count: z.number().nullable().optional(),
          interaction: interaction.optional(),
          style: z.enum(['andMore', 'contains']),
        })
        .optional(),
      label: z.string(),
      panel: z.string().optional(),
      value: contentValue,
    })
  ),
  treatmentPlans: z
    .object({
      items: z.array(
        z.object({
          content: contentValue,
          id: z.string(),
          status: z.enum(['failed', 'success']),
          time: z.string().optional(),
        })
      ),
      label: z.string().optional(),
    })
    .optional(),
  variant: z.enum(['linked', 'unlinked']),
});

const dimensionValue = z.union([z.string(), z.number(), z.array(z.union([z.string(), z.number()]))]);

const alertDimensionData = z.object({
  defaultExpanded: z.boolean().optional(),
  items: z.array(
    z.object({
      ...actionFields,
      alertCount: z.number().optional(),
      dimensions: z.record(z.string(), dimensionValue),
      fieldInteractions: z.record(z.string(), interaction).optional(),
      id: z.string(),
      score: z.number().optional(),
      title: z.string().optional(),
    })
  ),
  summary: contentValue.optional(),
});

const alertTraceData = z.object({
  defaultExpanded: z.boolean().optional(),
  items: z.array(
    z.object({
      ...actionFields,
      appName: z.string().optional(),
      error: z.string().optional(),
      fieldInteractions: fieldInteractions([
        'appName',
        'error',
        'kind',
        'pattern',
        'serviceName',
        'spanId',
        'traceId',
      ]).optional(),
      id: z.string(),
      kind: z.string().optional(),
      logCount: z.number().optional(),
      pattern: z.string().optional(),
      serviceName: z.string().optional(),
      spanId: z.string().optional(),
      spanName: z.string().optional(),
      title: z.string().optional(),
      traceId: z.string().optional(),
    })
  ),
  summary: contentValue.optional(),
});

const alertLogData = z.object({
  defaultExpanded: z.boolean().optional(),
  items: z.array(
    z.object({
      ...actionFields,
      fieldInteractions: fieldInteractions(['pattern', 'sample']).optional(),
      id: z.string(),
      logCount: z.number().optional(),
      pattern: z.string().optional(),
      sample: z.string().optional(),
      source: z.string().optional(),
      title: z.string().optional(),
    })
  ),
  summary: contentValue.optional(),
});

const alertEventData = z.object({
  defaultExpanded: z.boolean().optional(),
  groups: z.array(
    z.object({
      id: z.string(),
      items: z
        .array(
          z.object({
            ...actionFields,
            eventName: z.string().optional(),
            fieldInteractions: fieldInteractions(['eventName', 'reason', 'time']).optional(),
            id: z.string(),
            reason: z.string().optional(),
            time: z.string().optional(),
            title: z.string().optional(),
          })
        )
        .min(1),
      promptAction: promptAction.optional(),
      source: z.string().optional(),
      title: z.string(),
      top: z.number().optional(),
      total: z.number().optional(),
    })
  ),
  summary: contentValue.optional(),
});

/** 工具结果卡片共有的来源信息，组件不据此发事件 */
const resultSource = {
  referenceIds: z.array(z.string()).optional(),
  requestMessageId: z.string().optional(),
};

const keyValueField = z.object({ ...valueActions, key: z.string(), value: z.string() });

const metricSeriesData = z.object({
  ...resultSource,
  result: z.object({
    dimensions: z.array(z.object({ ...valueActions, alias: z.string(), key: z.string(), value: z.string() })),
    series: z.array(z.object({ alias: z.string(), color: z.string().optional(), datapoints, key: z.string() })),
    title: z.string(),
  }),
});

const alertListData = z.object({
  ...resultSource,
  result: z.object({
    alerts: z.array(
      z.object({
        beginTime: z.number(),
        fields: z.array(keyValueField),
        id: z.string(),
        notifyText: z.string().optional(),
        severity: z.enum(['fatal', 'remind', 'warning']),
        status: z.enum(['abnormal', 'closed', 'recovered']),
        title: z.string(),
      })
    ),
  }),
});

const logToken = z.object({ highlight: z.enum(['value', 'wildcard']).optional(), text: z.string() });
const logLine = z.union([z.object({ ...valueActions, tokens: z.array(logToken) }), z.array(logToken)]);

const logRecordsData = z.object({
  ...resultSource,
  result: z.object({
    matchCount: z.number(),
    pattern: logLine,
    samples: z.array(logLine),
    series: z.array(z.object({ color: z.string().optional(), datapoints, key: z.string() })),
  }),
});

const eventRecordsData = z.object({
  ...resultSource,
  result: z.object({
    items: z.array(
      z.object({
        eventName: z.string(),
        fields: z.array(keyValueField),
        id: z.string(),
        source: z.object({ alias: z.string(), type: z.string() }),
        time: z.number(),
      })
    ),
    total: z.number(),
  }),
});

/** 卡片 props：blockId 原样放进卡片事件，data 为卡片数据 */
const cardProps = <T extends z.ZodType>(data: T) => z.object({ blockId: z.string().optional(), data });

export const whaleCatalog = defineUICatalog({
  id: 'monitor-whale',
  version: '1',
  components: {
    'whale.AlertConclusionCard': {
      description: '告警结论：是否纳入故障、告警原因、关联告警或故障、处理建议和处理套餐',
      props: cardProps(alertConclusionData),
    },
    'whale.AlertDimensionCard': {
      description: '异常维度：最异常的维度组合、异常分和关联告警数',
      props: cardProps(alertDimensionData),
    },
    'whale.AlertTraceCard': {
      description: 'Trace 分析：Span、Trace、应用、服务、调用类型、异常信息和 Pattern',
      props: cardProps(alertTraceData),
    },
    'whale.AlertLogCard': {
      description: '日志聚类：Pattern、示例日志和日志条数',
      props: cardProps(alertLogData),
    },
    'whale.AlertEventCard': {
      description: '事件分析：按组展示发生时间、事件名和事件内容',
      props: cardProps(alertEventData),
    },
    'whale.MetricSeriesCard': {
      description: '指标趋势：折线图和可点击的维度标签，datapoints 为 [值, 时间戳]',
      props: cardProps(metricSeriesData),
    },
    'whale.AlertListCard': {
      description: '告警列表：等级、状态、开始时间和字段',
      props: cardProps(alertListData),
    },
    'whale.LogRecordsCard': {
      description: '日志明细：Pattern、高亮示例日志和匹配量折线',
      props: cardProps(logRecordsData),
    },
    'whale.EventRecordsCard': {
      description: '事件明细：事件名、时间、来源和字段，按 5 条分页',
      props: cardProps(eventRecordsData),
    },
  },
});

export type WhaleCardName = keyof typeof whaleCatalog.components;
