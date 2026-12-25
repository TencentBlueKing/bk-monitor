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
import { ServicesInstance } from '@/platform/services';
import { Input, MessagePlugin as TDesignMessage, Popup, Tag } from 'tdesign-vue-next';
import { LogFormField } from '@/shared/ui/form/feedback';
import { Component, Emit, Prop, Ref } from 'vue-property-decorator';
import { Component as tsc } from 'vue-tsx-support';

import { xssFilter } from '../../../shared/lib/util';

import './index.scss';

interface IProps {
  label?: IPropLabelList[];
  selectLabelList: IPropLabelList[];
  rowData: any;
  onRefreshLabelList?: (value: Record<string, never>) => void;
}

export interface IPropLabelList {
  color: string;
  name: string;
  tag_id: number;
  is_built_in?: boolean;
}

@Component({ emits: ['update:label', 'refresh-label-list'] })
export default class IndexSetLabelSelect extends tsc<IProps> {
  @Prop({ type: Array, default: () => [] }) label!: IPropLabelList[];
  @Prop({ type: Object, required: true }) rowData!: any;
  @Prop({ type: Array, required: true }) selectLabelList!: IPropLabelList[];

  /** 下拉面板显隐 */
  isPopupVisible = false;

  /** 下拉选项搜索关键词 */
  searchKeyword = '';

  /** 是否展示新增标签输入框 */
  isShowNewGroupInput = false;

  /** 是否展开显示全部标签 */
  isShowAllLabel = false;

  /** 是否正在提交标签变更 */
  isSubmitting = false;

  verifyData = {
    labelEditName: '',
  };

  /** 新增标签校验错误信息 */
  labelEditError = '';

  @Ref('labelEditInput') private readonly labelEditInputRef!: { focus?: () => void } | HTMLElement | undefined;

  get safePropLabelList(): IPropLabelList[] {
    return Array.isArray(this.label) ? this.label.filter(Boolean) : [];
  }

  @Emit('update:label')
  updateLabel(_value: IPropLabelList[]) {}

  get safeSelectLabelList(): IPropLabelList[] {
    return Array.isArray(this.selectLabelList) ? this.selectLabelList.filter(Boolean) : [];
  }

  get isDisabledAddNewTag() {
    return this.rowData?.status === 'terminated';
  }

  /** 过滤掉内置标签的列表 */
  get filterBuiltInList() {
    return this.safeSelectLabelList.filter(item => !item.is_built_in);
  }

  /** 内置标签的列表 */
  get builtInList() {
    return this.safeSelectLabelList.filter(item => item.is_built_in);
  }

  /** 索引集展示的标签 */
  get showLabelList() {
    const showIDlist = this.filterBuiltInList.map(item => item.tag_id);
    if (!showIDlist.length) {
      return this.safePropLabelList.filter(item => !item.is_built_in);
    }
    return this.safePropLabelList.filter(item => showIDlist.includes(item.tag_id));
  }

  get filterLabelList() {
    return this.isShowAllLabel ? this.showLabelList : this.showLabelList.slice(0, 3);
  }

  /** 单选框标签下拉列表 */
  get showGroupSelectLabelList() {
    const propIDlist = this.safePropLabelList.map(item => item.tag_id);
    return this.filterBuiltInList.map(item => ({
      ...item,
      disabled: propIDlist.includes(item.tag_id),
    }));
  }

  /** 按关键字过滤后的标签下拉列表 */
  get filteredSelectLabelList() {
    const keyword = this.searchKeyword.trim().toLowerCase();
    if (!keyword) {
      return this.showGroupSelectLabelList;
    }
    return this.showGroupSelectLabelList.filter(item => String(item.name || '').toLowerCase().includes(keyword));
  }

  @Emit('refreshLabelList')
  initLabelSelectList() {
    return {};
  }

  checkTagName() {
    return !this.showGroupSelectLabelList.some(item => item.name === this.verifyData.labelEditName.trim());
  }

  checkBuiltInTagName() {
    return !this.builtInList.some(item => item.name === this.verifyData.labelEditName.trim());
  }

  validateNewLabelName(): boolean {
    const trimmedName = this.verifyData.labelEditName.trim();
    if (!trimmedName) {
      this.labelEditError = String(this.$t('必填项'));
      return false;
    }
    if (!this.checkTagName()) {
      this.labelEditError = String(this.$t('已有同名标签'));
      return false;
    }
    if (!this.checkBuiltInTagName()) {
      this.labelEditError = String(this.$t('内置标签名，请重新填写'));
      return false;
    }
    this.labelEditError = '';
    return true;
  }

  /** 给索引集添加标签 */
  addLabelToIndexSet(tagID: number, fallbackLabel?: IPropLabelList) {
    if (!tagID || this.isSubmitting) {
      return;
    }
    this.isSubmitting = true;
    ServicesInstance.unionSearch
      .unionAddLabel({
        params: {
          index_set_id: this.rowData.index_set_id,
        },
        data: {
          tag_id: tagID,
        },
      })
      .then(() => {
        const newLabel = this.safeSelectLabelList.find(item => item.tag_id === tagID) || fallbackLabel;
        if (newLabel && !this.safePropLabelList.some(item => item.tag_id === newLabel.tag_id)) {
          this.updateLabel([...this.safePropLabelList, newLabel]);
        }
        this.closePopup();
        TDesignMessage('success', { content: this.$t('操作成功') });
      })
      .finally(() => {
        this.isSubmitting = false;
      });
  }

  /** 新增标签 */
  handleChangeLabelStatus(operate: 'add' | 'cancel') {
    if (operate === 'add') {
      if (this.isSubmitting || !this.validateNewLabelName()) {
        return;
      }
      const createdName = this.verifyData.labelEditName.trim();
      this.isSubmitting = true;
      ServicesInstance.unionSearch
        .unionCreateLabel({
          data: {
            name: createdName,
            space_uid: useApplicationStore().spaceUid,
          },
        })
        .then(res => {
          const createdTagId = res?.data?.tag_id;
          const fallbackLabel: IPropLabelList | undefined = createdTagId
            ? {
                tag_id: createdTagId,
                name: res?.data?.name || createdName,
                color: res?.data?.color || '',
                is_built_in: false,
              }
            : undefined;
          this.initLabelSelectList();
          this.isSubmitting = false;
          if (createdTagId) {
            this.addLabelToIndexSet(createdTagId, fallbackLabel);
          } else {
            this.closePopup();
          }
        })
        .catch(() => {
          this.isSubmitting = false;
        })
        .finally(() => {
          this.verifyData.labelEditName = '';
          this.labelEditError = '';
          this.isShowNewGroupInput = false;
        });
    } else {
      this.isShowNewGroupInput = false;
      this.verifyData.labelEditName = '';
      this.labelEditError = '';
    }
  }

  handleLabelKeyDown(val: string) {
    if (val) {
      this.handleChangeLabelStatus('add');
    }
  }

  /** 删除采集项的标签 */
  handleDeleteTag(tagID: number) {
    ServicesInstance.unionSearch
      .unionDeleteLabel({
        params: {
          index_set_id: this.rowData.index_set_id,
        },
        data: {
          tag_id: tagID,
        },
      })
      .then(() => {
        this.updateLabel(this.safePropLabelList.filter(item => item.tag_id !== tagID));
        TDesignMessage('success', { content: this.$t('操作成功') });
      })
      .finally(() => {});
  }

  closePopup() {
    this.isPopupVisible = false;
    this.resetPopupState();
  }

  resetPopupState() {
    this.searchKeyword = '';
    this.isShowNewGroupInput = false;
    this.verifyData.labelEditName = '';
    this.labelEditError = '';
  }

  toggleSelect(val: boolean) {
    if (this.isDisabledAddNewTag) {
      this.isPopupVisible = false;
      return;
    }
    this.isPopupVisible = val;
    if (!val) {
      this.resetPopupState();
    }
  }

  isShowMoreNum(index: number) {
    return index === 2 && !this.isShowAllLabel && this.showLabelList.length > 3;
  }

  focusNewLabelInput() {
    this.$nextTick(() => {
      const refEl = this.labelEditInputRef as any;
      if (typeof refEl?.focus === 'function') {
        refEl.focus();
      } else if (refEl?.$el?.querySelector) {
        refEl.$el.querySelector('input')?.focus?.();
      }
    });
  }

  renderPopupContent() {
    return (
      <div
        class='index-set-label-dropdown'
        onClick={(e: MouseEvent) => e.stopPropagation()}
      >
        <div class='index-set-label-search'>
          <i class='bk-icon icon-search search-icon' />
          <div class='index-set-label-search-input'>
            <Input
              borderless
              clearable
              size='small'
              value={this.searchKeyword}
              placeholder={this.$t('输入关键字搜索')}
              onChange={(val: string) => {
                this.searchKeyword = String(val ?? '');
              }}
            />
          </div>
        </div>
        <div class='index-set-label-options'>
          {this.filteredSelectLabelList.length ? (
            this.filteredSelectLabelList.map(item => (
              <div
                key={item.tag_id}
                class={['label-option-item', { 'is-disabled': item.disabled }]}
                title={item.name}
                onClick={() => {
                  if (!item.disabled) {
                    this.addLabelToIndexSet(item.tag_id, item);
                  }
                }}
              >
                <span class='label-option-name'>{xssFilter(item.name)}</span>
              </div>
            ))
          ) : (
            <div class='label-option-empty'>{this.$t('暂无数据')}</div>
          )}
        </div>
        <div class='new-label-container'>
          {this.isShowNewGroupInput ? (
            <div class='new-label-editor'>
              <div class='new-label-input'>
                <LogFormField class='new-label-input-wrap' error={this.labelEditError}>
                  <Input
                    ref='labelEditInput'
                    size='small'
                    clearable
                    status={this.labelEditError ? 'error' : 'default'}
                    value={this.verifyData.labelEditName}
                    placeholder={this.$t('请输入')}
                    onChange={(val: string) => {
                      this.verifyData.labelEditName = String(val ?? '');
                      if (this.labelEditError) {
                        this.validateNewLabelName();
                      }
                    }}
                    onEnter={(val: string) => this.handleLabelKeyDown(String(val ?? ''))}
                  />
                </LogFormField>
                <div class='operate-button'>
                  <span
                    class='bk-icon icon-check-line'
                    onClick={() => this.handleChangeLabelStatus('add')}
                  />
                  <span
                    class='bk-icon icon-close-line-2'
                    onClick={() => this.handleChangeLabelStatus('cancel')}
                  />
                </div>
              </div>
            </div>
          ) : (
            <div
              class='add-new-label'
              onClick={() => {
                this.isShowNewGroupInput = true;
                this.labelEditError = '';
                this.focusNewLabelInput();
              }}
            >
              <i class='bk-icon icon-plus-circle' />
              <span>{this.$t('新增标签')}</span>
            </div>
          )}
        </div>
      </div>
    );
  }

  render() {
    return (
      <div class={['label-select', { 'is-open': this.isPopupVisible }]}>
        <div class={['label-tag-box', { 'has-tags': this.showLabelList.length > 0 }]}>
          {this.showLabelList.length > 0 && (
            <span class='tag-container'>
              {this.filterLabelList.map((item, index) => (
                <span
                  key={item.tag_id}
                  class='tag-label-item'
                >
                  <Tag
                    variant='light'
                    size='small'
                    data-v2-display='tag'
                  >
                    <span class='label-tag'>
                      <span
                        class='title-overflow'
                        v-log-overflow-tips
                      >
                        {xssFilter(item.name)}
                      </span>
                      <i
                        class='bk-icon icon-close'
                        onClick={() => this.handleDeleteTag(item.tag_id)}
                      />
                    </span>
                  </Tag>
                  {this.isShowMoreNum(index) && (
                    <div
                      class='more-num'
                      v-log-tooltip={{
                        content: `${this.showLabelList
                          .slice(3)
                          .map(newItem => xssFilter(newItem.name))
                          .join(', ')}`,
                      }}
                      onClick={() => (this.isShowAllLabel = true)}
                    >
                      +{this.showLabelList.slice(3).length}
                    </div>
                  )}
                </span>
              ))}
            </span>
          )}
          <Popup
            visible={this.isPopupVisible}
            trigger='click'
            placement='bottom-left'
            disabled={this.isDisabledAddNewTag}
            overlayInnerClassName='index-set-label-select-popup'
            overlayInnerStyle={{ padding: '0' }}
            onVisibleChange={(visible: boolean) => this.toggleSelect(visible)}
            content={() => this.renderPopupContent()}
          >
            <div
              class={[
                'add-label-btn',
                {
                  disabled: this.isDisabledAddNewTag,
                },
              ]}
              v-log-tooltip={{
                disabled: !this.isDisabledAddNewTag,
                content: this.$t('停用状态下无法添加标签'),
                delay: 300,
              }}
            >
              <i class='bk-icon icon-plus-line' />
            </div>
          </Popup>
        </div>
      </div>
    );
  }
}
