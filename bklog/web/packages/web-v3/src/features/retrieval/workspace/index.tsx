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


import { useRetrieveStore } from '@/app/state/domains/retrieve-store';
import { useApplicationStore } from '@/app/state/domains/application-store';


import { computed, defineComponent, markRaw, shallowRef, nextTick, onBeforeUnmount, ref, watch } from 'vue';

import useLocale from '@/shared/composables/use-locale';
import EmptyStatus from '@/shared/ui/empty-status/index.vue';
import LogResultException from '@/features/retrieval/workbench/search-result-panel/log-result/log-result-exception';
import { renderLogTableSkeleton } from '@/shared/ui/loading/list-skeleton';


import { BK_LOG_STORAGE } from '../../../app/state/store.type.ts';
import V3Container from './container/index';
import V3Collection from './favorite/index';
import SceneFilter from './search-bar/scene-filter/index';
import V3Searchbar from './search-bar/index';
import V3SearchResult from './search-result/index';
import V3Toolbar from './toolbar/index';
import useAppInit from './use-app-init';
import { resolveSceneEmptyView } from './scene-empty-view';
import { requestRetrieveShellSettle } from '@/app/bootstrap/shell-gate';
import RetrieveHelper, { RetrieveEvent } from '@/features/retrieval/retrieve-helper';

import './global-en.scss';
import './index.scss';
import './media.scss';
import './segment-pop.scss';

export default defineComponent({
  name: 'RetrieveV3',
  setup() {
    const store = useApplicationStore();
    const { t } = useLocale();
    const aiAssitantRef = RetrieveHelper.aiAssitantHelper.getAiAssitantInstance();
    const aiComponent = shallowRef<typeof import('@/shared/global/ai-assitant/index').default | null>(null);
    let aiLoadPromise: Promise<void> | undefined;
    let aiDisposed = false;
    const releaseAiLoader = RetrieveHelper.aiAssitantHelper.setAiAssitantLoader(() => {
      if (aiAssitantRef.value) return Promise.resolve();
      return aiLoadPromise ??= import('@/shared/global/ai-assitant/index').then(async module => {
        if (aiDisposed) return;
        aiComponent.value = markRaw(module.default);
        await nextTick();
      }).catch(error => {
        aiLoadPromise = undefined;
        throw error;
      });
    });
    let aiPreloadCancel: (() => void) | undefined;
    const scheduleAiPreload = () => {
      if (aiDisposed || aiComponent.value || aiPreloadCancel || !store.features.isAiAssistantActive) {
        return;
      }
      const runPreload = () => {
        aiPreloadCancel = undefined;
        if (!aiDisposed && store.features.isAiAssistantActive) {
          RetrieveHelper.aiAssitantHelper.preloadAiAssitant();
        }
      };
      if (typeof window !== 'undefined' && typeof window.requestIdleCallback === 'function') {
        const idleId = window.requestIdleCallback(runPreload, { timeout: 2000 });
        aiPreloadCancel = () => window.cancelIdleCallback?.(idleId);
      } else {
        const timer = setTimeout(runPreload, 1500);
        aiPreloadCancel = () => clearTimeout(timer);
      }
    };
    watch(
      () => store.features.isAiAssistantActive,
      active => {
        if (active) {
          scheduleAiPreload();
        }
      },
      { immediate: true },
    );
    onBeforeUnmount(() => {
      aiDisposed = true;
      aiPreloadCancel?.();
      aiPreloadCancel = undefined;
      releaseAiLoader();
    });


    const { isSearchContextStickyTop, isSearchResultStickyTop, stickyStyle, contentStyle, isPreApiLoaded } =
      useAppInit();
    let shellSettled = false;
    const releaseRetrieveShell = () => {
      if (shellSettled) {
        return;
      }
      shellSettled = true;
      requestRetrieveShellSettle();
    };
    // Retained host compatibility signals; not first-render readiness conditions.
    useRetrieveStore().updateResultShellReady(false);
    useRetrieveStore().updateTrendShellPending(true);

    const isStartTextEllipsis = computed(() => store.storage[BK_LOG_STORAGE.TEXT_ELLIPSIS_DIR] === 'start');
    const isSceneMode = computed(() => store.isSceneMode);
    const isSceneFilterEmpty = computed(() => store.isSceneFilterEmpty);
    const isSceneLoading = computed(
      () => store.indexFieldInfo.is_loading || store.indexSetQueryResult.is_loading,
    );

    // 追踪字段列表是否完成过至少一次请求（is_loading 从 true → false）
    const isFieldListFetched = ref(false);
    watch(
      () => store.indexFieldInfo.is_loading,
      (loading, prevLoading) => {
        if (prevLoading && !loading && (!isSceneMode.value || !isSceneFilterEmpty.value)) {
          isFieldListFetched.value = true;
        }
      },
    );
    // 场景过滤条件清空回到「当前日志未过滤」后，复位已拉取状态，避免再次添加条件未查询前闪回旧空态/结果
    watch(isSceneFilterEmpty, empty => {
      if (empty) {
        isFieldListFetched.value = false;
      }
    });
    // 切换检索模式或场景时，重置字段列表获取状态
    watch(
      () => store.indexItem.retrieve_type,
      () => {
        isFieldListFetched.value = false;
      },
    );
    watch(
      () => store.indexItem.scene_active,
      () => {
        isFieldListFetched.value = false;
      },
    );
    // 切业务后旧业务字段态失效，必须回到「未过滤」空态，不能沿用 isFieldListFetched
    watch(
      () => store.spaceUid,
      () => {
        isFieldListFetched.value = false;
      },
    );

    // 字段列表已请求完成但返回为空
    const isFieldListEmpty = computed(() => isFieldListFetched.value && store.rawFieldList.length === 0);

    const sceneEmptyView = computed(() =>
      resolveSceneEmptyView({
        isSceneMode: isSceneMode.value,
        isSceneFilterEmpty: isSceneFilterEmpty.value,
        isFieldListFetched: isFieldListFetched.value,
        isFieldListEmpty: isFieldListEmpty.value,
        hasFieldRequestError: Boolean(store.apiErrorInfo['retrieve/getSceneFields']),
        isSceneLoading: isSceneLoading.value,
      }),
    );

    // 场景化模式下：未过滤 / 字段未就绪 / 字段为空时隐藏检索结果（含趋势图）
    const hideSearchResult = computed(() => sceneEmptyView.value.hideSearchResult);

    /**
     * 场景结果区从隐藏变为显示时，补发趋势图刷新。
     * 场景化首屏常在 SearchResult 挂载前就触发过 TREND_GRAPH_SEARCH，事件会被吞掉。
     */
    watch(hideSearchResult, (hidden, prevHidden) => {
      if (prevHidden && !hidden) {
        nextTick(() => {
          RetrieveHelper.fire(RetrieveEvent.TREND_GRAPH_SEARCH);
        });
      }
    });

    /**
     * AI 助手关闭
     */
    const handleAiClose = () => {
      RetrieveHelper.fire(RetrieveEvent.AI_CLOSE);
    };

    /**
     * 渲染 AI 助手
     * @returns
     */
    const renderAiAssitant = () => {
      if (!store.features.isAiAssistantActive || !aiComponent.value) {
        return null;
      }

      const AiAssitant = aiComponent.value;
      return (
        <AiAssitant
          ref={aiAssitantRef}
          onClose={handleAiClose}
        ></AiAssitant>
      );
    };

    /**
     * 渲染结果内容
     * @returns
     */
    const renderSearchBar = () => {
      const stickyClass = {
        'is-sticky-top': isSearchContextStickyTop.value,
        'is-sticky-top-result': isSearchResultStickyTop.value,
      };

      if (isSceneMode.value) {
        return <SceneFilter isSticky={isSearchContextStickyTop.value} />;
      }

      return <V3Searchbar class={stickyClass} />;
    };

    const renderSceneEmptyDetail = () => {
      const text = t(
        '场景化检索默认搜索全量日志，为保证检索体验及集群稳定性，请通过顶部标签过滤数据后查看日志。可随时修改标签过滤内容',
      );
      const marks = ['稳定性，', 'stability, '];
      for (const mark of marks) {
        const idx = text.indexOf(mark);
        if (idx >= 0) {
          return [text.slice(0, idx + mark.length), <br />, text.slice(idx + mark.length)];
        }
      }
      return text;
    };

    /**
     * 渲染场景化检索空状态提示
     */
    const renderSceneEmptyTip = () => (
      <div class='scene-empty-tip'>
        <EmptyStatus
          class='exception-wrap-item'
          emptyType='search-empty'
          showText={false}
          scene='part'
        >
          <h1 class='scene-empty-tip-title'>{t('当前日志未过滤')}</h1>
          <div class='scene-empty-tip-desc'>{t('请先按照标签过滤日志范围后，再进行日志检索')}</div>
          <div class='scene-empty-tip-detail'>{renderSceneEmptyDetail()}</div>
        </EmptyStatus>
      </div>
    );

    /**
     * 渲染字段列表为空时的提示（未匹配到索引集）
     */
    const renderFieldEmptyTip = () => (
      <div class='scene-empty-tip'>
        <EmptyStatus
          class='exception-wrap-item'
          emptyType='search-empty'
          showText={false}
          scene='part'
        >
          <h1 class='scene-empty-tip-title'>{t('未匹配到索引集')}</h1>
          <div class='scene-empty-tip-desc'>{t('根据过滤条件未匹配到索引集，请修改过滤条件')}</div>
          <div class='scene-empty-tip-detail'>
            {t('若仍无结果返回，可点击联系')}
            <a
              class='segment-span-tag'
              href={'wxwork://message/?username=BK助手'}
            >
              {t('BK助手')}
            </a>
          </div>
        </EmptyStatus>
      </div>
    );

    // Hand over after modules and their local skeletons commit; never wait for results.
    let shellDisposed = false;
    watch(isPreApiLoaded, async loaded => {
      if (!loaded) return;
      await nextTick();
      if (!shellDisposed) releaseRetrieveShell();
    }, { immediate: true, flush: 'post' });
    onBeforeUnmount(() => { shellDisposed = true; });

    const renderResultContent = () => {
      if (isPreApiLoaded.value) {
        const { showSceneEmptyTip, showFieldEmptyTip, showFieldErrorTip, showResultSkeleton } = sceneEmptyView.value;

        return [
          <V3Toolbar></V3Toolbar>,
          <V3Container>
            {renderSearchBar()}
            <V3SearchResult v-show={!hideSearchResult.value}></V3SearchResult>
            {showResultSkeleton && (
              <div class='scene-result-skeleton' aria-busy='true'>
                {renderLogTableSkeleton()}
              </div>
            )}
            {showSceneEmptyTip && renderSceneEmptyTip()}
            {showFieldEmptyTip && renderFieldEmptyTip()}
            {showFieldErrorTip && (
              <div class='scene-empty-tip'>
                <LogResultException type='index-set-field-not-found' />
              </div>
            )}
          </V3Container>,
        ];
      }

      return null;
    };

    /**
     * 渲染根元素
     * @returns
     */
    return () => (
      <div
        style={stickyStyle.value}
        class={[
          'v3-bklog-root',
          { 'is-start-text-ellipsis': isStartTextEllipsis.value },
          { 'is-sticky-top': isSearchContextStickyTop.value, 'is-sticky-top-result': isSearchResultStickyTop.value },
          { 'is-scene-mode': isSceneMode.value },
        ]}
      >
        <V3Collection></V3Collection>
        <div
          style={contentStyle.value}
          class='v3-bklog-content'
        >
          {renderResultContent()}
          {renderAiAssitant()}
        </div>
      </div>
    );
  },
});
