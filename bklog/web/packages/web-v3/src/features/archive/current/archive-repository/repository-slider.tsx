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


import { showConfirmation } from '@/shared/ui/dialog/show-confirmation';
import { assertValidForm } from '@/shared/ui/form/validate';
import EmptyStatus from '@/shared/ui/empty-status/index.vue';
import { renderDrawerFormSkeleton } from '@/shared/ui/loading/drawer-skeleton';
import { useApplicationStore } from '@/app/state/domains/application-store';
import { Alert as TAlert } from 'tdesign-vue-next';

import { Switch as TSwitch } from 'tdesign-vue-next';

import { MessagePlugin as TDesignMessage, Button as TButton } from 'tdesign-vue-next';
import { ServicesInstance } from '@/platform/services';
import nativeAsset0 from '@/shared/assets/images/hdfs.png';
import nativeAsset1 from '@/shared/assets/images/fs.png';
import nativeAsset2 from '@/shared/assets/images/cos.png';

import { defineComponent, ref, reactive, computed, watch } from 'vue';

import * as authorityMap from '@/shared/lib/authority-map';
import { requestPermission } from '@/shared/lib/permission-actions';
import { createChangeDetector } from '@/shared/lib/change-detector';
import useLocale from '@/shared/composables/use-locale';





import './repository-slider.scss';

// 添加类型声明

// 配置表单初始化函数 HDFS
const hdfsConfigForm = () => ({
  uri: '',
  path: '',
  isSecurity: false,
  compress: true,
  security: {
    principal: '',
  },
});

// 配置表单初始化函数 COS
const cosConfigForm = () => ({
  app_id: '',
  access_key_id: '',
  access_key_secret: '',
  bucket: '',
  region: '',
  base_path: '',
  compress: true,
});

// 配置表单初始化函数 FS
const fsConfigForm = () => ({
  location: '',
});

export default defineComponent({
  name: 'RepositorySlider',
  props: {
    showSlider: {
      type: Boolean,
      default: false,
    },
    editClusterId: {
      type: Number,
      default: null,
    },
    onHandleCancelSlider: { type: Function },
    onHandleUpdatedTable: { type: Function },
  },
  emits: ['handleCancelSlider', 'handleUpdatedTable'],

  setup(props, { emit }) {
    const store = useApplicationStore();
    const { t } = useLocale();

    const confirmLoading = ref(false); // 确认按钮加载状态
    const sliderLoading = ref(false);
    const clusterListFailed = ref(false);
    let clusterListRequest = 0;
    const esClusterSource = ref(''); // ES集群来源
    const esClusterList = ref<any[]>([]); // ES集群列表
    const validateForm = ref<any>(null); // 表单验证引用

    // 仓库类型配置
    const repository = ref([
      { id: 'hdfs', name: 'HDFS', image: nativeAsset0 },
      { id: 'fs', name: t('共享目录'), image: nativeAsset1 },
      { id: 'cos', name: 'COS', image: nativeAsset2 },
    ]);

    // 表单数据
    const formData = reactive({
      cluster_id: '',
      snapshot_repository_name: '',
      es_config: {
        type: 'hdfs',
      },
      cosFormData: cosConfigForm(),
      hdfsFormData: hdfsConfigForm(),
      fsFormData: fsConfigForm(),
    });
    const detector = createChangeDetector(() => ({
      ...formData,
      cluster_id: formData.cluster_id ?? '',
    }));

    // 获取业务ID和编辑状态
    const bkBizId = computed(() => store.bkBizId);
    const isEdit = computed(() => props.editClusterId !== null);

    // 必填规则抽离
    const requiredRules = {
      required: true,
      trigger: 'blur',
    };

    // 表单验证规则
    const basicRules = reactive({
      cluster_id: [{ required: true, trigger: 'change' }],
      snapshot_repository_name: [
        requiredRules,
        {
          pattern: /^[A-Za-z0-9_]+$/,
          trigger: 'blur',
        },
      ],
      path: [requiredRules],
      uri: [requiredRules],
      principal: [
        {
          validator: () => {
            const { isSecurity, security } = formData.hdfsFormData;
            if (isSecurity && security.principal.trim() === '') {
              return false;
            }
            return true;
          },
          trigger: 'blur',
        },
      ],
      location: [requiredRules],
      base_path: [requiredRules],
      region: [requiredRules],
      access_key_id: [requiredRules],
      access_key_secret: [requiredRules],
      app_id: [requiredRules],
      bucket: [requiredRules],
    });

    // 获取ES集群列表
    const getEsClusterList = async () => {
      const request = ++clusterListRequest;
      detector.reset();
      sliderLoading.value = true;
      clusterListFailed.value = false;
      esClusterList.value = [];
      try {
        const res = await ServicesInstance.source.getEsList({
          query: {
            bk_biz_id: bkBizId.value,
            enable_archive: 1,
          },
        });
        if (request === clusterListRequest) {
          esClusterList.value = res.data ?? [];
          detector.captureBaseline();
        }
      } catch {
        if (request === clusterListRequest) {
          clusterListFailed.value = true;
        }
      } finally {
        if (request === clusterListRequest) {
          sliderLoading.value = false;
        }
      }
    };

    // 集群变更处理
    const handleChangeCluster = (_value: string) => {
      // const curCluster = esClusterList.value.find(cluster => cluster.cluster_config.cluster_id === value);
      // esClusterSource.value = curCluster?.source_name || '';
    };

    // 取消操作/关闭侧滑弹窗
    const handleCancel = () => {
      if (!detector.hasChanges()) {
        emit('handleCancelSlider');
        return;
      }
      showConfirmation({
        title: t('确认离开当前页？'),
        subTitle: t('离开将会导致未保存信息丢失'),
        okText: t('离开'),
        cancelText: t('取消'),
        confirmFn: () => emit('handleCancelSlider'),
      });
    };

    // 切换仓库类型
    const changeRepository = (card: any) => {
      if (formData.es_config.type !== card.id) {
        validateForm.value?.clearValidate();
        formData.es_config.type = card.id;
      }
    };

    // 初始化侧滑表单数据
    const initSidebarFormData = () => {
      // 重置表单数据
      Object.assign(formData, {
        cluster_id: '',
        snapshot_repository_name: '',
        es_config: { type: 'hdfs' },
        cosFormData: cosConfigForm(),
        hdfsFormData: hdfsConfigForm(),
        fsFormData: fsConfigForm(),
      });
    };

    // 确认提交表单逻辑
    const handleConfirm = async () => {
      if (sliderLoading.value || confirmLoading.value || !validateForm.value) return;
      confirmLoading.value = true;
      try {
        // 验证表单
        await assertValidForm(validateForm.value);
        const url = ServicesInstance.archive.createRepository;

        // 解构表单数据
        const {
          cluster_id,
          snapshot_repository_name: snapshotRepositoryName,
          es_config: esConfig,
          hdfsFormData,
          fsFormData,
          cosFormData,
        } = formData;

        // 组装提交参数
        const paramsData: any = {
          cluster_id,
          snapshot_repository_name: snapshotRepositoryName,
          alias: snapshotRepositoryName,
          es_config: {
            type: esConfig.type,
          },
          bk_biz_id: bkBizId.value,
        };

        // 根据仓库类型添加不同的配置参数
        if (esConfig.type === 'hdfs') {
          const { uri, path, isSecurity, security, compress } = hdfsFormData;
          const principal = isSecurity ? security.principal : undefined;
          paramsData.es_config.settings = {
            uri,
            path,
            compress,
            'security.principal': principal,
          };
        }
        if (esConfig.type === 'fs') {
          paramsData.es_config.settings = { ...fsFormData };
        }
        if (esConfig.type === 'cos') {
          paramsData.es_config.settings = { ...cosFormData };
        }

        // 调用接口提交数据
        await url({
          data: paramsData,
        });

        // 提示保存成功
        TDesignMessage("success", { content: t('保存成功'), duration: 1500 });

        // 通知父组件刷新列表
        emit('handleUpdatedTable');
      } catch (error) {
        // 捕获异常并输出
        console.warn('提交失败:', error);
      } finally {
        // 关闭加载状态
        confirmLoading.value = false;
      }
    };

    // ES集群管理权限申请
    const applyProjectAccess = async (option: any) => {
      try {
        // 手动关闭下拉
        const event = new Event('click');
        document.dispatchEvent(event);

        const paramData = {
          action_ids: [authorityMap.MANAGE_ES_SOURCE_AUTH],
          resources: [
            {
              type: 'es_source',
              id: option.cluster_config.cluster_id,
            },
          ],
        };
        await requestPermission(store, paramData, 'link');
      } catch (error) {
        console.warn('权限申请失败:', error);
      }
    };

    // 监听showSlider变化
    watch(
      () => props.showSlider,
      val => {
        if (val) {
          getEsClusterList();
          initSidebarFormData();
        } else {
          clusterListRequest += 1;
          sliderLoading.value = false;
          initSidebarFormData();
        }
      },
      { immediate: true },
    );

    // 渲染ES集群选项
    const renderEsClusterOptions = () => {
      return esClusterList.value.map(option => (
        <t-option
          value={option.storage_cluster_id}
          key={option.storage_cluster_id}
          disabled={!option.permission?.[authorityMap.MANAGE_ES_SOURCE_AUTH]}
          label={String(option.storage_display_name ?? option.storage_cluster_id ?? '')}
        >
          {option.permission?.[authorityMap.MANAGE_ES_SOURCE_AUTH] ? (
            <div
              class='option-slot-container'
              v-log-overflow-tips
            >
              <span>{option.storage_display_name}</span>
            </div>
          ) : (
            <div
              class='option-slot-container no-authority'
              onClick={(e: Event) => e.stopPropagation()}
            >
              <span class='text'>
                <span>{option.storage_display_name}</span>
              </span>
              <span
                class='apply-text'
                onClick={() => applyProjectAccess(option)}
              >
                {t('申请权限')}
              </span>
            </div>
          )}
        </t-option>
      ));
    };

    // 渲染仓库类型卡片
    const renderRepositoryCards = () => {
      return repository.value.map(card => (
        <div
          key={card.name}
          class={{
            'repository-card': true,
            'is-active': formData.es_config.type === card.id,
          }}
          data-test-id={`addNewStorehouse_div_${card.id}`}
          onClick={() => changeRepository(card)}
        >
          <span class='repository-name'>{card.name}</span>
          <img
            class='card-image'
            alt={card.name}
            src={card.image}
          />
        </div>
      ));
    };

    // 渲染HDFS配置
    const renderHdfsConfig = () => {
      if (formData.es_config.type !== 'hdfs') {
        return null;
      }

      return (
        <div key='hdfs'>
          <t-form-item
            label={t('归档目录')}
            name='hdfsFormData.path'
            rules={basicRules.path}
            required-mark
          >
            <t-input
              data-test-id='addNewStorehouse_input_archiveCatalog'
              value={formData.hdfsFormData.path}
              onChange={(val: string) => (formData.hdfsFormData.path = val)}
              placeholder=''
            />
          </t-form-item>
          <t-form-item
            label={t('HDFS地址')}
            name='hdfsFormData.uri'
            rules={basicRules.uri}
            required-mark
          >
            <t-input
              data-test-id='addNewStorehouse_input_HDFSurl'
              value={formData.hdfsFormData.uri}
              onChange={(val: string) => (formData.hdfsFormData.uri = val)}
              placeholder=''
            />
          </t-form-item>
          <t-form-item
            label='Principal'
            name='hdfsFormData.security.principal'
            rules={basicRules.principal}
            required-mark
          >
            <div class='principal-item'>
              <TSwitch
                size='large'

                value={formData.hdfsFormData.isSecurity}
                onChange={(value) => { if (typeof value === 'boolean') ((val: boolean) => (formData.hdfsFormData.isSecurity = val))(value); }}
              />
              <t-input
                data-test-id='addNewStorehouse_input_principal'
                value={formData.hdfsFormData.security.principal}
                onChange={(val: string) => (formData.hdfsFormData.security.principal = val)}
                placeholder=''
              />
            </div>
          </t-form-item>
        </div>
      );
    };

    // 渲染FS配置
    const renderFsConfig = () => {
      if (formData.es_config.type !== 'fs') {
        return null;
      }

      return (
        <div key='fs'>
          <t-form-item
            data-test-id='addNewStorehouse_input_archiveCatalog'
            label={t('归档目录')}
            name='fsFormData.location'
            rules={basicRules.location}
            required-mark
          >
            <t-input
              value={formData.fsFormData.location}
              onChange={(val: string) => (formData.fsFormData.location = val)}
              placeholder=''
            />
          </t-form-item>
        </div>
      );
    };

    // 渲染COS配置
    const renderCosConfig = () => {
      if (formData.es_config.type !== 'cos') {
        return null;
      }

      return (
        <div key='cos'>
          <t-form-item
            label={t('归档目录')}
            name='cosFormData.base_path'
            rules={basicRules.base_path}
            required-mark
          >
            <t-input
              data-test-id='addNewStorehouse_input_archiveCatalog'
              value={formData.cosFormData.base_path}
              onChange={(val: string) => (formData.cosFormData.base_path = val)}
              placeholder=''
            />
          </t-form-item>
          <t-form-item
            label={t('区域')}
            name='cosFormData.region'
            rules={basicRules.region}
            required-mark
          >
            <t-input
              data-test-id='addNewStorehouse_input_region'
              value={formData.cosFormData.region}
              onChange={(val: string) => (formData.cosFormData.region = val)}
              placeholder=''
            />
          </t-form-item>
          <t-form-item
            label='Secretld'
            name='cosFormData.access_key_id'
            rules={basicRules.access_key_id}
            required-mark
          >
            <t-input
              data-test-id='addNewStorehouse_input_Secretld'
              value={formData.cosFormData.access_key_id}
              onChange={(val: string) => (formData.cosFormData.access_key_id = val)}
              placeholder=''
            />
          </t-form-item>
          <t-form-item
            label='SecretKey'
            name='cosFormData.access_key_secret'
            rules={basicRules.access_key_secret}
            required-mark
          >
            <t-input
              data-test-id='addNewStorehouse_input_SecretKey'
              placeholder=''
              type='password'
              value={formData.cosFormData.access_key_secret}
              onChange={(val: string) => (formData.cosFormData.access_key_secret = val)}
            />
          </t-form-item>
          <t-form-item
            label='APPID'
            name='cosFormData.app_id'
            rules={basicRules.app_id}
            required-mark
          >
            <t-input
              data-test-id='addNewStorehouse_input_APPID'
              value={formData.cosFormData.app_id}
              onChange={(val: string) => (formData.cosFormData.app_id = val)}
              placeholder=''
            />
          </t-form-item>
          <t-form-item
            label={t('Bucket名字')}
            name='cosFormData.bucket'
            rules={basicRules.bucket}
            required-mark
          >
            <t-input
              data-test-id='addNewStorehouse_input_BucketName'
              value={formData.cosFormData.bucket}
              onChange={(val: string) => (formData.cosFormData.bucket = val)}
              placeholder=''
            />
          </t-form-item>
        </div>
      );
    };

    // 渲染配置说明
    const renderConfigAlert = () => {
      // 根据不同的仓库类型定义不同的配置说明
      const alertContent = () => {
        if (formData.es_config.type === 'hdfs') {
          return (
            <div>
              <p>{t('1. 用户需要在hdfs设置的kerberos中创建给es使用的principal, 然后导出对应的keytab文件')}</p>
              <p>{t('2. 将keytab放es每个节点对应的目录中去')}</p>
            </div>
          );
        }
        if (formData.es_config.type === 'fs') {
          return <p>{t('本地目录配置说明')}</p>;
        }
        if (formData.es_config.type === 'cos') {
          return <p>{t('COS的自动创建和关联，只能用于腾讯云')}</p>;
        }
        return null;
      };

      return (
        <TAlert
          v-slots={{
            message: () => (
              <>
                <div class='repository-alert'>{alertContent()}</div>
              </>
            ),
          }}
          theme={'info'} data-v2-display='alert'
        ></TAlert>
      );
    };

    // 侧滑组件主渲染
    return () => (
      <div
        class='repository-slider-container'
        data-test-id='archive_div_addNewStorehouse'
      >
        <t-drawer
          v-slots={{
            body: () => (props.showSlider) ? (
              <>
                <div
                  class='repository-slider-content'
                  aria-busy={sliderLoading.value}
                  v-loading={{ loading: sliderLoading.value, indicator: renderDrawerFormSkeleton }}
                >
                  {!sliderLoading.value && clusterListFailed.value && (
                    <div class='bklog-table-empty-region'>
                      <EmptyStatus
                        emptyType='500'
                        showOperation
                        onOperation={getEsClusterList}
                      />
                    </div>
                  )}
                  {!sliderLoading.value && !clusterListFailed.value && (
                    <t-form required-mark-position='right'
                      ref={validateForm}
                      class='king-form bklog-form--drawer-compact'
                      label-align='top'
                      label-width={150}
                      {...{
                        ...{
                          data: formData,
                          rules: basicRules,
                        },
                      }}
                    >
                      {/* 基础信息标题 */}
                      <h3 class='form-title'>{t('基础信息')}</h3>
                      {/* ES集群选择 */}
                      <t-form-item
                        class='es-cluster-item'
                        label={t('ES集群')}
                        name='cluster_id'
                        rules={basicRules.cluster_id}
                        required-mark
                      >
                        <t-select
                          clearable
                          popupProps={{ overlayClassName: 'bklog-native-select-popup' }}
                          data-test-id='addNewStorehouse_select_selectEsCluster'
                          value={formData.cluster_id}
                          filterable
                          onChange={(val: string) => {
                            formData.cluster_id = val;
                            handleChangeCluster(val);
                          }}
                        >
                          {renderEsClusterOptions}
                        </t-select>
                        {/* 显示ES集群来源 */}
                        {esClusterSource.value && (
                          <p class='es-source'>
                            <span>{t('来源')}：</span>
                            <span>{esClusterSource.value}</span>
                          </p>
                        )}
                      </t-form-item>

                      {/* 仓库类型选择 */}
                      <h3 class='form-title'>{t('配置')}</h3>
                      <t-form-item
                        class='repository-item'
                        label={t('类型')}
                        required-mark
                      >
                        {renderRepositoryCards()}
                      </t-form-item>

                      {/* 配置说明提示 */}
                      {renderConfigAlert()}

                      {/* 仓库名称输入 */}
                      <t-form-item
                        label={t('仓库名称')}
                        name='snapshot_repository_name'
                        required-mark
                      >
                        <t-input
                          data-test-id='addNewStorehouse_input_repoName'
                          placeholder={t('只能输入英文、数字或者下划线')}
                          value={formData.snapshot_repository_name}
                          onChange={(val: string) => (formData.snapshot_repository_name = val)}
                        />
                      </t-form-item>

                      {/* 根据仓库类型动态渲染配置表单 */}
                      {renderHdfsConfig()}
                      {renderFsConfig()}
                      {renderCosConfig()}

                      {/* 提交/取消按钮 */}
                      <t-form-item required-mark={false} style='margin-top: 40px'>
                        <TButton
                          class='king-button mr10'
                          data-test-id='addNewStorehouse_button_submit'
                          loading={confirmLoading.value}
                          disabled={confirmLoading.value}
                          theme='primary'
                          onClick={handleConfirm}
                        >
                          {t('提交')}
                        </TButton>
                        <TButton theme="default"
                          data-test-id='addNewStorehouse_button_cancel'
                          onClick={handleCancel}
                        >
                          {t('取消')}
                        </TButton>
                      </t-form-item>
                    </t-form>
                  )}
                </div>
              </>
            ) : null,
          }}
          size={'min(676px, 100vw)'}
          drawerClassName={'bklog-compat-drawer'}
          closeOnOverlayClick={true}
          showOverlay={true}
          closeOnEscKeydown={true}
          footer={false}
          attach={'body'}
          visible={props.showSlider}
          header={isEdit.value ? t('编辑归档仓库') : t('新建归档仓库')}
          onClose={() => { (handleCancel)(); }}
        ></t-drawer>
      </div>
    );
  },
});
