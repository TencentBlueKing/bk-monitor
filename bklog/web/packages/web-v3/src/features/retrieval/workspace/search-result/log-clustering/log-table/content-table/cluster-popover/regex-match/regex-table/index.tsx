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

import { Button as TButton, Popup as TPopup } from 'tdesign-vue-next';
import { defineComponent, ref } from 'vue';
import useLocale from '@/shared/composables/use-locale';
import { random } from '@/shared/lib/util';
import { isValidOccupyName, RegexTableValidateError, type RegexTableColumn } from '../occupy-rules';
import ValidateInput from './validate-input/index';
import './index.scss';

export interface RowData {
  rowKey: string;
  pattern: string;
  occupy: string;
  highlight: string;
  disabled?: boolean;
}

export default defineComponent({
  emits: ["change","delete","open-cluster-config","openClusterConfig"],

  name: 'RegexTable',
  components: {
    ValidateInput,
  },
  setup(props, { expose, emit }) {
    const { t } = useLocale();

    const tableRef = ref(null);
    const tableRenderKey = ref(0);
    const inputColumnsMapRef = ref({
      regex: [],
      occupy: [],
    });
    const tableData = ref<RowData[]>([]);

    const regexRules = [
      {
        validator: (value: string) => !!value,
        message: t('不能为空'),
      },
    ];

    const occupyRules = [
      {
        validator: (value: string) => !!value,
        message: t('不能为空'),
      },
      {
        validator: (value: string) => isValidOccupyName(value),
        message: t('占位符仅支持字母、数字、下划线、连字符'),
      },
    ];

    let currentIndex = -1;
    let hoverRowIndex = -1;

    const handleDragStart = (index: number) => {
      currentIndex = index;
    };

    const handleDragOver = (index: number) => {
      hoverRowIndex = index;
    };

    const handleDragEnd = () => {
      if (hoverRowIndex === -1 || hoverRowIndex === currentIndex) {
        return;
      }

      const list = structuredClone(tableData.value);
      const currentItem = list[currentIndex];
      list.splice(currentIndex, 1);
      list.splice(hoverRowIndex, 0, currentItem);
      tableData.value = list;
      currentIndex = -1;
      hoverRowIndex = -1;
      tableRenderKey.value += 1;
      emit('change', tableData.value);
      setTimeout(() => {
        updateTableRenderKey();
      });
    };

    const handleDeleteItem = (index: number) => {
      const currentRow = tableData.value[index];
      if (currentRow.disabled) {
        return;
      }

      emit('delete', currentRow);
      tableData.value.splice(index, 1);
      emit('change', tableData.value);
      setTimeout(() => {
        updateTableRenderKey();
      });
    };

    const setItemRef = (type: string, index: number) => (el: HTMLElement | null) => {
      inputColumnsMapRef.value[type][index] = el;
    };

    const updateTableRenderKey = () => {
      inputColumnsMapRef.value = {
        regex: [],
        occupy: [],
      };
      setTimeout(() => {
        tableRenderKey.value += 1;
      });
    };

    const handleOpenClusterConfig = () => {
      emit('open-cluster-config');
    };

    expose({
      setDataList: (list: RowData[]) => {
        tableData.value = list.map(item => ({ ...item, rowKey: random() }));
        updateTableRenderKey();
      },
      addItem: (item: Omit<RowData, 'rowKey'>) => {
        tableData.value.unshift({
          rowKey: random(),
          ...item,
        });
        emit('change', tableData.value);
        updateTableRenderKey();
      },
      getData: async () => {
        const errors: Array<{ rowIndex: number; column: RegexTableColumn; message: string }> = [];
        for (let index = 0; index < tableData.value.length; index++) {
          const row = tableData.value[index];
          if (row.disabled) {
            continue;
          }
          for (const column of ['regex', 'occupy'] as RegexTableColumn[]) {
            const el = inputColumnsMapRef.value[column][index] as { getValue?: () => Promise<string> } | undefined;
            if (!el?.getValue) {
              continue;
            }
            try {
              await el.getValue();
            } catch (raw) {
              errors.push({
                rowIndex: index,
                column,
                message: typeof raw === 'string' ? raw : (raw as Error)?.message || String(raw),
              });
            }
          }
        }
        if (errors.length) {
          throw new RegexTableValidateError(errors);
        }
        return tableData.value;
      },
      focusCell: (index: number, column: RegexTableColumn) => {
        inputColumnsMapRef.value[column][index]?.focus?.();
      },
    });

    return () => (
      <table
        class='regex-table-main'
        ref={tableRef}
        key={tableRenderKey.value}
      >
        <thead>
          <tr>
            <th style='width:42px'></th>
            <th style='width:68px'>{t('生效顺序')}</th>
            <th style='width:42px'>{t('高亮')}</th>
            <th style='width:500px'>{t('正则表达式')}</th>
            <th style='width:223px'>{t('占位符')}</th>
            <th style='width:42px'>{t('操作')}</th>
          </tr>
        </thead>
        <tbody>
          {tableData.value.map((row, index) => (
            <tr
              key={`${row.rowKey}_${index}`}
              draggable='true'
              onDragstart={() => handleDragStart(index)}
              onDragover={() => handleDragOver(index)}
              onDragend={handleDragEnd}
            >
              <td>
                <div class='drag-column'>
                  <log-icon type='drag-dots' />
                </div>
              </td>
              <td>
                <div class='index-column'>{index + 1}</div>
              </td>
              <td>
                <div class='highlight-column'>
                  <div
                    class='rect'
                    style={{ background: row.highlight }}
                  ></div>
                </div>
              </td>
              <td>
                <div class='input-column'>
                  <TPopup
                    attach='body'
                    showArrow
                    popperOptions={{ strategy: 'fixed', modifiers: [{ name: 'offset', options: { offset: [0, 8] } }] }}
                    v-slots={{
                      content: () => (
                        <span>
                          <i18n path='聚类正则已生效，请前往 {0} 修改'>
                            <TButton
                              
                              theme='primary'
                              size='small'
                              style='padding:0;color:var(--bklog-brand-hover)'
                              onClick={handleOpenClusterConfig} variant={(true) ? 'text' : ('base')}
                            >
                              {t('聚类设置')}
                            </TButton>
                          </i18n>
                        </span>
                      ),
                    }}
                    placement='top'
                    disabled={!row.disabled}
                  >
                    <ValidateInput
                      ref={setItemRef('regex', index)}
                      value={row.pattern}
                      rules={regexRules}
                      disabled={row.disabled}
                      onInput={(value: string) => (row.pattern = value.trim())}
                    />
                  </TPopup>
                </div>
              </td>
              <td>
                <div class='input-column'>
                  <TPopup
                    attach='body'
                    showArrow
                    popperOptions={{ strategy: 'fixed', modifiers: [{ name: 'offset', options: { offset: [0, 8] } }] }}
                    v-slots={{
                      content: () => (
                        <span>
                          <i18n path='聚类正则已生效，请前往 {0} 修改'>
                            <TButton
                              
                              theme='primary'
                              size='small'
                              style='padding:0;color:var(--bklog-brand-hover)'
                              onClick={handleOpenClusterConfig} variant={(true) ? 'text' : ('base')}
                            >
                              {t('聚类设置')}
                            </TButton>
                          </i18n>
                        </span>
                      ),
                    }}
                    placement='top'
                    disabled={!row.disabled}
                  >
                    <ValidateInput
                      ref={setItemRef('occupy', index)}
                      value={row.occupy}
                      rules={occupyRules}
                      disabled={row.disabled}
                      onInput={(value: string) => (row.occupy = value.trim())}
                    />
                  </TPopup>
                </div>
              </td>
              <td>
                <div class='action-column'>
                  <span onClick={() => handleDeleteItem(index)}>
                    <log-icon
                      type='circle-minus-filled'
                      class={{
                        'delete-icon': true,
                        'is-disabled': row.disabled,
                      }}
                    />
                  </span>
                </div>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    );
  },
});
