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
import type { PropType } from 'vue';

import { RumSectionTypeEnum, SECTION_TITLE_MAP, SectionKeyEnum } from '../../constants';
import { renderSection } from '../../registry/section-registry';
import ResourceTransferList from './resource-transfer-list';

import type { IRumDetailSectionVM } from '../../typings';

import './detail-sections.scss';

/**
 * 区块列表外壳：按传入顺序循环渲染区块，负责区块标题、说明与加载骨架，
 * 区块内容交给 section-registry 按展示类型分发。
 *
 * 这是各类 span 详情区块组件的公共底座：View / Action 等类型组件在编排好区块后，
 * 把最终的 IRumDetailSectionVM[] 交给它渲染。
 * 带有资源传输信息的请求时序区块按设计稿拆成左右双栏：左栏请求时序、右栏资源传输信息。
 */
export default defineComponent({
  name: 'RumSectionList',
  props: {
    sections: {
      type: Array as PropType<IRumDetailSectionVM[]>,
      default: () => [],
    },
  },
  setup(props) {
    /** 卡片骨架的默认占位数量：关联数据未回时拿不到行结构，按一行 5 张兜底 */
    const SKELETON_CARD_COUNT = 5;
    /** 键值列表骨架的默认行数（版本关联区块实际为 3 行） */
    const SKELETON_ROW_COUNT = 3;

    /**
     * 区块骨架：按展示类型占位，尺寸取自对应真实组件的样式，
     * 保证关联数据返回、切换到真实内容时布局不跳动。
     */
    function renderSectionSkeleton(section: IRumDetailSectionVM) {
      /** 键值列表区块：沿用真实行数占位，行高与 .rum-key-value-list 一致 */
      if (section.type === RumSectionTypeEnum.KEY_VALUE_LIST || section.type === RumSectionTypeEnum.KEY_INFO_LIST) {
        return (
          <div class='section-skeleton skeleton-key-value-list'>
            {Array.from(
              { length: section.keyValues?.length || section.keyInfoRows?.length || SKELETON_ROW_COUNT },
              (_, index) => (
                <div
                  key={index}
                  class='skeleton-row'
                >
                  <div class='skeleton-element skeleton-row-label' />
                  <div class='skeleton-element skeleton-row-value' />
                </div>
              )
            )}
          </div>
        );
      }
      /** 瀑布图区块：整块占位，高度与 .rum-waterfall 的时间轴 + 阶段行接近 */
      if (section.type === RumSectionTypeEnum.WATERFALL) {
        return (
          <div class='section-skeleton'>
            <div class='skeleton-element skeleton-block' />
          </div>
        );
      }
      /** 卡片区块沿用真实的行列结构占位，卡片内部留出标签行与数值行，避免加载时呈现空白卡片 */
      const rowCounts = section.cardRows?.length ? section.cardRows.map(row => row.length) : [SKELETON_CARD_COUNT];
      return (
        <div class='section-skeleton'>
          {rowCounts.map((count, rowIndex) => (
            <div
              key={rowIndex}
              class='skeleton-card-row'
            >
              {Array.from({ length: count }, (_, index) => (
                <div
                  key={index}
                  class='skeleton-card'
                >
                  <div class='skeleton-element skeleton-card-label' />
                  <div class='skeleton-element skeleton-card-value' />
                </div>
              ))}
            </div>
          ))}
        </div>
      );
    }

    /**
     * 区块标题行：标题 + 可选分隔线 + 补充说明（如「总耗时：122.2ms」）。
     * 双栏区块的左右两列各自持有一条标题行，故抽成独立的渲染片段。
     */
    function renderTitleRow(title: string, subTitle?: string) {
      if (!title) return null;
      return (
        <div class='section-title-row'>
          <span class='section-title'>{title}</span>
          {subTitle ? <span class='section-divider' /> : null}
          {subTitle ? <span class='section-sub-title'>{subTitle}</span> : null}
        </div>
      );
    }

    /** 请求时序区块左侧：标题行 + 瀑布图（外层沿用 is-bordered 的边框与圆角，瀑布图本身不变） */
    const renderWaterfallColumn = (section: IRumDetailSectionVM) => (
      <div class='split-panel-main'>
        {renderTitleRow(section.title, section.subTitle)}
        <div class='section-body is-bordered'>
          {section.loading ? renderSectionSkeleton(section) : renderSection(section)}
        </div>
      </div>
    );

    /** 请求时序区块右侧：资源传输信息面板（标题取区块标题映射，内容为独立的键值列表） */
    const renderTransferColumn = (section: IRumDetailSectionVM) => (
      <div class='split-panel-aside'>
        {renderTitleRow(SECTION_TITLE_MAP[SectionKeyEnum.RESOURCE_TRANSFER])}
        <div class='section-body'>
          <ResourceTransferList rows={section.transferRows || []} />
        </div>
      </div>
    );

    return () => (
      <div class='rum-detail-sections'>
        {props.sections.map(section =>
          /** 资源传输信息仅随请求时序区块的接口数据下发，无数据或加载中时退回单栏渲染 */
          section.transferRows?.length && !section.loading ? (
            <div
              key={section.key}
              class={`detail-section detail-section-${section.key} is-split-panel`}
            >
              {renderWaterfallColumn(section)}
              {renderTransferColumn(section)}
            </div>
          ) : (
            <div
              key={section.key}
              class={`detail-section detail-section-${section.key}`}
            >
              {renderTitleRow(section.title, section.subTitle)}
              <div
                class={{
                  'section-body': true,
                  /** 瀑布图外层有独立底色与边框，其余区块直接贴白底 */
                  'is-bordered': section.key === SectionKeyEnum.LOADING_TIMING,
                }}
              >
                {section.loading ? renderSectionSkeleton(section) : renderSection(section)}
              </div>
            </div>
          )
        )}
      </div>
    );
  },
});
