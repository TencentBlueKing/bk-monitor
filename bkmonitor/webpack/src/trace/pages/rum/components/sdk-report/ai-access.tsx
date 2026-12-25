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
import { type PropType, computed, defineComponent, onScopeDispose, shallowRef, watch } from 'vue';

import { Alert, Button, Collapse, Message } from 'bkui-vue';
import { useI18n } from 'vue-i18n';

import { RUM_CHECK_MINUTES } from '../../utils/integration-check';
import RumLoadStatus from '../rum-load-status';
import { copyAccessText } from './copy';
import { RUM_WEB_VERSION } from './sdk-md';
import Caret from '@/static/img/rum/caret.svg';
import Copy from '@/static/img/rum/copy.svg';
import Expand from '@/static/img/rum/expand.svg';
import External from '@/static/img/rum/external.svg';
import Info from '@/static/img/rum/info.svg';
import Success from '@/static/img/rum/success.svg';
import Warning from '@/static/img/rum/warning.svg';

import type { useIntegrationCheck } from '../../hooks/use-integration-check';

const installCommand = `npm install --save-exact @blueking/rum-web@${RUM_WEB_VERSION}
npx skills add ./node_modules/@blueking/rum-web -y`;

const alertIcons = { info: Info, warning: Warning, success: Success };

export default defineComponent({
  name: 'RumAiAccess',
  props: {
    active: { type: Boolean, default: true },
    check: { type: Object as PropType<ReturnType<typeof useIntegrationCheck>>, required: true },
  },
  emits: { finish: () => true },
  setup(props) {
    const { t } = useI18n();
    const expanded = shallowRef({ install: true, prompt: false, help: false });
    const previewToken = shallowRef('');
    const prompt = computed(() => props.check.buildPrompt(previewToken.value));
    const tokenLoading = shallowRef(false);
    const tokenError = shallowRef(false);
    let tokenRequest: AbortController | undefined;

    // 页签和折叠面板隐藏后仍会保留 DOM，收起时清除明文并忽略迟到的响应。
    function clearPrompt() {
      tokenRequest?.abort();
      previewToken.value = '';
      tokenLoading.value = false;
      tokenError.value = false;
      expanded.value = { ...expanded.value, prompt: false };
    }
    watch([() => props.active, props.check.canCopyToken], clearPrompt);
    onScopeDispose(clearPrompt);

    async function handlePrompt(action: 'preview' | 'copy') {
      if (!props.active || tokenLoading.value) return;
      if (!props.check.canCopyToken.value || previewToken.value) {
        if (action === 'copy') copyAccessText(prompt.value);
        return;
      }
      tokenRequest = new AbortController();
      const { signal } = tokenRequest;
      tokenLoading.value = true;
      tokenError.value = false;
      const token = await props.check.getToken(signal);
      if (signal.aborted) return;
      tokenLoading.value = false;
      if (!token) {
        tokenError.value = true;
        if (!expanded.value.prompt) Message({ theme: 'error', message: t('获取 Token 失败，请重试') });
        return;
      }
      // 直接复制折叠的提示词时，凭证只用于本次复制。
      if (expanded.value.prompt) previewToken.value = token;
      if (action === 'copy') copyAccessText(props.check.buildPrompt(token));
    }

    const help = [
      [t('浏览器没有 POST'), t('检查 SDK 是否已启动、采集授权、会话采样和 View 是否已建立。')],
      [t('OPTIONS 失败'), t('检查 Collector 的跨域配置是否允许页面 Origin、POST 和鉴权请求头。')],
      [t('POST 返回 401 / 403'), t('核对 Token 与当前应用和环境是否匹配，SDK 会自动添加 Bearer。')],
      [t('POST 返回 404'), t('核对 Collector 的网关前缀，初始化时填写根地址。')],
      [t('POST 返回 2xx，平台查不到'), t('核对应用所属业务、应用名和上报地址。数据入库可能有延迟，请稍后重新检测。')],
    ];

    function codeBlock(id: 'install' | 'prompt', title: string, action: string, text: string) {
      const open = expanded.value[id];
      const isPrompt = id === 'prompt';
      return (
        <Collapse.CollapsePanel
          class='rum-code-block'
          modelValue={open}
          alone
          onUpdate:modelValue={value => {
            if (isPrompt && !value) return clearPrompt();
            expanded.value = { ...expanded.value, [id]: value };
            if (isPrompt) void handlePrompt('preview');
          }}
        >
          {{
            header: () => (
              <div class='rum-code-header'>
                <button
                  aria-expanded={open}
                  type='button'
                >
                  <img
                    alt=''
                    src={Caret}
                  />
                  {title}
                </button>
                <Button
                  disabled={isPrompt && tokenLoading.value}
                  loading={isPrompt && tokenLoading.value}
                  theme='primary'
                  text
                  onClick={(event: MouseEvent) => {
                    event.stopPropagation();
                    if (isPrompt) void handlePrompt('copy');
                    else copyAccessText(text);
                  }}
                >
                  <img
                    alt=''
                    src={Copy}
                  />
                  {action}
                </Button>
              </div>
            ),
            content: () => isPrompt && (tokenLoading.value || tokenError.value) ? (
              <RumLoadStatus loading={tokenLoading.value} error={tokenError.value} onRetry={() => handlePrompt('preview')} />
            ) : <pre>{text}</pre>,
          }}
        </Collapse.CollapsePanel>
      );
    }
    return { t, ...props.check, prompt, expanded, help, codeBlock };
  },
  render() {
    const { t, codeBlock, status, access, checking } = this;
    const hasData = status?.theme === 'success';
    const statusIcon = status && status.theme !== 'danger' ? alertIcons[status.theme] : undefined;
    return (
      <div class='rum-access-steps rum-ai-steps' v-show={this.active}>
        <section>
          <h3>{t('安装 Skill')}</h3>
          <div class='rum-step-body'>
            <p>
              {t(
                '首次接入时，先在业务前端仓库安装 SDK，再安装包内的 bk-rum-web Skill。已有兼容 SDK 时，可直接执行第二条命令。'
              )}
            </p>
            {codeBlock('install', t('安装命令'), t('复制安装命令'), installCommand)}
            <p>
              {t('新装 Skill 后，在项目里新开代码助手会话。已有 Skill 可直接复制提示词。')}
              <a
                href='https://bk-rum-wiki.vercel.app/ai-setup'
                rel='noopener noreferrer'
                target='_blank'
              >
                {t('Skill 安装说明')}
                <img
                  alt=''
                  src={External}
                />
              </a>
            </p>
          </div>
        </section>
        <section>
          <h3>{t('复制接入提示词')}</h3>
          <div class='rum-step-body'>
            {access.loading.value || access.error.value ? (
              <RumLoadStatus loading={access.loading.value} error={access.error.value} onRetry={access.run} />
            ) : (
              <>
                <p>
                  {t('将提示词粘贴到项目中已加载 bk-rum-web 的代码助手会话。')}
                  {this.canCopyToken && t('提示词包含上报 Token，请仅在可信环境中使用。')}
                  {!access.data.value && (
                    <>
                      <br />
                      {t('请向管理员获取 Collector 根地址，配置 transport.endpoint。')}
                    </>
                  )}
                </p>
                {codeBlock('prompt', t('接入提示词'), t('复制提示词'), this.prompt)}
              </>
            )}
          </div>
        </section>
        <section>
          <h3>{t('验收数据')}</h3>
          <div class='rum-step-body'>
            <p>{t('打开已接入 SDK 的应用，刷新页面或切换路由，触发数据上报。')}</p>
            <div class='rum-check-data'>
              <Button
                disabled={checking}
                loading={checking}
                theme={hasData ? undefined : 'primary'}
                onClick={this.detect}
              >
                {status && !checking ? t('重新检测') : t('检测数据')}
              </Button>
              {hasData && (
                <Button
                  theme='primary'
                  onClick={() => this.$emit('finish')}
                >
                  {t('完成')}
                </Button>
              )}
              <span class='rum-check-scope'>
                {t('{0} · 最近 {1} 分钟', [this.appName, RUM_CHECK_MINUTES])}
              </span>
            </div>
            <div
              aria-live='polite'
              role='status'
            >
              {status && (
                <Alert
                  theme={status.theme}
                  title={status.message}
                  v-slots={statusIcon ? { icon: () => <img alt='' src={statusIcon} /> } : undefined}
                />
              )}
            </div>
            <Collapse.CollapsePanel
              class='rum-check-help'
              modelValue={this.expanded.help}
              alone
              onUpdate:modelValue={value => (this.expanded = { ...this.expanded, help: value })}
            >
              {{
                header: () => (
                  <button
                    aria-expanded={this.expanded.help}
                    type='button'
                  >
                    <img
                      alt=''
                      src={Expand}
                    />
                    {t('如何排查上报问题')}
                  </button>
                ),
                content: () => (
                  <div>
                    <ol>
                      <li>
                        {t('在浏览器 Network 面板中检查 POST /v1/rum 是否返回 2xx，并确认请求体中的 service.name 为 {0}。', [this.appName])}
                      </li>
                      <li>
                        {t('进入「数据探索 → RUM 检索」，选择当前业务和应用，查看最近 {0} 分钟内全部类型的 Span (OT) 记录。', [RUM_CHECK_MINUTES])}
                      </li>
                    </ol>
                    <table>
                      <tbody>
                        {this.help.map(([title, description]) => (
                          <tr key={title}>
                            <th scope='row'>{title}</th>
                            <td>{description}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                ),
              }}
            </Collapse.CollapsePanel>
          </div>
        </section>
      </div>
    );
  },
});
