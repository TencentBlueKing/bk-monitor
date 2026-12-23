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
import { searchAlert } from 'monitor-api/modules/alert_v2';

import { toResultAlertContent } from '../utils/result-alert-content';

import type { ResultAlertContent, ResultAlertSearchDTO, ResultRow, TimeWindow } from '../typings';

const hour = 3600;

/**
 * 批量读取当前业务中的告警存档。
 * @description 通过 SearchAlertResource（POST fta/alert/v2/alert/search/）按字符串告警 ID 查询当前业务的存档。
 * @param {number} bizId - 样本所在业务 ID
 * @param {ResultRow['sample'][]} samples - 已渲染行中待补的非空样本批次
 * @param {TimeWindow} range - 样本和告警 ID 都无法提供时间时使用的秒级窗口
 * @param {AbortSignal} signal - 业务切换、重新查询或抽屉卸载时的取消信号
 * @returns {Promise<Map<string, ResultAlertContent>>} 按字符串告警 ID 索引的存档内容
 */
export async function fetchResultAlertContent(
  bizId: number,
  samples: ResultRow['sample'][],
  range: TimeWindow,
  signal: AbortSignal
) {
  const ids = new Set(samples.map(({ id }) => id));
  let start = Infinity;
  let end = -Infinity;
  for (const { id, time } of samples) {
    // 告警搜索按时间定位索引分片，窗口需同时覆盖样本发生时间和 ID 中的建档时间。
    const creationTime = /^[1-9]\d{10,}$/.test(id) ? Number(id.slice(0, 10)) : undefined;
    const timestamps = [time, creationTime].filter(
      (value): value is number => typeof value === 'number' && value > 0 && Number.isSafeInteger(value)
    );
    start = Math.min(start, ...(timestamps.length ? timestamps : [range[0]]));
    end = Math.max(end, ...(timestamps.length ? timestamps : [range[1]]));
  }

  const { alerts }: ResultAlertSearchDTO = await searchAlert(
    {
      bk_biz_id: bizId,
      bk_biz_ids: [bizId],
      conditions: [{ key: 'id', method: 'eq', value: [...ids] }],
      start_time: Math.max(1, start - hour),
      end_time: end + hour,
      page: 1,
      page_size: ids.size,
      allow_partial: false,
      show_overview: false,
      show_aggs: false,
    },
    { signal, needBiz: false, needMessage: false, reject403: true }
  );

  // 回包可能乱序或缺少记录，只保留请求业务及 ID 集合内的告警。
  const content = new Map<string, ResultAlertContent>();
  for (const alert of alerts ?? []) {
    if (Number(alert.bk_biz_id) === bizId && ids.has(alert.id)) {
      content.set(alert.id, toResultAlertContent(alert));
    }
  }
  return content;
}
