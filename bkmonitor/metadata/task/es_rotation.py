"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import datetime
import logging
from collections import defaultdict
from typing import NamedTuple

from bkmonitor.utils.common_utils import chunks
from metadata.models.storage import ES_NOT_FOUND, _extract_es_alias_payload

logger = logging.getLogger("metadata")

ROTATION_BATCH_SIZE = 12


class RotationBatchSnapshot(NamedTuple):
    index_stats: dict
    index_aliases: dict
    write_bindings: dict
    index_mappings: dict


def iter_rotation_batches(storages):
    groups = defaultdict(list)
    for storage in storages:
        groups[storage.bk_tenant_id, storage.storage_cluster_id].append(storage)
    for group in groups.values():
        # 两种索引命名共用一次 GET，为较长的表名预留请求行空间。
        for batch in chunks(group, ROTATION_BATCH_SIZE):
            try:
                snapshot = _read_rotation_batch(batch)
            except Exception:
                logger.exception("Cannot read ES rotation batch for cluster %s", batch[0].storage_cluster_id)
                snapshot = None
            for storage in batch:
                yield storage, snapshot


def _match_latest_index(storage, index_stats):
    for version, pattern in (("v2", storage.index_re_v2), ("v1", storage.index_re_v1)):
        matches = {name: row for name, row in index_stats.items() if pattern.fullmatch(name)}
        if matches:
            return version, matches
    return "", {}


def _read_rotation_batch(batch):
    client = batch[0].get_client()
    patterns = [pattern for s in batch for pattern in (s.search_format_v2(), s.search_format_v1())]
    index_pattern = ",".join(patterns)
    stats = client.indices.stats(
        index=index_pattern,
        metric="store",
        filter_path="_shards.failed,indices.*.primaries.store.size_in_bytes",
    )
    if stats["_shards"]["failed"]:
        return None
    index_stats = stats.get("indices", {})

    # 按受管物理索引拉取全量别名（含无别名孤儿索引、closed 索引、旧版写别名和自定义别名），
    # 供读别名校验及 clean_index_v2 / reallocate_index 复用。
    try:
        index_aliases = client.indices.get_alias(index=index_pattern)
    except ES_NOT_FOUND as error:
        index_aliases = _extract_es_alias_payload(error.info)

    # 仅按写别名反查全集群绑定，用于识别写别名指向该批受管索引之外的异常情况。
    write_names = [f"write_*_{s.index_name}" for s in batch]
    try:
        raw_write_aliases = client.indices.get_alias(name=",".join(write_names))
    except ES_NOT_FOUND as error:
        raw_write_aliases = _extract_es_alias_payload(error.info)
    write_bindings = defaultdict(dict)
    for index, details in raw_write_aliases.items():
        for alias, options in details["aliases"].items():
            write_bindings[alias][index] = options

    # 仅为每张表的最新物理索引批量读取 mapping，避免拉取历史索引导致响应体过大。
    latest_indices = []
    for storage in batch:
        try:
            version, matches = _match_latest_index(storage, index_stats)
            if not matches:
                continue
            latest = storage.latest_index_info(matches, version)
            latest_index = storage.make_index_name(latest["datetime_object"], latest["index"], version)
            if latest_index not in latest_indices:
                latest_indices.append(latest_index)
        except Exception:
            continue

    index_mappings = {}
    if latest_indices:
        try:
            index_mappings = client.indices.get_mapping(index=",".join(latest_indices), ignore_unavailable=True)
        except ES_NOT_FOUND:
            index_mappings = {}
        except Exception:
            logger.exception("Cannot read ES mappings batch for cluster %s", batch[0].storage_cluster_id)
            index_mappings = {}

    return RotationBatchSnapshot(
        index_stats=index_stats,
        index_aliases=index_aliases,
        write_bindings=write_bindings,
        index_mappings=index_mappings,
    )


def table_index_aliases(storage, snapshot):
    """从批次快照提取当前表受管物理索引的别名副本，供清理与冷热维护复用。"""
    if snapshot is None:
        return None
    pattern = storage.index_re_common
    return {
        name: {"aliases": dict(details.get("aliases", {}))}
        for name, details in snapshot.index_aliases.items()
        if pattern.fullmatch(name)
    }


def rotation_is_current(storage, snapshot):
    """只有索引和目标别名均无需处理时才跳过；读取不完整时由原流程重查。"""
    try:
        route = storage.bk_tenant_id, storage.storage_cluster_id, storage.table_id
        storage.refresh_from_db()
        if route != (storage.bk_tenant_id, storage.storage_cluster_id, storage.table_id):
            return False
        version, matches = _match_latest_index(storage, snapshot.index_stats)
        if not matches:
            return False
        latest = storage.latest_index_info(matches, version)
        now = storage.now
        if latest["datetime_object"] > now or storage.slice_gap < 0:
            return False
        index = storage.make_index_name(latest["datetime_object"], latest["index"], version)
        dates = {
            now.strftime(storage.date_format),
            (now + datetime.timedelta(minutes=storage.slice_gap)).strftime(storage.date_format),
        }
        attached_aliases = snapshot.index_aliases.get(index, {}).get("aliases", {})
        for date in dates:
            write = snapshot.write_bindings.get(f"write_{date}_{storage.index_name}", {})
            if write != {index: {}} or attached_aliases.get(f"{storage.index_name}_{date}_read") != {}:
                return False
        mapping_entry = snapshot.index_mappings.get(index)
        mapping = mapping_entry.get("mappings") if isinstance(mapping_entry, dict) else None
        return storage.index_rotation_reason(latest, mapping=mapping) is None
    except Exception:
        logger.exception("Cannot check ES rotation batch data for table %s", storage.table_id)
        return False
