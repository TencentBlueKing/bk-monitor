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
import type { AggCondition, AggFunction } from 'monitor-pc/pages/query-template/typings';

/** SearchAlertResource 返回的告警存档字段。 */
export interface ResultAlertDTO {
  bk_biz_id: number | string;
  data_type?: string;
  id: string;
  items?: { expression?: string; name?: string; origin_sql?: string; query_configs?: ResultAlertQueryDTO[] }[];
  metric_display?: { id: string; name?: string }[];
}

/** 告警存档中的原始查询配置，仅声明只读详情使用的字段。 */
export interface ResultAlertQueryDTO {
  agg_condition?: (Omit<AggCondition, 'value'> & { value?: (boolean | number | string)[] })[];
  agg_dimension?: Record<string, { display_name?: string }> | string[];
  agg_interval?: number | string;
  agg_method?: string;
  alias?: string;
  functions?: (Omit<AggFunction, 'params'> & { params?: { id?: string; value: number | string }[] })[];
  metric_id?: string;
}

/** POST fta/alert/v2/alert/search/ 的响应数据。 */
export interface ResultAlertSearchDTO {
  alerts?: ResultAlertDTO[];
}
