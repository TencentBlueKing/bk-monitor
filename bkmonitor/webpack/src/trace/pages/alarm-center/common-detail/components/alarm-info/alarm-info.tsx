/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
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
import { type PropType, computed, defineComponent, shallowRef } from 'vue';

import { Dialog, Message } from 'bkui-vue';
import dayjs from 'dayjs';
import { toCollectDetail, toPerformanceDetail } from 'fta-solutions/common/go-link';
import { copyText, xssFilter } from 'monitor-common/utils';
import { ETagsType } from 'monitor-common/utils/biz';
import { TabEnum as CollectorTabEnum } from 'monitor-pc/pages/collector-config/collector-detail/typings/detail';
import { storeToRefs } from 'pinia';
import { useI18n } from 'vue-i18n';
import VueJsonPretty from 'vue-json-pretty';

import {
  AlertTargetType,
  getDimensionDisplayValue,
  getDimensionSceneLinks,
  getTargetJumpUrl,
  isTargetDimension,
} from '../../../utils/dimension-scene-links';
import { useAlarmCenterDetailStoreContext } from '../../composables/use-alarm-center-detail-context';
import { DetailLoadStatus } from '../../detail-loading';

import type { AlarmDetail, AlertActionOverview, IDimension } from '../../../typings';

import './alarm-info.scss';

export default defineComponent({
  name: 'AlarmInfo',
  props: {
    data: {
      type: Object as PropType<AlarmDetail>,
      default: () => ({}),
    },
    alertActionOverview: {
      type: Object as PropType<AlertActionOverview>,
      default: () => ({}),
    },
    readonly: Boolean,
    statusLoading: Boolean,
    statusError: Boolean,
  },
  emits: ['statusRetry', 'manualProcess', 'alarmDispatch', 'alarmStatusDetailShow'],
  setup(props, { emit }) {
    const { t } = useI18n();
    const { bizItem, loading, timeRange } = storeToRefs(useAlarmCenterDetailStoreContext());
    const bizIdName = computed(() =>
      bizItem.value?.space_type_id === ETagsType.BKCC
        ? `#${bizItem.value?.id}`
        : bizItem.value?.space_id || bizItem.value?.space_code || ''
    );
    const cloudIdMap = ['bk_target_cloud_id', 'bk_cloud_id'];
    const ipMap = [
      'bk_target_ip',
      'ip',
      'bk_host_id',
      'tags.bk_collect_config_id', // 采集配置ID
      'bk_collect_config_id', // 采集配置ID
    ];

    /** 关联信息弹窗 */
    const relationDialogShow = shallowRef(false);
    /** 关联信息值 */
    const relationInfo = shallowRef(null);

    const handleStatusString = computed(() => {
      const total = props.alertActionOverview?.count;
      if (!total) return '--';

      // 定义需要统计的状态及其初始计数
      const statusKeys = ['success', 'failure', 'partial_failure'];
      const statusCounts = Object.fromEntries(statusKeys.map(key => [key, 0]));

      // 遍历 children 数组，更新对应状态的计数
      const children = props.alertActionOverview?.children || [];
      for (const item of children) {
        if (statusKeys.includes(item.id)) {
          statusCounts[item.id] = item.count;
        }
      }

      // 生成每种状态的描述字符串数组
      const statusDescriptions = statusKeys
        .map(key => {
          const count = statusCounts[key];
          if (count) {
            const statusText = {
              success: '次成功',
              failure: '次失败',
              partial_failure: '次部分失败',
            }[key];
            return t(`{0}${statusText}`, [count]);
          }
          return null;
        })
        .filter(description => description !== null);
      // 拼接所有状态描述字符串
      const details = statusDescriptions.join(', ');

      // 生成最终的状态字符串
      return `${t(' {0} 次', [total])}(${details})`;
    });

    /** 维度列表 */
    const filterDimensions = computed(() => {
      return props.data?.dimensions?.filter(item => !(cloudIdMap.includes(item.key) && item.value === 0));
    });

    /* bk_collect_config_id */
    const bkCollectConfigId = computed(() => {
      const labels = props.data?.extra_info?.strategy?.labels || [];
      const need = labels.some(item => ['集成内置', 'Datalink BuiltIn'].includes(item));
      return need
        ? props.data?.dimensions?.find(
            item => item.key === 'bk_collect_config_id' || item.key === 'tags.bk_collect_config_id'
          )?.value
        : '';
    });

    const sceneLinkContext = computed(() => {
      const range = timeRange.value;
      const linkTimeRange =
        Array.isArray(range) && typeof range[0] === 'number' && typeof range[1] === 'number'
          ? ([range[0], range[1]] as [number, number])
          : undefined;
      const targetDim = props.data?.dimensions?.find(item => isTargetDimension(item.key));
      return {
        bizId: props.data?.bk_biz_id || (window.cc_biz_id as number),
        dimensions: props.data?.dimensions || [],
        targetType: props.data?.target_type || '',
        target: String(targetDim?.value ?? ''),
        timeRange: linkTimeRange,
      };
    });

    const isDimensionClickable = (item: IDimension) => {
      if (props.readonly) return false;
      if (ipMap.includes(item.key)) return true;
      if (!isTargetDimension(item.key)) return false;
      return sceneLinkContext.value.targetType === AlertTargetType.HOST || !!getTargetJumpUrl(sceneLinkContext.value);
    };

    /** 渲染维度信息列表 */
    const renderDimensionsInfo = () => {
      return filterDimensions.value?.length
        ? filterDimensions.value?.map(item => {
            const sceneLinks = props.readonly ? [] : getDimensionSceneLinks(item, sceneLinkContext.value);
            const clickable = isDimensionClickable(item);
            return (
              <span
                key={item.display_key}
                class='dimensions-item'
                onClick={() => handleDimensionClick(item)}
              >
                <span class='name'>{item.display_key}</span>
                <span class='eq'>=</span>
                <span class='content-wrap'>
                  <span class={['content', { 'info-check': clickable }]}>{getDimensionDisplayValue(item)}</span>
                  {sceneLinks.map(link => (
                    <span
                      key={link.alias}
                      class='value-jump-link'
                      onClick={event => handleSceneLinkClick(event, link.url)}
                    >
                      <span class='jump-link-label'>{link.alias}</span>
                      <i class='icon-monitor icon-mc-goto' />
                    </span>
                  ))}
                </span>
              </span>
            );
          })
        : '--';
    };

    const handleSceneLinkClick = (event: MouseEvent, url: string) => {
      event.stopPropagation();
      if (!url) return;
      window.open(url, '_blank');
    };

    const handleHostTargetJump = () => {
      const { bk_biz_id: bizId, bk_host_id: hostId } = props.data || {};
      if (hostId) {
        toPerformanceDetail(bizId, String(hostId));
        return;
      }
      const target = sceneLinkContext.value.target;
      if (!target) return;
      const [ip, cloudId = '0'] = target.split('|');
      if (!ip) return;
      toPerformanceDetail(bizId, `${ip}-${cloudId}`);
    };

    const handleDimensionClick = (item: IDimension) => {
      if (props.readonly) return;
      if (isTargetDimension(item.key)) {
        if (sceneLinkContext.value.targetType === AlertTargetType.HOST) {
          handleHostTargetJump();
          return;
        }
        const url = getTargetJumpUrl(sceneLinkContext.value);
        if (url) window.open(url, '_blank');
        return;
      }
      handleToPerformance(item);
    };

    /** 主机 / 采集配置跳转 */
    const handleToPerformance = (item: IDimension) => {
      if (!ipMap.includes(item.key)) return;
      switch (item.key) {
        case 'bk_host_id':
          toPerformanceDetail(props.data?.bk_biz_id, String(item.value));
          break;
        case 'bk_collect_config_id':
        case 'tags.bk_collect_config_id':
          toCollectDetail(props.data?.bk_biz_id, String(item.value));
          break;
        default: {
          const cloudIdItem = props.data?.dimensions.find(dim => cloudIdMap.includes(dim.key));
          if (!cloudIdItem) return;
          toPerformanceDetail(props.data?.bk_biz_id, `${item.value}-${cloudIdItem.value}`);
          break;
        }
      }
    };

    /** 基础信息 */
    const basicInfoForm = computed(() => [
      [
        { title: t('所属空间'), text: bizItem.value ? `${bizItem.value?.text} (${bizIdName.value})` : '--' },
        {
          title: t('告警状态'),
          content: renderAlarmStatus,
        },
      ],
      [
        {
          title: t('异常时间'),
          text: dayjs.tz(props.data?.first_anomaly_time * 1000).format('YYYY-MM-DD HH:mm:ss'),
          timeZone: dayjs.tz(props.data?.first_anomaly_time * 1000).format('Z'),
        },
        { title: t('处理阶段'), content: renderCurrentStage },
      ],
      [
        {
          title: t('告警产生'),
          text: dayjs.tz(props.data?.create_time * 1000).format('YYYY-MM-DD HH:mm:ss'),
          timeZone: dayjs.tz(props.data?.create_time * 1000).format('Z'),
        },
        {
          title: t('负责人'),
          extCls: 'flex-wrap',
          content: () =>
            props.data?.appointee?.length
              ? props.data?.appointee.map((v, index, arr) => [
                  <bk-user-display-name
                    key={v}
                    user-id={v}
                  />,
                  index !== arr.length - 1 ? <span key={`${v}-${index}`}>{','}</span> : null,
                ])
              : '--',
        },
      ],
      [
        { title: t('持续时间'), text: props.data?.duration },
        { title: t('关注人'), content: getFollowerInfo },
      ],
      [{ title: t('关联信息'), content: getRelationInfo }],
    ]);

    // 关联日志的渲染方式
    const handleRelationInfoDialog = value => {
      relationDialogShow.value = true;
      relationInfo.value = value;
    };

    /** 展示关联信息 */
    const getRelationInfo = () => {
      const relationInfo = props.data?.relation_info;

      if (!relationInfo?.trim()) return '--';

      try {
        const parsedInfo = JSON.parse(relationInfo);
        return (
          <span
            class='relation-log-btn'
            onClick={() => handleRelationInfoDialog(parsedInfo)}
          >
            <span class='icon-monitor icon-guanlian relation-log-icon' /> {t('关联日志')}
          </span>
        );
      } catch {
        return relationInfo;
      }
    };

    /** 复制关联信息 */
    const handleCopyRelationInfo = () => {
      let success = true;
      copyText(JSON.stringify(relationInfo.value, null, 4), msg => {
        Message({
          message: msg,
          theme: 'error',
        });
        success = false;
        return;
      });
      if (success) {
        Message({
          message: t('复制成功'),
          theme: 'success',
        });
      }
    };

    const handleAlarmStatusDetailShow = () => {
      emit('alarmStatusDetailShow');
    };

    /** 告警状态 */
    function renderAlarmStatus() {
      if (props.statusLoading)
        return (
          <span
            style={{ display: 'inline-block', width: '144px', height: '12px' }}
            class='skeleton-element'
          />
        );
      if (props.statusError)
        return (
          <DetailLoadStatus
            error
            onRetry={() => emit('statusRetry')}
          />
        );
      return (
        <div class='alarm-status'>
          <span class='total'>{handleStatusString.value}</span>
          {handleStatusString.value !== '--' && (
            <span
              class='operate-btn'
              onClick={handleAlarmStatusDetailShow}
            >
              <i class='icon-monitor icon-xiangqing1' />
              {t('详情')}
            </span>
          )}
        </div>
      );
    }

    /** 处理阶段 */
    function renderCurrentStage() {
      return (
        <span>
          {props.data?.stage_display || '--'}
          {!props.readonly && [
            <span
              key='manual-process'
              onClick={() => emit('manualProcess')}
            >
              <span class='operate-btn'>
                <i class='icon-monitor icon-chuli' />
                {t('手动处理')}
              </span>
            </span>,
            <span
              key='manual-dispatch'
              onClick={() => emit('alarmDispatch')}
            >
              <span class='alarm-dispatch'>
                <span class='operate-btn'>
                  <i class='icon-monitor icon-fenpai' />
                  {t('告警分派')}
                </span>
              </span>
            </span>,
          ]}
        </span>
      );
    }

    /* 关注人 */
    function getFollowerInfo() {
      return (
        <span class='follower-info'>
          {props.data?.follower?.length
            ? props.data?.follower.map((v, index, arr) => [
                <bk-user-display-name
                  key={v}
                  user-id={v}
                />,
                index !== arr.length - 1 ? <span key={`${v}-${index}`}>{','}</span> : null,
              ])
            : '--'}
          {!!props.data?.follower?.length && !!bkCollectConfigId.value && (
            <span
              class='fenxiang-btn'
              onClick={handleToCollectDetail}
            >
              <span>{t('变更')}</span>
              <span class='icon-monitor icon-fenxiang' />
            </span>
          )}
        </span>
      );
    }

    function handleToCollectDetail() {
      window.open(
        `${location.origin}${location.pathname}?bizId=${props.data?.bk_biz_id}#/collect-config/detail/${bkCollectConfigId.value}?tab=${CollectorTabEnum.TargetDetail}`
      );
    }

    return {
      loading,
      renderDimensionsInfo,
      basicInfoForm,
      relationDialogShow,
      relationInfo,
      handleCopyRelationInfo,
    };
  },
  render() {
    return (
      <div class='alarm-center-detail-alarm-info'>
        <div class='block-title'>维度信息</div>
        <div class='dimension-info'>
          {this.loading && !this.data?.id ? <div class='skeleton-element' /> : this.renderDimensionsInfo()}
        </div>
        <div class='block-title'>基础信息</div>
        <div class='basic-info'>
          {this.basicInfoForm.map((item, index) => (
            <div
              key={index}
              class='basic-info-form-item'
            >
              {item.map((item, ind) => (
                <div
                  key={ind}
                  class={['item-col', item.extCls]}
                >
                  <div class='item-label'>{item.title}：</div>
                  {this.loading && !this.data?.id ? (
                    <div
                      style={{ width: `${[96, 140, 112, 80][(index + ind) % 4]}px` }}
                      class='item-content skeleton-element'
                    />
                  ) : item.content ? (
                    <div class='item-content'>{item.content()}</div>
                  ) : (
                    <div class='item-content'>
                      {item.text}
                      {item.timeZone ? <span class='item-time-zone'>{item.timeZone}</span> : undefined}
                      {item.icon ? (
                        <span
                          class={['icon-monitor', item.icon]}
                          v-bk-tooltips={{ content: item.iconTip, allowHTML: false }}
                          on-click={item.click ? item.click : false}
                        >
                          <span class='icon-title'>{item?.iconText || ''}</span>
                        </span>
                      ) : undefined}
                    </div>
                  )}
                </div>
              ))}
            </div>
          ))}
        </div>

        <Dialog
          width='960'
          class='event-relation-dialog'
          v-model:isShow={this.relationDialogShow}
          v-slots={{
            default: () => (
              <div class='json-view-content'>
                <i
                  class='icon-monitor icon-mc-copy'
                  v-bk-tooltips={{ content: this.$t('复制') }}
                  onClick={this.handleCopyRelationInfo}
                />
                <VueJsonPretty
                  v-slots={{
                    renderNodeValue: ({ node, defaultValue }) => {
                      if (node.content?.startsWith?.('http')) {
                        return (
                          <a
                            class='vjs-value vjs-value-string'
                            href={xssFilter(node.content)}
                            rel='noopener noreferrer'
                            target='_blank'
                          >
                            "{xssFilter(node.content)}"
                          </a>
                        );
                      }
                      return defaultValue;
                    },
                  }}
                  collapsedOnClickBrackets={false}
                  data={this.relationInfo}
                  deep={5}
                  showIcon
                />
              </div>
            ),
          }}
          cancelText={this.$t('关闭')}
          footerAlign='right'
          title={this.$t('关联日志')}
        />
      </div>
    );
  },
});
