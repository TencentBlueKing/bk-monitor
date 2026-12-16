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
import { computed, defineComponent, onBeforeUnmount, watch } from 'vue';

import { Button } from 'bkui-vue';
import { useI18n } from 'vue-i18n';
import { useRoute } from 'vue-router';

import BatchEdit from './components/batch-edit';
import ResultsDrawer from './components/results-drawer';
import RuleEditor from './components/rule-editor';
import SaveSummary from './components/save-summary';
import { useWorkflow } from './hooks/use-workflow';
import { useGovernanceStore } from './store/governance';
import GroupConfig from './views/group-config';
import RuleList from './views/rule-list';
import EmptyStatus from '@/components/empty-status/empty-status';
import NavBar from '@/components/nav-bar/nav-bar';
import { useAppReadonlyInject } from '@/pages/provider';
import { useAppStore } from '@/store/modules/app';

import './alarm-governance.scss';

export default defineComponent({
  name: 'AlarmGovernance',
  setup() {
    const { t } = useI18n();
    const route = useRoute();
    const app = useAppStore();
    const readonly = useAppReadonlyInject() ?? false;
    const store = useGovernanceStore();
    const flow = useWorkflow();
    const config = computed(() => route.name !== 'alarm-governance');
    const id = computed(() => (route.name === 'alarm-governance-edit' ? Number(route.params.id) : undefined));
    const scenario = computed(() =>
      process.env.NODE_ENV === 'development' ? String(route.query.governanceMock || '') : ''
    );
    function start() {
      flow.reset();
      void store.start(Number(app.bizId), scenario.value, t, readonly);
    }
    // 列表和配置页共用数据源。切换业务或 Mock 场景时重新初始化，模块内导航只清理当前编辑流程。
    watch([() => app.bizId, scenario], start, { immediate: true });
    watch(
      () => route.fullPath,
      () => flow.reset()
    );
    onBeforeUnmount(store.stop);
    return { t, config, id, store, flow, start };
  },
  render() {
    const { store, flow, t, config, id } = this;
    const editor = flow.editor.value;
    const batch = flow.batch.value;
    const denied = !store.access.view || (config && !store.access.manage);
    const title = !config ? t('告警治理') : id === undefined ? t('新建规则组') : t('编辑规则组');
    const description = t(
      '告警分派和 AI 分析分别按规则组优先级生效。标记为噪声只影响勾选的方向，同优先级下优先执行该方向的非噪声规则。独立订阅和策略自带的处理套餐不受影响。'
    );
    const clear = () => {
      flow.error.value = '';
    };
    const page = () => {
      if (store.error)
        return (
          <EmptyStatus
            scene='page'
            textMap={{ 500: store.error }}
            type='500'
            onOperation={this.start}
          />
        );
      if (!store.loading && denied)
        return (
          <EmptyStatus
            scene='page'
            showOperation={false}
            type='403'
          />
        );
      if (!config) return <RuleList flow={flow} />;
      if (store.loading)
        return (
          <div
            class='ag-loading'
            aria-busy='true'
          >
            {t('加载中…')}
          </div>
        );
      return (
        <GroupConfig
          id={id}
          key={id ?? 'add'}
          flow={flow}
        />
      );
    };
    return (
      <div class='ag-page'>
        <NavBar
          class='ag-nav'
          v-slots={{
            custom: () => (
              <div class='ag-nav-title'>
                <h1>{title}</h1>
                {!config && (
                  <span
                    class='ag-ellipsis'
                    v-tippy={description}
                  >
                    {description}
                  </span>
                )}
                {store.mockScenario && <span class='ag-mock'>Mock · {store.mockScenario}</span>}
              </div>
            ),
            append: () =>
              !config && (
                <div class='ag-buttons'>
                  <Button
                    disabled={store.loading || denied || !store.source}
                    onClick={() => {
                      flow.results.value = { history: true };
                    }}
                  >
                    <i class='ag-svg ag-history' />
                    {t('历史命中')}
                  </Button>
                  <Button
                    disabled={!store.access.manage || !store.supportsR2 || flow.busy.value}
                    theme='primary'
                    outline
                    onClick={() => {
                      flow.results.value = { focus: store.filter.group };
                    }}
                  >
                    <i class='ag-svg ag-debug' />
                    {t('全局调试')}
                  </Button>
                </div>
              ),
          }}
          callbackRouterBack={() => flow.navigate('alarm-governance')}
          needBack={config}
        />
        {!store.loading && !denied && !store.error && !store.supportsR2 && (
          <div class='ag-banner'>{t('当前环境不支持 R2，已禁用新版编辑与调试')}</div>
        )}
        {!config && !denied && (store.lookupError || store.fieldError) && (
          <div class='ag-banner'>
            {store.lookupError || store.fieldError}
            <Button
              text
              onClick={store.lookupError ? store.loadLookups : store.loadFields}
            >
              {t('重试')}
            </Button>
          </div>
        )}
        {flow.error.value && !editor && !batch && (
          <div
            class='ag-banner ag-error'
            role='alert'
          >
            {flow.error.value}
            <Button
              text
              onClick={clear}
            >
              {t('关闭')}
            </Button>
          </div>
        )}
        {page()}
        {editor && (
          <RuleEditor
            actionsOnly={!!editor.apply}
            busy={flow.busy.value}
            fieldErrors={flow.fieldErrors.value?.rows.get(editor.row.key)}
            initial={editor.row}
            requestError={flow.error.value}
            showErrors={editor.showErrors}
            onCancel={flow.closePanels}
            onEdit={clear}
            onSave={flow.saveEditor}
          />
        )}
        {batch && (
          <BatchEdit
            busy={flow.busy.value}
            field={batch.field}
            fieldErrors={batch.apply ? undefined : flow.fieldErrors.value?.rows}
            requestError={flow.error.value}
            rows={batch.rows}
            onCancel={flow.closePanels}
            onEdit={clear}
            onSave={flow.saveBatch}
          />
        )}
        {flow.entries.value.length > 0 && <SaveSummary flow={flow} />}
        {flow.results.value && (
          <ResultsDrawer
            request={flow.results.value}
            onClose={errors => {
              if (config && errors) flow.fieldErrors.value = errors;
              flow.results.value = undefined;
            }}
          />
        )}
      </div>
    );
  },
});
