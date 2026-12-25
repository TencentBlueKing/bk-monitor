/* Copyright (C) 2021 THL A29 Limited, a Tencent company.
 * 蓝鲸智云PaaS平台 (BlueKing PaaS), MIT License. */
import type { FormInstanceFunctions, FormValidateParams } from 'tdesign-vue-next';

/** Stop a submit chain when TDesign returns field errors instead of rejecting. */
export async function assertValidForm(
  form: Pick<FormInstanceFunctions, 'validate'> | null | undefined,
  params?: FormValidateParams,
): Promise<true> {
  if (!form) throw new Error('The form is not mounted');
  const result = await form.validate(params);
  if (result !== true) throw result;
  return true;
}
