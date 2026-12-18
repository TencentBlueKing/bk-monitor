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
import { computed, shallowRef } from 'vue';

import { defineStore } from 'pinia';

import { realSource } from '../services/real';
import { type Access, type GovernanceSource, type MatchFields, catalog, errorText } from '../services/source';
import { canEdit } from '../utils/rules';

import type { SaveContext } from '../services/save';
import type { Catalog, Lookups, RuleGroup, Translate } from '../typings';

/**
 * 生成全量拒绝的权限初始值
 * @description 每次返回新对象，避免多次空间切换时共享同一份权限引用
 * @returns {Access} 全部权限开关均为 false 的权限集合
 */
const emptyAccess = (): Access => ({ view: false, manage: false, teams: false });

/**
 * 告警治理页面共享状态仓库
 * @description 集中管理数据源、权限、目录、候选数据与各类加载状态；启动、刷新和停止均带请求取消与乱序保护
 */
export const useGovernanceStore = defineStore('alarm-governance', () => {
  /** 当前业务空间标识 */
  const bizId = shallowRef<number>();
  /** 当前空间绑定的数据源，切换空间时会被置空 */
  const source = shallowRef<GovernanceSource>();
  /** 当前空间的权限集合 */
  const access = shallowRef<Access>(emptyAccess());
  /** 规则组与规则的目录数据 */
  const data = shallowRef<Catalog>({ groups: [], rules: [] });
  /** 下拉候选数据 */
  const lookups = shallowRef<Lookups>({ teams: [], processes: [] });
  /** 匹配字段能力集合 */
  const fields = shallowRef<MatchFields>();
  /** 开发构建下使用的模拟场景标识 */
  const mockScenario = shallowRef('');
  /** 首次加载状态 */
  const loading = shallowRef(true);
  /** 列表刷新状态 */
  const refreshing = shallowRef(false);
  /** 目录加载错误信息 */
  const error = shallowRef('');
  /** 候选数据加载错误信息 */
  const lookupError = shallowRef('');
  /** 匹配字段加载错误信息 */
  const fieldError = shallowRef('');
  /** 列表筛选条件 */
  const filter = shallowRef({ group: 0, search: '', mode: '', status: '' });
  /** 规则组按标识索引，便于快速查找 */
  const groupMap = computed(() => new Map(data.value.groups.map(group => [group.id, group])));
  /** 告警组标识到名称的映射 */
  const teams = computed(() => new Map(lookups.value.teams.map(team => [team.id, team.name])));
  /** 流程标识到名称的映射 */
  const processes = computed(() => new Map(lookups.value.processes.map(item => [item.id, item.name])));
  /** 字段名到字段定义的共享索引，供搜索与标签回显复用，避免逐行遍历候选列表 */
  const fieldMap = computed(() => new Map((fields.value?.fields.value ?? []).map(field => [field.name, field])));
  /** 字段取值标识到展示名的嵌套映射 */
  const valueNames = computed(() => {
    const names = new Map<string, Map<string, string>>();
    for (const [key, items] of fields.value?.valueMap.value ?? []) {
      names.set(key, new Map(items.map(item => [String(item.id), String(item.name ?? item.id)])));
    }
    return names;
  });
  /** 当前空间是否支持 R2 规则能力；无规则组时默认视为支持 */
  const supportsR2 = computed(() => !data.value.groups.length || data.value.groups.some(group => group.version === 2));
  /**
   * 判断规则组是否可编辑
   * @description 需同时具备管理权限并满足规则组本身的编辑条件
   * @param {RuleGroup} group - 待判断的规则组
   * @returns {boolean} 是否允许编辑
   */
  const editable = (group: RuleGroup) => access.value.manage && canEdit(group, bizId.value);

  /** 当前空间请求的取消控制器 */
  let controller: AbortController;
  /** 刷新请求序号，用于丢弃乱序返回的旧结果 */
  let sequence = 0;
  /** 启动时固定的翻译函数 */
  let translate: Translate;

  // 保存可能跨越多次请求。固定发起时的数据源和取消信号，切换空间后旧任务不能继续写入。
  /**
   * 构造当前空间的保存上下文
   * @description 固定发起时的数据源、目录与取消信号，active 判定要求数据源未变、仍有管理权限且信号未中止
   * @returns {SaveContext} 供预览、写入和回读共用的上下文
   */
  function saveContext(): SaveContext {
    const current = source.value;
    const signal = controller.signal;
    return {
      source: current,
      bizId: bizId.value,
      groups: data.value.groups,
      t: translate,
      active: () => current === source.value && access.value.manage && !signal.aborted,
    };
  }

  /**
   * 刷新规则目录
   * @description 以请求序号淘汰乱序返回的结果，仅最后一次请求可更新目录、错误与刷新状态；筛选目标组失效时自动清空
   * @returns {Promise<boolean>} 本次刷新是否成功应用
   */
  async function refresh() {
    // 同一空间的刷新也可能乱序返回，只有最后一次请求可以更新列表、错误和加载状态。
    const request = ++sequence;
    refreshing.value = true;
    error.value = '';
    try {
      const next = await catalog(source.value);
      if (request !== sequence) return false;
      data.value = next;
      if (filter.value.group && !groupMap.value.has(filter.value.group)) filter.value = { ...filter.value, group: 0 };
      return true;
    } catch (e) {
      if (request === sequence) error.value = errorText(e, translate('规则加载失败'));
      return false;
    } finally {
      if (request === sequence) refreshing.value = false;
    }
  }

  /**
   * 加载下拉候选数据
   * @description 仅当数据源仍是发起时的数据源才写入结果，加载失败单独记录错误信息而不影响列表展示
   */
  async function loadLookups() {
    const current = source.value;
    lookupError.value = '';
    try {
      const list = await current.lookups(access.value.teams);
      if (current === source.value) lookups.value = list;
    } catch (e) {
      if (current === source.value) lookupError.value = errorText(e, translate('告警组或流程加载失败'));
    }
  }

  /**
   * 加载匹配字段能力
   * @description 先替换字段引用再异步拉取数据，仅当前引用未被后续加载覆盖时才记录加载错误
   */
  async function loadFields() {
    const current = source.value;
    if (!current) return;
    const next = current.createFields();
    fields.value = next;
    fieldError.value = '';
    try {
      await next.fetchAllData();
    } catch (e) {
      if (fields.value === next) fieldError.value = errorText(e, translate('匹配字段加载失败'));
    }
  }

  /**
   * 停止当前空间的数据加载
   * @description 中止在途请求、递增请求序号、清空数据源并把权限重置为全量拒绝
   */
  function stop() {
    controller?.abort();
    sequence++;
    source.value = undefined;
    access.value = emptyAccess();
  }

  /**
   * 启动指定空间的治理数据加载
   * @description 重置状态并绑定新的取消控制器，空间或模拟场景变化时清空筛选条件；校验空间标识后按构建环境
   * 选择模拟或真实数据源，依次加载权限、候选数据、匹配字段与目录（无查看权限时提前结束）；
   * 开发构建仅允许切换模拟场景，参数缺失、无效或加载失败都不能改走真实接口
   * @param {number} id - 业务空间标识
   * @param {string} scenario - 开发构建下的模拟场景标识，缺省为 demo，非开发构建忽略
   * @param {Translate} t - 国际化翻译函数
   * @param {boolean} readonly - 是否只读进入，只读时关闭管理权限
   */
  async function start(id: number, scenario: string, t: Translate, readonly: boolean) {
    stop();
    const current = new AbortController();
    controller = current;
    translate = t;
    const nextScenario = process.env.NODE_ENV === 'development' ? scenario || 'demo' : '';
    if (id !== bizId.value || nextScenario !== mockScenario.value) {
      filter.value = { group: 0, search: '', mode: '', status: '' };
    }
    mockScenario.value = nextScenario;
    bizId.value = id;
    loading.value = true;
    refreshing.value = false;
    error.value = '';
    fieldError.value = '';
    lookupError.value = '';
    access.value = emptyAccess();
    data.value = { groups: [], rules: [] };
    lookups.value = { teams: [], processes: [] };
    fields.value = undefined;
    try {
      if (!Number.isSafeInteger(id) || id === 0 || id === -1) throw new Error(t('业务空间尚未解析，暂时无法加载规则'));
      // 联调前开发构建只允许切换模拟场景。参数缺失、无效或加载失败都不能改走真实接口。
      const next =
        process.env.NODE_ENV === 'development'
          ? (await import('../mock/source')).mockSource(id, nextScenario, t)
          : realSource(id, t, current.signal);
      if (current.signal.aborted) return;
      source.value = next;
      const perms = await next.permissions();
      if (current.signal.aborted) return;
      access.value = { ...perms, manage: !readonly && perms.view && perms.manage };
      if (!perms.view) return;
      // 候选数据只用于选择和名称回显，加载失败时列表仍可展示原始 ID，并单独重试候选请求。
      void loadLookups();
      void loadFields();
      await refresh();
    } catch (e) {
      if (!current.signal.aborted) error.value = errorText(e, t('规则加载失败'));
    } finally {
      if (!current.signal.aborted) loading.value = false;
    }
  }

  return {
    /** 当前空间绑定的数据源 */
    source,
    /** 开发构建下使用的模拟场景标识 */
    mockScenario,
    /** 当前业务空间标识 */
    bizId,
    /** 规则组与规则的目录数据 */
    data,
    /** 当前空间的权限集合 */
    access,
    /** 规则组按标识索引 */
    groupMap,
    /** 告警组标识到名称的映射 */
    teams,
    /** 流程标识到名称的映射 */
    processes,
    /** 下拉候选数据 */
    lookups,
    /** 列表筛选条件 */
    filter,
    /** 匹配字段能力集合 */
    fields,
    /** 字段名到字段定义的索引 */
    fieldMap,
    /** 字段取值标识到展示名的映射 */
    valueNames,
    /** 首次加载状态 */
    loading,
    /** 列表刷新状态 */
    refreshing,
    /** 目录加载错误信息 */
    error,
    /** 候选数据加载错误信息 */
    lookupError,
    /** 匹配字段加载错误信息 */
    fieldError,
    /** 当前空间是否支持 R2 规则能力 */
    supportsR2,
    /** 判断规则组是否可编辑 */
    editable,
    /** 构造当前空间的保存上下文 */
    saveContext,
    /** 启动指定空间的治理数据加载 */
    start,
    /** 停止当前空间的数据加载 */
    stop,
    /** 刷新规则目录 */
    refresh,
    /** 加载匹配字段能力 */
    loadFields,
    /** 加载下拉候选数据 */
    loadLookups,
  };
});
