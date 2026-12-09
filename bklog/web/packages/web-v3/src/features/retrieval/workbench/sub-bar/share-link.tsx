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


import { useApplicationStore } from '@/app/state/domains/application-store';
import { useRetrieveStore } from '@/app/state/domains/retrieve-store';


import { Input as TInput } from 'tdesign-vue-next';

import { Radio as TRadio } from 'tdesign-vue-next';

import { Button as TButton } from 'tdesign-vue-next';
import { ServicesInstance } from '@/platform/services';
import { asDictionary } from '@/shared/utils/typed-record';

import { computed, defineComponent, Ref, ref } from 'vue';


import { messageError } from '@/shared/lib/message';
import { copyMessage } from '@/shared/lib/util';
import BklogPopover from '@/shared/ui/bklog-popover/index';
import { TimeRangeType } from '@/shared/ui/time-range/time-range';
import { handleTransformToTimestamp } from '@/shared/ui/time-range/utils';
import useLocale from '@/shared/composables/use-locale';

import dayjs from 'dayjs';
import { useRoute } from 'vue-router';

import './share-link.scss';
export default defineComponent({
  setup() {
    const store = useApplicationStore();
    const route = useRoute();
    const { t } = useLocale();

    const timezone = computed(() => store.indexItem.timezone);
    const timeRange = computed(() => store.indexItem.datePickerValue);
    const format = computed(() => store.retrieveParams.format);
    const startTime = computed(() => store.retrieveParams.start_time);
    const endTime = computed(() => store.retrieveParams.end_time);

    const expireTime = ref('1m');
    const expireTimeList = ref([
      { id: '1d', name: '1天' },
      { id: '1w', name: '1周' },
      { id: '1m', name: '1月' },
    ]);
    const link = ref('');

    const formatTimeRange: Ref<TimeRangeType> = ref([
      store.retrieveParams.start_time,
      store.retrieveParams.end_time,
    ]);
    const timeValueType = ref('static');
    let isDatePickerChange = false;

    const handleTimeValueTypeChange = (value: string) => {
      timeValueType.value = value;

      if (value === 'static') {
        formatTimeRange.value = [startTime.value, endTime.value];
      }

      if (value === 'dynamic') {
        formatTimeRange.value = [timeRange.value[0], timeRange.value[1]];
      }
    };

    handleTimeValueTypeChange(timeValueType.value);

    const placeholder = computed(() => {
      if (timeValueType.value === 'static') {
        return `"?start_time=${dayjs(formatTimeRange.value[0]).format(format.value)}&end_time=${dayjs(formatTimeRange.value[1]).format(format.value)}"`;
      }

      return `"?start_time=${formatTimeRange.value[0]}&end_time=${formatTimeRange.value[1]}"`;
    });

    const getExpireEndTime = (expire: string) => {
      // expire = '1d' | '1w' | '1m' | '\d+(d|w|m)'
      const match = expire.match(/^(\d+)([dw]|m)$/);
      if (!match) return dayjs().add(1, 'day').unix();

      const num = parseInt(match[1], 10);
      const unit = match[2];

      let duration;
      switch (unit) {
        case 'd':
          duration = num * 24 * 60 * 60 * 1000; // days to milliseconds
          break;
        case 'w':
          duration = num * 7 * 24 * 60 * 60 * 1000; // weeks to milliseconds
          break;
        case 'm':
          duration = num * 30 * 24 * 60 * 60 * 1000; // months to milliseconds
          break;
        default:
          return num * 24 * 60 * 60 * 1000;
      }

      return dayjs().add(duration, 'millisecond').unix();
    };

    const handleShareLinkClick = () => {
      const result = handleTransformToTimestamp(formatTimeRange.value, format.value);
      const params = {
        route: {
          name: route.name,
          path: route.path,
          params: { ...route.params },
          query: {
            ...route.query,
            start_time: formatTimeRange.value[0],
            end_time: formatTimeRange.value[1],
            timezone: timezone.value,
            format: format.value,
          },
        },
        store: {
          storage: store.storage,
          indexItem: {
            ...store.indexItem,
            items: [],
            datePickerValue: formatTimeRange.value,
          },

          catchFieldCustomConfig: useRetrieveStore().$state.catchFieldCustomConfig,
        },
      };

      ServicesInstance.retrieve.createOrUpdateToken({
          data: {
            type: 'search',
            expire_time: getExpireEndTime(expireTime.value), // 默认1天
            expire_period: expireTime.value,
            lock_search: false,
            start_time: result[0],
            end_time: result[1],
            timezone: timezone.value,
            default_time_range: timeRange.value,
            space_uid: store.spaceUid,
            data: params,
          },
        })
        .then(resp => {
          if (resp.result) {
            link.value = `${window.location.origin}/#/share/${resp.data.token}`;
            copyMessage(link.value, '复制成功！');
            return;
          }

          messageError(resp.message || t('生成链接失败，请稍后重试'));
        })
        .catch(err => {
          messageError(err.message || t('生成链接失败，请稍后重试'));
          console.error(err);
        });
    };

    const beforePopoverHide = (e: MouseEvent) => {
      if (isDatePickerChange) {
        isDatePickerChange = false;
        return false;
      }

      return !(e.target as HTMLElement).closest('.bklog-v3-select-popover');
    };

    const beforeShow = () => {
      handleTimeValueTypeChange(timeValueType.value);
      return true;
    };

    /**
     * 处理链接有效期变化
     * @param val 链接有效期
     */
    const handleExpireTimeChange = (val: string) => {
      // val = '1d' | '1w' | '1m' | '\d+(d|w|m)'
      expireTime.value = val;
    };

    const handleCustomExpireTimeChange = (val: string) => {
      // 处理自定义链接有效期变化
      // val = '\d+(d|w|m)'
      if (/^\d+(d|w|m)$/.test(val)) {
        const customNum = parseInt(val.slice(0, -1), 10);
        const customUnit = val.slice(-1);
        const validUnits = asDictionary({
          d: 1,
          w: 7,
          m: 30,
        });
        const count = validUnits[customUnit] * customNum;
        if (count > 90) {
          messageError(t('链接有效期不能超过90天，请重新输入'));
          return;
        }

        if (!expireTimeList.value.some(item => item.id === val)) {
          expireTimeList.value.push({ id: val, name: val });
        }
        handleExpireTimeChange(val);
      } else {
        messageError(t('链接有效期格式错误，请输入数字和单位[{number}d|w|m]'));
      }
    };

    const getContentView = () => {
      return (
        <div class='bklog-share-panel'>
          <div class='bklog-share-title'>
            <span class='bklog-icon bklog-share'></span>
            <span style='margin-left: 6px;'>{t('临时分享')}</span>
          </div>
          {/* <div style='display: flex; align-items: center; margin-bottom: 10px;'>
            <span>{t('时间设置')}：</span>
            <TimeRange
              timezone={timezone.value}
              value={timeRange.value}
              on-change={handleTimeRangeChange}
              on-timezone-change={handleTimezoneChange}
              on-format-change={handleFormatChange}
            ></TimeRange>
          </div> */}
          <div class='bklog-share-row'>
            <span class='bklog-share-label'>{t('时间格式')}：</span>
            <div class='bklog-share-field'>
              <div class='bklog-share-option'>
                <TRadio
                  data-bklog-density='compact'
                  checked={timeValueType.value === 'static'}
                  onChange={(val: unknown) => val && handleTimeValueTypeChange('static')}
                >
                  {t('静态时间')}
                </TRadio>
                <span class='bklog-share-caption'>
                  {t('会将时间转换为时间戳，按照访问人的时间进行载入')}
                </span>
              </div>
              <div class='bklog-share-option'>
                <TRadio
                  data-bklog-density='compact'
                  checked={timeValueType.value === 'dynamic'}
                  onChange={(val: unknown) => val && handleTimeValueTypeChange('dynamic')}
                >
                  {t('动态时间')}
                </TRadio>
                <span class='bklog-share-caption'>
                  {t('会将近 xxx 这种时间保留，按照访问人的近 xxx 时间进行载入')}
                </span>
              </div>
            </div>
          </div>
          <div class='bklog-share-row'>
            <span class='bklog-share-label'>{t('时间示例')}：</span>
            <span class='bklog-share-example'>{placeholder.value}</span>
          </div>

          <div class='bklog-share-row bklog-share-row--control'>
            <span class='bklog-share-label'>{t('链接有效期')}:</span>
            <bk-select
              class='bklog-share-expire'
              ext-popover-cls='bklog-v3-select-popover'
              value={expireTime.value}
              onChange={handleExpireTimeChange}
              v-slots={{
                default: () => expireTimeList.value.map(item => (
                  <bk-option
                    id={item.id}
                    key={item.id}
                    name={item.name}
                  >
                    {item.name}
                  </bk-option>
                )),
                extension: () => (
                  <label class='bklog-select-panel-footer bklog-share-expire-custom'>
                    <span>{t('自定义')}:</span>
                    <TInput
                      class='bklog-share-expire-input'
                      placeholder='{number}d|w|m'
                      size='small'
                      onEnter={(value, { e }) => {
                        e.stopPropagation();
                        handleCustomExpireTimeChange(String(value));
                      }}
                    />
                  </label>
                ),
              }}
            />
          </div>

          <div style='display: flex; width: 100%; margin-top: 12px;'>
            <TInput
              placeholder={`{SITE_URL}/share/{LINK_ID}`}
              readonly={true}
              value={link.value}
            ></TInput>
            <TButton
              class='bklog-share-copy-btn'
              theme='primary'
              onClick={handleShareLinkClick}
            >
              {t('生成并复制链接')}
            </TButton>
          </div>
        </div>
      );
    };
    return () => {
      return (
        <BklogPopover
          class='bklog-v3-select-popover-share'
          beforeHide={beforePopoverHide}
          options={{ appendTo: document.body, hideOnClick: false, theme: 'bklog-basic-light', onShow: beforeShow } as any}
          trigger='click'
          v-slots={{ content: getContentView }}
        >
          <span
            class='bklog-icon bklog-share'
            v-log-tooltip={t('分享')}
          ></span>
          <span
            style='margin-left: 6px;'
            class='popover-share-text'
          >
            {t('分享')}
          </span>
        </BklogPopover>
      );
    };
  },
});
