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
import { cloneDeep, isEqual, omit } from 'lodash';

import { writeDraft, writeRule } from '../transform';
import { canEdit, validateChange } from '../utils/rules';
import { errorText, isWriteRejected, readFieldErrors, readGroupData, sameSnapshot } from './source';

import type { ChangeSet, GroupData, Rule, SaveContext, SaveDraftDTO, SaveEntry, TimeWindow } from '../typings';

/**
 * 确认并写入单组变更
 * @description 复核预览草稿和服务端基线，必要时先建组，再保存并回读。明确拒绝时保留校验反馈，
 * 写入超时、回执异常或回读失败时保留待确认状态，下次预览先核对服务端结果。
 * @param {SaveContext} ctx - 保存流程上下文
 * @param {SaveEntry} entry - 待写入的组条目，状态与结果原地更新
 * @returns {Promise<void>} 写入流程完成的 Promise
 */
export async function commitEntry(ctx: SaveContext, entry: SaveEntry) {
  if (entry.state !== 'ready') return;
  const { source, t } = ctx;
  entry.state = 'saving';
  entry.error = '';
  entry.fieldErrors = undefined;
  /** 仅记录当前正在等待的写入请求，回读阶段的错误不参与写入拒绝判断。 */
  let pendingWrite: 'create' | 'save' | undefined;
  try {
    assertValid(ctx, entry);
    // 确认只授权本次预览的写入内容。后续仅能补入 A3 分配的组 ID。
    if (!entry.reviewed || !isEqual(entry.reviewed, writeDraft(entry.change.draft))) {
      throw new Error(t('草稿已变更，请重新预览'));
    }
    await checkBase(ctx, entry);
    if (entry.saved) return;
    const { draft } = entry.change;
    if (!draft.group.id && !entry.createdId) {
      assertValid(ctx, entry);
      // 建组和写规则是两次独立请求。先标记建组结果待确认，避免请求超时后直接重复建组。
      entry.createUnknown = true;
      pendingWrite = 'create';
      const group = await source.create(draft.group);
      pendingWrite = undefined;
      if (
        !Number.isSafeInteger(group.id) ||
        group.id <= 0 ||
        group.bizId !== ctx.bizId ||
        group.name !== draft.group.name.trim()
      ) {
        throw new Error(t('建组结果未确认，请刷新列表核对，避免重复创建'));
      }
      entry.createdId = group.id;
      entry.createdGroup = group;
      entry.createUnknown = false;
      // 以新建接口返回的能力标记校验 A6-v2 写入条件。
      if (!canEdit(group, ctx.bizId)) throw new Error(t('当前规则组不可编辑或不支持 R2'));
      await checkBase(ctx, entry);
    }
    assertValid(ctx, entry);
    /** A6-v2 必须指向已存在的组。对新建草稿补上 A3 返回的真实 ID。 */
    const assignGroupId = draft.group.id ?? entry.createdId;
    if (assignGroupId == null) throw new Error(t('规则组归属不一致'));
    const body: SaveDraftDTO = { ...cloneDeep(entry.reviewed), assign_group_id: assignGroupId };
    entry.attempted = true;
    pendingWrite = 'save';
    entry.receipt = await source.save(body);
    pendingWrite = undefined;
    // 回执与实际配置都要核验，读失败时保留 attempted 和现有回执供下次核对。
    if (!entry.receipt) throw new Error(t('保存结果未确认'));
    const current = await readGroupData(source, assignGroupId, t);
    if (!verifyWritten(entry, current)) throw new Error(t('回读结果与草稿不一致'));
    entry.saved = current;
    entry.state = 'confirmed';
  } catch (error) {
    if (pendingWrite && isWriteRejected(error)) {
      if (pendingWrite === 'create') entry.createUnknown = false;
      else entry.attempted = false;
      entry.fieldErrors = readFieldErrors(error, entry.change.draft);
    }
    entry.state = entry.attempted || entry.createUnknown ? 'uncertain' : 'failed';
    entry.error = errorText(error, t('保存失败，请重试'), entry.change.draft, t);
  }
}

/**
 * 跳过调试预览直接写入单组变更
 * @description 配置页二次确认后调用：以当前草稿生成可写快照并置为待写入状态，再复用 commitEntry 的建组、写入与回读核验
 * @param {SaveContext} ctx - 保存流程上下文
 * @param {SaveEntry} entry - 待写入的组条目，状态与结果原地更新
 * @returns {Promise<void>} 写入流程完成的 Promise
 */
export async function commitEntryDirect(ctx: SaveContext, entry: SaveEntry) {
  entry.reviewed = writeDraft(entry.change.draft);
  entry.state = 'ready';
  await commitEntry(ctx, entry);
}

/**
 * 创建待处理的保存条目
 * @description 深拷贝变更集，避免后续预览和写入改动调用方持有的草稿
 * @param {ChangeSet} change - 待写入的变更集
 * @returns {SaveEntry} 处于等待状态的保存条目
 */
export function createEntry(change: ChangeSet): SaveEntry {
  return { change: cloneDeep(change), state: 'waiting' };
}

/**
 * 合并行级编辑并生成按组变更集
 * @description 单行修改也按组重读，以编辑时的快照检查目标行，其余行以服务端最新内容为准；
 * 校验标识重复与归属一致性后，按受影响的规则组逐一回读基线并做并发冲突检查，同时拒绝不可编辑的组
 * @param {SaveContext} ctx - 保存流程上下文
 * @param {Rule[]} originals - 编辑器打开时的原始行快照
 * @param {Rule[]} updates - 编辑后的行，含新增行
 * @param {number[]} [deleted] - 需要删除的已保存行标识
 * @returns 按组生成的变更集列表
 */
export async function mergeRows(ctx: SaveContext, originals: Rule[], updates: Rule[], deleted: number[] = []) {
  const { source, bizId, t } = ctx;
  /** 按组汇总的变更集 */
  const changes: ChangeSet[] = [];
  const before = new Set(originals.map(row => row.id));
  const after = updates.filter(row => row.id != null).map(row => row.id);
  if (
    before.size !== originals.length ||
    new Set(after).size !== after.length ||
    new Set(deleted).size !== deleted.length ||
    deleted.some(id => !before.has(id) || after.includes(id))
  ) {
    throw new Error(t('规则 ID 重复或归属不一致'));
  }
  const touched = new Set([...originals, ...updates].map(row => row.groupId));
  for (const id of touched) {
    const base = await readGroupData(source, id, t);
    if (!canEdit(base.group, bizId)) throw new Error(t('当前规则组不可编辑或不支持 R2'));
    const old = new Map(originals.filter(row => row.groupId === id).map(row => [row.id, row]));
    const edit = new Map(updates.filter(row => row.groupId === id && row.id != null).map(row => [row.id, row]));
    const remove = deleted.filter(key => old.has(key));
    const rows = new Map(base.rules.map(row => [row.id, row]));
    for (const [key, original] of old) {
      if (
        !rows.has(key) ||
        !!original.unsupported !== !!rows.get(key).unsupported ||
        !isEqual(writeRule(original), writeRule(rows.get(key)))
      ) {
        throw new Error(t('规则已被其他人修改，请重新加载后核对'));
      }
    }
    if ([...edit.keys()].some(key => !old.has(key))) throw new Error(t('规则 ID 重复或归属不一致'));
    const rules = base.rules.filter(row => !remove.includes(row.id)).map(row => edit.get(row.id) || row);
    rules.push(...updates.filter(row => row.groupId === id && row.id == null));
    changes.push({ base, draft: { group: base.group, rules }, deleted: remove });
  }
  return changes;
}

/**
 * 预览单组变更的调试结果
 * @description 已确认或已核验写入的组直接跳过；复核授权与基线后调试草稿，保留与预览一致的可写快照供确认时逐字段核对
 * @param {SaveContext} ctx - 保存流程上下文
 * @param {SaveEntry} entry - 待预览的组条目，状态与结果原地更新
 * @param {TimeWindow} range - 本次调试使用的时间窗口
 * @returns {Promise<void>} 预览流程完成的 Promise
 */
export async function previewEntry(ctx: SaveContext, entry: SaveEntry, range: TimeWindow) {
  if (entry.state === 'confirmed') return;
  entry.state = 'previewing';
  entry.error = '';
  entry.fieldErrors = undefined;
  entry.preview = undefined;
  entry.reviewed = undefined;
  let debugging = false;
  try {
    assertValid(ctx, entry);
    await checkBase(ctx, entry);
    if (entry.saved) return;
    const draft = cloneDeep(entry.change.draft);
    const reviewed = writeDraft(draft);
    // 建组成功后重试，调试要替换已创建的空组。保留原草稿形态，供确认时逐字段核对。
    if (entry.createdId) draft.group.id = entry.createdId;
    debugging = true;
    entry.preview = await ctx.source.debug(range, draft);
    entry.reviewed = reviewed;
    entry.state = 'ready';
  } catch (error) {
    entry.state = entry.attempted || entry.createUnknown ? 'uncertain' : 'failed';
    if (debugging) entry.fieldErrors = readFieldErrors(error, entry.change.draft);
    entry.error = errorText(error, ctx.t('调试失败，请重试'), entry.change.draft, ctx.t);
  }
}

/**
 * 为变更集挑选保存条目
 * @description 上次结果未知的组复用原条目，由 checkBase 先回读核验是否已写入；
 * 以服务端组标识（含建组后分配的标识）与可写草稿内容匹配，忽略建组前后草稿组标识的差异
 * @param {SaveEntry[]} retained - 上次结果未知的条目
 * @param {ChangeSet} change - 本次待写入的变更集
 * @returns {SaveEntry} 可复用的原条目，没有匹配时为新建条目
 */
export function reuseEntry(retained: SaveEntry[], change: ChangeSet) {
  const body = (draft: ChangeSet['draft']) => omit(writeDraft(draft), 'assign_group_id');
  const found = retained.find(
    entry =>
      (entry.change.base.group.id ?? entry.createdId) === change.base.group.id &&
      isEqual(body(entry.change.draft), body(change.draft))
  );
  return found ?? createEntry(change);
}

/**
 * 校验回读的实际组数据与草稿一致
 * @description 服务端不会按草稿顺序分配 ID：已有行按 ID 比较，新增行按内容和出现次数比对；
 * 同时核对组属性、规则数量、回执中的标识集合（回执存在时），以及已删除行是否仍存在
 * @param {SaveEntry} entry - 已发起写入的组条目
 * @param {GroupData} actual - 回读得到的实际组数据
 * @returns {boolean} 实际内容是否与草稿一致
 */
export function verifyWritten(entry: SaveEntry, actual: GroupData) {
  const { draft, base, deleted } = entry.change;
  /** 写入请求的结果回执，用于核对标识集合 */
  const receipt = entry.receipt;
  const id = draft.group.id ?? entry.createdId;
  if (
    actual.group.id !== id ||
    actual.group.bizId !== draft.group.bizId ||
    actual.group.version !== 2 ||
    actual.rules.some(row => row.unsupported) ||
    actual.group.name !== draft.group.name.trim() ||
    actual.group.priority !== draft.group.priority ||
    !isEqual(actual.group.settings, draft.group.settings) ||
    actual.rules.length !== draft.rules.length
  )
    return false;
  if (
    receipt &&
    (receipt.assign_group_id !== id ||
      receipt.bk_biz_id !== draft.group.bizId ||
      !sameIds(
        receipt.rules,
        actual.rules.map(row => row.id)
      ) ||
      !sameIds(receipt.aborted_rules, deleted))
  )
    return false;
  /** 实际规则按标识索引，供已有行逐条比对 */
  const rows = new Map(actual.rules.map(row => [row.id, row]));
  if (deleted.some(key => rows.has(key))) return false;
  const oldIds = new Set(base.rules.map(row => row.id));
  /** 实际结果中新增行的去标识内容，按出现次数与草稿匹配 */
  const added = actual.rules.filter(row => !oldIds.has(row.id)).map(withoutId);
  for (const expected of draft.rules) {
    if (expected.id != null) {
      if (!rows.has(expected.id) || !isEqual(writeRule(expected), writeRule(rows.get(expected.id)))) return false;
    } else {
      const index = added.findIndex(row => isEqual(row, withoutId(expected)));
      if (index < 0) return false;
      added.splice(index, 1);
    }
  }
  return !added.length;
}

/**
 * 校验保存任务仍然有效
 * @description 上下文失效（空间切换、权限变化或请求取消）或变更集不合法时抛错，阻止后续请求继续写入
 * @param {SaveContext} ctx - 保存流程上下文
 * @param {SaveEntry} entry - 待校验的组条目
 */
function assertValid(ctx: SaveContext, entry: SaveEntry) {
  if (!ctx.active()) throw new Error(ctx.t('业务空间已切换'));
  const error = validateChange(entry.change, ctx.bizId, ctx.groups, ctx.t);
  if (error) throw new Error(error);
}

/**
 * 核对写入基线并处理上次写入结果未知的情况
 * @description 预览与确认前都要检查，覆盖用户查看摘要期间的外部修改；上次写入结果未知时，
 * 回读与目标一致即可确认，仍与原基线一致才允许重试，其他情况按冲突处理；
 * 尚未拿到组标识且建组结果未知时，通过列表排查是否可能已建组
 * @param {SaveContext} ctx - 保存流程上下文
 * @param {SaveEntry} entry - 待检查基线的组条目，命中已确认时会原地更新状态
 */
async function checkBase(ctx: SaveContext, entry: SaveEntry) {
  const { source, t } = ctx;
  const { base, draft } = entry.change;
  const id = base.group.id ?? entry.createdId;
  if (!id) {
    if (entry.createUnknown) {
      const groups = await source.groups();
      // 同名或同优先级只能提示可能已建组，不能据此认领组 ID 并覆盖其规则。
      if (groups.some(group => group.name === draft.group.name.trim() || group.priority === draft.group.priority)) {
        throw new Error(t('建组结果未确认，请刷新列表核对，避免重复创建'));
      }
      entry.createUnknown = false;
    }
    return;
  }
  const current = await readGroupData(source, id, t);
  if (entry.attempted && verifyWritten(entry, current)) {
    entry.saved = current;
    entry.state = 'confirmed';
    return;
  }
  if (!canEdit(current.group, ctx.bizId)) throw new Error(t('当前规则组不可编辑或不支持 R2'));
  // 新建草稿没有服务端基线，A3 刚创建的组应仍为空且组设置未变。
  if (
    base.group.id
      ? !sameSnapshot(base, current)
      : current.rules.length ||
        current.group.name !== draft.group.name.trim() ||
        current.group.priority !== draft.group.priority ||
        !isEqual(current.group.settings, draft.group.settings)
  ) {
    throw new Error(t('规则已被其他人修改，请重新加载后核对'));
  }
  // 回读确认服务端仍处于原基线，允许重新预览并等待用户确认后再写入。
  entry.attempted = false;
  entry.receipt = undefined;
}

/**
 * 比较两个标识集合是否等价
 * @description 要求左侧为无重复数组且长度一致，忽略顺序差异
 * @param {number[]} left - 回执或草稿中的标识列表
 * @param {number[]} right - 实际结果中的标识列表
 * @returns {boolean} 两个集合是否包含相同标识
 */
function sameIds(left: number[], right: number[]) {
  return (
    Array.isArray(left) &&
    left.length === right.length &&
    new Set(left).size === left.length &&
    isEqual(new Set(left), new Set(right))
  );
}

/**
 * 生成不含标识的可写规则内容
 * @description 用于按内容比对服务端新分配标识的行
 * @param {Rule} rule - 待处理的规则
 * @returns 去掉标识后的可写内容
 */
function withoutId(rule: Rule) {
  const { id: _id, ...body } = writeRule(rule);
  return body;
}
