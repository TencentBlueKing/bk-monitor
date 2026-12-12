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
type LogPart = string | { href: string; label: string };

/** 日志始终作为文本，只有通过校验的 JOB 链接才拆成单独的节点。 */
export function splitLog(text: string, jobUrl: string): LogPart[] {
  if (typeof text !== 'string') return [''];
  if (!jobUrl || !text.includes('<')) return [text];
  const base = getJobBase(jobUrl);
  if (!base) return [text];

  const parts: LogPart[] = [];
  let start = 0;
  for (const match of text.matchAll(/<a(\s[^<>]*)>([^<>]+)<\/a>/gi)) {
    const href = resolveJobUrl(readJobHref(match[1].trimEnd()), base);
    if (!href) continue;
    if (match.index > start) parts.push(text.slice(start, match.index));
    parts.push({ href, label: match[2] });
    start = match.index + match[0].length;
  }
  if (start < text.length) parts.push(text.slice(start));
  return parts;
}

function getJobBase(jobUrl: string): undefined | URL {
  try {
    const base = new URL(jobUrl);
    if (!['https:', 'http:'].includes(base.protocol) || base.username || base.password) return;
    if (!base.pathname.endsWith('/')) base.pathname += '/';
    return base;
  } catch {
    return;
  }
}

// 只读取 JOB 日志中带引号的 href，其他展示属性不传给 Vue。无法完整识别的标签保留原文。
function readJobHref(attributes: string): string {
  const attribute = /\s+(href|target|rel|title|class|style)\s*=\s*(?:"([^"]*)"|'([^']*)')/iy;
  let href: string | undefined;
  while (attribute.lastIndex < attributes.length) {
    const match = attribute.exec(attributes);
    if (!match) return '';
    if (match[1].toLowerCase() === 'href') {
      if (href !== undefined) return '';
      href = match[2] ?? match[3];
    }
  }
  return href?.replace(/&amp;/gi, '&') || '';
}

function resolveJobUrl(href: string, base: URL): string {
  if (!/^(?:https?:\/\/|\/(?!\/)|#\/|(?:\.\/)?[\w-]+\/)/i.test(href) || /[\s\\\u0000-\u001f]/.test(href)) {
    return '';
  }
  try {
    // JOB 可能挂在站点子路径下，沿用日志相对地址拼接在 JOB 部署地址之后的约定。
    const url = new URL(href.startsWith('/') ? `.${href}` : href, base);
    if (url.origin !== base.origin || !url.pathname.startsWith(base.pathname) || url.username || url.password) {
      return '';
    }
    return url.href;
  } catch {
    return '';
  }
}
