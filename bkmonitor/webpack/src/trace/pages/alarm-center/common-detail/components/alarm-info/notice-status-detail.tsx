import { defineComponent, shallowRef, watch } from 'vue';

import { useI18n } from 'vue-i18n';

import { fetchNoticeDetail, type NoticeTable } from '../../../services/notice-detail';
import { DetailLoadStatus, DetailTableSkeleton } from '../../detail-loading';
import NoticeStatusTable from './notice-status-table';

/** 流转记录与告警状态详情共用同一个通知任务视图。切换处理次数、业务或关闭弹窗时作废旧请求。 */
export default defineComponent({
  name: 'NoticeStatusDetail',
  props: {
    bizId: { type: Number, required: true },
    parentId: { type: String, required: true },
  },
  setup(props) {
    const { t } = useI18n();
    const table = shallowRef<NoticeTable>();
    const error = shallowRef(false);
    const attempt = shallowRef(0);
    watch([() => props.bizId, () => props.parentId, attempt], async ([bizId, parentId], _, cleanup) => {
      table.value = undefined;
      error.value = !bizId || !parentId;
      if (error.value) return;
      const controller = new AbortController();
      cleanup(() => controller.abort());
      try {
        const data = await fetchNoticeDetail(bizId, parentId, controller.signal);
        if (!controller.signal.aborted) table.value = data;
      } catch {
        if (!controller.signal.aborted) error.value = true;
      }
    }, { immediate: true });
    return { t, table, error, retry: () => { attempt.value++; } };
  },
  render() {
    if (this.error) return <DetailLoadStatus error onRetry={this.retry} />;
    if (!this.table) return <DetailTableSkeleton columns={[{ colKey: 'target', title: this.t('通知对象') }]} />;
    return this.table.tableColumns.length ? <NoticeStatusTable {...this.table} /> : <span>{this.t('暂无通知明细')}</span>;
  },
});
