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
import {
  type PropType,
  defineComponent,
  nextTick,
  onUnmounted,
  shallowReactive,
  shallowRef,
  useTemplateRef,
  watch,
} from 'vue';

import { Select } from 'bkui-vue';
import { listAlertLog } from 'monitor-api/modules/alert_v2';
import EmptyStatus from 'trace/components/empty-status/empty-status';
import { useI18n } from 'vue-i18n';

import { noticeTaskId } from '../../../services/notice-detail';
import DetailLoading, { DetailLoadStatus } from '../../detail-loading';
import NoticeStatusDialog from './components/notice-status-dialog';

import type { AlarmDetail } from '../../../typings/detail';

import './alarm-records.scss';

const TypeEnum = {
  CREATE: 'CREATE',
  CONVERGE: 'CONVERGE',
  RECOVER: 'RECOVER',
  CLOSE: 'CLOSE',
  RECOVERING: 'RECOVERING',
  DELAY_RECOVER: 'DELAY_RECOVER',
  ABORT_RECOVER: 'ABORT_RECOVER',
  SYSTEM_RECOVER: 'SYSTEM_RECOVER',
  SYSTEM_CLOSE: 'SYSTEM_CLOSE',
  ACK: 'ACK',
  SEVERITY_UP: 'SEVERITY_UP',
  ACTION: 'ACTION',
  DISPATCH_NOISE: 'DISPATCH_NOISE',
  ALERT_QOS: 'ALERT_QOS',
  EVENT_DROP: 'EVENT_DROP',
  USER_ACTION: 'USER_ACTION',
} as const;
const OperateMap = {
  [TypeEnum.USER_ACTION]: `【${window.i18n.t('用户操作')}】`,
  [TypeEnum.CREATE]: `【${window.i18n.t('告警产生')}】`,
  [TypeEnum.CONVERGE]: `【${window.i18n.t('告警收敛')}】`,
  [TypeEnum.RECOVER]: `【${window.i18n.t('告警恢复')}】`,
  [TypeEnum.CLOSE]: `【${window.i18n.t('告警失效')}】`,
  [TypeEnum.RECOVERING]: `【${window.i18n.t('告警恢复中')}】`,
  [TypeEnum.DELAY_RECOVER]: `【${window.i18n.t('延迟恢复')}】`,
  [TypeEnum.ABORT_RECOVER]: `【${window.i18n.t('中断恢复')}】`,
  [TypeEnum.SYSTEM_RECOVER]: `【${window.i18n.t('系统恢复')}】`,
  [TypeEnum.SYSTEM_CLOSE]: `【${window.i18n.t('系统关闭')}】`,
  [TypeEnum.ACK]: `【${window.i18n.t('告警确认')}】`,
  [TypeEnum.SEVERITY_UP]: `【${window.i18n.t('告警级别调整')}】`,
  [TypeEnum.ACTION]: `【${window.i18n.t('处理动作')}】`,
  [TypeEnum.DISPATCH_NOISE]: `【${window.i18n.t('标记噪声')}】`,
  [TypeEnum.ALERT_QOS]: `【${window.i18n.t('告警流控')}】`,
  [TypeEnum.EVENT_DROP]: `【${window.i18n.t('事件忽略')}】`,
};
const iconMap = {
  [TypeEnum.USER_ACTION]: '👤',
  [TypeEnum.CREATE]: '🚨',
  [TypeEnum.CONVERGE]: '🎯',
  [TypeEnum.RECOVER]: '✅',
  [TypeEnum.CLOSE]: '❌',
  [TypeEnum.RECOVERING]: '🔄',
  [TypeEnum.DELAY_RECOVER]: '⏰',
  [TypeEnum.ABORT_RECOVER]: '🔌',
  [TypeEnum.SYSTEM_RECOVER]: '✅',
  [TypeEnum.SYSTEM_CLOSE]: '❌',
  [TypeEnum.ACK]: '✔︎',
  [TypeEnum.SEVERITY_UP]: '📉📈',
  [TypeEnum.ACTION]: '🔧',
  [TypeEnum.ALERT_QOS]: '🚦',
  [TypeEnum.EVENT_DROP]: '🚫',
};

const logIcon = (operate: string) =>
  operate === TypeEnum.DISPATCH_NOISE ? <i class='icon-monitor icon-jiangzao' aria-hidden='true' /> : iconMap[operate];

const getListEventLog = async params => {
  const data = await listAlertLog(params);
  for (const item of data) {
    item.logIcon = `icon-mc-alarm-${item.operate.toLocaleLowerCase()}`;
    if (item.operate === 'RECOVER' || item.operate === 'RECOVERING') {
      item.logIcon = 'icon-mc-alarm-recovered';
    }
    if (item.operate === 'ABORT_RECOVER') {
      item.logIcon = 'icon-mc-alarm-notice';
    }
    if (item.operate === 'ANOMALY_NOTICE') {
      item.logIcon = 'icon-mc-alarm-notice';
    }
    if (item.operate === 'ACTION' || item.operate === 'ALERT_QOS') {
      item.logIcon = 'icon-mc-alarm-converge';
    }

    if (item.operate === 'CLOSE' || item.operate === 'SYSTEM_CLOSE' || item.operate === 'EVENT_DROP') {
      item.logIcon = 'icon-mc-alarm-closed';
    }

    if (item.is_multiple) {
      item.collapse = true;
      item.expandTime = `${item.begin_time} 至 ${item.time}`;
      item.expand = false;
    } else {
      item.collapse = false;
      item.expand = true;
    }
    item.border = false;
    item.show = true;
    item.expandDate = '';
  }
  return data;
};

export default defineComponent({
  name: 'AlarmRecords',
  props: {
    detail: {
      type: Object as PropType<AlarmDetail>,
      default: () => null,
    },
  },
  emits: {
    relatedEventsTimeRange: (_val: string[]) => true,
  },
  setup(props, { emit }) {
    const { t } = useI18n();
    const loadingRef = useTemplateRef('scrollRef');

    /**
     * 告警类型筛选
     */
    const circulationFilter = shallowRef([
      {
        id: TypeEnum.USER_ACTION,
        name: t('用户操作'),
        icon: iconMap[TypeEnum.USER_ACTION],
      },
      {
        id: TypeEnum.CREATE,
        name: t('告警产生'),
        icon: iconMap[TypeEnum.CREATE],
      },
      {
        id: TypeEnum.CONVERGE,
        name: t('告警收敛'),
        icon: iconMap[TypeEnum.CONVERGE],
      },
      {
        id: TypeEnum.RECOVER,
        name: t('告警恢复'),
        icon: iconMap[TypeEnum.RECOVER],
      },
      {
        id: TypeEnum.RECOVERING,
        name: t('告警恢复中'),
        icon: iconMap[TypeEnum.RECOVERING],
      },
      {
        id: TypeEnum.CLOSE,
        name: t('告警关闭'),
        icon: iconMap[TypeEnum.CLOSE],
      },
      {
        id: TypeEnum.DELAY_RECOVER,
        name: t('延迟恢复'),
        icon: iconMap[TypeEnum.DELAY_RECOVER],
      },
      {
        id: TypeEnum.ABORT_RECOVER,
        name: t('中断恢复'),
        icon: iconMap[TypeEnum.ABORT_RECOVER],
      },
      {
        id: TypeEnum.SYSTEM_RECOVER,
        name: t('系统恢复'),
        icon: iconMap[TypeEnum.SYSTEM_RECOVER],
      },
      {
        id: TypeEnum.SYSTEM_CLOSE,
        name: t('系统关闭'),
        icon: iconMap[TypeEnum.SYSTEM_CLOSE],
      },
      {
        id: TypeEnum.ACK,
        name: t('告警确认'),
        icon: iconMap[TypeEnum.ACK],
      },
      {
        id: TypeEnum.SEVERITY_UP,
        name: t('告警级别调整'),
        icon: iconMap[TypeEnum.SEVERITY_UP],
      },
      {
        id: TypeEnum.ACTION,
        name: t('处理动作'),
        icon: iconMap[TypeEnum.ACTION],
      },
      {
        id: TypeEnum.DISPATCH_NOISE,
        name: t('标记噪声'),
        icon: logIcon(TypeEnum.DISPATCH_NOISE),
      },
      {
        id: TypeEnum.ALERT_QOS,
        name: t('告警流控'),
        icon: iconMap[TypeEnum.ALERT_QOS],
      },
      {
        id: TypeEnum.EVENT_DROP,
        name: t('事件忽略'),
        icon: iconMap[TypeEnum.EVENT_DROP],
      },
    ]);
    /**
     * 告警类型筛选默认选中所有
     */
    const checked = shallowRef(circulationFilter.value.map(item => item.id));
    const oldChecked = shallowRef(circulationFilter.value.map(item => item.id));

    /**
     * @description 告警记录数据列表链接兼容处理
     * @param list
     * @returns
     */
    const listLinkCompatibility = list => {
      return list.map(item => {
        if (item?.router_info) {
          const routerName = item.router_info?.router_name;
          const params = item.router_info?.params;
          if (routerName === 'alarm-shield-detail') {
            return {
              ...item,
              url: `${location.origin}${location.pathname}?bizId=${params?.biz_id}#/trace/alarm-shield/edit/${params?.shield_id}`,
            };
          }
          if (routerName === 'alarm-dispatch') {
            return {
              ...item,
              url: `${location.origin}${location.pathname}?bizId=${params?.biz_id}#/alarm-dispatch?group_id=${params?.group_id}`,
            };
          }
        } else if (item?.url) {
          if (typeof item.url === 'string') {
            const match = item.url.match(/\/alarm-shield-detail\/(\d+)/);
            const id = match?.[1];
            if (id) {
              return {
                ...item,
                url: `${location.origin}${location.pathname}?bizId=${props.detail.bk_biz_id}#/trace/alarm-shield/edit/${id}`,
              };
            }
          }
        }
        return item;
      });
    };

    /**
     * 告警记录数据为空类型
     */
    const emptyType = shallowRef('empty');
    /**
     * 告警记录数据
     */
    const recordData = shallowReactive({
      list: [],
      offset: 0,
      limit: 20,
      loading: false,
      scrollLoading: false,
      defaultClickCollapseIndex: -1,
      isEnd: false,
      lastLogOffset: -1,
    });
    let requestId = 0;
    const recordError = shallowRef(false);
    const recordDataReset = () => {
      ++requestId;
      recordError.value = false;
      recordData.list = [];
      recordData.offset = 0;
      recordData.limit = 20;
      recordData.loading = false;
      recordData.scrollLoading = false;
      recordData.defaultClickCollapseIndex = -1;
      recordData.isEnd = false;
      recordData.lastLogOffset = -1;
    };

    /**
     * @description 获取告警记录数据列表
     * @returns
     */
    const handleGetLogList = async () => {
      if (
        recordData.loading ||
        recordData.scrollLoading ||
        recordError.value ||
        recordData.lastLogOffset === recordData.offset ||
        recordData.isEnd
      )
        return;
      const current = ++requestId;
      const offset = recordData.offset;
      if (recordData.list.length) recordData.scrollLoading = true;
      else recordData.loading = true;
      try {
        const list = await getListEventLog({
          bk_biz_id: props.detail.bk_biz_id,
          id: props.detail.id,
          ...(recordData.list.length ? { offset } : {}),
          limit: recordData.limit,
          operate: checked.value,
        });
        if (current !== requestId) return;
        recordData.list = [...recordData.list, ...listLinkCompatibility(list)];
        recordData.lastLogOffset = offset;
        if (list.length) recordData.offset = list[list.length - 1].offset;
        recordData.isEnd = list.length < recordData.limit;
      } catch {
        if (current === requestId) {
          recordError.value = true;
          emptyType.value = '500';
        }
      } finally {
        if (current === requestId) {
          recordData.scrollLoading = false;
          recordData.loading = false;
        }
      }
    };
    const retryRecords = () => {
      recordError.value = false;
      handleGetLogList();
    };

    /**
     * 告警记录数据为空类型
     */
    const observer = shallowRef<IntersectionObserver>();

    /**
     * @description 告警记录数据列表滚动加载
     */
    const handleScrollLoading = () => {
      observer.value = new IntersectionObserver(entries => {
        for (const entry of entries) {
          if (entry.isIntersecting) {
            if (recordData.list.length && !recordData.isEnd && !recordData.scrollLoading) {
              handleGetLogList();
            }
          }
        }
      });
      if (loadingRef.value) {
        observer.value.observe(loadingRef.value as HTMLDivElement);
      }
    };

    /**
     * @description 跳转告警屏蔽策略详情页
     * @param shieldId
     */
    const handleGotoShieldStrategy = shieldId => {
      const hash = `#/trace/alarm-shield?queryString=${JSON.stringify([{ key: 'id', value: [shieldId] }])}`;
      const url = location.href.replace(location.hash, hash);
      window.open(url, '_blank');
    };

    /**
     * @description 告警记录数据列表折叠前处理
     * @param item
     */
    const beforeCollapseChange = item => {
      const startTime = item.begin_source_timestamp;
      const endTime = item.source_timestamp;
      emit('relatedEventsTimeRange', [startTime, endTime]);
    };

    /**
     * 通知状态弹窗状态
     */
    const noticeStatusDialogState = shallowReactive({
      show: false,
      actionId: '',
    });
    /**
     * @description 通知状态弹窗状态详情处理
     * @param actionId
     */
    const handleNoticeDetail = (actionId: string) => {
      noticeStatusDialogState.show = true;
      noticeStatusDialogState.actionId = actionId;
    };

    const canOpenActionUrl = (url?: null | string) => {
      if (!url || url === 'null') return false;
      // 拦截 https://xxx/null 这类地址
      return !url.includes('null');
    };

    const openLink = (url?: null | string) => {
      if (!canOpenActionUrl(url)) return;
      window.open(url, '_blank');
    };

    /**
     * @description 节点过滤选中项改变处理
     * @param val 选中项
     */
    const handleCheckedChange = (val: (typeof TypeEnum)[keyof typeof TypeEnum][]) => {
      checked.value = val;
      recordDataReset();
      handleGetLogList();
    };

    const handleToggle = (v: boolean) => {
      if (v) {
        oldChecked.value = JSON.parse(JSON.stringify(checked.value));
      } else {
        if (JSON.stringify(checked.value) !== JSON.stringify(oldChecked.value)) {
          handleCheckedChange(checked.value);
        }
      }
    };

    const handleOperation = (type: string) => {
      if (type === 'refresh') {
        recordDataReset();
        handleGetLogList();
      }
    };

    /**
     * @description 告警记录数据列表折叠前处理
     */
    watch(
      () => [props.detail?.id, props.detail?.bk_biz_id],
      async () => {
        if (props.detail) {
          noticeStatusDialogState.show = false;
          noticeStatusDialogState.actionId = '';
          recordDataReset();
          await handleGetLogList();
          nextTick(() => {
            handleScrollLoading();
          });
        }
      },
      { immediate: true }
    );

    /**
     * @description 告警记录数据列表滚动加载卸载
     */
    onUnmounted(() => {
      ++requestId;
      observer.value?.disconnect();
    });

    return {
      recordError,
      retryRecords,
      circulationFilter,
      checked,
      recordData,
      emptyType,
      noticeStatusDialogState,
      handleGotoShieldStrategy,
      beforeCollapseChange,
      handleNoticeDetail,
      canOpenActionUrl,
      openLink,
      handleCheckedChange,
      handleOperation,
      handleToggle,
      t,
    };
  },
  render() {
    const getTitleComponent = item => {
      return (
        <div class='item-title'>
          <span class='item-title-icon'>
            {logIcon(item.operate)}
          </span>
          <span class='item-title-date'>{item.expand ? item.time : item.expandTime}</span>
        </div>
      );
    };
    const getContentComponent = item => {
      let dom = null;
      const convergeDom = () => {
        return item.contents.map((content, i) => {
          const showTip =
            i === item.index &&
            item.source_time &&
            (item.operate === TypeEnum.CREATE ||
              item.operate === TypeEnum.CONVERGE ||
              item.operate === TypeEnum.EVENT_DROP);
          return (
            <span
              key={i}
              class={{
                'tip-dashed': showTip,
              }}
              v-bk-tooltips={{
                placement: 'top',
                content: showTip ? `${this.$t('数据时间')}：${item.source_time}` : '',
                disabled: !showTip,
                allowHTML: false,
              }}
            >
              {content || '--'}
            </span>
          );
        });
      };
      if (item.operate === TypeEnum.ACTION) {
        const parentId = noticeTaskId(item);
        const [text, label, ...suffix] = item.contents.join('').split('$');
        const canOpen = this.canOpenActionUrl(item.url);
        dom = [
          text,
          parentId ? (
            <span class='can-click m0' onClick={() => this.handleNoticeDetail(parentId)}>
              {' '}{this.$t('点击查看明细')}{' '}
            </span>
          ) : label && (
            <span
              class={{ 'can-click': canOpen, m0: true }}
              onClick={canOpen ? () => this.openLink(item.url) : undefined}
            >
              {' '}{label}{' '}
            </span>
          ),
          suffix.join('$'),
        ];
      } else if (item.operate === TypeEnum.DISPATCH_NOISE) {
        dom = convergeDom();
      } else if (item.contents.length === 1) {
        let child = null;
        if (item.operate === 'ANOMALY_NOTICE' && item.shield_type === 'saas_config') {
          child = (
            <span
              class='can-click'
              onClick={() => this.handleGotoShieldStrategy(item.shield_snapshot_id)}
            >
              {this.$t('查看屏蔽策略')}
            </span>
          );
        }
        dom = (
          <span>
            <span
              class={{ 'tip-dashed': item.operate === TypeEnum.CREATE || item.operate === TypeEnum.CONVERGE }}
              v-bk-tooltips={{
                placement: 'top',
                content: item.source_time ? `${this.$t('数据时间')}：${item.source_time}` : '',
                disabled: !item.source_time,
                allowHTML: false,
              }}
              onClick={() => item.is_multiple && this.beforeCollapseChange(item)}
            >
              {item.count > 1
                ? `${this.$t('当前事件流水过多，收敛{count}条。', { count: item.count })}`
                : item.contents[0] || '--'}
            </span>
            {child}
          </span>
        );
      } else if (item.operate === TypeEnum.ACK || item.operate === TypeEnum.USER_ACTION) {
        dom = [
          item.contents[0],
          <span
            key={'alarm-ack'}
            class='alarm-ack'
          >
            {item.contents[1]}
          </span>,
        ];
      } else if (
        item.contents.length > 1 &&
        (item.operate === TypeEnum.CREATE || item.operate === TypeEnum.CONVERGE || item.operate === TypeEnum.EVENT_DROP)
      ) {
        dom = convergeDom();
      }
      if (item.operate === TypeEnum.EVENT_DROP) {
        if (item.count > 1) {
          dom = (
            <span>
              <span
                class='tip-dashed'
                v-bk-tooltips={{
                  placement: 'top',
                  content: item.source_time ? `${this.$t('数据时间')}：${item.source_time}` : '',
                  disabled: !item.source_time,
                  allowHTML: false,
                }}
              >
                {this.$t('低级别事件流水过多，已忽略{count}条。', { count: item.count })}
              </span>
            </span>
          );
        } else {
          dom = convergeDom();
        }
      }
      return (
        <div class='item-content'>
          <div class='item-content-desc'>
            {OperateMap[item.operate]}
            {dom}
          </div>
          <div
            style={{ borderColor: item.border ? '#979BA5' : '#DCDEE5' }}
            class='item-border'
          />
        </div>
      );
    };
    return (
      <div class='alarm-detail-alarm-view-alarm-records'>
        <div class='alarm-records-header'>
          <span class='header-title'>{this.t('节点过滤')}</span>
          <span class='header-options'>
            <Select
              style={'width: 412px;'}
              clearable={false}
              filterable={true}
              modelValue={this.checked}
              multiple={true}
              multiple-mode={'tag'}
              selectedStyle={'checkbox'}
              showSelectAll={true}
              onToggle={v => {
                this.handleToggle(v);
              }}
              onUpdate:modelValue={v => {
                this.checked = v;
              }}
            >
              {{
                default: () =>
                  this.circulationFilter.map(item => (
                    <Select.Option
                      id={item.id}
                      key={item.id}
                      name={typeof item.icon === 'string' ? `${item.icon} ${item.name}` : item.name}
                    >
                      {item.icon} {item.name}
                    </Select.Option>
                  )),
                tag: ({ selected }) => {
                  return this.checked.length === this.circulationFilter.length ? (
                    this.$t('全部')
                  ) : (
                    <span
                      style={'overflow: hidden; text-overflow: ellipsis;'}
                      v-overflow-tips={{
                        placement: 'top',
                      }}
                    >
                      {selected.map(item => item.label).join(',')}
                    </span>
                  );
                },
              }}
            </Select>
          </span>
        </div>
        {this.recordData.loading ? (
          <DetailLoading variant='records' />
        ) : (
          <ul class='log-list'>
            {this.recordData.list.length > 0 ? (
              this.recordData.list.map((item, index) => (
                <li
                  key={index}
                  style={{ display: !item.show ? 'none' : 'flex' }}
                  class='log-list-item'
                >
                  {getTitleComponent(item)}
                  {getContentComponent(item)}
                </li>
              ))
            ) : (
              <EmptyStatus
                type={this.emptyType}
                onOperation={this.handleOperation}
              />
            )}
          </ul>
        )}
        <div
          ref='scrollRef'
          style={{ display: this.recordData.list.length && !this.recordError ? 'flex' : 'none' }}
          class='table-scroll-loading'
        >
          <span>
            {this.recordData.isEnd
              ? this.$t('到底了')
              : this.recordData.scrollLoading
                ? this.$t('正加载更多内容…')
                : ''}
          </span>
        </div>
        {this.recordError && (
          <DetailLoadStatus
            error
            onRetry={this.retryRecords}
          />
        )}
        <NoticeStatusDialog
          actionId={this.noticeStatusDialogState.actionId}
          alarmBizId={this.detail.bk_biz_id}
          show={this.noticeStatusDialogState.show}
          onShowChange={show => {
            this.noticeStatusDialogState.show = show;
          }}
        />
      </div>
    );
  },
});
