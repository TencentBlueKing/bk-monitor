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
import { Button as TButton } from 'tdesign-vue-next';
import { ServicesInstance } from '@/platform/services';

import { defineComponent, nextTick, onBeforeUnmount, onMounted, ref, toRaw } from 'vue';
import { uniqueId } from 'lodash-es';

import ValidateUserSelector from '@/shared/ui/user-selector/index';
import useLocale from '@/shared/composables/use-locale';
import { createChangeDetector } from '@/shared/lib/change-detector';


import ModuleSelect from './module-select.tsx';
import ValidateInput from './validate-input.tsx';


import './config-slider.scss';

// 列表项类型定义
interface ListItem {
  id: string;
  value: string;
}

export default defineComponent({
  name: 'ConfigSlider',
  components: {
    ModuleSelect,
    ValidateInput,
    ValidateUserSelector,
  },
  props: {
    // 策略数据
    strategyData: {
      type: Object,
      default: () => ({
        strategy_name: '',
        user_list: [],
        visible_dir: [''],
        file_type: [''],
        select_type: '',
        modules: [],
        operator: '',
      }),
    },
    // 用户API
    userApi: {
      type: String,
      required: true,
    },
    // 是否允许创建
    allowCreate: {
      type: Boolean,
      required: true,
    },
    onHandleUpdatedTable: { type: Function },
    onHandleCancelSlider: { type: Function },
  },
  emits: ['handleUpdatedTable', 'handleCancelSlider'],

  setup(props, { emit, expose }) {
    const store = useApplicationStore();
    const { t } = useLocale();

    const rootRef = ref<HTMLElement | null>(null);
    const isFooterInline = ref(true);
    let resizeObserver: ResizeObserver | null = null;
    const footerGap = 32;
    const footerHeight = 48;
    const syncFooter = () => {
      const root = rootRef.value;
      if (!root) {
        return;
      }
      const form = root.querySelector('.extract-config-form') as HTMLElement | null;
      if (!form) {
        return;
      }
      const manage = root.querySelector('.directory-manage') as HTMLElement | null;
      const paddingTop = manage ? Number.parseFloat(getComputedStyle(manage).paddingTop) || 0 : 0;
      isFooterInline.value = form.scrollHeight + paddingTop + footerGap + footerHeight <= root.clientHeight;
    };

    const isChangeOperatorLoading = ref(false); // 修改执行人加载状态
    const showSelectDialog = ref(false); // 是否显示选择对话框
    const manageStrategyData = ref(structuredClone(toRaw(props.strategyData))); // 管理策略数据

    // 将字符串数组转换为带 id 的对象数组
    const toListItems = (arr: string[], prefix: string): ListItem[] => {
      return arr.map(value => ({ id: uniqueId(prefix), value }));
    };

    // 初始化数据，避免后台造的数据为空数组
    if (!Array.isArray(manageStrategyData.value.modules)) {
      manageStrategyData.value.modules = [];
    }
    if (!manageStrategyData.value.visible_dir?.length) {
      manageStrategyData.value.visible_dir = [{ id: uniqueId('dir_'), value: '' }];
    } else {
      manageStrategyData.value.visible_dir = toListItems(manageStrategyData.value.visible_dir, 'dir_');
    }
    if (!manageStrategyData.value.file_type?.length) {
      manageStrategyData.value.file_type = [{ id: uniqueId('type_'), value: '' }];
    } else {
      manageStrategyData.value.file_type = toListItems(manageStrategyData.value.file_type, 'type_');
    }

    // 与提交共用取值逻辑，增删后恢复相同内容的行不比较临时 id。
    const getSubmitData = () => ({
      ...manageStrategyData.value,
      visible_dir: manageStrategyData.value.visible_dir.map((item: ListItem) => item.value),
      file_type: manageStrategyData.value.file_type.map((item: ListItem) => item.value),
    });
    const detector = createChangeDetector(() => ({ ...getSubmitData(), bk_biz_id: store.bkBizId }));
    detector.captureBaseline();
    expose({ hasChanges: detector.hasChanges });

    // 是否为编辑模式（通过 strategy_name 是否有值判断）
    const isEditMode = Boolean(props.strategyData.strategy_name);

    // 是否验证通过（编辑模式下默认启用）
    const isValidated = ref(isEditMode);

    const isValidatedComputed = () => {
      isValidated.value =
        manageStrategyData.value.strategy_name &&
        manageStrategyData.value.user_list.length &&
        manageStrategyData.value.visible_dir.every((item: ListItem) => Boolean(validateVisibleDir(item.value))) &&
        manageStrategyData.value.file_type.every((item: ListItem) => Boolean(validateFileExtension(item.value))) &&
        manageStrategyData.value.modules.length &&
        manageStrategyData.value?.operator;
    };

    // 校验授权目录
    const validateVisibleDir = (val: string) => {
      // 只允许：数字 字母 _-./
      // 不得出现 ./
      // 必须以 / 开头
      // 必须以 / 结尾
      return !(/[^\w\-./]/.test(val) || /\.\//.test(val)) && val.startsWith('/') && val.endsWith('/');
    };

    // 校验文件后缀
    const validateFileExtension = (val: string) => {
      return !val.startsWith('.') && val;
    };

    // 添加授权目录
    const handleAddVisibleDir = () => {
      manageStrategyData.value.visible_dir.push({ id: uniqueId('dir_'), value: '' });
      isValidatedComputed();
      nextTick(() => {
        const inputList = document.querySelectorAll('.visible-dir input');
        if (inputList.length > 0) {
          (inputList[inputList.length - 1] as HTMLInputElement).focus();
        }
      });
    };

    // 添加文件类型
    const handleAddFileType = () => {
      manageStrategyData.value.file_type.push({ id: uniqueId('type_'), value: '' });
      isValidatedComputed();
      nextTick(() => {
        const inputList = document.querySelectorAll('.file-type input');
        if (inputList.length > 0) {
          (inputList[inputList.length - 1] as HTMLInputElement).focus();
        }
      });
    };

    // 确认选择的授权目标
    const handleConfirmSelect = (selectType: string, modules: any[]) => {
      // 关闭选择对话框
      showSelectDialog.value = false;
      // 更新管理策略数据
      manageStrategyData.value.select_type = selectType;
      manageStrategyData.value.modules = modules;
      isValidatedComputed();
    };

    // 监听选择对话框的显示状态
    const handleValueChange = (val: any) => {
      showSelectDialog.value = val;
    };

    // 修改执行人
    const changeOperator = async () => {
      const { operator } = store.userMeta;
      if (operator) {
        manageStrategyData.value.operator = operator;
        isValidatedComputed();
        return;
      }

      try {
        isChangeOperatorLoading.value = true;
        const res = await ServicesInstance.userInfo.getUsername();
        store.updateState({ userMeta: res.data });
        manageStrategyData.value.operator = res.data.operator;
        isValidatedComputed();
      } catch (e) {
        console.warn(e);
      } finally {
        isChangeOperatorLoading.value = false;
      }
    };

    // 处理取消
    const handleCancel = () => {
      emit('handleCancelSlider');
    };

    // 处理确认
    const handleConfirm = () => {
      emit('handleUpdatedTable', getSubmitData());
    };

    onMounted(() => {
      resizeObserver = new ResizeObserver(() => {
        syncFooter();
      });
      if (rootRef.value) {
        resizeObserver.observe(rootRef.value);
        const form = rootRef.value.querySelector('.extract-config-form');
        if (form) {
          resizeObserver.observe(form);
        }
      }
      nextTick(() => {
        syncFooter();
      });
    });
    onBeforeUnmount(() => {
      resizeObserver?.disconnect();
      resizeObserver = null;
    });

    const renderLabel = (text: string) => (
      <span class='extract-form-label'>
        {text}
        <span class='required'>*</span>
      </span>
    );

    const renderAddMinusRow = (
      item: ListItem,
      index: number,
      listKey: 'visible_dir' | 'file_type',
      validator: (val: string) => boolean,
      onAdd: () => void,
      extraClass: string,
      placeholder = '',
    ) => (
      <div
        key={item.id}
        class={['add-minus-component', extraClass, 'flex-box']}
      >
        <ValidateInput
          placeholder={placeholder}
          validator={validator}
          value={item.value}
          onChange={(val: string) => {
            manageStrategyData.value[listKey][index].value = val;
            isValidatedComputed();
          }}
        />
        <span
          class='bk-icon icon-plus-circle'
          onClick={onAdd}
        />
        <span
          style={{ display: manageStrategyData.value[listKey].length > 1 ? 'inline' : 'none' }}
          class='bk-icon icon-minus-circle'
          onClick={() => {
            manageStrategyData.value[listKey].splice(index, 1);
            isValidatedComputed();
          }}
        />
      </div>
    );

    return () => (
      <div
        ref={rootRef}
        class={['directory-manage-container', { 'is-footer-inline': isFooterInline.value }]}
        data-test-id='addNewExtractAuthManage_div_addNewExtractBox'
      >
        <div class='directory-manage'>
          <t-form
            required-mark-position='right'
            class='bklog-form--drawer-stack extract-config-form'
            label-align='top'
          >
            <t-form-item
              required-mark={false}
              v-slots={{
                label: () => renderLabel(t('名称')),
              }}
            >
              <ValidateInput
                placeholder={t('不同类别的授权用户，通过用户组名区分，单业务下唯一')}
                value={manageStrategyData.value.strategy_name}
                onChange={(val: string) => {
                  manageStrategyData.value.strategy_name = val;
                  isValidatedComputed();
                }}
              />
            </t-form-item>

            <t-form-item
              required-mark={false}
              v-slots={{
                label: () => renderLabel(t('用户列表')),
              }}
            >
              <ValidateUserSelector
                customStyle='width: 100%'
                value={manageStrategyData.value.user_list}
                onChange={(val: string[]) => {
                  manageStrategyData.value.user_list = val;
                  isValidatedComputed();
                }}
              />
              <p class='extract-form-help'>
                {props.allowCreate
                  ? t('多个QQ号粘贴请使用英文分号 " ; " 分隔 ，手动输入QQ号请键入 Enter 保存')
                  : t('多个用户名粘贴请使用英文分号 " ; " 分隔 ，手动输入用户名请键入 Enter 保存')}
              </p>
            </t-form-item>

            <t-form-item
              required-mark={false}
              v-slots={{
                label: () => renderLabel(t('授权目录')),
              }}
            >
              {manageStrategyData.value.visible_dir.map((item: ListItem, index: number) =>
                renderAddMinusRow(
                  item,
                  index,
                  'visible_dir',
                  validateVisibleDir,
                  handleAddVisibleDir,
                  'visible-dir',
                  t('目录以 / 结尾，windows 服务器以 /cygdrive/ 开头'),
                ),
              )}
            </t-form-item>

            <t-form-item
              required-mark={false}
              v-slots={{
                label: () => renderLabel(t('文件后缀')),
              }}
            >
              {manageStrategyData.value.file_type.map((item: ListItem, index: number) =>
                renderAddMinusRow(
                  item,
                  index,
                  'file_type',
                  validateFileExtension,
                  handleAddFileType,
                  'file-type',
                  t('请输入不带点号(.)的后缀名，匹配任意文件可填写星号(*)'),
                ),
              )}
            </t-form-item>

            <t-form-item
              required-mark={false}
              v-slots={{
                label: () => renderLabel(t('授权目标')),
              }}
            >
              <div class='flex-box'>
                <TButton
                  theme='default'
                  onClick={() => {
                    showSelectDialog.value = true;
                  }}
                >
                  + {t('选择目标')}
                </TButton>
                <div class='select-text'>
                  <i18n path='已选择{0}个节点'>
                    <span class={(manageStrategyData.value.modules || []).length ? 'primary' : 'error'}>
                      {` ${(manageStrategyData.value.modules || []).length} `}
                    </span>
                  </i18n>
                </div>
              </div>
              <ModuleSelect
                selectedModules={manageStrategyData.value.modules}
                selectedType={manageStrategyData.value.select_type}
                showSelectDialog={showSelectDialog.value}
                onHandleConfirm={handleConfirmSelect}
                onHandleValueChange={handleValueChange}
              />
            </t-form-item>

            <t-form-item
              required-mark={false}
              v-slots={{
                label: () => renderLabel(t('执行人')),
              }}
            >
              <div class='flex-box'>
                <bk-user-display-name
                  class={['execute-people', !manageStrategyData.value.operator && 'is-empty']}
                  user-id={manageStrategyData.value?.operator}
                ></bk-user-display-name>
                <TButton
                  theme='default'
                  loading={isChangeOperatorLoading.value}
                  onClick={changeOperator}
                >
                  {t('改为我')}
                </TButton>
              </div>
              <p class='extract-form-help'>
                {t('全局设置，下载过程中需使用job传输，将以执行人身份进行，请确保执行人拥有业务权限')}
              </p>
            </t-form-item>
          </t-form>
        </div>

        <div class='button-container'>
          <TButton
            disabled={!isValidated.value}
            theme='primary'
            onClick={handleConfirm}
          >
            {t('确认')}
          </TButton>
          <TButton theme='default' onClick={handleCancel}>
            {t('取消')}
          </TButton>
        </div>
      </div>
    );
  },
});
