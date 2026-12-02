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
import dayjs from 'dayjs';

import { createHistoryFilters, restoreExecutionSelection, restoreHistoryFilters } from './collection-history';
import { createCollectionResultsState, restoreCollectionResultsState } from './collection-results';

import type {
  CollectionDraft,
  CollectionFieldError,
  CollectionFieldKey,
  CollectionHost,
  CollectionMeta,
  CollectionMethod,
  CollectionPayload,
  CollectionQueryState,
  CollectionTask,
  CollectionTaskColumn,
  CollectionTaskTableColumn,
  HostPid,
  InvalidHostGroup,
  PluginVersionCheckResult,
  PreviewSelector,
  ProcessRow,
  ProcessSelector,
  ProcessSelectorDisplay,
} from '../types/collection';

/** 采集方式，值与后端下发的 collection_method 一致 */
export const CollectionMethodEnum = {
  /** Go */
  GOLANG: 'golang',
  /** Java */
  JAVA: 'java',
  /** Perf */
  PERF: 'perf',
} as const;
/** 采集方式对应的展示名 */
export const collectionMethodLabels: Record<CollectionMethod, string> = {
  [CollectionMethodEnum.PERF]: 'Perf',
  [CollectionMethodEnum.GOLANG]: 'Go',
  [CollectionMethodEnum.JAVA]: 'Java',
};
/** 采集类型对应的展示名 */
export const collectionTypeLabels = {
  native_cpu: 'Native CPU',
  go_cpu: 'Go CPU',
  go_heap: 'Go Heap',
  java_cpu: 'Java CPU',
  java_allocation: 'Java Allocation',
};
/** 周期执行快捷项对应的 cron 值 */
export const ShortcutCronEnum = {
  EVERY_DAY: '0 0 * * *',
  EVERY_HOUR: '0 * * * *',
  EVERY_MINUTE: '* * * * *',
  EVERY_MONTH: '0 0 1 * *',
  EVERY_WEEK: '0 0 * * 1',
} as const;
/** 执行周期快捷项单一数据源：文案 key 与 cron 值只在此定义，顺序即快捷项渲染顺序 */
export const CRON_SHORTCUTS = [
  { label: '每分钟', value: ShortcutCronEnum.EVERY_MINUTE },
  { label: '每小时', value: ShortcutCronEnum.EVERY_HOUR },
  { label: '每天', value: ShortcutCronEnum.EVERY_DAY },
  { label: '每周', value: ShortcutCronEnum.EVERY_WEEK },
  { label: '每月', value: ShortcutCronEnum.EVERY_MONTH },
] as const;
/** 调度方式对应的展示名 */
export const scheduleLabels = { immediate: '立即执行', once_at: 'trace-指定时间', cron: '周期执行' };
/** 进程匹配方式对应的展示名 */
export const processLabels = { command: '命令行匹配', pid_file: 'PID 文件匹配', pid: '搜索 PID' };
/** 进程选择展示模型的 kind，组件按此判别文本渲染与主机分组渲染 */
export const ProcessSelectorDisplayKindEnum = {
  /** 动态命令行匹配，展示包含与排除条件 */
  COMMAND: 'command',
  /** 手动选择进程但无 PID，展示占位符 */
  EMPTY: 'empty',
  /** 手动选择进程，按主机分组展示 PID */
  HOSTS: 'hosts',
  /** 直接指定 PID 列表 */
  PID: 'pid',
  /** PID 文件匹配，展示文件路径 */
  PID_FILE: 'pid_file',
} as const;
/** 部署状态对应的展示名（未知状态直接展示原始值） */
export const deploymentStatusLabels: Record<string, string> = {
  deploying: window.i18n.t('部署中'),
  failed: window.i18n.t('部署失败'),
  outdate: window.i18n.t('已过期'),
  success: window.i18n.t('部署成功'),
};
/** 未过期且处于启用状态的任务不允许删除，需先停用；已过期任务无法切换启停，允许直接删除 */
export function isTaskDeleteBlocked(task: Pick<CollectionTask, 'deployment_status' | 'task_status'>) {
  return task.deployment_status !== 'outdate' && task.task_status === 'enabled';
}
/** 接口未下发 columns 时的回退列，顺序沿用原固定列 */
export const FALLBACK_TASK_COLUMNS: CollectionTaskColumn[] = [
  { field: 'name', name: window.i18n.t('定时任务名称'), type: 'text' },
  { field: 'schedule', name: window.i18n.t('执行方式'), type: 'schedule' },
  { field: 'schedule_time', name: window.i18n.t('执行时间'), type: 'schedule_time' },
  { field: 'task_status', name: window.i18n.t('启 / 停'), type: 'status' },
  { field: 'deployment_status', name: window.i18n.t('部署状态'), type: 'status' },
];
/** 表格追加的操作列 colKey（在列设置面板中置灰不可取消） */
export const TASK_OPERATION_FIELD = 'operation';
/**
 * 已知字段的展示配置（列名以后端下发为准，title 仅在后端未下发时兜底）
 * 直接复用表格列类型，未声明的属性由组装时补齐
 */
export const taskFieldConfigs: Record<string, Partial<CollectionTaskTableColumn>> = {
  collection_method: {
    colKey: 'collection_method',
    title: window.i18n.t('采集方式'),
    width: 120,
    is_default: false,
    is_locked: false,
  },
  collection_type: {
    colKey: 'collection_type',
    title: window.i18n.t('采集类型'),
    width: 140,
    is_default: false,
    is_locked: false,
  },
  creator: {
    colKey: 'creator',
    title: window.i18n.t('创建人'),
    width: 120,
    is_default: false,
    is_locked: false,
  },
  deployment_status: {
    colKey: 'deployment_status',
    title: window.i18n.t('部署状态'),
    width: 120,
    is_default: true,
    is_locked: false,
  },
  // 任务名称是行入口，横向滚动时固定在左侧且不可隐藏
  name: {
    colKey: 'name',
    title: window.i18n.t('定时任务名称'),
    fixed: 'left',
    width: 240,
    is_default: true,
    is_locked: true,
  },
  // 执行方式列（周期执行 / 指定时间）提供列筛选，与过滤逻辑里的 scheduleTypes 对应
  schedule: {
    colKey: 'schedule',
    title: window.i18n.t('执行方式'),
    filter: {
      type: 'multiple',
      list: [
        { value: 'once_at', label: window.i18n.t(scheduleLabels.once_at) },
        { value: 'cron', label: window.i18n.t(scheduleLabels.cron) },
      ],
    },
    width: 140,
    is_default: true,
    is_locked: false,
  },
  schedule_time: {
    colKey: 'schedule_time',
    title: window.i18n.t('执行时间'),
    width: 200,
    sorter: true,
    is_default: true,
    is_locked: false,
  },
  task_status: {
    colKey: 'task_status',
    title: window.i18n.t('启 / 停'),
    filter: {
      type: 'multiple',
      list: [
        { value: 'enabled', label: window.i18n.t('启用') },
        { value: 'disabled', label: window.i18n.t('停用') },
      ],
    },
    width: 100,
    is_default: true,
    is_locked: false,
  },
  updated_at: {
    colKey: 'updated_at',
    title: window.i18n.t('更新时间'),
    width: 180,
    sorter: true,
    is_default: false,
    is_locked: false,
  },
  // 操作列由表格追加，始终显示且不可隐藏
  [TASK_OPERATION_FIELD]: {
    colKey: TASK_OPERATION_FIELD,
    title: window.i18n.t('操作'),
    fixed: 'right',
    width: 240,
    is_default: true,
    is_locked: true,
  },
};

/**
 * @description 构造带字段归属的提交校验错误，交由表单在对应 form item 下展示
 * @param field 出错的表单字段
 * @param message 未翻译的错误文案，由调用方 t() 处理
 * @returns 附带 field 的错误对象
 */
export const collectionFieldError = (field: CollectionFieldKey, message: string): CollectionFieldError =>
  Object.assign(new Error(message), { field });

/**
 * @description 按采集元信息构建表单草稿，传入 task 时回填为编辑态
 * @param meta 采集能力元信息，提供可选方式、类型及默认配置
 * @param timezone 默认时区，任务未指定时区时兜底
 * @param task 回填来源，待编辑的采集任务或执行配置快照，缺省表示新建
 * @returns 采集表单草稿
 */
export function createCollectionDraft(
  meta: CollectionMeta,
  timezone: string,
  task?: Omit<CollectionPayload, 'bk_biz_id'>
): CollectionDraft {
  // 新建默认取后端下发的第一个方式，后端未下发时兜底 perf
  const method = task?.collection_method || meta.collection_methods[0] || CollectionMethodEnum.PERF;
  const collectionType = task?.collection_type || meta.collection_types_by_method[method]?.[0];
  const selector = task?.process_selector;
  const schedule = task?.schedule;
  const taskTimezone = schedule?.timezone || timezone;
  const draft: CollectionDraft = {
    // 新建时默认任务名：任务 + 任务时区下的当前时间，如 任务20261029105230
    name: task?.name || `${window.i18n.t('任务')}${dayjs().tz(timezone).format('YYYYMMDDHHmmss')}`,
    hosts: task?.target_config.nodes.map(node => ({ host_id: node.bk_host_id })) || [],
    method,
    collectionType,
    collector: { ...meta.collector_config[collectionType], ...task?.collector_config },
    resourceGuard: { ...meta.resource_guard_config, ...task?.resource_guard_config },
    processMode: selector?.type || meta.process_selector_types[0],
    process: {
      matchPattern: '',
      excludePattern: '',
      dynamic: true,
      pidPath: '',
      pids: '',
      selected: [],
    },
    scheduleType: schedule?.type || meta.schedule_types[0],
    // 新建 / 周期任务未回填时，执行时间默认取任务时区当前时刻往后 10 分钟
    executeAt:
      schedule && schedule.type !== 'cron'
        ? schedule.execute_at
        : dayjs().tz(taskTimezone).add(10, 'minute').startOf('minute').valueOf(),
    // 周期任务未回填时，开始时间默认取当前时间，结束时间默认取该时区一个月后的当天末尾
    startAt: schedule?.type === 'cron' ? schedule.effective_start_at : Date.now(),
    endAt:
      schedule?.type === 'cron'
        ? schedule.effective_end_at
        : dayjs().tz(taskTimezone).add(1, 'month').endOf('day').millisecond(0).valueOf(),
    cron: schedule?.type === 'cron' ? schedule.cron_expression : (meta.schedule?.cron?.cron_expression ?? ''),
    timezone: taskTimezone,
  };
  if (selector) {
    if (selector.type === 'command') {
      draft.process.matchPattern = selector.config.match_pattern;
      draft.process.excludePattern = selector.config.exclude_pattern;
      draft.process.dynamic = selector.config.enable_dynamic_collection;
      draft.process.selected = (selector.config.host_pids || []).map(row => ({ ...row }));
    }
    if (selector.type === 'pid_file') draft.process.pidPath = selector.config.pid_path;
    if (selector.type === 'pid') draft.process.pids = selector.config.pids;
  }
  return draft;
}

/**
 * @description 构建采集页查询状态的默认值
 * @returns 默认查询状态
 */
export function createCollectionQueryState(): CollectionQueryState {
  return {
    tab: 'tasks',
    history: createHistoryFilters(),
    result: null,
    results: createCollectionResultsState(),
    keyword: '',
    scheduleTypes: [],
    statuses: [],
    sort: null,
    historyTaskId: null,
    historyTaskName: '',
  };
}

/**
 * @description 从序列化的查询状态恢复，逐字段做类型与取值兜底，非法值回落到默认值
 * @param value 序列化的查询状态，缺省时返回默认值
 * @returns 可直接使用的查询状态
 */
export function restoreCollectionQuery(value?: Partial<CollectionQueryState>): CollectionQueryState {
  const defaults = createCollectionQueryState();
  if (!value) return defaults;
  return {
    ...defaults,
    history: restoreHistoryFilters(value.history || { task_name: value.historyTaskName }),
    result: restoreExecutionSelection(value.result),
    results: restoreCollectionResultsState(value.results || (value.result ? { execution: value.result } : undefined)),
    tab: ['tasks', 'history', 'results'].includes(value.tab) ? value.tab : defaults.tab,
    keyword: typeof value.keyword === 'string' ? value.keyword : '',
    scheduleTypes: Array.isArray(value.scheduleTypes)
      ? value.scheduleTypes.filter(type => ['once_at', 'cron'].includes(type))
      : [],
    statuses: Array.isArray(value.statuses)
      ? value.statuses.filter(status => ['enabled', 'disabled'].includes(status))
      : [],
    sort: ['name', 'updated_at', 'schedule_time'].includes(value.sort?.sortBy)
      ? { sortBy: value.sort.sortBy, descending: value.sort.descending === true }
      : null,
    historyTaskId: Number.isInteger(value.historyTaskId) && value.historyTaskId > 0 ? value.historyTaskId : null,
    historyTaskName: typeof value.historyTaskName === 'string' ? value.historyTaskName : '',
  };
}

/**
 * @description 生成进程行的唯一 key，pid 缺失（预览失败）时以 error 占位
 * @param row 进程预览行
 * @returns 进程行唯一 key
 */
export const processKey = (row: ProcessRow) => `${row.bk_host_id}:${row.pid ?? 'error'}`;

/**
 * @description 组装按主机实例采集的目标配置
 * @param hosts 已选主机列表
 * @returns 采集目标配置
 */
export const collectionTarget = (hosts: CollectionHost[]) => ({
  node_type: 'INSTANCE' as const,
  nodes: hosts.map(host => ({ bk_host_id: host.host_id })),
});

/**
 * @description 按插件汇总版本校验不通过的主机，IP 去重后完整保留，供提示逐台展示
 * @param result 插件版本校验结果
 * @returns 各插件及其版本不满足的主机
 */
export function summarizeInvalidHosts(result: PluginVersionCheckResult): InvalidHostGroup[] {
  const groups: InvalidHostGroup[] = [];
  for (const [name, hosts] of Object.entries(result.invalid_host || {})) {
    // 后端按插件分组返回不满足最低版本的主机，[ip, 云区域 ID]
    const ips = new Set<string>();
    for (const [ip] of hosts || []) {
      if (ip) ips.add(ip);
    }
    if (!ips.size) continue;
    groups.push({ name, version: result.plugin_version?.[name] || '--', hosts: [...ips] });
  }
  return groups;
}

/** 表单项改动后，哪些字段的旧错误提示应随之清除 */
export const ERROR_FIELDS_BY_DRAFT_KEY: Partial<Record<keyof CollectionDraft, CollectionFieldKey[]>> = {
  collectionType: ['method', 'duration_sec'],
  collector: ['duration_sec', 'frequency_hz', 'stack_unwind', 'ip_address', 'port'],
  cron: ['cron'],
  endAt: ['endAt'],
  executeAt: ['executeAt'],
  hosts: ['hosts'],
  method: ['method'],
  name: ['name'],
  process: ['process'],
  processMode: ['process'],
  scheduleType: ['scheduleType', 'executeAt', 'startAt', 'endAt', 'cron'],
  startAt: ['startAt'],
};

/** 切换类表单项（改选项而非填内容）：改动时只清除旧提示，等提交时再校验，避免切换瞬间报红 */
export const SWITCH_DRAFT_KEYS: Array<keyof CollectionDraft> = [
  'collectionType',
  'method',
  'processMode',
  'scheduleType',
];

/**
 * @description 将表单草稿转换为创建/编辑采集任务的提交载荷
 * @param draft 采集表单草稿
 * @param bizId 业务 ID
 * @param now 立即执行时的执行时间戳，默认取当前时间
 * @returns 采集任务提交载荷
 */
export function buildCollectionPayload(draft: CollectionDraft, bizId: number, now = Date.now()): CollectionPayload {
  const collector = draft.collector;
  let selector: ProcessSelector;
  if (draft.method !== 'golang' && draft.processMode === 'command') {
    const hostIds = new Set(draft.hosts.map(host => host.host_id));
    const hostPids = collectHostPids(draft.process.selected.filter(row => hostIds.has(row.bk_host_id)));
    selector = {
      type: 'command',
      config: {
        match_pattern: draft.process.matchPattern.trim(),
        exclude_pattern: draft.process.excludePattern.trim(),
        enable_dynamic_collection: draft.process.dynamic,
        // 手动选择进程时匹配条件可为空，目标进程由 host_pids 直接指定
        ...(!draft.process.dynamic ? { host_pids: hostPids } : {}),
      },
    };
  } else if (draft.method !== 'golang') {
    selector = buildPreviewSelector(draft);
  }
  return {
    bk_biz_id: bizId,
    name: draft.name.trim(),
    collection_method: draft.method,
    collection_type: draft.collectionType,
    target_config: collectionTarget(draft.hosts),
    ...(selector ? { process_selector: selector } : {}),
    collector_config: { ...collector },
    resource_guard_config: { ...draft.resourceGuard },
    schedule:
      draft.scheduleType === 'cron'
        ? {
            type: 'cron',
            cron_expression: draft.cron.trim(),
            effective_start_at: draft.startAt,
            effective_end_at: draft.endAt,
            timezone: draft.timezone,
          }
        : {
            type: draft.scheduleType,
            execute_at: draft.scheduleType === 'immediate' ? now : draft.executeAt,
            timezone: draft.timezone,
          },
  };
}

/**
 * @description 构建进程预览用的匹配配置；命令行方式的提交载荷单独组装，允许手动选择时匹配条件为空
 * @param draft 采集表单草稿
 * @returns 进程选择配置
 * @throws {CollectionFieldError} 进程匹配条件不合法时抛出，field 固定为 process
 */
export function buildPreviewSelector(draft: CollectionDraft): PreviewSelector {
  const process = draft.process;
  // 预览必须带匹配条件，与提交校验（动态下发才必填）不同
  if (draft.processMode === 'command') {
    if (!process.matchPattern.trim()) throw collectionFieldError('process', '请输入命令行匹配条件');
    return {
      type: 'command',
      config: { match_pattern: process.matchPattern.trim(), exclude_pattern: process.excludePattern.trim() },
    };
  }
  const message = processFieldError(draft);
  if (message) throw collectionFieldError('process', message);
  if (draft.processMode === 'pid_file')
    return {
      type: 'pid_file',
      config: {
        pid_path: process.pidPath
          .split(';')
          .map(value => value.trim())
          .join(';'),
      },
    };
  return {
    type: 'pid',
    config: {
      pids: process.pids
        .split(';')
        .map(value => value.trim())
        .join(';'),
    },
  };
}

/**
 * @description 从进程预览行提取可提交的主机 + PID，按主机 + PID 去重并剔除无效或预览失败的行
 * @param rows 进程预览行
 * @returns 去重后的主机 PID 列表
 */
export function collectHostPids(rows: ProcessRow[]): HostPid[] {
  const processes = new Map<string, HostPid>();
  for (const row of rows) {
    if (!Number.isInteger(row.pid) || row.pid <= 0 || row.err_msg) continue;
    processes.set(processKey(row), { bk_host_id: row.bk_host_id, pid: row.pid });
  }
  return [...processes.values()];
}

/**
 * @description 一次跑完全部提交校验，返回各字段的首条错误（文案未翻译，由调用方 t()）
 * @param draft 采集表单草稿
 * @param editing 是否为编辑态，编辑态不允许把调度方式改为立即执行
 * @param now 当前时间戳，用于校验指定执行时间
 * @returns 字段到错误文案的映射，全部合法时为空对象
 */
export function collectionFieldErrors(
  draft: CollectionDraft,
  editing: boolean,
  now = Date.now()
): Partial<Record<CollectionFieldKey, string>> {
  const errors: Partial<Record<CollectionFieldKey, string>> = {};
  const add = (field: CollectionFieldKey, message: string) => {
    errors[field] ??= message;
  };
  if (!draft.name.trim()) add('name', '请输入任务名称');
  if (!draft.hosts.length) add('hosts', '请选择目标主机');
  if (!draft.method || !draft.collectionType) add('method', '请选择采集方式和类型');
  const collector = draft.collector;
  const positive = (value: number) => Number.isFinite(value) && value > 0;
  if (draft.collectionType !== 'go_heap' && (!positive(collector.duration_sec) || collector.duration_sec > 300))
    add('duration_sec', '采集时长须大于 0 且不超过 300 秒');
  if (draft.method === 'perf') {
    if (!positive(collector.frequency_hz)) add('frequency_hz', '请输入有效的采样频率');
    if (!collector.stack_unwind) add('stack_unwind', '请选择栈展开方式');
  }
  if (draft.method === 'golang') {
    if (!collector.ip_address?.trim()) add('ip_address', '请输入采集地址');
    if (!positive(collector.port)) add('port', '请输入有效的端口');
  }
  if (draft.method !== 'golang') {
    const message = processFieldError(draft);
    if (message) add('process', message);
    else if (draft.processMode === 'command' && !draft.process.dynamic) {
      const hostIds = new Set(draft.hosts.map(host => host.host_id));
      const hostPids = collectHostPids(draft.process.selected.filter(row => hostIds.has(row.bk_host_id)));
      if (!hostPids.length) add('process', '请选择目标进程');
      else if (hostPids.length > 500) add('process', '最多选择 500 个进程');
    }
  }
  if (editing && draft.scheduleType === 'immediate') add('scheduleType', '计划任务不支持改为立即执行');
  if (draft.scheduleType === 'once_at') {
    if (!draft.executeAt) add('executeAt', '请选择执行时间');
    else if (draft.executeAt <= now) add('executeAt', '指定执行时间须晚于当前时间');
  }
  if (draft.scheduleType === 'cron') {
    if (!draft.startAt) add('startAt', '请选择开始时间');
    if (!draft.endAt) add('endAt', '请选择结束时间');
    else if (draft.endAt <= now) add('endAt', '结束时间须晚于当前时间');
    else if (draft.endAt <= (draft.startAt ?? 0)) add('endAt', '结束时间须晚于开始时间');
  }
  if (draft.scheduleType === 'cron' && draft.cron.trim().split(/\s+/).length !== 5)
    add('cron', '请填写有效的五段式 Cron 表达式');
  return errors;
}

/**
 * @description 按关键字、调度方式、状态过滤采集任务，并按当前排序规则排序
 * @param tasks 采集任务列表
 * @param query 查询状态
 * @returns 过滤并排序后的任务列表
 */
export function filterCollectionTasks(tasks: CollectionTask[], query: CollectionQueryState) {
  const keyword = query.keyword.trim().toLocaleLowerCase();
  const filtered = tasks.filter(
    task =>
      (!keyword || task.name.toLocaleLowerCase().includes(keyword)) &&
      (!query.scheduleTypes.length || query.scheduleTypes.includes(task.schedule.type)) &&
      (!query.statuses.length || query.statuses.includes(task.task_status))
  );
  if (query.sort) {
    const { sortBy, descending } = query.sort;
    // 执行时间列按计划时间排序（周期任务取生效开始时间，一次性任务取执行时间）
    const value = (task: CollectionTask) =>
      sortBy === 'schedule_time'
        ? task.schedule.type === 'cron'
          ? task.schedule.effective_start_at
          : task.schedule.execute_at
        : task[sortBy];
    filtered.sort(
      (a, b) =>
        (typeof value(a) === 'number' ? value(a) - value(b) : String(value(a)).localeCompare(String(value(b)))) *
        (descending ? -1 : 1)
    );
  }
  return filtered;
}

/**
 * @description 按指定时区格式化时间戳
 * @param value 毫秒时间戳
 * @param timezone 时区
 * @returns 格式化后的时间字符串，无值时返回 --
 */
export function formatCollectionTime(value: number, timezone: string) {
  return value ? dayjs(value).tz(timezone).format('YYYY-MM-DD HH:mm:ss') : '--';
}

/**
 * @description 将进程选择配置转为展示模型：命令行手动选择时按主机分组去重 PID 并解析 IP，其余场景保留渲染所需的原始字段
 * @param selector 进程选择配置
 * @param hosts 已选主机列表，手动选择时用于按 host_id 匹配 IP
 * @returns 带 kind 判别字段的展示模型，文案由组件按 kind 组装
 */
export function getProcessSelectorDisplay(
  selector: ProcessSelector,
  hosts: readonly Pick<CollectionHost, 'host_id' | 'ip' | 'ipv6'>[]
): ProcessSelectorDisplay {
  if (selector.type === 'command') {
    if (selector.config.enable_dynamic_collection === false) {
      const pidsByHost = new Map<number, Set<number>>();
      for (const row of selector.config.host_pids || []) {
        let pids = pidsByHost.get(row.bk_host_id);
        if (!pids) {
          pids = new Set();
          pidsByHost.set(row.bk_host_id, pids);
        }
        pids.add(row.pid);
      }
      if (!pidsByHost.size) return { kind: ProcessSelectorDisplayKindEnum.EMPTY };

      const hostIps = new Map(hosts.map(host => [host.host_id, host.ip || host.ipv6]));
      return {
        groups: Array.from(pidsByHost, ([hostId, pids]) => ({ hostId, ip: hostIps.get(hostId), pids: [...pids] })),
        kind: ProcessSelectorDisplayKindEnum.HOSTS,
      };
    }
    return {
      excludePattern: selector.config.exclude_pattern,
      kind: ProcessSelectorDisplayKindEnum.COMMAND,
      matchPattern: selector.config.match_pattern,
    };
  }
  if (selector.type === 'pid_file')
    return { kind: ProcessSelectorDisplayKindEnum.PID_FILE, pidPath: selector.config.pid_path };
  return { kind: ProcessSelectorDisplayKindEnum.PID, pids: selector.config.pids };
}

/**
 * @description 复用已有任务配置，生成一次立即执行的提交载荷
 * @param task 采集任务
 * @param bizId 业务 ID
 * @param now 立即执行的执行时间戳，默认取当前时间
 * @returns 采集任务提交载荷
 */
export function immediateCollectionPayload(task: CollectionTask, bizId: number, now = Date.now()): CollectionPayload {
  const {
    name,
    collection_method,
    collection_type,
    target_config,
    process_selector,
    collector_config,
    resource_guard_config,
  } = task;
  return {
    bk_biz_id: bizId,
    name,
    collection_method,
    collection_type,
    target_config,
    ...(process_selector ? { process_selector } : {}),
    collector_config,
    resource_guard_config,
    schedule: { type: 'immediate', execute_at: now, timezone: task.schedule.timezone },
    source_task_id: task.task_id,
  };
}

/**
 * @description 按当前进程匹配方式校验匹配条件，返回首条错误文案
 * @param draft 采集表单草稿
 * @returns 未翻译的错误文案，合法时为 undefined
 */
function processFieldError(draft: CollectionDraft): string | undefined {
  const process = draft.process;
  if (draft.processMode === 'command') {
    // 手动选择进程时匹配条件只用于预览，只有动态下发才需要随任务保存，因此只有动态下发要求必填
    if (draft.process.dynamic && !process.matchPattern.trim()) return '请输入命令行匹配条件';
    return undefined;
  }
  if (draft.processMode === 'pid_file') {
    const paths = process.pidPath.split(';').map(value => value.trim());
    if (paths.some(value => !value.startsWith('/'))) return '请输入 PID 文件的绝对路径，多个路径用分号分隔';
    if (paths.length > 20) return '最多输入 20 个 PID 文件路径';
    if (paths.join(';').length > 4096) return 'PID 文件路径总长度不能超过 4096 个字符';
    return undefined;
  }
  const values = process.pids.split(';').map(value => value.trim());
  if (
    !values.length ||
    values.some(value => !/^\d+$/.test(value) || !Number.isSafeInteger(Number(value)) || Number(value) <= 0)
  )
    return '请输入有效的 PID，多个 PID 用分号分隔';
  if (values.length > 1000) return '最多输入 1000 个 PID';
  return undefined;
}
