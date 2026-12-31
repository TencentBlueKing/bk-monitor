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
export type DevApp = 'apm' | 'fta' | 'pc' | 'trace';

// 主站在挂载前更新对应项。共享模块不依赖 Vue，由 Vue2 宿主将该对象转为响应式。
export const devAppOrigins: Record<DevApp, string> = { pc: '', trace: '', apm: '', fta: '' };

export async function fetchDevAppOrigin(app: DevApp, signal: AbortSignal): Promise<string> {
  const response = await fetch('/__dev__/apps', {
    cache: 'no-store',
    credentials: 'omit',
    referrerPolicy: 'no-referrer',
    signal,
  });
  if (!response.ok) throw new Error(`Development service discovery failed (${response.status})`);
  const port = (await response.json())[app]?.port;
  if (!Number.isInteger(port) || port < 1 || port > 65535) return '';
  // 只接受端口号，域名取当前主站，避免从发现接口引入任意外部脚本地址。
  const url = new URL(location.origin);
  url.port = String(port);
  return url.origin;
}

export function getAppOrigin(app: DevApp): string {
  if (process.env.NODE_ENV !== 'development') return location.origin;
  const value = devAppOrigins[app];
  if (!value) throw new Error(`Missing development server for ${app}`);
  return value;
}

/** 链接生成必须同步，目标端口由当前工作区的 dev server 在访问时解析。 */
export function getDevAppPath(app: DevApp): string {
  return `/__dev__/open/${app}`;
}
