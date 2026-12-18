import { type PropType, defineComponent, onScopeDispose } from 'vue';

import { Button } from 'bkui-vue';
import { skipToDocsLink } from 'monitor-common/utils/docs';
import { useI18n } from 'vue-i18n';

import { MANAGE_APPLICATION } from '../services/profiling-apm';
import ProfilingEmptyState from './profiling-empty-state';
import ProfilingSkeleton from './profiling-skeleton';
import AuthorityModal from '@/components/authority-modal/authority-modal';
import { useAuthorityStore } from '@/store/modules/authority';

import type { ApmStatus } from '../composables/use-profiling-apm';
import type { ProfilingServiceStatus } from '../services/profiling-apm';
import type { IDocLinkData } from 'monitor-common/typings';

export default defineComponent({
  name: 'ProfilingApmState',
  props: {
    status: { type: String as PropType<ApmStatus>, required: true },
    info: Object as PropType<ProfilingServiceStatus>,
    bizId: { type: Number, required: true },
    readonly: Boolean,
    enabling: Boolean,
    enableError: String,
  },
  emits: ['enable', 'retry'],
  setup(props) {
    const { t } = useI18n();
    const authority = useAuthorityStore();
    function requestPermission() {
      if (props.readonly || !props.info) return;
      authority.getIntanceAuthDetail(
        MANAGE_APPLICATION,
        [{ type: 'apm_application', id: props.info.applicationId }],
        props.bizId
      );
    }
    function openGuide() {
      const { docUrlMap } = window as Window & { docUrlMap?: Record<string, IDocLinkData> };
      skipToDocsLink('profiling_docs', docUrlMap);
    }
    onScopeDispose(() => authority.setShowAuthortyDialog(false));
    return { t, requestPermission, openGuide };
  },
  render() {
    if (this.status === 'pending') {
      return (
        <div class='profiling-apm-skeleton' aria-busy='true'>
          <ProfilingSkeleton variant='filter' />
          <ProfilingSkeleton variant='trend' />
          <ProfilingSkeleton variant='flame' />
        </div>
      );
    }
    if (this.status === 'disabled') {
      return (
        <ProfilingEmptyState
          icon='mc-flame'
          title={this.t('暂未开启 Profiling 功能')}
          description={this.t('该服务所在 APM 应用未开启 Profiling 功能')}
          hint={this.enabling ? this.t('开启中，请耐心等待...') : this.enableError}
        >
          {!this.readonly && (this.info?.canManage ? (
            <Button
              theme='primary'
              loading={this.enabling}
              disabled={this.enabling}
              onClick={() => this.$emit('enable')}
            >
              {this.t('立即开启')}
            </Button>
          ) : (
            <>
              <Button theme='primary' onClick={this.requestPermission}>{this.t('申请权限')}</Button>
              <AuthorityModal />
            </>
          ))}
        </ProfilingEmptyState>
      );
    }
    if (this.status === 'unreported') {
      return (
        <ProfilingEmptyState
          icon='trend'
          title={this.t('暂无 Profiling 数据')}
          description={this.t('已开启 Profiling 功能，请参考接入指引进行数据上报')}
        >
          {{
            default: () => (
              <Button theme='primary' onClick={this.openGuide}>
                {this.t('查看接入指引')} <i class='icon-monitor icon-fenxiang' />
              </Button>
            ),
            footer: () => (
              <Button theme='primary' text onClick={() => this.$emit('retry')}>
                {this.t('已上报数据？重新检测')}
              </Button>
            ),
          }}
        </ProfilingEmptyState>
      );
    }
    return (
      <ProfilingEmptyState
        icon='mc-alert'
        title={this.t('暂时无法查询')}
        description={this.t('应用服务加载失败，请重试')}
        tone='warning'
      >
        <Button theme='primary' onClick={() => this.$emit('retry')}>{this.t('重试')}</Button>
      </ProfilingEmptyState>
    );
  },
});
