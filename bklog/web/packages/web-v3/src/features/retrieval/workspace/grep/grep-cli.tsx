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

import { useApplicationStore } from '@/app/state/domains/application-store';
import { defineComponent, ref, computed } from 'vue';

import BklogPopover from '@/shared/ui/bklog-popover/index';
import MatchMode from '@/shared/global/match-mode/index';
import useLocale from '@/shared/composables/use-locale';
import { debounce } from 'lodash-es';
import { useRoute } from 'vue-router';


import GrepCliEditor from './grep-cli-editor';

import './grep-cli.scss';

export default defineComponent({
  name: 'GrepCli',
  components: {
    GrepCliEditor,
    BklogPopover,
    MatchMode,
  },
  props: {
    searchCount: {
      type: Number,
      default: null,
    },
    searchValue: {
      type: String,
      default: '',
    },
    fieldValue: {
      type: String,
      default: '',
    },
  },
  emits: ['search-change', 'match-mode', 'grep-enter', 'field-change', "fieldChange", "searchChange", "matchMode", "grepEnter"],
  setup(props, { emit }) {
    const route = useRoute();
    const { t } = useLocale();
    const grepValue = ref((route.query.grep_query as string) ?? '');

    /**
     * 高亮匹配规则
     */
    const matchMode = ref({
      caseSensitive: false,
      regexMode: false,
      wordMatch: false,
    });

    const store = useApplicationStore();
    const fieldList = computed(() => store.rawFieldList.filter((field: { field_type: string; }) => field.field_type === 'text'));

    // 选择字段
    const handleFieldChange = (id: string) => {
      emit('field-change', id);
    };

    // 编辑器内容变化
    const handleEditorChange = (newValue: string) => {
      grepValue.value = newValue;
    };

    // 搜索输入
    const handleSearchInput = debounce((value: string) => {
      emit('search-change', {
        content: value,
        searchValue: value,
        matchMode: matchMode.value,
      });
    }, 300);

    const handleMatchModeChange = (args: unknown) => {
      Object.assign(matchMode.value, args);
      emit('match-mode', matchMode.value);
    };

    const handleEditorEnter = (value: string) => {
      emit('grep-enter', value);
    };

    return () => (
      <div class='grep-cli-container grep-cli-flex'>
        <div class='grep-cli-left'>
          <div style={{ display: 'flex', width: '128px' }}>
            <span class='grep-cli-label'>{t('字段')}:</span>
            <t-select
              clearable
              style='min-width: 80px; border: none;'
              class='grep-cli-select'
              popupProps={{ overlayClassName: 'bklog-native-select-popup', overlayInnerStyle: { minWidth: '200px' } }}
              size='small'
              value={props.fieldValue}
              onChange={handleFieldChange}
            >
              {() => fieldList.value.map((option: { field_name: any; }) => (
                <t-option
                  value={option.field_name}
                  key={option.field_name}
                  label={String(option.field_name ?? option.field_name ?? '')}
                />
              ))}
            </t-select>
          </div>
          <div class='grep-cli-editor'>
            <GrepCliEditor
              placeholder={
                '"Common Text" | -i "ignore-case text" | -v "excluded text" | -E "regex match like [0-9]+" | -iv -E "multiple options"'
              }
              autoHeight={true}
              maxHeight='160px'
              minHeight='34px'
              value={grepValue.value}
              onChange={handleEditorChange}
              onEnter={handleEditorEnter}
            />
          </div>
        </div>

        {/* 右侧匹配栏 */}
        <div class='grep-cli-right'>
          <div class='grep-cli-search-section'>
            <t-input
              class='grep-cli-search-input'
              clearable={true}
              placeholder={t('输入后高亮')}
              size='small'
              value={props.searchValue}
              onChange={handleSearchInput}
            />
            <MatchMode onChange={handleMatchModeChange} />
          </div>
        </div>
      </div>
    );
  },
});
