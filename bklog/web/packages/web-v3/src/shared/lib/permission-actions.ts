/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 * License for 蓝鲸智云PaaS平台 (BlueKing PaaS):
 * ---------------------------------------------------
 * Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
 * documentation files (the "Software"), to deal in the Software without restriction, including without limitation
 * the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and
 * to permit persons to whom the Software is furnished to do so, subject to the following conditions:
 * The above copyright notice and this permission notice shall be included in all copies or substantial portions of
 * the Software.
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO
 * THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF
 * CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS
 * IN THE SOFTWARE.
 */

import { isPermissionFailure, type PermissionFailure } from '@/platform/http/permission';

type PermissionStore = {
  spaceUid?: string | number;
  userMeta?: { bk_tenant_id?: string };
  updateState: (state: { authDialogData: unknown }) => void;
  getApplyData: (params: unknown) => Promise<{ data: Application }>;
  checkAllowed: (params: unknown) => Promise<{ isAllowed: boolean }>;
  checkAndGetData: (params: unknown) => Promise<{ isAllowed: boolean; data?: Application }>;
};
type Application = { apply_url?: string; apply_data?: PermissionFailure['apply_data'] };
type IamSettings = { BK_IAM_URL?: string; BK_IAM_APPLY_URL?: string; location?: { origin?: string } };

function asUrl(value: unknown, base?: string) {
  if (typeof value !== 'string' || !/^(?:https?:\/\/|\/(?!\/))/i.test(value) ||
      /[\\\s]/.test(value) || value.includes('${')) return;
  try {
    const url = new URL(value, base);
    if (/^https?:$/.test(url.protocol) && !url.username && !url.password) return url;
  } catch {
    // Some deployments do not configure a permission center.
  }
}

/** Only navigate to the application or the configured IAM origins, never to arbitrary error text. */
export function permissionTarget(input?: Application | PermissionFailure, settings: IamSettings = globalThis.window as IamSettings) {
  if (isPermissionFailure(input) && (input.kind === 'restricted' || input.subject === 'operator')) return;
  const origin = settings?.location?.origin;
  const center = asUrl(settings?.BK_IAM_URL, origin);
  const apply = asUrl(settings?.BK_IAM_APPLY_URL, origin);
  // Older hosts only supplied the IAM root. The denied page used its group application route.
  if (input === undefined && !apply && center) {
    center.pathname = `${center.pathname.replace(/\/+$/, '')}/apply-join-user-group`;
    return { url: center.href, exact: false };
  }
  if (!isPermissionFailure(input) || input.subject === 'current') {
    const path = input?.apply_url;
    if (typeof path === 'string' && /^\/(?!\/)/.test(path) && !/[\\\s]/.test(path) && !path.includes('${')) {
      return { url: path, exact: true };
    }
    const exact = asUrl(path, origin);
    if (exact && [origin, center?.origin, apply?.origin].includes(exact.origin)) {
      return { url: exact.href, exact: true };
    }
  }
  const fallback = apply ?? center;
  if (fallback) return { url: fallback.href, exact: false };
}

export function openPermission(input?: Application | PermissionFailure, home = false) {
  const target = permissionTarget(input);
  const url = home ? asUrl((window as IamSettings).BK_IAM_URL, window.location?.origin)?.href : target?.url;
  if (!url) return false;
  window.open(url, '_blank', 'noopener,noreferrer');
  return true;
}

export function permissionDescription(input: PermissionFailure | Application) {
  if (isPermissionFailure(input)) {
    if (input.kind === 'restricted') return 'permission_access_restricted';
    if (input.subject === 'operator') return 'permission_job_operator';
    if (input.system === 'job') return 'permission_job_denied';
    if (input.subject === 'unknown') return 'permission_unknown_subject';
  }
  return 'permission_action_required';
}

export function permissionRows(input?: Application, showId = false) {
  const data = input?.apply_data;
  if (!Array.isArray(data?.actions)) return [];
  return data.actions.flatMap((action, rowKey) => {
    const permission = [action?.name, action?.id].find(value => typeof value === 'string' && value.trim());
    if (!permission) return [];
    const resources = Array.isArray(action.related_resource_types) ? action.related_resource_types : [];
    const sources = resources.flatMap(resource => Array.isArray(resource?.instances) ? resource.instances.flat() : [])
      .filter(item => typeof item?.name === 'string')
      .map(item => `${item.type_name ? `${item.type_name}：` : ''}${showId && item.id != null ? `[${item.id}] ` : ''}${item.name}`);
    return [{ rowKey, system: typeof data.system_name === 'string' ? data.system_name : '', permission, sources }];
  });
}

export function presentPermission(store: Pick<PermissionStore, 'updateState'>, input: unknown) {
  if (typeof window !== 'undefined' && /[?&]hl=1(?:&|$)/.test(window.location?.hash ?? '')) return;
  store.updateState({ authDialogData: input ?? {} });
}

export function closePermission(store: Pick<PermissionStore, 'updateState'>) {
  store.updateState({ authDialogData: null });
}

// router.replace 会回写检索条件。只忽略已知的筛选和分页字段，保留索引集、采集配置等资源标识。
const transientQueryKeys = ['start_time', 'end_time', 'keyword', 'addition', 'page', 'pageSize', 'page_size', 'pagesize'];

function permissionRoute(hash: string, spaceUid: PermissionStore['spaceUid']) {
  const separator = hash.indexOf('?');
  if (separator < 0) return hash;
  const path = hash.slice(0, separator);
  const query = new URLSearchParams(hash.slice(separator + 1));
  for (const key of transientQueryKeys) query.delete(key);
  // 初始化补写当前空间不算切换；URL 先于 store 切到其他空间时仍须拦截。
  if (spaceUid != null && query.getAll('spaceUid').length === 1 && query.get('spaceUid') === String(spaceUid)) {
    query.delete('spaceUid');
  }
  query.sort();
  const search = query.toString();
  return search ? `${path}?${search}` : path;
}

export function permissionScope(store: Pick<PermissionStore, 'spaceUid' | 'userMeta'>) {
  const { spaceUid, userMeta } = store;
  const tenant = userMeta?.bk_tenant_id;
  const route = globalThis.window?.location?.hash ?? '';
  return () => {
    if (spaceUid !== store.spaceUid || tenant !== store.userMeta?.bk_tenant_id) return false;
    const current = globalThis.window?.location?.hash ?? '';
    return route === current || permissionRoute(route, spaceUid) === permissionRoute(current, spaceUid);
  };
}

/** Keep the per-resource decision list for screens that check several actions at once. */
export async function checkPermissionList<
  P extends { data: { action_ids: string[] } },
  R extends { data: Array<{ action_id?: string; is_allowed: boolean }> },
>(
  service: { checkAllowed(params: P): Promise<R> }, params: P,
) {
  const response = await service.checkAllowed(params);
  const { data } = response;
  const requested = params.data.action_ids;
  if (!Array.isArray(data) || !data.length || data.length !== requested.length ||
      data.some(item => typeof item?.is_allowed !== 'boolean')) {
    throw new Error('Invalid permission check response');
  }
  // Only a single decision can safely be matched without an action id on older servers.
  if (data.length === 1 && data[0].action_id === undefined) return response;
  const returned = new Set(data.map(item => item.action_id));
  if (returned.size !== data.length || requested.some(id => !returned.has(id))) {
    throw new Error('Invalid permission check response');
  }
  return response;
}

async function scopedResult<T>(store: PermissionStore, run: () => Promise<T>) {
  const current = permissionScope(store);
  const result = await run();
  if (!current()) throw new DOMException('Permission scope changed', 'AbortError');
  return result;
}

export function checkPermission(store: PermissionStore, params: unknown, withApplication = false): ReturnType<PermissionStore['checkAndGetData']> {
  return scopedResult(store, () => withApplication ? store.checkAndGetData(params) : store.checkAllowed(params));
}

export function loadPermission(store: PermissionStore, params: unknown) {
  return scopedResult(store, () => store.getApplyData(params));
}

export async function requestPermission(store: PermissionStore, params: unknown, mode: 'dialog' | 'link' = 'dialog') {
  const current = permissionScope(store);
  let data: Application;
  try {
    ({ data } = await store.getApplyData(params));
  } catch (error) {
    if ((error as { name?: string })?.name === 'AbortError') return;
    throw error;
  }
  if (!current()) return;
  if (mode === 'link' && openPermission(data)) return;
  presentPermission(store, data);
}
