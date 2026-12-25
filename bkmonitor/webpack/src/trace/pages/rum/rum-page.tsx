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

import { defineComponent, shallowRef, useTemplateRef } from 'vue';

import GuidePage from 'trace/components/guide-page/guide-page';

import SDKReport from './components/sdk-report/sdk-report';
import RumList from './rum';

import type { AccessMode, RumAccessApp, RumAccessEntry } from './typings/access';

const addUrl = '/rum/application/add';

export default defineComponent({
  name: 'RumPage',
  setup() {
    const showGuidePage = shallowRef(!!window.__BK_WEWEB_DATA__?.setIntroduceData);
    const introduceData = shallowRef(null);
    const entry = shallowRef<RumAccessEntry>(null);
    const list = useTemplateRef<InstanceType<typeof RumList>>('list');

    window.__BK_WEWEB_DATA__?.setIntroduceData?.(data => {
      introduceData.value = data;
      showGuidePage.value = !!(data?.is_no_data || data?.is_no_source);
    });

    const openCreate = (mode: AccessMode) => {
      entry.value = { type: 'create', mode };
    };
    const openGuide = (app: RumAccessApp) => {
      entry.value = { type: 'guide', app };
    };
    const handleOpenUrl = (url: string) => {
      if (url.includes(addUrl)) openCreate('manual');
    };
    const refreshList = () => {
      // 首个应用创建后从引导页切到列表，由列表挂载时取数。已有列表保留筛选、排序与分页。
      if (showGuidePage.value) showGuidePage.value = false;
      else list.value?.getRumList();
    };

    return { showGuidePage, introduceData, entry, openCreate, openGuide, handleOpenUrl, refreshList };
  },
  render() {
    return (
      <>
        {this.showGuidePage ? (
          <GuidePage
            customEventUrls={[addUrl]}
            guideId='rum'
            introduceData={this.introduceData}
            onUrl={this.handleOpenUrl}
          />
        ) : (
          <RumList
            ref='list'
            onCreate={this.openCreate}
            onGuide={this.openGuide}
          />
        )}
        <SDKReport
          entry={this.entry}
          onClose={() => (this.entry = null)}
          onCreated={this.refreshList}
          onVerified={this.refreshList}
        />
      </>
    );
  },
});
