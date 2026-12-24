<script setup lang="ts">

import { useApplicationStore } from '@/app/state/domains/application-store';
import { useRetrieveStore } from '@/app/state/domains/retrieve-store';

import { useGlobalsStore } from '@/app/state/domains/globals-store';

  import { asDictionary, includesValue } from '@/shared/utils/typed-record';

  import type { QueryField } from '../utils/const.common';
  import { Ref, computed, nextTick, onBeforeUnmount, ref, watch } from 'vue';
  import {
    formatDateTimeField as formatDateTimeValue,
    getCharLength,
    getOsCommandLabel,
    getRegExp,
  } from '@/shared/lib/util';
  import { Icon, Input as TInput } from 'tdesign-vue-next';
  import useLocale from '@/shared/composables/use-locale';

  import imgEnterKey from '@/shared/assets/images/icons/enter-key.svg';
  import imgUpDownKey from '@/shared/assets/images/icons/up-down-key.svg';
  import { Props } from 'tippy.js';

  import { DropdownLoadingSkeleton } from '@/shared/ui/loading/skeleton';
  import { dropdownWidthModifier } from '@/shared/global/dropdown-width';
  import PopInstanceUtil from '@/shared/global/pop-instance-util';
  import useFieldEgges from '@/shared/composables/use-field-egges';
  import { storeRuntimeCacheService } from '@/app/state/services/runtime-cache.service.js';
  import { BK_LOG_STORAGE, FieldInfoItem } from '@/app/state/store.type.ts';
  import BatchInput from '../../components/batch-input/index';
  import FuzzyMatchMode from './fuzzy-match-mode.vue';
  import { translateKeys } from '../utils/const-values';
  import {
    FulltextOperator,
    excludesFields,
    getFieldConditonItem,
    getInputQueryDefaultItem,
    withoutValueConditionList,
  } from '../utils/const.common.ts';
  const INPUT_MIN_WIDTH = 12;

  const props = defineProps({
    value: {
      type: [String, Object],
      default: '',
      required: true,
    },
    isInputFocus: {
      type: Boolean,
      default: false,
    },
  });

  const emit = defineEmits(['save', 'cancel', 'batch-input-change', "batchInputChange"]);
  const store = useApplicationStore();

  const formatDateTimeField = (value: unknown, fieldType: unknown) => {
    return store.isFormatDate ? formatDateTimeValue(value, fieldType) : value;
  };
  const { t } = useLocale();

  const indexFieldInfo = computed(() => store.indexFieldInfo);
  const fieldTypeMap = computed(() => asDictionary(useGlobalsStore().$state.fieldTypeMap));
  const currentFieldList = computed<QueryField[]>(() => store.filteredFieldList ?? []);
  const rawFieldList = computed<QueryField[]>(() => store.rawFieldList ?? []);
  const isNotIpSelectShow = computed(() => rawFieldList.value.some(item => item.field_name === '__ext.container_id'));

  const svgImg = ref({ imgUpDownKey, imgEnterKey });
  const isArrowDown = ref(true);

  const searchValue = ref('');
  const refConditionInput: Ref<HTMLInputElement | null> = ref(null);
  const refFullTexarea: Ref<HTMLElement | null> = ref(null);
  const refUiValueOperator: Ref<HTMLElement | null> = ref(null);
  const refUiValueOperatorList: Ref<HTMLElement | null> = ref(null);
  const activeIndex: Ref<number | null> = ref(0);
  const refSearchResultList: Ref<HTMLElement | null> = ref(null);
  const refFilterInput: Ref<HTMLElement | null> = ref(null);
  // 条件Value选择列表
  const refValueTagInputOptionList: Ref<HTMLElement | null> = ref(null);

  // 操作符下拉当前激活Index
  const operatorActiveIndex = ref(0);

  const tippyOptions: Partial<Props> = {
    // flip: false,
    placement: 'bottom-start',
    maxWidth: 'none',
    onCreate: instance => instance.popper.classList.add('bklog-condition-values-popup'),
    delay: [0, 300],
    popperOptions: {
      placement: 'bottom-start',
      modifiers: [
        dropdownWidthModifier,
        {
          name: 'preventOverflow',
          options: {
            boundary: document.body,
          },
        },
        {
          name: 'flip',
          options: {
            boundary: document.body,
          },
        },
      ],
    },
  };

  const getOperatorLable = (operator: string) => {
    if (translateKeys.includes(operator)) {
      if (/[\u4e00-\u9fff]/.test(operator)) {
        return t(operator);
      }

      return operator;
    }

    return operator;
  };

  const isBatchInputOpen = ref(false);
  const canShowConditionPopup = () => !isBatchInputOpen.value;
  const fieldOptionListInstance = new PopInstanceUtil({
    refContent: '',
    arrow: true,
    newInstance: true,
    onShowFn: canShowConditionPopup,
    tippyOptions: {
      placement: 'auto',
      theme: 'log-dark',
      delay: [0, 300],
    },
  });

  // 操作符下拉实例
  const operatorInstance = new PopInstanceUtil({
    refContent: refUiValueOperatorList,
    arrow: false,
    newInstance: true,
    onShowFn: canShowConditionPopup,
    onHiddenFn: () => {
      isArrowDown.value = true;
      operatorActiveIndex.value = 0;
      return true;
    },
    tippyOptions,
  });

  let conditionBlurTimer: ReturnType<typeof setTimeout> | null = null;

  // 条件Value弹出下拉实例
  const conditionValueInstance = new PopInstanceUtil({
    refContent: refValueTagInputOptionList,
    arrow: false,
    newInstance: true,
    watchElement: refConditionInput,
    onShowFn: () => {
      if (!canShowConditionPopup()) return false;
      conditionBlurTimer && clearTimeout(conditionBlurTimer);
      conditionBlurTimer = null;
      return true;
    },
    onHiddenFn: () => {
      refValueTagInputOptionList.value?.querySelector('li.is-hover')?.classList.remove('is-hover');
      return true;
    },
    tippyOptions: {
      ...tippyOptions,
      hideOnClick: false,
    },
  });

  const fullTextField = ref({
    field_name: '*',
    is_full_text: true,
    field_alias: t('全文检索'),
    query_alias: t('全文检索'),
    field_type: '',
    field_operator: [
      {
        operator: FulltextOperator,
        label: t('包含'),
        placeholder: t('请选择或直接输入，Enter分隔'),
      },
    ],
  });

  const activeFieldItem = ref(getFieldConditonItem());
  const condition = ref(getInputQueryDefaultItem());
  const hasConditionValueTip = computed(() => {
    return !['_ip-select_', '*'].includes(activeFieldItem.value.field_name);
  });

  const { requestFieldEgges, isRequesting, setIsRequesting, isValidateEgges } = useFieldEgges();

  const getFieldWeight = (field: QueryField) => {
    if (field.is_virtual_alias_field) {
      return 102;
    }

    if (field.field_name === '*') {
      return 101;
    }

    if (field.field_name === 'log') {
      return 100;
    }

    if (includesValue(['text'], field.field_type)) {
      return 50;
    }

    return 0;
  };

  const fieldList = computed(() => {
    let list: QueryField[] = [fullTextField.value];
    list = list.concat(currentFieldList.value);
    if (!isNotIpSelectShow.value) {
      list.push({
        field_name: '_ip-select_',
        field_type: '',
        query_alias: '',
        is_full_text: true,
        field_alias: t('IP目标'),
        field_operator: [],
      });
    }
    return list.map((field: any) => ({ ...field, weight: getFieldWeight(field) })).sort((a, b) => b.weight - a.weight);
  });

  const textDir = computed(() => {
    const textEllipsisDir = store.storage[BK_LOG_STORAGE.TEXT_ELLIPSIS_DIR];
    return textEllipsisDir === 'start' ? 'rtl' : 'ltr';
  });

  // 判定当前选中条件是否需要设置Value
  const isShowConditonValueSetting = computed(() => !withoutValueConditionList.includes(condition.value.operator));

  /**
   * 是否有检验错误
   */
  const isExitErrorTag = computed(() => {
    if (includesValue(['long', 'integer', 'float'], activeFieldItem.value.field_type)) {
      const regex = new RegExp(/^-?\d+\.?\d*$/);
      const result = condition.value.value.map(val => regex.test(val));
      return result.some(val => !val);
    }

    return false;
  });

  /**
   * 确定按钮是否激活
   */
  const isSaveBtnActive = computed(() => {
    if ((typeof props.value === 'string' && props.value.length) || activeFieldItem.value.field_name === '_ip-select_') {
      return true;
    }

    if (isShowConditonValueSetting.value) {
      return condition.value.value.length > 0 && !isExitErrorTag.value;
    }

    return condition.value.operator.length > 0;
  });

  const filterFieldList = computed(() => {
    const searchText = searchValue.value.trim().toLowerCase();
    const regExp = getRegExp(searchText, 'i');
    const filterFn = (field: { field_type: string; field_name: string; query_alias: any; }) =>
      field.field_type !== '__virtual__' &&
      !excludesFields.includes(field.field_name) &&
      regExp.test(`${field.query_alias || ''}${field.field_name}`);

    const mapFn = (item: QueryField) => {
      const fullText = `${item.query_alias || ''}${item.field_name}`.toLowerCase();
      return Object.assign({}, item, {
        first_name: item.query_alias || item.field_name,
        last_name: item.field_name,
        matchIndex: item.field_name === '*' ? 0 : fullText.indexOf(searchText),
        matchType: item.field_name === '*' ? 2 : fullText === searchText ? 2 : 1,
      });
    };

    const sortByMatch = (a: { matchType: number; matchIndex: number; }, b: { matchType: number; matchIndex: number; }) => {
      if (a.matchType !== b.matchType) {
        return b.matchType - a.matchType;
      }
      if (a.matchIndex !== b.matchIndex) {
        return a.matchIndex - b.matchIndex;
      }
      return a.matchIndex - b.matchIndex;
    };

    return fieldList.value.filter(filterFn).map(mapFn).sort(sortByMatch);
  });

  const handleBatchShowChange = (visible: boolean) => {
    isBatchInputOpen.value = visible;
    if (visible) {
      // 保留主条件面板的草稿，只收起次级浮层和待执行的显示。
      fieldOptionListInstance.hide();
      operatorInstance.hide();
      conditionValueInstance.hide();
    }
    emit('batch-input-change', visible);
  };

  const handleBatchInputChange = (selectData: string[]) => {
    condition.value.value = [...new Set([...(condition.value.value || []), ...selectData])];
  };
  const tagValidateFun = (item: string) => {
    // 如果是数值类型， 返回一个检验的函数
    if (includesValue(['long', 'integer', 'float'], activeFieldItem.value.field_type)) {
      return /^-?\d+\.?\d*$/.test(item);
    }

    return true;
  };

  const activeOperator = computed(
    () =>
      activeFieldItem.value.field_operator.find(op => op.operator === condition.value.operator) ?? {
        label: condition.value.operator,
        operator: condition.value.operator,
      },
  );

  const FUZZY_MATCH_OPERATOR_LIST = ['contains match phrase', 'not contains match phrase', '=~', '!=~'];
  const FUZZY_NEGATIVE_OPERATOR_LIST = ['not contains match phrase', '!=~'];

  const isFuzzyMatchAvailable = computed(() => {
    return (
      includesValue(['text', 'string'], activeFieldItem.value.field_type) &&
      FUZZY_MATCH_OPERATOR_LIST.includes(condition.value.operator)
    );
  });

  const getFuzzyOperator = (isWildcard: boolean) => {
    const isNegative = FUZZY_NEGATIVE_OPERATOR_LIST.includes(condition.value.operator);
    if (isNegative) {
      return isWildcard ? '!=~' : 'not contains match phrase';
    }

    return isWildcard ? '=~' : 'contains match phrase';
  };

  const fuzzyMatchOperator = computed(() => {
    return getFuzzyOperator(Boolean(condition.value.isInclude));
  });

  const fuzzyMatchEngine = computed(() => {
    const indexSetIds = store.isUnionSearch ? store.unionIndexList : [store.indexId];
    const selectedIndexSetList = useRetrieveStore().$state.flatIndexSetList.filter(
(      item) => indexSetIds.includes(String(item.index_set_id)) || indexSetIds.includes(item.index_set_id),
    );

    return selectedIndexSetList.length && selectedIndexSetList.every((item) => item.support_doris) ? 'doris' : 'es';
  });

  const fuzzyMatchValue = computed({
    get() {
      return Array.isArray(condition.value.value) ? condition.value.value : [];
    },
    set(value: string[]) {
      condition.value.value = Array.isArray(value) ? [...value] : [];
    },
  });

  const handleFuzzyRelationChange = (relation: 'AND' | 'OR') => {
    condition.value.relation = relation;
  };

  const handleFuzzyWildcardChange = (isWildcard: boolean) => {
    condition.value.isInclude = isWildcard;
  };

  const scrollActiveItemIntoView = () => {
    if (activeIndex.value !== null && activeIndex.value >= 0) {
      const target = refSearchResultList.value?.querySelector(`[data-tab-index="${activeIndex.value}"]`);
      target?.scrollIntoView({ block: 'nearest' });
    }
  };

  const installOperatorSelect = () => {
    operatorInstance.initInistance(refUiValueOperator.value);
  };

  const unInstallOperatorSelect = () => {
    operatorInstance.uninstallInstance();
  };

  const restoreFieldAndCondition = () => {
    // 如果 props.value 是字符串类型（全文检索），不需要恢复
    if (typeof props.value === 'string') {
      return;
    }

    const valueField = (props.value as any)?.field;
    if (!valueField) {
      return;
    }

    // 先在 fieldList 中查找匹配的字段
    const matchedField = fieldList.value.find(field => field.field_name === valueField);
    if (!matchedField) {
      return;
    }

    // 恢复字段信息
    Object.assign(activeFieldItem.value, matchedField);

    // 恢复条件信息
    const { operator, relation = 'OR', isInclude, value = [] } = (props.value ?? {}) as Record<string, any>;
    Object.assign(condition.value, { operator, relation, isInclude, value: [...value] });

    // 在 filterFieldList 中查找匹配的字段索引
    // 只匹配 field_name 和 field_type，不要求操作符必须匹配 field_operator[0]
    let filterIndex = filterFieldList.value.findIndex(
      (field: any) =>
        field.field_name === activeFieldItem.value.field_name && field.field_type === activeFieldItem.value.field_type,
    );

    // 如果找到了匹配的字段，确保操作符在该字段的操作符列表中
    if (filterIndex !== -1) {
      const foundField = filterFieldList.value[filterIndex];
      const hasOperator = foundField.field_operator?.some((op) => op.operator === condition.value.operator);
      // 如果操作符不在列表中，使用第一个可用的操作符
      if (!hasOperator && foundField.field_operator?.length > 0) {
        condition.value.operator = foundField.field_operator[0].operator;
      }
    } else {
      // 如果找不到匹配的字段，说明可能被搜索过滤掉了
      // 清空搜索值，让字段显示出来
      if (searchValue.value.length > 0) {
        searchValue.value = '';
        // 清空搜索后，filterFieldList 会重新计算，需要再次查找
        nextTick(() => {
          filterIndex = filterFieldList.value.findIndex(
            (field: any) =>
              field.field_name === activeFieldItem.value.field_name &&
              field.field_type === activeFieldItem.value.field_type,
          );
          if (filterIndex !== -1) {
            const foundField = filterFieldList.value[filterIndex];
            activeIndex.value = filterIndex;
            const hasOperator = foundField.field_operator?.some((op) => op.operator === condition.value.operator);
            if (!hasOperator && foundField.field_operator?.length > 0) {
              condition.value.operator = foundField.field_operator[0].operator;
            }
          } else {
            // 如果清空搜索后还是找不到，使用默认索引
            activeIndex.value = 0;
          }
        });
        return;
      }
      // 如果搜索值已经为空但还是找不到，使用默认的第一个字段
      filterIndex = 0;
      if (filterFieldList.value.length > 0) {
        Object.assign(activeFieldItem.value, filterFieldList.value[0]);
        if (filterFieldList.value[0]?.field_operator?.length > 0) {
          condition.value.operator = filterFieldList.value[0].field_operator[0].operator;
        }
      }
    }

    activeIndex.value = filterIndex;
  };

  /**
   * 接口返回结果是否为空
   */
  const isFieldListEmpty = computed(() => !indexFieldInfo.value.is_loading && !currentFieldList.value.length);
  const isSearchEmpty = computed(() => !isFieldListEmpty.value && !filterFieldList.value.length);
  const exceptionType = computed(() => (isFieldListEmpty.value ? 'empty' : 'search-empty'));

  /**
   * 全文检索输入是否为空值
   */
  const isFulltextInput = computed(() => typeof props.value === 'string' && props.value.length > 0);

  /**
   * 是否显示全文检索文本 & 快捷键使用说明
   * 如果当前是光标在input输入框之内 & 当前激活字段索引为0时，说明当前选中的是全文检索
   * 如果当前激活条目为IP目标，此时判定也为生效，用于展示IP选择器使用说明
   */
  const showFulltextMsg = computed(() => {
    return (
      activeFieldItem.value.field_name === '_ip-select_' ||
      (props.isInputFocus && activeFieldItem.value.field_name === '*')
    );
  });

  const setDefaultActiveIndex = () => {
    let newValue: number | null = 0;

    if (props.isInputFocus === true) {
      newValue = null;
    }

    if (searchValue.value.length > 0) {
      newValue = null;
    }

    activeIndex.value = newValue;
  };

  watch(
    activeIndex,
    () => {
      if (activeIndex.value !== null && activeIndex.value > 0) {
        nextTick(() => {
          installOperatorSelect();
        });
        return;
      }

      unInstallOperatorSelect();
    },
    { immediate: true },
  );

  watch(
    searchValue,
    () => {
      nextTick(() => {
        // 如果 props.value 是对象类型且有 field 属性，说明需要恢复字段状态，不要重置索引
        if (typeof props.value === 'object' && props.value !== null && (props.value as any).field) {
          // 只在搜索值变化时重新查找匹配的字段索引，但不要重置为默认值
          const valueField = (props.value as any).field;
          const filterIndex = filterFieldList.value.findIndex((field: any) => field.field_name === valueField);
          if (filterIndex !== -1) {
            activeIndex.value = filterIndex;
          }
          return;
        }
        setDefaultActiveIndex();
      });
    },
    { immediate: true },
  );

  const getFieldIcon = (fieldType: string | number | null) => {
    return fieldTypeMap.value?.[String(fieldType)] ? fieldTypeMap.value?.[String(fieldType)]?.icon : 'bklog-icon bklog-unkown';
  };

  const getFieldIconColor = (type: string | number | null) => {
    return fieldTypeMap.value?.[String(type)] ? fieldTypeMap.value?.[String(type)]?.color : 'var(--bklog-surface-component-hover)';
  };

  const getFieldIconTextColor = (type: string | number | null) => {
    const fieldType = fieldTypeMap.value?.[String(type)];
    return fieldType && 'textColor' in fieldType ? fieldType.textColor : undefined;
  };

  const resetActiveFieldItem = () => {
    activeFieldItem.value = getFieldConditonItem();
    condition.value = getInputQueryDefaultItem();
    activeIndex.value = null;
  };

  const resetParams = () => {
    resetActiveFieldItem();
    searchValue.value = '';
    activeIndex.value = null;
    isConditionValueInputFocus.value = false;
  };

  const setFullTextFocus = () => {
    if (activeFieldItem.value.field_name === '*' && !isConditionValueInputFocus.value) {
      refFullTexarea?.value?.focus();
    }
  };

  /**
   * 字段列表点击事件
   * @param item 当前字段信息
   * @param index 当前字段索引信息
   * @param activeCondition 是否自动激活匹配值
   */
  const handleFieldItemClick = (item: { field_name: string; }, index: number, activeCondition = true) => {
    conditionValueInputVal.value = '';

    // 避免重复提交设置
    if (!item || activeFieldItem.value.field_name === item?.field_name) {
      return;
    }

    resetActiveFieldItem();
    Object.assign(activeFieldItem.value, item);
    activeIndex.value = index;
    condition.value.operator = activeFieldItem.value.field_operator?.[0]?.operator;
    condition.value.relation = 'OR';
    condition.value.isInclude = includesValue(['text', 'string'], activeFieldItem.value.field_type) ? false : null;

    if ((props.value as any).field === item.field_name) {
      restoreFieldAndCondition();
    }

    if (activeCondition) {
      handleConditionValueClick({ target: refConditionInput.value } as any, true);

      if (isValidateEgges(item)) {
        setIsRequesting(true);

        nextTick(() => {
          // Switching fields updates this same popup; discard any previous close timer.
          conditionValueInstance.cancelHide();
          if (!conditionValueInstance.isShown()) {
            const target = refConditionInput.value?.parentNode;
            target && conditionValueInstance.show(target, true);
          }
        });

        if (isShowConditonValueSetting.value && hasConditionValueTip.value) {
          requestFieldEgges(item, null, () => nextTick(() => {
            if (!conditionValueInstance.repositionTippyInstance()) {
              if (!isOperatorInstanceActive()) {
                if (!conditionValueInstance.isShown()) {
                  const target = refConditionInput.value?.parentNode;
                  target && conditionValueInstance.show(target, true);
                }
              }
            }
          }));
        } else {
          conditionValueInstance.hide(100);
          setIsRequesting(false);
        }
      }
    }

    if (!isValidateEgges(item)) {
      // 如果是全文检索字段，等待 DOM 更新完成后再隐藏弹窗
      if (item.field_name === '*') {
        nextTick(() => {
          conditionValueInstance.hide(0);
        });
      } else {
        conditionValueInstance.hide(isFuzzyMatchAvailable.value ? 0 : 100);
      }
    }

    setFullTextFocus();
  };

  const handleCancelBtnClick = () => {
    resetParams();
    emit('cancel');
  };

  const handelSaveBtnClick = () => {
    if (!isSaveBtnActive.value) {
      return;
    }

    const isIpSelect = activeFieldItem.value.field_name === '_ip-select_';
    if (isIpSelect) {
      resetParams();
      emit('save', 'ip-select-show');
      return;
    }
    // 如果条件值为空 并且当前条件需要条件值
    // 禁止提交
    if (
      isShowConditonValueSetting.value &&
      !condition.value.value.length &&
      !showFulltextMsg.value &&
      !isFieldListEmpty.value &&
      !isFulltextInput.value &&
      !isSearchEmpty.value
    ) {
      return;
    }

    const isFulltextValue = activeFieldItem.value.field_name === '*';
    let result: any = {
      ...condition.value,
      field: activeFieldItem.value.field_name,
      field_type: activeFieldItem.value.field_type,
    };

    // 如果是全文检索 | 字段列表为空 | 搜索结果为空
    if (isFulltextValue || isFieldListEmpty.value || isSearchEmpty.value || isFulltextInput.value) {
      // 全文检索值为空，说明是是新增全文检索
      // 此时，检索值还在Input输入框内，这里result设置为 undefined；
      if (!condition.value.value.length) {
        result = undefined;
      }
    }

    // 如果是空操作符禁止提交
    // 或者当前校验不通过禁止提交
    if (
      (result && (!result.operator || (isShowConditonValueSetting.value && result.value.length === 0))) ||
      isExitErrorTag.value
    ) {
      return;
    }

    // 如果是不需要条件值，清理掉缓存的条件值
    if (!isShowConditonValueSetting.value) {
      result.value = [];
    }

    conditionValueInstance.hide();
    resetParams();
    emit('save', result);
  };

  const refValueTagInput: Ref<HTMLInputElement | null> = ref(null);
  const isConditionValueInputFocus = ref(false);
  const conditionValueActiveIndex: Ref<number | null> = ref(-1);
  const conditionValueInputVal = ref('');
  // 标记是否正在输入法组合过程中
  const isComposing = ref(false);

  /**
   * 获取当前选中字段的匹配列表
   */
  const activeItemMatchList = computed(() => {
    return (fieldAggsItems.value[activeFieldItem.value.field_name] ?? []).filter(
(      item: string) => !(condition.value.value ?? []).includes(item),
    );
  });

  /**
   * 判定当前如果展示空状态
   * 判定是搜索为空还是数据为空
   */
  const conditionValueEmptyType = computed(() => {
    if (!(fieldAggsItems.value[activeFieldItem.value.field_name] ?? []).length) {
      return 'empty';
    }

    if (conditionValueInputVal.value.length) {
      return 'search-empty';
    }

    return 'empty';
  });

  const fieldAggsItems = computed(() => {
    void store.fieldAggsItemsVersion;
    return storeRuntimeCacheService.getFieldAggsItems(store.indexId || 'default');
  });

  const currentEditTagIndex: Ref<number | null> = ref(null);

  const handleConditonValueTagItemClick = () => {
    isConditionValueInputFocus.value = true;

    tagInputTimer && clearTimeout(tagInputTimer);
    tagInputTimer = null;
  };

  const handleEditTagDBClick = (e: MouseEvent, tagContent: unknown, tagIndex: number|null) => {
    const parent = (e.target as HTMLElement).parentElement!;
    tagInputTimer && clearTimeout(tagInputTimer);
    tagInputTimer = null;

    currentEditTagIndex.value = tagIndex;
    setTimeout(() => {
      parent.querySelector<HTMLInputElement>('.tag-item-input')?.focus();
    }, 500);
  };

  const handleConditionValueClick = (e?: MouseEvent, autoFocus = false) => {
    conditionValueInstance.cancelHide();
    conditionBlurTimer && clearTimeout(conditionBlurTimer);
    conditionBlurTimer = null;

    // tag-item-input edit-input
    if (!e || (e.target as HTMLElement)?.classList?.contains('edit-input')) {
      return;
    }

    conditionValueActiveIndex.value = null;

    if (autoFocus) {
      refValueTagInput?.value?.focus();
      conditionValueActiveIndex.value = 0;
    }

    if (activeItemMatchList.value.length > 0) {
      if (!conditionValueInstance.isShown()) {
        const target = refConditionInput.value?.parentNode;
        conditionValueInstance.show(target, true);
      }
    }
  };

  let tagInputTimer: any | null = null;

  const handleTagInputBlur = () => {
    currentEditTagIndex.value = null;

    tagInputTimer = setTimeout(() => {
      isConditionValueInputFocus.value = false;
    }, 300);
  };

  const handleTagInputEnter = (e: { isComposing: any; }) => {
    // 如果正在输入法组合过程中，不处理Enter事件
    if (e?.isComposing || isComposing.value) {
      return;
    }
    currentEditTagIndex.value = null;
  };

  // 输入法组合开始
  const handleCompositionStart = () => {
    isComposing.value = true;
  };

  // 输入法组合结束
  const handleCompositionEnd = () => {
    isComposing.value = false;
  };
  /**
   * 当前快捷键操作是否命中条件相关弹出
   */
  const isConditionValueFocus = () => {
    const instance = conditionValueInstance.getTippyInstance();
    return isConditionValueInputFocus.value && instance?.state.isShown;
  };

  const handleInputValueChange = (e: { target: any; }) => {
    const input = e.target;
    const value = input.value;
    const charLen = Math.max(getCharLength(value), 1);

    input.style.setProperty('width', `${charLen * INPUT_MIN_WIDTH}px`);
    conditionValueInputVal.value = input.value;

    // 如果当前输入框有值，此时设置当前Active Index为null
    // 避免Enter时校验 conditionValueActiveIndex 所对应的值
    if (conditionValueInputVal.value.length) {
      conditionValueActiveIndex.value = null;
    }

    // 如果当前输入框没有值，此时设置当前Active Index为0， 默认选中第一个
    if (conditionValueActiveIndex.value === null && conditionValueInputVal.value.length === 0) {
      conditionValueActiveIndex.value = 0;
    }

    if (!isValidateEgges(activeFieldItem.value)) {
      if (conditionValueInputVal.value.length) {
        const target = refConditionInput.value?.parentNode;
        if (target) {
          conditionValueInstance.show(target, true);
        }
        return;
      }

      conditionValueInstance.hide(100);
      return;
    }

    setIsRequesting(true);

    const target = refConditionInput.value?.parentNode;
    if (!operatorInstance.isShown() && target) {
      nextTick(() => {
        conditionValueInstance.show(target, true);
      });
    }

    requestFieldEgges(activeFieldItem.value, conditionValueInputVal.value, () => {
      if (!operatorInstance.isShown()) {
        conditionValueInstance.repositionTippyInstance();

        if (!conditionValueInstance.isShown() && !conditionValueInstance.isInstanceShowing()) {
          if (target) {
            conditionValueInstance.show(target, true);
          }
        }
      }
    });
  };

  const handleConditionValueInputFocus = (_e: unknown) => {
    isConditionValueInputFocus.value = true;
    conditionBlurTimer && clearTimeout(conditionBlurTimer);
    conditionBlurTimer = null;

    // handleConditionValueClick(e);
  };

  const handleDeleteTagItem = (index: number) => {
    condition.value.value.splice(Number(index), 1);
  };

  // 清空检索内容
  const handleClearBtnClick = () => {
    condition.value.value.splice(0);
  };

  const handleOperatorBtnClick = () => {
    operatorInstance.show(refUiValueOperator.value);
    setTimeout(() => {
      conditionValueInstance.hide(100);
    });
  };

  const appendConditionValue = (value: string) => {
    if (!condition.value.value.includes(value)) {
      condition.value.value.push(value);
      return true;
    }

    return false;
  };

  /**
   * 点击条件值下拉选项
   * 如果条件列表已有此值，取消选中
   * @param {*} value
   * @param {*} index
   */
  const handleTagItemClick = (value: string, index: number | string) => {
    if (refValueTagInput.value) refValueTagInput.value.value = '';
    conditionValueInputVal.value = '';
    conditionBlurTimer && clearTimeout(conditionBlurTimer);
    conditionBlurTimer = null;

    if (!appendConditionValue(value)) {
      condition.value.value.splice(Number(index), 1);
    }
  };

  /**
   * 通用方法：根据键盘上下键操作，设置对应参数当前激活Index的值
   */
  const setActiveObjectIndex = (objIndex: Ref<number|null,number|null>, matchList: string|any[], isIncrease = true) => {
    const maxIndex = matchList.length - 1;
    let newValue: number;

    if (objIndex.value === null) {
      objIndex.value = -1;
    }

    if (isIncrease) {
      if (objIndex.value < maxIndex) {
        newValue = objIndex.value + 1;
        objIndex.value = newValue;
      } else {
        newValue = 0;
        objIndex.value = 0;
      }
    } else {
      if (objIndex.value > 0) {
        newValue = objIndex.value - 1;
        objIndex.value = newValue;
      } else {
        newValue = maxIndex;
        objIndex.value = maxIndex;
      }
    }
  };

  /**
   * 设置当前条件值激活Index
   */
  const setConditionValueActiveIndex = (isIncrease = true) => {
    setActiveObjectIndex(conditionValueActiveIndex, activeItemMatchList.value, isIncrease);
  };

  /**
   * 判断当前操作符选择下拉是否激活
   */
  const isOperatorInstanceActive = () => {
    return (
      operatorInstance.isInstanceShowing() ||
      (operatorInstance.isShown() && activeFieldItem.value.field_operator?.length)
    );
  };

  /**
   * 手动选择操作符值改变之后
   * 判定是否已有值，如果条件值为空
   * 自动弹出选择值
   */
  const afterOperatorValueEnter = () => {
    if (isShowConditonValueSetting.value && !condition.value.value.length) {
      nextTick(() => {
        handleConditionValueClick();
      });
    }
  };

  /**
   * 键盘enter键事件处理
   */
  const resolveConditonValueInputEnter = () => {
    // 判断当前操作符选择下拉是否激活
    if (isOperatorInstanceActive()) {
      operatorInstance?.hide();
      afterOperatorValueEnter();
      return;
    }

    // 如果需要设置条件
    // 条件选择或者输入框已经渲染出来
    if (
      refValueTagInput.value &&
      !isSearchEmpty.value &&
      !isFieldListEmpty.value &&
      activeIndex.value !== null &&
      activeIndex.value !== null && activeIndex.value >= 0
    ) {
      const instance = conditionValueInstance.getTippyInstance();

      // 如果当前没有自动focus条件选择
      if (!isConditionValueInputFocus.value) {
        handleConditionValueClick({ target: refConditionInput.value } as any, true);
        return;
      }

      // 如果是条件选择下拉已经展开，查询当前选中项
      if (instance?.state.isShown && conditionValueActiveIndex.value !== null && conditionValueActiveIndex.value >= 0) {
        const val = activeItemMatchList.value[conditionValueActiveIndex.value];
        if (val !== undefined) {
          handleTagItemClick(val, conditionValueActiveIndex.value);
          refValueTagInput.value.value = '';

          // 自动选中条件值列表的下一步个匹配项
          setConditionValueActiveIndex(true);

          // 设置当前行样式，避免Vue实例渲染，这里直接操作DOM进行class赋值
          // activeConditionValueOption();
          return;
        }
      }

      // 如果有可以自动联想的内容 & 没有自动展开下拉提示
      // 此时，自动展开下拉提示
      if (!instance?.state.isShown && activeItemMatchList.value.length) {
        handleConditionValueClick({ target: refConditionInput.value } as any);
      }

      // 如果是条件输入框内有数据执行数据填入操作
      // 清空输入框
      if (refValueTagInput.value.value) {
        appendConditionValue(refValueTagInput.value.value);
        refValueTagInput.value.value = '';
        return;
      }
      return;
    }

    setFullTextFocus();
  };

  /**
   * 设置当前条件激活Index
   */
  const setOperatorActiveIndex = (isIncrease = true) => {
    setActiveObjectIndex(operatorActiveIndex, activeFieldItem.value.field_operator, isIncrease);
    const operator = activeFieldItem.value.field_operator[operatorActiveIndex.value]?.operator;
    if (condition.value.operator !== operator) {
      condition.value.operator = operator;
      nextTick(() => {
        const target = refUiValueOperatorList.value?.querySelector('.ui-value-option.active');
        target?.scrollIntoView({ block: 'nearest' });
      });
    }
  };

  /**
   * 设置待选择字段列表条件激活Index
   */
  const setFieldListActiveIndex = (isIncrease = true) => {
    setActiveObjectIndex(activeIndex, filterFieldList.value, isIncrease);
  };

  /**
   * 字段列表键盘上下键响应事件
   */
  const handleFieldListKeyupAndKeydown = () => {
    if (filterFieldList.value.length && !isConditionValueFocus() && !isOperatorInstanceActive()) {
      if (activeIndex.value !== null && activeIndex.value < filterFieldList.value.length && activeIndex.value !== null && activeIndex.value >= 0) {
        handleFieldItemClick(filterFieldList.value[activeIndex.value], activeIndex.value, false);
        scrollActiveItemIntoView();
        return;
      }
    }
  };

  const handleArrowUpKeyEvent = () => {
    if (isConditionValueFocus()) {
      setConditionValueActiveIndex(false);
      return;
    }

    if (isOperatorInstanceActive()) {
      setOperatorActiveIndex(false);
      return;
    }

    setFieldListActiveIndex(false);
    handleFieldListKeyupAndKeydown();
    return;
  };

  const handleArrowDownKeyEvent = () => {
    if (isConditionValueFocus()) {
      setConditionValueActiveIndex(true);
      return;
    }

    if (isOperatorInstanceActive()) {
      setOperatorActiveIndex(true);
      return;
    }

    setFieldListActiveIndex(true);
    handleFieldListKeyupAndKeydown();
  };

  const handleEscKeyEvent = (e: KeyboardEvent) => {
    if (isConditionValueFocus()) {
      stopEventPreventDefault(e);
      refValueTagInput?.value?.blur();
      conditionValueInstance.hide(100);
      return;
    }

    if (isOperatorInstanceActive()) {
      stopEventPreventDefault(e);
      operatorInstance?.hide();
      return;
    }

    return;
  };

  const stopEventPreventDefault = (e: Partial<Pick<Event, 'stopPropagation' | 'preventDefault' | 'stopImmediatePropagation'>> & { target?: unknown }) => {
    e.stopPropagation?.();
    e.preventDefault?.();
    e.stopImmediatePropagation?.();
  };

  const handleKeydownClick = (e: KeyboardEvent) => {
    // 批量输入弹窗打开时，检索面板不拦截 Enter、方向键和 Esc。
    if (isBatchInputOpen.value || e.isComposing || isComposing.value) {
      return;
    }

    const targetElement = e.target as HTMLElement;
    const isFuzzyMatchInput = !!targetElement?.closest?.('.fuzzy-match-mode');
    if (isFuzzyMatchInput && !((e.ctrlKey || e.metaKey) && e.keyCode === 13) && e.keyCode !== 27) {
      return;
    }

    // key arrow-up
    if (e.keyCode === 38) {
      stopEventPreventDefault(e);
      handleArrowUpKeyEvent();
      return;
    }

    // key arrow-down
    if (e.keyCode === 40) {
      stopEventPreventDefault(e);
      handleArrowDownKeyEvent();
      return;
    }

    // ctrl + enter  e.ctrlKey || e.metaKey兼容Mac的Command键‌
    if ((e.ctrlKey || e.metaKey) && e.keyCode === 13) {
      stopEventPreventDefault(e);
      handelSaveBtnClick();
      return;
    }

    // key enter
    if (e.keyCode === 13 || e.code === 'NumpadEnter') {
      stopEventPreventDefault(e);
      resolveConditonValueInputEnter();
      return;
    }

    // key esc
    if (e.keyCode === 27) {
      handleEscKeyEvent(e);
      return;
    }
  };

  const handleUiValueOptionClick = (option: { operator: string; }) => {
    if (condition.value.operator !== option.operator) {
      condition.value.operator = option.operator;
    }
    if (['contains match phrase', 'not contains match phrase'].includes(option.operator)) {
      condition.value.isInclude = false;
    }
    if (['=~', '!=~'].includes(option.operator)) {
      condition.value.isInclude = true;
    }
    operatorInstance.hide();
    afterOperatorValueEnter();
  };

  let isMountedEventAdded = false;

  const beforeShowndFn = () => {
    if (!isMountedEventAdded) {
      isMountedEventAdded = true;
      document.addEventListener('keydown', handleKeydownClick, { capture: true });
      // 用 capture 以避免上层 stopPropagation 导致无法收到点击
      document.addEventListener('click', handleDocumentClick, { capture: true });

      // 先恢复字段和条件，这样 activeIndex 会被正确设置
      restoreFieldAndCondition();

      // 如果恢复后没有设置索引（比如 props.value 是字符串或没有 field），才设置默认索引
      if (
        activeIndex.value === null ||
        (typeof props.value === 'object' && props.value !== null && !(props.value as any).field)
      ) {
        setDefaultActiveIndex();
      }

      scrollActiveItemIntoView();

      nextTick(() => {
        // 如果是外层检索输入，这里不能自动focus到搜索
        if (!props.isInputFocus) {
          refFilterInput.value?.focus();
        }
      });
    }

    return true;
  };

  const beforeHideFn = () => {
    isConditionValueInputFocus.value = false;
    if (refValueTagInput.value) {
      refValueTagInput.value.value = '';
    }
    conditionValueInputVal.value = '';
    conditionValueInstance?.hide();
    conditionBlurTimer && clearTimeout(conditionBlurTimer);
    conditionBlurTimer = null;
  };

  const afterHideFn = () => {
    document.removeEventListener('keydown', handleKeydownClick, { capture: true });
    document.removeEventListener('click', handleDocumentClick, { capture: true });
    isMountedEventAdded = false;
    resetParams();
  };

  const handleValueInputEnter = (e: { target: any; isComposing?: any; }) => {
    // 如果正在输入法组合过程中，不处理Enter事件
    if (e.isComposing || isComposing.value) {
      return;
    }

    stopEventPreventDefault(e);
    conditionValueInputVal.value = '';

    if (e.target.value) {
      const value = e.target.value;
      e.target.value = '';
      appendConditionValue(value);
    }

    handleInputValueChange(e);
  };

  const handleConditionValueInputBlur = (e: FocusEvent) => {
    conditionBlurTimer && clearTimeout(conditionBlurTimer);

    // 保存输入框的值，因为后续可能会被清空
    const inputValue = (e.target as HTMLInputElement)?.value?.trim();

    conditionBlurTimer = setTimeout(() => {
      // 如果输入框有内容，且内容有效，则自动添加为标签
      if (inputValue && inputValue.length > 0) {
        // 验证输入内容是否有效
        if (tagValidateFun(inputValue)) {
          // 检查是否已存在，如果不存在则添加
          if (!condition.value.value.includes(inputValue)) {
            appendConditionValue(inputValue);
          }
        }
      }

      isConditionValueInputFocus.value = false;
      conditionValueInputVal.value = '';
      if (e.target) {
        (e.target as HTMLInputElement).value = '';
      }
      conditionValueInstance.hide();
    }, 180);
  };

  let needDeleteItem = false;
  const handleDeleteInputValue = (e: { target: { value: any; }; }) => {
    stopEventPreventDefault(e);

    if (e.target.value) {
      needDeleteItem = false;
    }

    if (!e.target.value) {
      if (needDeleteItem) {
        if (condition.value.value.length >= 1) {
          condition.value.value.splice(-1, 1);
        }
      }

      needDeleteItem = true;
    }
  };

  const handleOptionListMouseEnter = (e: MouseEvent, item: QueryField) => {
    const { offsetWidth, scrollWidth } = (e.target as HTMLElement).lastElementChild as HTMLElement;
    if (offsetWidth < scrollWidth) {
      fieldOptionListInstance.setContent(`${item.query_alias || item.field_name}(${item.field_name})`);
      fieldOptionListInstance.show(e.target);
    }
  };
  const handleOptionListMouseLeave = () => {
    fieldOptionListInstance.uninstallInstance();
  };

  const handleCustomTagItemClick = () => {
    conditionBlurTimer && clearTimeout(conditionBlurTimer);
    handleValueInputEnter({ target: refValueTagInput.value });
  };

  const isClickInConditionValueArea = (target: EventTarget | null) => {
    const el = target as HTMLElement | null;
    if (!el) {
      return false;
    }

    // 输入区（tag 容器）
    if (refConditionInput?.value?.contains(el)) {
      return true;
    }

    // 下拉内容（tippy popper 内真实渲染区域）
    const popper = conditionValueInstance?.getTippyInstance?.()?.popper as HTMLElement | undefined;
    if (popper?.contains(el)) {
      return true;
    }

    return false;
  };

  const hideConditionValueIfNeeded = () => {
    if (conditionValueInstance?.isShown()) {
      conditionValueInstance.hide(100);
    }
  };

  const handlePanelClick = (e: MouseEvent) => {
    // Field selection owns the loading/result popup. Do not queue a close after
    // handleFieldItemClick has opened it; only blank panel clicks should close it.
    if (refSearchResultList.value?.contains(e.target as Node | null) || isClickInConditionValueArea(e.target)) {
      return;
    }
    hideConditionValueIfNeeded();
  };

  const handleDocumentClick = (e: { target: EventTarget|null; }) => {
    // 点击在面板内、条件值输入区/下拉内 -> 不处理
    if (refSearchResultList?.value?.contains(e.target as Node | null) || isClickInConditionValueArea(e.target)) {
      return;
    }

    hideConditionValueIfNeeded();
  };

  onBeforeUnmount(() => {
    afterHideFn();
    fieldOptionListInstance.uninstallInstance();
    operatorInstance.uninstallInstance();
    conditionValueInstance.uninstallInstance();
  });

  defineExpose({
    isBatchInputOpen,
    isFuzzyMatchAvailable,
    beforeShowndFn,
    afterHideFn,
    beforeHideFn,
  });
</script>
<template>
  <div
    :class="['ui-query-options', { 'is-fuzzy-match': isFuzzyMatchAvailable }]"
    @click.stop="handlePanelClick"
  >
    <div class="ui-query-option-content">
      <div class="field-list">
        <div class="ui-search-input">
          <TInput
            ref="refFilterInput"
            v-model:value="searchValue"
            style="width: 100%"
            :placeholder="t('请输入关键字')"
          >
            <template #prefix-icon>
              <span class="bk-icon icon-search left-icon" />
            </template>
          </TInput>
        </div>
        <div
          ref="refSearchResultList"
          class="ui-search-result bklog-v3-popover-tag"
        >
          <div
            v-for="(item, index) in filterFieldList"
            :key="item.field_name"
            :class="['ui-search-result-row', { active: activeIndex === index }]"
            :data-tab-index="index"
            @click="() => handleFieldItemClick(item, index, true)"
            @mouseenter="e => handleOptionListMouseEnter(e, item)"
            @mouseleave="handleOptionListMouseLeave"
          >
            <span
              :style="{
                backgroundColor: item.is_full_text ? undefined : getFieldIconColor(item.field_type),
                color: item.is_full_text ? undefined : getFieldIconTextColor(item.field_type),
              }"
              :class="[item.is_full_text ? 'full-text' : getFieldIcon(item.field_type), 'field-type-icon']"
            />
            <div
              class="display-container rtl-text"
              :dir="textDir"
            >
              <bdi>
                <span class="field-alias">
                  {{ item.first_name }}
                </span>
                <span
                  v-if="!item.is_full_text && item.first_name !== item.last_name"
                  class="field-name"
                >
                  ({{ item.last_name }})
                </span>
              </bdi>
            </div>
          </div>
          <template v-if="isFieldListEmpty || isSearchEmpty">
            <log-illustrated-exception
              style="justify-content: center; height: 260px"
              :type="exceptionType"
              scene="part"
            />
          </template>
        </div>
      </div>
      <div :class="['value-list', { 'is-full-text': showFulltextMsg }]">
        <template v-if="isSearchEmpty">
          <log-illustrated-exception
            style="justify-content: center; height: 260px"
            scene="part"
            type="500"
          >
            搜索为空，无需条件设置
          </log-illustrated-exception>
        </template>
        <template v-else-if="showFulltextMsg">
          <template v-if="activeIndex === 0 || activeIndex === null">
            <div class="full-text-title">
              {{ t('全文检索') }}
            </div>
            <div class="full-text-sub-title">
              <img :src="svgImg.imgEnterKey" /><span>{{ getOsCommandLabel() }}+ Enter</span>
            </div>
            <div class="full-text-content">
              {{ t('输入文本后按') }} [{{ getOsCommandLabel() }}+ Enter] {{ t('键进行检索') }}
            </div>
            <div class="full-text-sub-title">
              <img :src="svgImg.imgUpDownKey" /><span>{{ t('上下键') }}</span>
            </div>
            <div class="full-text-content">
              {{ t('可通过上下键快速切换选择字段值') }}
            </div>
          </template>
          <template v-if="activeIndex === filterFieldList.length - 1 && !isNotIpSelectShow">
            <div class="full-text-title">
              {{ t('IP目标') }}
            </div>
            <div class="full-text-content">
              {{ t('平台获取蓝鲸 CMDB 主机信息，您可通过 IP 选择器选择主机，快速过滤日志') }}
            </div>
            <div class="full-text-sub-title">
              <img :src="svgImg.imgEnterKey" /><span>{{ t('Enter 键') }}</span>
            </div>
            <div class="full-text-content">
              {{ t('【Enter】唤起IP选择器，点击取消关闭窗口') }}
            </div>
          </template>
        </template>
        <template v-else>
          <div
            v-if="activeFieldItem.field_name !== '*'"
            class="ui-value-row"
          >
            <div class="ui-value-label">
              {{ t('条件') }}
            </div>
            <div class="ui-value-component">
              <div
                ref="refUiValueOperator"
                class="ui-value-operator"
                @click.stop="handleOperatorBtnClick"
              >
                <span class="operator-content">
                  {{ getOperatorLable(activeOperator.label) }}
                </span>
                <Icon :name="isArrowDown ? 'chevron-down' : 'chevron-up'" />
              </div>
              <div style="display: none">
                <div
                  ref="refUiValueOperatorList"
                  class="ui-value-select"
                >
                  <div
                    v-if="!activeFieldItem.field_operator.length"
                    class="empty-section"
                  >
                    <log-illustrated-exception
                      style="height: 94px"
                      :type="conditionValueEmptyType"
                      scene="part"
                    />
                  </div>
                  <template v-else>
                    <div
                      v-for="option in activeFieldItem.field_operator"
                      :key="option.operator"
                      :class="['ui-value-option', { active: condition.operator === option.operator }]"
                      @click="() => handleUiValueOptionClick(option)"
                    >
                      {{ getOperatorLable(option.label) }}
                    </div>
                  </template>
                </div>
              </div>
            </div>
          </div>
          <div
            v-if="isShowConditonValueSetting"
            class="ui-value-row"
          >
            <div
              v-if="!isFuzzyMatchAvailable"
              class="ui-value-label"
            >
              <span class="ui-value-label-title">
                {{ t('检索内容') }}
                <BatchInput
                  v-if="activeFieldItem.field_name !== '*'"
                  @value-change="handleBatchInputChange"
                  @show-change="handleBatchShowChange"
                />
              </span>
              <t-button
                :variant="true ? 'text' : 'base'"
                :disabled="condition.value.length === 0"
                class="ui-value-clear-btn"
                @click="handleClearBtnClick"
              >
                {{ t('清空') }}
              </t-button>
            </div>
            <template v-if="isFuzzyMatchAvailable">
              <FuzzyMatchMode
                v-model:value="fuzzyMatchValue"
                :operator="fuzzyMatchOperator"
                :relation="condition.relation"
                :type="fuzzyMatchEngine"
                @batch-show-change="handleBatchShowChange"
                @relation-change="handleFuzzyRelationChange"
                @wildcard-change="handleFuzzyWildcardChange"
              />
            </template>
            <template v-else-if="activeFieldItem.field_name === '*'">
              <t-textarea
                ref="refFullTexarea"
                v-model="condition.value[0]"
                class="ui-value-search-textarea"
                :autosize="{ minRows: 12, maxRows: 12 }"
                maxlength="100"
              />
            </template>
            <div
              v-else
              :class="['condition-value-container', { 'is-focus': isConditionValueInputFocus }]"
            >
              <ul
                ref="refConditionInput"
                :style="{ maxHeight: isConditionValueInputFocus ? '300px' : '90px' }"
                class="condition-value-input"
                @click.stop="e => handleConditionValueClick(e, true)"
              >
                <li
                  v-for="(item, index) in condition.value"
                  :key="`-${index}`"
                  class="tag-item"
                  :class="!tagValidateFun(item) ? 'tag-validate-error' : ''"
                >
                  <template v-if="currentEditTagIndex === index">
                    <textarea
                      v-model="condition.value[index]"
                      class="tag-item-input edit-input"
                      type="text"
                      @focus.stop="handleConditionValueInputFocus"
                      @blur.stop="handleTagInputBlur"
                      @input="handleInputValueChange"
                      @keyup.enter="handleTagInputEnter"
                      @compositionstart="handleCompositionStart"
                      @compositionend="handleCompositionEnd"
                    />
                  </template>
                  <template v-else>
                    <span
                      class="tag-item-text"
                      @click.stop="handleConditonValueTagItemClick"
                      @dblclick.stop="e => handleEditTagDBClick(e, item, index)"
                      >{{ formatDateTimeField(item, activeFieldItem.field_type) }}</span
                    >
                    <span
                      class="tag-item-del bk-icon icon-close"
                      @click.stop="e => handleDeleteTagItem(index)"
                    />
                  </template>
                </li>
                <li class="tag-item no-selected-tag-item">
                  <input
                    ref="refValueTagInput"
                    class="tag-option-focus-input"
                    type="text"
                    @input="handleInputValueChange"
                    @keyup.delete="handleDeleteInputValue"
                    @keyup.enter="handleValueInputEnter"
                    @blur.stop="handleConditionValueInputBlur"
                    @focus.stop="handleConditionValueInputFocus"
                    @compositionstart="handleCompositionStart"
                    @compositionend="handleCompositionEnd"
                  />
                </li>
                <div style="display: none">
                  <ul
                    ref="refValueTagInputOptionList"
                    class="condition-value-options"
                  >
                    <li
                      v-show="conditionValueInputVal.length > 0"
                      :class="{ active: conditionValueInputVal.length > 0, 'is-custom-tag': true }"
                      @click.stop="handleCustomTagItemClick"
                    >
                      {{ t('生成“{n}”标签', { n: conditionValueInputVal }) }}
                    </li>
                    <li
                      v-show="isRequesting || activeItemMatchList.length === 0"
                      :class="{ 'is-loading': isRequesting }"
                    >
                      <DropdownLoadingSkeleton v-if="isRequesting" />
                      <template v-else>{{ t('暂无数据') }}</template>
                    </li>

                    <template v-if="!isRequesting && activeItemMatchList.length > 0">
                      <li
                        v-for="(item, index) in activeItemMatchList"
                        :key="`${item}-${index}`"
                        :class="{
                          active: (condition.value ?? []).includes(item),
                          'is-system-tag': true,
                          'is-hover': index === conditionValueActiveIndex && isConditionValueInputFocus,
                        }"
                        :title="formatDateTimeField(item, activeFieldItem.field_type)"
                        @click.stop="() => handleTagItemClick(item, index)"
                      >
                        <div>{{ formatDateTimeField(item, activeFieldItem.field_type) }}</div>
                      </li>
                    </template>
                  </ul>
                </div>
              </ul>
            </div>
          </div>
          <div
            v-if="isExitErrorTag"
            class="tag-error-text"
          >
            {{ t('仅支持输入数值类型') }}
          </div>
          <div
            v-show="!isFuzzyMatchAvailable && condition.value.length > 1 && activeFieldItem.field_type === 'text'"
            class="ui-value-row"
          >
            <div class="ui-value-label">
              {{ t('组间关系') }}
            </div>
            <div>
              <t-radio-group v-model="condition.relation">
                <t-radio
                  style="margin-right: 12px"
                  value="AND"
                >
                  AND
                </t-radio>
                <t-radio value="OR"> OR </t-radio>
              </t-radio-group>
            </div>
          </div>
        </template>
      </div>
    </div>
    <div class="ui-query-option-footer">
      <div class="ui-shortcut-key">
        <div class="ui-shortcut-item">
          <span class="bklog-icon bklog-arrow-down-filled label up" />
          <span class="bklog-icon bklog-arrow-down-filled label" />
          <span class="value">{{ t('移动光标') }}</span>
        </div>
        <div class="ui-shortcut-item">
          <span class="label">Enter</span>
          <span class="value">{{ t('选中') }}</span>
        </div>
        <div class="ui-shortcut-item">
          <span class="label">Esc</span>
          <span class="value">{{ t('收起查询') }}</span>
        </div>
        <div class="ui-shortcut-item">
          <span class="label">{{ getOsCommandLabel() }} +Enter</span>
          <span class="value">{{ t('提交查询') }}</span>
        </div>
      </div>
      <div class="ui-btn-opts">
        <t-button
          style="padding: 0 4px; margin-right: 8px"
          class="save-btn"
          :disabled="!isSaveBtnActive"
          theme="primary"
          @mousedown.prevent
          @click.stop="handelSaveBtnClick"
        >
          {{ t('确定') }} {{ getOsCommandLabel() }} + Enter
        </t-button>
        <t-button theme="default"
          class="cancel-btn"
          @click="handleCancelBtnClick"
        >
          {{ t('取消') }}
        </t-button>
      </div>
    </div>
  </div>
</template>
<style scoped lang="scss">
  @use './ui-input-option.scss' as *;
</style>
