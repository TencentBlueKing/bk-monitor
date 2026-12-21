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
