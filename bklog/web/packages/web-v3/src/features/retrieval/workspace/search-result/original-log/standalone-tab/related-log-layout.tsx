import EmptyStatus from '@/shared/ui/empty-status/index.vue';
import PermissionNotice from '@/shared/ui/common/permission-notice.vue';
import type { PermissionFailure } from '@/platform/http/permission';
import { renderLogListSkeleton, renderListRefreshSkeleton } from '@/shared/ui/loading/list-skeleton';
import { defineComponent, nextTick, onMounted, ref, type PropType } from 'vue';

import LogView from '@/features/retrieval/log-view/index.vue';

import CommonHeader from '../components/common-header/index';
import DataFilter from '../components/data-filter/index';
import LogResult from '../components/origin-log-result/index';
import RelatedLogSplitPane from './related-log-split-pane';

export interface RelatedLogViewModel {
  t: (_key: string) => string;
  logViewRef: any;
  dataFilterRef: any;
  scrollerRef: any;
  loading: any;
  error: any;
  permissionIssue?: { value?: { failure: PermissionFailure; retry: () => void } };
  logList: any;
  reverseLogList: any;
  filterType: any;
  activeFilterKey: any;
  ignoreCase: any;
  showType: any;
  highlightList: any;
  interval: any;
  isFilterEmpty: any;
  paramsInfo: any;
  targetFields: any;
  handleFieldsConfigUpdate: (_fields: string[]) => void;
  handleFilter: (_field: string, _value: any) => void;
  scrollToCurrentRow: () => void;
  isPolling?: any;
  togglePoll?: (_state: boolean) => void;
  handleCopy?: () => void;
  maxLength?: number;
  shiftLength?: number;
  indexSetId?: any;
  rowIndex?: any;
  retrieveParams?: any;
  chooseRow?: (_row: Record<string, any>) => void;
  toggleCollapse?: (_state: boolean) => void;
}

export default defineComponent({
  name: 'RelatedLogLayout',
  props: {
    title: {
      type: String,
      required: true,
    },
    viewModel: {
      type: Object as PropType<RelatedLogViewModel>,
      required: true,
    },
    isRealTime: {
      type: Boolean,
      default: false,
    },
  },
  setup(props) {
    const logResultRef = ref<any>();
    const collapsedDivide = window.__IS_MONITOR_APM__ ? 20 : 42;
    const initialDivide = ref(250);

    onMounted(() => {
      nextTick(() => {
        logResultRef.value?.init?.();
      });
    });

    const noop = () => {};
    const handleToggleCollapse = (isCollapsed: boolean) => {
      initialDivide.value = isCollapsed ? collapsedDivide : 250;
      props.viewModel.toggleCollapse?.(isCollapsed);
    };

    return () => {
      const vm = props.viewModel;
      const handleChooseRow = vm.chooseRow || noop;

      return (
        <RelatedLogSplitPane
          v-slots={{
            main: () => (
              <div class='standalone-related-log-content'>
                <CommonHeader
                  title={props.title}
                  paramsInfo={vm.paramsInfo.value}
                  targetFields={vm.targetFields.value}
                />
                <div class='context-main standalone-related-log-main'>
                  <div class='data-filter-wraper'>
                    <DataFilter
                      ref={vm.dataFilterRef}
                      isRealTime={props.isRealTime}
                      onCopy={props.isRealTime ? vm.handleCopy || noop : undefined}
                      onFieldsConfigUpdate={vm.handleFieldsConfigUpdate}
                      onFixCurrentRow={vm.scrollToCurrentRow}
                      onHandleFilter={vm.handleFilter}
                      onTogglePoll={props.isRealTime ? vm.togglePoll || noop : undefined}
                    />
                  </div>
                  <div
                    ref={vm.scrollerRef}
                    class='dialog-log-markdown standalone-related-log-scroller'
                    v-loading={{
                      loading: vm.loading.value && !vm.isFilterEmpty.value,
                      indicator: vm.logList.value.length ? renderListRefreshSkeleton : renderLogListSkeleton,
                      showOverlay: !vm.logList.value.length,
                    }}
                  >
                    {vm.permissionIssue?.value && vm.logList.value.length > 0 && (
                      <PermissionNotice failure={vm.permissionIssue.value.failure} onRetry={vm.permissionIssue.value.retry} />
                    )}
                    {vm.permissionIssue?.value && !vm.logList.value.length ? (
                      <EmptyStatus permissionFailure={vm.permissionIssue.value.failure} onOperation={vm.permissionIssue.value.retry} />
                    ) : vm.error.value ? (
                      <div class='standalone-related-log-empty'>
                        <EmptyStatus emptyType='500' description={vm.error.value} showOperation={false} />
                      </div>
                    ) : vm.logList.value.length > 0 ? (
                      vm.isFilterEmpty.value ? (
                        <div class='standalone-related-log-empty'>
                          <EmptyStatus emptyType='search-empty' showOperation={false} />
                        </div>
                      ) : (
                        <LogView
                          ref={vm.logViewRef}
                          filterKey={vm.activeFilterKey.value}
                          filterType={vm.filterType.value}
                          ignoreCase={vm.ignoreCase.value}
                          interval={vm.interval.value}
                          lightList={vm.highlightList.value}
                          logList={vm.logList.value}
                          maxLength={vm.maxLength}
                          reverseLogList={vm.reverseLogList.value}
                          shiftLength={vm.shiftLength}
                          showType={vm.showType.value}
                          isRealTimeLog={props.isRealTime}
                        />
                      )
                    ) : !vm.loading.value ? (
                      <div class='standalone-related-log-empty'>
                        <EmptyStatus />
                      </div>
                    ) : null}
                  </div>
                </div>
              </div>
            ),
            aside: () => (
              <LogResult
                ref={logResultRef}
                indexSetId={vm.indexSetId?.value || 0}
                logIndex={vm.rowIndex?.value || 0}
                retrieveParams={vm.retrieveParams?.value || {}}
                onChooseRow={handleChooseRow}
                onToggleCollapse={handleToggleCollapse}
              />
            ),
          }}
          class='standalone-related-log-resize'
          style='height: 100%'
          initialDivide={initialDivide.value}
          min={collapsedDivide}
          placement='bottom'
        />
      );
    };
  },
});
