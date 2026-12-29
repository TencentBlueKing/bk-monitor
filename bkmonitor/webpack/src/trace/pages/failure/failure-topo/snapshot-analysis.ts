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
import type { EventStatistics, IMetricItem, MetricEvent } from './types/topo';

export interface RootCauseCacheLike {
  latest?: RootCauseFrameLike;
  diff?: {
    content?: RootCauseFrameLike;
    graph_analysis?: unknown;
    showNodes?: RootCauseNodeLike[];
  }[];
}

export interface RootCauseDisplay {
  summary: string;
  type: RootCauseType;
}

export interface RootCauseNodeLike {
  aggregated_nodes?: unknown[];
  id?: string;
  entity?: {
    anomaly_type?: unknown;
    entity_id?: string;
    properties?: { anomaly_reasons_summary?: unknown };
  };
}

export type RootCauseType = '' | 'rollup' | 'self_anomaly';

export interface SnapshotAnalysis {
  evidence?: SnapshotEvidence[];
  producer?: { algorithm_version?: null | string; engine?: string };
  protocol: string;
  version: string;
  capabilities?: {
    context_expansion?: boolean;
    realtime_events?: boolean;
    realtime_metrics?: boolean;
    snapshot_metrics?: boolean;
  };
  root_causes?: {
    entity_ref: string;
    rank: null | number;
    reason?: null | string | string[];
    scores: SnapshotScore[];
  }[];
}

export interface SnapshotEvidence {
  evidence_descriptor: { kind: string; name: string; source?: string };
  evidence_id: string;
  evidence_type: string;
  unit?: string;
  response: {
    data: {
      dimensions?: unknown[];
      event_level?: string;
      event_name?: string;
      event_source?: string;
      label?: null | number;
      time: number;
      value?: null | number;
    }[];
    meta: { status: string; total?: number };
  };
}

export interface SnapshotScore {
  kind: string;
  method?: null | string;
  value: null | number;
}

interface RootCauseFrameLike {
  graph_analysis?: unknown;
  nodes?: RootCauseNodeLike[];
}

export function allowsRealtimeEvents(analysis?: null | SnapshotAnalysis): boolean {
  return (
    !analysis ||
    (analysis.protocol === 'graph-rca-snapshot' &&
      analysis.version === '1' &&
      analysis.capabilities?.realtime_events === true)
  );
}

export function allowsRealtimeMetrics(analysis?: null | SnapshotAnalysis): boolean {
  return (
    !analysis ||
    (analysis.protocol === 'graph-rca-snapshot' &&
      analysis.version === '1' &&
      analysis.capabilities?.realtime_metrics === true)
  );
}

const ROOT_CAUSE_TYPES = new Set<RootCauseType>(['rollup', 'self_anomaly']);

/** 当前时间轴帧的分组分析和节点；only_diff 历史帧通常没有 graph_rca_results */
export function currentFrameRootCauseSource(
  cache: null | RootCauseCacheLike | undefined,
  timelinePosition: number
): { analysis: unknown; nodes: RootCauseNodeLike[] } {
  const diff = cache?.diff ?? [];
  const lastIndex = diff.length - 1;
  if (!diff.length || timelinePosition === lastIndex) {
    return {
      analysis: cache?.latest?.graph_analysis,
      nodes: cache?.latest?.nodes ?? [],
    };
  }
  const frame = diff[timelinePosition];
  const nodes = new Map<string, RootCauseNodeLike>();
  for (const node of [...(frame?.showNodes ?? []), ...(frame?.content?.nodes ?? [])]) {
    const id = nodeKey(node);
    if (id) nodes.set(id, node);
  }
  return {
    analysis: frame?.content?.graph_analysis ?? frame?.graph_analysis,
    nodes: [...nodes.values()],
  };
}

export function escapeTooltipText(value: string): string {
  return value
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/\n/g, '<br>');
}

/** 按当前帧解析根因类型和摘要；有分组时只认 is_root 实体，无分组时才对照节点字段 */
export function resolveRootCauseDisplay(
  node: null | RootCauseNodeLike | undefined,
  analysis: unknown,
  frameNodes?: RootCauseNodeLike[]
): RootCauseDisplay {
  const empty: RootCauseDisplay = { summary: '', type: '' };
  if (!node || isAggregatedNode(node)) return empty;
  const nodeId = nodeKey(node);
  if (!nodeId) return empty;

  const results = graphRcaResults(analysis);
  if (results?.length) {
    const hits = collectRootHits(results, nodeId);
    if (!hits.matched) return empty;
    return {
      summary: uniqueOrEmpty(hits.summaries),
      type: mappedRootCauseType(uniqueOrEmpty(hits.types)),
    };
  }

  if (frameNodes) {
    const matches = frameNodes.filter(item => nodeKey(item) === nodeId);
    if (matches.length !== 1 || isAggregatedNode(matches[0])) return empty;
    return nodeContrastDisplay(matches[0]);
  }
  return nodeContrastDisplay(node);
}

export function rootCauseTypeI18nKey(type: RootCauseType): '' | '上卷异常' | '自身异常' {
  if (type === 'self_anomaly') return '自身异常';
  if (type === 'rollup') return '上卷异常';
  return '';
}

export function snapshotEvents(
  analysis: null | SnapshotAnalysis | undefined,
  unavailable: string
): null | {
  events: MetricEvent[];
  statistics: EventStatistics;
} {
  if (!analysis) return null;
  const statistics: EventStatistics = { event_source: {}, event_level: {} };
  const groups = new Map<string, MetricEvent>();
  if (analysis.protocol !== 'graph-rca-snapshot' || analysis.version !== '1') return { statistics, events: [] };
  for (const item of analysis.evidence || []) {
    if (item.evidence_type !== 'event' || !['OK', 'PARTIAL'].includes(item.response?.meta?.status)) continue;
    for (const record of item.response.data || []) {
      if (!Number.isFinite(record.time)) continue;
      const source = record.event_source || item.evidence_descriptor.source || unavailable;
      const level = record.event_level || unavailable;
      const name = record.event_name || item.evidence_descriptor.name || unavailable;
      const key = JSON.stringify([source, level, name]);
      if (!groups.has(key))
        groups.set(key, { event_source: source, event_level: level, event_name: name, series: [{ datapoints: [] }] });
      // Each frozen record represents one event; this is a count, not an anomaly score.
      groups.get(key)!.series[0].datapoints.push([record.time, 1]);
      statistics.event_source[source] = (statistics.event_source[source] || 0) + 1;
      statistics.event_level[level] = (statistics.event_level[level] || 0) + 1;
    }
  }
  return { statistics, events: Array.from(groups.values()) };
}

export function snapshotMetrics(analysis?: null | SnapshotAnalysis): IMetricItem[] | null {
  if (!analysis) return null;
  if (analysis.protocol !== 'graph-rca-snapshot' || analysis.version !== '1') return [];
  return (analysis.evidence || [])
    .filter(item => item.evidence_type === 'metric')
    .flatMap(item => {
      if (!['OK', 'PARTIAL'].includes(item.response?.meta?.status)) return [];
      const series: IMetricItem['time_series'] = {};
      for (const point of item.response.data || []) {
        const value = point.value;
        if (!Number.isFinite(point.time) || (value !== null && typeof value !== 'number')) continue;
        if (typeof value === 'number' && !Number.isFinite(value)) continue;
        const dimensions = point.dimensions || [];
        const key = dimensions.length ? JSON.stringify(dimensions) : 'default';
        if (!series[key]) series[key] = { datapoints: [], unit: item.unit || '' };
        series[key].datapoints.push([point.time, value, point.label || 0]);
      }
      if (!Object.values(series).some(value => value.datapoints.some(point => point[1] !== null))) return [];
      for (const value of Object.values(series)) value.datapoints.sort((a, b) => a[0] - b[0]);
      return [
        {
          display_by_dimensions: Object.keys(series).some(key => key !== 'default'),
          metric_alias: item.evidence_descriptor.name,
          metric_name: item.evidence_descriptor.name,
          metric_type: 'snapshot',
          time_series: series,
        },
      ];
    });
}

export function topologyEdgeId(edge: {
  edge_type?: string;
  id?: string;
  properties?: { edge_id?: string; relation?: unknown };
  source?: string;
  target?: string;
}): string {
  return (
    edge.id ||
    edge.properties?.edge_id ||
    JSON.stringify([edge.source, edge.target, edge.edge_type, edge.properties?.relation ?? null])
  );
}

function asDisplayText(value: unknown): string {
  return typeof value === 'string' ? value.replace(/^\s+|\s+$/g, '') : '';
}

function collectRootHits(results: unknown[], nodeId: string) {
  const summaries: string[] = [];
  const types: string[] = [];
  let matched = 0;
  for (const group of results) {
    const entities = (group as { entities?: unknown })?.entities;
    if (!Array.isArray(entities)) continue;
    for (const entity of entities) {
      if (!entity || typeof entity !== 'object') continue;
      const item = entity as {
        anomaly_reasons_summary?: unknown;
        anomaly_type?: unknown;
        entity_id?: unknown;
        is_root?: unknown;
      };
      if (item.is_root !== true || item.entity_id !== nodeId) continue;
      matched += 1;
      types.push(typeof item.anomaly_type === 'string' ? item.anomaly_type : '');
      summaries.push(asDisplayText(item.anomaly_reasons_summary));
    }
  }
  return { matched, summaries, types };
}

function graphRcaResults(analysis: unknown): null | unknown[] {
  const results = (analysis as null | { graph_rca_results?: unknown })?.graph_rca_results;
  return Array.isArray(results) ? results : null;
}

function isAggregatedNode(node?: null | RootCauseNodeLike): boolean {
  return Array.isArray(node?.aggregated_nodes) && node.aggregated_nodes.length > 0;
}

function mappedRootCauseType(value: string): RootCauseType {
  return ROOT_CAUSE_TYPES.has(value as RootCauseType) ? (value as RootCauseType) : '';
}

function nodeContrastDisplay(node: RootCauseNodeLike): RootCauseDisplay {
  const typeValue = typeof node.entity?.anomaly_type === 'string' ? node.entity.anomaly_type : '';
  return {
    summary: asDisplayText(node.entity?.properties?.anomaly_reasons_summary),
    type: mappedRootCauseType(typeValue),
  };
}

function nodeKey(node?: null | RootCauseNodeLike): string {
  if (typeof node?.id === 'string' && node.id) return node.id;
  if (typeof node?.entity?.entity_id === 'string' && node.entity.entity_id) return node.entity.entity_id;
  return '';
}

function uniqueOrEmpty(values: string[]): string {
  const distinct = [...new Set(values.filter(Boolean))];
  return distinct.length === 1 ? distinct[0] : '';
}
