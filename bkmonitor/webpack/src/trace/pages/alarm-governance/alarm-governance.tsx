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
import { useRoute, useRouter } from 'vue-router';

import BatchEdit from './components/batch-edit';
import ResultsDrawer from './components/results-drawer';
import RuleEditor from './components/rule-editor';
import { useWorkflow } from './hooks/use-workflow';
import { useGovernanceStore } from './store/governance';
import GroupConfig from './views/group-config';
import RuleList from './views/rule-list';
import EmptyStatus from '@/components/empty-status/empty-status';
import NavBar from '@/components/nav-bar/nav-bar';
import { useLatch } from '@/hooks/use-latch';
import { useAppReadonlyInject } from '@/pages/provider';
import { useAppStore } from '@/store/modules/app';

import './alarm-governance.scss';

export default defineComponent({
  name: 'AlarmGovernance',
  setup() {
    /** 国际化翻译函数 */
    const { t } = useI18n();
    /** 当前路由信息，用于判断页面类型并读取规则组 ID */
    const route = useRoute();
    const router = useRouter();
    /** 应用级 store，提供当前业务标识 */
    const app = useAppStore();
    /** 应用级只读状态注入，未注入时按可编辑处理 */
    const readonly = useAppReadonlyInject() ?? false;
    /** 治理页面共享状态 store，管理数据源、权限、目录与加载状态 */
    const store = useGovernanceStore();
    /** 编辑流程 hook，管理面板、错误与提交状态 */
    const flow = useWorkflow();
    /** 单行规则编辑器首次打开后保持挂载，关闭时只隐藏抽屉 */
    const editorOpened = useLatch(() => !!flow.editor.value);
    /** 是否处于规则组配置页（新建或编辑） */
    const config = computed(() => route.name !== 'alarm-governance');
    /** 编辑态的规则组 ID，新建时为 undefined */
    const id = computed(() => (route.name === 'alarm-governance-edit' ? Number(route.params.id) : undefined));
    /**
     * 按地址中的 groupId 定位规则组
     * @description 从告警详情跳转时使用；目标组不存在时由目录刷新回退到全部规则组
     */
    function selectQueryGroup() {
      if (route.name !== 'alarm-governance') return;
      const groupId = Number(route.query.groupId);
      const next = Number.isSafeInteger(groupId) && groupId > 0 ? groupId : 0;
      if (store.filter.group !== next) store.filter = { ...store.filter, group: next };
    }
    /**
     * 重新初始化治理数据源
     * @description 先清理当前编辑流程，再按当前业务与只读态加载权限和规则
     */
    function start() {
      flow.reset();
      void store.start(Number(app.bizId), t, readonly);
      // 切换业务会同步清空筛选，需要在其后重新应用地址中的规则组。
      selectQueryGroup();
    }
    // 列表和配置页共用数据源。切换业务时重新初始化，模块内导航只清理当前编辑流程。
    watch(() => app.bizId, start, { immediate: true });
    watch(() => route.query.groupId, selectQueryGroup);
    watch(
      () => store.filter.group,
      group => {
        if (route.name !== 'alarm-governance') return;
        const next = group > 0 ? String(group) : undefined;
        const current = typeof route.query.groupId === 'string' ? route.query.groupId : undefined;
        if (next === current) return;
        const { groupId: _, ...rest } = route.query;
        void router.replace({ query: next ? { ...rest, groupId: next } : rest });
      }
    );
    // 只在列表、新建、编辑之间切换时重置；同步 groupId 只改 query，不能清掉跨组勾选。
    watch(
      () => route.path,
      () => flow.reset()
    );
    /**
     * 清空编辑流程中的错误提示
     * @description 关闭错误横幅或编辑器内容变更时调用，仅重置错误文案
     */
    function clear() {
      flow.error.value = '';
    }
    onBeforeUnmount(store.stop);
    return { t, config, id, store, flow, start, clear, editorOpened };
  },
  render() {
    const { store, flow, t, config, id, clear, editorOpened } = this;
    /** 当前打开的单行规则编辑器状态，未打开时为 undefined */
    const editor = flow.editor.value;
    /** 当前打开的批量编辑状态，未打开时为 undefined */
    const batch = flow.batch.value;
    /** 是否无权访问页面或无权进入配置页 */
    const denied = !store.access.view || (config && !store.access.manage);
    /** 导航栏标题，随列表页、新建与编辑态切换 */
    const title = !config ? t('告警治理') : id === undefined ? t('新建规则组') : t('编辑规则组');
    /** 列表页标题旁的规则说明文案，空间不足时省略并悬停展示全文 */
    const description = t(
      '处理方式按优先级生效，最终被标记为噪声的告警将不会执行任何动作（包括：告警通知、处理套餐、告警分派、AI 分析、故障分析等）'
    );
    /**
     * 选择并渲染当前主体内容
     * @description 依次处理数据源错误、无权限、列表页、加载中与配置页分支
     * @returns 主体区域的 JSX 节点
     */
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
                <span
                  class='ag-nav-heading'
                  aria-level={1}
                  role='heading'
                >
                  {title}
                </span>
                {!config && (
                  <>
                    <span
                      class='ag-divider'
                      aria-hidden='true'
                    />
                    <span
                      class='ag-nav-description'
                      v-overflow-tips={{ theme: 'dark text-wrap', allowHTML: false }}
                    >
                      {description}
                    </span>
                  </>
                )}
              </div>
            ),
            append: () =>
              !config && (
                <div class='ag-nav-actions'>
                  <Button
                    disabled={store.loading || !!store.error || denied || !store.source}
                    onClick={() => {
                      flow.results.value = { history: true };
                    }}
                  >
                    <i
                      class='icon-monitor icon-History ag-history-icon'
                      aria-hidden='true'
                    />
                    {t('历史命中')}
                  </Button>
                  <Button
                    disabled={
                      store.loading || !!store.error || !store.access.manage || !store.supportsR2 || flow.busy.value
                    }
                    theme='primary'
                    outline
                    onClick={() => {
                      flow.results.value = { focus: store.filter.group };
                    }}
                  >
                    <i
                      class='icon-monitor icon-a-debugtiaoshi ag-debug-icon'
                      aria-hidden='true'
                    />
                    {t('全局调试')}
                  </Button>
                </div>
              ),
          }}
          callbackRouterBack={() => flow.navigate('alarm-governance')}
          needBack={config}
        />
        {!store.loading && !denied && !store.error && !store.supportsR2 && (
          <div class='ag-page-banner'>{t('当前环境不支持 R2，已禁用新版编辑与调试')}</div>
        )}
        {!denied && !store.error && (store.lookupError || (!config && store.fieldError)) && (
          <div class='ag-page-banner'>
            {store.lookupError || store.fieldError}
            <Button
              text
              onClick={store.lookupError ? store.loadLookups : store.loadFields}
            >
              {t('重试')}
            </Button>
          </div>
        )}
        {!config && flow.error.value && !editor && !batch && (
          <div
            class='ag-page-banner is-error'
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
        {editorOpened && (
          <RuleEditor
            actionsOnly={!!editor?.apply}
            busy={flow.busy.value}
            fieldErrors={editor ? flow.fieldErrors.value?.rows.get(editor.row.key) : undefined}
            initial={editor?.row}
            isShow={!!editor}
            requestError={flow.error.value}
            showErrors={editor?.showErrors}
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
        {flow.results.value && (
          <ResultsDrawer
            request={flow.results.value}
            onClose={errors => {
              if (config && errors) {
                flow.fieldErrors.value = errors;
                flow.error.value = errors.form || '';
              }
              flow.results.value = undefined;
            }}
          />
        )}
      </div>
    );
  },
});
