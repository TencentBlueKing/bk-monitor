import { listApplication, listApplicationAsync } from 'monitor-api/modules/rum_meta';

import type { RumApplicationAsyncItem, RumApplicationListResponse, RumAsyncMetricKey } from '../typings/home';

export function getApplications(signal: AbortSignal): Promise<RumApplicationListResponse> {
  return listApplication({}, { signal, needMessage: false });
}

export function getApplicationMetric(
  column: RumAsyncMetricKey,
  applicationIds: number[],
  start: number,
  end: number,
  signal: AbortSignal
): Promise<RumApplicationAsyncItem[]> {
  return listApplicationAsync(
    { column, application_ids: applicationIds, start_time: start, end_time: end },
    { signal, needMessage: false }
  );
}
