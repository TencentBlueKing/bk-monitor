/* Copyright (C) 2021 THL A29 Limited, a Tencent company, MIT License. */

/**
 * 指定日志时间只在首次填写采集配置时校验。
 * 编辑已有采集项再点下一步时，样本时间对不上不应拦住已保存配置。
 */
export function shouldValidateSpecifiedLogTime(input: {
  specifiesLogTime: boolean;
  editingExistingCollection: boolean;
}): boolean {
  if (!input.specifiesLogTime) return false;
  if (input.editingExistingCollection) return false;
  return true;
}
