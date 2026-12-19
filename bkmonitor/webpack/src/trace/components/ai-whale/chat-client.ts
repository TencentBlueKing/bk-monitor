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
  type IRequestConfig,
  type IResponse,
  AGUIProtocol,
  resolveRequestValue,
  useChatHelper,
} from '@blueking/chat-helper';
import { getCookie, random } from 'monitor-common/utils/utils';

export type AiWhaleChatHelper = ReturnType<typeof useChatHelper>;

export interface AiWhaleRequestContext {
  pendingMessageIds?: Map<string, string>;
  /** 当前请求归属的业务 ID */
  getBizId: () => null | number;
  /** 当前页面路由名，后端用它区分提问来源 */
  getRouteName?: () => string;
  isActive?: () => boolean;
  onStreamEnd?: () => void;
  onSuggestions?: (report: ReportSuggestions) => void;
}

export interface ReportSuggestions {
  messageId: string;
  questions: string[];
  threadId: string;
}

type Payload = Record<string, any>;

type RuntimeWindow = Window & {
  __BK_WEWEB_DATA__?: { host?: string; token?: string };
  csrf_token?: string;
  token?: string;
};

const AGENT_INFO_URL = 'agent/info/';
const CHAT_COMPLETION_URL = 'chat_completion/';
const SESSION_CONTENT_URL = 'session_content/';
const SESSION_URL = 'session/';
const SESSION_DETAIL_PATTERN = /^session\/([^/]+)\/(?:ai_rename\/)?$/;
const HEX = 'abcdef0123456789';

const isRecord = (value: unknown): value is Payload =>
  Boolean(value) && typeof value === 'object' && !Array.isArray(value);

/** 监控的非 CMDB 空间使用负数 ID；0、-1 不代表可用于小鲸的具体业务。 */
export const normalizeBizId = (value: unknown): null | number => {
  if (typeof value !== 'number' && !(typeof value === 'string' && /^-?[0-9]+$/.test(value.trim()))) return null;
  const id = Number(value);
  return Number.isSafeInteger(id) && id !== 0 && id !== -1 ? id : null;
};

// 历史列表按用户返回。新会话在编号中保留所属业务，供重新打开时识别。
export const createSessionCode = (bizId: number) => `monitor-${bizId}-${random(32, HEX)}`;
export const getSessionBizId = (code: string) => normalizeBizId(/^monitor-(-?\d+)-[a-f0-9]{32}$/.exec(code)?.[1]);

export const getAiWhaleUrlPrefix = () => {
  const runtime = window as RuntimeWindow;
  const host =
    process.env.NODE_ENV === 'development' ? '' : String(runtime.__BK_WEWEB_DATA__?.host || '').replace(/\/$/, '');
  const base = process.env.NODE_ENV === 'production' ? runtime.site_url || '/' : '/';
  return `${`${host}${base}`.replace(/\/*$/, '/')}ai_whale/chat/`;
};

/**
 * 会话状态为 running 时 chat-helper 会用 stream_mode=attach 续传，当前后端没有续传能力，
 * 带上去会重新生成一遍回答，因此不让会话状态进入前端。
 */
const omitSessionStatus = (session: unknown) => {
  if (!isRecord(session)) return session;
  const { status: _status, ...rest } = session;
  return rest;
};

const normalizeResponseData = (body: Payload, config: IRequestConfig) => {
  const method = (config.method || 'GET').toUpperCase();
  const { url = '', data: requestData, params } = config;
  const { data } = body;
  if (url.startsWith(SESSION_URL)) {
    if (method === 'GET' && url === SESSION_URL && Array.isArray(data)) {
      const count = body._meta?.count ?? data.length;
      const pageSize = Number(params?.page_size);
      // 部分服务端只返回总数，页码和每页条数由本次列表请求提供。
      const numPages = pageSize > 0 ? Math.max(1, Math.ceil(count / pageSize)) : 1;
      return {
        count,
        num_pages: body._meta?.num_pages ?? numPages,
        page: body._meta?.page ?? Number(params?.page ?? 1),
        results: data.map(omitSessionStatus),
      };
    }
    // 改名接口只返回回执，补回会话编号和请求字段，避免 chat-helper 用空值覆盖本地会话
    const sessionCode = method === 'GET' ? undefined : url.match(SESSION_DETAIL_PATTERN)?.[1];
    if (sessionCode) {
      return {
        ...(isRecord(requestData) ? requestData : {}),
        ...(isRecord(data) ? (omitSessionStatus(data) as Payload) : {}),
        session_code: sessionCode,
      };
    }
    return omitSessionStatus(data);
  }
  // 该接口只返回写入回执，消息正文以请求体为准
  if (method === 'POST' && url === SESSION_CONTENT_URL && isRecord(requestData)) {
    return { ...requestData, ...(isRecord(data) ? data : {}) };
  }
  // 指令缺少 components 时 chat-helper 的字段转换会抛错
  if (url === AGENT_INFO_URL && isRecord(data?.conversation_settings)) {
    const commands = data.conversation_settings.commands || [];
    return {
      ...data,
      conversation_settings: {
        ...data.conversation_settings,
        commands: commands.map((command: Payload) => ({ ...command, components: command.components || [] })),
      },
    };
  }
  return data;
};

export const createAiWhaleChatHelper = (context: AiWhaleRequestContext): AiWhaleChatHelper => {
  /** 各会话本轮已保存的用户消息 ID，发起对话时带给后端 */
  const pendingMessageIds = context.pendingMessageIds ?? new Map<string, string>();

  const handleRequest = (config: IRequestConfig): IRequestConfig => {
    const bizId = normalizeBizId(context.getBizId());
    if (bizId === null || context.isActive?.() === false) throw new Error('Invalid AI chat request context');
    const url = config.url || '';
    const method = (config.method || 'GET').toUpperCase();
    const runtime = window as RuntimeWindow;
    const headers: Record<string, string> = {
      ...(resolveRequestValue(config.headers) as Record<string, string>),
      'Source-App': runtime.source_app || '',
      'X-CSRFToken': runtime.csrf_token || getCookie(runtime.csrf_cookie_name) || '',
      'X-Requested-With': 'XMLHttpRequest',
      traceparent: `00-${random(32, HEX)}-${random(16, HEX)}-01`,
    };
    const routeName = context.getRouteName?.();
    if (routeName) headers['Monitor-Route-Name'] = routeName;
    const token = runtime.__BK_WEWEB_DATA__?.token || runtime.token;
    if (token) headers.Authorization = `Bearer ${token}`;

    let data = config.data as Payload | undefined;
    if (method === 'POST' && url === SESSION_CONTENT_URL && data?.role === 'user' && !data.message_id) {
      data = { ...data, message_id: `monitor-${random(32, HEX)}` };
      pendingMessageIds.set(data.session_code, data.message_id);
    }
    if (url === CHAT_COMPLETION_URL && data) {
      // 只发 text/event-stream 时后端协商失败返回 406
      headers.Accept = 'text/event-stream, application/json';
      const messageId = pendingMessageIds.get(data.session_code);
      if (messageId) {
        data = { ...data, messageId };
        pendingMessageIds.delete(data.session_code);
      }
    }
    return { ...config, data, headers, params: { ...config.params, bk_biz_id: bizId } };
  };

  const handleResponse = (response: IResponse): IResponse => {
    const body = response.data;
    if (!isRecord(body)) return response;
    const data = normalizeResponseData(body, response.config);
    return data === body.data ? response : { ...response, data: { ...body, data } };
  };

  // 只接受宿主事件，不能从模型正文解析追问。中断或断线重连时丢弃未确认的建议。
  let pending: ReportSuggestions | undefined;
  const protocol = new AGUIProtocol({
    onDone: context.onStreamEnd,
    onError: context.onStreamEnd,
    onStart: () => {
      pending = undefined;
    },
    onMessage: event => {
      if (event.type === 'CUSTOM' && String(event.name) === 'monitor.report_suggestions') {
        const value: unknown = event.value;
        if (
          isRecord(value) &&
          typeof value.threadId === 'string' &&
          typeof value.messageId === 'string' &&
          Array.isArray(value.questions)
        ) {
          pending = { threadId: value.threadId, messageId: value.messageId, questions: value.questions };
        }
      } else if (event.type === 'RUN_FINISHED') {
        if (event.threadId === pending?.threadId && event.outcome?.type === 'success') {
          context.onSuggestions?.(pending);
        }
        pending = undefined;
      } else if (event.type === 'RUN_STARTED' || event.type === 'RUN_ERROR') {
        pending = undefined;
      }
    },
  });
  return useChatHelper({
    protocol,
    requestData: { urlPrefix: getAiWhaleUrlPrefix() },
    interceptors: { request: handleRequest, response: handleResponse },
  });
};
