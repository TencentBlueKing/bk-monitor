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
import { computed, onScopeDispose, shallowRef } from 'vue';

import { debounce } from 'lodash';
import { listUsersUser } from 'monitor-api/modules/model';
import { getReceiver } from 'monitor-api/modules/notice_group';
import { useI18n } from 'vue-i18n';

/** 超时通知提醒人项 */
export interface RemindReceiver {
  /** 展示名称（内部回显用，提交时仅传 type + id） */
  display_name?: string;
  id: number | string;
  type: RemindReceiverType;
}

/** 提醒人候选项 */
export interface RemindReceiverOption {
  id: number | string;
  key: string;
  name: string;
  searchText: string;
  type: RemindReceiverType;
}

/** 超时通知提醒人类型 */
export type RemindReceiverType = 'group' | 'user';

/** 用户远程搜索分页大小 */
const USERS_PAGE_SIZE = 20;

interface UseIssueRemindReceiversOptions {
  /** 已选提醒人变化回调 */
  onChange: (value: RemindReceiver[]) => void;
  /** 当前已选提醒人 */
  value: () => RemindReceiver[];
}

/** 生成提醒人唯一 key */
export function getRemindReceiverKey(receiver: Pick<RemindReceiver, 'id' | 'type'>) {
  return `${receiver.type}:${String(receiver.id)}`;
}

/**
 * 【新建 Issue】超时通知提醒人模块逻辑
 * - 候选：通知组（getReceiver）+ 用户（listUsersUser 远程搜索）
 * - 支持多选、搜索过滤、删除已选、关闭时重置搜索词
 */
export function useIssueRemindReceivers(config: UseIssueRemindReceiversOptions) {
  const { t } = useI18n();
  /** 下拉是否展开 */
  const open = shallowRef(false);
  /** 搜索关键词 */
  const keyword = shallowRef('');
  /** 通知组候选项 */
  const groupOptions = shallowRef<RemindReceiverOption[]>([]);
  /** 用户候选项 */
  const userOptions = shallowRef<RemindReceiverOption[]>([]);
  /** 通知组加载态 */
  const loadingGroups = shallowRef(false);
  /** 用户加载态 */
  const loadingUsers = shallowRef(false);
  /** 用户加载更多态 */
  const loadingMoreUsers = shallowRef(false);
  /** 当前已加载用户页码 */
  const userPage = shallowRef(1);
  /** 用户总数（接口 count） */
  const userTotal = shallowRef(0);
  /** 通知组是否已加载成功 */
  const groupsLoaded = shallowRef(false);
  let groupsPromise: null | Promise<void> = null;
  let userRequestId = 0;
  let disposed = false;

  /** 搜索防抖 */
  const debouncedLoadUsers = debounce((value: string) => {
    void loadUsers(value);
  }, 300);

  /** 加载通知组 */
  function loadGroups() {
    if (groupsLoaded.value) return Promise.resolve();
    if (groupsPromise) return groupsPromise;
    loadingGroups.value = true;
    groupsPromise = getReceiver()
      .then(data => {
        if (disposed) return;
        const list = Array.isArray(data) ? data : [];
        const groupNode = list.find(item => item?.id === 'group');
        const children = Array.isArray(groupNode?.children) ? groupNode.children : [];
        groupOptions.value = children
          .map((item: Record<string, any>) => normalizeGroupOption(item))
          .filter((item: null | RemindReceiverOption): item is RemindReceiverOption => Boolean(item));
        groupsLoaded.value = true;
      })
      .catch(() => {
        if (!disposed) groupOptions.value = [];
      })
      .finally(() => {
        loadingGroups.value = false;
        groupsPromise = null;
      });
    return groupsPromise;
  }

  /** 按关键词分页加载用户；page=1 重置列表，page>1 追加 */
  async function loadUsers(value: string, page = 1) {
    const current = ++userRequestId;
    if (page === 1) {
      loadingUsers.value = true;
      loadingMoreUsers.value = false;
    } else {
      loadingMoreUsers.value = true;
    }
    try {
      const data = await listUsersUser(
        {
          app_code: 'bk-magicbox',
          page,
          page_size: USERS_PAGE_SIZE,
          fuzzy_lookups: value.trim(),
        },
        {
          needCancel: true,
        }
      );
      if (disposed || current !== userRequestId) return;
      const results = Array.isArray(data?.results) ? data.results : [];
      const nextOptions = results
        .map((item: Record<string, any>) => normalizeUserOption(item))
        .filter((item: null | RemindReceiverOption): item is RemindReceiverOption => Boolean(item));
      const total = Number(data?.count);
      if (page === 1) {
        userTotal.value = Number.isFinite(total) && total >= 0 ? total : nextOptions.length;
      } else if (Number.isFinite(total) && total >= 0) {
        userTotal.value = total;
      }
      userPage.value = page;
      if (page === 1) {
        userOptions.value = nextOptions;
      } else {
        const existingKeys = new Set(userOptions.value.map(item => item.key));
        userOptions.value = [
          ...userOptions.value,
          ...nextOptions.filter(item => !existingKeys.has(item.key)),
        ];
      }
    } catch {
      if (!disposed && current === userRequestId && page === 1) {
        userOptions.value = [];
        userTotal.value = 0;
        userPage.value = 1;
      }
    } finally {
      if (!disposed && current === userRequestId) {
        loadingUsers.value = false;
        loadingMoreUsers.value = false;
      }
    }
  }

  /** 是否还有更多用户可加载 */
  const hasMoreUsers = computed(() => userOptions.value.length < userTotal.value);

  /** 加载下一页用户 */
  async function loadMoreUsers() {
    if (loadingUsers.value || loadingMoreUsers.value || !hasMoreUsers.value) return;
    await loadUsers(keyword.value.trim(), userPage.value + 1);
  }

  /** 当前关键词 */
  const normalizedKeyword = computed(() => keyword.value.trim().toLowerCase());

  /** 过滤后的通知组 */
  const filteredGroups = computed(() => {
    const kw = normalizedKeyword.value;
    if (!kw) return groupOptions.value;
    return groupOptions.value.filter(item => item.searchText.includes(kw));
  });

  /** 过滤后的用户 */
  const filteredUsers = computed(() => {
    const kw = normalizedKeyword.value;
    if (!kw) return userOptions.value;
    return userOptions.value.filter(item => item.searchText.includes(kw));
  });

  /** 下拉候选项：通知组在前、用户在后 */
  const options = computed<RemindReceiverOption[]>(() => [...filteredGroups.value, ...filteredUsers.value]);

  /** 候选项加载态 */
  const isLoading = computed(() => loadingGroups.value || loadingUsers.value);

  /** 候选项空态文案 */
  const noDataText = computed(() => (isLoading.value ? t('加载中...') : t('无数据')));

  /** 已选 key 集合 */
  const selectedKeys = computed(() => {
    const list = config.value() || [];
    return new Set(list.map(item => getRemindReceiverKey(item)));
  });

  /** 已选 key 列表（供 Select 多选绑定） */
  const selectedKeyList = computed(() => Array.from(selectedKeys.value));

  /** 候选项映射，用于回显名称 */
  const optionMap = computed(() => {
    const map = new Map<string, RemindReceiverOption>();
    [...groupOptions.value, ...userOptions.value].forEach(item => {
      map.set(item.key, item);
    });
    return map;
  });

  /** 判断候选项是否已选 */
  function isSelected(option: RemindReceiverOption) {
    return selectedKeys.value.has(option.key);
  }

  /** 根据 key 回显提醒人（优先使用已选数据，其次使用候选数据） */
  function getReceiverByKey(key: string): RemindReceiver | undefined {
    const current = config.value() || [];
    const existing = current.find(item => getRemindReceiverKey(item) === key);
    if (existing) return existing;
    const option = optionMap.value.get(key);
    return option
      ? {
          display_name: option.name,
          id: option.id,
          type: option.type,
        }
      : undefined;
  }

  /** 回显提醒人名称 */
  function getReceiverName(receiver: RemindReceiver) {
    if (receiver.display_name) return receiver.display_name;
    return optionMap.value.get(getRemindReceiverKey(receiver))?.name ?? String(receiver.id);
  }

  /** 展开下拉 */
  function openDropdown() {
    if (open.value) return;
    open.value = true;
    keyword.value = '';
    if (!groupsLoaded.value) {
      void loadGroups();
    }
    void loadUsers('', 1);
  }

  /** 关闭下拉 */
  function closeDropdown() {
    if (!open.value) return;
    open.value = false;
    keyword.value = '';
    debouncedLoadUsers.cancel();
  }

  /** 切换下拉显隐 */
  function toggleDropdown() {
    if (open.value) {
      closeDropdown();
    } else {
      openDropdown();
    }
  }

  /** 搜索输入 */
  function handleSearchChange(value: unknown) {
    keyword.value = value === null || value === undefined ? '' : String(value);
    debouncedLoadUsers(keyword.value);
  }

  /** Select 展开/收起 */
  function handleToggle(val: boolean) {
    if (val) {
      openDropdown();
    } else {
      closeDropdown();
    }
  }

  /** 多选 key 变化：回写提醒人对象数组，保留原有顺序与展示名称 */
  function handleSelectedKeysChange(keys: unknown) {
    const keyList = Array.isArray(keys) ? keys.map(key => String(key)) : [];
    const currentMap = new Map((config.value() || []).map(item => [getRemindReceiverKey(item), item]));
    const next: RemindReceiver[] = [];
    keyList.forEach(key => {
      const existing = currentMap.get(key);
      if (existing) {
        next.push(existing);
        return;
      }
      const option = optionMap.value.get(key);
      if (option) {
        next.push({
          display_name: option.name,
          id: option.id,
          type: option.type,
        });
      }
    });
    config.onChange(next);
  }

  /** 重置搜索/关闭状态（不修改已选值） */
  function reset() {
    open.value = false;
    keyword.value = '';
    debouncedLoadUsers.cancel();
    ++userRequestId;
    loadingUsers.value = false;
    loadingMoreUsers.value = false;
  }

  onScopeDispose(() => {
    disposed = true;
    debouncedLoadUsers.cancel();
    ++userRequestId;
  });

  return {
    t,
    options,
    isLoading,
    noDataText,
    loadingMoreUsers,
    selectedKeyList,
    isSelected,
    getReceiverName,
    getReceiverByKey,
    handleToggle,
    handleSearchChange,
    handleSelectedKeysChange,
    loadMoreUsers,
    reset,
  };
}

/** 规范化用户组候选项 */
function normalizeGroupOption(item: Record<string, any>): null | RemindReceiverOption {
  const id = item?.id;
  if (id === null || id === undefined || id === '') return null;
  const name = String(item?.display_name ?? item?.name ?? id);
  return {
    key: getRemindReceiverKey({ type: 'group', id }),
    type: 'group',
    id,
    name,
    searchText: `${name} ${String(id)}`.toLowerCase(),
  };
}

/** 规范化用户候选项 */
function normalizeUserOption(item: Record<string, any>): null | RemindReceiverOption {
  const id = item?.username ?? item?.id;
  if (id === null || id === undefined || id === '') return null;
  const username = String(id);
  const displayName = String(item?.display_name ?? item?.name ?? '');
  return {
    key: getRemindReceiverKey({ type: 'user', id }),
    type: 'user',
    id,
    name: username,
    searchText: `${username} ${displayName}`.toLowerCase(),
  };
}
