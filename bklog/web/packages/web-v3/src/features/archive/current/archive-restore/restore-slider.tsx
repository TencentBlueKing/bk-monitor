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
import { assertValidForm } from '@/shared/ui/form/validate';
import EmptyStatus from '@/shared/ui/empty-status/index.vue';
import { renderDrawerFormSkeleton } from '@/shared/ui/loading/drawer-skeleton';
import { useApplicationStore } from '@/app/state/domains/application-store';
import { useGlobalsStore } from '@/app/state/domains/globals-store';


import {
  MessagePlugin as TDesignMessage,
  Button as TButton,
  DatePicker as TDatePicker,
  DateRangePicker as TDateRangePicker,
  type DateRangeValue,
} from 'tdesign-vue-next';
import dayjs from 'dayjs';
import { ServicesInstance } from '@/platform/services';

import { defineComponent, ref, reactive, computed, watch, onMounted } from 'vue';
import * as authorityMap from '@/shared/lib/authority-map';
import { createChangeDetector } from '@/shared/lib/change-detector';
import useLocale from '@/shared/composables/use-locale';



import ValidateUserSelector from '@/shared/ui/user-selector/index';

import './restore-slider.scss';

export default defineComponent({
  name: 'RestoreSlider',
  components: {
    ValidateUserSelector,
  },
  props: {
    // 是否显示侧滑
    showSlider: {
      type: Boolean,
      default: false,
    },
    // 编辑回溯数据
    editRestore: {
      type: Object,
      default: null,
    },
    // 归档ID
    archiveId: {
      type: Number,
      default: null,
    },
    onHandleCancelSlider: { type: Function },
    onHandleUpdatedTable: { type: Function },
  },
  emits: ['handleCancelSlider', 'handleUpdatedTable'],

  setup(props, { emit }) {
    const store = useApplicationStore();
    const { t } = useLocale(); // 获取国际化函数
    const validateForm = ref<any>(null); // 表单验证引用

    const confirmLoading = ref(false); // 确认按钮加载状态
    const sliderLoading = ref(false);
    const initializationFailed = ref(false);
    let initializationRequest = 0;
    const archiveList = ref<any[]>([]); // 归档列表
    const retentionDaysList = ref<any[]>([]); // 过期天数列表

    // 表单数据
    const formData = reactive({
      index_set_name: '',
      archive_config_id: '',
      datePickerValue: ['', ''],
      datePickerExpired: '',
      expired_time: '',
      notice_user: [],
      start_time: '',
      end_time: '',
    });
    const detector = createChangeDetector(() => ({
      ...formData,
      archive_config_id: String(formData.archive_config_id ?? ''),
      datePickerValue: formData.datePickerValue.length ? formData.datePickerValue : ['', ''],
    }));

    // 表单验证规则
    const basicRules = reactive({});
    const requiredRules = {
      required: true,
      trigger: 'blur',
    };

    // 过期时间选择器配置
    const disableExpiredDate = (time: string | number | Date) =>
      (time instanceof Date ? time : new Date(time)).getTime() < Date.now();

    const bkBizId = computed(() => store.bkBizId); // 业务ID
    const globalsData = computed(() => useGlobalsStore().globalsData); // 全局数据
    const authorityMapComputed = computed(() => authorityMap); // 权限映射

    // 是否为编辑模式
    const isEdit = computed(() => props.editRestore !== null);

    // 获取归档列表
    const getArchiveList = async (request: number) => {
      const query = {
        bk_biz_id: bkBizId.value,
      };

      const res = await ServicesInstance.archive.getAllArchives({ query });
      if (request !== initializationRequest) return;
      archiveList.value = res.data || [];

      if (!isEdit.value && archiveList.value.length) {
        formData.archive_config_id = archiveList.value[0].archive_config_id || '';
        handleArchiveChange(archiveList.value[0].archive_config_id);
      }
    };

    // 更新天数列表
    const updateDaysList = () => {
      const retentionDaysListData = [...(globalsData.value.storage_duration_time ?? [])].filter(item => {
        return item.id;
      });
      retentionDaysList.value = retentionDaysListData;
    };

    // 归档项变更处理
    const handleArchiveChange = (nval: any) => {
      const selectArchive = archiveList.value.find(el => el.archive_config_id === nval);
      const date = new Date();
      const year = date.getFullYear();
      const month = date.getMonth() * 1 + 1 >= 10 ? date.getMonth() * 1 + 1 : `0${date.getMonth() * 1 + 1}`;
      const day = date.getDate() >= 10 ? date.getDate() : `0${date.getDate()}`;
      const hour = date.getHours() >= 10 ? date.getHours() : `0${date.getHours()}`;
      const min = date.getMinutes() >= 10 ? date.getMinutes() : `0${date.getMinutes()}`;
      const dateStr = `${year}${month}${day}${hour}${min}`;
      formData.index_set_name = selectArchive ? `${selectArchive?.instance_name}-${t('回溯')}-${dateStr}` : '';
    };

    // 时间范围变更处理
    const handleTimeChange = (val: DateRangeValue) => {
      formData.datePickerValue = val.map(String);
      formData.start_time = formData.datePickerValue[0] || '';
      formData.end_time = formData.datePickerValue[1] || '';
    };

    // 过期时间变更处理
    const handleExpiredChange = (val: any) => {
      formData.expired_time = val;
    };

    // 取消处理
    const handleCancel = () => {
      if (!detector.hasChanges()) {
        emit('handleCancelSlider');
        return;
      }
      showConfirmation({
        title: t('确认离开当前页？'),
        subTitle: t('离开将会导致未保存信息丢失'),
        okText: t('离开'),
        cancelText: t('取消'),
        confirmFn: () => emit('handleCancelSlider'),
      });
    };

    // 确认提交表单逻辑
    const handleConfirm = async () => {
      if (sliderLoading.value || confirmLoading.value || !validateForm.value) return;
      confirmLoading.value = true;
      try {
        // 验证表单
        await assertValidForm(validateForm.value);

        // 确定请求URL和参数
        let url = ServicesInstance.archive.createRestore;
        const params: any = {};
        let paramsData: any = {
          ...formData,
          bk_biz_id: bkBizId.value,
        };

        // 删除不需要的字段
        const { datePickerValue: _datePickerValue, datePickerExpired: _datePickerExpired, ...other } = paramsData;
        paramsData = other;

        // 编辑模式下的参数调整
        if (isEdit.value) {
          url = ServicesInstance.archive.editRestore;
          const { expired_time } = formData;
          const { restore_config_id: restoreConfigId } = props.editRestore;
          paramsData = {
            expired_time,
            restore_config_id: restoreConfigId,
          };
          params.restore_config_id = restoreConfigId;
        }

        // 调用接口提交数据
        await url({
          data: paramsData,
          params,
        });

        // 提示保存成功
        TDesignMessage("success", { content: t('保存成功'), duration: 1500 });

        // 通知父组件更新
        emit('handleUpdatedTable');
      } catch (error) {
        // 捕获异常并输出
        console.warn('提交失败:', error);
      } finally {
        // 关闭加载状态
        confirmLoading.value = false;
      }
    };

    // 渲染归档项选项
    const renderArchiveOptions = () => {
      return archiveList.value.map(option => (
        <t-option
          value={option.archive_config_id}
          key={option.archive_config_id}
          disabled={!option.permission[authorityMapComputed.value.MANAGE_COLLECTION_AUTH]}
          label={String(option.instance_name ?? option.archive_config_id ?? '')}
        >
          {option.instance_name}
        </t-option>
      ));
    };

    const initializeSlider = async () => {
      const request = ++initializationRequest;
      detector.reset();
      sliderLoading.value = true;
      initializationFailed.value = false;
      try {
        await getArchiveList(request);
        if (request !== initializationRequest) return;
        updateDaysList();

        if (isEdit.value) {
          const {
            index_set_name,
            archive_config_id,
            expired_time: expiredTime,
            notice_user,
            start_time: startTime,
            end_time: endTime,
          } = props.editRestore;

          Object.assign(formData, {
            index_set_name,
            archive_config_id,
            expired_time: expiredTime,
            notice_user,
            start_time: startTime,
            end_time: endTime,
            datePickerValue: [startTime, endTime].map(time => time ? dayjs(time).format('YYYY-MM-DD HH:mm') : ''),
            datePickerExpired: expiredTime,
          });
        } else {
          const { userMeta } = store;
          if (userMeta?.username) {
            formData.notice_user.push(userMeta.username);
          }
        }

        if (props.archiveId) {
          // 从归档列表新建回溯
          formData.archive_config_id = props.archiveId.toString();
        }
        detector.captureBaseline();
      } catch {
        if (request === initializationRequest) initializationFailed.value = true;
      } finally {
        if (request === initializationRequest) sliderLoading.value = false;
      }
    };

    watch(
      () => props.showSlider,
      val => {
        if (val) {
          void initializeSlider();
        } else {
          initializationRequest += 1;
          sliderLoading.value = false;
          // 清空表单数据
          Object.assign(formData, {
            index_set_name: '',
            archive_config_id: '',
            datePickerValue: ['', ''],
            expired_time: '',
            datePickerExpired: '',
            notice_user: [],
            start_time: '',
            end_time: '',
          });
        }
      },
      { immediate: true },
    );

    // 组件挂载时初始化验证规则
    onMounted(() => {
      Object.assign(basicRules, {
        index_set_name: [requiredRules],
        archive_config_id: [requiredRules],
        datePickerExpired: [requiredRules],
        datePickerValue: [
          {
            validator: (val: any) => {
              if (!Array.isArray(val) || val.length !== 2 || val.some(time => !time)) return false;
              const [start, end] = val.map(time => new Date(time).getTime());
              return Number.isFinite(start) && Number.isFinite(end) && start <= end;
            },
            trigger: 'all',
          },
        ],
        notice_user: [
          {
            validator: (val: any) => {
              return !!val.length;
            },
            trigger: 'blur',
          },
        ],
      });
    });

    // 侧滑组件主渲染
    return () => (
      <div class='restore-slider-container'>
        <t-drawer
          v-slots={{
            body: () => (props.showSlider) ? (
              <>
                <div
                  class='restore-slider-content'
                  aria-busy={sliderLoading.value}
                  v-loading={{ loading: sliderLoading.value, indicator: renderDrawerFormSkeleton }}
                >
                  {!sliderLoading.value && initializationFailed.value && (
                    <div class='bklog-table-empty-region'>
                      <EmptyStatus
                        emptyType='500'
                        onOperation={initializeSlider}
                      />
                    </div>
                  )}
                  {!sliderLoading.value && !initializationFailed.value && (
                    <t-form required-mark-position='right'
                      ref={validateForm}
                      class='king-form'
                      data-test-id='restore_div_addNewRestore'
                      label-align='top'
                      label-width={150}
                      {...{
                        ...{
                          data: formData,
                          rules: basicRules,
                        },
                      }}
                    >
                      {/* 索引集名称 */}
                      <t-form-item
                        label={t('索引集名称')}
                        name='index_set_name'
                        required-mark
                      >
                        <t-input
                          data-test-id='addNewRestore_input_indexSetName'
                          disabled={isEdit.value}
                          value={formData.index_set_name}
                          onChange={(val: string) => (formData.index_set_name = val)}
                          placeholder=''
                        />
                      </t-form-item>

                      {/* 归档项 */}
                      <t-form-item
                        label={t('归档项')}
                        name='archive_config_id'
                        required-mark
                      >
                        <t-select
                          clearable
                          popupProps={{ overlayClassName: 'bklog-native-select-popup' }}
                          data-test-id='addNewRestore_select_selectCollector'
                          disabled={isEdit.value}
                          value={formData.archive_config_id}
                          onChange={(val: any) => {
                            formData.archive_config_id = val;
                            handleArchiveChange(val);
                          }}
                        >
                          {renderArchiveOptions}
                        </t-select>
                      </t-form-item>

                      {/* 时间范围 */}
                      <t-form-item
                        label={t('时间范围')}
                        name='datePickerValue'
                        required-mark
                      >
                        <TDateRangePicker
                          disabled={isEdit.value}
                          enableTimePicker
                          format='YYYY-MM-DD HH:mm'
                          valueType='YYYY-MM-DD HH:mm'
                          placeholder={[t('开始时间'), t('结束时间')]}
                          clearable
                          style={{ width: '100%' }}
                          value={formData.datePickerValue}
                          onChange={handleTimeChange}
                        />
                      </t-form-item>

                      {/* 过期时间 */}
                      <t-form-item
                        label={t('过期时间')}
                        name='datePickerExpired'
                        required-mark
                      >
                        <TDatePicker
                          data-test-id='addNewRestore_div_datePickerExpired'
                          format='YYYY-MM-DD HH:mm'
                          valueType='YYYY-MM-DD HH:mm'
                          clearable
                          disableDate={disableExpiredDate}
                          value={formData.datePickerExpired}
                          onChange={value => {
                            formData.datePickerExpired = String(value ?? '');
                            handleExpiredChange(formData.datePickerExpired);
                          }}
                        />
                      </t-form-item>

                      {/* 结果通知人 */}
                      <t-form-item
                        label={t('结果通知人')}
                        name='notice_user'
                        required-mark
                      >
                        <ValidateUserSelector
                          customStyle='width: min(500px, 100%)'
                          value={formData.notice_user}
                          onChange={(val: string[]) => (formData.notice_user = val)}
                          disabled={isEdit.value}
                          data-test-id='addNewRestore_input_notifiedUser'
                        />
                      </t-form-item>

                      {/* 提交/取消按钮 */}
                      <t-form-item required-mark={false} style='margin-top: 30px'>
                        <TButton
                          class='king-button mr10'
                          data-test-id='addNewRestore_button_submit'
                          loading={confirmLoading.value}
                          disabled={confirmLoading.value}
                          theme='primary'
                          onClick={handleConfirm}
                        >
                          {t('提交')}
                        </TButton>
                        <TButton theme="default"
                          data-test-id='addNewRestore_button_cancel'
                          onClick={handleCancel}
                        >
                          {t('取消')}
                        </TButton>
                      </t-form-item>
                    </t-form>
                  )}
                </div>
              </>
            ) : null,
          }}
          size={'min(676px, 100vw)'}
          drawerClassName={'bklog-compat-drawer'}
          closeOnOverlayClick={true}
          showOverlay={true}
          closeOnEscKeydown={true}
          footer={false}
          attach={'body'}
          visible={props.showSlider}
          header={isEdit.value ? t('编辑回溯') : t('新建回溯')}
          onClose={() => { (handleCancel)(); }}
        ></t-drawer>
      </div>
    );
  },
});
