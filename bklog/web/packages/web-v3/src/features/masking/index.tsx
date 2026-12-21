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
import { MessagePlugin as TDesignMessage, Button as Button } from 'tdesign-vue-next';
import { ServicesInstance } from '@/platform/services';
import { includesValue } from '@/shared/utils/typed-record';
import { usePageChangeDetector } from '@/shared/composables/use-page-change-detector';
import { hasChangesSince } from '@/shared/lib/change-detector';

import { Component, Ref } from 'vue-property-decorator';
import { Component as tsc } from 'vue-tsx-support';




import { renderDrawerFormSkeleton } from '@/shared/ui/loading/drawer-skeleton';
import { Z_INDEX_LAYERS } from '@/shared/global/overlay/z-index-manager.js';
import MaskingField from './components/masking-field';

import './index.scss';

interface IProps {
  value: boolean;
}

Component.registerHooks(['beforeRouteEnter']);
@Component
export default class FieldMaskingSeparate extends tsc<IProps> {
  submitLoading = false;
  private disposed = false;

  beforeUnmount() {
    this.disposed = true;
  }

  curCollect = {
    index_set_id: '',
  };

  @Ref('maskingField') private readonly maskingFieldRef!: MaskingField;
  private baseline?: ReturnType<MaskingField['getQueryConfigParams']>;

  created() {
    usePageChangeDetector({
      hasChanges: () => this.submitLoading || !!this.maskingFieldRef?.isShowRuleSideslider ||
        (this.baseline !== undefined && hasChangesSince(this.baseline, this.maskingFieldRef.getQueryConfigParams())),
    });
    this.curCollect = {
      index_set_id: this.$route.params.indexSetId,
    };
  }

  /** 是否不显示 已同步 X 个脱敏结果 */
  get isHiddenSyncNum() {
    return includesValue(['bkdata-index-set-masking', 'es-index-set-masking'], this.$route.name);
  }

  /** 进入路由前判断是否是灰度业务 */
  beforeRouteEnter(_from: unknown, _to: unknown, next: (arg0: (vm: { $router: any; }) => void) => void) {
    next((vm: { $router: any; }) => {
      const { $router } = vm;
      if (!useApplicationStore().isShowMaskingTemplate) {
        $router.push({
          name: 'retrieve',
        });
      }
    });
  }

  async submitSelectRule(stepChange = false) {
    if (this.submitLoading || !this.baseline) return;
    const data = this.maskingFieldRef.getQueryConfigParams();
    const isUpdate = this.maskingFieldRef.isUpdate;
    if (!(data.field_configs.length || isUpdate)) {
      this.$router.go(-1);
      return;
    } // 非更新状态且没有任何字段选择规则 直接下一步
    let requestStr = isUpdate ? ServicesInstance.masking.updateDesensitizeConfig : ServicesInstance.masking.createDesensitizeConfig;
    if (!data.field_configs.length && isUpdate) {
      requestStr = ServicesInstance.masking.deleteDesensitizeConfig;
    } // 无任何字段且是更新时 则删除当前索引集配置
    try {
      this.submitLoading = true;
      const res = await requestStr({
        params: { index_set_id: this.curCollect?.index_set_id },
        data,
      });
      if (this.disposed || !res.result) return;
      this.baseline = data;
      if (stepChange) {
        this.submitLoading = false;
        TDesignMessage("success", { content: this.$t('操作成功') });
        this.$router.go(-1);
      }
    } catch {
      // 提交失败时保留当前配置，错误由请求层统一处理
    } finally {
      this.submitLoading = false;
    }
  }

  cancelSelectRule() {
    this.$router.go(-1);
  }

  render() {
    return (
      <div
        class='filed-masking-container'
        v-loading={{
          loading: this.submitLoading,
          indicator: renderDrawerFormSkeleton,
          zIndex: Z_INDEX_LAYERS.PAGE_TOP,
        }}
      >
        <div class='masking-field-box'>
          <MaskingField
            ref='maskingField'
            collectData={this.curCollect}
            isHiddenSyncNum={this.isHiddenSyncNum}
            isIndexSetMasking={false}
            onInitEditComparedData={() => { this.baseline = this.maskingFieldRef.getQueryConfigParams(); }}
            onChangeData={() => this.submitSelectRule()}
          />
        </div>
        <div class='submit-content'>
          <Button
            theme='primary'
            onClick={() => this.submitSelectRule(true)}
          >
            {this.$t('应用')}
          </Button>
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
