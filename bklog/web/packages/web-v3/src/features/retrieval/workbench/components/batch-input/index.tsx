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

import { Button as TButton, Dialog as TDialog, Table as TTable, Textarea as TTextarea } from 'tdesign-vue-next';
import { computed, defineComponent, ref, nextTick } from 'vue';

import { messageError } from '@/shared/lib/message';
import useLocale from '@/shared/composables/use-locale';
import { useOverlayZIndex } from '@/shared/global/overlay/use-overlay-z-index';

import './index.scss';

export default defineComponent({
  name: 'BatchInput',
  emits: ['value-change', 'show-change', "showChange", "valueChange"],
  setup(_, { emit }) {
    const showBatchDialog = ref(false);
    const dialogZIndex = useOverlayZIndex(showBatchDialog);
    const textValue = ref('');
    const splitResult = ref<string[]>([]);
    const selectResult = ref<string[]>([]);
    const selectedRowKeys = ref<number[]>([]);
    const tableData = computed(() => splitResult.value.map((text, index) => ({ id: index, text })));
    const { $t } = useLocale();
    const handleDialogValueChange = (isShow: boolean) => {
      nextTick(() => {
        handleClearBtnClick();
      });
      showBatchDialog.value = isShow;
      emit('show-change', isShow);
    };

    const handleInputTextChange = (val: string) => {
      textValue.value = val;
    };

    const splitComplexTextEnhanced = (text: string) => {
      if (!text || typeof text !== 'string') {
        return [];
      }

      const result: string[] = [];

      // 使用更精确的正则表达式和exec循环
      const pattern = /"([^"]*)"|'([^']*)'|"([^"]*)"|'([^']*)'|([^,，;；|｜\r\n]+)/g;

      let match: any;
      while ((match = pattern.exec(text)) !== null) {
        // match[1-4] 是各种引号内的内容（不包括引号）
        // match[5] 是非分隔符内容
        let content = match[1] ?? match[2] ?? match[3] ?? match[4] ?? match[5];

        // 如果是普通内容（match[5]），需要trim
        if (match[5]) {
          content = content.trim();
        }

        // 只添加非空内容
        if (content !== undefined && content !== '') {
          result.push(content);
        }
      }

      return result;
    };

    const handleResolveBtnClick = () => {
      if (textValue.value.length) {
        splitResult.value = splitComplexTextEnhanced(textValue.value);
        return;
      }

      messageError($t('batch_input_missing_text'));
    };

    const handleClearBtnClick = () => {
      splitResult.value = [];
      textValue.value = '';
      selectResult.value = [];
      selectedRowKeys.value = [];
    };
    const handleConfirm = () => {
      emit('value-change', [...selectResult.value]);
      handleDialogValueChange(false);
    };

    const handleSelectChange = (keys: Array<string | number>, context: { selectedRowData?: Array<{ text: string }> }) => {
      selectedRowKeys.value = keys.map(key => Number(key));
      selectResult.value = (context.selectedRowData ?? []).map(row => row.text);
    };
    const openDialog = (event: MouseEvent) => {
      event.stopPropagation();
      handleDialogValueChange(true);
    };
    return () => (
      <span>
        <span class='batch-input-trigger' onClick={openDialog}>
          {$t('批量输入')}
        </span>
        {/* Allocate after the condition panel opens; both share one counter. */}
        <TDialog
          v-slots={{
            footer: () => (
              <div class='batch-input-footer'>
                <TButton
                  disabled={!selectResult.value.length}
                  theme='primary'
                  onClick={handleConfirm}
                >
                  {$t('确认')}
                </TButton>
                <TButton
                  theme='default'
                  onClick={() => handleDialogValueChange(false)}
                >
                  {$t('取消')}
                </TButton>
              </div>
            ),
          }}
          width={960}
          attach='body'
          closeOnOverlayClick={false}
          dialogClassName='bklog-dialog-preview batch-input-dialog'
          header={$t('批量输入')}
          mode='modal'
          placement='center'
          visible={showBatchDialog.value}
          zIndex={dialogZIndex.value}
          onClose={() => handleDialogValueChange(false)}
        >
          <div class='batch-input-column'>
            <div class='batch-input-label'>
              {$t('batch_input_source_label')}<span class='batch-input-required'>*</span>
            </div>
            <div class='batch-input-editor'>
              <TTextarea
                placeholder={$t('batch_input_placeholder')}
                class='bklog-textarea--fill'
                value={textValue.value}
                onChange={handleInputTextChange}
              />
            </div>
            <div class='batch-input-actions'>
              <TButton theme='primary' variant='outline' onClick={handleResolveBtnClick}>
                {$t('点击解析')}
              </TButton>
              <TButton theme='default' onClick={handleClearBtnClick}>
                {$t('清空')}
              </TButton>
            </div>
          </div>
          <div class='batch-input-column'>
            <div class='batch-input-label'>{$t('batch_input_results_label')}</div>
            <TTable
              class='batch-input-table'
              columns={[
                { colKey: 'row-select', type: 'multiple', width: 46 },
                { colKey: 'text', title: $t('解析结果') },
              ]}
              data={tableData.value}
              empty={() => (
                <div class='batch-input-empty'>
                  <log-illustrated-exception type='empty' scene='part'>
                    {$t('batch_input_empty')}
                  </log-illustrated-exception>
                </div>
              )}
              height='calc(var(--batch-input-panel-height) - 2 * var(--bklog-border-width))'
              rowKey='id'
              selectedRowKeys={selectedRowKeys.value}
              onSelectChange={handleSelectChange}
            />
          </div>
        </TDialog>
      </span>
    );
  },
});
