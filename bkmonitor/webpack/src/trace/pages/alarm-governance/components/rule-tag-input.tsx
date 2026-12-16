/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2017-2025 Tencent.  All rights reserved.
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
import { type ComponentPublicInstance, type PropType, defineComponent, shallowRef, useTemplateRef } from 'vue';

import { Button, Message, TagInput } from 'bkui-vue';
import { Close, Copy } from 'bkui-vue/lib/icon';
import { useI18n } from 'vue-i18n';

import { useInputIconTips } from '../hooks/use-input-icon-tips';
import { copyText } from '@/components/selection-decoder/utils/clipboard';

export default defineComponent({
  name: 'GovernanceRuleTagInput',
  props: {
    value: { type: Array as PropType<string[]>, required: true },
    placeholder: String,
  },
  emits: { change: (_values: string[]) => true },
  setup(props) {
    const { t } = useI18n();
    useInputIconTips(useTemplateRef<ComponentPublicInstance>('input'));
    const copying = shallowRef(false);
    async function copy() {
      if (copying.value || !props.value.length) return;
      copying.value = true;
      // TagInput 的 copy-success 不等待剪贴板写入完成。保留原先的换行分隔，按实际结果提示。
      try {
        await copyText(props.value.join('\n'));
        Message({ theme: 'success', message: t('复制成功') });
      } catch {
        Message({ theme: 'error', message: t('复制失败，请手动复制') });
      } finally {
        copying.value = false;
      }
    }
    return { t, copy, copying };
  },
  render() {
    const { t } = this;
    return (
      <TagInput
        ref='input'
        v-slots={{
          suffix: () =>
            !!this.value.length && (
              <div
                class='ag-tag-actions'
                onClick={event => event.stopPropagation()}
                onMousedown={event => event.preventDefault()}
              >
                <Button
                  v-tippy={{ content: t('复制所有'), theme: 'dark' }}
                  aria-label={t('复制所有')}
                  disabled={this.copying}
                  text
                  onClick={this.copy}
                >
                  <Copy />
                </Button>
                <Button
                  v-tippy={{ content: t('清空'), theme: 'dark' }}
                  aria-label={t('清空')}
                  text
                  onClick={() => this.$emit('change', [])}
                >
                  <Close />
                </Button>
              </div>
            ),
        }}
        copyable={false}
        modelValue={this.value}
        placeholder={this.placeholder}
        allowAutoMatch
        allowCreate
        hasDeleteIcon
        onUpdate:modelValue={values => this.$emit('change', [...values])}
      />
    );
  },
});
