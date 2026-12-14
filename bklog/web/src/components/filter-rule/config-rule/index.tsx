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

import { defineComponent, ref, computed, watch, onMounted, onUnmounted } from 'vue';

import { getRegExp } from '@/common/util';
import useFieldEgges from '@/hooks/use-field-egges';
import useLocale from '@/hooks/use-locale';
import useStore from '@/hooks/use-store';
import { storeRuntimeCacheService } from '@/store/services/runtime-cache.service';
import { BK_LOG_STORAGE } from '@/store/store.type';

import ControlOperate from './control-operate';
import {
  clusteringFilterLabels,
  clusteringFilterValues,
  defaultMatchMissing,
  hasValidFilterValue,
  isNoValueFilter,
  isNumberFilter,
  isWildcardFilter,
  supportsMissingValueFilter,
  valuesAfterFilterOperatorChange,
} from '../operators';
import RuleTrigger from './rule-trigger';

import './index.scss';

export default defineComponent({
  name: 'ConfigRule',
  components: {
    RuleTrigger,
    ControlOperate,
  },
  props: {
    data: {
      type: Object,
      default: () => {},
    },
    isCreate: {
      type: Boolean,
      default: true,
    },
  },
  setup(props, { emit, expose }) {
    const { t } = useLocale();
    const store = useStore();
    const { isRequesting, isValidateItem, requestFieldEgges, setIsRequesting, isValidateEgges } = useFieldEgges();

    const fieldListMainRef = ref(null);
    const popoverRef = ref(null);
    const formRef = ref(null);
    const controlOperateRef = ref(null);
    const contentInputWrapperRef = ref(null);
    const formData = ref({
      op: '',
      values: [] as string[],
      match_missing: undefined as boolean | undefined,
    });
    const localFormData = ref({
      field_alias: '',
      field_name: '',
      op: '',
      values: [] as string[],
    });

    const searchValue = ref('');
    const activeIndex = ref(0);
    const hoverIndex = ref(0);
    const isMatchListShown = ref(true);
    const fieldValueCache = ref<Record<string, string[]>>({});

    const fieldTypeMap = computed(() => store.state.globals.fieldTypeMap);
    const fieldList = computed(() => store.getters.filteredFieldList ?? []);
    const isFieldListEmpty = computed(() => !store.state.indexFieldInfo.is_loading && !fieldList.value.length);
    const isSearchEmpty = computed(() => !(isFieldListEmpty.value || filterFieldList.value.length));
    const exceptionType = computed(() => (isFieldListEmpty.value ? 'empty' : 'search-empty'));
    const textDir = computed(() => {
      const textEllipsisDir = store.state.storage[BK_LOG_STORAGE.TEXT_ELLIPSIS_DIR];
      return textEllipsisDir === 'start' ? 'rtl' : 'ltr';
    });
    const filterFieldList = computed(() => {
      const regExp = getRegExp(searchValue.value.trim());
      const filterFn = field =>
        !/^__dist/.test(field.field_name) &&
        field.field_type !== '__virtual__' &&
        !['dtEventTimeStamp', 'time', 'iterationIndex', 'gseIndex'].includes(field.field_name) &&
        (regExp.test(field.field_alias) || regExp.test(field.field_name) || regExp.test(field.query_alias));
      return fieldList.value.filter(filterFn);
    });
    const currentFieldInfo = computed(() => filterFieldList.value[activeIndex.value]);
    const isConfirmEnable = computed(
      () =>
        !!currentFieldInfo.value &&
        !!formData.value.op &&
        hasValidFilterValue(formData.value.op, formData.value.values),
    );
    const matchMissing = computed(
      () => formData.value.match_missing ?? defaultMatchMissing(formData.value.op, currentFieldInfo.value?.field_name),
    );
    const fieldAggsItems = computed(() => {
      void store.state.fieldAggsItemsVersion;
      return storeRuntimeCacheService.getFieldAggsItems(store.state.indexId || 'default');
    });

    const activeItemMatchList = computed(() => {
      return (fieldAggsItems.value[currentFieldInfo.value?.field_name] ?? []).filter(
        item => !(formData.value.values ?? []).includes(item),
      );
    });

    const conditionList = Object.entries(clusteringFilterLabels).map(([id, label]) => ({ id, name: t(label) }));

    const formRules = {
      op: [
        {
          validator: (value: string) => !!value,
          message: t('必填项'),
          trigger: 'blur',
        },
      ],
      values: [
        {
          validator: (values: string[]) => hasValidFilterValue(formData.value.op, values),
          message: t('请输入有效的过滤值'),
          trigger: 'blur',
        },
      ],
    };

    const cacheCurrentFieldValues = () => {
      const fieldName = currentFieldInfo.value?.field_name;
      if (!fieldName) {
        return;
      }

      fieldValueCache.value[fieldName] = [...(formData.value.values ?? [])];
    };

    const restoreFieldValues = (fieldName?: string) => {
      const values = [...(fieldValueCache.value[fieldName] ?? [])];
      formData.value.values = valuesAfterFilterOperatorChange(formData.value.op, formData.value.op, values);
    };

    const initData = () => {
      if (!props.data?.op) {
        return;
      }
      const fieldName = props.data.fields_name || props.data.field_name;
      activeIndex.value = filterFieldList.value.findIndex(item => item.field_name === fieldName);
      hoverIndex.value = Math.max(activeIndex.value, 0);
      const values = clusteringFilterValues(props.data.op, props.data.value);
      formData.value = {
        op: props.data.op,
        values,
        match_missing: props.data.match_missing,
      };
      localFormData.value = {
        op: props.data.op,
        values,
        field_name: fieldName,
        field_alias: currentFieldInfo.value?.field_alias || '',
      };
      fieldValueCache.value[fieldName] = [...values];
    };

    watch(
      () => [props.data, fieldList.value],
      () => {
        initData();
      },
      { immediate: true },
    );

    const getFieldIcon = (type: string) => {
      return fieldTypeMap.value[type]?.icon ?? 'bklog-icon bklog-unkown';
    };

    const getFieldIconColor = (type: string) => {
      return fieldTypeMap.value[type]?.color ?? '#EAEBF0';
    };

    const getFieldIconTextColor = (type: string) => {
      return fieldTypeMap.value[type]?.textColor ?? '#000';
    };

    const checkAndRequestEgges = () => {
      if (
        currentFieldInfo.value &&
        !isNoValueFilter(formData.value.op) &&
        !isNumberFilter(formData.value.op) &&
        !isWildcardFilter(formData.value.op) &&
        isValidateEgges(currentFieldInfo.value)
      ) {
        isMatchListShown.value = true;
        setIsRequesting(true);
        requestFieldEgges(currentFieldInfo.value);
      }
    };

    const handleFieldItemClick = (index: number) => {
      if (activeIndex.value !== index) {
        cacheCurrentFieldValues();
        activeIndex.value = index;
        hoverIndex.value = index;
        restoreFieldValues(currentFieldInfo.value?.field_name);
        formData.value.match_missing = undefined;
      }

      checkAndRequestEgges();
    };

    const handelClickConfirm = () => {
      if (!isConfirmEnable.value) {
        return;
      }
      formRef.value
        .validate()
        .then(() => {
          localFormData.value = {
            op: formData.value.op,
            values: formData.value.values,
            field_name: currentFieldInfo.value.field_name,
            field_alias: currentFieldInfo.value.field_alias,
          };

          const result = {
            field_name: currentFieldInfo.value.field_name,
            fields_name: currentFieldInfo.value.field_name,
            op: formData.value.op,
            value: clusteringFilterValues(formData.value.op, formData.value.values),
            match_missing: supportsMissingValueFilter(formData.value.op) ? formData.value.match_missing : undefined,
          };
          emit('confirm', result);
          handleClickCancel();
        })
        .catch(e => {
          console.error('error = ', e);
        });
    };

    const handleChooseMatchItem = (e: any, item: string) => {
      e.stopPropagation();
      isMatchListShown.value = true;
      formData.value.values.push(item);
      cacheCurrentFieldValues();
    };

    const handleShowMatchList = () => {
      isMatchListShown.value = true;
    };

    const handleClickKeyUp = () => {
      if (hoverIndex.value > 0) {
        hoverIndex.value -= 1;
      }
    };

    const handleClickKeyDown = () => {
      if (hoverIndex.value < filterFieldList.value.length - 1) {
        hoverIndex.value += 1;
      }
    };

    const handelClickEnter = () => {
      if (activeIndex.value !== hoverIndex.value) {
        cacheCurrentFieldValues();
        activeIndex.value = hoverIndex.value;
        restoreFieldValues(currentFieldInfo.value?.field_name);
        formData.value.match_missing = undefined;
        checkAndRequestEgges();
      }
    };

    const handleClickTrigger = () => {
      emit('click-trigger');
      popoverRef.value.showHandler();
    };

    const handleClickCancel = () => {
      popoverRef.value.hideHandler();
    };

    const handleClickDelete = () => {
      emit('delete');
    };

    const handlePopoverShow = () => {
      formRef.value?.clearError();
      controlOperateRef.value.bindKeyEvent();
      isMatchListShown.value = true;
      searchValue.value = '';
      initData();
      setTimeout(() => {
        const selectItemDom = fieldListMainRef.value.querySelector('.is-active');
        if (selectItemDom) {
          selectItemDom.scrollIntoView();
        }
      });
    };

    const handlePopoverHide = () => {
      controlOperateRef.value.unbindKeyEvent();
    };

    const handleDocumentClick = (e: MouseEvent) => {
      if (!isMatchListShown.value || !contentInputWrapperRef.value) {
        return;
      }

      if (contentInputWrapperRef.value.contains(e.target as HTMLElement)) {
        return;
      }

      isMatchListShown.value = false;
    };

    onMounted(() => {
      handleFieldItemClick(activeIndex.value);
      document.addEventListener('click', handleDocumentClick, true);
    });

    onUnmounted(() => {
      document.removeEventListener('click', handleDocumentClick, true);
    });

    expose({
      hide: handleClickCancel,
    });

    return () => (
      <bk-popover
        ref={popoverRef}
        width={720}
        ext-cls='config-rule-popover'
        tippy-options={{
          theme: 'light',
          trigger: 'click',
          hideOnClick: false,
        }}
        placement='bottom'
        on-hide={handlePopoverHide}
        on-show={handlePopoverShow}
      >
        <RuleTrigger
          operatorName={conditionList.find(({ id }) => id === localFormData.value.op)?.name ?? localFormData.value.op}
          data={localFormData.value}
          isCreate={props.isCreate}
          on-click={handleClickTrigger}
          on-delete={handleClickDelete}
        />
        <div slot='content'>
          <div class='config-rule-content'>
            <div class='filter-main'>
              <div class='field-list'>
                <div class='search-input'>
                  <bk-input
                    style='width: 100%'
                    behavior='simplicity'
                    left-icon='bk-icon icon-search'
                    placeholder={t('请输入关键字')}
                    value={searchValue.value}
                    clearable
                    on-change={value => {
                      const fieldName = currentFieldInfo.value?.field_name;
                      searchValue.value = value;
                      activeIndex.value = filterFieldList.value.findIndex(field => field.field_name === fieldName);
                      hoverIndex.value = Math.max(activeIndex.value, 0);
                    }}
                  />
                </div>
                <div
                  ref={fieldListMainRef}
                  class='field-list-main'
                >
                  {filterFieldList.value.map((item, index) => (
                    <div
                      key={item.field_name}
                      class={[
                        'config-rule-field-row',
                        {
                          'is-active': activeIndex.value === index,
                          'is-locate': hoverIndex.value === index,
                        },
                      ]}
                      data-tab-index={index}
                      on-click={() => handleFieldItemClick(index)}
                      on-mouseenter={() => {
                        hoverIndex.value = activeIndex.value;
                      }}
                    >
                      <span
                        style={{
                          backgroundColor: getFieldIconColor(item.field_type),
                          color: getFieldIconTextColor(item.field_type),
                        }}
                        class={[getFieldIcon(item.field_type), 'field-type-icon']}
                      />
                      <div
                        class='display-container rtl-text'
                        dir={textDir.value}
                      >
                        {item.field_alias !== '' ? (
                          <bdi>
                            <span class='field-alias'>{item.field_alias}</span>
                            <span class='field-name'>({item.field_name})</span>
                          </bdi>
                        ) : (
                          <bdi>
                            <span class='field-alias'>{item.field_name}</span>
                          </bdi>
                        )}
                      </div>
                    </div>
                  ))}
                  {(isFieldListEmpty.value || isSearchEmpty.value) && (
                    <bk-exception
                      style='justify-content: center; height: 260px'
                      scene='part'
                      type={exceptionType.value}
                    />
                  )}
                </div>
              </div>
              <div class='value-list'>
                <bk-form
                  ref={formRef}
                  form-type='vertical'
                  {...{
                    props: {
                      model: formData.value,
                      rules: formRules,
                    },
                  }}
                >
                  <bk-form-item
                    label={t('条件')}
                    property='op'
                    required
                  >
                    <div class='setting-item'>
                      <bk-select
                        style='width: 314px'
                        clearable={false}
                        value={formData.value.op}
                        on-change={value => {
                          formData.value.values = valuesAfterFilterOperatorChange(
                            formData.value.op,
                            value,
                            formData.value.values,
                          );
                          if (!supportsMissingValueFilter(value)) {
                            formData.value.match_missing = undefined;
                          }
                          formData.value.op = value;
                          formRef.value?.clearError();
                        }}
                      >
                        {conditionList.map(option => (
                          <bk-option
                            id={option.id}
                            key={option.id}
                            name={option.name}
                          />
                        ))}
                      </bk-select>
                    </div>
                  </bk-form-item>
                  {!isNoValueFilter(formData.value.op) && (
                    <bk-form-item
                      label={t('检索值')}
                      property='values'
                      required
                    >
                      <div
                        ref={contentInputWrapperRef}
                        class='content-input-wraper'
                      >
                        {isNumberFilter(formData.value.op) ? (
                          <bk-input
                            placeholder={t('请输入一个数值')}
                            value={formData.value.values[0] ?? ''}
                            on-change={value => {
                              formData.value.values = [value];
                            }}
                          />
                        ) : (
                          <bk-tag-input
                            clearable={false}
                            content-width={232}
                            placeholder={t(
                              isWildcardFilter(formData.value.op) ? '支持通配符 * 和 ?，使用反斜杠转义' : '请输入',
                            )}
                            separator='\n'
                            trigger='focus'
                            value={formData.value.values}
                            allow-auto-match
                            allow-create
                            free-paste
                            on-change={value => {
                              formData.value.values = value;
                              cacheCurrentFieldValues();
                            }}
                            on-focus={handleShowMatchList}
                          />
                        )}
                        {!isNumberFilter(formData.value.op) &&
                          !isWildcardFilter(formData.value.op) &&
                          isValidateItem.value && (
                            <div
                              class='match-list-main'
                              style={{ display: isMatchListShown.value ? 'block' : 'none' }}
                              v-bkloading={{
                                isLoading: isRequesting.value,
                                size: 'small',
                              }}
                            >
                              {activeItemMatchList.value.length > 0 ? (
                                activeItemMatchList.value.map(item => (
                                  <div
                                    key={item}
                                    class='match-item'
                                    v-bk-overflow-tips
                                    on-click={e => handleChooseMatchItem(e, item)}
                                  >
                                    {item}
                                  </div>
                                ))
                              ) : (
                                <span style='padding-left:8px'>{t('暂无数据')}</span>
                              )}
                            </div>
                          )}
                      </div>
                    </bk-form-item>
                  )}
                  {supportsMissingValueFilter(formData.value.op) && (
                    <bk-checkbox
                      value={matchMissing.value}
                      on-change={value => {
                        formData.value.match_missing = value;
                      }}
                    >
                      {t('字段不存在时也匹配')}
                    </bk-checkbox>
                  )}
                </bk-form>
              </div>
            </div>
            <control-operate
              ref={controlOperateRef}
              confrim-enable={isConfirmEnable.value}
              on-cancel={handleClickCancel}
              on-confirm={handelClickConfirm}
              on-ctrlenter={handelClickConfirm}
              on-down={handleClickKeyDown}
              on-enter={handelClickEnter}
              on-esc={handleClickCancel}
              on-up={handleClickKeyUp}
            />
          </div>
        </div>
      </bk-popover>
    );
  },
});
