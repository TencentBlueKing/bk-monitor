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
import { computed, defineComponent, shallowRef } from 'vue';

import { Button } from 'bkui-vue';
import { useI18n } from 'vue-i18n';

import ProfilingCollection from './components/collection/profiling-collection';
import ProfilingApplication from './components/profiling-application';
import ProfilingEmptyState from './components/profiling-empty-state';
import ProfilingFavoritePreview from './components/profiling-favorite-preview';
import ProfilingFileAnalysis from './components/profiling-file-analysis';
import ProfilingFileTools from './components/profiling-file-tools';
import ProfilingHeader from './components/profiling-header';
import { useProfilingFavorite } from './composables/use-profiling-favorite';
import { useProfilingQuery } from './composables/use-profiling-query';
import { useDocumentLink } from '@/hooks/documentLink';
import FavoriteBox, { EditFavorite } from '@/pages/trace-explore/components/favorite-box';

import type { ProfilingFavorite, ProfilingTab } from './types';

import './components/profiling-file-analysis.scss';
import './profiling-explore.scss';

export default defineComponent({
  name: 'ProfilingExplore',
  setup() {
    const { t } = useI18n();
    const query = useProfilingQuery();
    const fileTools = shallowRef<InstanceType<typeof ProfilingFileTools>>();
    const header = shallowRef<InstanceType<typeof ProfilingHeader>>();
    const { handleGotoLink } = useDocumentLink();
    const tab = computed({
      get: () => query.state.value.view.tab,
      set: (tab: ProfilingTab) => {
        query.changeTab(tab);
      },
    });
    const favorite = useProfilingFavorite({
      state: query.state,
      initial: query.initialFavorite,
      apply: query.applyState,
    });
    const favoriteBox = shallowRef<{ refreshGroupList: () => void }>();
    const refreshFavorites = () => favoriteBox.value?.refreshGroupList();
    const saveFavorite = (edit: boolean) => favorite.save(edit, refreshFavorites);
    const renderFavoriteQuery = (item: ProfilingFavorite) => {
      const value = item.config?.profiling;
      if (!value) return <span>--</span>;
      return <ProfilingFavoritePreview value={value} />;
    };
    return {
      t,
      tab,
      query,
      fileTools,
      header,
      handleGotoLink,
      favorite,
      favoriteBox,
      refreshFavorites,
      saveFavorite,
      renderFavoriteQuery,
    };
  },
  render() {
    const q = this.query;
    const f = this.favorite;
    const state = q.state.value;
    return (
      <div class='profiling-explore'>
        <aside
          style={{ display: f.visible.value ? '' : 'none' }}
          class='profiling-favorites'
        >
          <FavoriteBox
            ref='favoriteBox'
            v-slots={{ renderFavoriteQuery: this.renderFavoriteQuery }}
            type='profiling'
            onChange={f.select}
            onClose={() => {
              f.visible.value = false;
            }}
            onOpenBlank={f.open}
          />
        </aside>
        <main class='profiling-main'>
          <ProfilingHeader
            ref='header'
            v-slots={{
              fileTools: () => (
                <ProfilingFileTools
                  key={q.files.bizId.value}
                  ref='fileTools'
                  fileName={state.file.fileName}
                  loading={q.files.loading.value}
                  profileId={state.file.profileId}
                  records={q.files.records.value}
                  onRefresh={() => q.files.refreshRecords()}
                  onSelect={q.files.selectFile}
                  onUploaded={q.files.acceptUploaded}
                />
              ),
            }}
            detail={q.detail.value}
            favoriteShow={f.visible.value}
            loading={q.loading.value}
            serviceOptions={q.serviceOptions.value}
            state={state}
            tab={this.tab}
            onFavoriteToggle={() => {
              f.visible.value = !f.visible.value;
            }}
            onModeChange={q.changeMode}
            onPatch={q.patch}
            onSearch={() => q.executeQuery(true)}
            onServiceChange={q.selectService}
            onTabChange={tab => {
              this.tab = tab;
            }}
          />
          {this.tab === 'application' ? (
            <ProfilingApplication
              v-slots={{
                error: () => (
                  <ProfilingEmptyState
                    description={q.error.value}
                    icon='mc-alert'
                    title={this.t('暂时无法查询')}
                    tone='warning'
                  >
                    {{
                      default: () => (
                        <>
                          <Button
                            theme='primary'
                            onClick={() => this.header?.openService()}
                          >
                            {this.t('重新选择')}
                          </Button>
                          <Button onClick={q.initialize}>{this.t('重试')}</Button>
                        </>
                      ),
                    }}
                  </ProfilingEmptyState>
                ),
                empty: () => (
                  <ProfilingEmptyState
                    title={this.t(
                      q.serviceOptions.value.some(item => item.services.length)
                        ? '当前服务暂无 Profiling 数据'
                        : '暂无可分析的应用服务'
                    )}
                    description={this.t('接入 Profiling 并上报数据后，即可分析服务的性能热点')}
                    hint={this.t('也可以上传本地文件，或主动采集主机进程的性能数据')}
                    icon='mc-flame'
                  >
                    {{
                      default: () => (
                        <>
                          <Button
                            theme='primary'
                            onClick={() => this.header?.createApplication()}
                          >
                            {this.t('新增接入')}
                          </Button>
                          <Button
                            onClick={() => {
                              this.tab = 'file';
                            }}
                          >
                            {this.t('分析本地文件')}
                          </Button>
                          <Button
                            onClick={() => {
                              this.tab = 'collection';
                            }}
                          >
                            {this.t('主动采集')}
                          </Button>
                        </>
                      ),
                      footer: () => (
                        <>
                          <Button
                            theme='primary'
                            text
                            onClick={() => this.handleGotoLink('profiling_docs')}
                          >
                            {this.t('查看接入指引')}
                          </Button>
                          <Button
                            theme='primary'
                            text
                            onClick={q.initialize}
                          >
                            {this.t('已上报数据？刷新列表')}
                          </Button>
                        </>
                      ),
                    }}
                  </ProfilingEmptyState>
                ),
              }}
              query={q}
              selectedFavorite={f.selected.value}
              onFavorite={this.saveFavorite}
            />
          ) : this.tab === 'file' ? (
            <ProfilingFileAnalysis
              key={q.files.bizId.value}
              query={q.files}
              selectedFavorite={f.selected.value}
              state={state.file}
              onFavorite={this.saveFavorite}
              onUpload={() => this.fileTools?.openUpload()}
            />
          ) : (
            <ProfilingCollection
              range={q.collectionRange.value}
              rangeError={q.collectionError.value}
              resolveRange={q.resolveRange}
              revision={q.collectionRevision.value}
              state={q.state.value.collection}
              timezone={q.state.value.timezone}
              onBusy={value => {
                q.collectionBusy.value = value;
              }}
              onChange={value => q.patch({ collection: { ...q.state.value.collection, ...value } })}
              onCreated={q.collectionCreated}
              onResult={q.openCollectionResult}
              onShare={q.shareCollectionResult}
            />
          )}
        </main>
        {f.editing.value && (
          <EditFavorite
            v-slots={{ renderFavoriteQuery: this.renderFavoriteQuery }}
            data={f.editData.value}
            isCreate
            isShow
            onClose={() => {
              f.editing.value = false;
            }}
          />
        )}
      </div>
    );
  },
});
