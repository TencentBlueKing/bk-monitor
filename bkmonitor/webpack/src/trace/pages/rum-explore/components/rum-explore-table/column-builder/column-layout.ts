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
import type { CompositeMember, IRumCompositeItem, IRumField, RumSortOrder } from '../../../typings';

/**
 * @description 去掉排序方向标记，供字段匹配和去重使用。
 * @param rule 单条排序规则，降序以减号开头
 * @returns 去掉首个减号后的字段键
 */
const getSortField = (rule: string) => (rule.startsWith('-') ? rule.slice(1) : rule);

/**
 * @description 在展示列键和接口字段键之间转换排序，保留排序方向与优先级。
 * @param sort 单条或多条排序规则，空值用于清除排序
 * @param keys 本次转换的字段键映射
 * @returns 与输入同形式的排序规则，多条规则映射到同一字段时保留第一条
 */
export const mapSortKeys = (sort: string | string[] = '', keys: ReadonlyMap<string, string>) => {
  /**
   * @description 替换单条排序规则的字段键，保留降序标记。
   * @param rule 当前排序规则
   * @returns 映射后的排序规则
   */
  const mapRule = (rule: string) => {
    const field = getSortField(rule);
    const mapped = keys.get(field) ?? field;
    return rule.startsWith('-') ? `-${mapped}` : mapped;
  };

  if (!Array.isArray(sort)) return mapRule(sort);
  const seen = new Set<string>();
  const mappedRules: string[] = [];
  for (const rule of sort) {
    if (!rule) continue;
    const mapped = mapRule(rule);
    const field = getSortField(mapped);
    if (seen.has(field)) continue;
    seen.add(field);
    mappedRules.push(mapped);
  }
  return mappedRules;
};

/**
 * @description 将请求排序映射到表头，只回显当前表格中存在的列键。
 * @param sort 请求排序，按优先级排列
 * @param sortColumns 请求字段到展示列键的映射
 * @param columnKeys 当前表格的全部展示列键
 * @returns 可回显的排序规则，单条排序未命中时返回空串
 */
export const resolveTableSort = (
  sort: string | string[] | undefined,
  sortColumns: ReadonlyMap<string, string>,
  columnKeys: ReadonlySet<string>
) => {
  const mapped = mapSortKeys(sort, sortColumns);
  if (Array.isArray(mapped)) return mapped.filter(rule => columnKeys.has(getSortField(rule)));
  return columnKeys.has(getSortField(mapped)) ? mapped : '';
};

/**
 * @description 按请求排序的优先级匹配复合列表头的分类候选。
 * @param candidates 当前列可参与分类排序的字段
 * @param sort 请求排序，降序字段带减号前缀
 * @returns 首个命中的字段和排序方向，未命中时两者均为空串
 */
export const resolveCompositeSort = (
  candidates: readonly IRumField[],
  sort: string | string[] | undefined
): { field: string; order: RumSortOrder } => {
  const rules = Array.isArray(sort) ? sort : [sort];
  for (const rule of rules) {
    if (!rule) continue;
    const field = getSortField(rule);
    if (candidates.some(item => item.name === field)) {
      return { field, order: rule.startsWith('-') ? 'desc' : 'asc' };
    }
  }
  return { field: '', order: '' };
};

/**
 * @description 按列预处理展示条件，与复合单元格按字符串匹配原始值的方式一致。
 * @param showIf 接口声明的条件字段及其候选值
 * @returns 每个条件字段对应的候选集合，未配置条件时返回空数组
 */
const resolveShowIf = (showIf: IRumCompositeItem['show_if']): CompositeMember['showIf'] => {
  return Object.entries(showIf ?? {}).map(([name, candidates]) => [
    name,
    new Set(Array.isArray(candidates) ? candidates.map(String) : []),
  ]);
};

/**
 * @description 按列解析区域配置、分析候选和排序字段。
 * @param field 展示列对应的字段
 * @param fields 完整字段索引，包含不可独立成列的成员
 * @returns 列布局和表头元信息，sections 为空时使用独立列元信息
 */
export const resolveColumnLayout = (field: IRumField | undefined, fields: ReadonlyMap<string, IRumField>) => {
  const composite = field?.composite;
  if (!Array.isArray(composite?.sections) || !composite.sections.length) {
    const analysisField = field?.is_dimensions ? field : undefined;
    return { sortField: field, analysisField, analysisFields: analysisField ? [analysisField] : [] };
  }

  /** 候选按区域内正文、标签的顺序收集，同名字段保留首次出现的位置。 */
  const analysisFieldsByName = new Map<string, IRumField>();
  /**
   * @description 解析正文或标签成员，跳过缺少字段定义的成员并保留原始下标。
   * @param items 接口声明的区域成员
   * @param sectionIndex 当前区域在原始配置中的下标
   * @param placement 成员在区域中的展示位置
   * @returns 已关联字段元信息和展示条件的成员列表
   */
  const resolveMembers = (
    items: IRumCompositeItem[] | undefined,
    sectionIndex: number,
    placement: 'badge' | 'item'
  ): CompositeMember[] => {
    if (!Array.isArray(items)) return [];
    const members: CompositeMember[] = [];
    items.forEach((item, itemIndex) => {
      const memberField = fields.get(item?.field_name);
      if (!memberField) return;
      if (memberField.is_dimensions) analysisFieldsByName.set(memberField.name, memberField);
      members.push({
        field: memberField,
        isPrimary: memberField.name === composite.primary,
        key: `${sectionIndex}:${placement}:${itemIndex}`,
        showIf: resolveShowIf(item.show_if),
        type: item.type,
      });
    });
    return members;
  };

  const sections = composite.sections.map((section, index) => ({
    index,
    items: resolveMembers(section?.items, index, 'item'),
    badges: resolveMembers(section?.badges, index, 'badge'),
    separator: typeof section?.separator === 'string' ? section.separator : '',
  }));
  const sortField = fields.get(composite.primary);
  const analysisFields = [...analysisFieldsByName.values()];
  const analysisField = analysisFieldsByName.get(composite.primary) ?? analysisFields[0];
  return { sections, sortField, analysisFields, analysisField };
};
