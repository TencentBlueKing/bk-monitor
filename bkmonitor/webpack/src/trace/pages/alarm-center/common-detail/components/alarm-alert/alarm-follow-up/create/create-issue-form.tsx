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
import { type PropType, defineComponent, shallowRef, watch } from 'vue';

import { useI18n } from 'vue-i18n';

import ExpectedResolveTimePicker, {
  type ExpectedResolveTimePickerHandle,
} from '../../../../../components/expected-resolve-time-picker/expected-resolve-time-picker';
import { formatCurrentTime, formatUnixTime } from '../../../../../utils/time';
import IssueRemindReceiversField, { type IssueRemindReceiversFieldHandle } from './issue-remind-receivers-field';
import IssueShieldField, {
  type IssueShieldFieldHandle,
  type IssueShieldFormState,
  createDefaultIssueShieldState,
} from './issue-shield-field';

import type { RemindReceiver } from '../composables/use-issue-remind-receivers';
import type {
  CreateIssueFormData,
  CreateIssueShieldPayload,
  FollowUpAlertDetail,
  IssueDimensionCondition,
} from '../types';

import './create-issue-form.scss';

/** 获取默认超时通知提醒人：默认取告警负责人，告警无负责人时兜底当前用户 */
function getDefaultRemindReceivers(alertDetail?: FollowUpAlertDetail | null): RemindReceiver[] {
  const appointees = Array.isArray(alertDetail?.appointee) ? alertDetail.appointee.filter(Boolean) : [];
  if (appointees.length) {
    return Array.from(new Set(appointees)).map(username => ({
      type: 'user',
      id: username,
      display_name: username,
    }));
  }
  const context = window as Window & { user_name?: string; username?: string };
  const username = context.username || context.user_name;
  return username
    ? [
        {
          type: 'user',
          id: username,
          display_name: username,
        },
      ]
    : [];
}

export default defineComponent({
  name: 'CreateIssueForm',
  props: {
    /** 当前告警详情（用于新建 Issue 屏蔽模块展示） */
    alertDetail: {
      type: Object as PropType<FollowUpAlertDetail | null>,
      default: null,
    },
  },
  setup(props) {
    const { t } = useI18n();
    /** 预期解决时间（Unix 秒） */
    const expectedResolveTime = shallowRef<null | number>(null);
    /** 超时通知提醒人 */
    const remindReceivers = shallowRef<RemindReceiver[]>(getDefaultRemindReceivers(props.alertDetail));
    /** 快捷屏蔽表单状态 */
    const shieldState = shallowRef<IssueShieldFormState>(
      createDefaultIssueShieldState(props.alertDetail?.dimensions || [], null, t('告警认领屏蔽'))
    );
    /** 预期解决时间模块实例 */
    let deadlineRef: ExpectedResolveTimePickerHandle | null = null;
    /** 超时通知提醒人模块实例 */
    let remindReceiversRef: IssueRemindReceiversFieldHandle | null = null;
    /** 快捷屏蔽模块实例 */
    let shieldRef: IssueShieldFieldHandle | null = null;

    /** 记录预期解决时间模块实例 */
    function setDeadlineRef(el: unknown) {
      deadlineRef = (el as ExpectedResolveTimePickerHandle | null) ?? null;
    }

    /** 记录超时通知提醒人模块实例 */
    function setRemindReceiversRef(el: unknown) {
      remindReceiversRef = (el as IssueRemindReceiversFieldHandle | null) ?? null;
    }

    /** 记录快捷屏蔽模块实例 */
    function setShieldRef(el: unknown) {
      shieldRef = (el as IssueShieldFieldHandle | null) ?? null;
    }

    // 屏蔽结束时间默认跟随 Issue 预期解决时间；用户手动调整后保持独立
    function syncAutoShieldEndTime(value: null | number = expectedResolveTime.value) {
      if (shieldState.value.end_time_manual) return;
      if (shieldState.value.end_time === value) return;
      shieldState.value = {
        ...shieldState.value,
        end_time: value,
      };
    }

    watch(expectedResolveTime, value => {
      syncAutoShieldEndTime(value);
    });

    /** 校验新建 Issue 表单 */
    function validate() {
      const deadlineValid = deadlineRef?.validate() ?? false;
      if (!deadlineValid) return false;
      syncAutoShieldEndTime();
      return shieldRef?.validate?.(shieldState.value) ?? true;
    }

    /** 重置新建 Issue 表单 */
    function reset() {
      if (deadlineRef) {
        deadlineRef.reset();
      } else {
        expectedResolveTime.value = null;
      }
      remindReceivers.value = getDefaultRemindReceivers(props.alertDetail);
      remindReceiversRef?.reset();
      shieldState.value = createDefaultIssueShieldState(
        props.alertDetail?.dimensions || [],
        expectedResolveTime.value,
        t('告警认领屏蔽')
      );
      shieldRef?.reset();
    }

    /** 构造快捷屏蔽请求体（对齐 create_from_alert 的 shield 字段契约） */
    function buildShieldPayload(): CreateIssueShieldPayload {
      const shield = shieldState.value;
      if (!shield.enabled) {
        return { enabled: false };
      }

      const selectedKeys = shield.dimension_keys || [];
      const dimensionMap = new Map((props.alertDetail?.dimensions || []).map(item => [String(item.key), item]));
      const dimensionConditions = selectedKeys.reduce<IssueDimensionCondition[]>((result, key) => {
        const item = dimensionMap.get(String(key));
        if (!item?.key) return result;
        const value = item.value === null || item.value === undefined ? '' : String(item.value);
        if (!value.trim()) return result;
        result.push({
          condition: 'and',
          key: String(item.key),
          method: 'eq',
          value: [value],
        });
        return result;
      }, []);

      const endTimestamp = shield.end_time ?? expectedResolveTime.value;
      const payload: CreateIssueShieldPayload = {
        enabled: true,
        begin_time: formatCurrentTime('YYYY-MM-DD HH:mm:ss'),
        end_time: endTimestamp ? formatUnixTime(endTimestamp, 'YYYY-MM-DD HH:mm:ss') : '',
        description: shield.description,
        cycle_config: {
          type: 1,
          week_list: [],
          day_list: [],
          begin_time: '',
          end_time: '',
        },
        shield_notice: false,
        notice_config: {},
      };

      if (!selectedKeys.length) {
        // 用户移除全部维度：保留空维度键列表，表示仅按策略匹配
        payload.dimension_keys = [];
        return payload;
      }

      if (dimensionConditions.length === selectedKeys.length) {
        payload.dimension_conditions = dimensionConditions;
        return payload;
      }

      // 维度值缺失或未匹配到告警维度时，回退到保留维度键由后端按告警维度解析
      payload.dimension_keys = selectedKeys.map(String);
      return payload;
    }

    /** 获取新建 Issue 表单提交数据 */
    function getFormData(): CreateIssueFormData {
      return {
        expected_resolve_time: expectedResolveTime.value,
        remind_receivers: remindReceivers.value.map(item => ({
          type: item.type,
          id: item.id,
          display_name: item.display_name || String(item.id),
        })),
        shield: buildShieldPayload(),
      };
    }

    /** 获取表单语义标识，用于判断失败重试是否为同一表单配置 */
    function getRequestKey(): string {
      const shield = shieldState.value;
      return JSON.stringify({
        deadline: deadlineRef?.getRequestKey?.() ?? '',
        remindReceivers: remindReceivers.value.map(item => ({ id: item.id, type: item.type })),
        shield: {
          description: shield.description,
          dimensionKeys: shield.dimension_keys,
          enabled: shield.enabled,
          endTime: shield.end_time_manual ? shield.end_time : 'follow-expected',
          endTimeManual: shield.end_time_manual,
        },
      });
    }

    return {
      t,
      expectedResolveTime,
      remindReceivers,
      shieldState,
      setDeadlineRef,
      setRemindReceiversRef,
      setShieldRef,
      validate,
      getFormData,
      getRequestKey,
      reset,
    };
  },
  render() {
    return (
      <div class='create-issue-form'>
        <ExpectedResolveTimePicker
          ref={this.setDeadlineRef}
          v-model={this.expectedResolveTime}
        />
        <IssueRemindReceiversField
          ref={this.setRemindReceiversRef}
          v-model={this.remindReceivers}
        />
        <IssueShieldField
          ref={this.setShieldRef}
          v-model={this.shieldState}
          alertDetail={this.alertDetail}
        />
      </div>
    );
  },
});
