import { type PropType, computed, defineComponent, onScopeDispose, shallowRef } from 'vue';

import { Button, Tab, Tag } from 'bkui-vue';
import { useI18n } from 'vue-i18n';

import { useIntegrationCheck } from '../../hooks/use-integration-check';
import { queryAppToken } from '../../rum-app-config/services/app-config';
import RumLoadStatus from '../rum-load-status';
import AiAccess from './ai-access';
import { copyAccessText } from './copy';
import { getOtGuide } from './sdk-md';
import { PROTOCOLS } from './sdk-protocols';
import Viewer from '@/components/markdown-editor/viewer';
import AiActive from '@/static/img/rum/ai-active.svg';
import Ai from '@/static/img/rum/ai.svg';
import Copy from '@/static/img/rum/copy.svg';
import ManualActive from '@/static/img/rum/manual-active.svg';
import Manual from '@/static/img/rum/manual.svg';
import Masked from '@/static/img/rum/masked.svg';
import Ot from '@/static/img/rum/ot.svg';
import Web from '@/static/img/rum/web-white.svg';

import type { AccessMode, RumAccessApp } from '../../typings/access';

const protocol = PROTOCOLS.find(item => item.id === 'OT');

export default defineComponent({
  name: 'RumAccessGuide',
  props: {
    app: { type: Object as PropType<RumAccessApp>, required: true },
    bizName: { type: String, required: true },
    initialMode: { type: String as PropType<AccessMode>, required: true },
  },
  emits: { finish: () => true },
  setup(props) {
    const { t } = useI18n();
    const active = shallowRef(props.initialMode);
    // 检测结果跟随当前应用，切换接入方式时保留。
    const check = useIntegrationCheck(props);
    const manualGuide = computed(() => getOtGuide(props.app.app_name, check.access.data.value));
    const canCopy = computed(() => props.app.permission?.manage_rum_application_v2 !== false);
    const copying = shallowRef(false);
    const controller = new AbortController();
    onScopeDispose(() => controller.abort());

    // 仅用户主动复制时查询，凭证不进入响应式状态或提示词。
    async function copyToken() {
      if (copying.value || !canCopy.value) return;
      copying.value = true;
      try {
        const { app_name, bk_biz_id } = props.app;
        const value = await queryAppToken({ app_name, bk_biz_id }, { signal: controller.signal, needMessage: false });
        if (!controller.signal.aborted && canCopy.value) copyAccessText(value);
      } finally {
        copying.value = false;
      }
    }
    return { t, active, canCopy, copying, copyToken, check, manualGuide };
  },
  render() {
    const { t, app, active, canCopy } = this;
    const { loading, error, run } = this.check.access;
    return (
      <div class='rum-access-guide'>
        <div class='rum-access-header'>
          <div class='rum-access-summary'>
            <span class='rum-access-icon'><img alt='' src={Web} /></span>
            <div class='rum-access-info'>
              <div>
                <strong v-overflow-tips>{app.app_alias || app.app_name}</strong>
                <Tag theme='info'>{t('OT 协议')}</Tag>
                <Tag theme='info'>{t('Web 应用')}</Tag>
              </div>
              <div>
                <code v-overflow-tips>{app.app_name}</code>
                <span class='rum-access-business' v-overflow-tips>
                  {this.bizName} {this.bizName !== `#${app.bk_biz_id}` && <span>(#{app.bk_biz_id})</span>}
                </span>
              </div>
            </div>
            <div class='rum-access-credential'>
              <span>{t('上报 Token：')}</span>
              <img alt='' src={Masked} />
              <Button
                disabled={!canCopy}
                loading={this.copying}
                theme='primary'
                title={canCopy ? '' : t('需要应用管理权限')}
                text
                onClick={this.copyToken}
              >
                <img alt='' src={Copy} />
                {t('复制 Token')}
              </Button>
            </div>
          </div>
          <Tab
            active={active}
            type='card-grid'
            onUpdate:active={(value: AccessMode) => (this.active = value)}
          >
            <Tab.TabPanel name='ai'>
              {{ label: () => <span><img alt='' src={this.active === 'ai' ? AiActive : Ai} />{t('AI 接入')}</span> }}
            </Tab.TabPanel>
            <Tab.TabPanel name='manual'>
              {{ label: () => <span><img alt='' src={this.active === 'manual' ? ManualActive : Manual} />{t('手动接入')}</span> }}
            </Tab.TabPanel>
          </Tab>
        </div>
        {active === 'manual' && (
          <div class='rum-access-steps'>
            <section>
              <h3>{t('选择 SDK 协议')}</h3>
              <div class='rum-step-body'>
                <p>{t('不同协议的数据格式和上报链路有所差异，请根据技术栈选择')}</p>
                <div class='rum-ot-protocol'>
                  <div>
                    <img alt='' src={Ot} />
                    <strong>{protocol.name}</strong>
                    {protocol.labels.map(label => <Tag key={label} theme='info'>{label}</Tag>)}
                    {protocol.tags.map(tag => <Tag key={tag}>{tag}</Tag>)}
                  </div>
                  <p>{protocol.desc}</p>
                </div>
              </div>
            </section>
            <section>
              <h3>{t('接入指引')}</h3>
              <div class='rum-step-body'>
                {loading.value || error.value ? (
                  <RumLoadStatus loading={loading.value} error={error.value} onRetry={run} />
                ) : (
                  <Viewer value={this.manualGuide} />
                )}
              </div>
            </section>
          </div>
        )}
        <AiAccess
          v-show={active === 'ai'}
          check={this.check}
          onFinish={() => this.$emit('finish')}
        />
      </div>
    );
  },
});
