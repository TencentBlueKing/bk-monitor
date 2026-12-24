<script setup>

import { useApplicationStore } from '@/app/state/domains/application-store';
import { computed, reactive, ref, watch, onMounted, onUpdated } from 'vue';
  import { Popup as TPopup } from 'tdesign-vue-next';
import { set } from "@/shared/lib/reactivity";

  import { getOperatorKey } from '@/shared/lib/util';
  import useFieldNameHook from '@/shared/composables/use-field-name';
  import useLocale from '@/shared/composables/use-locale';

  import { storeRuntimeCacheService } from '@/app/state/services/runtime-cache.service.js';

  import IPSelector from '../components/ip-selector';
  import { operatorMapping, translateKeys } from '../utils/const-values';
  import {
    FulltextOperator,
    FulltextOperatorKey,
    getInputQueryDefaultItem,
    getInputQueryIpSelectItem,
  } from '../utils/const.common.ts';
  import useFocusInput from '../utils/use-focus-input';
  import { hostHasRenderableContent } from '../utils/host-has-content';
  import { getAiSpanPaddingLeft, getCustomPlaceholderStyle } from '../utils/get-ai-span-padding';
  import UiInputOptions from './ui-input-option.vue';
  import RetrieveHelper from '@/features/retrieval/retrieve-helper';
  import jsCookie from 'js-cookie';

  const props = defineProps({
    value: {
      type: Array,
      required: true,
      default: () => [],
    },
    popupAppendToBody: {
      type: Boolean,
      default: true,
    },
  });

  const emit = defineEmits(['update:value', 'change', 'height-change', 'popup-change', 'text-to-query', "heightChange", "popupChange", "textToQuery"]);
  const store = useApplicationStore();
  const { t } = useLocale();
  const inputValueLength = ref(0);

  const language = jsCookie.get('blueking_language') || 'zh-cn';

  const isAiAssistantActive = computed(() => store.features.isAiAssistantActive);

  const paddingLeft = computed(() => {
    if (!isAiAssistantActive.value) {
      return '0px';
    }
    return getAiSpanPaddingLeft(language, inputValueLength.value);
  });

  const refCustomPlaceholder = ref(null);
  const isCustomPlaceholderEmpty = ref(true);

  const syncCustomPlaceholderEmpty = () => {
    isCustomPlaceholderEmpty.value = !hostHasRenderableContent(refCustomPlaceholder.value);
  };

  onMounted(syncCustomPlaceholderEmpty);
  onUpdated(syncCustomPlaceholderEmpty);

  const customPlaceholderStyle = computed(() =>
    getCustomPlaceholderStyle(isCustomPlaceholderEmpty.value, paddingLeft.value),
  );

  // 动态设置placeHolder
  const inputPlaceholder = computed(() => {
    if (inputValueLength.value === 0) {
      if (window.__IS_MONITOR_APM__ || window.__IS_MONITOR_TRACE__) {
        return `${t('快捷键')} /，${t('请输入')}...`;
      }
      const aiHint = isAiAssistantActive.value ? `（${t('Tab 可切换为 AI 模式')}）` : '';
      return ` / ${t('唤起')}，${t('输入检索内容')}${aiHint}`;
    }

    return '';
  });

  const bkBizId = computed(() => store.bkBizId);

  /**
   * 格式化搜索标签渲染格式
   * @param {*} item
   */
  const formatModelValueItem = item => {
    if (typeof item?.value === 'string') {
      item.value = item.value.split(',');
    }

    item.showAll = item?.value?.length < 3;
    if (!item?.relation) item.relation = 'OR';
    return { disabled: item.disabled ?? false, ...(item ?? {}) };
  };

  const handleHeightChange = height => {
    emit('height-change', height);
  };

  const operatorDictionary = computed(() => {
    void store.operatorDictionaryVersion;
    const defVal = {
      [getOperatorKey(FulltextOperatorKey)]: {
        label: t('包含'),
        operator: FulltextOperator,
      },
    };
    return {
      ...defVal,
      ...storeRuntimeCacheService.getOperatorDictionary(store.indexId || 'default'),
    };
  });

  /**
   * 获取操作符展示文本
   * @param {*} item
   */
  const getOperatorLabel = item => {
    if (item.field === '_ip-select_') {
      return '';
    }

    const key = item.field === '*' ? getOperatorKey(`*${item.operator}`) : getOperatorKey(item.operator);
    if (translateKeys.includes(operatorMapping[item.operator])) {
      const operator = operatorMapping[item.operator] ?? item.operator;
      if (/[\u4e00-\u9fff]/.test(operator)) {
        return t(operator);
      }

      return operator;
    }

    return operatorMapping[item.operator] ?? operatorDictionary.value[key]?.label ?? item.operator;
  };

  const refPopInstance = ref(null);
  const refUlRoot = ref(null);
  const refSearchInput = ref(null);
  const refHiddenFocus = ref(null);
  const queryItem = ref('');
  const activeIndex = ref(null);

  const showIpSelector = ref(false);

  const getSearchInputValue = () => {
    return refSearchInput.value?.value ?? '';
  };

  const setSearchInputValue = val => {
    refSearchInput.value.value = val ?? '';
    inputValueLength.value = refSearchInput.value?.value?.length ?? 0;
  };

  const handleWrapperClickCapture = (e, { getTippyInstance }) => {
    const instance = getTippyInstance();
    const reference = instance?.reference;
    const clickTarget = e.target;
    const container = refUlRoot.value;

    const target = refSearchInput.value?.closest('.search-item');

    if (reference) {
      // 如果当前是input focus激活的弹出提示
      // 判定当前是否为点击 ui 搜索框
      if (reference === target) {
        return clickTarget === container;
      }

      // 判定当前点击是否为某一个条件选项
      return reference.contains(clickTarget);
    }

    return false;
  };

  const { getFieldName } = useFieldNameHook({ store });
  const {
    modelValue,
    isInputTextFocus,
    setIsInputTextFocus,
    setIsDocumentMousedown,
    isInstanceShown,
    delayShowInstance,
    repositionTippyInstance,
    hideTippyInstance,
    hideTippyInstanceImmediate,
    handleInputBlur,
    getTippyUtil,
  } = useFocusInput(props, {
    refContent: refPopInstance,
    refTarget: refHiddenFocus,
    refWrapper: refUlRoot,
    onHeightChange: handleHeightChange,
    formatModelValueItem,
    isShortcutBlocked: () => refPopInstance.value?.isBatchInputOpen,

    onShowFn: () => {
      setIsDocumentMousedown(true);
      refPopInstance.value?.beforeShowndFn?.();

      syncPopupWidth();

      emit('popup-change', { isShow: true });
    },
    onHiddenFn: () => {
      emit('popup-change', { isShow: false });
      refPopInstance.value?.afterHideFn?.();
      return true;
    },
    handleWrapperClick: handleWrapperClickCapture,
    onInputFocus: () => {
      // 清除 blur 定时器，避免 blur 事件延迟执行导致 isInputTextFocus 被错误设置为 false
      if (delayBlurTimer) {
        clearTimeout(delayBlurTimer);
        delayBlurTimer = null;
      }
      inputValueLength.value = 0;
      queryItem.value = '';
      activeIndex.value = null;
    },
    tippyOptions: {
      hideOnClick: true,
      placement: 'top',
      delay: [0, 300],
      appendTo: props.popupAppendToBody || window.__IS_MONITOR_TRACE__ ? document.body : undefined,
      zIndex: undefined,
      popperOptions: props.popupAppendToBody
        ? {
            strategy: 'fixed',
            modifiers: [
              {
                name: 'preventOverflow',
                options: {
                  boundary: document.body,
                  padding: 8,
                },
              },
              {
                name: 'flip',
                options: {
                  boundary: document.body,
                  padding: 8,
                },
              },
            ],
          }
        : undefined,
      onHide: () => {
        refPopInstance.value?.beforeHideFn?.();
      },
    },
    showPopoverOnClick: true,
  });

  const debounceShowInstance = () => {
    const target = refSearchInput.value?.closest('.search-item');
    if (target) {
      delayShowInstance(target);
    }
  };

  const closeTippyInstance = () => {
    setIsDocumentMousedown(false);
    hideTippyInstance();
  };

  const syncPopupWidth = () => {
    const fuzzyFlag = refPopInstance.value?.isFuzzyMatchAvailable;
    const isFuzzyMatch = typeof fuzzyFlag === 'object' && fuzzyFlag !== null ? fuzzyFlag.value : !!fuzzyFlag;
    getTippyUtil()?.setProps?.({ maxWidth: isFuzzyMatch ? 1000 : 800 });
  };

  // IP 选择器打开时强制收起 UI Option，避免与 dialog 叠层
  watch(showIpSelector, visible => {
    if (visible) {
      hideTippyInstanceImmediate();
    }
  });

  watch(
    () => refPopInstance.value?.isFuzzyMatchAvailable?.value,
    () => {
      if (isInstanceShown()) {
        syncPopupWidth();
        repositionTippyInstance();
      }
    },
  );

  /**
   * 执行点击弹出操作项方法
   * @param {*} target 目标元素
   */
  const showTagListItems = target => {
    if (isInstanceShown()) {
      repositionTippyInstance();
      return;
    }

    delayShowInstance(target);
  };

  const getMatchName = field => {
    if (field === '*') return t('全文');
    if (field === '_ip-select_') return t('IP目标');

    return getFieldName(field);
  };

  const emitChange = value => {
    emit('update:value', value);
    emit('change', value);
  };

  const handleAddItem = e => {
    setIsInputTextFocus(false);
    const target = e.target.closest('.search-item');
    queryItem.value = '';
    activeIndex.value = null;
    showTagListItems(target);
  };

  const handleTagItemClick = (e, item, index) => {
    if (item.field === '_ip-select_') {
      // 先收起 UI Option，避免与 IP 选择器弹层叠在一起（V3 tippy 层高于 vendor dialog 默认 2000）
      hideTippyInstanceImmediate();
      showIpSelector.value = true;
      return;
    }
    const { changeFieldName } = useFieldNameHook({ store });
    const itemCopy = structuredClone(item);
    itemCopy.field = changeFieldName(itemCopy.field);
    queryItem.value = {};
    setIsInputTextFocus(false);

    if (!Array.isArray(item.value)) item.value = item.value.split(',');
    if (!item.relation) item.relation = 'OR';
    Object.assign(queryItem.value, itemCopy);
    const target = e.target.closest('.search-item');
    activeIndex.value = index;
    showTagListItems(target);
  };

  const handleDisabledTagItem = item => {
    set(item, 'disabled', !item.disabled);
    set(item, 'hidden_values', []);
    if (item.disabled) {
      set(item, 'hidden_values', [...item.value]);
    }

    emitChange(modelValue.value);
  };

  const handleDeleteTagItem = (index, _item) => {
    modelValue.value.splice(index, 1);
    emitChange(modelValue.value);
  };

  /**
   * 点击查询
   * @param payload
   */
  const handleSaveQueryClick = payload => {
    if (payload === 'ip-select-show') {
      const copyValue = getInputQueryIpSelectItem();
      if (!modelValue.value.some(f => f.field === copyValue.field)) {
        modelValue.value.push({ ...copyValue, disabled: false });
      }

      // 对齐模态交互：先收起 Option 面板；延迟打开 dialog，避免 tippy teardown 与弹层竞态
      // 不 focus 检索框，否则 tippy 会被再次唤起并与 IP 选择器重叠
      hideTippyInstanceImmediate();
      setTimeout(() => {
        showIpSelector.value = true;
      }, 100);
      return;
    }

    const isPayloadValueEmpty = !(payload?.value?.length ?? 0);
    const isFulltextEnterVlaue = isInputTextFocus.value && isPayloadValueEmpty && !payload?.field;

    const inputVal = getSearchInputValue();
    // 如果是全文检索，未输入任何内容就点击回车
    // 此时提交无任何意义，禁止后续逻辑
    if (isFulltextEnterVlaue && !inputVal.length) {
      refSearchInput.value?.focus();
      return;
    }

    const targetValue = formatModelValueItem(isFulltextEnterVlaue ? getInputQueryDefaultItem(inputVal) : payload);

    hideTippyInstanceImmediate();

    if (isInputTextFocus.value) {
      setSearchInputValue('');
    }

    if (activeIndex.value !== null && activeIndex.value >= 0) {
      Object.assign(modelValue.value[activeIndex.value], targetValue);
      emitChange(modelValue.value);
      activeIndex.value = null;

      return;
    }

    modelValue.value.push({ ...targetValue, disabled: false });
    emitChange(modelValue.value);
    refSearchInput.value?.focus();
  };

  // 用于判定当前 key.enter 是全局绑定触发还是 input.key.enter触发
  const isGlobalKeyEnter = ref(false);
  // 标记是否正在输入法组合过程中
  const isComposing = ref(false);

  const handleGlobalSaveQueryClick = payload => {
    isGlobalKeyEnter.value = true;
    handleSaveQueryClick(payload);
    handleInputBlur();
  };

  /**
   * input key enter
   * @param e
   */
  const handleInputValueEnter = e => {
    // 如果正在输入法组合过程中，不处理Enter事件
    if (e.isComposing || isComposing.value) {
      return;
    }

    // 正常处理输入框的回车键
    if (!isGlobalKeyEnter.value) {
      handleSaveQueryClick(undefined);
      repositionTippyInstance();
      handleInputBlur(e);
    }

    isGlobalKeyEnter.value = false;
  };

  // 输入法组合开始
  const handleCompositionStart = () => {
    isComposing.value = true;
  };

  // 输入法组合结束
  const handleCompositionEnd = () => {
    isComposing.value = false;
  };

  const handleCancelClick = () => {
    setSearchInputValue('');
    closeTippyInstance();
  };

  const syncFullTextInputStateAfterBlur = () => {
    setIsInputTextFocus(false);
    inputValueLength.value = 0;
    queryItem.value = '';
  };

  let delayBlurTimer = null;

  const handleFullTextInputBlur = e => {
    // DOM value/width 的清理由 useFocusInput 统一处理，避免组件内重复维护 input 细节。
    handleInputBlur(e);

    delayBlurTimer && clearTimeout(delayBlurTimer);
    delayBlurTimer = setTimeout(() => {
      const input = refSearchInput.value;
      if (!input) return;

      // 若 input 已重新获得焦点，只保留 useFocusInput 已完成的 DOM 清理，不重置 focus 状态。
      if (document.activeElement === input) return;

      syncFullTextInputStateAfterBlur();
      delayBlurTimer = null;
    }, 300);
  };

  const handleInputValueChange = e => {
    const currentLength = e.target.value.length;
    inputValueLength.value = currentLength;
    queryItem.value = e.target.value;

    if (currentLength > 0) {
      debounceShowInstance();
    }
  };

  // 键盘删除键
  const needDeleteItem = ref(false);
  const handleDeleteItem = e => {
    if (e.target.value) {
      needDeleteItem.value = false;
    }

    if (!e.target.value) {
      if (needDeleteItem.value) {
        if (modelValue.value.length >= 1) {
          modelValue.value.splice(-1, 1);
          emitChange(modelValue.value);
          repositionTippyInstance();
        }
      }

      needDeleteItem.value = true;
    }
  };

  const handleIPChange = () => {
    emitChange(modelValue.value);
  };
  const popoverVisible = reactive({});
  const morePopoverVisible = reactive({});
  const hidePopover = (parentIndex, childIndex) => {
    popoverVisible[`${parentIndex}-${childIndex}`] = false;
  };
  const changeOptionShow = (item, child, parentIndex, childIndex) => {
    if (!item.hidden_values) {
      item.hidden_values = [];
    }

    if (item.hidden_values.includes(child)) {
      const index = item.hidden_values.indexOf(child);
      item.hidden_values.splice(index, 1);
      item.disabled = false;
    } else {
      item.hidden_values.push(child);
    }

    emitChange(structuredClone(modelValue.value));
    hidePopover(parentIndex, childIndex);
  };
  const onlyOptionShow = (item, child, parentIndex, childIndex) => {
    item.hidden_values.length = 0;
    item.hidden_values = [];
    item.disabled = false;

    item.value.forEach(v => {
      if (v !== child) {
        item.hidden_values.push(v);
      }
    });

    emitChange(structuredClone(modelValue.value));
    hidePopover(parentIndex, childIndex);
  };

  /**
   * 根据 hidden_values 动态获取当前展示文本
   * @param item
   * @param child
   */
  const getItemActionShowText = (item, child) => {
    if (item.hidden_values?.includes(child)) {
      return t('恢复这个选项');
    }

    return t('隐藏这个选项');
  };

  /**
   * 批量添加分词弹出事件
   * @param isShow
   */
  const handleBatchInputChange = isShow => {
    const instance = getTippyUtil();
    if (instance) {
      instance.setProps({ hideOnClick: !isShow });
    }
  };

  const formatDateTimeField = (value, fieldType) => {
    if (!store.isFormatDate) {
      return value;
    }

    const timezone = store.indexItem.timezone;
    return RetrieveHelper.formatTimeZoneValue(value, fieldType, timezone);
  };
</script>

<template>
  <ul
    ref="refUlRoot"
    class="search-items"
  >
    <li
      class="search-item btn-add"
      @click.stop="handleAddItem"
    >
      <div class="tag-add">+</div>
      <div class="tag-text">
        {{ t('添加条件') }}
      </div>
    </li>
    <li
      v-for="(item, index) in modelValue"
      :key="`${item.field}-${index}`"
      :class="['search-item', 'tag-item', { 'is-common-fixed': item.isCommonFixed, disabled: item.disabled }]"
      @click.stop="e => handleTagItemClick(e, item, index)"
    >
      <div class="tag-row match-name">
        <span class="match-name-label">{{ getMatchName(item.field) }}</span>
        <span
          class="symbol"
          :data-operator="item.operator"
          >{{ getOperatorLabel(item) }}</span
        >
      </div>
      <div class="tag-row match-value">
        <template v-if="item.field === '_ip-select_'">
          <span :class="['match-value-text', { 'is-show-tooltip': item.value.length > 20 }]">
            <IPSelector
              v-model:value="item.value[0]"
              :bk-biz-id="bkBizId"
              v-model:is-show="showIpSelector"
              @change="handleIPChange"
            />
          </span>
        </template>
        <template v-else-if="Array.isArray(item.value)">
          <span
            v-for="(child, childIndex) in item.value"
            :key="childIndex"
          >
            <template v-if="item.showAll ? true : childIndex < 3">
              <t-popup
                :visible="popoverVisible[`${index}-${childIndex}`] === true"
                attach="body"
                overlay-inner-class-name="bklog-match-value-popup"
                placement="bottom"
                trigger="click"
                @visible-change="visible => (popoverVisible[`${index}-${childIndex}`] = visible)"
              >
                <span
                  v-log-tooltip="{
                    content: item.value,
                    disabled: item.value.length < 21,
                  }"
                  :class="[
                    'match-value-text',
                    { 'has-ellipsis': item.value.length > 20 },
                    { 'delete-line': item.hidden_values?.includes(child) },
                  ]"
                  @click.stop
                >
                  {{ formatDateTimeField(child, item.field_type) }}
                </span>
                <template #content>
                  <div
                    class="match-value-select"
                    @click="changeOptionShow(item, child, index, childIndex)"
                  >
                    {{ getItemActionShowText(item, child) }}
                  </div>
                  <div
                    class="match-value-select"
                    @click="onlyOptionShow(item, child, index, childIndex)"
                  >
                    {{ t('只看这个选项') }}
                  </div>
                </template>
              </t-popup>
              <span
                v-if="childIndex < item.value.length - 1 && (childIndex < 2 || item.showAll)"
                class="match-value-relation"
              >
                {{ item.relation }}
              </span>
            </template>
          </span>
          <t-popup
            :visible="morePopoverVisible[index] === true"
            attach="body"
            overlay-inner-class-name="bklog-match-value-popup"
            placement="bottom"
            trigger="click"
            @visible-change="visible => (morePopoverVisible[index] = visible)"
          >
            <span
              v-if="item.value.length > 3 && !item.showAll"
              style="color: var(--bk-color-warning-02)"
              class="match-value-more"
              @click.stop
            >
              +{{ item.value.length - 3 }}
            </span>
            <template #content>
              <div class="match-value-content">
                <t-popup
                  v-for="(child, childIndex) in item.value.slice(3)"
                  :key="childIndex"
                  :visible="popoverVisible[`${index}-${childIndex + 3}`] === true"
                  attach="body"
                  overlay-inner-class-name="bklog-match-value-popup"
                  placement="right"
                  trigger="click"
                  @visible-change="visible => (popoverVisible[`${index}-${childIndex + 3}`] = visible)"
                >
                  <div
                    class="match-value-child"
                    :class="[{ 'delete-line': item.hidden_values?.includes(child) }]"
                    @click.stop
                  >
                    {{ child }}
                  </div>
                  <template #content>
                    <div
                      class="match-value-select"
                      @click="changeOptionShow(item, child, index, childIndex + 3)"
                    >
                      {{ getItemActionShowText(item, child) }}
                    </div>
                    <div
                      class="match-value-select"
                      @click="onlyOptionShow(item, child, index, childIndex + 3)"
                    >
                      {{ t('只看这个选项') }}
                    </div>
                  </template>
                </t-popup>
              </div>
            </template>
          </t-popup>
        </template>
        <template v-else>
          <span>{{ item.value }}</span>
        </template>
      </div>
      <div class="tag-options">
        <span
          :class="[
            'bklog-icon',
            {
              'bklog-eye': !item.disabled,
              disabled: item.disabled,
              'bklog-eye-slash': item.disabled,
            },
          ]"
          @click.stop="handleDisabledTagItem(item)"
        />
        <span
          class="bklog-icon bklog-shanchu tag-options-close"
          @click.stop="handleDeleteTagItem(index, item)"
        />
      </div>
    </li>
    <li
      ref="refHiddenFocus"
      class="search-item-focus hidden-pointer"
    />
    <li
      class="search-item is-focus-input"
      :data-attr-txt="inputPlaceholder"
    >
      <input
        ref="refSearchInput"
        class="tag-option-focus-input"
        type="text"
        @blur.stop="handleFullTextInputBlur"
        @input="handleInputValueChange"
        @keyup.delete="handleDeleteItem"
        @keydown.enter.stop="handleInputValueEnter"
        @compositionstart="handleCompositionStart"
        @compositionend="handleCompositionEnd"
      />
    </li>
    <li
      ref="refCustomPlaceholder"
      class="search-item custom-placeholder-item"
      :class="{ 'is-slot-empty': isCustomPlaceholderEmpty }"
      :style="customPlaceholderStyle"
    >
      <slot
        name="custom-placeholder"
        :is-empty-text="inputValueLength === 0"
      />
    </li>
    <div style="display: none">
      <UiInputOptions
        ref="refPopInstance"
        :is-input-focus="isInputTextFocus"
        :value="queryItem"
        @cancel="handleCancelClick"
        @save="handleGlobalSaveQueryClick"
        @batch-input-change="handleBatchInputChange"
      />
    </div>
  </ul>
</template>
<style lang="scss">
@use './ui-input.scss' as *;
  .bklog-match-value-popup {
    padding: 4px 0;
    background: var(--bklog-surface);

    .match-value-select,
    .match-value-child {
      display: flex;
      align-items: center;
      min-width: 108px;
      padding: 0 12px;
      font-size: 12px;
      line-height: 32px;
      color: var(--bk-text-body);
      cursor: pointer;
      background: var(--bklog-surface);
    }

    .match-value-select:hover,
    .match-value-child:hover {
      color: var(--bklog-brand-primary);
      background: var(--bklog-surface-hover);
    }

    .match-value-content {
      display: flex;
      flex-direction: column;
    }

    .delete-line {
      color: var(--bk-text-caption);
      text-decoration: line-through;
    }
  }
  @import 'tippy.js/dist/tippy.css';</style>
<style lang="scss">
  [data-tippy-root] .tippy-box {
    &[data-theme='log-light'] {
      color: var(--bk-text-body);
      background-color: var(--bklog-surface);
      border-radius: var(--bklog-standard-control-radius);
      box-shadow: 0 2px 15px 0 rgba(0, 0, 0, 0.16);
      transform: translateY(-2px);

      .tippy-content {
        padding: 0;
      }

      .tippy-arrow {
        color: var(--bk-text-reverse);

        &::after {
          background-color: var(--bklog-surface);
          box-shadow: 0 2px 6px 0 #0000001a;
        }

        &::before {
          top: -9px;
        }
      }

      .ui-query-options {
        border-radius: var(--bklog-panel-radius);

        .ui-query-option-footer {
          border-radius: 0 0 var(--bklog-panel-radius) var(--bklog-panel-radius);
        }
      }
    }

    &[data-theme='log-light']:has(.ui-query-options) {
      box-sizing: border-box;
      overflow: hidden;
      color: var(--bk-text-body);
      background-color: var(--bklog-surface);
      border: var(--bklog-border-width) solid var(--bk-border-strong);
      border-radius: var(--bklog-panel-radius);
      box-shadow: var(--bklog-shadow-popup);
      transform: none;

      .tippy-arrow {
        color: var(--bklog-surface);

        &::after {
          background-color: var(--bklog-surface);
          box-shadow: var(--bklog-shadow-popup);
        }
      }
    }

    &[data-theme='log-dark'] {
      color: var(--bk-text-reverse);
      background-color: var(--bk-text-body);
      border-radius: var(--bklog-standard-control-radius);
      box-shadow: 0 2px 6px 0 var(--bklog-surface);
      transform: translateY(-2px);

      .tippy-content {
        padding: 4px 8px;
      }

      .tippy-arrow {
        color: var(--bk-text-body);

        &::after {
          background-color: var(--bk-text-body);
          box-shadow: 0 2px 6px 0 var(--bklog-surface);
        }

        &::before {
          top: -9px;
        }
      }
    }
  }

  [data-tippy-root].bklog-condition-values-popup .tippy-box[data-theme='log-light'] {
    color: var(--bk-text-body);
    background-color: var(--bklog-surface);
    border: var(--bklog-border-width) solid var(--bk-border-strong);
    border-radius: var(--bklog-standard-control-radius);
    box-shadow: var(--bklog-shadow-popup);
  }

  .bk-tooltip-content {
    .match-value-select {
      display: flex;
      align-items: center;
      font-size: 12px;
      line-height: 32px;
      cursor: pointer;
      background-color: var(--bklog-surface);
    }

    .delete-line {
      color: var(--bk-text-caption);
      text-decoration: line-through;
    }
  }

  .match-value-content {
    display: flex;
    flex-direction: column;

    .bk-tooltip-ref {
      width: 100%;
      cursor: pointer;
    }

    .match-value-child {
      font-size: 12px;
      line-height: 32px;
    }
  }

  .match-value-popover {
    // eslint-disable-next-line
    left: 15px;
  }

  .v3-bklog-search-bar-choice-list {
    padding: 4px 0;
    background-color: var(--bklog-surface);
    border-radius: var(--bklog-standard-control-radius);
    box-shadow: 0 2px 6px 0 rgba(0, 0, 0, 0.1);

    .v3-bklog-search-bar-choice-list-item {
      padding: 4px 12px;
      font-size: 12px;
      line-height: 20px;
      color: var(--bk-text-body);
      cursor: pointer;

      &:hover {
        background-color: var(--bklog-surface-hover);
      }

      &.is-selected {
        background-color: var(--bklog-surface-hover);
      }

      &:not(:last-child) {
        border-bottom: 1px solid var(--bklog-surface-component);
      }
    }

    .first-use-guide {
      padding: 16px;
      margin-top: -4px;
      background-image: radial-gradient(circle at 50% 0%, #f5f1ff 0%, var(--bklog-surface) 48%);
      border-radius: var(--bklog-standard-control-radius);

      .guide-header {
        margin-bottom: 12px;

        .guide-text {
          margin-bottom: 4px;
          font-size: 12px;
          line-height: 20px;
          color: var(--bk-text-body);

          .ai-search-text {
            display: inline-block;
            padding: 0 4px;
            font-weight: 500;
            background-image: linear-gradient(128deg, #235dfa 0%, #e28bed 100%);
            background-clip: text;
            -webkit-text-fill-color: transparent;
          }
        }
      }

      .guide-prompts {
        display: flex;
        flex-direction: column;
        gap: 8px;

        .prompt-item {
          display: flex;
          align-items: center;
          height: 32px;
          padding: 0 12px;
          font-size: 12px;
          color: var(--bk-text-body);
          cursor: pointer;
          background: #f0f3fa;
          border-radius: var(--bklog-standard-control-radius);
          transition: background-color 0.2s;

          &:hover {
            background: #e1e6f0;
          }

          .bklog-icon {
            font-size: 14px;
            color: #a3b1cc;

            &.bklog-prompt {
              margin-right: 8px;
            }

            &.bklog-goto-bold {
              margin-left: 8px;
            }
          }

          .prompt-text {
            flex: 1;
            overflow: hidden;
            font-size: 12px;
            color: var(--bk-text-strong);
            text-overflow: ellipsis;
            white-space: nowrap;
          }
        }
      }
    }
  }
</style>
