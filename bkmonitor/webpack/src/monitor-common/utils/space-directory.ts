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
import { listSpaces } from 'monitor-api/modules/commons';
import { bizWithAlertStatistics } from 'monitor-api/modules/home';

import type { ISpaceItem } from '../typings';
import type Pinyin from 'bk-magic-vue/lib/utils/pinyin';

export interface AlertSpaceDirectoryRecord extends ISpaceItem {
  hasData: boolean;
  noAuth: true;
}

export type ReadSpaceDirectoryPage<T extends ISpaceItem = ISpaceItem> = (
  options: SpaceDirectoryQuery
) => Promise<SpaceDirectoryPage<T>>;

export interface SpaceDirectoryPage<T extends ISpaceItem = ISpaceItem> {
  items: T[];
  nextCursor: null | string;
  partial?: boolean;
  /** 同一次查询可在旧版全量响应中继续翻页或查找置顶空间。 */
  readLocalPage?: ReadSpaceDirectoryPage<T>;
}

export interface SpaceDirectoryQuery {
  bkBizIds?: number[];
  cursor?: string;
  includeDemo?: boolean;
  pageSize?: number;
  query?: string;
  spaceUids?: string[];
  type?: string;
}

type SpaceDirectoryReferences = { bkBizIds?: number[]; includeDemo?: boolean; spaceUids?: string[] };

export const DIRECTORY_SPACE_TYPES = ['bkcc', 'default', 'bkci', 'bcs', 'bksaas'];

const owner = () => window.rawWindow || window;
const directoryScope = () => JSON.stringify([owner().uin, owner().bk_tenant_id]);

/** An explicit displayed #ID precedes literal exact matches, followed by substring matches. */
export function getSpaceSearchRank(
  row: ISpaceItem,
  query: string,
  read?: ReturnType<typeof buildReadings>
): -1 | 0 | 1 | null {
  const bizId = row.id_str ?? String(row.bk_biz_id ?? row.id);
  const cmdb = row.space_type_id === 'bkcc';
  const visibleId = cmdb ? bizId : row.space_id_lc || String(row.space_id || row.space_code || '').toLowerCase();
  if (cmdb && query.startsWith('#') && query.slice(1) === bizId) return -1;
  const name = row.space_name_lc ?? row.space_name.toLowerCase();
  if (
    query === name ||
    query === visibleId ||
    (query.includes('__') && query === row.space_uid?.toLowerCase()) ||
    (!cmdb && query.startsWith('-') && query === bizId)
  )
    return 0;
  let full = row.py_text,
    initials = row.pyf_text;
  if (!full && !initials && read && /[\u0080-\uFFFF]/.test(name)) [full, initials] = read(name);
  if (query === full || query === initials) return 0;
  return name.includes(query) ||
    visibleId.includes(query) ||
    full?.includes(query) ||
    initials?.includes(query) ||
    row.type_name?.toLowerCase().includes(query)
    ? 1
    : null;
}

export async function searchLocalSpaceRows<T extends ISpaceItem>(
  rows: T[],
  options: SpaceDirectoryQuery,
  { current, excludeIds, pinyin }: { current?: () => boolean; excludeIds?: number[]; pinyin?: typeof Pinyin } = {}
) {
  const keyword = options.query?.trim().toLowerCase() || '';
  const read = pinyin?.isSupported() ? buildReadings(pinyin) : undefined;
  const excluded = excludeIds?.length ? new Set(excludeIds) : undefined;
  const displayed: T[] = [],
    exact: T[] = [],
    partial: T[] = [];
  let start = performance.now();
  for (let i = 0; i < rows.length; i++) {
    if (i && i % 128 === 0 && performance.now() - start >= 8) {
      await new Promise(resolve => setTimeout(resolve, 0));
      if (current && !current()) return [];
      start = performance.now();
    }
    const row = rows[i];
    if (!matchesType(row, options.type) || excluded?.has(row.bk_biz_id)) continue;
    const rank = getSpaceSearchRank(row, keyword, read);
    if (rank === -1) displayed.push(row);
    else if (rank === 0) exact.push(row);
    else if (rank === 1) partial.push(row);
  }
  return displayed.concat(exact, partial);
}

export function supportsSpaceDirectoryPages() {
  return owner().space_list_page_supported === true;
}

// bk-magic-vue transliterates each UTF-16 character independently. Reuse its reading
// for repeated characters in this search, including names with different numeric suffixes.
function buildReadings(pinyin: typeof Pinyin) {
  const cache = new Map<string, string>();
  return (name: string) => {
    let full = '',
      initials = '';
    for (let i = 0; i < name.length; i++) {
      const char = name[i];
      // The legacy comma-delimited reading drops literal ASCII commas when split into syllables.
      if (char === ',') continue;
      let reading = char;
      if (char.charCodeAt(0) > 127) {
        reading = cache.get(char);
        if (reading === undefined) {
          reading = pinyin.convertToPinyin(char, true, ',').toLowerCase();
          cache.set(char, reading);
        }
      }
      full += reading;
      initials += reading.charAt(0);
    }
    return [full, initials];
  };
}

function legacyPage<T extends ISpaceItem>(list: T[], options: SpaceDirectoryQuery): SpaceDirectoryPage<T> {
  const ids = options.bkBizIds && new Set(options.bkBizIds);
  const uids = options.spaceUids && new Set(options.spaceUids);
  const size = options.pageSize ?? 20;
  const items: T[] = [];
  let i = options.cursor?.startsWith('local:') ? Number(options.cursor.slice(6)) : 0;
  for (; i < list.length; i++) {
    const row = list[i];
    if ((ids || options.includeDemo) && !(ids?.has(row.bk_biz_id) || (options.includeDemo && row.is_demo))) continue;
    if (uids && !uids.has(row.space_uid)) continue;
    if (!matchesType(row, options.type)) continue;
    if (items.length === size) break;
    items.push(normalizeRow(row));
  }
  return { items, nextCursor: i < list.length ? `local:${i}` : null };
}

function matchesType(row: ISpaceItem, type?: string) {
  return !type || (type === 'bcs' ? row.space_type_id === 'bkci' && !!row.space_code : row.space_type_id === type);
}

function normalizeRow<T extends ISpaceItem>(row: T): T {
  return { ...row, id: row.bk_biz_id, name: row.space_name, text: row.space_name };
}

async function queryLegacyDirectory<T extends ISpaceItem>(
  options: SpaceDirectoryQuery,
  scope: string,
  rowsFor: (query: SpaceDirectoryQuery) => T[]
) {
  // One legacy response owns its ranked search. Continuations slice the same rows.
  const key = options.query?.trim().toLowerCase();
  let matches: T[];
  if (key) {
    const pinyin = /[a-z]/.test(key) ? (await import('bk-magic-vue/lib/utils/pinyin')).default : undefined;
    matches = await searchLocalSpaceRows(rowsFor(options), options, {
      pinyin,
      current: () => scope === directoryScope(),
    });
  }
  const readLocalPage = async (query: SpaceDirectoryQuery): Promise<SpaceDirectoryPage<T>> => {
    const page = legacyPage(matches ?? rowsFor(query), query);
    if (scope !== directoryScope()) throw new Error('Space directory identity changed');
    return { ...page, readLocalPage };
  };
  return readLocalPage(options);
}

const pending = new Map<string, { id: number; job: Promise<SpaceDirectoryPage> }>();
let lastRequestId = 0;
interface LegacyAlertRow {
  bk_biz_id: number;
  bk_biz_name: string;
}

/** One open selector owns its search, cursor and accumulated rows. */
export class SpaceDirectoryPager {
  private cursor: null | string = null;
  private generation = 0;
  private options: SpaceDirectoryQuery = {};
  private pending = false;
  private readLocalPage?: SpaceDirectoryPage['readLocalPage'];
  private scope: string;
  private async fetch(references: SpaceDirectoryQuery[] = [], replace = false) {
    const generation = this.generation;
    this.pending = true;
    try {
      let page = await this.nextPage({ ...this.options, cursor: this.cursor ?? undefined });
      if (generation !== this.generation) return false;
      const saved = await Promise.all(
        references.map(query => this.fetchReferences(query, page.readLocalPage ?? this.queryPage))
      );
      if (generation !== this.generation) return false;
      const previous = replace ? [] : this.items;
      const ids = new Set(previous.map(row => row.bk_biz_id));
      // A legacy replica ignores a server cursor. Resume in its already-returned array past known records.
      while (page.nextCursor?.startsWith('local:') && page.items.every(row => ids.has(row.bk_biz_id))) {
        page = await (page.readLocalPage ?? this.queryPage)({ ...this.options, cursor: page.nextCursor });
        if (generation !== this.generation) return false;
      }
      const additions = [];
      for (const batch of [...saved, page]) {
        for (const row of batch.items) {
          if (!ids.has(row.bk_biz_id)) {
            ids.add(row.bk_biz_id);
            additions.push(row);
          }
        }
      }
      this.items = previous.concat(additions);
      this.cursor = page.nextCursor;
      this.readLocalPage = page.nextCursor ? page.readLocalPage : undefined;
      this.partial ||= page.partial === true || saved.some(result => result.partial);
      this.failed = false;
      return true;
    } catch (error) {
      if (generation === this.generation) this.failed = true;
      throw error;
    } finally {
      if (generation === this.generation) this.pending = false;
    }
  }

  private async fetchReferences(query: SpaceDirectoryQuery, readPage: ReadSpaceDirectoryPage) {
    const generation = this.generation;
    const items: ISpaceItem[] = [];
    let partial = false;
    // 仅查 DEMO 时也需要一批请求。
    const count = query.bkBizIds?.length || query.spaceUids?.length || 1;
    for (let start = 0; start < count; start += 100) {
      const batch = {
        bkBizIds: query.bkBizIds?.slice(start, start + 100),
        spaceUids: query.spaceUids?.slice(start, start + 100),
        includeDemo: start === 0 && query.includeDemo,
        pageSize: 100,
      };
      let cursor: string | undefined;
      try {
        do {
          const page = await readPage({ ...batch, cursor });
          if (generation !== this.generation) return { items, partial };
          items.push(...page.items);
          partial ||= page.partial === true;
          cursor = page.nextCursor ?? undefined;
          readPage = page.readLocalPage ?? readPage;
        } while (cursor);
      } catch {
        if (generation !== this.generation) break;
        partial = true;
      }
    }
    return { items, partial };
  }
  failed = false;
  items: ISpaceItem[] = [];

  partial = false;

  constructor(private readonly queryPage: ReadSpaceDirectoryPage = querySpaceDirectory) {}
  get hasMore() {
    return this.cursor !== null;
  }
  get isLoading() {
    return this.pending;
  }

  get nextCursor() {
    return this.cursor;
  }

  get nextPage() {
    return this.readLocalPage ?? this.queryPage;
  }

  close() {
    this.generation++;
    this.pending = false;
    this.cursor = null;
    this.readLocalPage = undefined;
    this.items = [];
    this.partial = false;
    this.failed = false;
  }

  next() {
    if (!this.hasMore || this.pending) return Promise.resolve(false);
    return this.fetch();
  }

  reset(options: SpaceDirectoryQuery = {}, saved?: SpaceDirectoryReferences) {
    const scope = directoryScope();
    const previous = this.scope === scope && JSON.stringify(this.options) === JSON.stringify(options) ? this.items : [];
    this.close();
    this.items = previous;
    this.scope = scope;
    this.options = options;
    const references: SpaceDirectoryQuery[] = [];
    if (!options.query && !options.type) {
      if (saved?.bkBizIds?.length || saved?.includeDemo) {
        references.push({ bkBizIds: saved.bkBizIds, includeDemo: saved.includeDemo });
      }
      if (saved?.spaceUids?.length) references.push({ spaceUids: saved.spaceUids });
    }
    return this.fetch(references, true);
  }
}

/** A page's navigation menu can reuse its last unfiltered directory, including its cursor and pending read. */
export class SpaceDirectoryMenu {
  private active: { key: string; pages: SpaceDirectoryPager; ready: boolean; request?: Promise<boolean> } = {
    key: '',
    pages: new SpaceDirectoryPager(),
    ready: false,
  };
  private cached: typeof this.active = null;
  private createReader?: ReturnType<typeof createMenuReader>;
  private idleRequest: number = null;
  private readPage?: ReadSpaceDirectoryPage;
  private cancelPrefetch() {
    if (this.idleRequest !== null) window.cancelIdleCallback(this.idleRequest);
    this.idleRequest = null;
  }

  context = '';

  get pages() {
    return this.active.pages;
  }

  get ready() {
    return this.active.ready;
  }

  activate(context: string, options: SpaceDirectoryQuery, remember: boolean) {
    const scope = JSON.stringify([directoryScope(), context]);
    const key = JSON.stringify([scope, options]);
    if (this.active.key === key) return false;
    this.cancelPrefetch();
    if (this.context !== scope && (remember || this.createReader)) {
      this.createReader ??= createMenuReader();
      this.readPage = this.createReader(scope);
    }
    if (this.active !== this.cached) this.pages.close();
    if (this.cached && this.context !== scope) {
      this.cached.pages.close();
      this.cached = null;
    }
    this.context = scope;
    if (this.cached?.key === key) {
      this.active = this.cached;
    } else {
      this.active = { key, pages: new SpaceDirectoryPager(this.readPage), ready: false };
      if (remember && !options.query) {
        this.cached?.pages.close();
        this.cached = this.active;
      }
    }
    return true;
  }

  close() {
    if (this.active !== this.cached) {
      this.pages.close();
      this.active.key = '';
      this.active.ready = false;
    }
  }

  destroy() {
    this.cancelPrefetch();
    this.cached?.pages.close();
    this.cached = null;
    this.createReader = undefined;
    this.close();
  }

  async load(options: SpaceDirectoryQuery, saved?: SpaceDirectoryReferences, append = false) {
    this.cancelPrefetch();
    const current = this.active;
    const pages = current.pages;
    if (current.request) return !append && (await current.request) && current === this.active;
    if (append ? !pages.hasMore : current.ready && !pages.failed && !pages.partial) return false;
    current.request = (append ? pages.next() : pages.reset(options, saved)).catch(() => false);
    const changed = await current.request;
    current.request = undefined;
    if (changed) current.ready = true;
    return changed && current === this.active;
  }

  /** 仅为已使用的目录预取新上下文；用户提前展开会立即接手这次加载。 */
  prefetch(context: string, saved?: SpaceDirectoryReferences) {
    const options = { query: '', type: '' };
    if (!this.createReader || !this.activate(context, options, true)) return false;
    const id = window.requestIdleCallback(() => {
      if (this.idleRequest !== id) return;
      this.idleRequest = null;
      void this.load(options, saved);
    });
    this.idleRequest = id;
    return true;
  }
}

/** Received alerts permit filtering those alerts; they do not grant access to the business. */
export async function queryAlertSpaceDirectory(
  options: SpaceDirectoryQuery = {}
): Promise<SpaceDirectoryPage<AlertSpaceDirectoryRecord>> {
  const scope = directoryScope();
  // Older consumers only hand back the offset. It is meaningful in the legacy response, never on the server.
  const localCursor = options.cursor?.startsWith('local:');
  const data = await bizWithAlertStatistics(
    localCursor
      ? {}
      : {
          mode: 'page',
          page_size: options.pageSize ?? 20,
          query: options.query || undefined,
          type: options.type || undefined,
          cursor: options.cursor || undefined,
          bk_biz_ids: options.bkBizIds?.join(','),
        },
    { needBiz: false }
  );
  if (scope !== directoryScope()) throw new Error('Space directory identity changed');
  if (!Array.isArray(data?.items)) {
    if (![data?.business_list, data?.business_with_permission, data?.business_with_alert].every(Array.isArray)) {
      throw new Error('Invalid alert space directory response');
    }
    const byId = new Map<number, LegacyAlertRow>(data.business_list.map((row: LegacyAlertRow) => [row.bk_biz_id, row]));
    const granted = new Set<number>(data.business_with_permission.map((row: LegacyAlertRow) => row.bk_biz_id));
    const received = new Set<number>(data.business_with_alert.map((row: LegacyAlertRow) => row.bk_biz_id));
    const rowsFor = (ids: Iterable<number>) => {
      const rows: AlertSpaceDirectoryRecord[] = [];
      for (const id of ids) {
        const row = byId.get(id);
        if (row && !granted.has(id)) rows.push(alertRow(row, received.has(id)));
      }
      return rows;
    };
    let receiptRows: AlertSpaceDirectoryRecord[];
    return queryLegacyDirectory(options, scope, query => {
      if (query.bkBizIds) return rowsFor(query.bkBizIds);
      receiptRows ??= rowsFor(received);
      return receiptRows;
    });
  }
  if (!(data.next_cursor === null || typeof data.next_cursor === 'string')) {
    throw new Error('Invalid alert space directory cursor');
  }
  return {
    items: data.items.map(row => alertRow(row, row.has_data)),
    nextCursor: data.next_cursor,
    partial: data.partial,
  };
}

/** Store only concurrent requests; permission changes take effect on the next open/search. */
export function querySpaceDirectory(options: SpaceDirectoryQuery = {}): Promise<SpaceDirectoryPage> {
  const host = owner();
  if (
    host !== window &&
    host.querySpaceDirectory?.supportsScopedLegacyPages === true &&
    (!options.query?.trim() || host.querySpaceDirectory.supportsRankedLegacySearch === true)
  ) {
    return host.querySpaceDirectory(options);
  }
  return readSpaceDirectory(options);
}

/** Co-mounted menus share a read in the same context. A menu returning to an earlier context must read past its old request. */
function createMenuReader(): (context: string) => ReadSpaceDirectoryPage {
  const host = owner();
  if (host !== window && host.querySpaceDirectory?.createMenuReader) return host.querySpaceDirectory.createMenuReader();
  let lastSeen = 0;
  return context => {
    const after = lastSeen;
    return options => {
      const job = readSpaceDirectory(options, context, after);
      lastSeen = lastRequestId;
      return job;
    };
  };
}

function readSpaceDirectory(options: SpaceDirectoryQuery, context = '', after = 0): Promise<SpaceDirectoryPage> {
  const host = owner();
  if ((options.bkBizIds?.length === 0 && !options.includeDemo) || options.spaceUids?.length === 0)
    return Promise.resolve({ items: [], nextCursor: null });
  const scope = directoryScope();
  if (!supportsSpaceDirectoryPages()) {
    const directory = host.loadSpaceDirectory?.() ?? Promise.resolve(host.space_list || []);
    return directory.then(rows => queryLegacyDirectory(options, scope, () => rows));
  }
  const params = {
    mode: 'page',
    page_size: options.pageSize ?? 20,
    query: options.query || undefined,
    type: options.type || undefined,
    cursor: options.cursor || undefined,
    bk_biz_ids: options.bkBizIds?.length ? options.bkBizIds.join(',') : undefined,
    space_uids: options.spaceUids?.length ? options.spaceUids.join(',') : undefined,
    include_demo: options.includeDemo ? 1 : undefined,
  };
  const key = JSON.stringify([scope, context, params]);
  const existing = pending.get(key);
  if (existing && existing.id > after) return existing.job;
  const id = ++lastRequestId;
  const request = options.cursor?.startsWith('local:') ? { show_all: false, show_detail: false } : params;
  const job = listSpaces(request, { needBiz: false })
    .then(data => {
      if (scope !== directoryScope()) throw new Error('Space directory identity changed');
      // During a rolling downgrade an older replica ignores mode and replies with the authorized array.
      if (Array.isArray(data)) return queryLegacyDirectory(options, scope, () => data);
      if (!Array.isArray(data?.items) || !(data.next_cursor === null || typeof data.next_cursor === 'string')) {
        throw new Error('Invalid space directory page');
      }
      return { items: data.items.map(normalizeRow), nextCursor: data.next_cursor, partial: data.partial === true };
    })
    .finally(() => {
      if (pending.get(key)?.id === id) pending.delete(key);
    });
  pending.set(key, { id, job });
  return job;
}

// 旧宿主可能一直复用首个全量响应，子应用只委托明确按查询管理旧数据的实现。
querySpaceDirectory.supportsScopedLegacyPages = true;
querySpaceDirectory.supportsRankedLegacySearch = true;
querySpaceDirectory.createMenuReader = createMenuReader;

function alertRow(row: LegacyAlertRow, hasData: boolean): AlertSpaceDirectoryRecord {
  return {
    id: row.bk_biz_id,
    bk_biz_id: row.bk_biz_id,
    text: row.bk_biz_name,
    name: row.bk_biz_name,
    space_name: row.bk_biz_name,
    space_id: String(row.bk_biz_id),
    space_code: '',
    space_uid: '',
    space_type_id: row.bk_biz_id > 0 ? 'bkcc' : '',
    type_name: '',
    status: '',
    is_demo: false,
    hasData,
    noAuth: true,
  };
}
