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
import { useCollectionStore } from '@/app/state/domains/collection-store';


import { Button as Button } from 'tdesign-vue-next';
import { ServicesInstance } from '@/platform/services';

import { Component, Emit, Prop, Ref } from 'vue-property-decorator';
import { Component as tsc } from 'vue-tsx-support';




import { createChangeDetector } from '@/shared/lib/change-detector';
import MaskingField from '../../masking/components/masking-field';

import './step-masking.scss';

interface IProps {
  value: boolean;

  // Public props/events already installed by the source decorators.
  "operateType": string;
  "isFinishCreateStep"?: boolean;
  "onStepChange"?: (value: "" | "back") => void;
  "onChangeIndexSetId"?: (value0: any) => void;
}

@Component
export default class StepMasking extends tsc<IProps> {
  @Prop({ type: String, required: true }) operateType!: string;
  @Prop({ type: Boolean, default: false }) isFinishCreateStep!: boolean;

  submitLoading = false;
  private disposed = false;

  beforeUnmount() {
    this.disposed = true;
  }
  /** 应用模式下 是否请求了接口 */
  isApplicationSubmit = false;

  changeDetector: ReturnType<typeof createChangeDetector> | null = null;

  @Ref('maskingField') private readonly maskingFieldRef!: HTMLElement; // 移动到分组实例

  get curCollect() {
    return useCollectionStore().curCollect;
  }

  get isShowJump() {
    return this.$route.query?.type !== 'masking';
  }

  @Emit('step-change')
  emitStepChange() {
    if (this.isApplicationSubmit && !this.isShowJump) {
      (this as any).messageSuccess(this.$t('保存成功'));
    }
    return this.isShowJump ? '' : 'back';
  }

  initEditCompared() {
    this.changeDetector = createChangeDetector(() => (this.maskingFieldRef as any).getQueryConfigParams());
    this.changeDetector.captureBaseline();
  }

  getIsUpdateSubmitValue(leavingPage = false) {
    const field = this.maskingFieldRef as any;
    if (!field || field.tableLoading) {
      return leavingPage;
    }
    if (leavingPage && (this.submitLoading || field.isShowRuleSideslider)) return true;
    return this.changeDetector?.hasChanges() ?? true;
  }

  /** 导航切换提交函数 */
  stepSubmitFun(callback: ((arg0: boolean) => void)|undefined) {
    this.submitSelectRule(false, callback);
  }
  /** 提交脱敏 */
  async submitSelectRule(stepChange = false, callback?: ((arg0: boolean) => void)|undefined) {
    const data = (this.maskingFieldRef as any).getQueryConfigParams();
    const isUpdate = (this.maskingFieldRef as any).isUpdate;
    if (!(data.field_configs.length || isUpdate)) {
      this.isApplicationSubmit = true;
      this.initEditCompared();
      if (callback) return callback(true);
      if (this.isFinishCreateStep) {
        this.cancelSelectRule();
      } else {
        this.emitStepChange();
      }
      return;
    } // 非更新状态且没有任何字段选择规则 直接下一步
    let requestStr = isUpdate ? ServicesInstance.masking.updateDesensitizeConfig : ServicesInstance.masking.createDesensitizeConfig;
    if (!data.field_configs.length && isUpdate) {
      requestStr = ServicesInstance.masking.deleteDesensitizeConfig;
    } // 无任何字段且是更新时 则删除当前索引集配置
    try {
      this.submitLoading = true;
      const markSaved = this.changeDetector?.prepareBaseline();
      const res = await requestStr({
        params: { index_set_id: this.curCollect?.index_set_id },
        data,
      });
      if (this.disposed || !res.result) return callback?.(false);
      markSaved?.();
      if (this.changeDetector?.hasChanges()) return callback?.(false);
      this.$emit('change-index-set-id', this.curCollect?.index_set_id || '');
      if (callback) {
        callback(true);
        return;
      }
      if (stepChange) {
        this.isApplicationSubmit = true;
        this.emitStepChange();
      } else {
        this.cancelSelectRule();
      }
    } catch {
      callback?.(false);
    } finally {
      this.submitLoading = false;
    }
  }

  /** 跳过 */
  handleNextPage() {
    this.emitStepChange();
  }

  /** 取消 回到列表里 */
  cancelSelectRule() {
    this.$router.push({
      name: 'collection-item',
      query: {
        spaceUid: useApplicationStore().spaceUid,
      },
    });
  }

  render() {
    return (
      <div class='filed-masking-container'>
        <div class='masking-field-box'>
          <MaskingField
            ref='maskingField'
            collectData={this.curCollect}
            operateType={this.operateType}
            onChangeData={() => this.submitSelectRule()}
            onInitEditComparedData={() => this.initEditCompared()}
          />
        </div>
        <div class='submit-content'>
          {this.isFinishCreateStep ? (
            <Button
              loading={this.submitLoading}
              theme='primary'
              onClick={() => this.submitSelectRule()}
            >
              {this.$t('应用')}
            </Button>
          ) : (
            <div>
              <Button
                loading={this.submitLoading}
                theme='primary'
                onClick={() => this.submitSelectRule(true)}
              >
                {this.isShowJump ? this.$t('下一步') : this.$t('应用')}
              </Button>
              {this.isShowJump && (
                <Button
                  loading={this.submitLoading}
                  theme='default'
                  onClick={() => this.handleNextPage()}
                >
                  {this.$t('跳过')}
                </Button>
              )}
            </div>
          )}
          <Button
            theme='default'
            onClick={() => this.cancelSelectRule()}
          >
            {this.$t('取消')}
          </Button>
        </div>
      </div>
    );
  }
}
