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

import { Action, getModule, Module, Mutation, VuexModule } from 'vuex-module-decorators';

import { getAiWhaleAccessContext, resolveAiWhaleAccess } from 'monitor-common/utils/ai-whale-access';

import store from '../store';

let accessVersion = 0;

// 定义模块
@Module({ name: 'aiWhale', dynamic: true, namespaced: true, store })
class AiWhaleStore extends VuexModule {
  allowedContext: null | string = null;
  showAIBlueking = false;

  get enableAiAssistant() {
    return this.allowedContext !== null && this.allowedContext === getAiWhaleAccessContext(store.getters.bizId)?.key;
  }

  @Mutation
  setAllowedContext(key: null | string) {
    this.allowedContext = key;
  }

  @Action
  async setEnableAiAssistantAction() {
    const version = ++accessVersion;
    const context = getAiWhaleAccessContext(this.context.rootGetters.bizId);
    this.context.commit('setAllowedContext', null);
    if (!context) return;
    const allowed = await resolveAiWhaleAccess(context);
    if (version === accessVersion && allowed && getAiWhaleAccessContext(this.context.rootGetters.bizId)?.key === context.key) {
      this.context.commit('setAllowedContext', context.key);
    }
  }

  @Mutation
  setShowAIBlueking(value: boolean) {
    this.showAIBlueking = value;
  }
}

export default getModule(AiWhaleStore);
