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


import { showConfirmation } from '@/shared/ui/dialog/show-confirmation';
import { useApplicationStore } from '@/app/state/domains/application-store';
import {
  DateRangePicker as TDateRangePicker,
  RadioGroup as TRadioGroup,
  Radio as TRadio,
  type DateRangeValue,
} from 'tdesign-vue-next';

import { MessagePlugin as TDesignMessage, Button as TButton } from 'tdesign-vue-next';
import { ServicesInstance } from '@/platform/services';

import { defineComponent, ref, watch } from 'vue';



import { BK_LOG_STORAGE } from '@/app/state/store.type.ts';

import { t } from '@/shared/composables/use-locale';
import { createChangeDetector } from '@/shared/lib/change-detector';
import { TRIGGER_FREQUENCY_OPTIONS, CLIENT_TYPE_OPTIONS, TASK_STAGE_OPTIONS, SUSTAIN_TIME_OPTIONS } from '../constant';



import './index.scss';

export default defineComponent({
  name: 'CollectionSlider',
  props: {
    showSlider: {
      type: Boolean,
      default: false,
    },
    logData: {
      type: Object,
      default: () => null,
    },
    operateType: {
      type: String,
      default: 'create',
    },
  },
  emits: ['cancel-slider', 'updated-table', "updatedTable", "cancelSlider"],
  setup(props, { emit }) {
    const store = useApplicationStore();

    const confirmLoading = ref(false); // 确认按钮加载状态
    const formData = ref({
      task_name: '', // 任务名称
      openid: '', // openid
      scene: TASK_STAGE_OPTIONS[1].value, // 任务阶段
      platform: CLIENT_TYPE_OPTIONS[0].value, // 客户端类型
      frequency: TRIGGER_FREQUENCY_OPTIONS[0].value, // 触发频率
      trigger_duration: SUSTAIN_TIME_OPTIONS[0].value, // 持续触发时长(单位 s)
      log_path: '', // 日志路径
      max_file_num: 100, // 最大文件个数
      fileModifyTimeRange: [new Date(), new Date()] as DateRangeValue, // 文件修改时间范围
      comment: '', // 备注
    });
    const detector = createChangeDetector(() => ({
      bk_biz_id: store.storage[BK_LOG_STORAGE.BK_BIZ_ID],
      form: formData.value,
    }));
    const formRef = ref(null);

    // 通用表单验证规则
    const basicRules = {
      required: true,
      trigger: 'blur',
    };

    // 文件修改时间范围的自定义验证规则
    const dateRangeRule = {
      required: true,
      trigger: 'all',
      validator: (value: DateRangeValue) => {
        if (!Array.isArray(value) || value.length !== 2 || value.some(time => time == null || time === '')) {
          return false;
        }
        const [start, end] = value.map(time => time instanceof Date ? time.getTime() : new Date(time).getTime());
        return Number.isFinite(start) && Number.isFinite(end) && start <= end;
      },
    };

    const formRules = {
      task_name: [basicRules],
      openid: [basicRules],
      scene: [basicRules],
      frequency: [basicRules],
      trigger_duration: [basicRules],
      log_path: [basicRules],
      max_file_num: [basicRules],
      fileModifyTimeRange: [dateRangeRule],
    };

    // 确认提交表单逻辑
    const handleConfirm = async () => {
      try {
        // 先进行表单验证
        const isValid = await formRef.value.validate();
        // TDesign 校验失败时返回字段错误对象，只有 true 允许提交。
        if (isValid !== true) {
          return;
        }

        // 设置提交按钮为加载状态
        confirmLoading.value = true;

        const postData = {
          bk_biz_id: store.storage[BK_LOG_STORAGE.BK_BIZ_ID],
          task_name: formData.value.task_name,
          openid: formData.value.openid,
          scene: formData.value.scene,
          platform: formData.value.platform,
          frequency: formData.value.frequency,
          log_path: formData.value.log_path,
          max_file_num: formData.value.max_file_num,
          start_time: formData.value.fileModifyTimeRange[0],
          end_time: formData.value.fileModifyTimeRange[1],
          comment: formData.value.comment,
        };

        // 如果频率为持续触发，添加trigger_duration字段
        if (formData.value.frequency === 'sustain') {
          postData.trigger_duration = formData.value.trigger_duration;
        }

        // 调用接口提交数据
        await ServicesInstance.collect.createCollectionTask({
          data: postData,
        });
        TDesignMessage("success", { content: t('保存成功'), duration: 1500 });

        // 通知父组件刷新列表
        emit('updated-table');
      } catch (error) {
        // 捕获异常并输出
        console.warn('提交失败:', error);
      } finally {
        // 关闭加载状态
        confirmLoading.value = false;
      }
    };

    // 初始化表单数据
    const initFormData = () => {
      formData.value = {
        task_name: '',
        openid: '',
        scene: TASK_STAGE_OPTIONS[1].value,
        platform: CLIENT_TYPE_OPTIONS[0].value,
        frequency: TRIGGER_FREQUENCY_OPTIONS[0].value,
        trigger_duration: SUSTAIN_TIME_OPTIONS[0].value,
        log_path: '',
        max_file_num: 100,
        fileModifyTimeRange: [new Date(), new Date()],
        comment: '',
      };
    };

    // 设置表单数据
    const setFormData = (data: Record<string, any>) => {
      formData.value = {
        task_name: data.task_name,
        openid: data.openid,
        scene: data.scene,
        platform: data.platform,
        frequency: data.frequency,
        trigger_duration: data.trigger_duration || SUSTAIN_TIME_OPTIONS[0].value,
        log_path: data.log_path,
        max_file_num: data.max_file_num,
        fileModifyTimeRange: [data.start_time, data.end_time].map(time => time == null || time === '' ? '' : new Date(time)),
        comment: '',
      };
    };

    // 取消操作/关闭侧滑弹窗
    const handleCancel = () => {
      if (props.operateType === 'view' || !detector.hasChanges()) {
        emit('cancel-slider');
        return;
      }
      showConfirmation({
        title: t('确认离开当前页？'),
        subTitle: t('离开将会导致未保存信息丢失'),
        okText: t('离开'),
        cancelText: t('取消'),
        confirmFn: () => emit('cancel-slider'),
      });
    };

    // 监听showSlider变化
    watch(
      () => props.showSlider,
      newVal => {
        detector.reset();
        if (newVal && props.logData) {
          setFormData(props.logData);
        } else {
          initFormData();
        }
        if (newVal) {
          detector.captureBaseline();
        }
      },
      { immediate: true },
    );

    // 根据操作类型获取标题
    const getTitleByOperateType = () => {
      switch (props.operateType) {
        case 'create':
          return t('新建采集');
        case 'clone':
          return t('克隆采集');
        case 'view':
          return t('查看采集');
        default:
          return t('新建采集');
      }
    };

    // 根据客户端类型值获取对应的标签
    const getClientTypeLabel = (platformValue: string) => {
      const clientType = CLIENT_TYPE_OPTIONS.find(option => option.value === platformValue);
      return clientType ? clientType.label : '-';
    };

    // 根据触发频率值获取对应的标签
    const getTriggerFrequencyLabel = (frequencyValue: string) => {
      const frequency = TRIGGER_FREQUENCY_OPTIONS.find(option => option.value === frequencyValue);
      return frequency ? frequency.label : '-';
    };

    // 根据持续触发时长值获取对应的标签
    const getSustainTimeLabel = (durationValue: number) => {
      const duration = SUSTAIN_TIME_OPTIONS.find(option => option.value === durationValue);
      return duration ? duration.label : '-';
    };

    return () => (
      <t-drawer
        v-slots={{
          body: () => (props.showSlider) ? (
            <>
              {/* 新建、克隆 */}
              {props.operateType !== 'view' && (
                <div class='new-collection-container'>
                  <t-form required-mark-position='right'
                    label-width={158}
                    ref={formRef}
                    {...{
                      ...{
                        data: formData.value,
                        rules: formRules,
                      },
                    }}
                  >
                    <t-form-item
                      label={t('任务名称')}
                      required-mark
                      name='task_name'
                    >
                      <t-input
                        value={formData.value.task_name}
                        onChange={(value: string) => (formData.value.task_name = value)}
                        placeholder=''
                      />
                    </t-form-item>
                    <t-form-item
                      label='openid'
                      required-mark
                      name='openid'
                    >
                      <t-textarea
                        value={formData.value.openid}
                        onChange={(value: string) => (formData.value.openid = value)}
                        placeholder={t('多个 openid 用「换行」分隔')}
                      />
                    </t-form-item>
                    <t-form-item
                      label={t('任务阶段')}
                      required-mark
                      name='scene'
                    >
                      <TRadioGroup
                        value={formData.value.scene}
                        onChange={(value) => { if (typeof value === 'number') ((value: number) => (formData.value.scene = value))(value); }}
                      >
                        {TASK_STAGE_OPTIONS.map(option => (
                          <TRadio value={option.value}>{option.label}</TRadio>
                        ))}
                      </TRadioGroup>
                    </t-form-item>
                    <t-form-item
                      label={t('客户端类型')}
                      required-mark
                      name='platform'
                    >
                      <TRadioGroup
                        value={formData.value.platform}
                        onChange={(value) => { if (typeof value === 'string') ((value: string) => (formData.value.platform = value))(value); }}
                        class='client-type-radio-group'
                      >
                        {CLIENT_TYPE_OPTIONS.map(option => (
                          <TRadio value={option.value}>{option.label}</TRadio>
                        ))}
                      </TRadioGroup>
                    </t-form-item>
                    <t-form-item
                      label={t('触发频率')}
                      required-mark
                      name='frequency'
                    >
                      <TRadioGroup
                        value={formData.value.frequency}
                        onChange={(value) => { if (typeof value === 'string') ((value: string) => (formData.value.frequency = value))(value); }}
                      >
                        {TRIGGER_FREQUENCY_OPTIONS.map(option => (
                          <TRadio value={option.value}>{option.label}</TRadio>
                        ))}
                      </TRadioGroup>
                    </t-form-item>
                    {formData.value.frequency === 'sustain' && (
                      <t-form-item
                        label={t('持续触发时长')}
                        required-mark
                        help={t('持续触发时长')}
                        name='trigger_duration'
                      >
                        <t-select
                          clearable
                          popupProps={{ overlayClassName: 'bklog-native-select-popup' }}
                          value={formData.value.trigger_duration}
                          onChange={(value: number) => (formData.value.trigger_duration = value)}
                          style='width: 200px;'
                        >
                          {SUSTAIN_TIME_OPTIONS.map(option => (
                            <t-option
                              value={option.value}
                              key={option.value}
                              label={String(option.label ?? option.value ?? '')}
                            />
                          ))}
                        </t-select>
                      </t-form-item>
                    )}
                    <t-form-item
                      label={t('日志路径')}
                      required-mark
                      name='log_path'
                      help={t('日志路径')}
                    >
                      <t-textarea
                        value={formData.value.log_path}
                        onChange={(value: string) => (formData.value.log_path = value)}
                      />
                    </t-form-item>
                    <t-form-item
                      label={t('最大文件个数')}
                      required-mark
                      name='max_file_num'
                    >
                      <t-input
                        type='number'
                        value={formData.value.max_file_num}
                        onChange={(value: number) => (formData.value.max_file_num = value)}
                        placeholder=''
                      />
                    </t-form-item>
                    <t-form-item
                      label={t('文件修改时间范围')}
                      required-mark
                      name='fileModifyTimeRange'
                    >
                      <TDateRangePicker
                        value={formData.value.fileModifyTimeRange}
                        enableTimePicker
                        valueType='Date'
                        format='YYYY-MM-DD HH:mm:ss'
                        placeholder={[t('开始时间'), t('结束时间')]}
                        clearable
                        style={{ width: '100%' }}
                        onChange={(value: DateRangeValue) => (formData.value.fileModifyTimeRange = value)}
                      />
                    </t-form-item>
                    <t-form-item required-mark={false} label={t('备注')}>
                      <t-textarea
                        value={formData.value.comment}
                        onChange={(value: string) => (formData.value.comment = value)}
                      />
                    </t-form-item>
                    {props.operateType !== 'view' && (
                      <t-form-item required-mark={false} class='button-group'>
                        <TButton
                          theme='primary'
                          {...({ title: '提交' } satisfies import('vue').HTMLAttributes)}
                          class='button-submit'
                          loading={confirmLoading.value}
                          onClick={handleConfirm}
                        >
                          {t('提交')}
                        </TButton>
                        <TButton theme="default"
                          {...({ title: '取消' } satisfies import('vue').HTMLAttributes)}
                          onClick={handleCancel}
                        >
                          {t('取消')}
                        </TButton>
                      </t-form-item>
                    )}
                  </t-form>
                </div>
              )}
              {/* 查看 */}
              {props.operateType === 'view' && (
                <div class='view-collection-container'>
                  <div>
                    <span>{t('任务 ID')}</span>
                    <span>{props.logData.task_id || '-'}</span>
                  </div>
                  <div>
                    <span>{t('任务名称')}</span>
                    <span>{props.logData.task_name || '-'}</span>
                  </div>
                  <div>
                    <span>{'openid'}</span>
                    <span>{props.logData.openid?.split('\n').join(';') || '-'}</span>
                  </div>
                  <div>
                    <span>{t('任务状态')}</span>
                    <span>{props.logData.status_name || '-'}</span>
                  </div>
                  <div>
                    <span>{t('任务阶段')}</span>
                    <span>{props.logData.scene_name || '-'}</span>
                  </div>
                  <div>
                    <span>{t('创建人')}</span>
                    <span>
                      <bk-user-display-name user-id={props.logData.created_by}></bk-user-display-name>
                    </span>
                  </div>
                  <div>
                    <span>{t('创建时间')}</span>
                    <span>{props.logData.created_at || '-'}</span>
                  </div>
                  <div>
                    <span>{t('日志路径')}</span>
                    <span>{props.logData.log_path || '-'}</span>
                  </div>
                  <div>
                    <span>{t('触发频率')}</span>
                    <span>{getTriggerFrequencyLabel(props.logData.frequency)}</span>
                  </div>
                  {props.logData.frequency === 'sustain' && (
                    <div>
                      <span>{t('持续触发时长')}</span>
                      <span>{getSustainTimeLabel(props.logData.trigger_duration)}</span>
                    </div>
                  )}
                  <div>
                    <span>{t('客户端类型')}</span>
                    <span>{getClientTypeLabel(props.logData.platform) || '-'}</span>
                  </div>
                  <div>
                    <span>{t('最大文件个数')}</span>
                    <span>{props.logData.max_file_num || '-'}</span>
                  </div>
                  <div>
                    <span>{t('备注')}</span>
                    <span>{props.logData.comment || '-'}</span>
                  </div>
                </div>
              )}
            </>
          ) : null,
        }}
        size={typeof (678) === 'number' ? (678) + 'px' : (678)}
        drawerClassName={'bklog-compat-drawer'}
        closeOnOverlayClick={true}
        closeOnEscKeydown={true}
        footer={false}
        attach={'body'}
        visible={props.showSlider}
        header={getTitleByOperateType()}
        onClose={() => { (handleCancel)(); }}
      ></t-drawer>
    );
  },
});
