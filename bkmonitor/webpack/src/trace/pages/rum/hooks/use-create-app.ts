import { onScopeDispose, shallowReactive, shallowRef, useTemplateRef } from 'vue';

import { useI18n } from 'vue-i18n';

import { appNameExists, createRumApp } from '../services/access';

import type { RumAccessApp } from '../typings/access';
import type { Form } from 'bkui-vue';

export function useCreateApp(options: { bizId: number; onCreated: (app: RumAccessApp) => void }) {
  const { t } = useI18n();
  const formRef = useTemplateRef<InstanceType<typeof Form>>('form');
  const formData = shallowReactive({ app_name: '', app_alias: '' });
  const submitting = shallowRef(false);
  let pendingCheck: { name: string; controller: AbortController; result: Promise<boolean | string> };
  let disposed = false;

  // 直接点提交时，输入框失焦与表单提交会同时校验。只复用同名的在途请求。
  function validateName(name: string) {
    if (pendingCheck?.name === name) return pendingCheck.result;
    pendingCheck?.controller.abort();
    const controller = new AbortController();
    const result = appNameExists(name, options.bizId, controller.signal)
      .then(exists => controller.signal.aborted || !exists || t('应用名称已存在'))
      .catch(() => controller.signal.aborted || t('应用名称校验失败，请重试'))
      .finally(() => {
        if (pendingCheck?.controller === controller) pendingCheck = undefined;
      });
    pendingCheck = { name, controller, result };
    return result;
  }

  const rules = {
    app_name: [
      { required: true, message: t('应用名称不能为空'), trigger: 'blur' },
      {
        validator: (value: string) => /^[a-z0-9_.-]{1,50}$/.test(value),
        message: t('仅支持小写字母、数字、下划线、点和短横线，最多 50 个字符'),
        trigger: 'blur',
      },
      { validator: validateName, message: t('应用名称已存在'), trigger: 'blur' },
    ],
  };

  function updateAppName(name: string) {
    pendingCheck?.controller.abort();
    pendingCheck = undefined;
    formData.app_name = name.trim();
    formRef.value?.clearValidate('app_name');
  }

  async function submit() {
    if (submitting.value) return;
    submitting.value = true;
    const name = formData.app_name;
    try {
      const valid = await formRef.value?.validate().catch(() => false);
      if (!valid || disposed || name !== formData.app_name) return;
      const app = await createRumApp({
        bk_biz_id: options.bizId,
        app_name: name,
        app_alias: formData.app_alias.trim() || name,
      }).catch(() => null);
      // 创建失败沿用请求层错误反馈，保留用户已填写的表单供重试。
      if (app && !disposed) options.onCreated(app);
    } finally {
      submitting.value = false;
    }
  }

  onScopeDispose(() => {
    disposed = true;
    pendingCheck?.controller.abort();
  });
  return { formData, rules, submitting, updateAppName, submit };
}
