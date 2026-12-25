/* Copyright (C) 2021 THL A29 Limited, a Tencent company, MIT License. */

import { Button as TButton } from 'tdesign-vue-next';
import { computed, defineComponent, onBeforeUnmount, ref, type PropType } from 'vue';

import type { QuixOperation } from '@/features/retrieval/services/retrieve';
import { ServicesInstance } from '@/platform/services';
import useLocale from '@/shared/composables/use-locale';
import LoadingIcon from '@/shared/ui/loading/status-icon';
import clusterImg1 from '@/shared/assets/images/clean-image1.png';
import clusterImg2 from '@/shared/assets/images/clean-image2.png';
import clusterImg3 from '@/shared/assets/images/clean-image3.png';
import clusterImgGrayed1 from '@/shared/assets/images/cluster-img/clean-image-grayed1.png';
import clusterImgGrayed2 from '@/shared/assets/images/cluster-img/clean-image-grayed2.png';

import '../cluster-start-fail/index.scss';
import './index.scss';

type CardStatus = 'success' | 'failed' | 'active' | 'pending';
const LONG_RUNNING_MS = 30 * 60 * 1000;

/** 后端步骤时间是不带时区后缀的 UTC 时间（YYYY-MM-DD HH:mm:ss） */
const parseStepTime = (time?: string) => {
  if (!time) return null;
  const normalized = time.trim().replace(' ', 'T');
  const iso = /(?:Z|[+-]\d{2}:?\d{2})$/i.test(normalized) ? normalized : `${normalized}Z`;
  const value = new Date(iso).getTime();
  return Number.isNaN(value) ? null : value;
};

export default defineComponent({
  name: 'ClusterDisableProgress',
  props: {
    indexId: { type: String, required: true },
    operation: { type: Object as PropType<QuixOperation>, required: true },
    statusUnavailable: { type: Boolean, default: false },
  },
  emits: ['status-change'],
  setup(props, { emit }) {
    const { t } = useLocale();
    const retrying = ref(false);
    const now = ref(Date.now());
    const clock = setInterval(() => {
      now.value = Date.now();
    }, 10000);
    const cardList = [
      {
        key: 'stop',
        steps: ['disable_clustering'],
        title: t('停止聚类计算'),
        description: t('不再向聚类模型投递新日志。'),
        successImg: clusterImgGrayed1,
        unSuccessImg: clusterImg1,
      },
      {
        key: 'restore',
        steps: ['clear_local_clustering', 'detach', 'wait_detached'],
        title: t('恢复原日志存储'),
        description: t('原始日志按开启前的方式入库，检索不受影响。'),
        successImg: clusterImgGrayed2,
        unSuccessImg: clusterImg2,
      },
      {
        key: 'cleanup',
        steps: ['clear_alert_subscriptions'],
        title: t('清理告警与订阅'),
        description: t('删除该索引集的聚类告警策略和邮件订阅，保留默认告警组。'),
        successImg: clusterImg3,
        unSuccessImg: clusterImg3,
        grayscaleOnSuccess: true,
      },
      {
        key: 'release',
        steps: ['stop_completed', 'finish'],
        title: t('释放聚类资源'),
        description: t('停止后台聚类任务，完成后页面回到未接入状态。'),
        successImg: clusterImgGrayed1,
        unSuccessImg: clusterImg1,
      },
    ];
    const isFailed = computed(() => ['failed', 'canceled'].includes(props.operation.status));
    const cardStatusList = computed<CardStatus[]>(() => {
      const records = props.operation.steps ?? [];
      const succeeded = new Set(records.filter(item => item.status === 'success').map(item => item.step));
      const doneList = cardList.map(card => card.steps.every(step => succeeded.has(step)));
      const lastStarted = cardList.reduce(
        (last, card, index) => (card.steps.some(step => succeeded.has(step)) ? index : last),
        -1,
      );
      const finished = doneList.map((done, index) => done || index < lastStarted);
      const firstUnfinished = finished.findIndex(done => !done);
      const failedIndex = isFailed.value
        ? Math.max(cardList.findIndex(card => card.steps.includes(props.operation.step ?? '')), firstUnfinished)
        : -1;
      return cardList.map((_card, index) => {
        if (index === failedIndex) return 'failed';
        if (finished[index]) return 'success';
        if (!isFailed.value && index === firstUnfinished) return 'active';
        return 'pending';
      });
    });
    /** 重试后从失败记录之后重新计时 */
    const startedAt = computed(() => {
      const records = props.operation.steps ?? [];
      const lastFailed = records.map(item => item.status).lastIndexOf('failed');
      return parseStepTime(records[lastFailed + 1]?.time);
    });
    const isLongRunning = computed(
      () => !isFailed.value && startedAt.value !== null && now.value - startedAt.value > LONG_RUNNING_MS,
    );
    const handleRetry = async () => {
      if (retrying.value) return;
      retrying.value = true;
      try {
        await ServicesInstance.retrieve.retryClusteringAccess({
          params: { index_set_id: props.indexId, operation_id: props.operation.operation_id },
        });
      } catch (error) {
        console.warn(error);
      } finally {
        retrying.value = false;
        emit('status-change');
      }
    };
    onBeforeUnmount(() => clearInterval(clock));

    const renderNum = (status: CardStatus, index: number) => {
      if (status === 'success') return <log-icon common type='check-circle-shape' />;
      if (status === 'failed') return <log-icon common type='close-circle-shape' />;
      return <div class={['disable-step-num', status]}>{index + 1}</div>;
    };
    const renderTitle = () => {
      if (isFailed.value) {
        return (
          <div class='time-str'>
            <log-icon common class='icon-error' type='close-circle-shape' />
            <span class='error-main-title'>
              {t('停用失败，请重试或联系 {0}', [''])}
              <a class='bk-assist' href='wxwork://message/?username=BK助手'>{t('BK 助手')}</a>
            </span>
          </div>
        );
      }
      return (
        <div class='time-str'>
          <LoadingIcon class='disable-progress-icon' size={32} />
          <span>{t('正在停用日志聚类')}</span>
        </div>
      );
    };
    const renderTips = () => {
      const tips: string[] = [];
      if (!isFailed.value) tips.push(t('操作在后台执行，可以离开当前页面'));
      if (props.statusUnavailable) tips.push(t('状态获取失败，正在重试'));
      if (isLongRunning.value) tips.push(t('停用耗时较长，可稍后回来查看'));
      return tips.map(tip => (
        <div key={tip} class='disable-sub-tip'>{tip}</div>
      ));
    };

    return () => (
      <div class='cluster-step-container-main cluster-disable-progress'>
        <div>
          <div class='top-time'>
            {renderTitle()}
            {renderTips()}
            {isFailed.value && props.operation.last_error && (
              <div class='error-message'>
                <span class='error-reason'>{t('失败原因')}: </span>
                <span class='error'>{props.operation.last_error}</span>
              </div>
            )}
          </div>
          <div class='step-container'>
            {cardList.map((card, index) => {
              const status = cardStatusList.value[index];
              const finishClass = status === 'success' ? 'finish' : '';
              return (
                <div key={card.key} class='step-item-container'>
                  <div class={['step-item', `is-${status}`]}>
                    <div class='image-content'>
                      <img
                        class={{ 'is-grayscale': status === 'success' && card.grayscaleOnSuccess }}
                        src={status === 'success' ? card.successImg : card.unSuccessImg}
                      />
                    </div>
                    <div class='step-description'>
                      <div class='title-box'>
                        <div class='num-div'>{renderNum(status, index)}</div>
                        <div class={[finishClass, 'title']}>{card.title}</div>
                      </div>
                      <div class={[finishClass, 'description-text']}>{card.description}</div>
                    </div>
                  </div>
                  {index < cardList.length - 1 && <div class={[finishClass, 'bk-icon icon-angle-double-right-line']}></div>}
                </div>
              );
            })}
          </div>
          {isFailed.value && (
            <div class='disable-retry'>
              <TButton theme='primary' loading={retrying.value} onClick={handleRetry}>{t('重试')}</TButton>
            </div>
          )}
        </div>
      </div>
    );
  },
});
