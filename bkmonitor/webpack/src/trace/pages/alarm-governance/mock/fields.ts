import { toMatchField, useMatchRuleFields } from '@/hooks/use-match-rule-fields';

import type { MatchFields } from '../services/source';

/**
 * 候选项的标识与展示名元组
 * @description 用于人员目录与字段候选值
 */
type Option = [string, string];
/** 开发用的人员目录，按标识与展示名组织 */
const users: Option[] = [
  ['demo-owner', '演示负责人'], ['demo-ops', '演示运维人员'],
  ...Array.from({ length: 20 }, (_, i): Option => ['demo-duty-' + (i + 1), '值班人员 ' + (i + 1)]),
  ['demo-reviewer', '演示复核人员'],
];
/**
 * 将候选项元组转换为检索组件所需的选项对象
 * @param {Option} entry - 标识与展示名组成的元组
 * @returns {{ id: string, name: string }} 含标识与展示名的选项对象
 */
const toItem = ([id, name]: Option) => ({ id, name });

// B10 和首屏共用同一份人员目录，远程搜索可以找到首屏 20 人以外的账号。
/**
 * 按关键字检索本地人员目录
 * @description 匹配标识或展示名，关键字忽略大小写与首尾空白；count 为命中总数，list 受 limit 截断
 * @param {string} keyword - 检索关键字
 * @param {number} limit - 返回的候选条目上限
 * @returns {{ count: number, list: { id: string, name: string }[] }} 命中总数与截断后的选项列表
 */
export function searchMockUsers(keyword: string, limit: number) {
  const query = keyword.trim().toLowerCase();
  const matches = users.filter(pair => pair.some(value => value.toLowerCase().includes(query)));
  return { count: matches.length, list: matches.slice(0, limit).map(toItem) };
}

/** 开发用的匹配字段目录，按字段标识、展示名与候选值组织 */
const options: [string, string, Option[]][] = [
  ['alert.scenario', '监控对象', [['application', '业务应用'], ['apm', 'APM'], ['service', '服务模块']]],
  ['alert.metric', '指标', [['memory', '应用程序内存使用占比'], ['cpu', 'CPU 使用率'], ['latency', '请求耗时']]],
  ['alert.name', '告警名称', [['apm_trace_error_metric', 'apm_trace_error_metric'], ['K8S 服务事件告警', 'K8S 服务事件告警'], ['应用内存使用率异常', '应用内存使用率异常']]],
  ['alert.strategy_id', '策略', [['812', '节点不可用'], ['913', '进程异常']]],
  ['alert.event_source', '告警源', [['bkmonitor', '监控策略'], ['demo-events', '第三方事件']]],
  ['labels', '策略标签', [['/service/api/', '/service/api/'], ['/host/cpu/', '/host/cpu/']]],
  ['tags.env', '环境', [['test', '测试'], ['prod', '生产']]],
  ['tags.service', '服务', [['gateway', 'gateway'], ['worker', 'worker']]],
  ['ip', '告警 IP', [['192.0.2.10', '192.0.2.10'], ['192.0.2.11', '192.0.2.11']]],
  ['bk_cloud_id', '云区域', [['0', '默认区域'], ['1', '演示区域']]],
  ['set.bk_set_name', '[集群]集群名称', [['web', 'Web 集群'], ['data', '数据集群']]],
  ['module.bk_module_name', '[模块]模块名称', [['api', 'API 模块'], ['cache', '缓存模块']]],
  ['host.bk_os_type', '[主机]操作系统', [['1', 'Linux'], ['2', 'Windows']]],
  ['dynamic_group', '动态分组', [['dynamic-1', '网关集群'], ['dynamic-2', '数据集群']]],
  ['is_empty_users', '通知人员为空', [['true', '是'], ['false', '否']]],
  ['notice_users', '通知人员', users.slice(0, 20)],
];

/** 按策略标识索引的维度候选值集合，供按行加载维度字段时使用 */
const strategyDimensions: Record<string, Record<string, string[]>> = {
  812: { hostname: ['node-01', 'node-02'], zone: ['zone-a', 'zone-b'] },
  913: { process: ['gateway', 'worker'], zone: ['zone-b', 'zone-c'] },
};

/**
 * 创建共用检索组件的本地字段服务
 * @description B3–B12 与按行加载的 B13、B14 均由模拟数据源提供；复用通用匹配字段 hook，提供字段、候选值映射与按策略加载维度能力
 * @returns {MatchFields} 供检索组件使用的本地字段服务
 */
export function createMockFields(): MatchFields {
  const { fields, valueMap, getValueFn } = useMatchRuleFields();
  return {
    /** 复用通用 hook 的响应式字段、候选值映射与取值函数 */
    fields, valueMap, getValueFn,
    /**
     * 初始化全部字段与候选值
     * @description 同步覆盖响应式字段列表与候选值映射，返回已兑现的 Promise
     * @returns {Promise<void>} 已兑现的 Promise
     */
    async fetchAllData() {
      fields.value = options.map(([key, name]) => toMatchField(key, name));
      valueMap.value = new Map(options.map(([key, , items]) => [key, items.map(toItem)]));
    },
    /**
     * 按策略标识聚合维度候选值
     * @description 合并传入策略的维度取值并去重，随后整体替换 valueMap，不保留其他字段的已有候选值
     * @param {(number | string)[]} ids - 需要加载维度的策略标识列表
     */
    fetchStrategyDimensions(ids) {
      /** 按维度名聚合去重后的候选值 */
      const values = new Map<string, Set<string>>();
      for (const strategyId of ids) {
        for (const [key, items] of Object.entries(strategyDimensions[Number(strategyId)] ?? {})) {
          const bucket = values.get(key) ?? new Set<string>();
          for (const value of items) bucket.add(value);
          values.set(key, bucket);
        }
      }
      valueMap.value = new Map([...values].map(([key, items]) => [key, [...items].map(id => ({ id, name: id }))]));
    },
  };
}
