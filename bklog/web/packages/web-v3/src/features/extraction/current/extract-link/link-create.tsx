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
import { useApplicationStore } from '@/app/state/domains/application-store';
import { useGlobalsStore } from '@/app/state/domains/globals-store';


import { RadioGroup as TRadioGroup, Radio as TRadio } from 'tdesign-vue-next';

import { Button as TButton, MessagePlugin } from 'tdesign-vue-next';
import { ServicesInstance } from '@/platform/services';
import { defineComponent, ref, computed, onBeforeUnmount, onMounted } from 'vue';

import { renderDrawerFormSkeleton } from '@/shared/ui/loading/drawer-skeleton';
import { Z_INDEX_LAYERS } from '@/shared/global/overlay/z-index-manager.js';
import ValidateUserSelector from '@/shared/ui/user-selector/index';
import useLocale from '@/shared/composables/use-locale';
import { usePageChangeDetector } from '@/shared/composables/use-page-change-detector';
import useRouter from '@/shared/composables/use-router';
import { hasChangesSince } from '@/shared/lib/change-detector';




import './link-create.scss';

export default defineComponent({
  name: 'ExtractLinkCreateTsx',
  setup() {
    const store = useApplicationStore();
    const router = useRouter();
    let disposed = false;
    onBeforeUnmount(() => { disposed = true; });
    const { t } = useLocale();

    const formRef = ref<any>(null); // 表单ref
    const hostListRef = ref<any>(null); // 主机列表ul ref
    const basicLoading = ref(false); // 基础信息loading
    const submitLoading = ref(false); // 提交按钮loading
    const userApi = (window as any).BK_LOGIN_URL; // 用户选择器API
    const isAdminError = ref(false); // 人员是否为空
    const cacheOperator = ref<any[]>([]); // 缓存的人员
    const isDisableCommon = ref(false); // 是否禁用内网链路
    const editInitLinkType = ref(''); // 编辑初始化时的链路类型
    const formData = ref<any>({
      // 表单数据
      name: '',
      link_type: 'common',
      operator: [],
      op_bk_biz_id: '',
      qcloud_secret_id: '', // 腾讯云SecretId
      qcloud_secret_key: '', // 腾讯云SecretKey
      qcloud_cos_bucket: '', // 腾讯云Cos桶名称
      qcloud_cos_region: '', // 腾讯云Cos区域
      is_enable: true, // 是否启用
      hosts: [
        {
          keyId: Date.now(),
          target_dir: '',
          bk_cloud_id: '',
          ip: '',
        },
      ],
    });
    const formRules = {
      // 表单校验规则
      name: [{ required: true, trigger: 'blur' }],
      op_bk_biz_id: [{ required: true, trigger: 'blur' }],
      qcloud_secret_key: [{ required: true, trigger: 'blur' }],
      qcloud_cos_bucket: [{ required: true, trigger: 'blur' }],
      qcloud_secret_id: [{ required: true, trigger: 'blur' }],
      qcloud_cos_region: [{ required: true, trigger: 'blur' }],
    };
    const isK8sDeploy = computed(() => useGlobalsStore().globalsData?.is_k8s_deploy); // 是否k8s部署
    const isShowCommon = computed(() => router.currentRoute?.params?.linkId && editInitLinkType.value === 'common'); // 是否展示内网链路

    const readForm = (form = formData.value) => ({
      ...form,
      operator: [...form.operator],
      hosts: form.hosts.map(({ keyId: _keyId, ...host }: Record<string, unknown>) => host),
    });
    let baseline = readForm();
    usePageChangeDetector({ hasChanges: () => hasChangesSince(baseline, readForm()) });

    // 初始化表单数据
    const init = async () => {
      const linkId = router.currentRoute?.params?.linkId;
      if (linkId) {
        try {
          basicLoading.value = true;
          const res = await ServicesInstance.extractManage.getLogExtractLinkDetail({
            params: { link_id: linkId },
          });
          if (disposed) return;
          const { link_id: _linkId, ...otherData } = res.data;
          const data = otherData;
          data.hosts.forEach((item: any, idx: number) => {
            item.keyId = idx;
          });
          data.operator = [data.operator];
          if (data.link_type === 'qcloud_cos') {
            data.qcloud_secret_key = res.qcloud_secret_key || '******';
          }
          // 详情是编辑基线，只回填等待期间未改动的字段。
          const current = readForm();
          for (const key of Object.keys(data)) {
            if (!hasChangesSince(baseline[key], current[key])) formData.value[key] = data[key];
          }
          baseline = { ...baseline, ...readForm(data) };
          basicLoading.value = false;
          editInitLinkType.value = baseline.link_type;
        } catch (e) {
          if (disposed) return;
          console.warn(e);
          router.push({ name: 'extract-link-list', query: { spaceUid: store.spaceUid } });
        } finally {
          if (isK8sDeploy.value && editInitLinkType.value === 'common') {
            isDisableCommon.value = true;
          }
        }
      } else {
        if (isK8sDeploy.value) {
          formData.value.link_type = 'qcloud_cos';
        }
        baseline = readForm();
      }
    };

    // 添加中转机
    const addHost = () => {
      formData.value.hosts.push({
        keyId: Date.now(),
        target_dir: '',
        bk_cloud_id: '',
        ip: '',
      });
    };

    // 删除中转机
    const deleteHost = (index: number) => {
      formData.value.hosts.splice(index, 1);
    };

    // 输入框失焦校验
    const handleInputBlur = (value: string, event: any) => {
      if (value) {
        event.target.classList.remove('error');
      } else {
        event.target.classList.add('error');
      }
    };

    // 提交表单
    const submitForm = async () => {
      if (basicLoading.value || submitLoading.value) return;

      submitLoading.value = true;
      try {
        let isError = false;
        const inputList = hostListRef.value?.getElementsByClassName('bk-form-input') || [];
        for (const inputEl of inputList) {
          if (inputEl.value) {
            inputEl.classList.remove('error');
          } else {
            isError = true;
            console.log('输入框验证失败:', inputEl);
            inputEl.classList.add('error');
          }
        }

        await assertValidForm(formRef.value);

        if (disposed || isError || isAdminError.value) {
          return;
        }

        const submitted = readForm();
        let requestData = { ...submitted };
        if (requestData.link_type === 'common') {
          const {
            qcloud_cos_bucket: _qcloudCosBucket,
            qcloud_cos_region: _qcloudCosRegion,
            qcloud_secret_id: _qcloudSecretId,
            qcloud_secret_key: _qcloudSecretKey,
            ...rest
          } = requestData;
          requestData = rest;
        }
        if (requestData.link_type === 'qcloud_cos' && requestData.qcloud_secret_key === '******') {
          requestData.qcloud_secret_key = '';
        }
        requestData.operator = requestData.operator[0];
        const linkId = router.currentRoute?.params?.linkId;
        const res = linkId
          ? await ServicesInstance.extractManage.updateLogExtractLink({
              params: { link_id: linkId },
              data: requestData,
            })
          : await ServicesInstance.extractManage.createLogExtractLink({ data: requestData });
        if (disposed || !res || res.result === false) return;
        baseline = submitted;
        MessagePlugin.success(linkId ? t('保存成功') : t('创建成功'));
        router.push({ name: 'extract-link-list', query: { spaceUid: store.spaceUid } });
      } catch (e) {
        console.warn(e);
      } finally {
        submitLoading.value = false;
      }
    };

    // 人员选择变化
    const handleUserChange = (val: any[]) => {
      const realVal = val.filter(item => item !== undefined);
      isAdminError.value = !realVal.length;
      formData.value.operator = realVal;
      cacheOperator.value = realVal;
    };

    // 清空人员选择
    const handleClearOperator = () => {
      if (formData.value.operator.length) {
        cacheOperator.value = formData.value.operator;
        formData.value.operator = [];
      }
    };

    // 人员选择失焦
    const handleBlur = () => {
      if (cacheOperator.value.length) {
        formData.value.operator = cacheOperator.value;
      }
    };

    // 组件挂载时初始化
    onMounted(() => {
      init();
    });

    // 主渲染函数
    return () => (
      <div
        class='extract-link-create-container'
        v-loading={{
          loading: basicLoading.value,
          indicator: renderDrawerFormSkeleton,
          zIndex: Z_INDEX_LAYERS.PAGE_TOP,
        }}
        data-test-id='extractLinkCreate_div_extractLinkCreateBox'
      >
        {/* 基础信息 */}
        <article
          inert={submitLoading.value}
          class='article'
          data-test-id='extractLinkCreateBox_article_basicInformation'
        >
          <h3 class='title'>{t('基础信息')}</h3>
          <t-form required-mark-position='right'
            ref={formRef}
            class='king-form'
            label-width={160}
            {...{
              ...{
                data: formData.value,
                rules: formRules,
              },
            }}
          >
            {/* 链路名称 */}
            <t-form-item
              label={t('链路名称')}
              name='name'
              required-mark
            >
              <t-input
                data-test-id='basicInformation_input_linkName'
                value={formData.value.name}
                onChange={(val: unknown) => (formData.value.name = val)}
                placeholder=''
              />
            </t-form-item>

            {/* 链路类型 */}
            <t-form-item
              label={t('链路类型')}
              name='link_type'
              required-mark
            >
              <t-select
                popupProps={{ overlayClassName: 'bklog-native-select-popup' }}
                clearable={false}
                data-test-id='basicInformation_select_selectLinkType'
                value={formData.value.link_type}
                onChange={(val: unknown) => (formData.value.link_type = val)}
              >
                {(!isK8sDeploy.value || isShowCommon.value) && (
                  <t-option
                    value='common'
                    disabled={isDisableCommon.value}
                    label={String(t('内网链路') ?? 'common' ?? '')}
                  />
                )}
                <t-option
                  value='qcloud_cos'
                  label={String(t('腾讯云链路') ?? 'qcloud_cos' ?? '')}
                />
                <t-option
                  value='bk_repo'
                  label={String(t('蓝鲸制品库') ?? 'bk_repo' ?? '')}
                />
              </t-select>
            </t-form-item>

            {/* 执行人 */}
            <t-form-item
              label={t('执行人')}
              name='operator'
              required-mark
            >
              <ValidateUserSelector
                class={isAdminError.value ? 'is-error' : ''}
                api={userApi}
                data-test-id='basicInformation_input_executive'
                emptyText={t('无匹配人员')}
                placeholder={t('请选择用户')}
                value={formData.value.operator}
                onBlur={handleBlur}
                onChange={handleUserChange}
                onFocus={handleClearOperator}
              />
            </t-form-item>

            {/* 执行bk_biz_id */}
            <t-form-item
              label={t('执行bk_biz_id')}
              name='op_bk_biz_id'
              required-mark
            >
              <t-input
                data-test-id='basicInformation_input_executivebk_biz_id'
                value={formData.value.op_bk_biz_id}
                onChange={(val: unknown) => (formData.value.op_bk_biz_id = val)}
                placeholder=''
              />
            </t-form-item>

            {/* 腾讯云相关表单项，仅在qcloud_cos时显示 */}
            {formData.value.link_type === 'qcloud_cos' && [
              <t-form-item
                key='qcloud_secret_id'
                label={t('腾讯云SecretId')}
                name='qcloud_secret_id'
                required-mark
              >
                <t-input
                  data-test-id='basicInformation_input_SecretId'
                  value={formData.value.qcloud_secret_id}
                  onChange={(val: unknown) => (formData.value.qcloud_secret_id = val)}
                  placeholder=''
                />
              </t-form-item>,
              <t-form-item
                key='qcloud_secret_key'
                label={t('腾讯云SecretKey')}
                name='qcloud_secret_key'
                required-mark
              >
                <t-input
                  data-test-id='basicInformation_input_SecretKey'
                  placeholder=''
                  type='password'
                  value={formData.value.qcloud_secret_key}
                  onChange={(val: unknown) => (formData.value.qcloud_secret_key = val)}
                />
              </t-form-item>,
              <t-form-item
                key='qcloud_cos_bucket'
                label={t('腾讯云Cos桶名称')}
                name='qcloud_cos_bucket'
                required-mark
              >
                <t-input
                  data-test-id='basicInformation_input_cosBucket'
                  value={formData.value.qcloud_cos_bucket}
                  onChange={(val: unknown) => (formData.value.qcloud_cos_bucket = val)}
                  placeholder=''
                />
              </t-form-item>,
              <t-form-item
                key='qcloud_cos_region'
                label={t('腾讯云Cos区域')}
                name='qcloud_cos_region'
                required-mark
              >
                <t-input
                  data-test-id='basicInformation_input_cosRegion'
                  value={formData.value.qcloud_cos_region}
                  onChange={(val: unknown) => (formData.value.qcloud_cos_region = val)}
                  placeholder=''
                />
              </t-form-item>,
            ]}

            {/* 是否启用 */}
            <t-form-item
              class='is-enable-group'
              label={t('是否启用')}
              name='is_enable'
              required-mark
            >
              <TRadioGroup
                data-test-id='basicInformation_radio_whetherToEnable'
                value={formData.value.is_enable}
                onChange={(val: unknown) => (formData.value.is_enable = val)}
              >
                <TRadio
                  style='margin-right: 16px'
                  value={true}
                >
                  {t('是')}
                </TRadio>
                <TRadio value={false}>{t('否')}</TRadio>
              </TRadioGroup>
            </t-form-item>
          </t-form>
        </article>

        {/* 链路中转机 */}
        <article
          inert={submitLoading.value}
          class='article'
          data-test-id='extractLinkCreateBox_article_linkTransfer'
        >
          <h3 class='title'>{t('链路中转机')}</h3>
          <div class='custom-form'>
            <div class='custom-label'>{t('中转机')}</div>
            <div class='custom-content'>
              {/* 中转机主机列表 */}
              <ul
                ref={hostListRef}
                class='host-list'
              >
                {/* 表头 */}
                <li class='host-item header'>
                  <div
                    class='min-box dir-container'
                    title={t('挂载目录')}
                  >
                    {t('挂载目录')}
                  </div>
                  <div
                    class='min-box id-container'
                    title={t('主机管控区域ID')}
                  >
                    {t('主机管控区域ID')}
                  </div>
                  <div
                    class='min-box ip-container'
                    title={t('主机IP')}
                  >
                    {t('主机IP')}
                  </div>
                  <div
                    class='min-box operation-container'
                    title={t('操作')}
                  >
                    {t('操作')}
                  </div>
                </li>

                {/* 列表内容 */}
                {formData.value.hosts.map((item: any, index: number) => (
                  <li
                    key={item.keyId}
                    class='host-item'
                  >
                    <div class='min-box dir-container'>
                      <t-input
                        class='king-input'
                        value={item.target_dir}
                        onBlur={(_value: unknown, { e }: { e: FocusEvent }) => handleInputBlur(item.target_dir, e)}
                        onChange={(val: unknown) => (item.target_dir = val)}
                        placeholder=''
                      />
                    </div>
                    <div class='min-box id-container'>
                      <t-input
                        class='king-input'
                        value={item.bk_cloud_id}
                        onBlur={(_value: unknown, { e }: { e: FocusEvent }) => handleInputBlur(item.bk_cloud_id, e)}
                        onChange={(val: unknown) => (item.bk_cloud_id = val)}
                        placeholder=''
                      />
                    </div>
                    <div class='min-box ip-container'>
                      <t-input
                        class='king-input'
                        value={item.ip}
                        onBlur={(_value: unknown, { e }: { e: FocusEvent }) => handleInputBlur(item.ip, e)}
                        onChange={(val: unknown) => (item.ip = val)}
                        placeholder=''
                      />
                    </div>
                    <div class='min-box operation-container'>
                      <TButton
                        style='padding: 0'
                        disabled={formData.value.hosts.length === 1}
                        size='small'

                        onClick={() => deleteHost(index)} variant={(true) ? 'text' : ('base')}
                      >
                        {t('删除')}
                      </TButton>
                    </div>
                  </li>
                ))}
              </ul>

              {/* 添加中转机按钮 */}
              <TButton
                class='king-button'
                onClick={addHost}
              >
                {t('添加链路中转机')}
              </TButton>
            </div>
          </div>
        </article>

        {/* 提交按钮 */}
        <TButton
          style='width: 86px'
          data-test-id='basicInformation_button_submitFrom'
          theme='primary'
          disabled={basicLoading.value || submitLoading.value}
          loading={submitLoading.value}
          onClick={submitForm}
        >
          {t('提交')}
        </TButton>
      </div>
    );
  },
});
