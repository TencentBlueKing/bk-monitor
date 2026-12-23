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
import { getMethodIdForLowerCase } from 'monitor-pc/pages/query-template/components/utils/utils';
import { MetricDetailV2, QueryConfig } from 'monitor-pc/pages/query-template/typings';

import type { ResultAlertContent, ResultAlertDetail, ResultAlertDTO, ResultAlertQueryDTO } from '../typings';

/**
 * 将告警存档转换为结果表和只读浮层所需的数据。
 * @param {ResultAlertDTO} alert - 告警搜索返回的一条存档
 * @returns {ResultAlertContent} 告警类型和存档首项的查询详情
 */
export function toResultAlertContent(alert: ResultAlertDTO): ResultAlertContent {
  return { dataType: alert.data_type, detail: readDetail(alert) };
}

/**
 * 提取存档首项的只读详情。
 * @description 旧存档首项可能只有数据含义或原始语句，查询配置缺失时返回空数组。
 * @param {ResultAlertDTO} alert - 含查询配置和指标展示名称的告警存档
 * @returns {ResultAlertDetail | undefined} 有首项时返回详情，否则返回 undefined
 */
function readDetail(alert: ResultAlertDTO): ResultAlertDetail | undefined {
  const item = alert.items?.[0];
  if (!item) return undefined;
  const { name, expression, origin_sql, query_configs } = item;
  return {
    name,
    expression,
    originSql: origin_sql,
    queries:
      query_configs
        ?.filter?.(query => query && typeof query === 'object')
        .map(query => readQuery(query, alert.metric_display)) ?? [],
  };
}

/**
 * 将存档的汇聚周期转换为秒。
 * @description 支持数值、数字字符串和秒或分钟后缀。缺失、auto 或无效值按 60 秒显示。
 * @param {number | string | undefined} interval - 存档中的汇聚周期
 * @returns {number} 展示组件使用的秒数
 */
function readInterval(interval: number | string | undefined) {
  const match = /^(\d+(?:\.\d+)?)\s*(min|m|s)?$/i.exec(String(interval ?? '').trim());
  const seconds = Number(match?.[1]) * (match?.[2]?.toLowerCase().startsWith('m') ? 60 : 1);
  return Number.isFinite(seconds) && seconds > 0 ? seconds : 60;
}

/**
 * 将一组存档查询转换为告警中心查询组件使用的模型。
 * @description 兼容维度 ID 数组和包含展示名称的映射，并将过滤值和函数参数统一转为字符串。
 * @param {ResultAlertQueryDTO} query - 告警存档中的查询配置
 * @param {ResultAlertDTO['metric_display']} metrics - 该告警的指标展示名称列表
 * @returns {QueryConfig} 只读查询配置
 */
function readQuery(query: ResultAlertQueryDTO, metrics: ResultAlertDTO['metric_display']): QueryConfig {
  const dimensions = query.agg_dimension ?? {};
  const dimensionList = Array.isArray(dimensions)
    ? dimensions.map(id => ({ id, name: id }))
    : Object.entries(dimensions).map(([id, value]) => ({ id, name: value?.display_name || id }));
  const metric = new MetricDetailV2({
    metric_id: query.metric_id,
    metric_field_name: metrics?.find?.(item => item?.id === query.metric_id)?.name,
    dimensions: dimensionList,
  });

  // 即使旧存档缺少指标 ID，周期、维度和过滤条件也可以独立展示。
  return Object.assign(new QueryConfig(metric), {
    alias: query.alias,
    metric_id: query.metric_id,
    agg_method: getMethodIdForLowerCase(query.agg_method) || 'AVG',
    agg_interval: readInterval(query.agg_interval),
    agg_dimension: dimensionList.map(({ id }) => id),
    agg_condition:
      query.agg_condition
        ?.filter?.(condition => condition?.key)
        .map(({ value, ...condition }) => ({
          ...condition,
          value: value?.map?.(String) ?? [],
        })) ?? [],
    functions:
      query.functions?.flatMap?.(fn => {
        if (!fn?.id) return [];
        const params = fn.params
          ?.filter?.(param => param?.value != null)
          .map(({ id, value }) => ({
            id: id ?? '',
            value: String(value),
          }));
        return [{ ...fn, params: params ?? [] }];
      }) ?? [],
  } satisfies Partial<QueryConfig>);
}
