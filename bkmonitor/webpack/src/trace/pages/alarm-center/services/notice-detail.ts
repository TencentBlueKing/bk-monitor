import { subActionDetail } from 'monitor-api/modules/alert_v2';
import { getNoticeWay } from 'monitor-api/modules/notice_group';

interface NoticeStatus {
  status_display?: string;
  status_tips?: string | string[];
}

export interface NoticeRow {
  target: string;
  channels: Record<string, { label?: string; tip?: string }>;
}

/** 分派和标噪流水的 action_id 也可能非空，但它们不是通知父任务。 */
export function noticeTaskId(record: { operate: string; action_plugin_type?: string; action_id?: string | number }) {
  if (record.operate !== 'ACTION' || record.action_plugin_type !== 'notice' || record.action_id == null) return '';
  return String(record.action_id);
}

/** 通知渠道字典只负责翻译。旧渠道不在当前字典时仍要展示后端返回的执行状态。 */
export async function fetchNoticeDetail(bizId: number, parentId: string, signal?: AbortSignal) {
  const options = { needBiz: false, reject403: true, signal };
  const [result, ways]: [Record<string, Record<string, NoticeStatus>>, { type: string; label: string }[]] =
    await Promise.all([
      subActionDetail({ bk_biz_id: bizId, parent_action_id: parentId }, options),
      getNoticeWay({ bk_biz_id: bizId }, { ...options, needMessage: false }).catch(() => []),
    ]);
  const names = new Map((ways ?? []).map(item => [item.type, item.label]));
  const channels = new Set<string>();
  const tableData: NoticeRow[] = Object.entries(result ?? {}).map(([target, statuses]) => {
    const entries = Object.entries(statuses ?? {}).map(([channel, status]) => {
      channels.add(channel);
      const tips = status?.status_tips;
      return [channel, { label: status?.status_display, tip: Array.isArray(tips) ? tips.join(', ') : tips }] as const;
    });
    // 渠道由接口动态返回，不能平铺到行上，否则同名渠道会与接收人、表格行键冲突。
    return { target, channels: Object.fromEntries(entries) };
  });
  const tableColumns = [...channels].map(prop => ({ prop, label: names.get(prop) ?? prop }));
  return { tableData, tableColumns };
}

export type NoticeTable = Awaited<ReturnType<typeof fetchNoticeDetail>>;
