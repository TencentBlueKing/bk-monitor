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

import { Button as TButton, Popconfirm as TPopconfirm } from 'tdesign-vue-next';
import { defineComponent, ref, watch, toRaw } from 'vue';

import { copyMessage, base64Encode } from '@/shared/lib/util';
import EmptyStatus from '@/shared/ui/empty-status/index.vue';
import useLocale from '@/shared/composables/use-locale';
import VueDraggable from 'vuedraggable-vue3';

import AddRule from './add-rule/index';
import Regexopover from './regex-popover/index';

import './index.scss';

export default defineComponent({
  emits: ["rule-list-change","ruleListChange"],

  name: 'RuleTable',
  components: {
    EmptyStatus,
    Regexopover,
    AddRule,
  },
  props: {
    ruleList: {
      type: Array,
      default: () => [],
    },
    readonly: {
      type: Boolean,
      default: false,
    },
  },
  setup(props, { emit, expose }) {
    const { t } = useLocale();

    const isShowAddRule = ref(false);
    const isEditRow = ref(false);
    const ruleList = ref<any[]>([]);
    const currentRowData = ref({});
    const searchValue = ref('');

    let currentRowIndex = 0;
    let localRuleList: any[] = [];
    const cloneRules = (rules: any[]) => rules.map(rule => structuredClone(toRaw(rule)));

    const initTableList = () => {
      ruleList.value = cloneRules(props.ruleList);
      localRuleList = cloneRules(props.ruleList);
    };

    watch(
      () => props.ruleList,
      () => {
        initTableList();
      },
      { immediate: true },
    );

    const handleDragChange = (nextList: any[]) => {
      ruleList.value = nextList;
      localRuleList = cloneRules(nextList);
      emit('rule-list-change', ruleList.value);
    };

    const handleMenuClick = (item: ArrayLike<unknown>|{ [s: string]: unknown; }) => {
      copyMessage(Object.values(item)[0]);
    };

    const handleClickEditRule = (item: any, index: number, isAdd = false) => {
      isShowAddRule.value = true;
      isEditRow.value = !isAdd;
      currentRowData.value = isAdd ? {} : item;
      currentRowIndex = index;
    };

    const handleAddRule = (item: any) => {
      ruleList.value.splice(currentRowIndex + 1, 0, item);
      localRuleList = cloneRules(ruleList.value);
      emit('rule-list-change', ruleList.value);
    };

    const handleEditRule = (item: any) => {
      ruleList.value[currentRowIndex] = item;
      localRuleList = cloneRules(ruleList.value);
      emit('rule-list-change', ruleList.value);
    };

    const handleClickRemoveRule = (index: number) => {
      ruleList.value.splice(index, 1);
      localRuleList = cloneRules(ruleList.value);
      emit('rule-list-change', ruleList.value);
    };

    const ruleArrToBase64 = () => {
      try {
        const ruleNewList = ruleList.value.reduce((pre, cur) => {
          const key = Object.keys(cur)[0];
          const val = Object.values(cur)[0];
          const rulesStr = JSON.stringify(`${key}:${val}`);
          pre.push(rulesStr);
          return pre;
        }, []);
        const ruleArrStr = `[${ruleNewList.join(' ,')}]`;
        return base64Encode(ruleArrStr);
      } catch {
        return '';
      }
    };

    const handleSearch = (keyword: string) => {
      searchValue.value = keyword;
      if (!keyword) {
        ruleList.value = structuredClone(localRuleList);
        return;
      }

      const searchRegExp = new RegExp(keyword, 'i');
      ruleList.value = localRuleList.filter(item => searchRegExp.test(Object.keys(item)[0] as string));
    };

    expose({
      getRuleList: () => ruleList.value,
      getRuleListBase64: ruleArrToBase64,
      init: initTableList,
      search: handleSearch,
    });

    return () => (
      <div class='rule-table-main'>
        <div class={['table-row-header', { 'is-readonly': props.readonly }]}>
          <div class='index-column'>{t('生效顺序')}</div>
          <div class='regular-column'>{t('正则表达式')}</div>
          <div class='placement-column'>{t('占位符')}</div>
          {!props.readonly && <div class='operate-column'>{t('操作')}</div>}
        </div>

        {ruleList.value.length > 0 ? (
          <div>
            <VueDraggable
              {...{
                animation: 150,
                disabled: props.readonly,
                tag: 'ul',
                handle: '.bklog-drag-dots',
                'ghost-class': 'sortable-ghost-class',
                'onUpdate:modelValue': handleDragChange,
              }}
              itemKey='__Index__'
              modelValue={ruleList.value}
              v-slots={{
                item: ({ element: item, index }: { element: any; index: number }) => (
                  <li
                    class={['table-row-content', { 'is-readonly': props.readonly }]}
                  >
                    <div class='index-column'>
                      {!props.readonly && (
                        <log-icon
                          class='icon'
                          type='drag-dots'
                        />
                      )}
                      <span>{index + 1}</span>
                    </div>
                    <div class='regular-column'>
                      <Regexopover
                        isCluster={false}
                        placement='top'
                        onEventClick={() => handleMenuClick(item)}
                      >
                        <span class='row-left-regular'> {Object.values(item)[0]}</span>
                      </Regexopover>
                    </div>
                    <div class='placement-column'>{Object.keys(item)[0]}</div>
                    {!props.readonly && (
                      <div class='operate-column'>
                        <TButton
                          
                          onClick={() => handleClickEditRule(item, index)} variant={(true) ? 'text' : ('base')}
                        >
                          <log-icon
                            class='opt-icon'
                            type='edit'
                          />
                        </TButton>
                        <TButton
                          
                          onClick={() => handleClickEditRule(item, index, true)} variant={(true) ? 'text' : ('base')}
                        >
                          <log-icon
                            class='opt-icon'
                            type='plus-circle'
                            common
                          />
                        </TButton>
                        <TPopconfirm
                          content={() => (
                            <div class='bklog-popconfirm-copy'>
                              <div class='bklog-popconfirm-title'>{t('确认删除该规则？')}</div>
                              <div class='bklog-popconfirm-desc'>{t('删除操作无法撤回，请谨慎操作！')}</div>
                            </div>
                          )}
                          placement='bottom'
                          theme='warning'
                          confirmBtn={t('确定', {}, { locale: 'zh-cn' })}
                          cancelBtn={t('取消', {}, { locale: 'zh-cn' })}
                          onConfirm={() => handleClickRemoveRule(index)}
                        >
                          <TButton  variant={(true) ? 'text' : ('base')}>
                            <log-icon
                              class='opt-icon'
                              type='minus-circle'
                              common
                            />
                          </TButton>
                        </TPopconfirm>
                      </div>
                    )}
                  </li>
                ),
              }}
            />
          </div>
        ) : (
          <div class='no-cluster-rule'>
            {searchValue.value ? (
              <log-illustrated-exception
                scene='part'
                type='search-empty'
              >
                <span style='font-size:12px;'>{t('搜索为空')}</span>
              </log-illustrated-exception>
            ) : (
              <log-illustrated-exception
                scene='part'
                type='empty'
              >
                <span style='font-size:12px;'>{t('暂无聚类规则')}，</span>
                <TButton
                  style='padding:0;'
                  size='small'
                  theme='primary'
                  
                  onClick={() => handleClickEditRule(null, -1, true)} variant={(true) ? 'text' : ('base')}
                >
                  {t('立即新建')}
                </TButton>
              </log-illustrated-exception>
            )}
          </div>
        )}
        <add-rule
          data={currentRowData.value}
          isEdit={isEditRow.value}
          isShow={isShowAddRule.value}
          ruleList={props.ruleList}
          onAdd={handleAddRule}
          onEdit={handleEditRule}
          onShowChange={(val: boolean) => {
            isShowAddRule.value = val;
          }}
        />
      </div>
    );
  },
});
