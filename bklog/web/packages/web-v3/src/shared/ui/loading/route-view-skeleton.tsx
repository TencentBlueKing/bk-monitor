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

import { defineComponent } from 'vue';

import './route-view-skeleton.scss';

// The entry HTML owns these styles so the first paint and both async fallbacks use identical geometry.
function manageSkeleton(layout: boolean) {
  return defineComponent({
    name: layout ? 'ManageLayoutSkeleton' : 'ManageContentSkeleton',
    compatConfig: { MODE: 3 },
    setup() {
      return () => (
        <div
          class={['bklog-manage-skeleton', { 'bklog-manage-skeleton--layout': layout }]}
          data-testid={layout ? 'manage-layout-skeleton' : 'manage-content-skeleton'}
          role='status'
          aria-label='Loading'
        >
          <div class='bklog-manage-skeleton__panel' aria-hidden='true' />
        </div>
      );
    },
  });
}

export const ManageLayoutSkeleton = manageSkeleton(true);
export const ManageContentSkeleton = manageSkeleton(false);

const WIZARD_CARD_GROUPS = [2, 2, 3];

export const CollectionCreateRouteSkeleton = defineComponent({
  name: 'CollectionCreateRouteSkeleton',
  compatConfig: { MODE: 3 },
  setup() {
    return () => (
      <div
        class='bklog-route-wizard-skeleton'
        data-testid='collection-create-route-skeleton'
        role='status'
        aria-label='Loading'
      >
        <div class='bklog-route-wizard-skeleton__steps' aria-hidden='true'>
          {Array.from({ length: 4 }, (_, index) => (
            <div key={index} class='bklog-route-wizard-skeleton__step'>
              <span class='bklog-route-wizard-skeleton__step-dot' />
              <span class='bklog-route-wizard-skeleton__step-label' />
            </div>
          ))}
        </div>
        {WIZARD_CARD_GROUPS.map((count, groupIndex) => (
          <div key={groupIndex} class='bklog-route-wizard-skeleton__section' aria-hidden='true'>
            <div class='bklog-route-wizard-skeleton__section-title' />
            <div class='bklog-route-wizard-skeleton__cards'>
              {Array.from({ length: count }, (_, cardIndex) => (
                <div key={cardIndex} class='bklog-route-wizard-skeleton__card' />
              ))}
            </div>
          </div>
        ))}
        <div class='bklog-route-wizard-skeleton__actions' aria-hidden='true'>
          <span class='bklog-route-wizard-skeleton__btn' />
          <span class='bklog-route-wizard-skeleton__btn' />
        </div>
      </div>
    );
  },
});

export const CollectionStepFormSkeleton = defineComponent({
  name: 'CollectionStepFormSkeleton',
  compatConfig: { MODE: 3 },
  setup() {
    const cards = [
      ['default', 'default', 'short', 'tall'],
      ['short', 'default', 'default'],
    ];
    return () => (
      <div
        class='bklog-route-form-skeleton'
        data-testid='collection-step-form-skeleton'
        role='status'
        aria-label='Loading'
      >
        {cards.map((rows, cardIndex) => (
          <div key={cardIndex} class='bklog-route-form-skeleton__card' aria-hidden='true'>
            <div class='bklog-route-form-skeleton__title' />
            {rows.map((variant, rowIndex) => (
              <div key={rowIndex} class='bklog-route-form-skeleton__row'>
                <span class='bklog-route-form-skeleton__label' />
                <span
                  class={[
                    'bklog-route-form-skeleton__control',
                    variant === 'tall' ? 'is-tall' : variant === 'short' ? 'is-short' : '',
                  ]}
                />
              </div>
            ))}
          </div>
        ))}
      </div>
    );
  },
});
