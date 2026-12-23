import { type PropType, computed, defineComponent, onScopeDispose, shallowRef, useTemplateRef } from 'vue';

import { Button, Input, Message, Popover } from 'bkui-vue';
import { AngleDown, EditLine } from 'bkui-vue/lib/icon';
import { useI18n } from 'vue-i18n';

import { updateAppBasicInfo } from '../services/app-config';
import UserDisplayNameTags from '@/components/collapse-tags/user-display-name-tags';
import UserSelector from '@/components/user-selector/user-selector';

import type { AppBasicInfoChange, IRumAppConfig } from '../../typings/rum-app-config';

import './app-info-field.scss';

export default defineComponent({
  name: 'RumAppInfoField',
  props: {
    app: { type: Object as PropType<IRumAppConfig>, required: true },
    field: { type: String as PropType<keyof AppBasicInfoChange>, required: true },
    editable: Boolean,
  },
  emits: { change: (_change: AppBasicInfoChange) => true },
  setup(props, { emit }) {
    const { t } = useI18n();
    const label = computed(() => ({
      app_alias: t('应用别名'),
      description: t('应用描述'),
      owners: t('负责人'),
    })[props.field]);
    const trigger = useTemplateRef<HTMLButtonElement>('trigger');
    const editing = shallowRef(false);
    const saving = shallowRef(false);
    const text = shallowRef('');
    const owners = shallowRef<string[]>([]);
    const invalidAlias = computed(() => props.field === 'app_alias' && !text.value.trim());
    let disposed = false;
    onScopeDispose(() => {
      disposed = true;
    });

    function toggle() {
      if (!props.editable || saving.value) return;
      if (!editing.value) {
        // 人员选择器只操作草稿，取消和保存失败都不影响页头已生效的名单。
        if (props.field === 'owners') owners.value = [...(props.app.owners || [])];
        else text.value = props.app[props.field] || '';
      }
      editing.value = !editing.value;
    }

    function cancel() {
      if (!saving.value) editing.value = false;
    }

    function handleOutside({ event }: { event: MouseEvent }) {
      if (!editing.value) return;
      const path = event.composedPath();
      if (path.includes(trigger.value)) return;
      // 人员选择器将候选面板挂载在气泡外，点击候选人仍属于本次编辑。
      if (props.field === 'owners' && path.some(el => (el as Element).classList?.contains('bk-user-selector-popover'))) return;
      cancel();
    }

    async function save() {
      if (!props.editable || !editing.value || saving.value || invalidAlias.value) return;
      const { app, field } = props;
      // setup 会更新应用的最近修改人，打开后直接确认不应产生变更记录。
      const unchanged = field === 'owners'
        ? owners.value.length === (app.owners?.length || 0) && owners.value.every((owner, i) => owner === app.owners[i])
        : text.value.trim() === (app[field] || '');
      if (unchanged) {
        cancel();
        return;
      }
      const patch = field === 'owners' ? { owners: owners.value } : { [field]: text.value.trim() };
      saving.value = true;
      try {
        const result = await updateAppBasicInfo({
          bk_biz_id: app.bk_biz_id,
          app_name: app.app_name,
          ...patch,
        });
        if (disposed) return;
        // setup 返回完整应用，只合并当前字段，避免覆盖其他编辑或权限信息。
        if (field === 'owners' ? !Array.isArray(result?.owners) : typeof result?.[field] !== 'string') {
          Message({ theme: 'error', message: t('保存失败') });
          return;
        }
        emit('change', { [field]: result[field] });
        editing.value = false;
        Message({ theme: 'success', message: t('保存成功') });
      } catch {
        // 请求层已提示错误，保留草稿供重试。
      } finally {
        saving.value = false;
      }
    }

    return { t, label, editing, saving, text, owners, invalidAlias, toggle, cancel, handleOutside, save };
  },
  render() {
    const { app, field, label, t } = this;
    const collapseOwners = field === 'owners' && app.owners?.length > 2;
    const value = field === 'owners' && app.owners?.length ? (
      <UserDisplayNameTags
        key={JSON.stringify(app.owners)}
        data={app.owners}
        enableEllipsis={collapseOwners}
      />
    ) : (
      <span class='field-text' v-overflow-tips>{field === 'owners' ? '--' : app[field] || '--'}</span>
    );

    return (
      <div class={['rum-app-info-field', { 'collapse-owners': collapseOwners }]}>
        <span class='field-label'>{label}：</span>
        {this.editable ? (
          <Popover
            width={400}
            arrow
            extCls='rum-app-info-editor'
            isShow={this.editing}
            placement='bottom'
            renderType='shown'
            theme='light'
            trigger='manual'
            onClickoutside={this.handleOutside}
            v-slots={{
              content: () => (
                <div
                  onKeydown={event => {
                    if (event.key === 'Escape') this.cancel();
                  }}
                >
                  <div class='field-editor-body'>
                    <h4>{label}</h4>
                    {field === 'owners' ? (
                      <div class='owner-selector'>
                        <UserSelector
                          v-model={this.owners}
                          disabled={this.saving}
                          multiple
                          placeholder={t('请选择负责人')}
                          renderTag={(h, user) => h('span', null, user.name)}
                        />
                        <AngleDown class='selector-arrow' />
                      </div>
                    ) : (
                      <Input
                        v-model={this.text}
                        disabled={this.saving}
                        maxlength={field === 'app_alias' ? 255 : 100}
                        resize={false}
                        type={field === 'app_alias' ? 'text' : 'textarea'}
                      />
                    )}
                    {this.invalidAlias && <span class='field-error' role='alert'>{t('应用别名不能为空')}</span>}
                  </div>
                  <div class='field-editor-footer'>
                    <Button
                      disabled={this.invalidAlias}
                      loading={this.saving}
                      size='small'
                      theme='primary'
                      onClick={this.save}
                    >
                      {t('确定')}
                    </Button>
                    <Button disabled={this.saving} size='small' onClick={this.cancel}>
                      {t('取消')}
                    </Button>
                  </div>
                </div>
              ),
            }}
          >
            <button
              ref='trigger'
              aria-expanded={this.editing}
              aria-label={t('编辑{0}', [label])}
              class='field-trigger'
              type='button'
              onClick={this.toggle}
            >
              {value}
              <EditLine class='edit-icon' />
            </button>
          </Popover>
        ) : value}
      </div>
    );
  },
});
