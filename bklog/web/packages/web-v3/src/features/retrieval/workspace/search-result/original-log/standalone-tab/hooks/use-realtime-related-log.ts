
import { useApplicationStore } from '@/app/state/domains/application-store';
import { ServicesInstance } from '@/platform/services';
import { nextTick, onBeforeUnmount, ref, type Ref } from 'vue';

import { messageSuccess } from '@/shared/lib/message';


import { advanceRealtimeCursor, buildRealtimeTailRequest, createRealtimeCursor } from './realtime-cursor';
import { useCommonRelatedLog } from './use-common-related-log';
import {
  getRelatedLogIndexSetId,
  getRelatedLogResolveOptions,
  resolveRelatedLogTargetRow,
} from './resolve-related-log-target-row';

export const useRealtimeRelatedLog = (options: {
  indexSetId: Ref<number>;
  targetRow: Ref<Record<string, any>>;
  targetFields?: Ref<string[]>;
}) => {
  const store = useApplicationStore();
  const common = useCommonRelatedLog(options);
  const zero = ref(true);
  const isPolling = ref(false);
  const error = ref('');

  const maxLength = Number(window.REAL_TIME_LOG_MAX_LENGTH) || 20000;
  const shiftLength = Number(window.REAL_TIME_LOG_SHIFT_LENGTH) || 10000;

  let timer: ReturnType<typeof setInterval> | undefined;
  let isInit = true;
  let isScrollBottom = true;
  let requestSeq = 0;
  /** tail_f 在 zero=false 时按 gseIndex/gseindex 做 gt 过滤，必须随最新一条推进 */
  let cursorParams = createRealtimeCursor(options.targetRow.value);

  const getDtEventTimeStamp = () => cursorParams.dtEventTimeStamp ?? options.targetRow.value?.dtEventTimeStamp;

  const requestRealTimeLog = async () => {
    if (common.loading.value) return;
    requestSeq += 1;
    const currentSeq = requestSeq;
    const dtEventTimeStamp = getDtEventTimeStamp();
    if (
      !options.indexSetId.value ||
      dtEventTimeStamp === undefined ||
      dtEventTimeStamp === null ||
      dtEventTimeStamp === 'None'
    ) {
      return;
    }

    try {
      error.value = '';
      const res = await common.request(
        ServicesInstance.retrieve.getRealTimeLog,
        buildRealtimeTailRequest(cursorParams, zero.value, dtEventTimeStamp),
      );
      if (currentSeq !== requestSeq) return;

      const list = res?.data?.list || [];
      const nextCursor = advanceRealtimeCursor(list);
      if (!nextCursor) return;

      cursorParams = nextCursor;
      common.paramsInfo.value = nextCursor;

      if (common.logList.value.length > maxLength) {
        common.logList.value.splice(0, shiftLength);
        common.rawList().splice(0, shiftLength);
        common.scrollerRef.value?.scrollTo({ top: 0 });
      }

      if (isInit) {
        common.setRawLists(list.slice(-1), list.slice(0, -1));
      } else {
        common.appendRawRows(list);
      }

      if (isScrollBottom) {
        nextTick(() => {
          zero.value = false;
          if (!common.scrollerRef.value) return;
          common.scrollerRef.value.scrollTo({
            top: common.scrollerRef.value.scrollHeight - common.scrollerRef.value.offsetHeight,
            behavior: 'smooth',
          });
        });
      }
      common.initHighlight();
    } catch (e) {
      if (currentSeq === requestSeq) {
        if (common.handlePermission(e, async () => {
          if (!common.logList.value.length) return init();
          await requestRealTimeLog();
          if (!common.permissionIssue.value && !disposed) togglePoll(true);
        })) {
          togglePoll(false);
          return;
        }
        error.value = e?.message || String(e);
        console.warn(e);
      }
    } finally {
      isInit = false;
    }
  };

  const togglePoll = (state: boolean) => {
    isPolling.value = state;
    clearInterval(timer);
    if (isPolling.value) {
      timer = setInterval(requestRealTimeLog, 5000);
    }
  };

  const handleScroll = () => {
    if (!common.scrollerRef.value) return;
    const { scrollTop, offsetHeight, scrollHeight } = common.scrollerRef.value;
    isScrollBottom = scrollTop + offsetHeight >= scrollHeight;
  };

  const handleCopy = () => {
    const copyStrList = common.reverseLogList.value.concat(common.logList.value).map(item => item.log);
    const el = document.createElement('textarea');
    el.value = copyStrList.join('\n');
    el.setAttribute('readonly', '');
    el.style.position = 'absolute';
    el.style.left = '-9999px';
    document.body.appendChild(el);
    const selected = document.getSelection()?.rangeCount ? document.getSelection()?.getRangeAt(0) : false;
    el.select();
    document.execCommand('copy');
    document.body.removeChild(el);
    if (selected) {
      document.getSelection()?.removeAllRanges();
      document.getSelection()?.addRange(selected);
    }
    messageSuccess(common.t('复制成功'));
  };

  let disposed = false;
  const init = async () => {
    disposed = false;
    cursorParams = createRealtimeCursor(options.targetRow.value);
    common.paramsInfo.value = cursorParams;
    common.resetLogs();
    zero.value = true;
    isInit = true;
    isScrollBottom = true;
    await requestRealTimeLog();
    if (disposed) return;
    if (!common.permissionIssue.value) togglePoll(true);
    nextTick(() => {
      common.scrollerRef.value?.addEventListener('scroll', handleScroll, { passive: true });
    });
  };

  const chooseRow = async (payload: Record<string, any> & { rowKey?: string }) => {
    const { rowKey, ...fallbackRow } = payload;
    if (rowKey) {
      const resolved = await resolveRelatedLogTargetRow({
        rowKey,
        fallbackRow: Object.keys(fallbackRow).length ? fallbackRow : undefined,
        ...getRelatedLogResolveOptions(store),
      });
      if (!resolved) return;
      options.targetRow.value = resolved.row;
      options.indexSetId.value = getRelatedLogIndexSetId(resolved.fullRow, store);
    } else {
      options.targetRow.value = payload;
    }
    await init();
  };

  const dispose = () => {
    disposed = true;
    requestSeq += 1;
    clearInterval(timer);
    common.scrollerRef.value?.removeEventListener('scroll', handleScroll);
    common.disposeCommon();
  };

  onBeforeUnmount(dispose);

  return {
    ...common,
    error,
    maxLength,
    shiftLength,
    isPolling,
    init,
    dispose,
    togglePoll,
    handleCopy,
    chooseRow,
    toggleCollapse: () => {},
  };
};
