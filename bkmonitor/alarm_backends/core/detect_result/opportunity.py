"""Low-frequency CHECK_RESULT trimming for Access groups and selected strategies."""

import logging
import time
import zlib
from collections.abc import Mapping

from django.conf import settings

from alarm_backends.core.cache import key
from alarm_backends.core.cache.strategy import StrategyCacheManager
from alarm_backends.core.control.item import detect_result_point_required
from alarm_backends.core.detect_result import CheckResult
from alarm_backends.core.detect_result.clean import CleanResult

logger = logging.getLogger("core.detect_result")

OPPORTUNITY_PERIOD_SECONDS = 2 * 60 * 60
OPPORTUNITY_PHASE_START_MINUTE = 30
OPPORTUNITY_PHASE_MINUTES = 60
OPPORTUNITY_MARKER_TTL_SECONDS = 5 * 60
SCHEDULED_TRIM_CYCLE_SECONDS = 30 * 60
# 周期边界放在 :15/:45，略早于 :17/:47 投递时刻：排队晚到仍记在本轮周期，不会占用下一轮的标记。
SCHEDULED_TRIM_CYCLE_OFFSET_SECONDS = 15 * 60
SCHEDULED_TRIM_MAX_STRATEGIES = 20


def opportunity_minute(strategy_group_key: str) -> int:
    """Return one stable minute in the middle half of each two-hour cycle."""
    group_hash = zlib.crc32(str(strategy_group_key).encode("utf-8"))
    return OPPORTUNITY_PHASE_START_MINUTE + group_hash % OPPORTUNITY_PHASE_MINUTES


def claim_opportunity_trim(strategy_group_key: str, timestamp: float) -> bool:
    """Claim this group's opportunity only during its stable candidate minute."""
    cycle_id, offset = divmod(int(timestamp), OPPORTUNITY_PERIOD_SECONDS)
    if offset // 60 != opportunity_minute(strategy_group_key):
        return False

    marker_key = key.CHECK_RESULT_OPPORTUNITY_TRIM_MARKER_KEY.get_key(
        strategy_group_key=strategy_group_key,
        cycle_id=cycle_id,
    )
    return bool(
        key.CHECK_RESULT_OPPORTUNITY_TRIM_MARKER_KEY.client.set(
            marker_key,
            1,
            ex=OPPORTUNITY_MARKER_TTL_SECONDS,
            nx=True,
        )
    )


def _is_no_data_window_safe(item: Mapping, point_remain: int) -> bool:
    no_data_config = item.get("no_data_config", {})
    if not isinstance(no_data_config, Mapping):
        return False
    if not no_data_config.get("is_enabled"):
        return True

    continuous = no_data_config.get("continuous")
    if isinstance(continuous, bool):
        return False
    try:
        continuous = int(continuous)
    except (TypeError, ValueError):
        return False
    return continuous > 0 and continuous + 2 <= point_remain


def _check_result_keys(strategy_id: int, item_id: int, checkpoint_fields) -> list[str]:
    cache_keys = []
    for field in checkpoint_fields:
        if isinstance(field, bytes):
            field = field.decode("utf-8")
        try:
            *_, dimensions_md5, level = field.split(".")
        except ValueError:
            logger.warning(
                "skip invalid CHECK_RESULT checkpoint field for strategy(%s) item(%s): %s",
                strategy_id,
                item_id,
                field,
            )
            continue
        cache_keys.append(
            key.CHECK_RESULT_CACHE_KEY.get_key(
                strategy_id=strategy_id,
                item_id=item_id,
                dimensions_md5=dimensions_md5,
                level=level,
            )
        )
    return cache_keys


def _empty_stats() -> dict[str, int]:
    return {
        "strategy_count": 0,
        "item_count": 0,
        "scanned_fields": 0,
        "zrem_commands": 0,
        "removed_members": 0,
    }


def trim_scheduled_strategy():
    """Trim opt-in strategies once per half-hour, after the full cleanup start.

    The whole allowlist is handled by each run so a delayed delivery never changes which
    strategies are trimmed; per-strategy cycle markers only deduplicate repeated deliveries.
    Cycles start shortly before each delivery minute, so a run delayed within the task expiry
    still claims its own cycle instead of the next one.
    """
    ids = settings.CHECK_RESULT_TRIM_STRATEGY_IDS
    if not ids:
        return
    if (
        not isinstance(ids, list | tuple)
        or len(ids) > SCHEDULED_TRIM_MAX_STRATEGIES
        or any(type(i) is not int or i <= 0 for i in ids)
    ):
        raise ValueError("Expected at most 20 positive integer strategy IDs")
    cycle = (int(time.time()) - SCHEDULED_TRIM_CYCLE_OFFSET_SECONDS) // SCHEDULED_TRIM_CYCLE_SECONDS
    marker = key.CHECK_RESULT_OPPORTUNITY_TRIM_MARKER_KEY
    for strategy_id in sorted(set(ids)):
        marker_key = marker.get_key(
            strategy_group_key=f"scheduled-{strategy_id}", cycle_id=cycle, strategy_id=strategy_id
        )
        if not marker.client.set(marker_key, 1, ex=SCHEDULED_TRIM_CYCLE_SECONDS, nx=True):
            continue
        try:
            _trim_scheduled_strategy(strategy_id)
        except Exception:
            logger.exception("skip failed CHECK_RESULT scheduled trim for strategy(%s)", strategy_id)


def _trim_scheduled_strategy(strategy_id: int):
    strategy = StrategyCacheManager.get_strategy_by_id(strategy_id)
    if not strategy or strategy.get("id") != strategy_id or not strategy.get("detects"):
        return
    point_remain = detect_result_point_required(strategy)
    stats = _empty_stats()
    stats["strategy_count"] = 1
    for item in strategy.get("items") or []:
        if not _is_no_data_window_safe(item, point_remain):
            continue
        stats["item_count"] += 1
        try:
            _trim_item(strategy_id, item["id"], point_remain, stats, paced=True)
        except Exception:
            logger.exception(
                "skip failed CHECK_RESULT scheduled trim for strategy(%s) item(%s)", strategy_id, item.get("id")
            )
    logger.info("CHECK_RESULT scheduled trim strategy(%s) keep(%s) stats(%s)", strategy_id, point_remain, stats)


def trim_strategy_group(strategy_group_key: str) -> dict[str, int]:
    """Trim current items in one group using bounded HSCAN and ZREM only."""
    stats = _empty_stats()
    group_detail = StrategyCacheManager.get_strategy_group_detail(strategy_group_key)
    if not isinstance(group_detail, Mapping) or not group_detail:
        return stats

    target_items = {}
    for raw_strategy_id, raw_item_ids in group_detail.items():
        try:
            strategy_id = int(raw_strategy_id)
            target_items[strategy_id] = {int(item_id) for item_id in raw_item_ids}
        except (TypeError, ValueError):
            logger.warning("skip invalid strategy group member: %s=%s", raw_strategy_id, raw_item_ids)

    strategies = StrategyCacheManager.get_strategy_by_ids(list(target_items))
    for strategy in strategies:
        strategy_id = strategy.get("id")
        if strategy_id not in target_items:
            continue
        try:
            point_remain = detect_result_point_required(strategy)
        except Exception:
            logger.exception("skip opportunity trim with invalid strategy(%s) retention", strategy_id)
            continue

        stats["strategy_count"] += 1
        for item in strategy.get("items") or []:
            item_id = item.get("id")
            if item_id not in target_items[strategy_id] or not _is_no_data_window_safe(item, point_remain):
                continue

            stats["item_count"] += 1
            try:
                _trim_item(strategy_id, item_id, point_remain, stats)
            except Exception:
                logger.exception(
                    "skip failed CHECK_RESULT opportunity trim for strategy(%s) item(%s)",
                    strategy_id,
                    item_id,
                )
    return stats


def _trim_item(strategy_id, item_id, point_remain, stats, *, paced=False):
    checkpoint_client = key.LAST_CHECKPOINTS_CACHE_KEY.client
    checkpoint_key = key.LAST_CHECKPOINTS_CACHE_KEY.get_key(strategy_id=strategy_id, item_id=item_id)
    cursor = 0
    while True:
        next_cursor, checkpoint_fields = CleanResult.scan_last_checkpoint_page(
            checkpoint_client,
            checkpoint_key,
            cursor=cursor,
            count=settings.CHECK_RESULT_CLEAN_HSCAN_COUNT,
            max_fields=settings.CHECK_RESULT_CLEAN_HSCAN_MAX_FIELDS,
        )
        stats["scanned_fields"] += len(checkpoint_fields)
        cache_keys = _check_result_keys(strategy_id, item_id, checkpoint_fields)
        if cache_keys:
            removed = CheckResult.trim_check_result_caches(cache_keys, point_remain)
            stats["zrem_commands"] += len(cache_keys)
            stats["removed_members"] += sum(int(value or 0) for value in removed)
        if next_cursor == 0:
            break
        if paced:
            # 在 cron 进程内限制连续扫描速率，不给检测写入路径增加请求。
            time.sleep(0.05)
        cursor = next_cursor
