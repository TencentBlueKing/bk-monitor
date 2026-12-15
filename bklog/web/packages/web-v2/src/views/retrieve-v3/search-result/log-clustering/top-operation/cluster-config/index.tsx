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

import { computed, defineComponent, inject, ref } from 'vue';
import useLocale from '@/hooks/use-locale';
import { quixPage } from '../../quix-page';
import EditConfig from './edit-config';
import DisableDialog from './disable-dialog';
import './index.scss';

export default defineComponent({
  name: 'ClusterConfig',
  components: {
    EditConfig,
    DisableDialog,
  },
  props: {
    indexId: {
      type: String,
      require: true,
    },
    totalFields: {
      type: Array,
      default: () => [],
    },
    isExternal: {
      type: Boolean,
      default: false,
    },
  },
  setup(props, { emit, expose }) {
    const { t } = useLocale();
    const quix = inject(quixPage, undefined);

    const showEditConfig = ref(false);
    const showDisableDialog = ref(false);

    /** 旧链路没有 quix 状态，不提供停用入口；配置更新中置灰 */
    const disableEntry = computed(() => {
      const phase = quix?.value?.phase;
      if (phase === 'running' || phase === 'enabling' || phase === 'reopening') return 'enabled';
      if (phase === 'updating') return 'disabled';
      return null;
    });

    const handleShowEditConfig = () => {
      showEditConfig.value = true;
    };

    const handleBeforeClose = () => {
      setTimeout(() => {
        showEditConfig.value = false;
      });
    };

    const handleOpenDisableDialog = (e: MouseEvent) => {
      e.stopPropagation();
      if (disableEntry.value !== 'enabled') return;
      showDisableDialog.value = true;
    };

    const handleDisableSuccess = () => {
      showEditConfig.value = false;
      emit('status-change');
    };

    expose({
      show: handleShowEditConfig,
    });

    const renderSliderHeader = () => (
      <div
        class='cluster-config-slider-header'
        slot='header'
      >
        <span>{t('聚类设置')}</span>
        {disableEntry.value && (
          <span
            class='cluster-disable-entry'
            v-bk-tooltips={{
              content:
                disableEntry.value === 'disabled'
                  ? t('聚类配置正在更新，请完成后再停用')
                  : t('停止聚类并删除聚类告警策略和邮件订阅，原始日志不受影响'),
              placement: 'bottom-end',
            }}
          >
            <bk-button
              theme='danger'
              size='small'
              outline
              disabled={disableEntry.value === 'disabled'}
              on-click={handleOpenDisableDialog}
            >
              {t('停用聚类')}
            </bk-button>
          </span>
        )}
      </div>
    );

    return () => (
      <div
        class='cluster-config-operate-main'
        on-click={handleShowEditConfig}
      >
        <log-icon
          type='setting-line'
          class='icon'
        />
        <span>{t('聚类设置')}</span>
        <bk-sideslider
          ext-cls='cluster-config-slider'
          is-show={showEditConfig.value}
          before-close={handleBeforeClose}
          quick-close={true}
          width={1140}
        >
          {renderSliderHeader()}
          <div slot='content'>
            <edit-config
              indexId={props.indexId}
              totalFields={props.totalFields}
              isExternal={props.isExternal}
              on-close={() => (showEditConfig.value = false)}
            />
          </div>
        </bk-sideslider>
        {disableEntry.value && (
          <DisableDialog
            value={showDisableDialog.value}
            indexId={props.indexId}
            on-input={(visible: boolean) => (showDisableDialog.value = visible)}
            on-success={handleDisableSuccess}
            on-failed={() => emit('status-change')}
          />
        )}
      </div>
    );
  },
});
