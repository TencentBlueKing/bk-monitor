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


import { runDialogConfirmation, isDialogConfirming } from '@/shared/ui/dialog/run-dialog-confirmation';
import { createAnchorPopover } from '@/shared/global/overlay/anchor-popover';
import { assertValidForm } from '@/shared/ui/form/validate';
import { useApplicationStore } from '@/app/state/domains/application-store';
import { Alert as TAlert } from 'tdesign-vue-next';

import { Button as TButton } from 'tdesign-vue-next';
import { ServicesInstance } from '@/platform/services';
import type { Instance, Props } from 'tippy.js';

import { Component, Prop, Emit, Ref, Watch } from 'vue-property-decorator';
import { Component as tsc } from 'vue-tsx-support';


import clusterImg from '../../../../../../../shared/assets/images/cluster-img/cluster.png';
import FilterRule from './filter-rule';

import type { FormInstanceFunctions } from 'tdesign-vue-next';

import './quick-open-cluster.scss';

interface IProps {
  totalFields: any[];

  // Public props/events already installed by the source decorators.
  "retrieveParams": object;
  "onClusterCreated"?: (value: boolean) => void;
}

const { $i18n } = window.mainComponent;

@Component
export default class QuickOpenCluster extends tsc<IProps> {
  @Prop({ type: Array, required: true }) totalFields!: any[];
  @Prop({ type: Object, required: true }) retrieveParams!: object;
  @Ref('quickClusterFrom') quickClusterFromRef!: FormInstanceFunctions;
  @Ref('filterRule') filterRuleRef!: { handleCheckRuleValidate: () => any; };

  isShowDialog = false;
  formData = {
    clustering_fields: '',
    filter_rules: [],
  };
  cloneFormData = null;
  confirmLading = false;
  formRules = {
    clustering_fields: [
      {
        required: true,
        trigger: 'blur',
      },
    ],
  };
  popoverInstance: (Instance<Props>) | null = null;

  get clusterField() {
    return this.totalFields
      .filter(item => item.is_analyzed)
      .map(el => {
        const { field_name: id, field_alias: alias } = el;
        return { id, name: alias ? `${id}(${alias})` : id };
      });
  }

  get indexId() {
    return window.__IS_MONITOR_COMPONENT__ ? this.$route.query.indexId : this.$route.params.indexId;
  }

  get bkBizId() {
    return useApplicationStore().bkBizId;
  }

  get datePickerValue() {
    const { start_time: startTime = 'now-15m', end_time: endTime = 'now' } = useApplicationStore().indexItem;
    return [startTime, endTime];
  }

  @Emit('cluster-created')
  handleCreateCluster() {
    return true;
  }

  @Watch('formData.clustering_fields')
  handleClusteringFields(fieldName: unknown) {
    if (this.formData.filter_rules.length) {
      for (const rule of this.formData.filter_rules) {
        const targetField = this.totalFields.find(f => f.field_name === fieldName);
        Object.assign(rule, { ...targetField, fields_name: targetField.field_name });
      }
    }
  }

  handleAccessCluster() {
    this.isShowDialog = true;
  }
  async handleConfirmSubmit() {
    const isRulePass = await this.filterRuleRef.handleCheckRuleValidate();
    if (!isRulePass) {
      return;
    }
    return assertValidForm(this.quickClusterFromRef).then(async () => {
      this.confirmLading = true;
      try {
        const data = {
          bk_biz_id: this.bkBizId,
          clustering_fields: this.formData.clustering_fields,
          filter_rules: this.formData.filter_rules
            .filter(item => item.value.length)
            .map(item => ({
              fields_name: item.fields_name,
              logic_operator: item.logic_operator,
              op: item.op,
              value: item.value[0],
            })),
        };
        const res = await ServicesInstance.retrieve.createClusteringConfig({
          params: {
            index_set_id: this.indexId,
          },
          data,
        });
        if (res.code === 0) {
          // 若是从未弹窗过的话，打开更多聚类的弹窗
          const clusterPopoverState = localStorage.getItem('CLUSTER_MORE_POPOVER');
          if (!clusterPopoverState) {
            const dom = document.querySelector('#more-operator');
            dom?.addEventListener('popoverShowEvent', this.operatorTargetEvent);
            dom?.dispatchEvent(new Event('popoverShowEvent'));
            localStorage.setItem('CLUSTER_MORE_POPOVER', 'true');
          }
          this.isShowDialog = false;
          this.handleCreateCluster();
        }
      } catch (error) {
        console.warn(error);
      } finally {
        this.confirmLading = false;
      }
    });
  }
  /** 聚类提示弹窗事件 */
  operatorTargetEvent(event: Event) {
    this.popoverDestroy();
    this.popoverInstance = createAnchorPopover(event.target, {
      content: `<div style='width: 230px; padding: 4px 8px; line-height: 18px;'>
          <div style='display: flex; justify-content: space-between'>
            <i
              class='bk-icon icon-info'
              style='color: var(--bk-text-caption); font-size: 14px; margin: 2px 4px 0 0;'>
            </i>
            <div style='font-size: 12px; color: var(--bk-text-body);'>
              <p>${$i18n.t('可在更多操作中管理日志聚类，包含以下能力：')}</p>
              <p>1. ${$i18n.t('启用或停用日志聚类')}</p>
              <p>2. ${$i18n.t('正则管理')}</p>
            </div>
          </div>
          <div style='display: flex; justify-content: flex-end; margin-top: 8px;'>
            <div
              id='i-know'
              style='color: var(--bk-text-reverse);
              background: var(--bklog-brand-primary);
              padding: 4px 8px;
              border-radius: var(--bklog-standard-control-radius);
              font-size: 12px;
              cursor: pointer;'>
              ${$i18n.t('知道了')}
            </div>
          </div>
        </div>`,
      arrow: true,
      trigger: 'manual',
      theme: 'light',
      placement: 'bottom-end',
      hideOnClick: false,
      interactive: true,
      allowHTML: true,
      distance: -10,
    });
    this.popoverInstance.show(500);
    const iKnowDom = document.querySelector('#i-know');
    iKnowDom.addEventListener('click', () => {
      this.popoverDestroy();
      const dom = document.querySelector('#more-operator');
      dom.removeEventListener('customEvent', this.operatorTargetEvent);
    });
  }
  popoverDestroy() {
    this.popoverInstance?.hide();
    this.popoverInstance?.destroy();
    this.popoverInstance = null;
  }
  handleOpenDialog(v: boolean) {
    if (v) {
      this.cloneFormData = structuredClone(this.formData);
      if (this.clusterField[0]?.id) {
        this.formData.clustering_fields = this.clusterField[0]?.id || '';
        const targetField = this.totalFields.find(f => f.field_name === this.clusterField[0]?.id);
        this.formData.filter_rules.push({
          ...targetField,
          op: 'LIKE',
          value: ['%ERROR%'],
          fields_name: targetField.field_name,
        });
      }
    } else {
      this.formData = this.cloneFormData;
    }
  }
  render() {
    const accessDialogSlot = () => (
      <t-dialog
        closeOnOverlayClick={false}
        closeOnEscKeydown={true}
        dialogClassName={'cluster-set-dialog'}
        width={'640'}
        footer={true}
        attach={'body'}
        visible={this.isShowDialog}
        header={$i18n.t('日志聚类接入')}
        onClose={() => { this.isShowDialog = false; (this.handleOpenDialog)(false); }}
        confirmLoading={this.confirmLading || isDialogConfirming(this.handleConfirmSubmit)}
        onConfirm={() => !this.confirmLading && runDialogConfirmation(this.handleConfirmSubmit)}
      >
        <TAlert
          v-slots={{
            message: () => (
              <div>
                {$i18n.t('大量的日志会导致聚类结果过多，建议使用过滤规则将重要日志进行聚类；如：仅聚类 warn 日志')}
              </div>
            ),
          }}
          theme={'info'} data-v2-display='alert'
        ></TAlert>
        <t-form required-mark-position='right'
          ref='quickClusterFrom'
          label-align='top'
          {...{
            ...{
              data: this.formData,
              rules: this.formRules,
            },
          }}
        >
          <t-form-item
            label={$i18n.t('聚类字段')}
            name='clustering_fields'
            required-mark
          >
            <div class='setting-item'>
              <t-select
                popupProps={{ overlayClassName: 'bklog-native-select-popup' }}
                style='width: 482px'
                v-model={this.formData.clustering_fields}
                clearable={false}
              >
                {() => this.clusterField.map(option => (
                  <t-option
                    value={option.id}
                    key={option.id}
                    label={String(option.name ?? option.id ?? '')}
                  />
                ))}
              </t-select>
              <span
                v-log-tooltip={{
                  content: $i18n.t('只能基于一个字段进行聚类，并且字段是为text的分词类型，默认为log字段'),
                  placements: ['right'],
                }}
              >
                <span class='bk-icon icon-info' />
              </span>
            </div>
          </t-form-item>
          <t-form-item required-mark={false}
            label={$i18n.t('过滤规则')}
            name='filter_rules'
          >
            <FilterRule
              ref='filterRule'
              v-model={this.formData.filter_rules}
              datePickerValue={this.datePickerValue}
              retrieveParams={this.retrieveParams}
              totalFields={this.totalFields}
            />
          </t-form-item>
          {/* <bk-form-item
            label={$i18n.t('告警屏蔽时间')}
            property='threshold'
            required
          >
            <bk-input
              class='shield-time'
              type='number'
            >
              <div
                slot='append'
                class='group-text'
              >
                {$i18n.t('天')}
              </div>
            </bk-input>
            <div class='alert-tips'>
              <i class='bk-icon icon-info'></i>
              <span>{$i18n.t('此为系统默认告警屏蔽时间，以防止聚类初期的告警风暴')}</span>
            </div>
          </bk-form-item> */}
        </t-form>
      </t-dialog>
    );
    return (
      <div class='quick-open-cluster-container'>
        {accessDialogSlot()}
        <div class='left-box'>
          <h2>{$i18n.t('快速开启日志聚类')}</h2>
          <p>
            {$i18n.t('日志聚类可以通过智能分析算法，将相似度高的日志进行快速的汇聚分析，提取日志 Pattern 并进行展示')}
          </p>
          <h3>{$i18n.t('日志聚类的优势')}</h3>
          <p>1. {$i18n.t('有利于发现日志中的规律和共性问题，方便从海量日志中排查问题，定位故障')}</p>
          <p>
            2. {$i18n.t('可从海量日志中，提取共性部分同时保留独立信息以便于减少存储成本，最多可减少 10% 的存储成本')}
          </p>
          <p>3. {$i18n.t('当版本变更时，可快速定位变更后新增问题')}</p>
          <TButton
            style='margin-top: 32px;'
            theme='primary'
            onClick={this.handleAccessCluster}
          >
            {$i18n.t('接入日志聚类')}
          </TButton>
        </div>
        <div class='right-box'>
          <img
            alt='日志聚类'
            src={clusterImg}
          />
        </div>
      </div>
    );
  }
}
