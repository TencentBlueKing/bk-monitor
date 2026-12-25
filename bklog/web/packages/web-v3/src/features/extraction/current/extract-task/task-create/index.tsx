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
import { Alert as TAlert } from 'tdesign-vue-next';

import { Button as TButton } from 'tdesign-vue-next';
import { ServicesInstance } from '@/platform/services';
import { usePageChangeDetector } from '@/shared/composables/use-page-change-detector';
import { hasChangesSince } from '@/shared/lib/change-detector';
import { cloneReactiveData } from '@/shared/lib/clone-reactive-data';
import { asDictionary } from '@/shared/utils/typed-record';

import { defineComponent, ref, computed, onBeforeUnmount, onMounted, nextTick } from 'vue';

// #if MONITOR_APP !== 'apm' && MONITOR_APP !== 'trace'
import LogIpSelector, { toSelectorNode, toTransformNode } from '@/features/collection/ip-selector/log-ip-selector';
import useLocale from '@/shared/composables/use-locale';
import useRoute from '@/shared/composables/use-route';
import useRouter from '@/shared/composables/use-router';

import { manageDraftCacheService } from '@/platform/persistence/index';


// #else
// #code const LogIpSelector = () => null;
// #endif

import PreviewFiles from './preview-files.tsx';
import TextFilter from './text-filter.tsx';

import './index.scss';

export default defineComponent({
  emits: ["loading"],

  name: 'ExtractCreate',
  components: {
    LogIpSelector,
    TextFilter,
    PreviewFiles,
  },
  setup(_props, { emit }) {
    const store = useApplicationStore();
    const { t } = useLocale();
    const router = useRouter();
    let disposed = false;
    onBeforeUnmount(() => { disposed = true; });
    const route = useRoute();

    const showSelectDialog = ref(false);
    const ipList = ref<any[]>([]); // 下载目标（ip 列表，TOPO/SERVICE_TEMPLATE 时从 strategies 响应获取）
    const targetNodeType = ref<string>('INSTANCE'); // INSTANCE | TOPO | SERVICE_TEMPLATE
    const targetNodes = ref<any[]>([]); // TOPO/SERVICE_TEMPLATE 选中的节点
    const fileOrPath = ref(''); // 目录
    const availablePaths = ref<string[]>([]); // 目录可选列表
    const downloadFiles = ref<any[]>([]); // 下载的文件
    const remark = ref(''); // 备注
    const extractLinks = ref<any[]>([]); // 提取链路
    const linkId = ref<null | number>(null);
    const ipSelectorOriginalValue = ref<any>(null); // 编辑态ip选择器初始值
    const ipSelectNewNameList = ref<any[]>([]); // 生成新的展示所用的预览地址列表
    const isSubmitLoading = ref(false); // 提交按钮loading状态
    const showPreviewDialog = ref(false);
    const previewData = ref<any>(null);
    const previewDirection = ref('forward');

    // 组件引用
    const textFilterRef = ref<any>(null);
    const previewRef = ref<any>(null);

    const readTargets = () => ({
      targetNodeType: targetNodeType.value,
      targetNodes: targetNodes.value,
      ipList: ipList.value,
    });
    const readInputs = () => ({
      targets: readTargets(),
      fileOrPath: fileOrPath.value,
      directoryInput: previewRef.value.directoryInput,
      previewIp: previewRef.value.previewIp,
      timeRange: previewRef.value.timeRange,
      timeValue: previewRef.value.timeStringValue,
      isSearchChild: previewRef.value.isSearchChild,
      extractionDirection: previewRef.value.extractionDirection,
      filterType: textFilterRef.value.filterType,
      filterContent: textFilterRef.value.filterContent,
      remark: remark.value,
      downloadFiles: downloadFiles.value,
      linkId: linkId.value,
    });
    let baseline: ReturnType<typeof readInputs>;
    let previewBaseline: typeof baseline;
    usePageChangeDetector({ hasChanges: () => !baseline || hasChangesSince(baseline, readInputs()) });

    const selectedCount = computed(() => {
      return targetNodeType.value === 'INSTANCE' ? ipList.value.length : targetNodes.value.length;
    });

    const submitFiles = computed(() => previewRef.value?.getDownloadFiles?.() ?? downloadFiles.value);
    const canSubmit = computed(() => !(selectedCount.value > 0 && submitFiles.value.length));
    const previewHostIps = computed(
      () =>
        (previewData.value?.ip_list ?? [])
          .map((host: any) => host.ip)
          .filter((item): item is NonNullable<typeof item> => Boolean(item))
          .join(', ') || '--',
    );
    const previewFilterText = computed(() => {
      const content = previewData.value?.filter_content ?? {};
      switch (previewData.value?.filter_type) {
        case 'match_word': {
          const modes = asDictionary({ keyword_and: t('与'), keyword_or: t('或'), keyword_not: t('非') });
          return t('关键字过滤：{0}（关键字匹配模式：{1}）', [content.keyword, modes[content.keyword_type] ?? '']);
        }
        case 'match_range':
          return t('关键字范围: 从匹配{0}开始到匹配{1}之间的所有行', [content.start, content.end]);
        case 'tail_line':
          return t('最新行数：{0} 行', [content.line_num]);
        case 'line_range':
          return t('按行过滤: 从第{0}行到第{1}行', [content.start_line, content.end_line]);
        default:
          return t('不过滤');
      }
    });

    const isClone = computed(() => {
      return route.name === 'extract-clone' && !!sessionStorage.getItem('cloneData');
    });

    // ip选择器选中节点，根据 targetNodeType 返回不同结构
    const selectorNodes = computed(() => {
      if (targetNodeType.value === 'TOPO') {
        return { node_list: toSelectorNode(targetNodes.value, 'TOPO') };
      }
      if (targetNodeType.value === 'SERVICE_TEMPLATE') {
        return { service_template_list: toSelectorNode(targetNodes.value, 'SERVICE_TEMPLATE') };
      }
      return { host_list: toSelectorNode(ipList.value, 'INSTANCE') };
    });

    // 获取全局数据
    const globalsData = computed(() => store.globalsData);

    // 检查是否为克隆模式并初始化克隆数据
    const checkIsClone = async () => {
      if (isClone.value) {
        const initial = baseline;
        let cloneData = JSON.parse(sessionStorage.getItem('cloneData') || '{}');
        if (!Object.keys(cloneData).length) {
          cloneData = (await manageDraftCacheService.get('cloneData')) || {};
        }
        sessionStorage.removeItem('cloneData');
        manageDraftCacheService.remove('cloneData').catch(() => {});
        if (!previewRef.value || baseline !== initial || hasChangesSince(initial, { ...readInputs(), linkId: initial.linkId })) return;

        const cloneNodeType = cloneData.target_node_type || 'INSTANCE';
        targetNodeType.value = cloneNodeType;
        ipList.value = cloneData.ip_list ?? [];

        if (cloneData.target_nodes?.length) {
          targetNodes.value = cloneData.target_nodes;
        } else if (cloneNodeType === 'INSTANCE' && ipList.value.length) {
          targetNodes.value = ipList.value.map(item => ({
            bk_obj_id: 'host',
            bk_inst_id: item.bk_host_id,
          }));
        } else {
          targetNodes.value = [];
        }

        fileOrPath.value = cloneData.preview_directory; // 克隆目录
        textFilterRef.value?.handleClone(cloneData); // 克隆文本过滤
        remark.value = cloneData.remark; // 克隆备注
        // 获取目录下拉列表和预览地址
        initCloneDisplayName(); // 克隆时 请求displayName列表来展示预览字段
        await nextTick();
        if (!previewRef.value) return;
        const previousIps = ipList.value;
        const previousFiles = downloadFiles.value;
        const filesReady = previewRef.value.handleClone(cloneData);
        Object.assign(initial, cloneReactiveData(readInputs()), { linkId: initial.linkId });
        const pathsReady = handleCloneAvailablePaths(cloneData, initial, previousFiles);

        if (cloneNodeType === 'TOPO') {
          ipSelectorOriginalValue.value = { node_list: toSelectorNode(targetNodes.value, 'TOPO') };
        } else if (cloneNodeType === 'SERVICE_TEMPLATE') {
          ipSelectorOriginalValue.value = {
            service_template_list: toSelectorNode(targetNodes.value, 'SERVICE_TEMPLATE'),
          };
        } else {
          ipSelectorOriginalValue.value = { host_list: toSelectorNode(ipList.value, 'INSTANCE') };
        }
        // 文件和拓扑独立完成；拓扑已重置文件时，旧的文件回填不再生效。
        if (await filesReady && ipList.value === previousIps) {
          initial.downloadFiles = cloneData.file_path ?? [];
        }
        await pathsReady;
      }
    };

    // 初始化克隆模式的显示名称
    const initCloneDisplayName = () => {
      const requestIpList = ipList.value.map(item => {
        if (item?.bk_host_id) {
          return {
            host_id: item.bk_host_id,
          };
        }
        return {
          ip: item.ip ?? '',
          cloud_id: item.bk_cloud_id ?? '',
        };
      });
      ServicesInstance.extract.getIpListDisplayName({
          data: {
            host_list: requestIpList,
          },
          params: {
            bk_biz_id: store.bkBizId,
          },
        })
        .then(res => {
          initSelectNewNameList(res.data, true);
        })
        .catch(err => {
          console.warn(err);
          ipSelectNewNameList.value = [];
        });
    };

    // 获取提取链路列表
    const getExtractLinkList = () => {
      const initial = baseline;
      return ServicesInstance.extract.getExtractLinkList({
          data: { bk_biz_id: store.bkBizId },
        })
        .then(res => {
          extractLinks.value = res.data;
          if (initial !== baseline) return;
          initial.linkId = extractLinks.value[0]?.link_id ?? null;
          linkId.value ??= initial.linkId;
        })
        .catch(e => {
          console.warn(e);
        });
    };

    // 处理克隆模式的可用路径
    const handleCloneAvailablePaths = (cloneData: any, initial: typeof baseline, previousFiles: any[]) => {
      const cloneNodeType = cloneData.target_node_type || 'INSTANCE';
      const requestData: any = {
        bk_biz_id: store.bkBizId,
        target_node_type: cloneNodeType,
      };
      if (cloneData.target_nodes?.length) {
        requestData.target_nodes = cloneData.target_nodes;
      } else {
        requestData.ip_list = cloneData.ip_list;
      }
      return ServicesInstance.extract.getAvailableExplorerPath({
          data: requestData,
        })
        .then(res => {
          if (initial !== baseline || hasChangesSince(initial.targets, readTargets())) return;
          availablePaths.value = (res.data.strategies ?? []).map((item: any) => item.file_path);
          if (cloneNodeType !== 'INSTANCE' && res.data.ip_list?.length) {
            // 更新 IP 会让预览组件清空文件，不能覆盖等待期间的新选择。
            if (
              hasChangesSince(initial.previewIp, previewRef.value?.previewIp) ||
              (downloadFiles.value !== previousFiles && hasChangesSince(cloneData.file_path, downloadFiles.value))
            ) return;
            ipList.value = res.data.ip_list;
            return nextTick(() => {
              initial.targets.ipList = cloneReactiveData(ipList.value);
              initial.previewIp = cloneReactiveData(previewRef.value?.previewIp);
              initial.downloadFiles = [];
            });
          }
        })
        .catch(e => {
          console.warn(e);
        });
    };

    // 处理文件路径更新
    const handleFileOrPathUpdate = (newFileOrPath: string) => {
      fileOrPath.value = newFileOrPath;
    };

    // 根据 strategies 接口返回的 ip_list 请求 displayName 并设置预览地址列表
    const initDisplayNameFromIpList = (responseIpList: any[]) => {
      const requestIpList = responseIpList.map(item => {
        if (item?.bk_host_id) {
          return { host_id: item.bk_host_id };
        }
        return {
          ip: item.ip ?? '',
          cloud_id: item.bk_cloud_id ?? '',
        };
      });
      ServicesInstance.extract.getIpListDisplayName({
          data: { host_list: requestIpList },
          params: { bk_biz_id: store.bkBizId },
        })
        .then(res => {
          initSelectNewNameList(res.data, true);
        })
        .catch(err => {
          console.warn(err);
          ipSelectNewNameList.value = [];
        });
    };

    // 处理IP选择器确认选择，支持 INSTANCE / TOPO / SERVICE_TEMPLATE
    const handleConfirm = async (value: any) => {
      const { host_list: hostList, node_list: nodeList, service_template_list: serviceTemplateList } = value;

      let nodeType: string = 'INSTANCE';
      let rawNodes: any[] = [];
      if (nodeList?.length) {
        nodeType = 'TOPO';
        rawNodes = nodeList;
      } else if (serviceTemplateList?.length) {
        nodeType = 'SERVICE_TEMPLATE';
        rawNodes = serviceTemplateList;
      } else if (hostList?.length) {
        nodeType = 'INSTANCE';
        rawNodes = hostList;
      }

      targetNodeType.value = nodeType;

      try {
        if (nodeType === 'INSTANCE') {
          initSelectNewNameList(rawNodes);
          const newIpList = toTransformNode(rawNodes, 'INSTANCE', true);
          const newTargetNodes = newIpList.map(item => ({
            bk_obj_id: 'host',
            bk_inst_id: item.bk_host_id,
          }));
          const strategies = await ServicesInstance.extract.getAvailableExplorerPath({
            data: {
              bk_biz_id: store.bkBizId,
              ip_list: newIpList,
              target_nodes: newTargetNodes,
              target_node_type: 'INSTANCE',
            },
          });
          ipList.value = strategies.data.ip_list ?? newIpList;
          targetNodes.value = ipList.value.map(item => ({
            bk_obj_id: 'host',
            bk_inst_id: item.bk_host_id,
          }));
          availablePaths.value = (strategies.data.strategies ?? []).map((item: any) => item.file_path);
        } else {
          const newTargetNodes = toTransformNode(rawNodes, nodeType as any);
          const strategies = await ServicesInstance.extract.getAvailableExplorerPath({
            data: {
              bk_biz_id: store.bkBizId,
              target_nodes: newTargetNodes,
              target_node_type: nodeType,
            },
          });
          targetNodes.value = newTargetNodes;
          ipList.value = strategies.data.ip_list ?? [];
          availablePaths.value = (strategies.data.strategies ?? []).map((item: any) => item.file_path);
          initDisplayNameFromIpList(ipList.value);
        }
      } catch (error) {
        console.warn(error);
      }
    };

    // 初始化选择的新名称列表
    const initSelectNewNameList = (hostList: any[], newIsClone = false) => {
      if (newIsClone) {
        // 克隆 通过接口请求返回的display_name展示值
        ipSelectNewNameList.value = hostList.map(item => ({
          bk_host_id: item.bk_host_id,
          ip: item.bk_host_innerip,
          bk_cloud_id: item.bk_cloud_id,
          selectID: `${item.bk_host_id ?? ''}_${item.bk_host_innerip ?? ''}_${item.bk_cloud_id ?? ''}`, // select唯一key
          name: item.display_name,
        }));
      } else {
        // 新增 使用ip选择器里的值展示
        const priorityList = globalsData.value.host_identifier_priority ?? ['ip', 'host_name', 'ipv6'];
        ipSelectNewNameList.value = hostList.map(item => ({
          bk_host_id: item.host_id,
          ip: item.ip,
          bk_cloud_id: item.cloud_area.id,
          selectID: `${item.host_id ?? ''}_${item.ip ?? ''}_${item.cloud_area.id ?? ''}`, // select唯一key
          name: item[priorityList.find((pItem: string|number) => Boolean(item[pItem]))] ?? '',
        }));
      }
    };

    // 预览与确认共用同一份参数快照，打开弹窗不创建任务。
    const handlePreview = () => {
      if (isSubmitLoading.value || canSubmit.value) {
        return;
      }
      const requestData: any = {
        bk_biz_id: store.bkBizId,
        ip_list: ipList.value,
        target_node_type: targetNodeType.value,
        target_nodes: targetNodes.value,
        preview_directory: fileOrPath.value,
        preview_ip_list: previewRef.value?.getFindIpList(),
        preview_time_range: previewRef.value?.timeRange,
        preview_start_time: previewRef.value?.timeStringValue[0],
        preview_end_time: previewRef.value?.timeStringValue[1],
        preview_is_search_child: previewRef.value?.isSearchChild,
        file_path: submitFiles.value,
        filter_type: textFilterRef.value.filterType,
        filter_content: textFilterRef.value.filterContent,
        remark: remark.value,
        link_id: linkId.value,
      };
      previewData.value = JSON.parse(JSON.stringify(requestData));
      previewBaseline = cloneReactiveData(readInputs());
      previewDirection.value = previewRef.value?.extractionDirection ?? 'forward';
      showPreviewDialog.value = true;
    };

    const closePreview = () => {
      if (!isSubmitLoading.value) {
        showPreviewDialog.value = false;
      }
    };

    // 仅在预览弹窗确认后提交下载任务。
    const handleSubmit = () => {
      if (isSubmitLoading.value || !showPreviewDialog.value || !previewData.value) {
        return;
      }
      emit('loading', true);
      isSubmitLoading.value = true;
      ServicesInstance.extract.createDownloadTask({
          data: previewData.value,
        })
        .then(res => {
          isSubmitLoading.value = false;
          if (disposed) return;
          if (!res || res.result === false) {
            emit('loading', false);
            return;
          }
          baseline = previewBaseline;
          showPreviewDialog.value = false;
          goToHome();
        })
        .catch(err => {
          console.warn(err);
          emit('loading', false);
          isSubmitLoading.value = false;
        });
    };

    // 跳转到任务列表页面
    const goToHome = () => {
      if (disposed) return;
      router.push({
        name: 'log-extract-task',
        query: {
          spaceUid: store.spaceUid,
        },
      });
    };

    // 生命周期
    onMounted(async () => {
      baseline = cloneReactiveData(readInputs());
      await Promise.all([checkIsClone(), getExtractLinkList()]);
    });

    // 主渲染函数
    return () => (
      <div
        class='create-task-container'
        v-en-class="'en-title'"
      >
        <div class='create-task-body'>
          <section class='extract-card'>
            <h3 class='extract-card-title'>{t('提取范围')}</h3>
            <div class='row-container'>
              <div class='title'>
                {t('目标类型')}
                <span class='required'>*</span>
              </div>
              <div class='content'>
                <div class='bk-button-group target-type-group' data-bklog-button-group='connected'>
                  <TButton
                    aria-pressed={true}
                    theme='default'
                    variant='base'
                  >
                    {t('主机')}
                  </TButton>
                  <TButton disabled>{t('容器')}</TButton>
                </div>
              </div>
            </div>
            <div class='row-container'>
              <div class='title'>
                {t('提取范围')}
                <span class='required'>*</span>
              </div>
              <div class='content'>
                <div class='target-selection'>
                  <TButton
                    class='select-target-button'
                    data-test-id='addNewExtraction_button_selectTheServer'
                    theme='default'
                    icon={() => <span class={`bk-icon icon-${'plus'}`} />}
                    onClick={() => (showSelectDialog.value = true)}
                  >
                    {t('选择目标')}
                  </TButton>
                  <div class='select-text'>
                    <i18n path='已选择{0}个节点'>
                      <span class={selectedCount.value ? 'primary' : 'error'}>{selectedCount.value}</span>
                    </i18n>
                  </div>
                </div>
                <LogIpSelector
                  height={670}
                  mode='dialog'
                  originalValue={ipSelectorOriginalValue.value}
                  panelList={['staticTopo', 'dynamicTopo']}
                  showDialog={showSelectDialog.value}
                  showViewDiff={isClone.value}
                  value={selectorNodes.value}
                  allowHostListMissHostId
                  extractScene
                  keepHostFieldOutput
                  {...{
                    'onUpdate:showDialog': (val: boolean) => (showSelectDialog.value = val),
                    onChange: handleConfirm,
                  }}
                />
              </div>
            </div>
          </section>

          <section class='extract-card'>
            <h3 class='extract-card-title'>{t('日志文件')}</h3>
            <div class='row-container files-row'>
              <div class='title'>
                {t('选择文件')}
                <span class='required'>*</span>
              </div>
              <PreviewFiles
                ref={previewRef}
                availablePaths={availablePaths.value}
                downloadFiles={downloadFiles.value}
                fileOrPath={fileOrPath.value}
                ipList={ipList.value}
                ipSelectNewNameList={ipSelectNewNameList.value}
                {...{
                  'onUpdate:downloadFiles': (val: any[]) => (downloadFiles.value = val),
                  'onUpdate:fileOrPath': handleFileOrPathUpdate,
                }}
              />
            </div>
          </section>

          <section class='extract-card'>
            <h3 class='extract-card-title'>{t('提取参数')}</h3>
            <div class='row-container'>
              <div class='title'>{t('过滤模式')}</div>
              <div class='content filter-content'>
                <TextFilter ref={textFilterRef} />
              </div>
            </div>
            <div class='row-container'>
              <div class='title'>{t('提取链路')}</div>
              <div class='content extract-parameter-content'>
                <t-select
                  popupProps={{ overlayClassName: 'bklog-native-select-popup' }}
                  clearable={false}
                  data-test-id='addNewExtraction_select_selectLink'
                  value={linkId.value}
                  onChange={(val: number) => (linkId.value = val)}
                >
                  {() => extractLinks.value.map(link => (
                    <t-option
                      value={link.link_id}
                      key={link.link_id}
                      label={String(link.show_name ?? link.link_id ?? '')}
                    />
                  ))}
                </t-select>
                <div class='extract-link-tips'>
                  <span class='bk-icon icon-info-circle' />
                  {t('选择离你最近的提取链路')}
                </div>
              </div>
            </div>
            <div class='row-container'>
              <div class='title'>{t('备注')}</div>
              <div class='content extract-parameter-content'>
                <t-textarea
                  maxlength={255}
                  value={remark.value}
                  onChange={(val: string) => (remark.value = val)}
                />
              </div>
            </div>
          </section>
        </div>

        <div class='create-task-footer'>
          <TButton
            class='preview-button'
            disabled={canSubmit.value || isSubmitLoading.value}
            loading={isSubmitLoading.value}
            theme='primary'

            onClick={handlePreview} variant={(true) ? 'outline' : 'base'}
          >
            {t('预览')}
          </TButton>
          <TButton
            data-test-id='addNewExtraction_button_submitConfigure'
            disabled={canSubmit.value || isSubmitLoading.value}
            loading={isSubmitLoading.value}
            theme='primary'
            onClick={handlePreview}
          >
            {t('预览并下发')}
          </TButton>
          <TButton theme="default"
            class='cancel-button'
            data-test-id='addNewExtraction_button_cancel'
            onClick={goToHome}
          >
            {t('取消')}
          </TButton>
        </div>
        <t-dialog
          v-slots={{
            footer: () => (
              <div class='extract-preview-footer'>
                <TButton
                  class='confirm-extract-button'
                  disabled={isSubmitLoading.value}
                  loading={isSubmitLoading.value}
                  theme='primary'
                  onClick={handleSubmit}
                >
                  {t('确认下发')}
                </TButton>
                <TButton
                  class='modify-extract-button'
                  disabled={isSubmitLoading.value}
                  onClick={closePreview}
                >
                  {t('返回修改')}
                </TButton>
              </div>
            ),
          }}
          closeOnOverlayClick={false}
          closeOnEscKeydown={!isSubmitLoading.value}
          closeBtn={!isSubmitLoading.value}
          dialogClassName={'extract-task-preview-dialog'}
          width={640}
          attach={'body'}
          visible={showPreviewDialog.value}
          header={t('预览')}
          onClose={async () => { if (await (() => !isSubmitLoading.value)() === false) return; ((value: boolean) => !value && closePreview())(false); (closePreview)(); }}
        >
          {previewData.value && (
            <div class='extract-preview-content'>
              <TAlert
                v-slots={{
                  message: () => (
                    <>
                      <span class='bk-icon icon-exclamation-circle' />
                      <div>
                        {t('风险提示：')}
                        <ul>
                          <li>{t('本次任务会从已授权的主机中临时提取日志，并生成有时效的下载链接')}</li>
                          <li>{t('请确认目标范围、文件范围和过滤条件符合授权用途')}</li>
                          <li>{t('下载链接过期后需要重新下发或重新生成')}</li>
                        </ul>
                      </div>
                    </>
                  ),
                }}
                class='extract-preview-risk'
                icon={(false) ? undefined : () => null}
                theme={'warning'} data-v2-display='alert'
              ></TAlert>
              <dl
                class='extract-preview-details'
                v-en-class="'en-title'"
              >
                <div class='extract-preview-row'>
                  <dt>{t('目标类型')}</dt>
                  <dd>{t('主机')}</dd>
                </div>
                <div class='extract-preview-row'>
                  <dt>{t('目标范围')}</dt>
                  <dd>
                    <div class='extract-preview-hosts'>
                      <div class='extract-preview-host'>
                        <span class='extract-preview-host-key'>
                          {t('主机IP')}
                          <span> = </span>
                        </span>
                        <span class='extract-preview-host-value'>{previewHostIps.value}</span>
                      </div>
                    </div>
                  </dd>
                </div>
                <div class='extract-preview-row'>
                  <dt>{t('命中目标')}</dt>
                  <dd>
                    <i18n path='{0} 个授权内主机'>
                      <span class='extract-preview-count'>{previewData.value.ip_list.length}</span>
                    </i18n>
                  </dd>
                </div>
                <div class='extract-preview-row'>
                  <dt>{t('文件范围')}</dt>
                  <dd>{previewData.value.preview_directory}</dd>
                </div>
                <div class='extract-preview-row'>
                  <dt>{t('提取方向')}</dt>
                  <dd>{previewDirection.value === 'reverse' ? t('反向提取') : t('正向提取')}</dd>
                </div>
                <div class='extract-preview-row'>
                  <dt>{previewDirection.value === 'reverse' ? t('提取文件') : t('已选文件')}</dt>
                  <dd>
                    <i18n path='{0} 个文件'>
                      <span class='extract-preview-count'>{previewData.value.file_path.length}</span>
                    </i18n>
                  </dd>
                </div>
                <div class='extract-preview-row'>
                  <dt>{t('文本过滤')}</dt>
                  <dd class='extract-preview-filter'>{previewFilterText.value}</dd>
                </div>
              </dl>
            </div>
          )}
        </t-dialog>
      </div>
    );
  },
});
