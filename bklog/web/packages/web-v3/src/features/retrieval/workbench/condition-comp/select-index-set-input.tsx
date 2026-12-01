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

import type { IndexSetOption } from '@/app/state/retrieval-state.type';

import { Component, Prop, Watch } from 'vue-property-decorator';
import { Component as tsc } from 'vue-tsx-support';

import { getOsCommandLabel } from '@/shared/lib/util';

import './select-index-set-input.scss';
@Component
export default class SelectIndexSetInput extends tsc<{ selectedItemList: IndexSetOption[]; isShowSelectPopover: boolean; isAloneType: boolean; selectedItem: Partial<IndexSetOption> }> {
  @Prop({ type: Array, required: true }) selectedItemList!: IndexSetOption[];
  @Prop({ type: Boolean, required: true }) isShowSelectPopover!: boolean;
  @Prop({ type: Boolean, required: true }) isAloneType!: boolean;
  @Prop({ type: Object, required: true }) selectedItem!: Partial<IndexSetOption>;

  overflowTagNode: (HTMLSpanElement) | null = null;
  overflowTagIndex: (number) | null = null;

  get watchCalcOverflowVal() {
    return `${this.isShowSelectPopover} ${this.selectedItemList.length}`;
  }

  get arrowClassName() {
    return this.isShowSelectPopover ? 'bk-icon icon-angle-up' : 'bklog-icon bklog-arrow-down-filled';
  }

  @Watch('watchCalcOverflowVal', { immediate: true })
  initCalcOverflow() {
    if (!this.isAloneType) {
      this.calcOverflow();
    }
  }

  @Watch('isAloneType')
  watchCloseTagNode(val: unknown) {
    if (val) {
      this.removeOverflowTagNode();
    }
  }

  getTagDOM(): HTMLElement[];
  getTagDOM(index: number): HTMLElement | undefined;
  getTagDOM(index?: number) {
    const tags = Array.from(this.$el.querySelectorAll<HTMLElement>('.select-tag'));
    return typeof index === 'number' ? tags[index] : tags;
  }

  // 计算第二行第一个的index，在其前方插入overflow tag
  calcOverflow() {
    this.removeOverflowTagNode();
    if (this.selectedItemList.length < 2) {
      return false;
    }
    setTimeout(() => {
      const tags = this.getTagDOM();
      const tagIndexInSecondRow = tags.findIndex((currentUser, index) => {
        if (!index) {
          return false;
        }
        const previousTag = tags[index - 1];
        return previousTag.offsetTop !== currentUser.offsetTop;
      });
      if (tagIndexInSecondRow > -1) {
        this.overflowTagIndex = tagIndexInSecondRow;
      } else {
        this.overflowTagIndex = null;
      }
      this.$el.scrollTop = 0;
      this.insertOverflowTag();
    });
  }
  // 根据计算的overflow index，插入tag并进行校正
  insertOverflowTag() {
    if (!this.overflowTagIndex) {
      return;
    }
    const overflowTagNode = this.getOverflowTagNode();
    const referenceTag = this.getTagDOM(this.overflowTagIndex);
    if (referenceTag) {
      this.setOverflowTagContent();
      this.$el.insertBefore(overflowTagNode, referenceTag);
    } else {
      this.overflowTagIndex = null;
      return;
    }
    setTimeout(() => {
      const previousTag = this.getTagDOM((this.overflowTagIndex ?? 0) - 1);
      if (overflowTagNode.offsetTop !== previousTag?.offsetTop) {
        this.overflowTagIndex = (this.overflowTagIndex ?? 0) - 1;
        this.$el.insertBefore(overflowTagNode, overflowTagNode.previousSibling);
        this.setOverflowTagContent();
      }
    });
  }
  setOverflowTagContent() {
    if (!this.overflowTagNode || this.overflowTagIndex === null) return;
    this.overflowTagNode.textContent = `+${this.selectedItemList.length - this.overflowTagIndex}`;
  }
  // 创建/获取溢出数字节点
  getOverflowTagNode() {
    if (this.overflowTagNode) {
      return this.overflowTagNode;
    }
    const overflowTagNode = document.createElement('span');
    overflowTagNode.className = 'select-overflow-tag';
    this.overflowTagNode = overflowTagNode;
    return overflowTagNode;
  }
  // 从容器中移除溢出数字节点
  removeOverflowTagNode() {
    if (this.overflowTagNode && this.overflowTagNode.parentNode === this.$el) {
      this.$el.removeChild(this.overflowTagNode);
    }
  }

  isShowNotVal(item: { tags: any[]; }) {
    return item.tags.some((tItem: { tag_id: number; }) => tItem.tag_id === 4);
  }

  render() {
    const shortcutKey = `${getOsCommandLabel()}+O`;
    const inputShowDom = () => {
      if (this.isAloneType) {
        return (
          <div>
            <div
              class='bk-select-name'
              v-log-overflow-tips={{ placement: 'right' }}
            >
              <span style={{ color: 'var(--bk-text-strong)', fontSize: '14px' }}>{(this.selectedItem as any).indexName}</span>
              <span style='color: #757880;'>{(this.selectedItem as any).lightenName}</span>
              <span
                style={{
                  fontSize: '16px',
                  transform: this.isShowSelectPopover ? 'rotate(180deg)' : '',
                  marginTop: this.isShowSelectPopover ? '-8px' : '',
                }}
                class='bklog-icon bklog-arrow-down-filled'
              />
            </div>
            {!this.isShowSelectPopover && <span class='shortcut'>{shortcutKey}</span>}
          </div>
        );
      }
      return (
        <div
          class={{
            'index-select-tag-container': true,
            'is-fixed-height': !this.isShowSelectPopover,
          }}
        >
          {this.selectedItemList.map(item => (
            <div
              key={item}
              class='select-tag width-limit-tag'
            >
              <span class='tag-name'>
                {this.isShowNotVal(item) && <i class='not-val' />}
                <span
                  class='title-overflow'
                  v-log-overflow-tips={{
                    content: `${item.indexName}${item.lightenName}`,
                  }}
                >{`${item.indexName}${item.lightenName}`}</span>
              </span>
            </div>
          ))}
          <span
            style={{
              fontSize: '16px',
              transform: this.isShowSelectPopover ? 'rotate(180deg)' : '',
              marginTop: this.isShowSelectPopover ? '-8px' : '',
            }}
            class='bklog-icon bklog-arrow-down-filled'
          />
        </div>
      );
    };
    return inputShowDom();
  }
}
