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
import { cloneDeep, isEqual } from 'lodash';

import { readRule, writeRule } from '../transform';
import { validateChange, validateGroup } from '../utils/rules';
import { populateSamples } from './alerts';
import { createMockFields, searchMockUsers } from './fields';

import type { GovernanceSource } from '../services/source';
import type { GroupData, MatchGroup, RuleGroup, TimeWindow, Translate } from '../typings';
import type { RuleDTO } from '../typings/api';

/** 支持的开发模拟场景标识列表 */
export const scenarios = [
  'demo',
  'large',
  'empty',
  'error',
  'partial',
  'uncertain',
  'legacy',
  'read-only',
  'no-access',
];
/** 按「业务 ID:场景」缓存的内存数据源会话 */
const sessions = new Map<string, GovernanceSource>();

/** 开发用的通知组目录 */
const teams = ['采集负责人', '安全运营组', '运营组', '安全组'].map((name, i) => ({ id: i + 1, name }));
/** 开发用的流程目录 */
const processes = [
  { id: 9, name: '数据异常跟进流程' },
  { id: 10, name: '应用异常工单' },
];
/** 开发用的规则组名称目录 */
const groupNames = [
  '置顶的规则组',
  'BKOP 环境计算平台告警分类',
  'BK-BSCP 客户端告警',
  '集成内置-数据采集告警分派',
  '默认规则组',
];
/** 与规则组目录对应的优先级序列 */
const priorities = [999, 150, 128, -999, 1];

/**
 * 构造一套内存模拟数据源
 * @description 按场景生成权限、规则组、规则与命中样本，返回实现数据源接口的方法集合；所有写入只作用于本次会话的内存数据
 * @param {number} bizId - 当前业务标识
 * @param {string} scenario - 模拟场景标识，不在支持列表时直接抛错
 * @param {Translate} t - 国际化翻译函数，用于生成错误提示
 * @param {number} [delay] - 模拟接口延迟（毫秒），为 0 时不等待
 * @returns {GovernanceSource} 模拟数据源实例
 */
export function createMock(bizId: number, scenario: string, t: Translate, delay = 0): GovernanceSource {
  if (!scenarios.includes(scenario)) throw new Error(t('未知的模拟场景'));
  /**
   * 按配置的延迟等待
   * @description 未配置延迟时立即返回已完成的 Promise
   * @returns {Promise<void>} 延迟结束或立即兑现的 Promise
   */
  const wait = () => (delay ? new Promise(resolve => setTimeout(resolve, delay)) : Promise.resolve());
  /** 当前场景的权限集合，决定查看、管理与通知组可见性 */
  const access = {
    view: scenario !== 'no-access',
    manage: !['read-only', 'no-access'].includes(scenario),
    teams: scenario !== 'no-access',
  };
  /** 当前会话的规则组列表，empty 场景为空，legacy 场景版本号为 1 */
  const groups: RuleGroup[] =
    scenario === 'empty'
      ? []
      : groupNames.map((name, index) => ({
          name,
          bizId,
          id: index + 1,
          priority: priorities[index],
          version: scenario === 'legacy' ? 1 : 2,
          settings: { public_conditions: false },
          editable: index !== 3,
          isDefault: index === 4,
        }));
  /** 样本生成使用的基准时间戳（秒） */
  const epoch = Math.floor(Date.now() / 1000);
  /** 新创建规则与规则组使用的自增 ID 起点 */
  let nextId = 100;
  /** 当前会话的规则列表，规模由场景决定且可随写入整组替换 */
  let rules = Array.from({ length: scenario === 'empty' ? 0 : scenario === 'large' ? 1050 : 9 }, (_, i) => {
    const row = readRule({
      ...example(i),
      id: ++nextId,
      assign_group_id: i < 3 || i > 8 ? 1 : 2 + ((i - 3) % 4),
      bk_biz_id: bizId,
    });
    if (i === 7)
      row.conditions.push({
        field: 'tags.service',
        method: 'eq',
        values: ['long-service-name-'.repeat(10)],
        join: 'or',
      });
    return row;
  });
  /**
   * 按时间窗口生成规则组命中结果
   * @description 可传入草稿只替换目标组，其他组仍参与优先级裁决；随后填充开发样本，不改动已保存配置
   * @param {TimeWindow} range - 样本时间窗口
   * @param {GroupData} [data] - 可选的调试草稿，含待替换的规则组与规则
   * @returns {MatchGroup[]} 按优先级排序的规则组及其命中条目
   */
  const matches = (range: TimeWindow, data?: GroupData): MatchGroup[] => {
    // 与 A5-v2 一致，只在本次模拟中替换目标组。保留其他组参与优先级裁决，不改动已保存配置。
    const list = groups.filter(group => group.id !== data?.group.id);
    const originals = new Map(rules.map(row => [row.id, row]));
    if (data) list.push(data.group);
    const result: MatchGroup[] = list
      .sort((a, b) => b.priority - a.priority)
      .map(group => {
        const groupRules = group === data?.group ? data.rules : rules.filter(row => row.groupId === group.id);
        const rows = groupRules.map(rule => ({
          rule,
          changed:
            !!data &&
            group === data.group &&
            (!originals.has(rule.id) || !isEqual(writeRule(rule), writeRule(originals.get(rule.id)))),
          samples: [],
        }));
        return {
          id: group.id ?? null,
          name: group.name,
          priority: group.priority,
          matches: rows,
          count: 0,
        };
      });
    populateSamples(result, range, epoch);
    return result;
  };
  // 历史查询始终读取初始快照，后续改名、改规则或删除组都不能改写当时的命中记录。
  /** 初始配置下的命中快照，供历史查询稳定读取 */
  const snapshot = cloneDeep(matches([0, epoch]));
  /** 是否仍需注入一次模拟失败；供 error、partial、uncertain 场景使用，触发后置为 false */
  let simulateFailure = true;
  /**
   * 校验查看权限
   * @description 无查看权限时抛出统一的无权限错误
   */
  function checkView() {
    if (!access.view) throw new Error(t('规则组不存在或无权限'));
  }
  /**
   * 校验管理权限与目标组可编辑性
   * @description 只读、历史版本或目标组不可编辑时抛出错误；通过时返回目标组，未指定 ID 时返回 undefined
   * @param {number} [id] - 目标规则组 ID，可选
   * @returns {RuleGroup | undefined} 通过校验的目标规则组
   */
  function checkManage(id?: number) {
    const group = groups.find(row => row.id === id);
    if (!access.manage || scenario === 'legacy' || (id != null && !group?.editable)) {
      throw new Error(t('当前规则组不可编辑或不支持 R2'));
    }
    return group;
  }
  return {
    /** 标识该实例为模拟数据源 */
    mock: true,
    /**
     * 创建本地匹配字段服务
     * @description 校验查看权限，无权限时抛出错误
     * @returns {MatchFields} 本地字段服务实例
     */
    createFields() {
      checkView();
      return createMockFields();
    },
    /**
     * 模糊查询用户候选
     * @param {string} keyword - 检索关键字，忽略大小写与首尾空白
     * @param {number} limit - 返回条目上限
     * @returns 命中总数与按上限截断后的候选列表
     */
    async users(keyword, limit) {
      checkView();
      await wait();
      return searchMockUsers(keyword, limit);
    },
    /**
     * 查询当前会话的权限集合
     * @returns 查看、管理与通知组可见性权限
     */
    async permissions() {
      await wait();
      return { ...access };
    },
    /**
     * 查询规则组列表
     * @description error 场景的首次调用在等待后抛错一次并复位失败开关，用于覆盖重试路径
     * @returns 规则组列表的深拷贝
     */
    async groups() {
      checkView();
      await wait();
      if (scenario === 'error' && simulateFailure) {
        simulateFailure = false;
        throw new Error(t('模拟加载失败'));
      }
      return cloneDeep(groups);
    },
    /**
     * 查询单个规则组详情
     * @param {number} id - 规则组 ID
     * @returns 规则组详情的深拷贝，不存在时抛错
     */
    async group(id) {
      checkView();
      const group = groups.find(row => row.id === id);
      if (!group) throw new Error(t('规则组不存在或无权限'));
      return cloneDeep(group);
    },
    /**
     * 批量查询指定分组下的规则
     * @param {number[]} ids - 规则组 ID 列表
     * @returns 指定分组下规则列表的深拷贝
     */
    async rules(ids) {
      checkView();
      return cloneDeep(rules.filter(row => ids.includes(row.groupId)));
    },
    /**
     * 查询下拉候选数据
     * @param {boolean} canViewTeams - 是否可查看通知组，为假时通知组列表为空
     * @returns 通知组与流程目录的深拷贝
     */
    async lookups(canViewTeams) {
      checkView();
      return cloneDeep({ teams: canViewTeams ? teams : [], processes });
    },
    /**
     * 新建规则组
     * @description 校验归属、权限与名称/优先级合法性后分配新 ID，去除名称首尾空白并以可编辑的版本 2 写入内存列表
     * @param {RuleGroup} group - 待新建的规则组
     * @returns 新建后的规则组深拷贝
     */
    async create(group) {
      await wait();
      checkManage();
      if (group.bizId !== bizId || group.id != null) throw new Error(t('规则组归属不一致'));
      const issue = validateGroup(group, groups, group, t);
      if (issue) throw new Error(issue);
      const created = { ...cloneDeep(group), name: group.name.trim(), id: ++nextId, editable: true, version: 2 };
      groups.push(created);
      return cloneDeep(created);
    },
    /**
     * 删除规则组及其下规则
     * @description 校验管理权限与目标组可编辑性后移除组数据并清理其规则，未找到时抛错
     * @param {number} id - 待删除的规则组 ID
     */
    async destroy(id) {
      checkManage(id);
      const index = groups.findIndex(group => group.id === id);
      if (index < 0) throw new Error(t('规则组不存在或无权限'));
      groups.splice(index, 1);
      rules = rules.filter(rule => rule.groupId !== id);
    },
    /**
     * 按时间窗口调试草稿或已保存配置
     * @description 校验管理权限与草稿目标组可编辑性后返回命中结果深拷贝，不修改已保存配置
     * @param {TimeWindow} range - 样本时间窗口
     * @param {GroupData} [draft] - 可选的调试草稿
     * @returns {Promise<MatchGroup[]>} 命中结果的深拷贝
     */
    async debug(range, draft) {
      checkManage(draft?.group.id);
      await wait();
      return cloneDeep(matches(range, draft));
    },
    /**
     * 查询历史命中结果
     * @description 仅从初始快照按时间窗口过滤样本并重算计数，不受后续写入影响
     * @param {TimeWindow} range - 查询时间窗口的起止时间
     * @returns 过滤并重算计数后的规则组命中结果深拷贝
     */
    async history([start, end]) {
      checkView();
      await wait();
      return cloneDeep(snapshot).map(group => {
        for (const match of group.matches) {
          match.samples = match.samples.filter(row => row.time >= start && row.time <= end && !row.inactive);
        }
        group.count = group.matches.reduce((count, match) => count + match.samples.length, 0);
        return group;
      });
    },
    /**
     * 提交整组写入请求
     * @description 校验归属、权限与变更合法性后整组替换内存数据；部分场景在写入前或写入后注入失败，分别覆盖重试与回读确认；返回仅含 ID 清单，不含配置正文
     * @param {DraftDTO} body - 整组提交的请求体
     * @returns 写入结果与被中止的规则 ID 列表，实际内容需回读确认
     */
    async save(body) {
      await wait();
      const id = body.assign_group_id;
      const group = checkManage(id);
      if (!group || body.bk_biz_id !== bizId) throw new Error(t('规则组归属不一致'));
      if (!Array.isArray(body.rules)) throw new Error(t('原始规则不完整，请重新加载'));
      const base = { group, rules: rules.filter(row => row.groupId === id) };
      const previous = new Map(base.rules.map(row => [row.id, row]));
      const draft = {
        group: {
          ...group,
          name: body.group_name ?? group.name,
          settings: cloneDeep(body.settings ?? {}),
          priority: body.priority,
        },
        rules: body.rules.map(row => {
          // R2 对原 ID 省略 dispatch_config 表示沿用，显式传空对象才是关闭。
          const original = previous.get(row.id);
          const config =
            original && row.dispatch_config === undefined ? writeRule(original).dispatch_config : row.dispatch_config;
          return readRule({ ...row, dispatch_config: config, bk_biz_id: bizId, assign_group_id: id });
        }),
      };
      // 模拟服务端的整组替换语义。客户端的显式删除清单只参与提交前校验，不随请求发送。
      const kept = new Set(draft.rules.map(row => row.id));
      const deleted = base.rules.filter(row => !kept.has(row.id)).map(row => row.id);
      const issue = validateChange({ base, draft, deleted }, bizId, groups, t);
      if (issue) throw new Error(issue);
      // partial 在写入前失败，uncertain 在写入后丢失回执，分别覆盖重试和回读确认两条路径。
      if (scenario === 'partial' && id === 2 && simulateFailure) {
        simulateFailure = false;
        throw new Error(t('模拟保存失败，可重试'));
      }
      const saved = draft.rules.map(row =>
        row.id != null
          ? row
          : readRule({
              ...writeRule(row),
              id: ++nextId,
              bk_biz_id: bizId,
              assign_group_id: id,
            })
      );
      const ids = saved.map(row => row.id);
      Object.assign(group, draft.group, { name: draft.group.name.trim() });
      rules = [...rules.filter(row => row.groupId !== id), ...saved];
      if (scenario === 'uncertain' && simulateFailure) {
        simulateFailure = false;
        throw new Error(t('模拟保存超时'));
      }
      return { bk_biz_id: bizId, assign_group_id: id, rules: ids, aborted_rules: deleted };
    },
  };
}

/**
 * 获取或创建按业务与场景复用的模拟数据源
 * @description 缓存键由业务 ID 与场景拼接；同一键多次调用返回同一实例，首次创建带 240ms 模拟延迟
 * @param {number} bizId - 当前业务标识
 * @param {string} scenario - 模拟场景标识，首次创建时须在支持列表内
 * @param {Translate} t - 国际化翻译函数
 * @returns {GovernanceSource} 缓存中的模拟数据源实例
 */
export function mockSource(bizId: number, scenario: string, t: Translate) {
  // 同一空间和场景复用内存数据，让刷新列表和失败重试能观察到上一次写入。
  const key = `${bizId}:${scenario}`;
  if (!sessions.has(key)) sessions.set(key, createMock(bizId, scenario, t, 240));
  return sessions.get(key);
}

/**
 * 按序号生成开发用的原始规则数据
 * @description 用序号的取模结果组合出启用状态、条件、动作与降噪配置等多种分支，覆盖不同裁决路径
 * @param {number} index - 规则在初始列表中的序号
 * @returns {RuleDTO} 原始规则数据，不含 ID 与归属字段
 */
function example(index: number): RuleDTO {
  /** 是否同时启用分派动作（通知与流程）与 AI 分析配置 */
  const both = index % 5 === 0;
  /** 是否标记为降噪规则 */
  const noise = index % 5 === 2;
  /** 是否配置分派动作（通知与流程） */
  const dispatch = both || index % 5 === 1;
  return {
    is_enabled: index % 8 !== 7,
    conditions: [
      ...(both || noise ? [{ field: 'alert.scenario', value: ['application', 'apm', 'service'] }] : []),
      {
        field: 'alert.metric',
        method: 'eq',
        value: both ? ['memory', 'cpu'] : ['memory', 'cpu', 'latency'],
        condition: 'and',
      },
    ],
    actions: dispatch
      ? [
          {
            action_type: 'notice',
            is_enabled: true,
            upgrade_config: { is_enabled: true, user_groups: [3, 4], upgrade_interval: 10 },
          },
          { action_type: 'itsm', action_id: 9, is_enabled: index !== 6 },
        ]
      : [],
    user_groups: dispatch ? [1, 2] : [],
    dispatch_config: {
      noise,
      ...(noise && { noise_scopes: ['dispatch', 'ai'], noise_remark: index > 3 ? '预期内的测试告警' : '' }),
      ai_analysis:
        both || (!noise && !dispatch)
          ? index === 4
            ? { user_groups: [1] }
            : {
                alert_chat_ids: ['WXIM2748193650'],
                incident_chat_ids: ['WXIM2748193651'],
              }
          : null,
    },
    additional_tags: dispatch ? [{ key: 'idx', value: 'idx_8159_881' }] : [],
    alert_severity: dispatch ? 1 : 0,
  };
}
