/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 * Copyright (C) 2021 THL A29 Limited, a Tencent company. All rights reserved.
 * Licensed under the MIT License.
 */
import { GradeFieldValueType, type GradeConfiguration } from './interface';

type GradeField = {
  field_name: string;
  field_type: string;
  es_doc_values?: boolean;
};

export const isGradeField = (field: GradeField, isCustomReport = false) =>
  field.es_doc_values &&
  (field.field_type === 'keyword' ||
    (isCustomReport &&
      field.field_name === 'severity_number' &&
      ['int', 'integer', 'long'].includes(field.field_type)));

export const getDefaultGradeOption = (fields: GradeField[] = [], isCustomReport = false): GradeConfiguration => {
  const option: GradeConfiguration = {
    disabled: false,
    type: 'normal',
    field: null,
    fieldType: 'string',
    valueType: GradeFieldValueType.VALUE,
    settings: [
      {
        id: 'level_1',
        color: '#D46D5D',
        name: 'fatal',
        regExp: '/\\b(?:FATAL|CRITICAL|EMERGENCY)\\b/i',
        fieldValue: [],
        enable: true,
      },
      {
        id: 'level_2',
        color: '#F59789',
        name: 'error',
        regExp: '/\\b(?:ERROR|ERR|FAIL(?:ED|URE)?)\\b/i',
        fieldValue: [],
        enable: true,
      },
      {
        id: 'level_3',
        color: '#F5C78E',
        name: 'warn',
        regExp: '/\\b(?:WARNING|WARN|ALERT|NOTICE)\\b/i',
        fieldValue: [],
        enable: true,
      },
      {
        id: 'level_4',
        color: '#6FC5BF',
        name: 'info',
        regExp: '/\\b(?:INFO|INFORMATION)\\b/i',
        fieldValue: [],
        enable: true,
      },
      {
        id: 'level_5',
        color: '#92D4F1',
        name: 'debug',
        regExp: '/\\b(?:DEBUG|DIAGNOSTIC)\\b/i',
        fieldValue: [],
        enable: true,
      },
      {
        id: 'level_6',
        color: '#A3B1CC',
        name: 'trace',
        regExp: '/\\b(?:TRACE|TRACING)\\b/i',
        fieldValue: [],
        enable: true,
      },
      {
        id: 'others',
        color: '#DCDEE5',
        name: 'others',
        regExp: '--',
        fieldValue: [],
        enable: true,
      },
    ],
  };

  if (!isCustomReport) return option;

  const gradeFields = fields.filter(field => isGradeField(field, isCustomReport));
  const field =
    gradeFields.find(item => item.field_name === 'severity_text') ??
    gradeFields.find(item => item.field_name === 'severity_number');
  if (!field) return option;

  option.type = 'custom';
  option.field = field.field_name;
  option.fieldType = field.field_type;
  option.valueType = field.field_name === 'severity_text' ? GradeFieldValueType.REGEXP : GradeFieldValueType.VALUE;
  if (option.valueType === GradeFieldValueType.VALUE) {
    option.settings.forEach((setting, index) => {
      if (setting.id !== 'others') {
        setting.fieldValue = Array.from({ length: 4 }, (_, offset) => String(21 - index * 4 + offset));
      }
    });
  }
  return option;
};
