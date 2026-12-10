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

import { assertValidForm } from '@/shared/ui/form/validate';
import { Input as TInput, Popup as TPopup } from 'tdesign-vue-next';

import { Checkbox as TCheckbox } from 'tdesign-vue-next';

import { MessagePlugin as TDesignMessage, Button as TButton, Table } from 'tdesign-vue-next';
import { ServicesInstance } from '@/platform/services';
import { asDictionary } from '@/shared/utils/typed-record';
import { copyText } from '@/features/charts/utils';
import { defineComponent, ref, onMounted } from 'vue';

import useLocale from '@/shared/composables/use-locale';

import { type VariableList } from '@/features/reporting/services/new-report';
import './index.scss';

export default defineComponent({
  name: 'EmailConfig',
  props: {
    scenario: {
      type: String,
      default: 'clustering',
    },
  },
  setup(props, { expose }) {
    const { t } = useLocale();

    const formRef = ref<any>(null);
    const variableTableData = ref<VariableList>([]);
    const formData = ref({
      content_config: {
        title: '',
        is_link_enabled: true,
      },
      content_config__title: '',
    });

    const rules = {
      content_config__title: [
        {
          required: true,
          message: t('必填项'),
          trigger: 'change',
        },
      ],
    };

    const handleCopy = (text: string) => {
      copyText(`{{${text}}}`, (msg: unknown) => {
        TDesignMessage("error", { content: String(msg) });
        return;
      });
      TDesignMessage("success", { content: t('复制成功') });
    };

    /**
     * 给 邮件标题 和 订阅名称 添加默认变量
     * 以及从 url 中提取并赋值 展示同比 和 Pattern 。
     */
    const setFormDefaultValue = () => {
      const nameMapping = asDictionary({
        clustering: t('{0}-日志聚类统计报表-{1}', ['{{business_name}}', '{{time}}']),
      });
      const targetName = nameMapping[props.scenario] || '';
      formData.value.content_config.title = targetName;
      formData.value.content_config__title = targetName;
    };

    /** 获取变量列表 */
    const getVariablesList = () => {
      ServicesInstance.newReport.getVariables({
          query: {
            scenario: props.scenario,
          },
        })
        .then(response => {
          variableTableData.value = response.data as VariableList;
        });
    };

    const getValue = async () => {
      await assertValidForm(formRef.value);
      return formData.value;
    };

    onMounted(() => {
      getVariablesList();
      setFormDefaultValue();
    });

    expose({ getValue });

    return () => (
      <div class='email-config-container'>
        <div class='title'>{t('邮件配置')}</div>
        <t-form required-mark-position='right'
          ref={formRef}
          class='email-config-form'
          {...{
            ...{
              data: formData.value,
              rules,
            },
          }}
          label-width={200}
        >
          <t-form-item
            label={t('邮件标题')}
            name='content_config__title'
            required-mark
          >
            <div>
              <div style='display: flex;'>
                <TInput
                  style='width: 465px;'
                  value={formData.value.content_config.title}
                  placeholder={t('请输入')}
                  onChange={value => ((value: string) => {
                    formData.value.content_config.title = value;
                    formData.value.content_config__title = formData.value.content_config.title;
                  })(String(value))}
                ></TInput>

                <TPopup
                  attach='body'
                  showArrow
                  popperOptions={{ strategy: 'fixed', modifiers: [{ name: 'offset', options: { offset: [0, 8] } }] }}
                  v-slots={{
                    content: () => (
                      <div>
                        <Table
                          columns={[
                            { colKey: 'name', title: t('变量名'), width: 160 },
                            { colKey: 'description', title: t('变量说明'), width: 90 },
                            { colKey: 'example', title: t('示例'), width: 160 },
                          ]}
                          data={variableTableData.value}
                          empty={() => []}
                          rowKey='name'
                          hover
                          stripe
                          v-slots={{
                            name: ({ row }: { row: VariableList[number] }) => (
                              <div style='display: flex; align-items: center;'>
                                <span style='width: calc(100% - 20px);'>{row.name}</span>
                                <i
                                  style='font-size: 16px; margin-left: 5px; color: var(--bklog-brand-primary); cursor: pointer;'
                                  class='bklog-icon bklog-copy-2'
                                  onClick={() => handleCopy(row.name)}
                                />
                              </div>
                            ),
                          }}
                        />
                      </div>
                    ),
                  }}
                  overlayInnerStyle={{ width: '435px' }}
                  placement='bottom-left'
                  trigger='click'
                >
                  <TButton
                    theme='primary'
                    size='small'
                     variant={(true) ? 'text' : ('base')}
                  >
                    {t('变量列表')}
                  </TButton>
                </TPopup>
              </div>
              <TCheckbox
                checked={formData.value.content_config.is_link_enabled}
                onChange={(value: boolean) => (formData.value.content_config.is_link_enabled = value)}
              >
                {t('附带链接')}
              </TCheckbox>
            </div>
          </t-form-item>
        </t-form>
      </div>
    );
  },
});
