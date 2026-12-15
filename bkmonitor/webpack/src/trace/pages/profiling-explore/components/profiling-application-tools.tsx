import { type PropType, defineComponent, shallowRef } from 'vue';

import { dayjs } from '@blueking/date-picker';
import { Button, Sideslider, Switcher } from 'bkui-vue';
import { useI18n } from 'vue-i18n';

import type { ApplicationQueryState, CompareMode, ServiceDetail } from '../types';

export default defineComponent({
  name: 'ProfilingApplicationTools',
  props: {
    state: { type: Object as PropType<ApplicationQueryState>, required: true },
    detail: { type: Object as PropType<ServiceDetail>, default: null },
    embedded: Boolean,
  },
  emits: {
    modeChange: (_mode: CompareMode) => true,
  },
  setup(props) {
    const { t } = useI18n();
    const detailsVisible = shallowRef(false);
    return {
      t,
      detailsVisible,
      formatTime: (time: null | number) =>
        time
          ? dayjs(time * 1000)
              .tz(props.state.timezone)
              .format('YYYY-MM-DD HH:mm:ss')
          : '--',
    };
  },
  render() {
    const details = (
      <Button
        class={{ 'profiling-service-detail-trigger': this.embedded }}
        v-tippy={this.t('服务详情')}
        aria-label={this.t('服务详情')}
        disabled={!this.detail}
        text
        onClick={() => {
          this.detailsVisible = true;
        }}
      >
        <i class='icon-monitor icon-mc-detail' />
      </Button>
    );
    const switches = (
      <div class='profiling-compare-switches'>
        <label class='profiling-switch'>
          <Switcher
            modelValue={this.state.mode !== 'none'}
            size='small'
            theme='primary'
            onChange={value => this.$emit('modeChange', value ? 'condition' : 'none')}
          />
          <span>{this.t('对比模式')}</span>
        </label>
        {this.state.mode !== 'none' && (
          <label class='profiling-switch'>
            <Switcher
              modelValue={this.state.mode === 'time'}
              size='small'
              theme='primary'
              onChange={value => this.$emit('modeChange', value ? 'time' : 'condition')}
            />
            <span>{this.t('时间对比')}</span>
          </label>
        )}
      </div>
    );
    return (
      <>
        {this.embedded ? (
          <div class='profiling-application-tools'>
            {switches}
            <div class='profiling-application-actions'>
              {details}
              {this.$slots.default && <span class='profiling-header-divider' aria-hidden='true' />}
              {this.$slots.default?.()}
            </div>
          </div>
        ) : (
          <>
            <span class='profiling-header-divider' />
            <div class='profiling-service-tools'>
              {this.$slots.default?.()}
              {details}
            </div>
            {switches}
          </>
        )}
        <Sideslider
          width={560}
          isShow={this.detailsVisible}
          title={this.t('服务详情')}
          quickClose
          onClosed={() => {
            this.detailsVisible = false;
          }}
        >
          {this.detail && (
            <dl class='profiling-service-detail'>
              <dt>{this.t('应用')}</dt>
              <dd>{this.detail.app_name}</dd>
              <dt>{this.t('服务')}</dt>
              <dd>{this.detail.name}</dd>
              <dt>{this.t('创建时间')}</dt>
              <dd>{this.formatTime(this.detail.create_time)}</dd>
              <dt>{this.t('最近上报时间')}</dt>
              <dd>{this.formatTime(this.detail.last_report_time)}</dd>
              <dt>{this.t('数据类型')}</dt>
              <dd>{this.detail.data_types.map(item => item.name).join(', ')}</dd>
            </dl>
          )}
        </Sideslider>
      </>
    );
  },
});
