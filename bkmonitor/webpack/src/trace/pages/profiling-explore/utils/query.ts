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

import {
  createApplicationQueryState,
  restoreApplicationQueryState,
  restoreWhere,
  toFilterLabels,
} from './application-query';
import { createCollectionQueryState, restoreCollectionQuery } from './collection';
import { createViewState, restoreViewState } from './profile-view';

import type { ProfileQuery, QueryState, SelectionRange } from '../types';

export { buildProfileQuery, defaultTimeRange } from './application-query';
import type { FileQueryState } from '../types/file';
export { createViewState } from './profile-view';

export function buildFileQuery(state: QueryState, bizId: number, range: SelectionRange): ProfileQuery {
  return {
    bk_biz_id: bizId,
    global_query: true,
    profile_id: state.file.profileId,
    data_type: state.file.dataType,
    agg_method: state.file.aggregation,
    start: range[0] * 1000,
    end: range[1] * 1000,
    filter_labels: toFilterLabels([...state.file.where, ...state.file.commonWhere]),
    diff_filter_labels: {},
    is_compared: false,
  };
}

export function createFileQueryState(): FileQueryState {
  return {
    profileId: '',
    fileName: '',
    pendingTimeRange: false,
    dataType: '',
    aggregation: 'AVG',
    where: [],
    commonWhere: [],
    view: { ...createViewState(), tab: 'file' },
  };
}

export function createQueryState(timezone: string): QueryState {
  return {
    ...createApplicationQueryState(timezone),
    file: createFileQueryState(),
    collection: createCollectionQueryState(),
  };
}

export function restoreQueryState(value: unknown, timezone: string): QueryState {
  const defaults = createQueryState(timezone);
  if (!value || typeof value !== 'object') return defaults;
  const input = value as Partial<QueryState>;
  return {
    ...restoreApplicationQueryState(input, timezone),
    collection: restoreCollectionQuery(input.collection),
    file: {
      ...defaults.file,
      profileId: typeof input.file?.profileId === 'string' ? input.file.profileId : '',
      fileName: typeof input.file?.fileName === 'string' ? input.file.fileName : '',
      pendingTimeRange: input.file?.pendingTimeRange === true,
      dataType: typeof input.file?.dataType === 'string' ? input.file.dataType : '',
      aggregation: ['AVG', 'SUM', 'LAST'].includes(input.file?.aggregation)
        ? input.file.aggregation
        : defaults.file.aggregation,
      where: restoreWhere(input.file?.where),
      commonWhere: restoreWhere(input.file?.commonWhere),
      view: { ...restoreViewState(input.file?.view), tab: 'file' },
    },
  };
}
