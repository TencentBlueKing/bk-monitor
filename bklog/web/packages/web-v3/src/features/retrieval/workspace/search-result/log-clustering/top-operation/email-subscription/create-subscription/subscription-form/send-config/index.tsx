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


import { LogFormField } from '@/shared/ui/form/feedback';
import { assertValidForm } from '@/shared/ui/form/validate';
import { useApplicationStore } from '@/app/state/domains/application-store';
import { DatePicker as TDatePicker, Input as TInput, Popup as TPopup, TimePicker as TTimePicker } from 'tdesign-vue-next';

import { RadioGroup as TRadioGroup, RadioButton as TRadioButton, Checkbox as TCheckbox, Radio as TRadio } from 'tdesign-vue-next';

import { MessagePlugin as TDesignMessage } from 'tdesign-vue-next';
import { ServicesInstance } from '@/platform/services';
import { asDictionary } from '@/shared/utils/typed-record';
import BkUserSelector from '@/shared/ui/user-selector/legacy-contract';
import { defineComponent, ref, onMounted, nextTick, watch } from 'vue';

import useLocale from '@/shared/composables/use-locale';

import dayjs from 'dayjs';

import { type VariableList } from '@/features/reporting/services/new-report';
import './index.scss';

export default defineComponent({
  name: 'SendConfig',
  components: {
    BkUserSelector,
  },
  props: {
    mode: {
      type: String,
      default: 'edit',
    },
    indexId: {
      type: String,
      require: true,
    },
    scenario: {
      type: String,
      default: 'clustering',
    },
  },
  setup(props, { expose }) {
    const { t } = useLocale();
    const store = useApplicationStore();

    const formRef = ref<any>(null);
    const variableTableData = ref<VariableList>([]);
    const isIncludeWeekend = ref(true);
    const frequencyHourVisible = ref(false);
    const customHourInput = ref('');
    const formData = ref({
      scenario: 'clustering',
      name: '',
      start_time: 0 as number | null,
      end_time: 0 as number | null,
      // 给他人/自己 订阅 。self, others 仅自己/给他人
      subscriber_type: 'self',
      // 这里不可以直接对组件赋值，不然最后会带上不必要的参数。
      frequency: {
        type: 5,
        hour: 0.5,
        run_time: '',
        week_list: [],
        day_list: [],
      },
      channels: [
        {
          is_enabled: true,
          subscribers: [],
          channel_name: 'user',
        },
        {
          is_enabled: false,
          subscribers: [],
          send_text: '',
          channel_name: 'email',
        },
        {
          is_enabled: false,
          subscribers: [],
          channel_name: 'wxbot',
        },
      ] as any[],
      timerange: [] as unknown as [string, string],
    });
    /** 针对 订阅人 一项进行特殊的校验异常提醒。因为该项内容有三个输入框要分别处理。 */
    const errorTips = ref({
      user: {
        message: '',
        defaultMessage: t('内部邮件不可为空'),
        isShow: false,
      },
      email: {
        message: '',
        defaultMessage: t('外部邮件不可为空'),
        isShow: false,
      },
      wxbot: {
        message: '',
        defaultMessage: t('企业微信群不可为空'),
        isShow: false,
      },
    });
    /** 订阅人 项相关变量。这里会监听该变量变化动态修改 formData 中 channels 。 */
    const subscriberInput = ref({
      user: [],
      email: '',
      wxbot: '',
    });
    /** 任务有效期，视图绑定用。 */
    const timerange = ref({
      start: '',
      end: '',
    });

    /** 发送频率相关。该对象最后会把该对象数据copy到 formData 上，因为其中 run_time 的日期格式不同导致 日期组件 报异常，所以这里单独抽出整个对象。 */
    const frequency = ref({
      type: 5,
      hour: 0.5,
      run_time: dayjs().format('HH:mm:ss'),
      only_once_run_time: dayjs().format('YYYY-MM-DD HH:mm:ss'),
      week_list: [],
      day_list: [],
    });
    const emailRegex =
      /^(([^<>()[\]\\.,;:\s@"]+(\.[^<>()[\]\\.,;:\s@"]+)*)|.(".+"))@((\[[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}\])|(([a-zA-Z\-0-9]+\.)+[a-zA-Z]{2,}))$/;

    const rules = {
      frequency: [
        {
          validator: () => {
            switch (formData.value.frequency.type) {
              case FrequencyType.weekly:
                return frequency.value.week_list.length > 0;
              case FrequencyType.monthly:
                return frequency.value.day_list.length > 0;
              default:
                return true;
            }
          },
          message: t('必填项'),
          trigger: 'change',
        },
      ],
      channels: [
        {
          validator: () => {
            if (formData.value.subscriber_type === 'self') return true;
            const enabledList = formData.value.channels.filter(item => item.is_enabled);
            if (enabledList.length === 0) {
              // 提醒用户，三个输入框都没有选中，必须选中一个。
              Object.keys(errorTips.value).forEach(key => {
                errorTips.value[key].message = t('请至少选择一种订阅方式');
                errorTips.value[key].isShow = true;
              });
              return false;
            }
            Object.keys(errorTips.value).forEach(key => {
              errorTips.value[key].isShow = false;
            });

            if (enabledList.length === 0) return false;
            const subscriberList = enabledList.filter(item => item.subscribers.length);

            let isInvalid = false;
            // 选中了，但是输入框没有添加任何订阅内容，将选中的输入框都显示提示。
            enabledList.forEach(item => {
              if (!item.subscribers.length) {
                errorTips.value[item.channel_name].message = errorTips.value[item.channel_name].defaultMessage;
                errorTips.value[item.channel_name].isShow = true;
                isInvalid = true;
              } else {
                if (item.channel_name === 'email') {
                  // 需要对邮箱格式校验
                  item.subscribers.forEach((subscriber: { id: any; }) => {
                    const result = String(subscriber.id || '')
                      .toLowerCase()
                      .match(emailRegex);
                    if (!result) {
                      isInvalid = true;
                      errorTips.value[item.channel_name].isShow = true;
                      errorTips.value[item.channel_name].message = t('邮件格式有误');
                    }
                  });
                } else {
                  errorTips.value[item.channel_name].isShow = false;
                }
              }
            });
            if (isInvalid || !subscriberList.length) {
              return false;
            }
            return true;
          },
          message: ' ',
          trigger: 'blur',
        },
      ],
      timerange: [
        {
          validator: () => {
            return formData.value.timerange.length === 2 && !!formData.value.timerange[0];
          },
          message: t('生效起始时间必填'),
          trigger: 'change',
        },
        {
          validator: () => {
            const [start, end] = formData.value.timerange;
            // end 为空串时说明是无期限。不需要再做后续计算。
            if (!end) return true;
            const result = dayjs(start).diff(end);
            return result < 0;
          },
          message: t('生效结束时间不能小于生效起始时间'),
          trigger: 'change',
        },
      ],
      name: [
        {
          required: true,
          message: t('必填项'),
          trigger: 'change',
        },
      ],
    };

    /** 按天频率 包含周末 */
    const INCLUDES_WEEKEND = [1, 2, 3, 4, 5, 6, 7];
    /** 按天频率 不包含周末 */
    const EXCLUDES_WEEKEND = [1, 2, 3, 4, 5];
    const hours = [0.5, 1, 2, 6, 12];
    /** 发送频率 中 按小时 的小时选项。 */
    const hourOption = hours.map(hour => ({
      id: hour,
      name: t('{0}小时', [hour]),
    }));
    const daysOfWeek = ['星期一', '星期二', '星期三', '星期四', '星期五', '星期六', '星期日'];
    const weekList = daysOfWeek.map((day, index) => ({
      name: t(day),
      id: index + 1,
    }));

    const enum FrequencyType {
      /** 按天 */
      dayly = 2,
      /** 按小时 */
      hourly = 5,
      /** 按月 */
      monthly = 4,
      /** 仅一次 */
      onlyOnce = 1,
      /** 按周 */
      weekly = 3,
    }

    const frequencyList = [
      {
        label: FrequencyType.hourly,
        text: t('按小时'),
      },
      {
        label: FrequencyType.dayly,
        text: t('按天'),
      },
      {
        label: FrequencyType.weekly,
        text: t('按周'),
      },
      {
        label: FrequencyType.monthly,
        text: t('按月'),
      },
      {
        label: FrequencyType.onlyOnce,
        text: t('仅一次'),
      },
    ];

    watch(
      () => subscriberInput.value.email,
      () => {
        const result = subscriberInput.value.email
          .split(',')
          .map(item => {
            return {
              id: item,
              is_enabled: true,
            };
          })
          .filter(item => item.id);
        formData.value.channels[1].subscribers = result;
      },
    );

    watch(
      () => subscriberInput.value.wxbot,
      () => {
        const result = subscriberInput.value.wxbot
          .split(',')
          .map(item => {
            return {
              id: item,
              is_enabled: true,
            };
          })
          .filter(item => item.id);
        formData.value.channels[2].subscribers = result;
      },
    );

    watch(
      () => formData.value.frequency.type,
      () => {
        if (formData.value.frequency.type === FrequencyType.onlyOnce) {
          formData.value.start_time = null;
          formData.value.end_time = null;
          // 点击 仅一次 时刷新一次时间。
          frequency.value.only_once_run_time = dayjs().format('YYYY-MM-DD HH:mm:ss');
        } else {
          // 把丢掉的 start_time 和 end_time 补回去
          const [startTime, endTime] = formData.value.timerange;
          formData.value.start_time = dayjs(startTime).unix();
          formData.value.end_time = dayjs(endTime).unix();
        }
      },
    );

    /**
     * 给 邮件标题 和 订阅名称 添加默认变量
     * 以及从 url 中提取并赋值 展示同比 和 Pattern 。
     */
    const setFormDefaultValue = () => {
      const spaceList = store.mySpaceList;
      const bizId = store.bkBizId;
      const bizName = spaceList.find(item => item.bk_biz_id === bizId)?.space_name || '';
      const currentDate = dayjs(new Date()).format('YYYY-MM-DD HH:mm');
      const titleMapping = asDictionary({
        clustering: t('{0}-日志聚类统计报表-{1}', [bizName, currentDate]),
      });
      const targetTitle = titleMapping[props.scenario] || '';
      formData.value.name = `${targetTitle}-${store.userMeta?.username || ''}`;
    };

    /** 获取变量列表 */
    const getVariablesList = () => {
      ServicesInstance.newReport.getVariables({
          query: {
            scenario: props.scenario,
          },
        })
        .then(response => {
          variableTableData.value = response.data as VariableList;
        });
    };

    /** 任务有效期 调整时间格式 */
    const handleTimeRangeChange = (range: [string, string]) => {
      formData.value.timerange = structuredClone(range);
      const result = range.map(date => {
        // 结束时间可能是空串（代表 无期限），这里用 undefined 代替，即不需要提交。
        return date ? dayjs(date).unix() : undefined;
      });
      const [startTime, endTime] = result;
      formData.value.start_time = startTime!;
      formData.value.end_time = endTime!;
    };

    const handleEnterCustomHour = () => {
      // 添加自定义 发送频率 ，如果输入有重复要直接选中。
      let inputNumber = Number(customHourInput.value);
      if (!inputNumber) {
        return TDesignMessage("warning", { content: t('请输入有效数值') });
      }
      const minNum = 0.5;
      const maxNum = 24;
      if (inputNumber > maxNum) {
        inputNumber = maxNum;
        customHourInput.value = String(inputNumber);
      }
      if (inputNumber < minNum) {
        inputNumber = minNum;
        customHourInput.value = String(inputNumber);
      }
      const isHasDuplicatedNum = hourOption.find(item => item.id === inputNumber);
      if (!isHasDuplicatedNum) {
        hourOption.push({ id: inputNumber, name: t('{0}小时', [inputNumber]) });
      }
      frequency.value.hour = inputNumber;
      customHourInput.value = '';
      frequencyHourVisible.value = false;
    };

    const getValue = async () => {
      await assertValidForm(formRef.value);
      // 先手动重置一遍
      Object.assign(formData.value.frequency, {
        hour: 0,
        run_time: '',
        week_list: [],
        day_list: [],
      });
      switch (formData.value.frequency.type) {
        case FrequencyType.hourly:
          Object.assign(formData.value.frequency, {
            hour: frequency.value.hour,
          });
          break;
        case FrequencyType.dayly:
          Object.assign(formData.value.frequency, {
            run_time: frequency.value.run_time,
            week_list: isIncludeWeekend.value ? INCLUDES_WEEKEND : EXCLUDES_WEEKEND,
          });
          break;
        case FrequencyType.weekly:
          Object.assign(formData.value.frequency, {
            run_time: frequency.value.run_time,
            week_list: frequency.value.week_list,
          });
          break;
        case FrequencyType.monthly:
          Object.assign(formData.value.frequency, {
            run_time: frequency.value.run_time,
            day_list: frequency.value.day_list,
          });
          break;
        case FrequencyType.onlyOnce:
          Object.assign(formData.value.frequency, {
            run_time: dayjs(frequency.value.only_once_run_time).format('YYYY-MM-DD HH:mm:ss'),
          });
          break;
        default:
          break;
      }
      return formData.value;
    };

    onMounted(() => {
      getVariablesList();
      setFormDefaultValue();
    });

    expose({ getValue });

    return () => (
      <div class='send-config-container'>
        <div class='title'>{t('发送配置')}</div>

        <t-form required-mark-position='right'
          ref={formRef}
          class='send-config-form'
          {...{
            ...{
              data: formData.value,
              rules,
            },
          }}
          label-width={96}
        >
          <t-form-item
            label={t('订阅名称')}
            name='name'
            required-mark
          >
            <TInput
              style='width: 465px;'
              value={formData.value.name}
              onChange={value => ((value: string) => (formData.value.name = value))(String(value))}
            ></TInput>
          </t-form-item>

          {/* 需要自定义校验规则 */}
          <t-form-item
            id='subscriptor-item'
            class='subscription-recipient'
            label={t('订阅人')}
            name='channels'
            showErrorMessage={false}
            tabindex='1'
            required-mark
          >
            {props.mode === 'create' && (
              <div class='subscription-recipient-type'>
                <TRadioGroup
                  value={formData.value.subscriber_type}
                  onChange={(value) => { if (typeof value === 'string') ((value: string) => (formData.value.subscriber_type = value))(value); }}
                >
                  <TRadioButton value='self'>{t('仅自己')}</TRadioButton>
                  <TRadioButton value='others'>{t('给他人')}</TRadioButton>
                </TRadioGroup>
                {formData.value.subscriber_type === 'others' && (
                  <span>
                    <i
                      style='margin-right: 10px; color: var(--bk-color-danger-02); font-size: 14px;'
                      class='bklog-icon bklog-info-fill'
                    ></i>
                    <span style='color: var(--bk-text-body); font-size: 12px;'>{t('给他人订阅需要经过管理员审批')}</span>
                  </span>
                )}
              </div>
            )}

            {formData.value.subscriber_type === 'others' && (
              <div class='bklog-subscription-channels'>
                <TCheckbox
                  checked={formData.value.channels[0].is_enabled}
                  onChange={(value: unknown) => (formData.value.channels[0].is_enabled = value)}
                >
                  {t('内部邮件')}
                </TCheckbox>
                <LogFormField error={errorTips.value.user.isShow ? errorTips.value.user.message : undefined} data-is-show-error-msg={String(errorTips.value.user.isShow)}>
                  <bk-user-selector
                    ref='user-input'
                    class='bklog-subscription-channel-field'
                    value={subscriberInput.value.user}
                    api={window.BK_LOGIN_URL}
                    empty-text={t('无匹配人员')}
                    placeholder={t('选择通知对象')}
                    tag-type='avatar'
                    onChange={(v: unknown[]) => {
                      subscriberInput.value.user = v;
                      const userChannel = formData.value.channels.find(item => item.channel_name === 'user');
                      userChannel!.subscribers = v.map((username: unknown) => {
                        return {
                          id: username,
                          type: 'user',
                          is_enabled: true,
                        };
                      });
                      nextTick(() => {
                        rules.channels[0].validator();
                      });
                    }}
                    onRemoveSelected={() => {}}
                    onSelectUser={() => {}}
                  ></bk-user-selector>
                </LogFormField>

                <div class='bklog-subscription-channel-heading'>
                  <TCheckbox
                    checked={formData.value.channels[1].is_enabled}
                    onChange={(value: unknown) => (formData.value.channels[1].is_enabled = value)}
                  >
                    {t('外部邮件')}
                  </TCheckbox>
                </div>
                <div>
                  <TPopup
                    attach='body'
                    showArrow
                    popperOptions={{ strategy: 'fixed', modifiers: [{ name: 'offset', options: { offset: [0, 8] } }] }}
                    content={t('多个邮箱使用逗号隔开')}
                    placement='right'
                    trigger='click'
                  >
                    <LogFormField error={errorTips.value.email.isShow ? errorTips.value.email.message : undefined} data-is-show-error-msg={String(errorTips.value.email.isShow)}>
                      <t-input-adornment
                        v-slots={{ prepend: () => (
                            <span class='t-input-adornment__text'>
                              <div class='group-text'>{t('邮件列表')}</div>
                            </span>
                          ) }}
                        ref='email-input'
                        class='subscription-channel-input'
                      >
                        <TInput
                          value={subscriberInput.value.email}
                          disabled={!formData.value.channels[1].is_enabled}
                          onChange={value => (subscriberInput.value.email = String(value ?? ''))}
                          style={{ flex: 1, minWidth: 0 }}
                          placeholder=''
                        />
                      </t-input-adornment>
                    </LogFormField>
                  </TPopup>

                  <div data-is-show-error-msg='false'>
                    <t-input-adornment
                      v-slots={{ prepend: () => (
                          <span class='t-input-adornment__text'>
                            <div class='group-text'>{t('提示文案')}</div>
                          </span>
                        ) }}
                      class='subscription-channel-input bklog-subscription-channel-note'
                    >
                      <TInput
                        value={formData.value.channels[1].send_text}
                        disabled={!formData.value.channels[1].is_enabled}
                        placeholder={t('请遵守公司规范，切勿泄露敏感信息，后果自负！')}
                        onChange={(value: unknown) => (formData.value.channels[1].send_text = value)}
                        style={{ flex: 1, minWidth: 0 }}
                      />
                    </t-input-adornment>
                  </div>
                </div>

                <div style='margin-top: 10px;'>
                  <TCheckbox
                    style='margin-top: 10px;'
                    checked={formData.value.channels[2].is_enabled}
                    onChange={(value: unknown) => (formData.value.channels[2].is_enabled = value)}
                  >
                    {t('企业微信群')}
                  </TCheckbox>
                </div>

                <LogFormField error={errorTips.value.wxbot.isShow ? errorTips.value.wxbot.message : undefined} data-is-show-error-msg={String(errorTips.value.wxbot.isShow)}>
                  <TPopup
                    attach='body'
                    showArrow
                    popperOptions={{ strategy: 'fixed', modifiers: [{ name: 'offset', options: { offset: [0, 8] } }] }}
                    v-slots={{
                      content: () => (
                        <div>
                          {t('获取会话ID方法')}: <br />
                          {t('1.群聊列表右键添加群机器人: 蓝鲸监控上云')}
                          <br />
                          {t(`2.手动 @蓝鲸监控上云 并输入关键字'会话ID'`)}
                          <br />
                          {t('3.将获取到的会话ID粘贴到输入框,使用逗号分隔')}
                        </div>
                      ),
                    }}
                    placement='bottom-left'
                    trigger='click'
                  >
                    <t-input-adornment
                      v-slots={{ prepend: () => (
                          <span class='t-input-adornment__text'>
                            <div class='group-text'>{t('群ID')}</div>
                          </span>
                        ) }}
                      ref='wxbot-input'
                      class='subscription-channel-input'
                    >
                      <TInput
                        value={subscriberInput.value.wxbot}
                        disabled={!formData.value.channels[2].is_enabled}
                        onChange={value => (subscriberInput.value.wxbot = String(value ?? ''))}
                        style={{ flex: 1, minWidth: 0 }}
                        placeholder=''
                      />
                    </t-input-adornment>
                  </TPopup>
                </LogFormField>
              </div>
            )}
          </t-form-item>

          {/* 需要自定义校验规则 */}
          <t-form-item
            class='no-relative subscription-frequency'
            label={t('发送频率')}
            name='frequency'
            required-mark
          >
            <TRadioGroup
              class='frequency-radio-group'
              value={formData.value.frequency.type}
              onChange={(value) => { if (typeof value === 'number') ((value: number) => (formData.value.frequency.type = value))(value); }}
            >
              {frequencyList.map(item => (
                <TRadio value={item.label}>{item.text}</TRadio>
              ))}
            </TRadioGroup>
            {formData.value.frequency.type === FrequencyType.hourly && (
              <t-select
                v-slots={{
                  panelBottomContent: () => (
                    <div style='padding: 10px 0;'>
                      <TInput
                        value={customHourInput.value}
                        placeholder={t('输入自定义小时，按 Enter 确认')}
                        size='small'
                        type='number'
                        onEnter={handleEnterCustomHour}
                        // 只允许输入正整数
                        onChange={(value, context) => {
                          const rawValue = (context?.e?.target as HTMLInputElement | null)?.value ?? String(value ?? '');
                          customHourInput.value = rawValue.replace(/^(0+)|[^\d]+/g, '');
                        }}
                      />
                    </div>
                  ),
                }}
                style='width: 200px;'
                value={frequency.value.hour}
                clearable={false}
                popupProps={{ overlayClassName: 'bklog-native-select-popup' }}
                popupVisible={frequencyHourVisible.value}
                onPopupVisibleChange={(visible: boolean) => { frequencyHourVisible.value = visible; }}
                onChange={(value: number) => (frequency.value.hour = value)}
              >
                {hourOption.map(item => {
                  return (
                    <t-option
                      key={item.id}
                      value={item.id}
                      label={item.name}
                    />
                  );
                })}
              </t-select>
            )}

            {[FrequencyType.monthly, FrequencyType.weekly, FrequencyType.dayly].includes(
              formData.value.frequency.type,
            ) && (
              <div style='display: flex; align-items: center;'>
                {formData.value.frequency.type === 3 && (
                  <t-select
                    popupProps={{ overlayClassName: 'bklog-native-select-popup' }}
                    style='width: 160px; margin-right: 10px; height: 32px;'
                    value={frequency.value.week_list}
                    clearable={false}
                    multiple
                    onChange={(value: never[]) => (frequency.value.week_list = value)}
                  >
                    {weekList.map(item => {
                      return (
                        <t-option
                          value={item.id}
                          label={String(item.name ?? item.id ?? '')}
                        ></t-option>
                      );
                    })}
                  </t-select>
                )}
                {formData.value.frequency.type === FrequencyType.monthly && (
                  <t-select
                    popupProps={{ overlayClassName: 'bklog-native-select-popup' }}
                    style='width: 160px; margin-right: 10px; height: 32px;'
                    value={frequency.value.day_list}
                    clearable={false}
                    multiple
                    onChange={(value: never[]) => (frequency.value.day_list = value)}
                  >
                    {Array(31)
                      .fill('')
                      .map((_, index) => {
                        return (
                          <t-option
                            value={index + 1}
                            label={String(index + 1 + t('号').toString() ?? index + 1 ?? '')}
                          ></t-option>
                        );
                      })}
                  </t-select>
                )}
                <TTimePicker
                  style='width: 130px;'
                  value={frequency.value.run_time}
                  format='HH:mm:ss'
                  clearable={false}
                  placeholder={t('选择时间范围')}
                  onChange={value => (frequency.value.run_time = value)}
                />
                {/* 该复选值不需要提交，后续在编辑的时候需要通过 INCLUDES_WEEKEND 和 weekList 去判断即可 */}
                {formData.value.frequency.type === FrequencyType.dayly && (
                  <TCheckbox
                    style='margin-left: 10px;'
                    checked={isIncludeWeekend.value}
                    onChange={(value: boolean) => (isIncludeWeekend.value = value)}
                  >
                    {t('包含周末')}
                  </TCheckbox>
                )}
              </div>
            )}

            {formData.value.frequency.type === FrequencyType.onlyOnce && (
              <div>
                <TDatePicker
                  style='width: 168px;'
                  value={frequency.value.only_once_run_time}
                  clearable={false}
                  enableTimePicker
                  format='YYYY-MM-DD HH:mm:ss'
                  valueType='YYYY-MM-DD HH:mm:ss'
                  onChange={value => (frequency.value.only_once_run_time = String(value ?? ''))}
                />
              </div>
            )}
          </t-form-item>

          {formData.value.frequency.type !== FrequencyType.onlyOnce && (
            <t-form-item
              class='no-relative'
              help={t('有效期内，订阅任务将正常发送；超出有效期，则任务失效，停止发送。')}
              label={t('任务有效期')}
              name='timerange'
              required-mark
            >
              <TDatePicker
                style='width: 220px;'
                value={timerange.value.start}
                clearable={false}
                placeholder={`${t('如')}: 2019-01-30 12:12:21`}
                enableTimePicker
                format='YYYY-MM-DD HH:mm:ss'
                valueType='YYYY-MM-DD HH:mm:ss'
                onChange={value => {
                  timerange.value.start = String(value ?? '');
                  handleTimeRangeChange([timerange.value.start, timerange.value.end]);
                }}
              />
              <span style='padding:0 6px;color:var(--bk-text-body);font-size:12px'>~</span>
              <TDatePicker
                style='width: 227px;'
                class='effective-end'
                value={timerange.value.end}
                placeholder={t('永久')}
                enableTimePicker
                format='YYYY-MM-DD HH:mm:ss'
                valueType='YYYY-MM-DD HH:mm:ss'
                clearable
                onChange={value => {
                  timerange.value.end = String(value ?? '');
                  handleTimeRangeChange([timerange.value.start, timerange.value.end]);
                }}
              />
            </t-form-item>
          )}
        </t-form>
      </div>
    );
  },
});
