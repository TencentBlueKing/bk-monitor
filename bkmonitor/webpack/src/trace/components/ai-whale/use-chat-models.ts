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
import { cloneVNode, computed, shallowRef } from 'vue';

import { type IModelOption, type ReasoningEffort, ModuleIcon } from '@blueking/chat-x';

import type { AiWhaleChatHelper } from './chat-client';
import type { createChatEvents } from './chat-events';
import type { ISession } from '@blueking/chat-helper';

interface ModelPreference {
  effort?: null | ReasoningEffort;
  model?: string;
}

// chat-x 对加载失败的图片自动回退到 ModuleIcon，字段缺失时则会跳过整个图标位。
const DefaultModelIcon = () => cloneVNode(ModuleIcon);

const resolveEffort = (model?: IModelOption, preferred?: null | ReasoningEffort) => {
  const reasoning = model?.property.reasoning;
  const options = reasoning?.supported_efforts?.filter(item => !(reasoning.mandatory && item.key === 'none'));
  if (!options?.length) return null;
  return (
    options.find(item => item.key === preferred)?.key ??
    options.find(item => item.key === reasoning.default_effort)?.key ??
    options[0].key
  );
};

/** chat-x 用名称展示，持久化、回放和每轮请求始终按 llm_code 区分模型。 */
export const useChatModels = (
  { agent, http, session }: AiWhaleChatHelper,
  events: ReturnType<typeof createChatEvents>,
  options: {
    canSelect: () => boolean;
    defaultModel: () => string | undefined;
    enabled: () => boolean;
    isActive: () => boolean;
  }
) => {
  const preference = shallowRef<ModelPreference>({});
  const models = computed<IModelOption[]>(() => {
    if (!options.enabled()) return [];
    const available = agent.models.value.filter(item => item.llm_code && item.llm_name);
    // 控件按展示名定位当前行。同名模型附带编码，避免切换后滑块仍指向第一项。
    const counts = new Map<string, number>();
    for (const item of available) counts.set(item.llm_name, (counts.get(item.llm_name) || 0) + 1);
    return available.map(item => ({
      ...item,
      icon: item.icon || DefaultModelIcon,
      llm_name: counts.get(item.llm_name) > 1 ? `${item.llm_name} (${item.llm_code})` : item.llm_name,
    }));
  });
  const byCode = (code?: string) => models.value.find(item => !item.disabled && item.llm_code === code);
  const selected = computed(
    () =>
      byCode(preference.value.model) ??
      byCode(options.defaultModel()) ??
      models.value.find(item => !item.disabled && item.property.default) ??
      models.value.find(item => !item.disabled)
  );
  const selectedModel = computed(() => selected.value?.llm_name);
  const reasoningEffort = computed(() =>
    resolveEffort(
      selected.value,
      selected.value?.llm_code === preference.value.model ? preference.value.effort : undefined
    )
  );
  const current = () => ({
    model: selected.value?.llm_code,
    reasoningEffort: selected.value ? reasoningEffort.value : undefined,
  });
  const load = async () => {
    if (!options.enabled()) return;
    try {
      await agent.getLlms(undefined, { skipGlobalErrorHandler: true });
    } catch (error) {
      // 模型目录加载失败仍允许使用服务端会话偏好，不能在请求里显式发送 null 清空默认档。
      events.report(error, 'loadModels', 'http', false);
    }
  };

  // 切模型会清空原档位。按交互顺序写入，只有最后一个选择的回执可以改变当前显示。
  let writes = Promise.resolve();
  let draft: ModelPreference | undefined;
  let binding: { code: string; model?: string };
  const persist = (next: ModelPreference, changeModel: boolean) => {
    preference.value = next;
    const target = session.current.value;
    if (!target) {
      draft = next;
      return;
    }
    const { sessionCode, sessionName } = target;
    if (binding?.code !== sessionCode) binding = { code: sessionCode, model: target.model };
    const saved = binding;
    const relevant = () =>
      options.isActive() && session.current.value?.sessionCode === sessionCode && preference.value === next;
    writes = writes
      .then(async () => {
        if (!options.isActive()) return;
        let result: ISession | undefined;
        // 前一个切换请求失败时不能把后续档位写到旧模型。先补齐这次选择所依赖的模型。
        if (changeModel || saved.model !== next.model) {
          result = await http.session.modifySession({ sessionCode, sessionName, model: next.model });
          saved.model = next.model;
        }
        if (next.effort && options.isActive()) {
          result = await http.session.updateReasoningEffort(sessionCode, next.effort);
        }
        if (relevant() && result?.effectiveReasoningEffort) {
          preference.value = { model: next.model, effort: result.effectiveReasoningEffort };
        }
      })
      .catch(error => {
        // 保存偏好失败时保留本轮显式选择，下次进入会话重新以服务端为准。
        if (relevant()) events.report(error, 'updateModel');
        else events.dismiss(error);
      });
    return writes;
  };

  const selectModel = (item: IModelOption) => {
    const model = item.llm_code;
    if (!options.canSelect() || !byCode(model) || selected.value?.llm_code === model) return;
    return persist({ model }, true);
  };
  const selectEffort = (item: IModelOption, effort: ReasoningEffort) => {
    const model = byCode(item.llm_code);
    if (!options.canSelect() || !model || resolveEffort(model, effort) !== effort) return;
    return persist({ model: model.llm_code, effort }, selected.value?.llm_code !== model.llm_code);
  };

  const restore = async (detail: ISession, listed: boolean, stillCurrent: () => boolean) => {
    draft = undefined;
    preference.value = {};
    if (!models.value.length) return;
    // chooseSession(loadMessages:false) 命中列表时没有取详情，列表缺少实际生效的档位。
    await writes;
    if (!stillCurrent()) return;
    const saved = listed ? await http.session.getSession(detail.sessionCode) : detail;
    if (!stillCurrent()) return;
    preference.value = {
      model: saved.model,
      effort: saved.effectiveReasoningEffort ?? saved.reasoningEffort,
    };
    binding = { code: saved.sessionCode, model: selected.value?.llm_code };
  };

  const created = (detail: ISession) => {
    const next = draft;
    draft = undefined;
    binding = { code: detail.sessionCode, model: detail.model };
    // 未建会话时允许先选择，BKOP 的 POST session 不接收模型和档位。
    if (next && byCode(next.model)) return persist(next, true);
    preference.value = { model: detail.model, effort: detail.effectiveReasoningEffort };
    binding.model = selected.value?.llm_code;
  };

  return {
    created,
    current,
    load,
    models,
    reasoningEffort,
    restore,
    selectedModel,
    selectEffort,
    selectModel,
    supportsVision: computed(() => selected.value?.property.support_vision !== false),
  };
};
