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
import time
from collections import defaultdict
from dataclasses import dataclass
from typing import NamedTuple

import elasticsearch
import elasticsearch5
import elasticsearch6
from django.conf import settings

from bkmonitor.utils.common_utils import chunks
from bkmonitor.utils.time_tools import datetime_str_to_datetime

logger = logging.getLogger("metadata")

ROTATION_BATCH_SIZE = 12
SNAPSHOT_MAX_AGE_SECONDS = 15.0

BATCH_MODE_OFF = "off"
BATCH_MODE_SHADOW = "shadow"
BATCH_MODE_SKIP = "skip"

SHADOW_STATUS_OK = "ok"
SHADOW_STATUS_DIVERGENCE = "divergence"
SHADOW_STATUS_ERROR = "error"

ES_NOT_FOUND = (elasticsearch.NotFoundError, elasticsearch5.NotFoundError, elasticsearch6.NotFoundError)


class RotationBatchSnapshot(NamedTuple):
    index_stats: dict
    index_aliases: dict
    write_bindings: dict
    index_mappings: dict
    fetched_at: float = 0.0

    def is_stale(self, max_age_seconds: float = SNAPSHOT_MAX_AGE_SECONDS) -> bool:
        return max_age_seconds > 0 and self.fetched_at > 0 and time.monotonic() - self.fetched_at > max_age_seconds


@dataclass(frozen=True)
class RotationCheckResult:
    can_skip: bool
    reason: str
    latest_index: str = ""
    target_dates: tuple[str, ...] = ()


@dataclass(frozen=True)
class ShadowVerifyResult:
    status: str
    detail: str = ""


def _cluster_in_setting(cluster_id: int | None, configured) -> bool:
    if not configured:
        return False
    if "*" in configured:
        return True
    if cluster_id is None:
        return False
    return cluster_id in configured or str(cluster_id) in configured


def get_rotation_batch_mode(cluster_id: int | None) -> str:
    """按集群返回批量只读判断模式：skip（生效跳过）/ shadow（旁路对账）/ off（原流程）。配置读取异常时兜底 off。"""
    try:
        if _cluster_in_setting(cluster_id, getattr(settings, "ES_INDEX_ROTATION_BATCH_SKIP_CLUSTER_IDS", [])):
            return BATCH_MODE_SKIP
        if _cluster_in_setting(cluster_id, getattr(settings, "ES_INDEX_ROTATION_BATCH_SHADOW_CLUSTER_IDS", [])):
            return BATCH_MODE_SHADOW
        return BATCH_MODE_OFF
    except Exception:
        logger.exception("Cannot resolve ES rotation batch mode for cluster %s, fallback to off", cluster_id)
        return BATCH_MODE_OFF


def _extract_es_alias_payload(info) -> dict:
    """兼容 ES 5.6 多模式 get_alias 部分命中返回 404 时，同一响应体同时包含顶层 error/status 与有效索引条目的场景。"""
    if not isinstance(info, dict):
        return {}
    return {
        index: details
        for index, details in info.items()
        if isinstance(index, str)
        and index not in ("error", "status")
        and isinstance(details, dict)
        and isinstance(details.get("aliases"), dict)
    }


def _safe_read_rotation_batch(batch) -> RotationBatchSnapshot | None:
    try:
        return _read_rotation_batch(batch)
    except Exception:
        logger.exception("Cannot read ES rotation batch for cluster %s", batch[0].storage_cluster_id)
        return None


def iter_rotation_batches(storages, max_age_seconds: float = SNAPSHOT_MAX_AGE_SECONDS):
    """按租户与存储集群分批执行只读查询，返回 (storage, snapshot)；批次内快照超过有效期自动对剩余表重读。"""
    groups = defaultdict(list)
    for storage in storages:
        groups[storage.bk_tenant_id, storage.storage_cluster_id].append(storage)
    for group in groups.values():
        for batch in chunks(group, ROTATION_BATCH_SIZE):
            snapshot = _safe_read_rotation_batch(batch)
            for idx, storage in enumerate(batch):
                if (
                    idx > 0
                    and snapshot is not None
                    and max_age_seconds > 0
                    and time.monotonic() - snapshot.fetched_at > max_age_seconds
                ):
                    snapshot = _safe_read_rotation_batch(batch[idx:])
                yield storage, snapshot


def _match_version_indices(storage, index_stats: dict) -> tuple[str, dict]:
    """按 v2 优先、v1 回退精确匹配当前表的物理索引。"""
    for version, pattern in (("v2", storage.index_re_v2), ("v1", storage.index_re_v1)):
        matches = {name: row for name, row in index_stats.items() if pattern.fullmatch(name)}
        if matches:
            return version, matches
    return "", {}


def _latest_index_info(storage, matches: dict, version: str) -> dict:
    """复刻 ESStorage.current_index_info 的最新索引选择逻辑（纯只读）。"""
    index_re = storage.index_re_v2 if version == "v2" else storage.index_re_v1
    max_index = 0
    max_datetime_object = None
    for stat_index_name in matches:
        re_result = index_re.fullmatch(stat_index_name)
        if re_result is None:
            continue
        current_index = int(re_result.group("index"))
        current_datetime_object = datetime_str_to_datetime(
            re_result.group("datetime"), storage.date_format, storage.time_zone
        )
        if max_datetime_object is None or current_datetime_object > max_datetime_object:
            max_datetime_object = current_datetime_object
            max_index = current_index
        elif current_datetime_object == max_datetime_object and current_index > max_index:
            max_index = current_index

    if max_datetime_object is None:
        raise ValueError(f"no matched index for {storage.table_id}")

    latest_index_name = storage.make_index_name(max_datetime_object, max_index, version)
    return {
        "index_version": version,
        "datetime_object": max_datetime_object,
        "index": max_index,
        "size": matches[latest_index_name]["primaries"]["store"]["size_in_bytes"],
    }


def _read_rotation_batch(batch) -> RotationBatchSnapshot | None:
    """对同一批次结果表执行 4 次只读 ES 请求：stats、物理索引别名、写别名反查、最新索引 mapping。"""
    fetched_at = time.monotonic()
    client = batch[0].get_client()
    patterns = [pattern for s in batch for pattern in (s.search_format_v2(), s.search_format_v1())]
    index_pattern = ",".join(patterns)

    stats = client.indices.stats(
        index=index_pattern,
        metric="store",
        filter_path="_shards.failed,indices.*.primaries.store.size_in_bytes",
    )
    if "_shards" not in stats or stats["_shards"].get("failed"):
        return None
    index_stats = stats.get("indices", {})

    # 1) 按受管物理索引拉取别名，供读别名校验。
    try:
        index_aliases = client.indices.get_alias(index=index_pattern)
    except ES_NOT_FOUND as error:
        index_aliases = _extract_es_alias_payload(error.info)

    # 2) 按写别名模式反查全集群绑定，识别写别名指向批外索引或重复绑定的异常。
    write_names = [f"write_*_{s.index_name}" for s in batch]
    try:
        raw_write_aliases = client.indices.get_alias(name=",".join(write_names))
    except ES_NOT_FOUND as error:
        raw_write_aliases = _extract_es_alias_payload(error.info)

    write_bindings = defaultdict(dict)
    for index, details in raw_write_aliases.items():
        for alias, options in details["aliases"].items():
            write_bindings[alias][index] = options

    # 3) 仅为每张表的最新物理索引批量读取 mapping，避免拉取历史索引导致响应体过大。
    latest_indices = []
    for storage in batch:
        try:
            version, matches = _match_version_indices(storage, index_stats)
            if not matches:
                continue
            latest = _latest_index_info(storage, matches, version)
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
        fetched_at=fetched_at,
    )


def _rotation_reason(storage, latest: dict, index_name: str, now: datetime.datetime, mapping=None) -> str | None:
    """按 ESStorage._should_create_index 相同规则判断最新索引是否需要轮转（纯只读，不上报指标）。"""
    if latest["size"] / 1024.0 / 1024.0 / 1024.0 > storage.slice_size:
        return "over_slice_size"
    if not storage.is_mapping_same(index_name, mapping=mapping):
        return "mapping_changed"
    if latest["datetime_object"] < now - datetime.timedelta(days=storage.retention):
        return "expired"
    if storage.archive_index_days > 0 and latest["datetime_object"] < now - datetime.timedelta(
        days=storage.archive_index_days
    ):
        return "need_archive"
    if storage.warm_phase_days > 0 and latest["datetime_object"] < now - datetime.timedelta(
        days=storage.warm_phase_days
    ):
        return "need_warm_phase"
    return None


def _target_alias_dates(storage, now: datetime.datetime) -> tuple[str, ...]:
    """计算当前轮次 create_or_update_aliases(ahead_time=slice_gap) 需要保障的日期集合。"""
    dates = {
        now.strftime(storage.date_format),
        (now + datetime.timedelta(minutes=storage.slice_gap)).strftime(storage.date_format),
    }
    return tuple(sorted(dates))


def check_rotation_batch(
    storage, snapshot: RotationBatchSnapshot | None, max_age_seconds: float = SNAPSHOT_MAX_AGE_SECONDS
) -> RotationCheckResult:
    """纯只读判断结果表是否无需轮转：仅在快照新鲜、信息齐全、无需建索引且目标读写别名完全匹配时返回 can_skip=True。"""
    if snapshot is None:
        return RotationCheckResult(can_skip=False, reason="batch_snapshot_unavailable")
    if snapshot.is_stale(max_age_seconds):
        return RotationCheckResult(can_skip=False, reason="snapshot_stale")
    try:
        route = storage.bk_tenant_id, storage.storage_cluster_id, storage.table_id
        storage.refresh_from_db()
        if route != (storage.bk_tenant_id, storage.storage_cluster_id, storage.table_id):
            return RotationCheckResult(can_skip=False, reason="route_changed")

        if not storage.index_settings or storage.index_settings == "{}":
            return RotationCheckResult(can_skip=False, reason="invalid_settings")
        if not storage.mapping_settings or storage.mapping_settings == "{}":
            return RotationCheckResult(can_skip=False, reason="invalid_settings")

        version, matches = _match_version_indices(storage, snapshot.index_stats)
        if not matches:
            return RotationCheckResult(can_skip=False, reason="index_missing")

        latest = _latest_index_info(storage, matches, version)
        now = storage.now
        if latest["datetime_object"] > now:
            return RotationCheckResult(can_skip=False, reason="ahead_of_now")
        if storage.slice_gap < 0:
            return RotationCheckResult(can_skip=False, reason="invalid_slice_gap")

        index = storage.make_index_name(latest["datetime_object"], latest["index"], version)
        dates = _target_alias_dates(storage, now)

        attached_aliases = snapshot.index_aliases.get(index, {}).get("aliases", {})
        for date in dates:
            write = snapshot.write_bindings.get(f"write_{date}_{storage.index_name}", {})
            if write != {index: {}}:
                return RotationCheckResult(
                    can_skip=False, reason="write_alias_mismatch", latest_index=index, target_dates=dates
                )
            if attached_aliases.get(f"{storage.index_name}_{date}_read") != {}:
                return RotationCheckResult(
                    can_skip=False, reason="read_alias_mismatch", latest_index=index, target_dates=dates
                )

        mapping_entry = snapshot.index_mappings.get(index)
        if not isinstance(mapping_entry, dict) or "mappings" not in mapping_entry:
            return RotationCheckResult(can_skip=False, reason="mapping_missing", latest_index=index, target_dates=dates)

        reason = _rotation_reason(storage, latest, index, now, mapping=mapping_entry["mappings"])
        if reason is not None:
            return RotationCheckResult(can_skip=False, reason=reason, latest_index=index, target_dates=dates)

        return RotationCheckResult(can_skip=True, reason="current", latest_index=index, target_dates=dates)
    except Exception:
        logger.exception("Cannot check ES rotation batch data for table %s", storage.table_id)
        return RotationCheckResult(can_skip=False, reason="check_error")


def check_shadow_live_divergence(storage, check: RotationCheckResult) -> ShadowVerifyResult:
    """旁路对账（原流程执行前）：当批量判跳过时，用实时只读查询核对索引、轮转规则及读写别名（含 options）。"""
    if not check.can_skip:
        return ShadowVerifyResult(status=SHADOW_STATUS_OK)
    try:
        latest = storage.current_index_info()
        live_index = storage.make_index_name(latest["datetime_object"], latest["index"], latest["index_version"])
        now = storage.now
        if latest["datetime_object"] > now:
            return ShadowVerifyResult(status=SHADOW_STATUS_DIVERGENCE, detail=f"live_ahead_of_now:{live_index}")
        if live_index != check.latest_index:
            return ShadowVerifyResult(
                status=SHADOW_STATUS_DIVERGENCE, detail=f"latest_index_mismatch:{check.latest_index}->{live_index}"
            )

        reason = _rotation_reason(storage, latest, live_index, now, mapping=None)
        if reason is not None:
            return ShadowVerifyResult(status=SHADOW_STATUS_DIVERGENCE, detail=f"rotation_needed:{reason}")

        try:
            live_attached = storage.es_client.indices.get_alias(index=live_index).get(live_index, {}).get("aliases", {})
        except ES_NOT_FOUND:
            live_attached = {}

        for date in _target_alias_dates(storage, now):
            write_alias = f"write_{date}_{storage.index_name}"
            read_alias = f"{storage.index_name}_{date}_read"
            try:
                live_write = storage.es_client.indices.get_alias(name=write_alias)
            except ES_NOT_FOUND:
                live_write = {}
            live_write_bindings = {
                idx: details.get("aliases", {}).get(write_alias)
                for idx, details in live_write.items()
                if isinstance(details, dict)
            }
            if live_write_bindings != {live_index: {}}:
                return ShadowVerifyResult(
                    status=SHADOW_STATUS_DIVERGENCE,
                    detail=f"write_alias_mismatch:{write_alias}:{live_write_bindings}",
                )
            if live_attached.get(read_alias) != {}:
                return ShadowVerifyResult(
                    status=SHADOW_STATUS_DIVERGENCE,
                    detail=f"read_alias_mismatch:{read_alias}:{live_attached.get(read_alias)}",
                )
        return ShadowVerifyResult(status=SHADOW_STATUS_OK)
    except ES_NOT_FOUND:
        return ShadowVerifyResult(status=SHADOW_STATUS_DIVERGENCE, detail="live_index_missing")
    except Exception as error:
        logger.warning(
            "es_rotation shadow pre-check failed: cluster_id->[%s], table_id->[%s], error->[%s]",
            storage.storage_cluster_id,
            storage.table_id,
            error,
        )
        return ShadowVerifyResult(status=SHADOW_STATUS_ERROR, detail=f"pre_check_error:{error}")


def check_shadow_post_divergence(storage, check: RotationCheckResult) -> ShadowVerifyResult:
    """旁路对账（原流程执行后）：核对原流程是否实际切换/新建了最新索引。"""
    if not check.can_skip:
        return ShadowVerifyResult(status=SHADOW_STATUS_OK)
    try:
        latest = storage.current_index_info()
        post_index = storage.make_index_name(latest["datetime_object"], latest["index"], latest["index_version"])
        if post_index != check.latest_index:
            return ShadowVerifyResult(
                status=SHADOW_STATUS_DIVERGENCE,
                detail=f"post_latest_index_changed:{check.latest_index}->{post_index}",
            )
        return ShadowVerifyResult(status=SHADOW_STATUS_OK)
    except Exception as error:
        logger.warning(
            "es_rotation shadow post-check failed: cluster_id->[%s], table_id->[%s], error->[%s]",
            storage.storage_cluster_id,
            storage.table_id,
            error,
        )
        return ShadowVerifyResult(status=SHADOW_STATUS_ERROR, detail=f"post_check_error:{error}")
