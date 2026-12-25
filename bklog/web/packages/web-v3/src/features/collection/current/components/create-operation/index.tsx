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
import { ServicesInstance } from '@/platform/services';
import { asDictionary } from '@/shared/utils/typed-record';

import { Steps as TSteps, StepItem as TStepItem } from 'tdesign-vue-next';
import { defineAsyncComponent, defineComponent, onBeforeUnmount, onMounted, ref, computed, watch, nextTick } from 'vue';

import useLocale from '@/shared/composables/use-locale';
import { usePageChangeDetector } from '@/shared/composables/use-page-change-detector';
import { createChangeDetector } from '@/shared/lib/change-detector';
import { cloneReactiveData } from '@/shared/lib/clone-reactive-data';
import { useRoute, useRouter } from 'vue-router';
import { CollectionStepFormSkeleton } from '@/shared/ui/loading/route-view-skeleton';
import { useCollectList } from '../../hook/useCollectList';
import StepClassify from './step1-classify';
import {
  loadCollectIssuedSlider,
  loadMaskingOperation,
  loadStepBkDataCollection,
  loadStepClean,
  loadStepConfiguration,
  loadStepCustomReport,
  loadStepStorage,
  preloadCreateStepByType,
} from './preload';


import './index.scss';

const createLazyStep = (loader: () => Promise<any>) =>
  defineAsyncComponent({
    loader,
    loadingComponent: CollectionStepFormSkeleton,
    delay: 0,
  });

const CollectIssuedSlider = defineAsyncComponent(loadCollectIssuedSlider);
const V2MaskingOperation = createLazyStep(loadMaskingOperation);
const StepBkDataCollection = createLazyStep(loadStepBkDataCollection);
const StepConfiguration = createLazyStep(loadStepConfiguration);
const StepCustomReport = createLazyStep(loadStepCustomReport);
const StepClean = createLazyStep(loadStepClean);
const StepStorage = createLazyStep(loadStepStorage);

export default defineComponent({
  name: 'CreateOperation',

  setup() {
    const { t } = useLocale();
    const route = useRoute();
    const router = useRouter();
    const mainRef = ref<HTMLDivElement>();
    const DEFAULT_STEP = 1;
    const step = ref(DEFAULT_STEP);
    const typeKey = ref('linux');
    const firstStep = [{ key: 'classify', title: t('索引集分类'), icon: 1, components: StepClassify }];
    const { goListPage } = useCollectList();
    const dataConfig = ref({});
    const showCollectIssuedSlider = ref(false);
    const hasOpenedIssuedSlider = ref(false);
    const currentCollectorId = ref<number | null>(null);
    const statusMap = asDictionary({
      success: {
        value: ['SUCCESS'],
        text: t('采集下发成功'),
      },
      running: {
        value: ['PREPARE', 'RUNNING', 'UNKNOWN'],
        text: t('采集下发中...'),
      },
    });

    const stepDesc = [
      { key: 'configuration', title: t('采集配置'), icon: 2, components: StepConfiguration },
      { key: 'clean', title: t('字段清洗'), icon: 3, components: StepClean },
      { key: 'storage', title: t('存储'), icon: 4, components: StepStorage },
    ];
    /**
     * 第三方日志新建流程 （计算平台、第三方ES接入)流程
     */
    const thirdLogStep = [{ key: 'bkdata', title: t('采集配置'), icon: 2, components: StepBkDataCollection }];
    const maskingStep = [{ key: 'masking', title: t('日志脱敏'), icon: 1, components: V2MaskingOperation }];
    /**
     * 自定义日志新建流程
     */
    const customReportStep = [
      { key: 'custom-report', title: t('采集配置'), icon: 2, components: StepCustomReport },
      { key: 'storage', title: t('存储'), icon: 3, components: StepStorage },
    ];

    const currentStatus = ref({
      status: 'running',
      text: t('采集下发中...'),
    });
    /**
     * 当前采集id
     */
    const collectId = computed(() => route.params.collectorId);
    /**
     *
     */
    const isClone = computed(() => route.query.type === 'clone' && !!route.query.collectorId);
    const isMaskingRoute = computed(() => route.name === 'collectMasking' || route.query.type === 'masking');
    /**
     * 是否是编辑状态
     */
    const isEdit = computed(() => !!collectId.value);
    const isContainer = computed(() => ['container_file', 'container_stdout'].includes(typeKey.value));
    /**
     * 是否需要采集下发
     */
    const isNeedIssue = computed(() => isContainer.value || ['linux', 'winevent'].includes(typeKey.value));
    /**
     * 当前步骤流程
     * 根据不同的日志类型（第三方日志、自定义日志、标准日志）和编辑/新建模式返回对应的步骤配置
     * - 编辑模式：跳过第一步（索引集分类），步骤图标从 1 开始重新编号
     * - 新建模式：包含第一步（索引集分类），保持原有图标编号
     */
    const currentStep = computed(() => {
      if (isMaskingRoute.value) {
        return maskingStep;
      }

      // 根据日志类型选择对应的步骤配置
      const targetSteps = ['bkdata', 'es'].includes(typeKey.value)
        ? thirdLogStep // 第三方日志流程（计算平台、第三方ES接入）
        : typeKey.value === 'custom_report'
          ? customReportStep // 自定义日志流程
          : stepDesc; // 标准日志流程（主机日志等）

      // 编辑/克隆模式：跳过第一步，重新编号图标从 1 开始
      if (isEdit.value || isClone.value) {
        return targetSteps.map((item, index) => ({
          ...item,
          icon: index + 1,
        }));
      }

      // 新建模式：包含第一步（索引集分类）+ 后续步骤
      return [...firstStep, ...targetSteps];
    });

    const isShowStatusBtn = computed(() => {
      return isNeedIssue.value && step.value !== 1 && !!currentCollectorId.value;
    });

    /**
     * 步骤是否可切换
     */
    const isStepsControllable = computed(() => {
      return (
        isEdit.value &&
        !isClone.value &&
        (dataConfig.value as any).storage_cluster_id !== -1 &&
        (dataConfig.value as any).storage_cluster_id !== null
      );
    });

    const containerWidth = ref(0);
    const isFooterInline = ref(false);
    let resizeObserver: ResizeObserver | null = null;
    let observedWizardBox: HTMLElement | null = null;
    let isUnmounted = false;
    const WIZARD_FOOTER_GAP = 32;
    const WIZARD_FOOTER_HEIGHT = 48;
    const syncWizardFooter = () => {
      const root = mainRef.value;
      if (!root) {
        return;
      }
      const footer = root.querySelector('.classify-btns-fixed');
      const box = root.querySelector<HTMLElement>('.classify-main-box');
      if (resizeObserver && box !== observedWizardBox) {
        if (observedWizardBox) resizeObserver.unobserve(observedWizardBox);
        if (box) resizeObserver.observe(box);
        observedWizardBox = box;
      }
      if (!footer || !box) {
        isFooterInline.value = false;
        return;
      }
      isFooterInline.value =
        box.scrollHeight + WIZARD_FOOTER_GAP + WIZARD_FOOTER_HEIGHT <= root.clientHeight;
    };
    const pollingTimer = ref<number | null>(null);
    /** 当前步骤组件的 ref */
    const currentStepRef = ref<any>(null);
    // 自定义上报“下一步”只校验，草稿与已保存的详情分开，直到存储提交成功。
    const customReportDraft = ref<object>();
    const hasStepChanges = () => {
      const source = currentStepRef.value;
      if (customReportDraft.value || source?.isSubmitting?.()) return true;
      if (source?.hasPageChanges) return source.hasPageChanges() !== false;
      return source?.hasConfigChanged?.(true) !== false;
    };
    // 脱敏独立页由自身注册检测器；其余步骤只复用现有的变更判断。
    if (!isMaskingRoute.value) {
      const category = createChangeDetector(() => typeKey.value);
      category.captureBaseline();
      usePageChangeDetector({
        hasChanges: () => {
          const key = currentStep.value.find(item => item.icon === step.value)?.key;
          if (key === 'classify') return category.hasChanges();
          return hasStepChanges();
        },
      });
    }
    let stepRevision = 0;
    let closeStepDialog: (() => void) | undefined;

    // 在 setup 阶段就初始化 typeKey，避免 watch 导致组件重新挂载
    if (isEdit.value || isClone.value) {
      typeKey.value = (route.query.typeKey as string) || typeKey.value;
    }

    onMounted(() => {
      if (route.query.step) {
        step.value = Number(route.query.step);
      }
      if (step.value !== 1 && isEdit.value && collectId.value) {
        currentCollectorId.value = Number(collectId.value);
        getCollectStatus(Number(collectId.value));
      }
      if (mainRef.value) {
        resizeObserver = new ResizeObserver(entries => {
          const entry = entries.find(item => item.target === mainRef.value);
          if (entry) {
            containerWidth.value = entry.contentRect.width;
          }
          syncWizardFooter();
        });
        resizeObserver.observe(mainRef.value);
      }
      nextTick(syncWizardFooter);
      if (!isEdit.value && !isClone.value && !isMaskingRoute.value && step.value === 1) {
        const idlePreload = () => {
          if (!isUnmounted) {
            void preloadCreateStepByType(typeKey.value);
          }
        };
        const idleCallback = (globalThis as { requestIdleCallback?: (cb: () => void, opts?: { timeout: number }) => number })
          .requestIdleCallback;
        if (typeof idleCallback === 'function') {
          idleCallback(idlePreload, { timeout: 1500 });
        } else {
          globalThis.setTimeout(idlePreload, 300);
        }
      }
    });
    watch(step, () => {
      stepRevision++;
      currentStepRef.value = null;
      nextTick(syncWizardFooter);
    }, { flush: 'sync' });
    /**
     * 清除轮询定时器
     */
    const clearPolling = () => {
      if (pollingTimer.value) {
        clearInterval(pollingTimer.value);
        pollingTimer.value = null;
      }
    };

    onBeforeUnmount(() => {
      isUnmounted = true;
      closeStepDialog?.();
      if (resizeObserver) {
        resizeObserver.disconnect();
        resizeObserver = null;
      }
      clearPolling();
    });
    /**
     * 选择具体的索引集分类
     */
    const chooseType = (data: { value: string }) => {
      typeKey.value = data.value;
      void preloadCreateStepByType(data.value);
      router.replace({
        query: {
          ...route.query,
          typeKey: typeKey.value,
        },
      });
    };
    /**
     * 相关操作项
     */
    const handleFunction = (type: string, data?: any) => {
      const functionMap = asDictionary({
        choose: chooseType,
      });
      functionMap[type]?.(data);
    };

    const handleCancel = () => {
      goListPage();
    };

    /**
     * 获取采集状态
     */
    const getCollectStatus = (id: number, isPolling = false) => {
      ServicesInstance.collect.getCollectStatus(
        {
          query: {
            collector_id_list: id,
          },
        },
        ...(isPolling ? [{ permissionMode: 'silent' as const }] : []),
      )
        .then(res => {
          if (isUnmounted || !res.result) {
            return;
          }
          const status = res.data[0]?.status;
          const statusKey = Object.keys(statusMap).find(key => statusMap[key].value.includes(status));
          currentStatus.value = {
            status: statusKey ? statusKey : 'failed',
            text: statusKey ? statusMap[statusKey].text : t('采集下发失败'),
          };

          // 如果状态为 running，开始轮询
          if (statusKey === 'running') {
            // 如果已经有定时器在运行，先清除
            clearPolling();
            // 每 3 秒轮询一次
            if (!isUnmounted) {
              pollingTimer.value = window.setInterval(() => {
                getCollectStatus(id, true);
              }, 3000);
            }
          } else {
            // 状态不为 running 时，停止轮询
            clearPolling();
          }
        })
        .catch(() => {
          // 请求失败时也停止轮询
          clearPolling();
        });
    };
    /**
     * 初始化采集分类的类型
     * @param val
     */
    const initTypeKey = (val: boolean) => {
      if (val && route.query.typeKey) {
        // 只在 typeKey 实际变化时才更新，避免不必要的重新渲染
        const newTypeKey = route.query.typeKey as string;
        if (typeKey.value !== newTypeKey) {
          typeKey.value = newTypeKey;
        }
      }
    };
    /**
     * 跳转到接入指引
     */
    const handleOpenGuide = () => {
      const docPath = 'markdown/ZH/LogSearch/4.7/UserGuide/ProductFeatures/integrations-logs/simple_log_collection.md';
      const url = (window as any).BK_DOC_URL.replace(/\/$/, '');
      url && window.open(`${url}/${docPath}`, '_blank', 'noopener,noreferrer');
    };

    const handleStepChange = (targetStep: number) => {
      const source = currentStepRef.value;
      if (isUnmounted || closeStepDialog || !source || source.isSubmitting?.()) return;
      if (targetStep === step.value || !currentStep.value.some(item => item.icon === targetStep)) return;

      const move = () => {
        customReportDraft.value = undefined;
        step.value = targetStep;
      };
      if (!hasStepChanges()) {
        move();
        return;
      }

      // 每次确认只允许一个结果。关闭或卸载后，旧保存回调不能再推进当前向导。
      const revision = stepRevision;
      let finishSave: (() => void) | undefined;
      const finish = (proceed: boolean) => {
        if (closeStepDialog !== close) return;
        closeStepDialog = undefined;
        finishSave?.();
        if (proceed && !isUnmounted && revision === stepRevision && source === currentStepRef.value) move();
      };
      const stay = () => finish(false);
      const discard = () => finish(!finishSave);
      const save = () => {
        if (finishSave || closeStepDialog !== close) return false;
        return new Promise<void>(resolve => {
          finishSave = resolve;
          const result = source.handleSubmitSave({ action: 'saveOnly', callback: finish });
          // 清洗步骤可能先返回 Promise 再通过 callback 报告保存结果。
          Promise.resolve(result).catch(stay);
        }).catch(stay);
      };
      const close = () => {
        stay();
        dialog?.close();
      };
      closeStepDialog = close;
      // 新建/克隆不能调用编辑专用的 saveOnly；仅修改清洗样例时也没有可保存的配置。
      const canSave =
        isEdit.value && !isClone.value && !!source.handleSubmitSave &&
        (!!customReportDraft.value || source.hasConfigChanged?.() === true);
      const dialog = showConfirmation({
        title: canSave ? t('是否保存本次操作？') : t('是否放弃本次操作？'),
        okText: canSave ? t('保存') : t('丢弃'),
        cancelText: canSave ? t('丢弃') : t('取消'),
        confirmLoading: canSave,
        confirmFn: canSave ? save : discard,
        cancelFn: canSave ? discard : stay,
        closeFn: stay,
        onClose: stay,
      });
    };

    watch([() => isEdit.value, () => isClone.value], ([editVal, cloneVal]) => {
      initTypeKey(editVal || cloneVal);
    });

    return () => {
      const revision = stepRevision;
      const isCurrent = () => !isUnmounted && revision === stepRevision;
      const currentStepInfo = currentStep.value.find(item => item.icon === step.value);
      const Component = currentStepInfo?.components;
      const currentStepKey = currentStepInfo?.key;
      const stepStatusProps =
        currentStepKey === 'clean'
          ? { attrs: { collectStatus: isNeedIssue.value ? currentStatus.value.status : '' } }
          : {};
      return (
        <div
          ref={mainRef}
          class={['create-operation-main', { 'is-footer-inline': isFooterInline.value }]}
        >
          {(hasOpenedIssuedSlider.value || showCollectIssuedSlider.value) && (
            <CollectIssuedSlider
              isShow={showCollectIssuedSlider.value}
              isContainer={isContainer.value}
              status={currentStatus.value.status}
              config={dataConfig.value}
              collectorConfigId={currentCollectorId.value ?? undefined}
              onChange={value => {
                showCollectIssuedSlider.value = value;
              }}
            />
          )}
          {isShowStatusBtn.value && (
            <div
              class={`status-box ${currentStatus.value.status}`}
              onClick={() => {
                hasOpenedIssuedSlider.value = true;
                showCollectIssuedSlider.value = true;
              }}
            >
              <span class='status-icon-box' />
              {currentStatus.value.status === 'running' && <i class='bklog-icon bklog-caijixiafazhong status-icon' />}
              {currentStatus.value.status === 'success' && (
                <i class='bklog-icon bklog-circle-correct-filled status-icon' />
              )}
              {currentStatus.value.status === 'failed' && <i class='bklog-icon bklog-shanchu status-icon' />}
              <span class='status-txt'>{currentStatus.value.text}</span>
            </div>
          )}
          {!isMaskingRoute.value && (
            <div
              style={{ width: `${containerWidth.value - 60}px` }}
              class='create-step'
            >
              <div
                style={{ width: `${currentStep.value.length * 200}px` }}
                class='step-main'
              >
                <TSteps
                  class='custom-icon'
                  current={step.value}
                  readonly={!isStepsControllable.value}
                  separator='line'
                  theme='default'
                  onChange={(current: string | number) => {
                    if (isCurrent() && isStepsControllable.value) handleStepChange(Number(current));
                  }}
                >
                  {currentStep.value.map(item => (
                    <TStepItem
                      key={item.icon}
                      title={item.title}
                      value={item.icon}
                    />
                  ))}
                </TSteps>
              </div>
              <span
                class='step-tips'
                onClick={handleOpenGuide}
              >
                <i class='bklog-icon bklog-help help-icon' />
                {t('接入指引')}
              </span>
            </div>
          )}
          <Component
            {...stepStatusProps}
            ref={currentStepRef}
            onVnodeMounted={syncWizardFooter}
            configData={customReportDraft.value ?? dataConfig.value}
            scenarioId={typeKey.value}
            onCancel={() => {
              if (isCurrent() && !closeStepDialog) handleCancel();
            }}
            onHandle={handleFunction}
            isEdit={isEdit.value}
            isClone={isClone.value}
            onNext={(data: { collector_config_id?: any; }) => {
              if (!isCurrent() || closeStepDialog) return;
              if (currentStepKey === 'custom-report' && currentStepRef.value?.hasConfigChanged?.() !== false) {
                customReportDraft.value = cloneReactiveData(data);
              } else {
                dataConfig.value = data;
              }
              if (isNeedIssue.value && currentStepKey === 'configuration') {
                currentCollectorId.value = data.collector_config_id;
                currentStatus.value = {
                  status: 'running',
                  text: t('采集下发中...'),
                };
                getCollectStatus(data.collector_config_id);
              }
              step.value = step.value + 1;
            }}
            onPrev={() => {
              if (isCurrent()) handleStepChange(step.value - 1);
            }}
            onDetail={(data: { collector_config_id?: any; }) => {
              if (!isCurrent()) return;
              customReportDraft.value = undefined;
              dataConfig.value = typeKey.value === 'custom_report' ? cloneReactiveData(data) : data;
              currentCollectorId.value = data.collector_config_id;
            }}
          />
        </div>
      );
    };
  },
});
