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

import { runDialogConfirmation, isDialogConfirming } from '@/shared/ui/dialog/run-dialog-confirmation';
import { showConfirmation } from '@/shared/ui/dialog/show-confirmation';
import { cloneDeep } from 'lodash-es';
import { defineAsyncComponent, defineComponent, ref, onMounted, computed, onBeforeUnmount, watch, nextTick } from 'vue';
import { Alert as TAlert, Select as TSelect } from 'tdesign-vue-next';
import { Switch as TSwitch, RadioGroup as TRadioGroup, Radio as TRadio, Checkbox as TCheckbox } from 'tdesign-vue-next';
import { Button as TButton, Dialog as TDialog, MessagePlugin as TDesignMessage } from 'tdesign-vue-next';

import { useApplicationStore } from '@/app/state/domains/application-store';
import { useGlobalsStore } from '@/app/state/domains/globals-store';
import { useCollectionStore } from '@/app/state/domains/collection-store';
import { ServicesInstance } from '@/platform/services';
import { renderCodeSampleSkeleton } from '@/shared/ui/loading/list-skeleton';
import { DropdownLoadingSkeleton } from '@/shared/ui/loading/skeleton';
import { useOverlayZIndex } from '@/shared/global/overlay';
import { Z_INDEX_LAYERS } from '@/shared/global/overlay/z-index-manager.js';
import type { EtlParams, EtlField, EtlConfigInput, CleanFormState, CleanTemplate, TemplateConfigSnapshot } from './clean-form.type';
import { renderCleaningFormSkeleton } from './form-skeleton';
import {
  loadCleanResultPreviewDialog,
  loadCleanTemplateDialog,
  loadGrokInput,
  loadReportLogSlider,
} from './preload';
import useLocale from '@/shared/composables/use-locale';
import { shouldValidateSpecifiedLogTime } from '@/features/collection/shared/specified-log-time';
import { isFeatureToggleOn } from '@/shared/composables/use-feature-toggle';
import { LocationQueryValue, useRoute } from 'vue-router';
import { useOperation } from '../../hook/useOperation';
import { useCollectList } from '../../hook/useCollectList';
import { showCollectSaveFailure, showMessage, showUnshownRequestError, visibleScopeSelectList } from '../../utils';
import { deepClone, deepEqual, judgeNumber, MAX_INT_VALUE } from '@/shared/lib/util';
import { createChangeDetector } from '@/shared/lib/change-detector';
import { usePageChangeDetector } from '@/shared/composables/use-page-change-detector';
import { resolveCleanTemplateDraft } from '@/features/management/manage-v2/utils/clean-template';
import FieldList from '../business-comp/step3/field-list';
import InfoTips from '../common-comp/info-tips';
import BklogPopover from '@/shared/ui/bklog-popover/index';
import GrokModeSwitch from '@/features/grok/current/components/grok-mode-switch';
import { useSpaceSelector } from '@/shared/composables/use-space-selector';
import * as authorityMap from '@/shared/lib/authority-map';
import {
  DEFAULT_EXPAND_DEPTH,
  EXT_JSON_EXPAND_DEPTH_TOGGLE,
  getExpandDepthLabel,
  isExpandDepthChanged,
  pickPublicExtJsonConfig,
  shouldSubmitExtJsonConfig,
  toExpandDepthSelect,
  toSubmitExpandDepth,
  UNLIMITED_EXPAND_DEPTH,
  type ExpandDepthSelect,
} from '@/features/collection/access/ext-json-expand-depth';
import { getCleanTypeLabel, getCleanTypeIcon } from '../business-comp/step3/clean-type';
import { isCollectionEditRoute } from './route-utils';
import { normalizeTimestampTimeZones, useLogTimeZone, type TimeFormat, type TimeZoneOption } from './log-timezone';
import type { ISelectItem, ISubmitOptions } from '../../type';

import './step3-clean.scss';

const GrokInput = defineAsyncComponent({
  loader: loadGrokInput,
  delay: 0,
});
const ReportLogSlider = defineAsyncComponent({
  loader: loadReportLogSlider,
  delay: 0,
});
const CleanTemplateDialog = defineAsyncComponent({
  loader: loadCleanTemplateDialog,
  delay: 0,
});
const CleanResultPreviewDialog = defineAsyncComponent({
  loader: loadCleanResultPreviewDialog,
  delay: 0,
});

export default defineComponent({
  name: 'StepClean',
  props: {
    configData: {
      type: Object,
      default: () => ({}),
    },
    scenarioId: {
      type: String,
      default: '',
    },
    isEdit: {
      type: Boolean,
      default: false,
    },
    /**
     * 是否为清洗模板
     */
    isTempField: {
      type: Boolean,
      default: false,
    },
    /**
     * 是否为clone模式
     */
    isClone: {
      type: Boolean,
      default: false,
    },
    /**
     * 是否从清洗列表进入
     */
    isCleanField: {
      type: Boolean,
      default: false,
    },
    /** 创建流程容器提供的采集下发状态 */
    collectStatus: {
      type: String,
      default: '',
    },
  },

  emits: ['next', 'prev', 'cancel', 'change-submit', "changeSubmit"],

  setup(props, { emit, expose }) {
    const store = useApplicationStore();
    const { t } = useLocale();
    const route = useRoute();
    const defaultRegex = '(?P<request_ip>[\\d.]+)[^[]+\\[(?P<request_time>[^]]+)\\]';
    const { cardRender } = useOperation();
    const { goListPage } = useCollectList();
    const showReportLogSlider = ref(false);
    const hasOpenedReportLogSlider = ref(false);
    const jsonText = ref({});
    const fieldListRef = ref();
    const grokModeEnabled = ref(true);
    let isUnmounted = false;
    let collectorRequestId = 0;
    let sampleRequestId = 0;
    /** 模板核心配置快照，仅用于判断保存模板时是否需要同步提醒 */
    const initialTemplateConfigSnapshot = ref<TemplateConfigSnapshot | null>(null);

    const templateDialogVisible = ref(false);
    const templateSaveConfirmVisible = ref(false);
    const templateSaveConfirmZIndex = useOverlayZIndex(templateSaveConfirmVisible);
    const templateName = ref('');
    const templateDescription = ref('');
    const templateCollectorCount = ref(0);
    const templateIndexSetCount = ref(0);
    /**
     * 应用模板前缓存之前填写的内容，方便后续重置
     */
    const cacheTemplateData = ref();
    /**
     * 清洗模式 - 分隔符 - 选中的分隔符
     */
    const delimiter = ref();

    const basicLoading = ref(false);
    /**
     * 指定日志时间校验报错信息
     */
    const timeCheckErrContent = ref('');
    /**
     * 路径元数据 - 路径样例
     */
    const pathExample = ref();
    const isDebugLoading = ref(false);
    const isPathDebugLoading = ref(false);
    /**
     * 日志样例
     */
    const logOriginal = ref('');
    const copyBuiltField = ref<EtlField[]>([]);
    const originParticipleState = ref('default');
    const cleaningModeList = [
      {
        label: t('JSON'),
        value: 'bk_log_json',
      },
      {
        label: t('分隔符'),
        value: 'bk_log_delimiter',
      },
      {
        label: t('正则表达式'),
        value: 'bk_log_regexp',
      },
    ];
    /**
     * 分词列表
     */
    const participleList = [
      {
        id: 'default',
        name: t('自然语言分词'),
      },
      {
        id: 'custom',
        name: t('自定义'),
      },
    ];
    const cleaningMode = ref('bk_log_text');
    const enableMetaData = ref(false);
    const loading = ref(false);
    const pendingAction = ref<ISubmitOptions['action'] | 'template' | 'saveAsTemplate'>();
    const showFooterProgress = computed(() =>
      loading.value && !templateDialogVisible.value && !templateSaveConfirmVisible.value,
    );
    const logOriginalLoading = ref(false);
    const pathExampleLoading = ref(false);
    /**
     * 是否刷新值
     */
    const isValueRefresh = ref(false);
    /** 选择清洗模板弹窗 */
    const cleanTemplateDialogVisible = ref(false);
    const hasOpenedCleanTemplateDialog = ref(false);
    /** 清洗结果预览弹窗 */
    const cleanResultPreviewDialogVisible = ref(false);
    const hasOpenedCleanResultPreviewDialog = ref(false);
    /** 当前选中的清洗模板（用于预览弹窗） */
    const currentSelectedTemplate = ref<CleanTemplate | null>(null);

    watch(showReportLogSlider, visible => {
      if (visible) {
        hasOpenedReportLogSlider.value = true;
      }
    });
    watch(cleanTemplateDialogVisible, visible => {
      if (visible) {
        hasOpenedCleanTemplateDialog.value = true;
      }
    });
    watch(cleanResultPreviewDialogVisible, visible => {
      if (visible) {
        hasOpenedCleanResultPreviewDialog.value = true;
      }
    });
    /** 正在预览、尚未确认应用的清洗模板 */
    const pendingSelectedTemplate = ref<CleanTemplate | null>(null);
    /** 当前采集项已经确认关联的清洗模板 ID */
    const cleanTemplateId = ref<number | null>(null);
    const initialCleanTemplateId = ref<number | null>(null);
    const cleanRuleMode = ref<'manual' | 'template'>('manual');
    const isTemplateBound = computed(() => cleanRuleMode.value === 'template' && cleanTemplateId.value !== null);

    const visibleBkBiz = ref<(string | number)[]>([]);
    const { nativeSpaceOptions } = useSpaceSelector(visibleBkBiz, { isUseMark: false });
    const cacheVisibleList = ref<(string | number)[]>([]);
    /**
     * 采集项下拉选项
     */
    const cleanCollectorList = ref<{ collector_config_id: number; collector_config_name: string; permission?: Record<string, boolean>; [key: string]: unknown }[]>([]);
    const cleanCollectorId = ref();
    const indexSetSelectLoading = ref(false);

    const builtInFieldsList = ref<EtlField[]>([]);
    const defaultParticipleStr = ref('@&()=\'",;:<>[]{}/ \\n\\t\\r\\\\');
    const globalsData = computed(() => useGlobalsStore().globalsData as {
      data_delimiter?: ISelectItem[];
      field_date_format?: TimeFormat[];
      time_zone?: TimeZoneOption[];
    });
    const curCollect = computed(() => useCollectionStore().curCollect);
    const bkBizId = computed(() => store.bkBizId);
    const spaceUid = computed(() => store.spaceUid);
    const mySpaceList = computed(() => store.mySpaceList);

    const showCardConfig = computed(() => {
      let list = props.isTempField
        ? cardConfig.value.filter(item => item.key !== 'visibilitySettings')
        : cardConfig.value.filter(item => !['basicInfo', 'visibilitySettings'].includes(item.key));
      // 未开启清洗时不显示"清洗结果"卡片
      if (!isClean.value) {
        list = list.filter(item => item.key !== 'cleanResult');
      }
      return list;
    });
    /**
     * 分隔符
     */
    const globalDataDelimiter = computed<ISelectItem[]>(() => globalsData.value?.data_delimiter || []);
    /**
     * 时间格式
     */
    const fieldDateFormat = computed(() => globalsData.value?.field_date_format || []);
    /**
     * 时区
     */
    const timeZone = computed(() => [...(globalsData.value?.time_zone || [])].reverse());

    /**
     * 是否为编辑
     */
    const isUpdate = computed(() => isCollectionEditRoute(route.name) && props.isEdit);
    const isEditTemp = computed(() => route.name === 'clean-template-edit');

    const createDefaultEtlParams = () => ({
      retain_original_text: true,
      original_text_is_case_sensitive: false,
      original_text_tokenize_on_chars: '',
      separator_regexp: '',
      separator: '',
      retain_extra_json: false,
      enable_retain_content: true, // 保留失败日志
      path_regexp: '', // 采集路径分割的正则
      metadata_fields: [],
    });

    const formData = ref<CleanFormState>({
      // 最后一次正确的结果，保存以此数据为准
      table_id: '',
      etl_config: 'bk_log_json',
      etl_params: createDefaultEtlParams(),
      etl_fields: [],
      fields: [],
      visible_type: 'current_biz', // 可见范围单选项
      visible_bk_biz_id: [] as (string | number)[], // 多个业务
      log_original: '',
      log_reporting_time: true, // 日志上报时间
      field_name: '',
      time_format: '',
      time_zone: '' as number | string,
    });
    const { isTimestamp, formatHasTimeZone, parsedTimeZone, isTimeZoneLocked, changeTimeFormat } = useLogTimeZone(
      formData,
      fieldDateFormat,
      timeZone,
      isTemplateBound,
    );
    const timeZoneTip = computed(() => {
      if (isTemplateBound.value || !formData.value.time_format) return '';
      if (isTimeZoneLocked.value && parsedTimeZone.value) {
        return t('已从预览值解析为 {timezone}。', { timezone: parsedTimeZone.value.name });
      }
      return formatHasTimeZone.value
        ? t('时间格式包含时区，但预览值中未识别到，请手动选择。')
        : t('时间格式不含时区，请选择该时间实际所在的时区。');
    });
    /** 动态字段解析层级下拉值 */
    const expandDepthSelect = ref<ExpandDepthSelect>(DEFAULT_EXPAND_DEPTH);
    const sessionLastExpandDepth = ref<ExpandDepthSelect | null>(null);
    const originHadExtJsonConfig = ref(false);
    const originRetainExtraJson = ref(false);
    const originExpandDepthSelect = ref<ExpandDepthSelect | null>(null);
    const expandDepthInited = ref(false);
    const isChangingExpandDepth = ref(false);
    const expandDepthExampleVisible = ref(false);
    const expandDepthExampleZIndex = useOverlayZIndex(expandDepthExampleVisible);
    const expandDepthExampleInput = `{
  "__ext_json": {
    "trace_id": "abc123",
    "service": {
      "name": "order",
      "labels": {
        "region": "shanghai",
        "zone": "ap-1"
      }
    }
  }
}`;
    const copyText = ref<Record<string, string>>({});
    const rowTemplate = ref({
      alias_name: '',
      description: '',
      field_type: 'string',
      is_case_sensitive: false,
      is_analyzed: false,
      is_built_in: false,
      is_delete: false,
      is_dimension: false,
      is_time: false,
      value: '',
      option: {
        time_format: '',
        time_zone: '',
      },
      // 是否是自定义分词
      tokenize_on_chars: '',
      participleState: 'default',
    });

    /** 将接口清洗配置统一转换为表单数据及其派生 UI 状态 */
    const applyEtlConfigToForm = <T extends EtlConfigInput>(data: T): T => {
      const appliedConfig = cloneDeep(data);
      const cleanType = appliedConfig.clean_type ?? appliedConfig.etl_config ?? formData.value.etl_config;
      const sourceEtlParams = appliedConfig.etl_params ?? {};
      if (
        typeof sourceEtlParams.enable_retain_content !== 'boolean' &&
        typeof sourceEtlParams.record_parse_failure === 'boolean'
      ) {
        sourceEtlParams.enable_retain_content = sourceEtlParams.record_parse_failure;
      }
      const etlParams = {
        ...createDefaultEtlParams(),
        ...sourceEtlParams,
        metadata_fields: sourceEtlParams.metadata_fields ?? [],
      };
      const etlFields = (appliedConfig.etl_fields ?? []).map(item => ({
        ...rowTemplate.value,
        ...item,
        option: {
          ...rowTemplate.value.option,
          ...item.option,
        },
      }));
      const timeField = etlFields.find(item => item.is_time);

      formData.value = {
        ...formData.value,
        etl_config: cleanType,
        etl_params: etlParams,
        etl_fields: etlFields,
        log_reporting_time: !timeField,
        field_name: timeField?.field_name ?? '',
        time_format: timeField?.option?.time_format ?? '',
        time_zone: timeField?.option?.time_zone ?? '',
      };
      cleaningMode.value = cleanType;
      delimiter.value = etlParams.separator ?? '';
      enableMetaData.value = !!etlParams.path_regexp;
      originParticipleState.value = etlParams.original_text_tokenize_on_chars ? 'custom' : 'default';
      grokModeEnabled.value = etlParams.is_grok ?? true;
      timeCheckErrContent.value = '';
      return appliedConfig;
    };

    const showDebugPathRegexBtn = computed(() => formData.value.etl_params.path_regexp && pathExample.value);

    const isClean = computed(() => cleaningMode.value !== 'bk_log_text');

    const isExtJsonExpandDepthEnabled = computed(() =>
      isFeatureToggleOn(EXT_JSON_EXPAND_DEPTH_TOGGLE, [String(bkBizId.value), String(spaceUid.value)]),
    );

    /** 仅控制「动态字段解析层级」，不影响「JSON 字段动态新增」 */
    const showExpandDepthConfig = computed(
      () =>
        isExtJsonExpandDepthEnabled.value &&
        cleaningMode.value === 'bk_log_json' &&
        !!formData.value.etl_params?.retain_extra_json,
    );

    const expandDepthOptions = computed(() => [
      { id: 1 as const, name: t('1 层'), desc: t('只展开 __ext_json 下第一层字段') },
      { id: 2 as const, name: t('2 层'), desc: t('展开到第二层，推荐') },
      { id: 3 as const, name: t('3 层'), desc: t('展开到第三层') },
      {
        id: UNLIMITED_EXPAND_DEPTH,
        name: t('无限'),
        desc: t('保持完整动态展开，存在字段膨胀风险'),
      },
    ]);

    const expandDepthExampleTitle = computed(() => {
      if (expandDepthSelect.value === UNLIMITED_EXPAND_DEPTH) {
        return t('无限展示');
      }
      return t('{n} 层展示', { n: expandDepthSelect.value });
    });

    const expandDepthExampleResult = computed(() => {
      if (expandDepthSelect.value === 1) {
        return `__ext_json.trace_id          keyword
__ext_json.service           ${t('动态对象字段')}`;
      }
      if (expandDepthSelect.value === 3 || expandDepthSelect.value === UNLIMITED_EXPAND_DEPTH) {
        return `__ext_json.trace_id                 keyword
__ext_json.service.name           keyword
__ext_json.service.labels.region  keyword
__ext_json.service.labels.zone    keyword`;
      }
      return `__ext_json.trace_id          keyword
__ext_json.service.name     keyword
__ext_json.service.labels   ${t('动态对象字段')}`;
    });

    const expandDepthExampleNote = computed(() => {
      if (expandDepthSelect.value === 1) {
        return t('service 内部不再继续生成字段。');
      }
      if (expandDepthSelect.value === 2) {
        return t('labels 内部不再继续生成字段。');
      }
      if (expandDepthSelect.value === UNLIMITED_EXPAND_DEPTH) {
        return t('无限模式下将完整展开动态字段。');
      }
      return t('更深层级的对象将按动态对象字段处理，不再继续展开。');
    });

    const initExpandDepthFromEtlParams = (etlParams: any = {}, { resetOrigin = true } = {}) => {
      const params = etlParams && typeof etlParams === 'object' ? etlParams : {};
      const retainExtraJson = !!params.retain_extra_json;
      const publicConfig = pickPublicExtJsonConfig(params.ext_json_config);
      const hadConfig = !!publicConfig;
      const select = retainExtraJson
        ? toExpandDepthSelect(hadConfig ? publicConfig.expand_depth : null)
        : DEFAULT_EXPAND_DEPTH;

      expandDepthSelect.value = select;
      sessionLastExpandDepth.value = select;
      if (resetOrigin) {
        originHadExtJsonConfig.value = hadConfig;
        originRetainExtraJson.value = retainExtraJson;
        originExpandDepthSelect.value = hadConfig ? select : UNLIMITED_EXPAND_DEPTH;
      }
      expandDepthInited.value = true;
    };

    /** 仅同步层级选择缓存；开关本身仍走原有 retain_extra_json 赋值逻辑 */
    const syncExpandDepthOnRetainExtraJsonChange = (val: boolean) => {
      if (!expandDepthInited.value || !isExtJsonExpandDepthEnabled.value) {
        return;
      }
      if (val) {
        expandDepthSelect.value = sessionLastExpandDepth.value ?? DEFAULT_EXPAND_DEPTH;
      } else {
        sessionLastExpandDepth.value = expandDepthSelect.value;
      }
    };

    const handleExpandDepthSelected = (val: ExpandDepthSelect) => {
      expandDepthSelect.value = val;
      sessionLastExpandDepth.value = val;
    };

    const needConfirmExpandDepthChange = () => {
      if (!isExtJsonExpandDepthEnabled.value || !formData.value.etl_params?.retain_extra_json) {
        return false;
      }
      if (!isUpdate.value && !props.isCleanField) {
        return false;
      }
      return isExpandDepthChanged(
        expandDepthSelect.value,
        originExpandDepthSelect.value,
        originHadExtJsonConfig.value,
        originRetainExtraJson.value,
      );
    };

    const confirmExpandDepthChange = () => {
      if (!needConfirmExpandDepthChange()) {
        return Promise.resolve(true);
      }
      return new Promise<boolean>(resolve => {
        showConfirmation({
          type: 'warning',
          title: t('确认调整动态字段解析层级？'),
          okText: t('确认调整'),
          cancelText: t('取消'),
          subTitle: t(
            '调整后系统将创建新的 ES 索引，仅影响配置生效后写入的数据。历史索引不会改变，因此不同时间段可检索的字段可能不完全一致。',
          ),
          confirmFn: () => resolve(true),
          cancelFn: () => resolve(false),
        });
      });
    };
    /** 获取保存时需要提交的模板关联 ID */
    const getSubmitCleanTemplateId = () =>
      isClean.value && cleanRuleMode.value === 'template' ? cleanTemplateId.value : null;

    /** 根据采集项返回的模板 ID 恢复关联，并加载当前绑定模板详情 */
    const restoreCleanTemplateAssociation = async (templateId: number | null) => {
      const requestId = collectorRequestId;
      const normalizedTemplateId = templateId ?? null;
      cleanTemplateId.value = normalizedTemplateId;
      cleanRuleMode.value = normalizedTemplateId === null ? 'manual' : 'template';

      if (normalizedTemplateId === null) {
        currentSelectedTemplate.value = null;
        return;
      }
      if (currentSelectedTemplate.value?.clean_template_id === normalizedTemplateId) {
        return;
      }

      currentSelectedTemplate.value = null;
      try {
        const res = await ServicesInstance.clean.templateDetail({
          params: {
            clean_template_id: normalizedTemplateId,
          },
        });
        if (!isUnmounted && requestId === collectorRequestId && cleanTemplateId.value === normalizedTemplateId && res.data) {
          currentSelectedTemplate.value = res.data;
        }
      } catch (error) {
        console.error(error);
      }
    };

    const readConfig = () => ({
      formData: formData.value,
      cleaningMode: cleaningMode.value,
      cleanRuleMode: cleanRuleMode.value,
      cleanTemplateId: getSubmitCleanTemplateId(),
      collectorId: cleanCollectorId.value,
      delimiter: delimiter.value,
      grokModeEnabled: grokModeEnabled.value,
      enableMetaData: enableMetaData.value,
      originParticipleState: originParticipleState.value,
      expandDepthSelect: expandDepthSelect.value,
      visibleBkBiz: visibleBkBiz.value,
      templateName: templateName.value,
      templateDescription: templateDescription.value,
    });
    const captureConfig = () => {
      const detector = createChangeDetector(readConfig);
      detector.captureBaseline();
      return detector;
    };
    let changeDetector = createChangeDetector(readConfig);
    const sampleBaseline = { log: logOriginal.value, path: pathExample.value };
    // 成功后采用发起提交时的快照，等待响应期间的新编辑仍需保护。
    const prepareSave = () => {
      const submitted = captureConfig();
      const log = logOriginal.value;
      const path = pathExample.value;
      const previous = { ...sampleBaseline };
      return () => {
        changeDetector = submitted;
        if (sampleBaseline.log === previous.log) sampleBaseline.log = log;
        if (sampleBaseline.path === previous.path) sampleBaseline.path = path;
      };
    };
    const hasConfigChanged = (leavingPage = false) =>
      changeDetector.hasChanges() ||
      (leavingPage &&
        (basicLoading.value || logOriginal.value !== sampleBaseline.log || pathExample.value !== sampleBaseline.path));
    if (props.isCleanField || props.isTempField) {
      // 独立清洗页面没有采集向导父组件，由全局守卫统一检查。
      usePageChangeDetector({ hasChanges: () => hasConfigChanged(true) });
    }

    /** 构造模板实际提交的清洗参数，保证变更判断与提交口径一致 */
    const buildTemplateEtlParams = (): EtlParams => {
      const etlParams = cloneDeep(formData.value.etl_params);
      if (!enableMetaData.value) {
        etlParams.path_regexp = null;
        etlParams.metadata_fields = [];
      }
      // 与采集接入链路保持一致：record_parse_failure 与 enable_retain_content 同值
      etlParams.record_parse_failure = etlParams.enable_retain_content;
      return etlParams;
    };

    /** 提取实际生效的字段配置，排除日志样例值及表格 UI 状态 */
    const buildTemplateEtlFieldsSnapshot = (fields: EtlField[]): EtlField[] =>
      normalizeTimestampTimeZones(fields).map(field => ({
        field_index: field.field_index,
        field_name: field.field_name,
        alias_name: field.alias_name,
        field_type: field.field_type,
        description: field.description,
        is_analyzed: field.is_analyzed,
        is_dimension: field.is_dimension,
        is_time: field.is_time,
        is_delete: field.is_delete,
        is_built_in: field.is_built_in,
        option: cloneDeep(field.option ?? {}),
        is_case_sensitive: field.is_case_sensitive,
        tokenize_on_chars: field.tokenize_on_chars,
      }));

    /** 提取会影响清洗结果的模板核心配置 */
    const getTemplateConfigSnapshot = (): TemplateConfigSnapshot => ({
      clean_type: cleaningMode.value,
      etl_params: buildTemplateEtlParams(),
      etl_fields: buildTemplateEtlFieldsSnapshot(formData.value.etl_fields),
    });

    const saveInitialTemplateConfigSnapshot = () => {
      initialTemplateConfigSnapshot.value = getTemplateConfigSnapshot();
    };

    const hasTemplateCoreConfigChanged = () =>
      initialTemplateConfigSnapshot.value === null ||
      !deepEqual(getTemplateConfigSnapshot(), initialTemplateConfigSnapshot.value);

    const isEditCleanItem = computed(() => route.name === 'clean-edit' || route.name === 'v2-clean-edit');

    // 用于追踪 separator_regexp 的变化，确保响应式更新
    const separatorRegexp = computed(() => formData.value.etl_params.separator_regexp);

    onMounted(async () => {
      // 清洗列表进入
      if (props.isCleanField) {
        initCleanItem();
        if (isEditCleanItem.value) {
          await handleCollectorChange(Number(route.params.collectorId));
        } else {
          changeDetector.captureBaseline();
        }
        return;
      }
      // 清洗模板进入
      if (props.isTempField) {
        cleaningMode.value = 'bk_log_json';
        initCleanItem();
        changeDetector.captureBaseline();
        if (isEditTemp.value) initCleanTemp();
        return;
      }
      const id = isUpdate.value ? route.params.collectorId : route.query.collectorId;
      setDetail(id);
    });
    /**
     * 当为清洗列表 - 创建/编辑清洗的时候，获取采集项下拉框内容
     */
    const initCleanItem = () => {
      // 初始化清洗项
      indexSetSelectLoading.value = true;
      const query = {
        bk_biz_id: bkBizId.value,
        have_data_id: 1,
        have_table_id: 1,
      };
      // 获取采集项列表
      ServicesInstance.collect.getAllCollectors({ query })
        .then(res => {
          indexSetSelectLoading.value = false;
          const { data } = res;
          cleanCollectorList.value = data || [];
        })
        .catch(() => {
          indexSetSelectLoading.value = false;
        });
    };

    const setTempDetail = (data: { visible_type: any; visible_bk_biz_id: (string | number)[]; name: string; description: string; active_collector_count: number; related_index_set_count: number; }) => {
      applyEtlConfigToForm(data);
      formData.value = {
        ...formData.value,
        visible_type: data.visible_type ?? formData.value.visible_type,
        visible_bk_biz_id: data.visible_bk_biz_id ?? [],
      };
      templateName.value = data.name;
      templateDescription.value = data.description ?? '';
      visibleBkBiz.value = data.visible_bk_biz_id ?? [];
      templateCollectorCount.value = data.active_collector_count ?? 0;
      templateIndexSetCount.value = data.related_index_set_count ?? 0;
    };

    const initCleanTemp = () => {
      const { templateId } = route.params;
      basicLoading.value = true;
      ServicesInstance.clean.templateDetail({
          params: {
            clean_template_id: templateId,
          },
          query: {
            bk_biz_id: bkBizId.value,
          },
        })
        .then(res => {
          if (!isUnmounted && res.data && !changeDetector.hasChanges()) {
            setTempDetail(resolveCleanTemplateDraft(res.data));
            saveInitialTemplateConfigSnapshot();
            nextTick(changeDetector.captureBaseline);
          }
        })
        .finally(() => {
          if (!isUnmounted) {
            basicLoading.value = false;
          }
        });
    };
    const getCleanStash = async (id: number, requestId: number, pending: ReturnType<typeof captureConfig>) => {
      try {
        const res = await ServicesInstance.clean.getCleanStash({
          params: {
            collector_config_id: id,
          },
        });
        if (isUnmounted || requestId !== collectorRequestId || pending.hasChanges()) return;
        const untouched = !changeDetector.hasChanges();
        if (res.data) {
          const { etl_params } = res.data;
          applyEtlConfigToForm(res.data);
          formData.value.visible_bk_biz_id = res.data.visible_bk_biz_id ?? [];
          visibleBkBiz.value = res.data.visible_bk_biz_id ?? [];
          initExpandDepthFromEtlParams(etl_params);
          const association = restoreCleanTemplateAssociation(res.data.clean_template_id);
          if (untouched) nextTick(changeDetector.captureBaseline);
          cacheTemplateData.value = deepClone(formData.value);
          await association;
          return;
        }
        formData.value.etl_params.retain_original_text = true;
        formData.value.etl_params.enable_retain_content = true;
        if (untouched) nextTick(changeDetector.captureBaseline);
        cacheTemplateData.value = deepClone(formData.value);
      } catch (error) {
        console.log(error);
      }
    };

    // 新建、编辑采集项时获取更新详情
    onBeforeUnmount(() => {
      isUnmounted = true;
      collectorRequestId++;
      sampleRequestId++;
    });

    const setDetail = (id: number|LocationQueryValue|LocationQueryValue[], requestId = collectorRequestId) => {
      cleanTemplateId.value = null;
      currentSelectedTemplate.value = null;
      pendingSelectedTemplate.value = null;
      cleanRuleMode.value = 'manual';
      /**
       * 初始化导入的配置
       */
      builtInFieldsList.value = (props.configData.etl_fields || []).filter((item: { is_built_in: any; }) => item.is_built_in);
      const eltField = (props.configData.etl_fields || []).filter((item: { is_built_in: any; }) => !item.is_built_in);
      formData.value = {
        ...formData.value,
        ...props.configData,
        etl_fields: eltField,
      };
      initialCleanTemplateId.value = getSubmitCleanTemplateId();
      // 新增清洗时，主动选择采集项及其联动回填都属于用户修改。
      const initializing = !props.isCleanField || isEditCleanItem.value;
      if (initializing) changeDetector.captureBaseline();
      if (!id) {
        return;
      }
      const pending = captureConfig();
      basicLoading.value = true;
      ServicesInstance.collect.details({
          params: { collector_config_id: id },
        })
        .then(async res => {
          if (isUnmounted || requestId !== collectorRequestId || !res.data) {
            return;
          }
          if (res.data) {
            const untouched = initializing && !changeDetector.hasChanges();
            // 克隆时不覆盖curCollect，避免把第一步创建的新采集项ID覆盖为旧ID
            if (!props.isClone) {
              useCollectionStore().setCurCollect(res.data);
            }
            if (pending.hasChanges()) return;
            const fieldsSource = props.isClone ? res.data.fields : curCollect.value.fields;
            builtInFieldsList.value = (fieldsSource || []).filter((item: { is_built_in: any; }) => item.is_built_in);

            // 从 curCollect 获取详情数据并回填到 formData，与旧版 getDetail 保持一致
            const { etl_config: etlConfig, etl_params: etlParams, fields } = curCollect.value;

            // 处理 fields：清空 value、处理 is_delete、确保 option 存在
            const option = { time_zone: '', time_format: '' };
            const copyFields = fields ? cloneDeep(fields) : [];
            copyFields.forEach((row: { value: string; is_delete: any; option: { time_zone: string; time_format: string; }; }) => {
              row.value = '';
              if (row.is_delete) {
                const copyRow = Object.assign(cloneDeep(rowTemplate.value), row);
                Object.assign(row, copyRow);
              }
              if (row.option) {
                row.option = Object.assign({}, option, row.option || {});
              } else {
                row.option = Object.assign({}, option);
              }
            });

            // 更新 cleaningMode 和 enableMetaData
            cleaningMode.value = etlConfig || 'bk_log_text';
            enableMetaData.value = !!etlParams?.path_regexp;

            // 更新 delimiter 和 originParticipleState
            if (cleaningMode.value === 'bk_log_delimiter') {
              delimiter.value = etlParams?.separator;
            }
            originParticipleState.value = etlParams?.original_text_tokenize_on_chars ? 'custom' : 'default';

            // 合并 etl_params 默认值并更新 formData
            formData.value = {
              ...formData.value,
              etl_config: cleaningMode.value,
              etl_params: Object.assign(
                {
                  retain_original_text: true,
                  separator_regexp: '',
                  separator: '',
                  retain_extra_json: false,
                  original_text_is_case_sensitive: false,
                  original_text_tokenize_on_chars: '',
                  enable_retain_content: true,
                  path_regexp: '',
                  metadata_fields: [],
                },
                etlParams
                  ? {
                      ...cloneDeep(etlParams),
                      metadata_fields: etlParams.metadata_fields || [],
                    }
                  : {},
              ),
              etl_fields: copyFields.filter((item: { is_built_in: any; }) => !item.is_built_in),
            };
            initExpandDepthFromEtlParams(formData.value.etl_params);
            const association = restoreCleanTemplateAssociation(res.data.clean_template_id);
            await nextTick();
            if (requestId !== collectorRequestId) return;
            if (untouched) changeDetector.captureBaseline();
            cacheTemplateData.value = deepClone(formData.value);
            const beforeAssociation = captureConfig();
            await association;
            if (requestId !== collectorRequestId) return;
            if (props.isEdit || props.isClone || props.isCleanField) {
              getDataLog('init');
              await getCleanStash(id, requestId, beforeAssociation);
              if (requestId !== collectorRequestId) return;
              initialCleanTemplateId.value = getSubmitCleanTemplateId();
            }
          }
        })
        .finally(() => {
          if (requestId === collectorRequestId) basicLoading.value = false;
        });
    };
    /**
     * 路径元数据 - 调试按钮
     */
    const debuggerPathRegex = () => {
      const data = {
        etl_config: 'bk_log_regexp',
        etl_params: {
          separator_regexp: formData.value.etl_params?.path_regexp,
        },
        data: pathExample.value,
      };
      let requestUrl = ServicesInstance.collect.getEtlPreview;
      const urlParams = {};
      isPathDebugLoading.value = true;
      if (props.isTempField) {
        // 模板场景无 collector_config_id，走模板预览接口
        requestUrl = ServicesInstance.clean.getEtlPreview;
        data.bk_biz_id = bkBizId.value;
      } else {
        urlParams.collector_config_id = curCollect.value.collector_config_id;
      }
      const updateData = { params: urlParams, data };
      // 先置空防止接口失败显示旧数据
      formData.value.etl_params.metadata_fields = [];
      requestUrl(updateData)
        .then(res => {
          const fields = res.data?.fields || [];
          formData.value.etl_params?.metadata_fields.push(...fields);
        })
        .catch(err => {
          console.log(err);
        })
        .finally(() => {
          isPathDebugLoading.value = false;
        });
    };

    /** 根据清洗结果 value 推断字段类型 */
    const detectFieldType = (value: unknown): string => {
      if (typeof value === 'number') {
        if (Number.isInteger(value)) {
          return value > MAX_INT_VALUE ? 'long' : 'int';
        }
        return 'double';
      }
      if (typeof value === 'object' && value !== null && !Array.isArray(value)) {
        return 'object';
      }
      return 'string';
    };

    /**
     * 清洗模式 - 清洗/调试按钮
     */
    const debugHandler = (type = 'default') => {
      if (isDebugLoading.value || isValueRefresh.value) return;

      const isRefresh = type === 'refresh';
      const { etl_params: etlParams } = formData.value;
      const data = {
        etl_config: cleaningMode.value,
        etl_params: {},
        data: logOriginal.value,
      };
      if (cleaningMode.value === 'bk_log_delimiter') {
        data.etl_params.separator = delimiter.value;
      }
      if (cleaningMode.value === 'bk_log_regexp') {
        data.etl_params.separator_regexp = etlParams.separator_regexp;
        data.etl_params.is_grok = grokModeEnabled.value;
        data.bk_biz_id = bkBizId.value;
      }
      let requestUrl = ServicesInstance.clean.getEtlPreview;
      const urlParams = {};
      isDebugLoading.value = !isRefresh;
      isValueRefresh.value = isRefresh;
      // 缓存当前已有字段，用于再次清洗时合并保留旧配置
      const existingFields = cloneDeep(formData.value.etl_fields || []);
      /**
       * 非刷新场景下才清空表格数据
       */
      if (!isRefresh) {
        formData.value.etl_fields = [];
      }
      if (props.isTempField) {
        requestUrl = ServicesInstance.clean.getEtlPreview;
      } else {
        urlParams.collector_config_id = curCollect.value.collector_config_id;
        requestUrl = ServicesInstance.collect.getEtlPreview;
      }
      const updateData = { params: urlParams, data };
      requestUrl(updateData)
        .then(res => {
          const dataFields = res.data.fields;
          const validFieldPattern = /^[A-Za-z_][0-9A-Za-z_]*$/;
          for (const item of dataFields) {
            if (item.field_name && !validFieldPattern.test(item.field_name)) {
              item.field_name = JSON.stringify(item.field_name);
            }
            item.verdict = judgeNumber(item.value);
          }
          const fields = formData.value.etl_fields;

          /**
           * 创建新字段对象，应用 detectFieldType 推断类型
           */
          const createNewField = (item: { value: unknown; field_index: any; }, index: number) => ({
            ...cloneDeep(rowTemplate.value),
            ...item,
            field_type: detectFieldType(item.value),
            field_index: item.field_index ?? index + 1,
          });

          /**
           * 当只刷新值的时候，只更新对应字段的值
           */
          if (isRefresh) {
            const valueMap = dataFields.reduce((map: { [x: string]: any; }, item: { field_index: any; field_name: any; value: any; }, index: number) => {
              const key = cleaningMode.value === 'bk_log_delimiter' ? (item.field_index ?? index + 1) : item.field_name;
              map[key] = item.value;
              return map;
            }, {});
            formData.value.etl_fields = fields.map(item => {
              if (item.is_built_in) return item;
              const key = cleaningMode.value === 'bk_log_delimiter' ? item.field_index : item.field_name;
              return {
                ...item,
                value: valueMap[key] ?? '',
              };
            });
            return;
          }

          // 判断是否为首次清洗（无提取方式 || 提取方式变化 || 无已有字段配置）
          const isFirstClean =
            !formData.value.etl_config || formData.value.etl_config !== cleaningMode.value || !existingFields.length;

          if (isFirstClean) {
            // 首次清洗：对每个字段应用 detectFieldType 推断类型
            const list = dataFields.reduce((arr: { field_type: string; field_index: any; value: unknown; alias_name: string; description: string; is_case_sensitive: boolean; is_analyzed: boolean; is_built_in: boolean; is_delete: boolean; is_dimension: boolean; is_time: boolean; option: { time_format: string; time_zone: string; }; tokenize_on_chars: string; participleState: string; }[], item: { value: unknown; field_index: any; }, index: number) => {
              arr.push(createNewField(item, index));
              return arr;
            }, []);
            formData.value.etl_fields = list;
            formData.value.etl_config = cleaningMode.value;
            return;
          }

          // 再次清洗：根据清洗模式合并已有字段配置
          const etlConfig = cleaningMode.value;

          if (etlConfig === 'bk_log_json' || etlConfig === 'bk_log_regexp') {
            // JSON/正则模式：按 field_name 匹配，保留旧字段配置
            const list = dataFields.reduce((arr: { field_type: string; field_index: any; value: unknown; alias_name: string; description: string; is_case_sensitive: boolean; is_analyzed: boolean; is_built_in: boolean; is_delete: boolean; is_dimension: boolean; is_time: boolean; option: { time_format: string; time_zone: string; }; tokenize_on_chars: string; participleState: string; }[], item: { field_name?: any; field_index: any; value?: unknown; }, index: number) => {
              const existingField = existingFields.find(
                field => !field.is_built_in && field.field_name === item.field_name,
              );
              if (existingField) {
                // 已有字段：保留旧配置，仅覆盖接口返回的值
                arr.push({
                  ...existingField,
                  ...item,
                  field_type: existingField.field_type,
                  field_index: item.field_index ?? index + 1,
                });
              } else {
                // 新增字段：应用类型推断
                arr.push(createNewField(item, index));
              }
              return arr;
            }, []);

            // JSON 模式下：已标记 is_delete 的字段需追加回列表
            if (etlConfig === 'bk_log_json') {
              const deletedFields = existingFields.filter(
                field => field.is_delete && !dataFields.find((item: { field_name: any; }) => item.field_name === field.field_name),
              );
              list.push(...deletedFields);
            }

            formData.value.etl_fields = list;
            formData.value.etl_config = cleaningMode.value;
          } else if (etlConfig === 'bk_log_delimiter') {
            // 分隔符模式：按 field_index 匹配已有字段，保留旧配置
            const nonDeletedFields = existingFields.filter(item => item.field_name && !item.is_delete);
            const deletedFields = existingFields.filter(item => item.is_delete);
            const list = [...deletedFields];

            if (nonDeletedFields.length) {
              nonDeletedFields.forEach((item, idx) => {
                const child = dataFields[idx];
                if (child) {
                  // 已有字段：保留旧配置，仅更新 value
                  list.push({
                    ...item,
                    value: child.value,
                  });
                } else {
                  list.push({ ...item, value: '' });
                }
              });
              // 处理 dataFields 中超出已有字段范围的新增字段
              if (dataFields.length > nonDeletedFields.length) {
                dataFields.slice(nonDeletedFields.length).forEach((item: { value: unknown; field_index: any; }, idx: number) => {
                  list.push(createNewField(item, nonDeletedFields.length + idx));
                });
              }
            } else {
              dataFields.forEach((item: { value: unknown; field_index: any; }, index: number) => {
                list.push(createNewField(item, index));
              });
            }

            formData.value.etl_fields = list;
            formData.value.etl_config = cleaningMode.value;
          }
        })
        .catch(err => {
          console.log(err);
        })
        .finally(() => {
          isDebugLoading.value = false;
          isValueRefresh.value = false;
        });
    };
    /** 根据清洗模式，渲染不同的内容 */
    const renderCleaningMode = () => {
      /**
       * Json
       */
      if (cleaningMode.value === 'bk_log_json') {
        return (
          <TButton theme='default' variant='outline'
            class='clean-btn'
            disabled={isDebugLoading.value || isValueRefresh.value || !logOriginal.value}
            onClick={() => debugHandler()}
          >
            {t('清洗')}
          </TButton>
        );
      }
      /**
       * 分隔词
       */
      if (cleaningMode.value === 'bk_log_delimiter') {
        return (
          <div class='separator-box select-group'>
            <div class='select-item'>
              <span class='select-title'>{t('分隔符')}</span>
              <t-select
                popupProps={{ overlayClassName: 'bklog-native-select-popup' }}
                class='select-box'
                clearable={false}
                value={delimiter.value}
                onChange={(val: string) => {
                  delimiter.value = val;
                  formData.value.etl_params.separator = val;
                }}
              >
                {() => globalDataDelimiter.value.map(option => (
                  <t-option
                    value={option.id}
                    key={option.id}
                    label={String(option.name ?? option.id ?? '')}
                  />
                ))}
              </t-select>
            </div>
            <TButton theme='default' variant='outline'
              class='clean-btn'
              disabled={isDebugLoading.value || isValueRefresh.value || !logOriginal.value || !delimiter.value}
              onClick={() => debugHandler()}
            >
              {t('调试')}
            </TButton>
          </div>
        );
      }
      /**
       * 正则表达式
       */
      if (cleaningMode.value === 'bk_log_regexp') {
        return (
          <div class='regex-box-main'>
            <div class='title'>
              {t('正则表达式')}
              <i
                class='bk-icon icon-info-circle tips-icon'
                v-log-tooltip={{
                  placement: 'right',
                  content: `${t(
                    '正则表达式(golang语法)需要匹配日志全文，如以下DEMO将从日志内容提取请求时间与内容',
                  )}<br />${t(' - 日志内容：[2006-01-02 15:04:05] content')}<br /> ${t(
                    ' - 表达式：',
                  )} \\[(?P<request_time>[^]]+)\\] (?P<content>.+)`,
                }}
              />
              <GrokModeSwitch
                value={grokModeEnabled.value}
                onChange={(val: boolean) => {
                  grokModeEnabled.value = val;
                }}
              />
            </div>
            <GrokInput
              grokMode={grokModeEnabled.value}
              popoverPosition='cursor'
              placeholder={'(?P<request_ip>[\\d.]+)[^[]+\\[(?P<request_time>[^]]+)\\]'}
              type='textarea'
              value={formData.value.etl_params.separator_regexp}
              onInput={(val: string) => {
                formData.value.etl_params = {
                  ...formData.value.etl_params,
                  separator_regexp: val,
                };
              }}
            />
            <TButton theme='default' variant='outline'
              class='clean-btn'
              disabled={isDebugLoading.value || isValueRefresh.value || !(logOriginal.value && separatorRegexp.value)}
              onClick={() => debugHandler()}
            >
              {t('调试')}
            </TButton>
          </div>
        );
      }
    };

    /**
     * 获取清洗的相关信息，如日志样例、上报日志（origin字段）
     * @param type
     */
    const getDataLog = (type: string, collectorConfigId?: number) => {
      const requestId = ++sampleRequestId;
      const log = logOriginal.value;
      const path = pathExample.value;
      const refreshLog = type === 'refresh' || log === sampleBaseline.log;
      const refreshPath = type === 'pathRefresh' || path === sampleBaseline.path;
      logOriginalLoading.value = type === 'refresh';
      pathExampleLoading.value = type === 'pathRefresh';
      ServicesInstance.source.dataList({
          params: {
            collector_config_id: collectorConfigId ?? (props.isTempField ? cleanCollectorId.value : curCollect.value.collector_config_id),
          },
        })
        .then(res => {
          if (requestId === sampleRequestId && res.data?.length) {
            copyText.value = Object.assign(res.data[0].etl, res.data[0].etl.items[0]) || {};
            const data = res.data[0];
            jsonText.value = data.origin || {};
            // 显式刷新只允许覆盖目标字段的旧输入，发出请求后的输入始终优先。
            if (refreshPath && pathExample.value === path) {
              pathExample.value = jsonText.value.filename;
              sampleBaseline.path = pathExample.value;
            }
            if (refreshLog && logOriginal.value === log) {
              logOriginal.value = data.etl.data || '';
              sampleBaseline.log = logOriginal.value;
            }
            copyBuiltField.value.forEach(item => {
              const fieldName = item.field_name;
              if (fieldName) {
                item.value = copyText.value[fieldName];
              }
            });
          }
        })
        .catch(err => {
          console.log(err);
        })
        .finally(() => {
          if (requestId !== sampleRequestId) return;
          logOriginalLoading.value = false;
          pathExampleLoading.value = false;
        });
    };
    /**
     * 另存为模板确认
     *
     */
    const handleTempConfirm = async (syncToCollectors = false) => {
      if (templateName.value.trim() === '') {
        showMessage(t('请输入模板名称'), 'error');
        loading.value = false;
        return;
      }
      loading.value = true;

      const { etl_fields } = formData.value;
      const templateEtlParams = buildTemplateEtlParams();
      const data = {
        name: templateName.value,
        description: templateDescription.value,
        bk_biz_id: bkBizId.value,
        clean_type: cleaningMode.value,
        etl_params: templateEtlParams,
        etl_fields,
      };
      const urlParams = {};
      if (isEditTemp.value) {
        urlParams.clean_template_id = route.params.templateId;
      }
      const updateData = { params: urlParams, data };
      const requestUrl = (isEditTemp.value ? ServicesInstance.clean.updateTemplate : ServicesInstance.clean.createTemplate);
      const markSaved = props.isTempField ? prepareSave() : undefined;
      try {
        const res = await requestUrl(updateData);
        if (!res.result) {
          return;
        }

        let syncFailed = false;
        if (isEditTemp.value && syncToCollectors) {
          try {
            const syncRes = await ServicesInstance.clean.syncCleanTemplateCollectors({
              params: { clean_template_id: route.params.templateId },
            });
            syncFailed = syncRes?.result === false || !Array.isArray(syncRes?.data) || !syncRes.data.length;
            if (syncFailed) {
              TDesignMessage("error", { content: syncRes?.message || t('同步失败，未返回采集项结果') });
            } else {
              const failures = syncRes.data.filter((item: { status: string; }) => item.status !== 'SUCCESS');
              syncFailed = failures.length > 0;
              if (syncFailed) {
                TDesignMessage.error({
                  content: `${t('{n} 个采集项同步失败', { n: failures.length })}\n${failures
                    .map((item: { collector_config_name?: string; status?: string }) => item.collector_config_name || item.status || '')
                    .join('\n')}`,
                  zIndex: window.__bk_zIndex_manager?.nextMessageZIndex?.(),
                });
              }
            }
          } catch {
            syncFailed = true;
          }
        }

        templateDialogVisible.value = false;
        templateSaveConfirmVisible.value = false;
        if (!syncFailed) {
          showMessage(t('保存成功'));
        }
        if (markSaved && !syncFailed) {
          markSaved();
          emit('change-submit', true);
        }
      } finally {
        loading.value = false;
      }
    };

    const handleTemplateSubmit = () => {
      if (basicLoading.value || loading.value) return;
      if (templateName.value.trim() === '') {
        showMessage(t('请输入模板名称'), 'error');
        return;
      }
      pendingAction.value = 'template';
      handleSubmitValidate(() => {
        if (isEditTemp.value) {
          loading.value = false;
          if (hasTemplateCoreConfigChanged() && templateCollectorCount.value > 0) {
            templateSaveConfirmVisible.value = true;
          } else {
            handleTempConfirm();
          }
          return;
        }
        handleTempConfirm();
      });
    };
    /** 选择清洗模式 */
    const handleChangeCleaningMode = (mode: string) => {
      cleaningMode.value = mode.value;
      if (cleaningMode.value !== 'bk_log_json') {
        formData.value.etl_params.retain_extra_json = false;
      }
    };

    // 对时间格式做校验逻辑
    const requestCheckTime = async () => {
      const { time_format, time_zone, field_name: fieldName } = formData.value;
      const fieldsData = formData.value.etl_fields;
      const timeValueItem = fieldsData.find(item => fieldName === item.field_name);
      let result = false;
      await ServicesInstance.collect.getCheckTime({
          params: {
            collector_config_id: curCollect.value.collector_config_id,
          },
          data: {
            time_format,
            time_zone,
            data: timeValueItem?.value || '',
          },
        })
        .then(() => {
          timeCheckErrContent.value = '';
          result = true;
        })
        .catch(err => {
          timeCheckErrContent.value = err;
          result = false;
        });
      return result;
    };
    /**
     * 在清洗列表进入的时候，选择采集项之后的操作
     * @param id
     * @returns
     */
    const selectCollector = (id: number) => {
      sampleRequestId++;
      logOriginalLoading.value = false;
      pathExampleLoading.value = false;
      cleanCollectorId.value = id;
      return ++collectorRequestId;
    };
    const handleCollectorChange = async (id: number) => {
      const requestId = selectCollector(id);
      basicLoading.value = true;
      // 先校验有无采集项管理权限
      const paramData = {
        action_ids: [authorityMap.MANAGE_COLLECTION_AUTH],
        resources: [
          {
            type: 'collection',
            id,
          },
        ],
      };
      try {
        const res = await store.checkAndGetData(paramData);
        if (requestId !== collectorRequestId || res.isAllowed === false) return;
      } finally {
        if (requestId === collectorRequestId) basicLoading.value = false;
      }
      setDetail(id, requestId);
    };
    /** 模板场景仅使用采集项获取调试日志，不回填采集项已有的清洗规则 */
    const handleTemplateDebugSourceChange = async (id: number) => {
      const requestId = selectCollector(id);
      const res = await store.checkAndGetData({
        action_ids: [authorityMap.MANAGE_COLLECTION_AUTH],
        resources: [
          {
            type: 'collection',
            id,
          },
        ],
      });
      if (requestId !== collectorRequestId) return;
      if (res.isAllowed === false) {
        cleanCollectorId.value = undefined;
        return;
      }
      getDataLog('init', id);
    };
    // 采集项列表点击申请采集项目管理权限
    const applyProjectAccess = async (item: never) => {
      try {
        const res = await store.getApplyData({
          action_ids: [authorityMap.MANAGE_COLLECTION_AUTH],
          resources: [
            {
              type: 'collection',
              id: item.collector_config_id,
            },
          ],
        });
        window.open(res.data.apply_url);
      } catch (err) {
        console.warn(err);
      }
    };
    /** 重新选择清洗模板：重新打开模板选择弹窗 */
    const handleReselectTemplate = () => {
      cleanTemplateDialogVisible.value = true;
    };

    /** 解除清洗模板绑定：清空当前选中的模板，并切换到手动配置清洗规则 */
    const handleUnbindTemplate = () => {
      currentSelectedTemplate.value = null;
      pendingSelectedTemplate.value = null;
      cleanTemplateId.value = null;
      cleanRuleMode.value = 'manual';
    };

    /** 解除绑定 popover 引用，用于手动关闭 */
    const unbindPopoverRef = ref();
    /** 高级设置模板绑定提示引用，用于解绑前关闭提示 */
    const advancedTemplateBoundPopoverRef = ref();

    const handleAdvancedTemplateUnbind = () => {
      advancedTemplateBoundPopoverRef.value?.hide();
      setTimeout(() => handleUnbindTemplate(), 0);
    };

    /** 解除绑定确认弹窗内容 */
    const renderUnbindPopoverContent = () => (
      <div class='unbind-popover-content'>
        <div class='unbind-popover-icon'>
          <i class='bk-icon icon-info' />
        </div>
        <div class='unbind-popover-main'>
          <div class='unbind-popover-title'>{t('确定解除与模板的关联关系？')}</div>
          <div class='unbind-popover-row'>
            <span class='row-label'>{t('模板名称：')}</span>
            <span class='row-value'>{currentSelectedTemplate.value?.name}</span>
          </div>
          <div class='unbind-popover-desc'>{t('解除绑定后，将实例化为手动配置的清洗规则，不再随模板更新。')}</div>
          <div class='unbind-popover-footer'>
            <TButton
              theme='primary'
              size='small'
              onClick={() => {
                unbindPopoverRef.value?.hide();
                // 延迟执行解绑，确保 popover 先关闭并移除 document click listener
                setTimeout(() => handleUnbindTemplate(), 0);
              }}
            >
              {t('确认解除')}
            </TButton>
            <TButton theme="default"
              size='small'
              onClick={() => unbindPopoverRef.value?.hide()}
            >
              {t('取消')}
            </TButton>
          </div>
        </div>
      </div>
    );

    const renderCollectorOptions = () =>
      cleanCollectorList.value.map(option => (
        <t-option
          disabled={!option.permission?.[authorityMap.MANAGE_COLLECTION_AUTH]}
          value={option.collector_config_id}
          key={option.collector_config_id}
          label={String(option.collector_config_name ?? option.collector_config_id ?? '')}
        >
          {!option.permission?.[authorityMap.MANAGE_COLLECTION_AUTH] ? (
            <div class='option-slot-container no-authority'>
              <span class='text'>
                <span>{option.collector_config_name}</span>
                <span style='color: var(--bk-text-caption)'>（{`#${option.collector_config_id}`}）</span>
              </span>
              <span
                class='apply-text'
                onClick={() => applyProjectAccess(option)}
              >
                {t('申请权限')}
              </span>
            </div>
          ) : (
            <div
              class='option-slot-container'
              v-log-overflow-tips
            >
              <span>{option.collector_config_name}</span>
              <span style='color: var(--bk-text-caption)'>（{`#${option.collector_config_id}`}）</span>
            </div>
          )}
        </t-option>
      ));

    /** 清洗设置 */
    const renderSetting = () => (
      <div class='clean-setting'>
        {!props.isCleanField && !props.isTempField && (
          <TAlert
            class='clean-alert'
            message={t('通过字段清洗，可以格式化日志内容方便检索、告警和分析。')}
            theme={'info'} data-v2-display='alert'
          />
        )}
        {(props.isCleanField || props.isTempField) && (
          <div class='label-form-box debug-source-row'>
            <span class='label-title'>{t('调试数据来源')}</span>
            <div class='form-box'>
              <t-select
                clearable
                popupProps={{ overlayClassName: 'bklog-native-select-popup' }}
                class='debug-source-select'
                disabled={props.isCleanField && isEditCleanItem.value}
                loading={indexSetSelectLoading.value}
                placeholder={t('请选择采集项')}
                filterable
                value={cleanCollectorId.value}
                onChange={props.isTempField ? handleTemplateDebugSourceChange : handleCollectorChange}
              >
                {renderCollectorOptions}
              </t-select>
            </div>
          </div>
        )}
        <div class='label-form-box'>
          <span class='label-title no-require'>{t('日志样例')}</span>
          <div
            class='form-box log-sample-box'
          >
            <div class={['example-box mt-5', { 'is-loading': logOriginalLoading.value }]} aria-disabled={logOriginalLoading.value}>
              <span
                class='form-link'
                onClick={() => {
                  if (props.isTempField && !cleanCollectorId.value) {
                    showMessage(t('请选择采集项'), 'error');
                    return;
                  }
                  showReportLogSlider.value = true;
                }}
              >
                <i class='bklog-icon bklog-audit link-icon' />
                {t('上报日志')}
              </span>
              <span
                class='form-link'
                onClick={() => {
                  if (props.isTempField && !cleanCollectorId.value) {
                    showMessage(t('请选择采集项'), 'error');
                    return;
                  }
                  getDataLog('refresh', props.isTempField ? cleanCollectorId.value : undefined);
                }}
              >
                <i class='bklog-icon bklog-refresh2 link-icon' />
                {t('刷新')}
              </span>
              <InfoTips
                class='ml-12'
                tips={t('作为清洗调试的原始数据')}
              />
            </div>
            <div class='log-sample-editor' v-loading={{ loading: logOriginalLoading.value, indicator: renderCodeSampleSkeleton }}>
            <t-textarea
              value={logOriginal.value}
              onChange={(val: string) => {
                logOriginal.value = val;
              }}
            />
            </div>
          </div>
        </div>
        {!props.isTempField && (
          <div class='label-form-box'>
            <span class='label-title no-require'>{t('开启清洗')}</span>
            <div class='form-box clean-enable-row'>
              <TSwitch
                size='medium'

                value={isClean.value}
                disabled={props.isCleanField && !cleanCollectorId.value}
                onChange={(value) => { if (typeof value === 'boolean') ((val: boolean) => {
                  const type = val ? 'bk_log_json' : 'bk_log_text';
                  cleaningMode.value = type;
                  if (!val) {
                    formData.value.etl_params.retain_extra_json = false;
                    // 关闭清洗：解绑已关联的清洗模板
                    handleUnbindTemplate();
                    // 关闭清洗：清空字段列表数据
                    formData.value.etl_fields = [];
                    // 关闭清洗：重置指定日志时间相关字段
                    formData.value.log_reporting_time = true;
                    formData.value.field_name = '';
                    formData.value.time_format = '';
                    formData.value.time_zone = '';
                  }
                })(value); }}
              />
              {isClean.value && (
                <div class='bk-button-group clean-button-group clean-rule-mode-group' data-bklog-button-group='connected'>
                  <TButton theme='default' variant='base'
                    aria-pressed={cleanRuleMode.value === 'manual'}
                    onClick={() => {
                      cleanRuleMode.value = 'manual';
                    }}
                  >
                    {t('手动配置清洗规则')}
                  </TButton>
                  <TButton theme='default' variant='base'
                    aria-pressed={cleanRuleMode.value === 'template'}
                    onClick={() => {
                      cleanRuleMode.value = 'template';
                    }}
                  >
                    {t('使用模板')}
                  </TButton>
                </div>
              )}
            </div>
          </div>
        )}
        {isClean.value && cleanRuleMode.value === 'manual' && (
          <div class='label-form-box'>
            <span class='label-title no-require'>{t('清洗模式')}</span>
            <div class='form-box'>
              <div class='bk-button-group clean-button-group' data-bklog-button-group='connected'>
                {cleaningModeList.map(mode => (
                  <TButton
                    key={mode.value}
                    theme='default'
                    variant='base'
                    aria-pressed={mode.value === cleaningMode.value}
                    onClick={() => handleChangeCleaningMode(mode)}
                  >
                    {mode.label}
                  </TButton>
                ))}
              </div>
              {renderCleaningMode()}
            </div>
          </div>
        )}
        {isClean.value && cleanRuleMode.value === 'template' && (
          <div class='label-form-box'>
            <span class='label-title no-require'>{t('清洗模板')}</span>
            <div class='form-box'>
              {currentSelectedTemplate.value ? (
                <div class='bound-template-wrapper'>
                  {/* 已绑定模板卡片 */}
                  <div class='bound-template-card'>
                    {/* 左侧：类型 icon 块 */}
                    <div class='template-card-icon-box'>
                      <i class={getCleanTypeIcon(currentSelectedTemplate.value.clean_type)}></i>
                    </div>
                    {/* 中部：模板名 + 标签 + 描述 */}
                    <div class='template-card-content'>
                      <div class='template-card-header'>
                        <span
                          class='template-card-name'
                          title={currentSelectedTemplate.value.name}
                        >
                          {currentSelectedTemplate.value.name}
                        </span>
                        <span class='template-card-tag'>
                          <i class='bklog-icon bklog-feature-tezheng' />
                          {
                            (currentSelectedTemplate.value.etl_fields ?? []).filter((field) => !field.is_delete).length
                          } | {getCleanTypeLabel(currentSelectedTemplate.value.clean_type)}
                        </span>
                      </div>
                      {currentSelectedTemplate.value.description && (
                        <div
                          class='template-card-desc'
                          title={currentSelectedTemplate.value.description}
                        >
                          {currentSelectedTemplate.value.description}
                        </div>
                      )}
                    </div>
                  </div>
                  {/* 卡片外操作按钮 */}
                  <div class='template-card-actions'>
                    <span
                      class='action-link'
                      onClick={handleReselectTemplate}
                    >
                      <i class='bklog-icon bklog-edit' />
                      {t('重新选择')}
                    </span>
                    <BklogPopover
                      ref={unbindPopoverRef}
                      trigger='click'
                      options={
                        {
                          placement: 'bottom-end',
                          theme: 'bklog-light',
                          appendTo: document.body,
                          arrow: false,
                          hideOnClick: false,
                        } as any
                      }
                      content={renderUnbindPopoverContent}
                    >
                      <span class='action-link'>
                        <i class='bklog-icon bklog-jiebang' />
                        {t('解除绑定')}
                      </span>
                    </BklogPopover>
                  </div>
                </div>
              ) : (
                <TButton
                  theme='primary'
                  icon={() => <span class={`bk-icon icon-${'plus'}`} />}

                  onClick={() => {
                    cleanTemplateDialogVisible.value = true;
                  }} variant={(true) ? 'outline' : 'base'}
                >
                  {t('选择清洗模板')}
                </TButton>
              )}
            </div>
          </div>
        )}
      </div>
    );
    /** 清洗结果（字段列表） */
    const renderCleanResult = () => (
      <div class='clean-result'>
        <div class='label-form-box'>
          <span class='label-title no-require'>{t('字段列表')}</span>
          <div class='form-box'>
            <FieldList
              ref={fieldListRef}
              builtInFieldsList={builtInFieldsList.value}
              data={formData.value.etl_fields || []}
              extractMethod={cleaningMode.value}
              isTemplateSource={isTemplateBound.value}
              loading={isDebugLoading.value || basicLoading.value}
              refresh={isValueRefresh.value}
              originalTextTokenizeOnChars={defaultParticipleStr.value}
              selectEtlConfig={cleaningMode.value}
              onChange={data => {
                formData.value.etl_fields = data;
              }}
              onRefresh={() => debugHandler('refresh')}
              onUnbindTemplate={handleUnbindTemplate}
            />
          </div>
        </div>
      </div>
    );
    /** 动态字段解析层级：独立渲染，避免影响「JSON 字段动态新增」 */
    const renderExpandDepthConfig = () => (
      <div class='label-form-box expand-depth-form-box'>
        <span class='label-title no-require'>{t('动态字段解析层级（实验）')}</span>
        <div class='form-box expand-depth-config'>
          <t-select
            popupProps={{ overlayClassName: 'bklog-native-select-popup' }}
            class='expand-depth-select'
            clearable={false}
            disabled={isTemplateBound.value}
            value={expandDepthSelect.value}
            onChange={handleExpandDepthSelected}
            style='width: 300px;'
          >
            {expandDepthOptions.value.map(option => (
              <t-option
                value={option.id}
                key={option.id}
                label={String(option.name ?? option.id ?? '')}
              >
                <div class='expand-depth-option'>
                  <span
                    class='expand-depth-option-name'
                    style='margin-right: 10px;'
                  >
                    {option.name}
                  </span>
                  <span class='expand-depth-option-desc'>{option.desc}</span>
                </div>
              </t-option>
            ))}
          </t-select>
          <p class='expand-depth-tips'>{t('解析层级越大，可直接检索的字段越多，但也更容易达到 ES 字段数量上限。')}</p>
          {expandDepthSelect.value === UNLIMITED_EXPAND_DEPTH && (
            <TAlert
              class='expand-depth-alert'
              theme={'warning'}
              message={t(
                '无限解析可能产生大量动态字段，达到 ES 字段上限后，相关日志可能写入失败。建议仅在字段结构稳定时使用。',
              )} data-v2-display='alert'
            />
          )}
          <TButton
            class='expand-depth-example-btn'

            theme='primary'
            onClick={() => {
              expandDepthExampleVisible.value = true;
            }} variant={(true) ? 'text' : ('base')}
          >
            {t('查看解析示例')}
          </TButton>
        </div>
      </div>
    );

    /** 高级设置表单内容 */
    const renderAdvancedContent = () => (
      <div class='advanced-setting'>
        <div class='label-form-box'>
          <span class='label-title'>{t('原始日志')}</span>
          <div class='form-box'>
            <TRadioGroup
              value={formData.value.etl_params.retain_original_text}
              onChange={(value) => { if (typeof value === 'boolean') ((val: boolean) => {
                formData.value.etl_params.retain_original_text = val;
              })(value); }}
            >
              <TRadio
                class='mr-24'
                disabled={isTemplateBound.value}
                value={true}
              >
                <span
                  v-log-tooltip={{
                    content: t('确认保留原始日志,会存储在log字段. 其他字段提取内容会进行追加'),
                    disabled: isTemplateBound.value,
                  }}
                >
                  {t('保留')}
                </span>
              </TRadio>
              <TRadio
                disabled={isTemplateBound.value}
                value={false}
              >
                <span
                  v-log-tooltip={{
                    content: t('不保留将丢弃原始日志，仅展示清洗后日志。请通过字段清洗，调试并输出您关心的日志。'),
                    disabled: isTemplateBound.value,
                  }}
                >
                  {t('丢弃')}
                </span>
              </TRadio>
            </TRadioGroup>
            {formData.value.etl_params.retain_original_text && (
              <div class='select-group origin-text-settings'>
                <div class='select-item'>
                  <span class='select-title'>{t('分词符')}</span>
                  <t-select
                    popupProps={{ overlayClassName: 'bklog-native-select-popup' }}
                    class='select-box'
                    clearable={false}
                    disabled={isTemplateBound.value}
                    value={originParticipleState.value}
                    onChange={(val: string) => {
                      originParticipleState.value = val;
                      formData.value.etl_params.original_text_tokenize_on_chars =
                        val === 'custom' ? defaultParticipleStr.value : '';
                    }}
                  >
                    {participleList.map(option => (
                      <t-option
                        value={option.id}
                        key={option.id}
                        label={String(option.name ?? option.id ?? '')}
                      />
                    ))}
                  </t-select>
                </div>
                {originParticipleState.value === 'custom' && (
                  <t-input
                    class='select-input'
                    disabled={isTemplateBound.value}
                    value={formData.value.etl_params.original_text_tokenize_on_chars}
                    onChange={(val: string) => {
                      formData.value.etl_params.original_text_tokenize_on_chars = val;
                    }}
                    placeholder=''
                  />
                )}
                <div class='select-item'>
                  <TCheckbox
                    class='mr-5'
                    disabled={isTemplateBound.value}
                    checked={formData.value.etl_params.original_text_is_case_sensitive}
                    onChange={(val: boolean) => {
                      formData.value.etl_params.original_text_is_case_sensitive = val;
                    }}
                  />
                  {t('大小写敏感')}
                </div>
              </div>
            )}
          </div>
        </div>
        <div class='label-form-box'>
          <span class='label-title no-require'>{t('指定日志时间')}</span>
          <div class='form-box'>
            <TRadioGroup
              value={formData.value.log_reporting_time}
              onChange={(value) => { if (typeof value === 'boolean') ((val: boolean) => {
                formData.value.log_reporting_time = val;
              })(value); }}
            >
              <TRadio
                class='mr-24'
                disabled={isTemplateBound.value}
                value={true}
              >
                {t('日志上报时间')}
              </TRadio>
              <TRadio
                disabled={isTemplateBound.value}
                value={false}
              >
                {t('指定字段为日志时间')}
              </TRadio>
            </TRadioGroup>
            {!formData.value.log_reporting_time && (
              <div class='select-group log-time-settings'>
                <div class='select-item'>
                  <span class='select-title'>{t('字段')}</span>
                  <t-select
                    clearable
                    popupProps={{ overlayClassName: 'bklog-native-select-popup' }}
                    class='select-box'
                    disabled={isTemplateBound.value}
                    value={formData.value.field_name}
                    onChange={(val: string) => {
                      formData.value.field_name = val;
                    }}
                  >
                    {() => formData.value.etl_fields.map(item => (
                      <t-option
                        value={item.field_name}
                        key={`${item.field_index}${item.field_name}`}
                        label={String(item.field_name ?? item.field_name ?? '')}
                      />
                    ))}
                  </t-select>
                </div>
                <div class='select-item'>
                  <span class='select-title'>{t('时间格式')}</span>
                  <TSelect
                    class='select-box'
                    disabled={isTemplateBound.value}
                    value={formData.value.time_format}
                    clearable={true}
                    placeholder=''
                    options={fieldDateFormat.value.map(item => ({ value: item.id, label: `${item.name} (${item.description})` }))}
                    onChange={value => changeTimeFormat(String(value ?? ''))}
                  />
                </div>
                {!isTimestamp.value && (
                  <div class='select-item time-zone-item'>
                    <div class='time-zone-control'>
                      <span class='select-title'>{t('时区选择')}</span>
                      <TSelect
                        class='time-zone-select'
                        clearable={true}
                        placeholder=''
                        disabled={isTemplateBound.value || isTimeZoneLocked.value}
                        value={formData.value.time_zone}
                        options={timeZone.value.map(item => ({ value: item.id, label: item.name }))}
                        onChange={value => {
                          if (!isTemplateBound.value && !isTimeZoneLocked.value) formData.value.time_zone = value as string | number;
                        }}
                      />
                    </div>
                    {timeZoneTip.value && (
                      <div
                        class={['time-zone-tip', { 'is-success': isTimeZoneLocked.value }]}
                        role='status'
                      >
                        {timeZoneTip.value}
                      </div>
                    )}
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
        {timeCheckErrContent.value && <p class='format-error'>{timeCheckErrContent.value}</p>}
        <div class='label-form-box'>
          <span class='label-title no-require'>{t('失败日志')}</span>
          <div class='form-box'>
            <TRadioGroup
              value={formData.value.etl_params.enable_retain_content}
              onChange={(value) => { if (typeof value === 'boolean') ((val: boolean) => {
                formData.value.etl_params.enable_retain_content = val;
              })(value); }}
            >
              <TRadio
                class='mr-24'
                disabled={isTemplateBound.value}
                value={true}
              >
                {t('保留')}
              </TRadio>
              <TRadio
                disabled={isTemplateBound.value}
                value={false}
              >
                {t('丢弃')}
              </TRadio>
            </TRadioGroup>
          </div>
        </div>
        {cleaningMode.value === 'bk_log_json' && (
          <div class='label-form-box'>
            <span class='label-title no-require'>{t('JSON 字段动态新增')}</span>
            <div class='form-box form-inline-row'>
              <TSwitch
                size='medium'

                disabled={isTemplateBound.value}
                value={formData.value.etl_params.retain_extra_json}
                onChange={(value) => { if (typeof value === 'boolean') ((val: boolean) => {
                  // 整体替换 etl_params，确保 Vue2 能触发 showExpandDepthConfig 更新
                  formData.value.etl_params = {
                    ...formData.value.etl_params,
                    retain_extra_json: val,
                  };
                  syncExpandDepthOnRetainExtraJsonChange(val);
                })(value); }}
              />
              <InfoTips
                class='ml-12'
                tips={t(
                  '在日志采集中，若您的日志中产生新的JSON字段，我们会自动采集并合入 __ext_json 字段中，您可以通过 __ext_json.xxx 检索该数据',
                )}
              />
            </div>
          </div>
        )}
        {showExpandDepthConfig.value ? renderExpandDepthConfig() : null}
        <div class='label-form-box'>
          <span class='label-title no-require'>{t('路径元数据')}</span>
          <div class='form-box form-inline-row'>
            <TSwitch
              size='medium'

              disabled={isTemplateBound.value}
              value={enableMetaData.value}
              onChange={(value) => { if (typeof value === 'boolean') ((val: boolean) => {
                enableMetaData.value = val;
              })(value); }}
            />
            <InfoTips
              class='ml-12'
              tips={t('定义元数据并补充至日志中，可通过元数据进行过滤筛选')}
            />
          </div>
        </div>
        {enableMetaData.value && (
          <div class='label-form-box'>
            <span class='label-title no-require'>{t('路径样例')}</span>
            <div class='form-box'>
              <div class='url-demo-box'>
                <t-input
                  class='input-box'
                  v-loading={{ loading: pathExampleLoading.value, indicator: () => <DropdownLoadingSkeleton rows={1} /> }}
                  disabled={isTemplateBound.value}
                  value={pathExample.value}
                  onChange={(val: unknown) => {
                    pathExample.value = val;
                  }}
                  placeholder=''
                />
                <i
                  class='bklog-icon bklog-refresh-icon icons'
                  onClick={() => { if (!pathExampleLoading.value) getDataLog('pathRefresh'); }}
                />
              </div>
            </div>
          </div>
        )}
        {enableMetaData.value && (
          <div class='label-form-box'>
            <span class='label-title'>{t('采集路径分割正则')}</span>
            <div class='form-box'>
              <div class='url-demo-box'>
                <t-input
                  class='input-box'
                  disabled={isTemplateBound.value}
                  placeholder={defaultRegex}
                  value={formData.value.etl_params.path_regexp}
                  onChange={(val: unknown) => {
                    formData.value.etl_params = {
                      ...formData.value.etl_params,
                      path_regexp: val,
                    };
                  }}
                />
                <TButton theme='default' variant='outline'
                  class='debug-btn'
                  disabled={isTemplateBound.value || !showDebugPathRegexBtn.value || isPathDebugLoading.value}
                  onClick={debuggerPathRegex}
                >
                  {t('调试')}
                </TButton>
              </div>
              <div class='debug-box'>
                {(formData.value.etl_params.metadata_fields || []).map(item => (
                  <div
                    key={item.field_name}
                    class='metadata-fields-item'
                  >
                    <div
                      class='item-name'
                      title={item.field_name}
                    >
                      {item.field_name}
                    </div>
                    <span class='symbol'>:</span>
                    <div
                      class='item-value'
                      title={item.value}
                    >
                      {item.value}
                    </div>
                  </div>
                ))}
              </div>
            </div>
          </div>
        )}
      </div>
    );

    /** 模板绑定时高级设置的统一只读提示 */
    const renderTemplateBoundTipContent = () => (
      <div class='template-bound-tip-content'>
        <span>{t('当前清洗配置处于模板绑定状态，无法修改采集配置。如需修改，请点击')}</span>
        <span
          class='template-unbind-link'
          onClick={handleAdvancedTemplateUnbind}
        >
          {t('解除绑定')}
        </span>
      </div>
    );

    /** 高级设置 */
    const renderAdvanced = () => {
      const advancedContent = renderAdvancedContent();
      if (!isTemplateBound.value) {
        return advancedContent;
      }

      return (
        <BklogPopover
          ref={advancedTemplateBoundPopoverRef}
          trigger='hover'
          hideDelay={600}
          options={
            {
              placement: 'top',
              theme: 'bklog-dark',
              appendTo: document.body,
              offset: [0, 8],
            } as any
          }
          content={renderTemplateBoundTipContent}
        >
          <div class='template-bound-advanced-target'>{advancedContent}</div>
        </BklogPopover>
      );
    };
    /**
     *
     * @returns 可见范围
     */
    const renderVisibility = () => {
      return (
        <div class='visibility-settings'>
          <div class='label-form-box'>
            <span class='label-title no-require'>{t('可见范围')}</span>
            <div class='form-box'>
              <TRadioGroup
                value={formData.value.visible_type}
                onChange={(value) => { if (typeof value === 'string') ((val: string) => {
                  formData.value.visible_type = val;
                  visibleBkBiz.value = val !== 'multi_biz' ? [] : cloneDeep(cacheVisibleList.value);
                })(value); }}
              >
                {visibleScopeSelectList.map(item => (
                  <TRadio
                    class='mr-24'
                    value={item.id}
                  >
                    {item.name}
                  </TRadio>
                ))}
              </TRadioGroup>
            </div>
          </div>
          {formData.value.visible_type === 'multi_biz' && (
            <div class='label-form-box'>
              <span class='label-title no-require'></span>
              <div class='form-box'>
                <t-select
                  style='width: 500px;'
                  value={visibleBkBiz.value}
                  options={nativeSpaceOptions(mySpaceList.value)}
                  scroll={{ type: 'virtual' }}
                  popupProps={{ overlayClassName: 'bklog-native-select-popup' }}
                  clearable
                  filterable
                  multiple
                  onChange={(val: (string | number)[]) => {
                    visibleBkBiz.value = val;
                    formData.value.visible_bk_biz_id = val;
                  }}
                />
              </div>
            </div>
          )}
        </div>
      );
    };
    const renderBasicInfo = () => (
      <div class='template-basic-info'>
        <div class='label-form-box'>
          <span class='label-title'>{t('模板名称')}</span>
          <div class='form-box'>
            <t-input
              placeholder={t('请输入')}
              value={templateName.value}
              onChange={(val: string) => {
                templateName.value = val;
              }}
            />
          </div>
        </div>
        <div class='label-form-box template-description-row'>
          <span class='label-title no-require'>{t('模板描述')}</span>
          <div class='form-box'>
            <t-textarea
              maxlength={128}
              placeholder={t('请输入')}
              autosize={{ minRows: 3, maxRows: 3 }}
              value={templateDescription.value}
              onChange={(val: string) => {
                templateDescription.value = val;
              }}
            />
          </div>
        </div>
      </div>
    );
    // 显式收集卡片内依赖，避免 Vue2 下嵌套 renderFn 漏追踪导致开关变更后高级设置不刷新
    const cardConfig = computed(() => {
      void cleaningMode.value;
      void formData.value.etl_params?.retain_extra_json;
      void formData.value.log_reporting_time;
      void enableMetaData.value;
      void isExtJsonExpandDepthEnabled.value;
      void expandDepthSelect.value;
      return [
        {
          title: t('基础信息'),
          key: 'basicInfo',
          renderFn: renderBasicInfo,
        },
        {
          title: t('清洗设置'),
          key: 'cleanSetting',
          renderFn: renderSetting,
        },
        {
          title: t('清洗结果'),
          key: 'cleanResult',
          renderFn: renderCleanResult,
        },
        {
          title: t('高级设置'),
          key: 'advancedSetting',
          renderFn: renderAdvanced,
        },
        {
          title: t('可见范围设置'),
          key: 'visibilitySettings',
          renderFn: renderVisibility,
        },
      ];
    });
    /**
     * 按当前「指定日志时间」选项同步 etl_fields 的 is_time / option 状态
     * - 日志上报时间：清除所有字段的 is_time 与 option 中的时间信息
     * - 指定字段为日志时间：仅指定字段保留 is_time 与时间配置
     */
    const syncLogTimeFields = () => {
      if (!formData.value.log_reporting_time) {
        const list = formData.value.etl_fields.map(item => {
          const isTime = item.field_name === formData.value.field_name;
          return {
            ...item,
            is_time: isTime,
            option: {
              time_zone: isTime ? formData.value.time_zone : '',
              time_format: isTime ? formData.value.time_format : '',
            },
          };
        });
        formData.value.etl_fields = list;
      } else {
        // 日志上报时间：清除所有字段的 is_time 和 option 中的时间信息
        formData.value.etl_fields = formData.value.etl_fields.map(item => ({
          ...item,
          is_time: false,
          option: {
            time_zone: '',
            time_format: '',
          },
        }));
      }
    };
    /**
     * 提交前的相关检验
     * @param callback
     * @param failedCallback
     * @returns
     */
    const handleSubmitValidate = async (callback: () => void, failedCallback?: () => void) => {
      loading.value = true;
      // 校验字段表格
      const validatePromises = fieldListRef.value?.validateFieldTable();
      if (validatePromises && validatePromises.length > 0) {
        try {
          await Promise.all(validatePromises);
        } catch {
          loading.value = false;
          showMessage(t('请完善清洗字段配置'), 'error');
          failedCallback?.();
          return;
        }
      }
      /**
       * 指定日志时间只在首次填写采集配置时校验。
       * 编辑已有采集项（含清洗列表）点下一步 / 提交时跳过，避免样本时间对不上拦住已保存配置。
       * 清洗模板与新建流程仍走原校验。
       */
      const needTimeCheck = shouldValidateSpecifiedLogTime({
        specifiesLogTime: !formData.value.log_reporting_time,
        editingExistingCollection: !props.isTempField && (isUpdate.value || props.isCleanField),
      });
      if (needTimeCheck) {
        const res = await requestCheckTime();
        if (!res) {
          loading.value = false;
          failedCallback?.();
          return;
        }
      }
      syncLogTimeFields();
      const { etl_fields: etlFields } = formData.value;

      if (isClean.value && etlFields.length === 0) {
        showMessage(t('请完成相关的清洗配置'), 'error');
        loading.value = false;
        failedCallback?.();
        return;
      }
      callback?.();
    };
    /**
     * 保存按钮
     * @param options 保存选项配置
     * @param options.action 操作类型: 'next'(默认) | 'back' | 'saveOnly'
     * @param options.callback 保存完成后的回调函数
     */
    const handleSubmitSave = async ({ action = 'next', callback }: ISubmitOptions = {}) => {
      if (basicLoading.value || loading.value) {
        callback?.(false);
        return;
      }
      pendingAction.value = action;
      handleSubmitValidate(
        async () => {
          isChangingExpandDepth.value =
            isExtJsonExpandDepthEnabled.value &&
            !!formData.value.etl_params?.retain_extra_json &&
            isExpandDepthChanged(
              expandDepthSelect.value,
              originExpandDepthSelect.value,
              originHadExtJsonConfig.value,
              originRetainExtraJson.value,
            );
          const confirmed = await confirmExpandDepthChange();
          if (!confirmed) {
            isChangingExpandDepth.value = false;
            loading.value = false;
            callback?.(false);
            return;
          }

          // 提交前按当前时间选项重新同步 is_time，确保切换「日志上报时间」后提交数据生效
          syncLogTimeFields();

          const { etl_params: etlParams, etl_fields: etlFields } = formData.value;
          const submitEtlParams = cloneDeep(etlParams);
          if (enableMetaData.value) {
            // 为 metadata_fields 每项补充 metadata_type（对齐旧版）
            const metadataFields =
              submitEtlParams.metadata_fields?.map(item => {
                item.metadata_type = 'path';
                return item;
              }) ?? [];
            submitEtlParams.metadata_fields = metadataFields;
          } else {
            submitEtlParams.path_regexp = null;
            submitEtlParams.metadata_fields = [];
          }
          const {
            storage_cluster_id: storageClusterId,
            allocation_min_days: allocationMinDays,
            storage_replies,
            es_shards: esShards,
            table_id,
            retention,
            storage_shards_nums: storageShardsNums,
          } = curCollect.value;
          /**
           * 编辑/创建清洗
           * 未完成的情况下，调用创建清洗配置接口 （storage_cluster_id = -1 或者为空，都代表未完成）
           */
          const isNeedCreate = (isUpdate.value && !!storageClusterId) || props.isCleanField;
          const url = (isNeedCreate ? ServicesInstance.collect.fieldCollection : ServicesInstance.clean.updateCleanStash);
          // 构建 payload（对齐旧版逻辑）
          const payload: Record<string, any> = {
            retain_original_text: submitEtlParams.retain_original_text,
            original_text_is_case_sensitive: submitEtlParams.original_text_is_case_sensitive ?? false,
            original_text_tokenize_on_chars: submitEtlParams.original_text_tokenize_on_chars ?? '',
            retain_extra_json: submitEtlParams.retain_extra_json ?? false,
            path_regexp: submitEtlParams.path_regexp,
            enable_retain_content: submitEtlParams.enable_retain_content,
            record_parse_failure: submitEtlParams.enable_retain_content,
            metadata_fields: submitEtlParams.metadata_fields,
          };
          if (
            shouldSubmitExtJsonConfig({
              retainExtraJson: !!payload.retain_extra_json,
              featureEnabled: isExtJsonExpandDepthEnabled.value,
              currentSelect: expandDepthSelect.value,
              originHadConfig: originHadExtJsonConfig.value,
              originRetainExtraJson: originRetainExtraJson.value,
            })
          ) {
            // 仅提交 expand_depth，不覆盖后台隐藏的 overflow_strategy
            payload.ext_json_config = {
              expand_depth: toSubmitExpandDepth(expandDepthSelect.value),
            };
            // 同步到 formData，供存储步骤透传
            formData.value.etl_params = {
              ...formData.value.etl_params,
              ext_json_config: { expand_depth: payload.ext_json_config.expand_depth },
            };
          } else if (formData.value.etl_params.ext_json_config) {
            // 存量无限场景：不主动改写，同时避免把 overflow_strategy 透传到下一步
            const { ext_json_config: _ignored, ...rest } = formData.value.etl_params as any;
            formData.value.etl_params = rest;
          }
          const data = {
            bk_biz_id: bkBizId.value,
            etl_params: {
              separator_regexp: cleaningMode.value === 'bk_log_regexp' ? submitEtlParams.separator_regexp : '',
              separator: submitEtlParams.separator,
              ...payload,
              ...(cleaningMode.value === 'bk_log_regexp' ? { is_grok: grokModeEnabled.value } : {}),
            },
          };
          const fieldsList = cleaningMode.value === 'bk_log_text' ? [] : etlFields;
          const isDorisEdit = isUpdate.value && curCollect.value.storage_cluster_type === 'doris';
          const requestData = isNeedCreate
            ? {
                ...data,
                clean_template_id: getSubmitCleanTemplateId(),
                fields: fieldsList,
                storage_cluster_id: storageClusterId,
                allocation_min_days: allocationMinDays ?? (isDorisEdit ? 0 : undefined),
                storage_replies,
                es_shards: esShards ?? storageShardsNums,
                table_id,
                retention: retention ?? (isDorisEdit ? 7 : undefined),
                etl_config: cleaningMode.value,
              }
            : {
                ...data,
                clean_template_id: getSubmitCleanTemplateId(),
                etl_fields: fieldsList,
                clean_type: cleaningMode.value,
              };
          const markSaved = prepareSave();
          url({
              params: {
                collector_config_id: curCollect.value.collector_config_id,
              },
              data: requestData,
            })
            .then(res => {
              loading.value = false;
              if (isUnmounted) return;
              if (res?.result) {
                markSaved();
                const showedDepthSuccess = isChangingExpandDepth.value && isNeedCreate;
                if (showedDepthSuccess) {
                  const depthLabel = getExpandDepthLabel(expandDepthSelect.value, key => t(key));
                  showMessage(t('动态字段解析层级已生效，新写入数据将按 {n} 解析。', { n: depthLabel }));
                  originHadExtJsonConfig.value = true;
                  originRetainExtraJson.value = true;
                  originExpandDepthSelect.value = expandDepthSelect.value;
                  isChangingExpandDepth.value = false;
                }
                if (action === 'saveOnly') {
                  // 只保存，不跳转
                  if (!showedDepthSuccess) {
                    showMessage(t('保存成功'));
                  }
                  callback?.(!hasConfigChanged(true));
                } else if (action === 'back') {
                  if (!showedDepthSuccess) {
                    showMessage(t('保存成功'));
                  }
                  // 保存成功后跳转到列表页
                  goListPage();
                } else {
                  const data = isNeedCreate
                    ? {
                        ...formData.value,
                        ...curCollect.value,
                        clean_template_id: getSubmitCleanTemplateId(),
                        etl_config: cleaningMode.value,
                      }
                    : {
                        ...formData.value,
                        clean_template_id: getSubmitCleanTemplateId(),
                        etl_config: cleaningMode.value,
                      };
                  emit('next', data);
                  if (props.isCleanField) {
                    emit('change-submit', true);
                  }
                }
              } else {
                if (isChangingExpandDepth.value && isNeedCreate) {
                  showMessage(t('配置未生效，创建新索引失败，请重试或联系管理员。'), 'error');
                  isChangingExpandDepth.value = false;
                } else {
                  showCollectSaveFailure(res, t('保存失败'));
                }
                callback?.(false);
              }
            })
            .catch(err => {
              loading.value = false;
              if (isChangingExpandDepth.value && isNeedCreate) {
                showMessage(t('配置未生效，创建新索引失败，请重试或联系管理员。'), 'error');
                isChangingExpandDepth.value = false;
              } else {
                showUnshownRequestError(err, t('保存失败'));
              }
              callback?.(false);
            });
        },
        () => callback?.(false),
      );
    };

    expose({
      hasConfigChanged,
      handleSubmitSave,
      isSubmitting: () => loading.value,
    });

    return () => (
      <div
        class='operation-step3-clean'
        v-loading={{
          loading: basicLoading.value,
          indicator: renderCleaningFormSkeleton,
          zIndex: Z_INDEX_LAYERS.PAGE_TOP,
        }}
      >
        {cardRender(showCardConfig.value, loading.value)}
        {hasOpenedCleanTemplateDialog.value && (
          <CleanTemplateDialog
            visible={cleanTemplateDialogVisible.value}
            bkBizId={bkBizId.value}
            onClose={() => {
              cleanTemplateDialogVisible.value = false;
            }}
            onPreview={template => {
              // "浏览清洗结果"：关闭选择模板弹窗，打开预览弹窗
              pendingSelectedTemplate.value = template;
              cleanTemplateDialogVisible.value = false;
              hasOpenedCleanResultPreviewDialog.value = true;
              cleanResultPreviewDialogVisible.value = true;
            }}
          />
        )}
        {hasOpenedCleanResultPreviewDialog.value && (
          <CleanResultPreviewDialog
            visible={cleanResultPreviewDialogVisible.value}
            bkBizId={bkBizId.value}
            template={pendingSelectedTemplate.value ?? currentSelectedTemplate.value}
            collectorConfigId={curCollect.value?.collector_config_id || ''}
            logExample={logOriginal.value}
            logExampleLoading={logOriginalLoading.value}
            isTempField={props.isTempField}
            originalTextTokenizeOnChars={defaultParticipleStr.value}
            collectStatus={props.collectStatus}
            onClose={() => {
              pendingSelectedTemplate.value = null;
              cleanResultPreviewDialogVisible.value = false;
            }}
            onRefresh={() => {
              getDataLog('refresh');
            }}
            onConfirm={(templateData, logExample, isTemplateConfigModified) => {
              const appliedTemplate = applyEtlConfigToForm(templateData);
              if (isTemplateConfigModified) {
                handleUnbindTemplate();
              } else {
                currentSelectedTemplate.value = appliedTemplate;
                cleanTemplateId.value = appliedTemplate.clean_template_id;
                cleanRuleMode.value = 'template';
              }
              // 同步弹窗中可能被修改的调试样例
              if (typeof logExample === 'string') {
                logOriginal.value = logExample;
              }
              pendingSelectedTemplate.value = null;
              cleanResultPreviewDialogVisible.value = false;
            }}
          />
        )}
        {hasOpenedReportLogSlider.value && (
          <ReportLogSlider
            isShow={showReportLogSlider.value}
            jsonText={jsonText.value}
            onChange={value => {
              showReportLogSlider.value = value;
            }}
          />
        )}
        <TDialog
          attach='body'
          dialogClassName='expand-depth-example-dialog'
          closeOnEscKeydown
          closeOnOverlayClick
          footer={false}
          header={t('解析示例')}
          visible={expandDepthExampleVisible.value}
          zIndex={expandDepthExampleZIndex.value}
          width={640}
          onClose={() => {
            expandDepthExampleVisible.value = false;
          }}
        >
          <div class='expand-depth-example-content'>
            <div class='example-block'>
              <div class='example-label'>{t('输入')}</div>
              <pre class='example-code'>{expandDepthExampleInput}</pre>
            </div>
            <div class='example-block'>
              <div class='example-label'>{expandDepthExampleTitle.value}</div>
              <pre class='example-code'>{expandDepthExampleResult.value}</pre>
              <p class='example-note'>{expandDepthExampleNote.value}</p>
            </div>
          </div>
        </TDialog>
        <div class='classify-btns-fixed'>
          {!props.isTempField && !props.isCleanField && (
            <TButton theme='default' variant='outline'
              class='mr-8'
              disabled={loading.value}
              onClick={() => {
                emit('prev', props.configData);
              }}
            >
              {t('上一步')}
            </TButton>
          )}
          {!props.isTempField && (
            <TButton
              class='width-88 mr-8'
              theme='primary'
              loading={showFooterProgress.value && pendingAction.value === 'next'}
              disabled={basicLoading.value || loading.value}
              onClick={() => handleSubmitSave()}
            >
              {props.isCleanField ? t('保存') : t('下一步')}
            </TButton>
          )}
          {/* 提交按钮：编辑模式且非清洗列表编辑且非模板编辑且显示"下一步"时显示 */}
          {isUpdate.value && !props.isCleanField && !props.isTempField && !props.isCleanField && (
            <TButton
              class='width-88 mr-8'
              theme='primary'
              loading={showFooterProgress.value && pendingAction.value === 'back'}
              disabled={basicLoading.value || loading.value}
              onClick={() => handleSubmitSave({ action: 'back' })}
            >
              {t('提交')}
            </TButton>
          )}

          {props.isTempField ? (
            <TButton
              class='width-88 mr-8'
              theme='primary'
              loading={showFooterProgress.value && pendingAction.value === 'template'}
              disabled={basicLoading.value || loading.value}
              onClick={handleTemplateSubmit}
            >
              {isEditTemp.value ? t('保存') : t('提交')}
            </TButton>
          ) : (
            <TButton theme='default' variant='outline'
              class='template-btn'
              loading={showFooterProgress.value && pendingAction.value === 'saveAsTemplate'}
              disabled={basicLoading.value || loading.value || formData.value.etl_fields.length === 0}
              onClick={() => {
                pendingAction.value = 'saveAsTemplate';
                handleSubmitValidate(() => {
                  loading.value = false;
                  templateDialogVisible.value = true;
                });
              }}
            >
              {t('另存为模板')}
            </TButton>
          )}
          {!props.isTempField && !props.isCleanField && (
            <TButton theme='default' variant='outline'
              class='mr-8'
              disabled={loading.value}
              onClick={async () => {
                formData.value = deepClone(cacheTemplateData.value);
                pendingSelectedTemplate.value = null;
                cleaningMode.value = cacheTemplateData.value.etl_config;
                visibleBkBiz.value = cacheTemplateData.value.visible_bk_biz_id;
                enableMetaData.value = !!cacheTemplateData.value.etl_params.path_regexp;
                await restoreCleanTemplateAssociation(initialCleanTemplateId.value);
              }}
            >
              {t('重置')}
            </TButton>
          )}
          <TButton theme="default"
            disabled={loading.value}
            onClick={() => {
              emit('cancel');
            }}
          >
            {t('取消')}
          </TButton>
        </div>
        {/* 另存为模板弹窗 */}
        <t-dialog
          draggable={false}
          closeOnOverlayClick={false}
          closeOnEscKeydown={true}
          dialogClassName={'clean-template-save-as-dialog'}
          width={'480'}
          footer={true}
          attach={'body'}
          visible={templateDialogVisible.value}
          header={t('另存为模板')}
          onClose={() => { (() => {
            templateDialogVisible.value = false;
          })(); }}
          confirmLoading={loading.value || isDialogConfirming(handleTempConfirm)}
          onConfirm={() => !loading.value && runDialogConfirmation(handleTempConfirm)}
        >
          <div class='template-content'>
            <span class='template-label'>{t('模板名称')}</span>
            <t-input
              class='template-input'
              value={templateName.value}
              onChange={(val: string) => {
                templateName.value = val;
              }}
              placeholder=''
            />
            <span class='template-label template-desc-label'>{t('模板描述')}</span>
            <t-textarea
              class='template-input'
              autosize={{ minRows: 3, maxRows: 3 }}
              maxlength={128}
              placeholder={t('请输入')}
              value={templateDescription.value}
              onChange={(val: string) => {
                templateDescription.value = val;
              }}
            />
          </div>
        </t-dialog>
        <TDialog
          attach='body'
          width='480'
          dialogClassName='template-save-confirm-dialog'
          closeOnEscKeydown
          closeOnOverlayClick={false}
          footer={false}
          visible={templateSaveConfirmVisible.value}
          zIndex={templateSaveConfirmZIndex.value}
          onClose={() => {
            templateSaveConfirmVisible.value = false;
          }}
        >
          <div class='template-save-confirm'>
            <div class='confirm-warning-icon'>
              <i class='bk-icon icon-exclamation' />
            </div>
            <div class='confirm-title'>{t('保存模板变更')}</div>
            <div class='confirm-description'>
              <i18n path='当前模板已生效到{0}个采集项，关联{1}个索引集'>
                <strong class='collector-count'>{templateCollectorCount.value}</strong>
                <strong>{templateIndexSetCount.value}</strong>
              </i18n>
              <div>
                {t('选择<同步所有采集项> 后，系统会将最新配置更新到全部关联采集项，可能会影响线上日志字段解析结果。')}
              </div>
            </div>
            <div class='confirm-actions'>
              <TButton
                theme='primary'
                loading={loading.value}
                onClick={() => handleTempConfirm(true)}
              >
                {t('同步所有采集项')}
              </TButton>
              <TButton theme='default' variant='outline'
                disabled={loading.value}
                onClick={() => handleTempConfirm(false)}
              >
                {t('仅保存模板')}
              </TButton>
            </div>
          </div>
        </TDialog>
      </div>
    );
  },
});
