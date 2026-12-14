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
import UseJsonFormatter from './use-json-formatter';

import type { PrimitiveMarkMap } from '../../features/retrieval/core/marked-json';
import type { Ref } from 'vue';

/** 惰性求值：大字段拼接完整原文成本高，只在真正需要解析字段归属时执行 */
type SegmentResolveText = (() => string) | string;

type RootFieldOperator = {
  isJson: boolean;
  ref: Ref<HTMLElement>;
  value: boolean | number | object | string;
  /** 展示文本（可含时间格式化）；检索回取仍用 value 原始值 */
  stringValue?: string;
  /** 分词字段归属解析用完整原文（可长于 1000 截断展示） */
  segmentResolveText?: SegmentResolveText;
  editor?: UseJsonFormatter;
  field: any;
  precomputedSegments?: Record<string, any[]>;
  enableLeafTruncate?: boolean;
  parsedFromJsonString?: boolean;
  /** 数字 / 布尔等字面量上的检索命中，按 JSON 结构路径透传 */
  primitiveMarks?: PrimitiveMarkMap;
  resolveFieldDisplayName?: (_fieldName: string) => string;
};

type RootField = {
  name: string;
  formatter: {
    isJson: boolean;
    ref: Ref<HTMLElement>;
    value: boolean | number | object | string;
    stringValue?: string;
    segmentResolveText?: SegmentResolveText;
    field: any;
    precomputedSegments?: Record<string, any[]>;
    enableLeafTruncate?: boolean;
    parsedFromJsonString?: boolean;
    primitiveMarks?: PrimitiveMarkMap;
    resolveFieldDisplayName?: (_fieldName: string) => string;
  };
};

export default ({ fields: initialFields, onSegmentClick, onSegmentRenderUpdate }) => {
  const rootFieldOperator = new Map<string, RootFieldOperator>();
  let initEditPromise: Promise<any>;
  // json-formatter 仅在 setup 时传入 fieldList 快照；后续 Visible 增删字段必须随 rootList 同步，
  // 否则新增 Object 字段 getField 失败，分词会退化成整段 JSON。
  let fields = Array.isArray(initialFields) ? initialFields : [];

  const syncFieldsFromRootList = (rootFieldList: RootField[]) => {
    fields = rootFieldList.map(item => item.formatter.field).filter((item): item is NonNullable<typeof item> => Boolean(item));
  };

  const buildFormatterConfig = (value: RootFieldOperator) => ({
    target: value.ref,
    fields,
    jsonValue: value.value,
    onSegmentClick,
    onSegmentRenderUpdate,
    field: value.field,
    precomputedSegments: value.precomputedSegments,
    options: {
      enableLeafTruncate: !!value.enableLeafTruncate,
      parsedFromJsonString: !!value.parsedFromJsonString,
      resolveFieldDisplayName: value.resolveFieldDisplayName,
      segmentResolveText: value.segmentResolveText,
      primitiveMarks: value.primitiveMarks,
    },
  });

  const initRootOperator = (depth: number) => {
    initEditPromise = new Promise(resolve => {
      for (const value of rootFieldOperator.values()) {
        if (!value.editor) {
          value.editor = new UseJsonFormatter(buildFormatterConfig(value));
        }

        if (value.isJson && value.ref.value) {
          value.editor?.initEditor(depth);
        }

        if (!value.isJson) {
          value.editor?.destroy();
          // value.editor?.initStringAsValue();
        }
      }

      resolve(rootFieldOperator);
    });

    return initEditPromise;
  };

  const renderField = (value: RootFieldOperator, depth: number) => {
    if (!value.editor) {
      value.editor = new UseJsonFormatter(buildFormatterConfig(value));
    } else {
      value.editor.update(buildFormatterConfig(value));
    }

    if (value.isJson && value.ref.value) {
      value.editor.initEditor(depth);
      value.editor.setValue.call(value.editor, depth);
    }

    if (!value.isJson) {
      // 优先用 stringValue 渲染（时间格式化后的展示串）；jsonValue 仍保留原始 value
      value.editor.initStringAsValue((value.stringValue ?? value.value) as string);
    }
  };

  const setEditor = (depth: number) => {
    for (const value of rootFieldOperator.values()) {
      renderField(value, depth);
    }
  };

  // Time-format toggles do not add fields or change the raw JSON schema.
  const refreshRootFields = (rootFields: RootField[], depth: number) => {
    for (const { name, formatter } of rootFields) {
      const current = rootFieldOperator.get(name);
      if (!current) continue;
      Object.assign(current, formatter);
      renderField(current, depth);
    }
  };

  const destroy = () => {
    for (const value of rootFieldOperator.values()) {
      if (value.isJson && value.ref.value) {
        value.editor?.destroy();
      }

      if (!value.isJson) {
        value.editor?.destroy();
      }
    }
  };

  const updateRootFieldOperator = (rootFieldList: RootField[], depth: number) => {
    syncFieldsFromRootList(rootFieldList);

    for (const fieldItem of rootFieldList) {
      const { name, formatter } = fieldItem;
      if (rootFieldOperator.has(name)) {
        Object.assign(rootFieldOperator.get(name), {
          isJson: formatter.isJson,
          ref: formatter.ref,
          value: formatter.value,
          stringValue: formatter.stringValue,
          segmentResolveText: formatter.segmentResolveText,
          field: formatter.field,
          precomputedSegments: formatter.precomputedSegments,
          enableLeafTruncate: formatter.enableLeafTruncate,
          parsedFromJsonString: formatter.parsedFromJsonString,
          primitiveMarks: formatter.primitiveMarks,
          resolveFieldDisplayName: formatter.resolveFieldDisplayName,
        });

        rootFieldOperator.get(name).editor?.update(buildFormatterConfig(rootFieldOperator.get(name)));
      } else {
        rootFieldOperator.set(name, {
          isJson: formatter.isJson,
          ref: formatter.ref,
          value: formatter.value,
          stringValue: formatter.stringValue,
          segmentResolveText: formatter.segmentResolveText,
          field: formatter.field,
          precomputedSegments: formatter.precomputedSegments,
          enableLeafTruncate: formatter.enableLeafTruncate,
          parsedFromJsonString: formatter.parsedFromJsonString,
          primitiveMarks: formatter.primitiveMarks,
          resolveFieldDisplayName: formatter.resolveFieldDisplayName,
        });
      }
    }

    for (const key of rootFieldOperator.keys()) {
      if (!rootFieldList.some(f => f.name === key)) {
        const target = rootFieldOperator.get(key).editor;
        target?.destroy?.();
        rootFieldOperator.delete(key);
      }
    }

    return initRootOperator(depth);
  };

  const setExpand = (depth: number) => {
    for (const item of rootFieldOperator.values()) {
      if (item.isJson) {
        item.editor?.setExpand(depth);
      }
    }
  };

  return {
    updateRootFieldOperator,
    refreshRootFields,
    setExpand,
    setEditor,
    destroy,
  };
};
