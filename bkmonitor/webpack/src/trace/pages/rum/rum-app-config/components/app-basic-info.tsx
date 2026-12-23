/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台社区版 (BlueKing PaaS Community Edition) available.
 *
 * Copyright (C) 2017-2025 Tencent.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台社区版 (BlueKing PaaS Community Edition) is licensed under the MIT License.
 *
 * License for 蓝鲸智云PaaS平台社区版 (BlueKing PaaS Community Edition):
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
import { type PropType, computed, defineComponent, onScopeDispose, shallowRef, useTemplateRef } from 'vue';

import { Button, Message, Popover } from 'bkui-vue';
import { Ellipsis, Eye, Help, Unvisible } from 'bkui-vue/lib/icon';
import { useI18n } from 'vue-i18n';

import { copyAccessText } from '../../components/sdk-report/copy';
import { operateApplication, queryAppToken } from '../services/app-config';
import AppInfoField from './app-info-field';
import Copy from '@/static/img/rum/copy.svg';
import Masked from '@/static/img/rum/masked.svg';

import type { AppBasicInfoChange, ApplicationOperationType, IRumAppConfig } from '../../typings/rum-app-config';

import './app-basic-info.scss';

const infoFields = ['app_alias', 'description', 'owners'] as const;

export default defineComponent({
  name: 'AppBasicInfo',
  props: {
    data: {
      type: Object as PropType<IRumAppConfig>,
      default: () => ({}),
    },
    loading: Boolean,
  },
  emits: {
    applicationOperation: (_type: ApplicationOperationType) => true,
    applicationInfoChange: (_params: AppBasicInfoChange) => true,
    showSdkGuide: () => true,
  },
  setup(props, { emit }) {
    const { t } = useI18n();
    const canManage = computed(() => props.data.permission?.manage_rum_application_v2 !== false);
    const token = shallowRef('');
    const tokenLoading = shallowRef(false);
    const controller = new AbortController();

    // 复制隐藏的 Token 不触发明文展示。切换应用后忽略旧请求，避免复制到其他应用的凭证。
    async function handleToken(action: 'copy' | 'view') {
      if (tokenLoading.value || !canManage.value) return;
      if (token.value) {
        if (action === 'copy') copyAccessText(token.value);
        else token.value = '';
        return;
      }
      tokenLoading.value = true;
      try {
        const { app_name, bk_biz_id } = props.data;
        const value = await queryAppToken({ app_name, bk_biz_id }, { signal: controller.signal, needMessage: false });
        if (controller.signal.aborted || !canManage.value) return;
        if (action === 'copy') copyAccessText(value);
        else if (value) token.value = value;
        else Message({ theme: 'error', message: t('获取 Token 失败') });
      } finally {
        tokenLoading.value = false;
      }
    }

    const menuTrigger = useTemplateRef<HTMLButtonElement>('menuTrigger');
    /** 更多菜单是否显示 */
    const appOperationMenuShow = shallowRef(false);
    /** 操作确认弹窗加载状态 */
    const popoverLoading = shallowRef(false);
    /** 当前操作类型 */
    const operationType = shallowRef<ApplicationOperationType>('stop');
    /** 操作确认弹窗是否显示 */
    const appConfirmPopoverShow = shallowRef(false);
    /** 各操作类型对应的文案映射 */
    const operationMap = {
      delete: {
        title: t('确认删除该应用？'),
        confirmText: t('删除'),
        tips: t('删除后无法恢复，请谨慎操作！'),
      },
      start: {
        title: t('确认启用该应用？'),
        confirmText: t('启用'),
        tips: t('启用后数据将重新上报至该应用，若无数据，请检查上报配置'),
      },
      stop: {
        title: t('确认停用该应用？'),
        confirmText: t('停用'),
        tips: t('停用后将不会有数据上报，请谨慎操作'),
      },
    };
    /** 根据当前操作类型获取对应的文案配置 */
    const appOperationMapText = computed(() => {
      return operationMap[operationType.value];
    });

    function closeMenu() {
      appOperationMenuShow.value = false;
      appConfirmPopoverShow.value = false;
    }

    // 让点击事件继续传给字段编辑气泡，打开「更多」时能正常收起未保存的草稿。
    function handleMenuOutside({ event }: { event: MouseEvent }) {
      if (!appOperationMenuShow.value || popoverLoading.value) return;
      const path = event.composedPath();
      if (path.includes(menuTrigger.value) || path.some(el => (el as Element).classList?.contains('rum-app-operation-popover'))) return;
      closeMenu();
    }

    /** 选中操作项，设置操作类型并显示确认弹窗 */
    const handleOperationApp = (type: ApplicationOperationType) => {
      if (popoverLoading.value) return;
      operationType.value = type;
      appConfirmPopoverShow.value = true;
    };

    /** 执行应用操作（启用/停用/删除），成功后通知父组件 */
    const handleApplicationOperation = async () => {
      if (!canManage.value || popoverLoading.value) return;
      popoverLoading.value = true;
      try {
        const { bk_biz_id, app_name } = props.data;
        await operateApplication(operationType.value, { bk_biz_id, app_name });
        if (controller.signal.aborted) return;
        Message({ message: t('操作成功'), theme: 'success' });
        closeMenu();
        emit('applicationOperation', operationType.value);
      } catch {
        // 请求层提示错误，允许在确认气泡中重试。
      } finally {
        popoverLoading.value = false;
      }
    };

    onScopeDispose(() => controller.abort());

    return {
      t,
      canManage,
      token,
      tokenLoading,
      handleToken,
      appOperationMenuShow,
      appOperationMapText,
      appConfirmPopoverShow,
      popoverLoading,
      closeMenu,
      handleMenuOutside,
      handleOperationApp,
      handleApplicationOperation,
    };
  },
  render() {
    const { t, data, loading, canManage } = this;
    return (
      <div class='app-basic-info'>
        <div class='app-basic-info__left'>
          <div class='app-icon-wrapper'>
            <span class='app-icon' />
          </div>
          <div class='app-content'>
            <div class='content-row app-title'>
              {loading ? (
                <>
                  <div class='skeleton-element app-name' />
                  <div class='skeleton-element app-status' />
                  <div class='skeleton-element app-token' />
                </>
              ) : (
                <>
                  <span class='app-name' v-overflow-tips>{data.app_name}</span>
                  <span class={['app-status', { 'is-enabled': data.is_enabled }]}>
                    {data.is_enabled ? t('启用') : t('已停用')}
                  </span>
                  <div class='app-token'>
                    <span>{t('Token:')}</span>
                    {this.tokenLoading ? (
                      <span class='skeleton-element token-loading' />
                    ) : this.token && canManage ? (
                      <span class='token-value'>{this.token}</span>
                    ) : (
                      <img alt='' src={Masked} />
                    )}
                    {canManage && (
                      <>
                        <button
                          class='token-action'
                          disabled={this.tokenLoading}
                          type='button'
                          onClick={() => this.handleToken('view')}
                        >
                          {this.token ? <Unvisible /> : <Eye />}
                          {this.token ? t('隐藏') : t('查看')}
                        </button>
                        <button
                          class='token-action'
                          disabled={this.tokenLoading}
                          type='button'
                          onClick={() => this.handleToken('copy')}
                        >
                          <img alt='' src={Copy} />
                          {t('复制')}
                        </button>
                      </>
                    )}
                  </div>
                </>
              )}
            </div>
            <div class='content-row app-details'>
              {infoFields.map(field => loading ? (
                <div key={field} class='skeleton-element field-skeleton' />
              ) : (
                <AppInfoField
                  key={field}
                  app={data}
                  editable={canManage}
                  field={field}
                  onChange={change => this.$emit('applicationInfoChange', change)}
                />
              ))}
            </div>
          </div>
        </div>
        {!loading && (
          <div class='app-basic-info__right'>
            <button
              class='operation-btn'
              type='button'
              onClick={() => this.$emit('showSdkGuide')}
            >
              <Help />
              {t('SDK 接入指引')}
            </button>
            {canManage && (
              <Popover
                v-slots={{
                  content: () => (
                    <div class='rum-app-operation-content'>
                      <div class='title'>{this.appOperationMapText.title}</div>
                      <div class='app-name'>
                        <span class='label'>{this.t('应用名称')}：</span>
                        <span class='value'>{this.data.app_name}</span>
                      </div>
                      <div class='tips'>{this.appOperationMapText.tips}</div>
                      <div class='btns'>
                        <Button
                          loading={this.popoverLoading}
                          size='small'
                          theme='primary'
                          onClick={this.handleApplicationOperation}
                        >
                          {this.appOperationMapText.confirmText}
                        </Button>
                        <Button
                          disabled={this.popoverLoading}
                          size='small'
                          onClick={() => { this.appConfirmPopoverShow = false; }}
                        >
                          {this.t('取消')}
                        </Button>
                      </div>
                    </div>
                  ),
                }}
                arrow={true}
                extCls='rum-app-operation-popover'
                isShow={this.appConfirmPopoverShow}
                placement='left'
                theme='light'
                trigger='manual'
              >
                <Popover
                  extCls='rum-app-more-menu-popover'
                  v-slots={{
                    content: () => (
                      <div class='more-menu'>
                        <div
                          class='more-menu-item'
                          onClick={() => this.handleOperationApp(data.is_enabled ? 'stop' : 'start')}
                        >
                          {this.data?.is_enabled ? this.t('停用') : this.t('启用')}
                        </div>
                        <div
                          class='more-menu-item'
                          onClick={() => this.handleOperationApp('delete')}
                        >
                          {this.t('删除')}
                        </div>
                      </div>
                    ),
                  }}
                  isShow={this.appOperationMenuShow}
                  placement='bottom'
                  theme='light'
                  trigger='manual'
                  onClickoutside={this.handleMenuOutside}
                >
                  <button
                    ref='menuTrigger'
                    type='button'
                    aria-expanded={this.appOperationMenuShow}
                    class='operation-btn'
                    disabled={this.popoverLoading}
                    onClick={() => {
                      if (this.appOperationMenuShow) this.closeMenu();
                      else this.appOperationMenuShow = true;
                    }}
                  >
                    <Ellipsis class='more-icon' />
                    <span>{this.t('更多')}</span>
                  </button>
                </Popover>
              </Popover>
            )}
          </div>
        )}
      </div>
    );
  },
});
