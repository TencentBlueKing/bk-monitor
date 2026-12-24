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
import { Alert as TAlert, DatePicker as TDatePicker, TimePicker as TTimePicker } from 'tdesign-vue-next';

import { Switch as TSwitch, RadioGroup as TRadioGroup, Radio as TRadio, RadioButton as TRadioButton, Checkbox as TCheckbox } from 'tdesign-vue-next';

import { MessagePlugin as TDesignMessage, Button as TButton, Popup as TPopup, Table } from 'tdesign-vue-next';
import { ServicesInstance } from '@/platform/services';
import type { FormInstanceFunctions } from 'tdesign-vue-next';
import { asDictionary } from '@/shared/utils/typed-record';
import { Component, Prop, Watch } from 'vue-property-decorator';
import { Component as tsc, ofType } from 'vue-tsx-support';

import BkUserSelector from '@/shared/ui/user-selector/legacy-contract';
import dayjs from 'dayjs';

import { copyText, transformDataKey } from '../../../../../../charts/utils';
import { FrequencyType, type Report } from './types/index';

import './create-subscription-form.scss';

interface IProps {
  value: boolean;

  // Public props/events already installed by the source decorators.
  "mode"?: string;
  "indexSetId"?: number | string;
  "scenario"?: string;
}

/** 按天频率 包含周末 */
const INCLUDES_WEEKEND = [1, 2, 3, 4, 5, 6, 7];
/** 按天频率 不包含周末 */
const EXCLUDES_WEEKEND = [1, 2, 3, 4, 5];
const Scenario = asDictionary({
  clustering: window.mainComponent.$t('日志聚类'),
  dashboard: window.mainComponent.$t('仪表盘'),
  scene: window.mainComponent.$t('观测场景'),
});
const hours = [0.5, 1, 2, 6, 12];
/** 发送频率 中 按小时 的小时选项。 */
const hourOption = hours.map(hour => ({
  id: hour,
  name: window.mainComponent.$t('{0}小时', [hour]),
}));
const daysOfWeek = ['星期一', '星期二', '星期三', '星期四', '星期五', '星期六', '星期日'];
const weekList = daysOfWeek.map((day, index) => ({
  name: window.mainComponent.$t(day),
  id: index + 1,
}));
/** 展示同比 的选项。 */
const YOYList = [
  { id: 0, name: window.mainComponent.$t('不比对') },
  ...[1, 2, 3, 6, 12, 24].map(hour => ({
    id: hour,
    name: window.mainComponent.$t('{0}小时前', [hour]),
  })),
];
const timeOptions = [
  // 20240308 暂时不需要该选项。
  // { id: 'none', label: '按发送频率', unit: '' },
  { id: '5minutes', n: 5, unit: '分钟' },
  { id: '15minutes', n: 15, unit: '分钟' },
  { id: '30minutes', n: 30, unit: '分钟' },
  { id: '1hours', n: 1, unit: '小时' },
  { id: '3hours', n: 3, unit: '小时' },
  { id: '6hours', n: 6, unit: '小时' },
  { id: '12hours', n: 12, unit: '小时' },
  { id: '24hours', n: 24, unit: '小时' },
  { id: '2days', n: 2, unit: '天' },
  { id: '7days', n: 7, unit: '天' },
  { id: '30days', n: 30, unit: '天' },
];
/** 时间范围选项 */
const timeRangeOption = timeOptions.map(({ id, label, n, unit }) => ({
  id,
  name: label || window.mainComponent.$t(`近{n}${unit}`, { n }),
}));
@Component({
  name: 'QuickCreateSubscription',
  components: {
    BkUserSelector,
  },
})
class QuickCreateSubscription extends tsc<IProps> {
  /**
    日志仅有 创建 create 模式
  */
  @Prop({ type: String, default: 'edit' }) mode!: string;
  /** 当前页面所对应的 索引集ID */
  @Prop({ type: [Number, String], default: 0 }) indexSetId!: number | string;
  /** 当前页面所对应的 场景 类型。现在是 日志。所以固定写成 日志聚类 */
  @Prop({ type: String, default: 'clustering' }) scenario!: string;

  formData: Report = {
    scenario: 'clustering',
    name: '',
    start_time: 0,
    end_time: 0,
    // 给他人/自己 订阅 。self, others 仅自己/给他人
    subscriber_type: 'self',
    scenario_config: {
      index_set_id: 0,
      // 需要从 slider 上进行转换
      pattern_level: '05',
      log_display_count: 30,
      year_on_year_hour: 1,
      generate_attachment: true,
      // 是否只展示新类
      is_show_new_pattern: false,
      // 这个同比配置也不需要前端展示，暂不开放配置入口 （不用管）
      year_on_year_change: 'all',
    },
    // 这里不可以直接对组件赋值，不然最后会带上不必要的参数。
    frequency: {
      data_range: null,
      // TODO: 补上枚举值
      type: 5,
      hour: 0.5,
      run_time: '',
      week_list: [],
      day_list: [],
    },
    content_config: {
      title: '',
      is_link_enabled: true,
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
    ],
    timerange: [],
    // 表单的验证的 bug ，后期再考虑删掉
    scenario_config__log_display_count: 0,
    // 同上一个道理
    content_config__title: '',
    bk_biz_id: 0,
  };

  /** 发送频率相关。该对象最后会把该对象数据copy到 formData 上，因为其中 run_time 的日期格式不同导致 日期组件 报异常，所以这里单独抽出整个对象。 */
  frequency = {
    type: 5,
    hour: 0.5,
    run_time: dayjs().format('HH:mm:ss'),
    only_once_run_time: dayjs().format('YYYY-MM-DD HH:mm:ss'),
    week_list: [],
    day_list: [],
  };

  /** Pattern 选择器 */
  pattenLevelSlider = 0;

  /** 任务有效期 相关 */
  dataRange = '5minutes';

  /** 订阅人 项相关变量。这里会监听该变量变化动态修改 formData 中 channels 。 */
  subscriberInput = {
    user: [],
    email: '',
    wxbot: '',
  };

  isIncludeWeekend = true;

  subscribeFor: 'others' | 'self' = 'self';

  /** 索引集 列表 */
  indexSetIDList = [];

  /** 订阅内容 表单实例 */
  refOfContentForm: FormInstanceFunctions | null = null;
  /** 邮件订阅 表单实例 */
  refOfEmailSubscription: FormInstanceFunctions | null = null;
  /** 发送配置 表单实例 */
  refOfSendingConfigurationForm: FormInstanceFunctions | null = null;

  isShowAdvancedOption = false;
  /** 展示同比 的 switcher */
  isShowYOY = true;

  variableTable = {
    data: [],
  };

  /** 是否 生成附件 */
  isGenerateAttach = 1;
  /** 是否 只展示新类 */
  isShowNewPattern = 0;

  /** 针对 订阅人 一项进行特殊的校验异常提醒。因为该项内容有三个输入框要分别处理。 */
  errorTips = asDictionary({
    user: {
      message: '',
      defaultMessage: window.mainComponent.$t('内部邮件不可为空'),
      isShow: false,
    },
    email: {
      message: '',
      defaultMessage: window.mainComponent.$t('外部邮件不可为空'),
      isShow: false,
    },
    wxbot: {
      message: '',
      defaultMessage: window.mainComponent.$t('企业微信群不可为空'),
      isShow: false,
    },
  });

  /** 是否 附带链接 */
  isLinkEnabled = 1;

  /** 当前页 业务名 */
  bizName = '';

  emailRegex =
    /^(([^<>()[\]\\.,;:\s@"]+(\.[^<>()[\]\\.,;:\s@"]+)*)|.(".+"))@((\[[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}\])|(([a-zA-Z\-0-9]+\.)+[a-zA-Z]{2,}))$/;

  customHourInput = '';
  frequencyHourVisible = false;

  /** 任务有效期，视图绑定用。 */
  timerange = {
    start: '',
    end: '',
  };

  /** 表单验证规则，因为这里需要大量引用 this 指向本组件，所以要使用函数去返回配置对象 */
  formDataRules() {
    return {
      frequency: [
        {
          validator: () => {
            switch (this.formData.frequency.type) {
              case FrequencyType.weekly:
                return this.frequency.week_list.length > 0;
              case FrequencyType.monthly:
                return this.frequency.day_list.length > 0;
              default:
                return true;
            }
          },
          message: this.$t('必填项'),
          trigger: 'change',
        },
      ],
      channels: [
        {
          validator: () => {
            if (this.formData.subscriber_type === 'self') {
              return true;
            }
            const enabledList = this.formData.channels.filter(item => item.is_enabled);
            if (enabledList.length === 0) {
              // 提醒用户，三个输入框都没有选中，必须选中一个。
              for (const key of Object.keys(this.errorTips)) {
                this.errorTips[key].message = this.$t('请至少选择一种订阅方式');
                this.errorTips[key].isShow = true;
              }
              return false;
            }
            for (const key of Object.keys(this.errorTips)) {
              this.errorTips[key].isShow = false;
            }

            if (enabledList.length === 0) {
              return false;
            }
            const subscriberList = enabledList.filter(item => item.subscribers.length);

            let isInvalid = false;
            // 选中了，但是输入框没有添加任何订阅内容，将选中的输入框都显示提示。
            for (const item of enabledList) {
              if (item.subscribers.length) {
                if (item.channel_name === 'email') {
                  // 需要对邮箱格式校验
                  for (const subscriber of item.subscribers) {
                    const result = String(subscriber.id || '')
                      .toLowerCase()
                      .match(this.emailRegex);
                    if (!result) {
                      isInvalid = true;
                      this.errorTips[item.channel_name].isShow = true;
                      this.errorTips[item.channel_name].message = this.$t('邮件格式有误').toString();
                    }
                  }
                } else {
                  this.errorTips[item.channel_name].isShow = false;
                }
              } else {
                this.errorTips[item.channel_name].message = this.errorTips[item.channel_name].defaultMessage;
                this.errorTips[item.channel_name].isShow = true;
                isInvalid = true;
              }
            }
            if (isInvalid) {
              return false;
            }

            if (subscriberList.length === 0) {
              return false;
            }
            return true;
          },
          message: ' ',
          trigger: 'blur',
        },
      ],
      scenario_config__log_display_count: [
        {
          required: true,
          message: this.$t('必填项'),
          trigger: 'change',
        },
        {
          validator: () => {
            return Number(this.formData.scenario_config.log_display_count) >= 0;
          },
          message: this.$t('必需为正整数'),
          // 不要写成数组，会有 bug 。（validate 永远为 true）
          trigger: 'change',
        },
      ],
      content_config__title: [
        {
          required: true,
          message: this.$t('必填项'),
          trigger: 'change',
        },
      ],
      timerange: [
        {
          validator: () => {
            return this.formData.timerange.length === 2 && !!this.formData.timerange[0];
          },
          message: this.$t('生效起始时间必填'),
          trigger: 'change',
        },
        {
          validator: () => {
            const [start, end] = this.formData.timerange;
            // end 为空串时说明是无期限。不需要再做后续计算。
            if (!end) {
              return true;
            }
            const result = dayjs(start).diff(end);
            return result < 0;
          },
          message: this.$t('生效结束时间不能小于生效起始时间'),
          trigger: 'change',
        },
      ],
      name: [
        {
          required: true,
          message: this.$t('必填项'),
          trigger: 'change',
        },
      ],
    };
  }

  // handleSliderChange() {
  //   this.formData.scenario_config.pattern_level = PatternLevelEnum[this.pattenLevelSlider] || '01';
  // }

  handleDataRangeExchange() {
    this.formData.frequency.data_range = this.getTimeRangeObj(this.dataRange);
  }

  getTimeRangeObj(str: string) {
    if (str === 'none') {
      return;
    }
    let res = {
      timeLevel: 'hours',
      number: 24,
    };
    const isMatch = str.match(/(\d+)(minutes|hours|days)/);
    if (isMatch) {
      const [, date, level] = isMatch;
      res = {
        timeLevel: level,
        number: +date,
      };
    }
    return transformDataKey(res, true);
  }

  /** 当通过所有表单验证时收集一次 frequency 对象。（后端对这个格式有要求，已体现在代码中） */
  collectFrequency() {
    // 先手动重置一遍
    Object.assign(this.formData.frequency, {
      hour: 0,
      run_time: '',
      week_list: [],
      day_list: [],
    });
    switch (this.formData.frequency.type) {
      case FrequencyType.hourly:
        Object.assign(this.formData.frequency, {
          hour: this.frequency.hour,
        });
        break;
      case FrequencyType.dayly:
        Object.assign(this.formData.frequency, {
          run_time: this.frequency.run_time,
          week_list: this.isIncludeWeekend ? INCLUDES_WEEKEND : EXCLUDES_WEEKEND,
        });
        break;
      case FrequencyType.weekly:
        Object.assign(this.formData.frequency, {
          run_time: this.frequency.run_time,
          week_list: this.frequency.week_list,
        });
        break;
      case FrequencyType.monthly:
        Object.assign(this.formData.frequency, {
          run_time: this.frequency.run_time,
          day_list: this.frequency.day_list,
        });
        break;
      case FrequencyType.onlyOnce:
        Object.assign(this.formData.frequency, {
          run_time: dayjs(this.frequency.only_once_run_time).format('YYYY-MM-DD HH:mm:ss'),
        });
        break;
      default:
        break;
    }
  }

  /** 任务有效期 调整时间格式 */
  handleTimeRangeChange(v: (string|number|Date|dayjs.Dayjs|null|undefined)[]) {
    this.formData.timerange = structuredClone(v);
    const result = v.map((date) => {
      // 结束时间可能是空串（代表 无期限），这里用 undefined 代替，即不需要提交。
      return date ? dayjs(date).unix() : undefined;
    });
    const [startTime, endTime] = result;
    this.formData.start_time = startTime;
    this.formData.end_time = endTime;
  }

  /** 校验所有表单，若通过则返回 formData 值 */
  validateAllForms() {
    if (!this.refOfContentForm) {
      this.refOfContentForm = this.$refs.refOfContentForm as unknown as FormInstanceFunctions;
    }
    if (!this.refOfEmailSubscription) {
      this.refOfEmailSubscription = this.$refs.refOfEmailSubscription as unknown as FormInstanceFunctions;
    }
    if (!this.refOfSendingConfigurationForm) {
      this.refOfSendingConfigurationForm = this.$refs.refOfSendingConfigurationForm as unknown as FormInstanceFunctions;
    }
    this.collectFrequency();
    return Promise.all([
      (this.refOfContentForm ? assertValidForm(this.refOfContentForm) : undefined),
      (this.refOfEmailSubscription ? assertValidForm(this.refOfEmailSubscription) : undefined),
      (this.refOfSendingConfigurationForm ? assertValidForm(this.refOfSendingConfigurationForm) : undefined),
    ])
      .then(() => {
        let cloneFormData: Report = structuredClone(this.formData);
        // scenario_config__log_display_count content_config__title
        const {
          scenario_config__log_display_count: _scenarioConfigLogCount,
          content_config__title: _configContentTitle,
          timerange: _timerange,
          ...rest
        } = cloneFormData;
        cloneFormData = rest;
        if (cloneFormData.subscriber_type === 'self') {
          cloneFormData.channels = [
            {
              is_enabled: true,
              subscribers: [
                {
                  id: useApplicationStore().userMeta?.username || '',
                  type: 'user',
                  is_enabled: true,
                },
              ],
              channel_name: 'user',
            },
          ];
        }
        // 调整 订阅名称 ，这里 订阅名称 由于没有录入的地方将是用默认方式组合。
        // cloneFormData.name = `${cloneFormData.content_config.title}-${this.$store.state.userMeta?.username || ''}`;
        cloneFormData.bk_biz_id = Number(this.$route.query.bizId || 0);
        cloneFormData.scenario_config.index_set_id = Number(this.indexSetId || 0);
        return cloneFormData;
      })
      .catch(error => {
        if (error?.channels && this.formData.subscriber_type === 'others') {
          const targetChannel = this.formData.channels.find(
            item =>
              item.is_enabled &&
              (item.channel_name !== 'email'
                ? !item.subscribers.length
                : // 检查订阅邮箱格式是否正确。
                  !(
                    item.subscribers.every(email => String(email.id).toLowerCase().match(this.emailRegex)) &&
                    item.subscribers.length
                  )),
          )?.channel_name;
          if (targetChannel) {
            this.$refs?.[`${targetChannel}-input`]?.focus?.();
          } else {
            // 如果订阅人未选择任何类型，应该把焦点定位在 订阅人 一栏
            document.querySelector('#subscriptor-item')?.focus?.();
          }
        }
        return Promise.reject(error);
      });
  }

  /**
   * @desc 拷贝操作
   * @param { * } val
   */
  handleCopy(text: unknown) {
    copyText(`{{${text}}}`, (msg: unknown) => {
      TDesignMessage("error", { content: String(msg) });
      return;
    });
    TDesignMessage("success", { content: this.$t('复制成功') });
  }

  /**
   * 给 邮件标题 和 订阅名称 添加默认变量
   * 以及从 url 中提取并赋值 展示同比 和 Pattern 。
   */
  setDefaultValue() {
    const spaceList = useApplicationStore().mySpaceList;
    const bizId = useApplicationStore().bkBizId;
    this.bizName = spaceList.find(item => item.bk_biz_id === bizId)?.space_name || '';
    const currentDate = dayjs(new Date()).format('YYYY-MM-DD HH:mm');
    const titleMapping = asDictionary({
      clustering: this.$t('{0}-日志聚类统计报表-{1}', [this.bizName, currentDate]),
    });
    const nameMapping = asDictionary({
      clustering: this.$t('{0}-日志聚类统计报表-{1}', ['{{business_name}}', '{{time}}']),
    });
    const targetTitle = titleMapping[this.scenario] || '';
    const targetName = nameMapping[this.scenario] || '';
    this.formData.content_config.title = targetName;
    this.formData.content_config__title = targetName;
    this.formData.name = `${targetTitle}-${useApplicationStore().userMeta?.username || ''}`;

    const clusterRouteParams = JSON.parse(this.$route.query.clusterRouteParams || '{}');
    // this.pattenLevelSlider = PatternLevelEnum[clusterRouteParams?.requestData?.pattern_level || '09'];
    // this.handleSliderChange();
    if (clusterRouteParams?.requestData?.year_on_year_hour) {
      this.formData.scenario_config.year_on_year_hour = clusterRouteParams?.requestData?.year_on_year_hour;
    } else {
      this.isShowYOY = false;
      this.formData.scenario_config.year_on_year_hour = 0;
    }
  }

  /** 获取索引集 列表，需要取其中的 name */
  getIndexSetList() {
    ServicesInstance.retrieve.getIndexSetList({
        query: {
          space_uid: useApplicationStore().space.space_uid,
        },
      })
      .then(response => {
        this.indexSetIDList = response.data;
      });
  }

  /** 获取变量列表 */
  getVariablesList() {
    ServicesInstance.newReport.getVariables({
        query: {
          scenario: this.scenario,
        },
      })
      .then(response => {
        this.variableTable.data = response.data;
      });
  }

  @Watch('dataRange', { immediate: true })
  watchDataRange() {
    this.handleDataRangeExchange();
  }

  @Watch('subscriberInput.email')
  watchEmail() {
    const result = this.subscriberInput.email
      .split(',')
      .map(item => {
        return {
          id: item,
          is_enabled: true,
        };
      })
      .filter(item => item.id);
    this.formData.channels[1].subscribers = result;
  }

  @Watch('subscriberInput.wxbot')
  watchWxbot() {
    const result = this.subscriberInput.wxbot
      .split(',')
      .map(item => {
        return {
          id: item,
          is_enabled: true,
        };
      })
      .filter(item => item.id);
    this.formData.channels[2].subscribers = result;
  }

  @Watch('formData.frequency.type')
  watchFrequencyType() {
    if (this.formData.frequency.type === FrequencyType.onlyOnce) {
      this.formData.start_time = null;
      this.formData.end_time = null;
      // 点击 仅一次 时刷新一次时间。
      this.frequency.only_once_run_time = dayjs().format('YYYY-MM-DD HH:mm:ss');
    } else {
      // 把丢掉的 start_time 和 end_time 补回去
      const [startTime, endTime] = this.formData.timerange;
      this.formData.start_time = dayjs(startTime).unix();
      this.formData.end_time = dayjs(endTime).unix();
    }
  }

  get indexSetName() {
    return this.indexSetIDList.find(item => item.index_set_id === Number(this.indexSetId || 0))?.index_set_name || '';
  }

  mounted() {
    this.setDefaultValue();
    this.getIndexSetList();
    this.getVariablesList();
    this.formData.scenario = this.scenario;
  }

  render() {
    return (
      <div class='create-subscription-form-container'>
        <div class='card-container'>
          <div class='title'>{this.$t('订阅内容')}</div>
          <t-form required-mark-position='right'
            ref='refOfContentForm'
            scroll-to-first-error='auto'
            {...{
              ...{
                data: this.formData,
                rules: this.formDataRules(),
              },
            }}
            label-width={200}
          >
            {this.mode === 'create' && (
              <t-form-item required-mark={false}
                class='text-content'
                label={this.$t('订阅场景')}
              >
                {Scenario[this.scenario]}
              </t-form-item>
            )}
            {this.mode === 'create' && (
              <t-form-item required-mark={false}
                class='text-content'
                label={this.$t('索引集')}
              >
                {this.indexSetName}
              </t-form-item>
            )}

            <div>
              <TButton
                style='margin-left: 120px; margin-bottom: 10px; margin-top: 20px;font-size: var(--bklog-font-body, 12px);'
                theme='primary'

                onClick={() => (this.isShowAdvancedOption = !this.isShowAdvancedOption)} variant={(true) ? 'text' : ('base')}
              >
                <div style='display: flex; align-items: center;'>
                  {this.mode === 'create' && this.$t('内容配置')}
                  <i
                    style='font-size: 26px;'
                    class={[
                      'icon-monitor',
                      this.isShowAdvancedOption ? 'bklog-icon bklog-expand-small' : 'bklog-icon bklog-collapse-small',
                    ]}
                  />
                </div>
              </TButton>
            </div>

            {/* 高级设置 */}
            {this.isShowAdvancedOption && (
              <div>
                {this.mode === 'create' && (
                  <div>
                    <t-form-item
                      style='margin-top: 20px;'
                      label={this.$t('时间范围')}
                      required-mark
                    >
                      <t-select
                        popupProps={{ overlayClassName: 'bklog-native-select-popup' }}
                        style='width: 465px;'
                        v-model={this.dataRange}
                        clearable={false}
                      >
                        {timeRangeOption.map(item => {
                          return (
                            <t-option
                              value={item.id}
                              key={item.id}
                              label={String(item.name ?? item.id ?? '')}
                            />
                          );
                        })}
                      </t-select>
                      <div style='margin-top: 8px;width: 100%;'>
                        <TAlert
                          style='width: 465px;'
                          message={this.$t('当前日志查询时间范围不支持静态区间')}
                          theme={'warning'} data-v2-display='alert'
                        />
                      </div>
                    </t-form-item>
                  </div>
                )}

                {/* <bk-form-item
                  style='margin-top: 20px;'
                  label='Pattern'
                  property='scenario_config.pattern_level'
                  required
                >
                  <div class='slider-container'>
                    <span class='text-content'>{this.$t('少')}</span>
                    <bk-slider
                      class='slider'
                      v-model={this.pattenLevelSlider}
                      custom-content={customSliderContent}
                      show-tip={false}
                      step={25}
                      onChange={this.handleSliderChange}
                    ></bk-slider>
                    <span class='text-content'>{this.$t('多')}</span>
                  </div>
                </bk-form-item> */}

                <t-form-item
                  style='margin-top: 20px;'
                  label={this.$t('最大展示数量')}
                  name='scenario_config__log_display_count'
                  required-mark
                >
                  <t-input-adornment
                    v-slots={{ append: () => (
                        <span class='t-input-adornment__text'>
                          <div class='group-text'>{this.$t('条')}</div>
                        </span>
                      ) }}
                    style='width: 160px;'
                  >
                    <t-input
                      v-model={this.formData.scenario_config.log_display_count}
                      type='number'
                      onChange={() => {
                        this.formData.scenario_config__log_display_count =
                          this.formData.scenario_config.log_display_count;
                      }}
                      style={{ flex: 1, minWidth: 0 }}
                      placeholder=''
                    />
                  </t-input-adornment>
                </t-form-item>

                <t-form-item
                  label={this.$t('展示同比')}
                  name='scenario_config.year_on_year_hour'
                  required-mark
                >
                  <div style='display: flex; align-items: center;'>
                    <TSwitch
                      v-model={this.isShowYOY}

                      onChange={() => {
                        this.formData.scenario_config.year_on_year_hour = this.isShowYOY ? 1 : 0;
                      }}
                    />
                    <t-select
                      popupProps={{ overlayClassName: 'bklog-native-select-popup' }}
                      style='width: 120px;margin-left: 24px;'
                      v-model={this.formData.scenario_config.year_on_year_hour}
                      clearable={false}
                      disabled={!this.isShowYOY}
                    >
                      {YOYList.map(item => {
                        return (
                          <t-option
                            value={item.id}
                            key={item.id}
                            v-show={this.isShowYOY && item.id !== 0}
                            label={String(item.name ?? item.id ?? '')}
                          />
                        );
                      })}
                    </t-select>
                  </div>
                </t-form-item>

                <t-form-item
                  label={this.$t('生成附件')}
                  name='scenario_config.generate_attachment'
                  required-mark
                >
                  <TRadioGroup
                    v-model={this.isGenerateAttach}
                    onChange={() => {
                      this.formData.scenario_config.generate_attachment = !!this.isGenerateAttach;
                    }}
                  >
                    <TRadio value={1}>{this.$t('是')}</TRadio>
                    <TRadio value={0}>{this.$t('否')}</TRadio>
                  </TRadioGroup>
                </t-form-item>

                <t-form-item
                  label={this.$t('只展示新类')}
                  name='scenario_config.generate_attachment'
                  required-mark
                >
                  <TRadioGroup
                    v-model={this.isShowNewPattern}
                    onChange={() => {
                      this.formData.scenario_config.is_show_new_pattern = !!this.isShowNewPattern;
                    }}
                  >
                    <TRadio value={1}>{this.$t('是')}</TRadio>
                    <TRadio value={0}>{this.$t('否')}</TRadio>
                  </TRadioGroup>
                </t-form-item>
              </div>
            )}
          </t-form>
        </div>

        <div class='card-container'>
          <div class='title'>{this.$t('邮件配置')}</div>
          <t-form required-mark-position='right'
            ref='refOfEmailSubscription'
            scroll-to-first-error='auto'
            {...{
              ...{
                data: this.formData,
                rules: this.formDataRules(),
              },
            }}
            label-width={200}
          >
            <t-form-item
              label={this.$t('邮件标题')}
              name='content_config__title'
              required-mark
            >
              <div style='display: flex;'>
                <t-input
                  style='width: 465px;'
                  v-model={this.formData.content_config.title}
                  placeholder={this.$t('请输入')}
                  onChange={() => {
                    this.formData.content_config__title = this.formData.content_config.title;
                  }}
                />

                <TPopup
                  attach='body'
                  showArrow
                  popperOptions={{ strategy: 'fixed', modifiers: [{ name: 'offset', options: { offset: [0, 8] } }] }}
                  v-slots={{
                    content: () => (
                      <div>
                        <Table
                          columns={[
                            { colKey: 'name', title: this.$t('变量名'), width: 160 },
                            { colKey: 'description', title: this.$t('变量说明'), width: 90 },
                            { colKey: 'example', title: this.$t('示例'), width: 160 },
                          ]}
                          data={this.variableTable.data}
                          empty={() => []}
                          rowKey='name'
                          hover
                          stripe
                          v-slots={{
                            name: ({ row }: { row: { name: string } }) => (
                              <div style='display: flex; align-items: center;'>
                                <span style='width: calc(100% - 20px);'>{row.name}</span>
                                <i
                                  style='font-size: 16px; margin-left: 5px; color: var(--bklog-brand-primary); cursor: pointer;'
                                  class='bklog-icon bklog-copy-2'
                                  onClick={() => this.handleCopy(row.name)}
                                />
                              </div>
                            ),
                          }}
                        />
                      </div>
                    ),
                  }}
                  overlayInnerStyle={{ width: '420px' }}
                  placement='bottom-left'
                  trigger='click'
                >
                  <TButton
                    style='margin-left: 16px;font-size: var(--bklog-font-body, 12px);'
                    theme='primary'
                     variant={(true) ? 'text' : ('base')}
                  >
                    <i
                      style='margin-right: 7px;'
                      class='icon-monitor icon-mc-detail'
                    />
                    {this.$t('变量列表')}
                  </TButton>
                </TPopup>
              </div>
            </t-form-item>

            <t-form-item
              label={this.$t('附带链接')}
              name='content_config.is_link_enabled'
              required-mark
            >
              <TRadioGroup
                v-model={this.isLinkEnabled}
                onChange={() => {
                  this.formData.content_config.is_link_enabled = !!this.isLinkEnabled;
                }}
              >
                <TRadio value={1}>{this.$t('是')}</TRadio>
                <TRadio value={0}>{this.$t('否')}</TRadio>
              </TRadioGroup>
            </t-form-item>
          </t-form>
        </div>

        <div class='card-container'>
          <div class='title'>{this.$t('发送配置')}</div>

          <t-form required-mark-position='right'
            ref='refOfSendingConfigurationForm'
            scroll-to-first-error='auto'
            {...{
              ...{
                data: this.formData,
                rules: this.formDataRules(),
              },
            }}
            label-width={200}
          >
            <t-form-item
              label={this.$t('订阅名称')}
              name='name'
              required-mark
            >
              <t-input
                style='width: 465px;'
                v-model={this.formData.name}
                placeholder=''
              />
            </t-form-item>

            {/* 需要自定义校验规则 */}
            <t-form-item
              id='subscriptor-item'
              label={this.$t('订阅人')}
              name='channels'
              showErrorMessage={false}
              tabindex='1'
              required-mark
            >
              {this.mode === 'create' && (
                <div>
                  <TRadioGroup
                    style='display: inline;'
                    v-model={this.formData.subscriber_type}
                  >
                    <TRadioButton value='self'>{this.$t('仅自己')}</TRadioButton>
                    <TRadioButton value='others'>{this.$t('给他人')}</TRadioButton>
                  </TRadioGroup>
                  {this.formData.subscriber_type === 'others' && (
                    <span style='margin-left: 10px;'>
                      <i
                        style='margin-right: 10px; color: var(--bk-color-danger-02); font-size: 14px;'
                        class='bklog-icon bklog-info-fill'
                      />
                      <span style='color: var(--bk-text-body); font-size: 12px;'>{this.$t('给他人订阅需要经过管理员审批')}</span>
                    </span>
                  )}
                </div>
              )}

              {this.formData.subscriber_type === 'others' && (
                <div class='bklog-subscription-channels'>
                  <TCheckbox v-model={this.formData.channels[0].is_enabled}>{this.$t('内部邮件')}</TCheckbox>
                  <LogFormField error={this.errorTips.user.isShow ? this.errorTips.user.message : undefined} data-is-show-error-msg={String(this.errorTips.user.isShow)}>
                    <bk-user-selector
                      ref='user-input'
                      class='bklog-subscription-channel-field'
                      v-model={this.subscriberInput.user}
                      api={window.BK_LOGIN_URL}
                      empty-text={this.$t('无匹配人员')}
                      placeholder={this.$t('选择通知对象')}
                      tag-type='avatar'
                      onChange={(v: unknown[]) => {
                        const userChannel = this.formData.channels.find(item => item.channel_name === 'user');
                        userChannel.subscribers = v.map((username: unknown) => {
                          return {
                            id: username,
                            type: 'user',
                            is_enabled: true,
                          };
                        });
                        this.$nextTick(() => {
                          this.formDataRules().channels[0].validator();
                        });
                      }}
                      onRemoveSelected={() => {}}
                      onSelectUser={() => {}}
                    />
                  </LogFormField>

                  <div class='bklog-subscription-channel-heading'>
                    <TCheckbox
                      v-model={this.formData.channels[1].is_enabled}
                    >
                      {this.$t('外部邮件')}
                    </TCheckbox>
                  </div>
                  <div>
                    <TPopup
                      attach='body'
                      showArrow
                      popperOptions={{ strategy: 'fixed', modifiers: [{ name: 'offset', options: { offset: [0, 8] } }] }}
                      content={this.$t('多个邮箱使用逗号隔开')}
                      placement='right'
                      trigger='click'
                    >
                      <LogFormField error={this.errorTips.email.isShow ? this.errorTips.email.message : undefined} data-is-show-error-msg={String(this.errorTips.email.isShow)}>
                        <t-input-adornment
                          v-slots={{ prepend: () => (
                              <span class='t-input-adornment__text'>
                                <div class='group-text'>{this.$t('邮件列表')}</div>
                              </span>
                            ) }}
                          ref='email-input'
                          class='bklog-subscription-channel-field'
                        >
                          <t-input
                            v-model={this.subscriberInput.email}
                            disabled={!this.formData.channels[1].is_enabled}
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
                              <div class='group-text'>{this.$t('提示文案')}</div>
                            </span>
                          ) }}
                        class='bklog-subscription-channel-field bklog-subscription-channel-note'
                      >
                        <t-input
                          v-model={this.formData.channels[1].send_text}
                          disabled={!this.formData.channels[1].is_enabled}
                          placeholder={this.$t('请遵守公司规范，切勿泄露敏感信息，后果自负！')}
                          style={{ flex: 1, minWidth: 0 }}
                        />
                      </t-input-adornment>
                    </div>
                  </div>

                  <div style='margin-top: 10px;'>
                    <TCheckbox
                      style='margin-top: 10px;'
                      v-model={this.formData.channels[2].is_enabled}
                    >
                      {this.$t('企业微信群')}
                    </TCheckbox>
                  </div>

                  <LogFormField error={this.errorTips.wxbot.isShow ? this.errorTips.wxbot.message : undefined} data-is-show-error-msg={String(this.errorTips.wxbot.isShow)}>
                    <TPopup
                      attach='body'
                      showArrow
                      popperOptions={{ strategy: 'fixed', modifiers: [{ name: 'offset', options: { offset: [0, 8] } }] }}
                      v-slots={{
                        content: () => (
                          <div>
                            {this.$t('获取会话ID方法')}: <br />
                            {this.$t('1.群聊列表右键添加群机器人: 蓝鲸监控上云')}
                            <br />
                            {this.$t(`2.手动 @蓝鲸监控上云 并输入关键字'会话ID'`)}
                            <br />
                            {this.$t('3.将获取到的会话ID粘贴到输入框,使用逗号分隔')}
                          </div>
                        ),
                      }}
                      placement='bottom-left'
                      trigger='click'
                    >
                      <t-input-adornment
                        v-slots={{ prepend: () => (
                            <span class='t-input-adornment__text'>
                              <div class='group-text'>{this.$t('群ID')}</div>
                            </span>
                          ) }}
                        ref='wxbot-input'
                        style='width: 465px;'
                      >
                        <t-input
                          v-model={this.subscriberInput.wxbot}
                          disabled={!this.formData.channels[2].is_enabled}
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
              class='no-relative'
              label={this.$t('发送频率')}
              name='frequency'
              required-mark
            >
              <TRadioGroup v-model={this.formData.frequency.type}>
                <TRadio value={FrequencyType.hourly}>{this.$t('按小时')}</TRadio>
                <TRadio value={FrequencyType.dayly}>{this.$t('按天')}</TRadio>
                <TRadio value={FrequencyType.weekly}>{this.$t('按周')}</TRadio>
                <TRadio value={FrequencyType.monthly}>{this.$t('按月')}</TRadio>
                <TRadio value={FrequencyType.onlyOnce}>{this.$t('仅一次')}</TRadio>
              </TRadioGroup>

              {this.formData.frequency.type === FrequencyType.hourly && (
                <t-select
                  v-slots={{
                    panelBottomContent: () => (
                      <div style='padding: 10px 0;'>
                        <t-input
                          id='customHourInput'
                          value={this.customHourInput}
                          placeholder={this.$t('输入自定义小时，按 Enter 确认')}
                          size='small'
                          type='number'
                          onEnter={() => {
                            // 添加自定义 发送频率 ，如果输入有重复要直接选中。
                            let inputNumber = Number(this.customHourInput);
                            if (!inputNumber) {
                              return TDesignMessage("warning", { content: this.$t('请输入有效数值') });
                            }
                            const minNum = 0.5;
                            const maxNum = 24;
                            if (inputNumber > maxNum) {
                              inputNumber = maxNum;
                              this.customHourInput = String(inputNumber);
                            }
                            if (inputNumber < minNum) {
                              inputNumber = minNum;
                              this.customHourInput = String(inputNumber);
                            }
                            const isHasDuplicatedNum = hourOption.find(item => item.id === inputNumber);
                            if (!isHasDuplicatedNum) {
                              hourOption.push({ id: inputNumber, name: this.$t('{0}小时', [inputNumber]) });
                            }
                            this.frequency.hour = inputNumber;
                            this.customHourInput = '';
                            this.frequencyHourVisible = false;
                          }}
                          // 只允许输入正整数
                          onChange={(value: string | number | undefined, context?: { e?: Event }) => {
                            const rawValue = (context?.e?.target as HTMLInputElement | null)?.value ?? String(value ?? '');
                            this.customHourInput = rawValue.replace(/^(0+)|[^\d]+/g, '');
                          }}
                        />
                      </div>
                    ),
                  }}
                  style='width: 240px;'
                  v-model={this.frequency.hour}
                  clearable={false}
                  popupProps={{ overlayClassName: 'bklog-native-select-popup' }}
                  popupVisible={this.frequencyHourVisible}
                  onPopupVisibleChange={(visible: boolean) => { this.frequencyHourVisible = visible; }}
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
                this.formData.frequency.type,
              ) && (
                <div style='display: flex; align-items: center;'>
                  {this.formData.frequency.type === 3 && (
                    <t-select
                      popupProps={{ overlayClassName: 'bklog-native-select-popup' }}
                      style='width: 160px; margin-right: 10px; height: 32px;'
                      v-model={this.frequency.week_list}
                      clearable={false}
                      multiple
                    >
                      {weekList.map(item => {
                        return (
                          <t-option
                            value={item.id}
                            key={item.id}
                            label={String(item.name ?? item.id ?? '')}
                          />
                        );
                      })}
                    </t-select>
                  )}
                  {this.formData.frequency.type === FrequencyType.monthly && (
                    <t-select
                      popupProps={{ overlayClassName: 'bklog-native-select-popup' }}
                      style='width: 160px; margin-right: 10px; height: 32px;'
                      v-model={this.frequency.day_list}
                      clearable={false}
                      multiple
                    >
                      {new Array(31).fill('').map((item, index) => {
                        return (
                          <t-option
                            value={index + 1}
                            key={`${index + 1}-${item}`}
                            label={String(index + 1 + this.$t('号').toString() ?? index + 1 ?? '')}
                          />
                        );
                      })}
                    </t-select>
                  )}
                  <TTimePicker
                    style='width: 130px;'
                    v-model={this.frequency.run_time}
                    format='HH:mm:ss'
                    clearable={false}
                    placeholder={this.$t('选择时间范围')}
                  />
                  {/* 该复选值不需要提交，后续在编辑的时候需要通过 INCLUDES_WEEKEND 和 weekList 去判断即可 */}
                  {this.formData.frequency.type === FrequencyType.dayly && (
                    <TCheckbox
                      style='margin-left: 10px;'
                      v-model={this.isIncludeWeekend}
                    >
                      {this.$t('包含周末')}
                    </TCheckbox>
                  )}
                </div>
              )}

              {this.formData.frequency.type === FrequencyType.onlyOnce && (
                <div>
                  <TDatePicker
                    style='width: 168px;'
                    value={this.frequency.only_once_run_time}
                    clearable={false}
                    enableTimePicker
                    format='YYYY-MM-DD HH:mm:ss'
                    valueType='YYYY-MM-DD HH:mm:ss'
                    onChange={value => (this.frequency.only_once_run_time = String(value ?? ''))}
                  />
                </div>
              )}
            </t-form-item>

            {this.formData.frequency.type !== FrequencyType.onlyOnce && (
              <t-form-item
                class='no-relative'
                help={this.$t('有效期内，订阅任务将正常发送；超出有效期，则任务失效，停止发送。')}
                label={this.$t('任务有效期')}
                name='timerange'
                required-mark
              >
                <TDatePicker
                  style='width: 220px;'
                  value={this.timerange.start}
                  clearable={false}
                  placeholder={`${this.$t('如')}: 2019-01-30 12:12:21`}
                  enableTimePicker
                  format='YYYY-MM-DD HH:mm:ss'
                  valueType='YYYY-MM-DD HH:mm:ss'
                  onChange={value => {
                    this.timerange.start = String(value ?? '');
                    this.handleTimeRangeChange([this.timerange.start, this.timerange.end]);
                  }}
                />
                <span style='padding: 0 10px;'>-</span>
                <TDatePicker
                  style='width: 220px;'
                  class='effective-end'
                  value={this.timerange.end}
                  placeholder={this.$t('永久')}
                  enableTimePicker
                  format='YYYY-MM-DD HH:mm:ss'
                  valueType='YYYY-MM-DD HH:mm:ss'
                  clearable
                  onChange={value => {
                    this.timerange.end = String(value ?? '');
                    this.handleTimeRangeChange([this.timerange.start, this.timerange.end]);
                  }}
                />
              </t-form-item>
            )}
          </t-form>
        </div>
      </div>
    );
  }
}
export default ofType().convert(QuickCreateSubscription);
