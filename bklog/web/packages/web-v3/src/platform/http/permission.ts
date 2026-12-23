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

/** Permission envelopes are also consumed in the search worker. Keep this module free of UI dependencies. */
export interface PermissionFailure {
  kind: 'permission' | 'restricted';
  evidence: 'actions' | 'code' | 'http';
  code: string;
  status?: number;
  system: 'iam' | 'job' | 'unknown';
  subject: 'current' | 'operator' | 'unknown';
  apply_data?: PermissionData;
  apply_url?: string;
}

export interface PermissionData {
  system_name?: string;
  actions?: Array<{
    name?: string;
    related_resource_types?: Array<{ instances?: Array<Array<{ name?: string; type_name?: string; id?: string }>> }>;
  }>;
}

type PermissionContext = { status?: number; source?: string };
const object = (value: unknown): Record<string, unknown> =>
  value !== null && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : {};

export function isPermissionFailure(value: unknown): value is PermissionFailure {
  const { kind, system, subject } = object(value);
  return (kind === 'permission' || kind === 'restricted') &&
    (system === 'iam' || system === 'job' || system === 'unknown') &&
    (subject === 'current' || subject === 'operator' || subject === 'unknown');
}

/** IAM and JOB share a code; its JSON type is not a reliable source or subject indicator. */
export function parsePermissionFailure(error: unknown, options: PermissionContext = {}): PermissionFailure | undefined {
  const outer = object(error);
  const response = object(outer.response);
  const body = response.data == null ? outer : object(response.data);
  const status = Number(options.status ?? response.status ?? outer.status) || undefined;
  const code = String(body.code ?? '');
  if (outer.__CANCEL__ || outer.code === 'ERR_CANCELED' || outer.name === 'AbortError' ||
      status === 401 || code === '401' || code === '3641001' || body.result === true ||
      (status !== 403 && ['0', '00', '0000'].includes(code))) return;
  if (error instanceof Error && isPermissionFailure(outer.permissionFailure)) return outer.permissionFailure;

  const data = object(body.data);
  const permission = object(body.permission ?? data.apply_data ?? body.apply_data);
  const hasActions = Array.isArray(permission.actions) && permission.actions.some(action => {
    const { id, name } = object(action);
    return (typeof id === 'string' && !!id.trim()) || (typeof name === 'string' && !!name.trim());
  });
  const url = data.apply_url ?? body.apply_url;
  const denied = code === '9900403' || code === '4003' || code === '4005';
  if (!denied && status !== 403 && !(body.result === false && hasActions)) return;

  // A strategy can run under a different identity. Never extract the user, path or a URL from the message.
  const message = typeof body.message === 'string' ? body.message : '';
  const fileList = options.source === 'extract/getExplorerList' ||
    /\/log_extract\/explorer\/list_file\/?(?:\?|$)/.test(options.source ?? '');
  const operator = fileList && code === '9900403' && /策略中的执行人|strategy.{0,60}operator/i.test(message);
  const job = permission.system_id === 'bk_job' || permission.system_id === 'job' ||
    (code === '9900403' && (operator || /^\s*\[JOB(?:作业平台)?-API\]/i.test(message) || (fileList && !hasActions)));
  // A link or a shared error code alone does not establish whose permission is missing.
  const iam = !job && hasActions;
  return {
    kind: denied || hasActions ? 'permission' : 'restricted',
    evidence: hasActions ? 'actions' : denied ? 'code' : 'http',
    code, status,
    system: job ? 'job' : iam ? 'iam' : 'unknown',
    subject: job && operator ? 'operator' : iam ? 'current' : 'unknown',
    apply_data: hasActions ? permission as PermissionData : undefined,
    apply_url: iam && typeof url === 'string' ? url : undefined,
  };
}

/** Legacy event-only callers still receive their original payload. */
export function permissionEvent(code: unknown) {
  if (String(code) === '4003') return 'show-apply-perm';
  if (String(code) === '4005') return 'show-apply-perm-modal';
}

/** Explicit globalError:false callers own business failures; preserve the old IAM rejection contract. */
export function shouldRejectPermission(code: unknown, globalError?: boolean) {
  return globalError !== false || code === '9900403';
}

let onFailure: ((failure: PermissionFailure) => void) | undefined;
export function installPermissionReporter(report: (failure: PermissionFailure) => void) {
  onFailure = report;
}
export function reportPermissionFailure(failure: PermissionFailure) {
  onFailure?.(failure);
}
