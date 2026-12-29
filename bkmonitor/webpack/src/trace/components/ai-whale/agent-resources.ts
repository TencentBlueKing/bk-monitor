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
import type { IInputMenuItem } from '@blueking/chat-x';

export interface AgentResources {
  allowed_access?: boolean;
  capabilities?: string[] | { msg_delete?: boolean; msg_edit?: boolean; msg_rebuild?: boolean };
  knowledgebase_settings?: { knowledgebases?: (number | Resource | string)[] };
  mcp_server_config?: { mcpServers?: Record<string, unknown> };
  prompt_setting?: { llm_code?: string; support_upload?: boolean | { vision?: boolean } };
  related_skills?: Resource[];
  related_tools?: (Resource | string)[];
  resources?: (Resource & { type: ResourceType })[];
}

interface Resource {
  code?: string;
  description?: string;
  icon?: string;
  id?: number | string;
  name?: string;
  skill_code?: string;
  skill_name?: string;
}

type ResourceType = 'doc' | 'knowledgebase' | 'mcp' | 'skill' | 'tool';

/** 只投影菜单和请求需要的标识，不能把 MCP 连接配置或技能正文带入输入框和历史。 */
export const readAgentResources = (data: AgentResources) => {
  const items = new Map<string, IInputMenuItem>();
  const add = (type: ResourceType, entry: number | Resource | string) => {
    if (entry == null) return;
    const item = typeof entry === 'object' ? entry : { id: entry };
    // docSchema 以技能/工具编码、MCP 服务名、知识库或文档 ID 做权限交集。
    const key =
      type === 'knowledgebase' || type === 'doc' ? (item.id ?? item.code) : (item.skill_code ?? item.code ?? item.id);
    const id = String(key ?? '').trim();
    if (!id || items.has(`${type}:${id}`)) return;
    items.set(`${type}:${id}`, {
      type,
      id,
      name: item.skill_name || item.name || id,
      description: item.description,
      icon: item.icon,
    });
  };
  for (const item of data.related_skills || []) {
    if (item.skill_code) add('skill', item);
  }
  for (const item of data.resources || []) {
    if (['tool', 'mcp', 'knowledgebase', 'doc'].includes(item.type)) add(item.type, item);
  }
  for (const tool of data.related_tools || []) add('tool', tool);
  for (const code of Object.keys(data.mcp_server_config?.mcpServers || {})) add('mcp', code);
  for (const library of data.knowledgebase_settings?.knowledgebases || []) add('knowledgebase', library);

  const { capabilities, prompt_setting: prompt } = data;
  const extensions = Array.isArray(capabilities) ? capabilities : [];
  const permissions = Array.isArray(capabilities) ? undefined : capabilities;
  const upload = prompt?.support_upload;
  return {
    msg_delete: permissions?.msg_delete,
    msg_edit: permissions?.msg_edit,
    msg_rebuild: permissions?.msg_rebuild,
    sessionFork: extensions.includes('session_fork'),
    sessionSteer: extensions.includes('session_steer'),
    fileUpload: upload === true || (typeof upload === 'object' && upload?.vision === true),
    defaultModel: prompt?.llm_code,
    menuSources: [...items.values()],
  };
};

export type AgentMessageCapabilities = ReturnType<typeof readAgentResources>;
