import { checkDuplicateAppName, createApplication, getAccessInfo } from 'monitor-api/modules/rum_meta';
import { rumRecords } from 'monitor-api/modules/rum_query';

import { RUM_CHECK_MINUTES, getCollectorRoot } from '../utils/integration-check';

import type { RumAccessApp } from '../typings/access';
import type { IRumRecordListResponse } from '@/pages/rum-explore/typings';

export async function appNameExists(name: string, bizId: number, signal: AbortSignal): Promise<boolean> {
  const result = await checkDuplicateAppName({ app_name: name, bk_biz_id: bizId }, { signal, needMessage: false });
  return result.exists;
}

export function createRumApp(app: RumAccessApp): Promise<RumAccessApp> {
  return createApplication({ ...app, client_type: 'web', description: '' });
}

/** 接口按配置顺序返回地址，首项是业务默认值。仅空列表表示未配置。 */
export async function getDefaultEndpoint(bizId: number, signal: AbortSignal): Promise<string> {
  const result = await getAccessInfo({ bk_biz_id: bizId }, { signal, needMessage: false });
  if (!Array.isArray(result?.endpoints)) throw new Error('Invalid RUM access_info response');
  return getCollectorRoot(result.endpoints[0]?.endpoint);
}

/** 以每次点击的时间为准。应用下任意类型的上报记录均可用于验收。 */
export async function getLatestRumRecord(app: RumAccessApp, signal: AbortSignal) {
  const endTime = Math.floor(Date.now() / 1000);
  const result: IRumRecordListResponse = await rumRecords(
    {
      bk_biz_id: app.bk_biz_id,
      app_name: app.app_name,
      mode: 'span',
      start_time: endTime - RUM_CHECK_MINUTES * 60,
      end_time: endTime,
      filters: [],
      query_string: '',
      sort: ['-start_time'],
      offset: 0,
      limit: 1,
    },
    { signal, needMessage: false }
  );
  // 只有合法的空列表才能判定为无数据，响应异常时由侧栏提示查询失败。
  if (!Array.isArray(result?.list)) throw new Error('Invalid RUM list_records response');
  return result.list[0] ?? null;
}
