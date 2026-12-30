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
import { defineComponent } from 'vue';

import { useI18n } from 'vue-i18n';

import './governance-skeleton.scss';

const block = (width: number | string, height = 12) => (
  <span
    style={{ width: typeof width === 'number' ? `${width}px` : width, height: `${height}px` }}
    class='adg-skeleton-block'
  />
);

/** 告警治理页面异步加载时的骨架屏，尺寸和对齐与实际治理面板、卡片保持一致。 */
export default defineComponent({
  name: 'GovernanceSkeleton',
  setup() {
    const { t } = useI18n();
    return () => (
      <div
        class='adg-skeleton'
        aria-busy='true'
        aria-label={t('加载中...')}
        role='status'
      >
        <div
          class='adg-skeleton-panel'
          aria-hidden='true'
        >
          <div class='adg-skeleton-title'>
            <div class='adg-skeleton-title-main'>
              {block(72, 14)}
              <span class='adg-skeleton-dot'>{block(16, 16)}</span>
              {block(44, 14)}
            </div>
            {block(148, 12)}
          </div>
          <div class='adg-skeleton-card'>
            <div class='adg-skeleton-card-head'>
              <div class='adg-skeleton-card-main'>
                {block(42, 16)}
                {block(56, 14)}
                {block(128, 14)}
              </div>
              {block(144, 12)}
            </div>
            <div class='adg-skeleton-card-body'>
              <div class='adg-skeleton-col is-summary'>
                {block(60, 12)}
                <div class='adg-skeleton-lines'>
                  <div>
                    {block(56, 12)}
                    {block(96, 12)}
                  </div>
                  <div>
                    {block(56, 12)}
                    {block(64, 12)}
                  </div>
                  <div>
                    {block(56, 12)}
                    {block(132, 12)}
                  </div>
                </div>
              </div>
              <div class='adg-skeleton-col is-rules'>
                {block(84, 12)}
                <div class='adg-skeleton-lines'>
                  <div>
                    {block(52, 12)}
                    {block(176, 12)}
                  </div>
                  <div class='is-tags'>
                    {block(152, 20)}
                    {block(108, 20)}
                    {block(164, 20)}
                  </div>
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>
    );
  },
});
