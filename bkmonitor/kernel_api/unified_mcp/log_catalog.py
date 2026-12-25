"""原生 MCP 固定索引集查询的短期归属快照。只复用元数据，每次执行仍需鉴权。"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Callable

from django.conf import settings
from django.core.cache import caches

logger = logging.getLogger(__name__)

_LOCK_SECONDS = 10
_WAIT_SECONDS = 2
_CACHE_ALIAS = "mcp_log_catalog"


def _is_local_index(item, bk_biz_id: int, space_uid: str) -> bool:
    return (
        isinstance(item, dict)
        and item.get("is_group") is False
        and item.get("is_platform_index") is False
        and not item.get("platform_index_owner_space_uid")
        and item.get("space_uid") == space_uid
        and str(item.get("bk_biz_id")) == str(bk_biz_id)
    )


def _snapshot(catalog: list, bk_biz_id: int, space_uid: str) -> dict:
    """仅保留唯一、本空间的普通索引集。不能用后一个同 ID 条目覆盖重复项。"""
    seen = set()
    result = {}
    for item in catalog:
        if not isinstance(item, dict):
            continue
        index_id = str(item.get("index_set_id"))
        if index_id in seen:
            result.pop(index_id, None)
            continue
        seen.add(index_id)
        if not index_id.isdecimal() or not _is_local_index(item, bk_biz_id, space_uid):
            continue
        name = item.get("index_set_name")
        result[index_id] = {
            "index_set_id": index_id,
            "index_set_name": name if isinstance(name, str) and name else index_id,
            "bk_biz_id": bk_biz_id,
            "space_uid": space_uid,
            "is_group": False,
            "is_platform_index": False,
        }
    return result


def _read_or_lock(cache, key):
    """冷启动只让一个进程取目录，等待方读到结果就返回，不串行争用锁。"""
    snapshot = cache.get(key)
    if snapshot is not None:
        return snapshot, None
    lock = cache.lock(f"{key}:lock", timeout=_LOCK_SECONDS)
    if lock.acquire(blocking=False):
        return None, lock
    deadline = time.monotonic() + _WAIT_SECONDS
    while time.monotonic() < deadline:
        time.sleep(0.05)
        snapshot = cache.get(key)
        if snapshot is not None:
            break
        if not lock.locked():
            # 上游失败或目录没有可缓存项时，不必等满整个窗口。
            return cache.get(key), None
    return snapshot, None


def _cache_params(user, bk_biz_id: int) -> tuple[str, int, str] | None:
    from bkm_space.utils import bk_biz_id_to_space_uid

    tenant_id = getattr(user, "tenant_id", None)
    username = getattr(user, "username", None)
    if not tenant_id or not username or _CACHE_ALIAS not in settings.CACHES:
        return None
    ttl = getattr(settings, "MCP_LOG_INDEX_CATALOG_TTL", 0)
    if type(ttl) is not int or not 0 < ttl <= 30:
        return None
    space_uid = bk_biz_id_to_space_uid(bk_biz_id)
    if not space_uid:
        return None
    identity = json.dumps([tenant_id, username, bk_biz_id, space_uid, ttl])
    key = "bkmonitor:mcp:log-index:v1:" + hashlib.sha256(identity.encode()).hexdigest()
    return key, ttl, space_uid


def read_log_index_catalog(user, bk_biz_id: int, index_set_id: int, load: Callable) -> tuple[list, bool]:
    """返回目录和跨请求命中标记。缓存不可用时按原身份实时查询一次。"""
    try:
        params = _cache_params(user, bk_biz_id)
    except Exception as exc:
        # 动态配置和空间解析也可能依赖外部存储，不能因此阻断实时目录查询。
        logger.warning("MCP log catalog cache setup failed: %s", type(exc).__name__)
        params = None
    if params is None:
        return load(user, bk_biz_id), False

    key, ttl, space_uid = params
    index_id = str(index_set_id)
    lock = None
    try:
        try:
            cache = caches[_CACHE_ALIAS]
            snapshot, lock = _read_or_lock(cache, key)
            if lock is not None:
                # 第一次未命中到拿到锁之间，前一个进程可能已经填好缓存。
                snapshot = cache.get(key)
            item = snapshot.get(index_id) if snapshot is not None else None
            if _is_local_index(item, bk_biz_id, space_uid) and item.get("index_set_id") == index_id:
                return [item], True
        except Exception as exc:
            logger.warning("MCP log catalog cache read failed: %s", type(exc).__name__)
            return load(user, bk_biz_id), False

        # 回源错误必须原样向上传递，不能当作缓存错误重试或使用过期数据。
        started = time.monotonic()
        catalog = load(user, bk_biz_id)
        if lock is not None and snapshot is None:
            try:
                entries = _snapshot(catalog, bk_biz_id, space_uid)
                elapsed = time.monotonic() - started
                if entries and elapsed < min(ttl, _LOCK_SECONDS):
                    # django-redis 按毫秒写入剩余 TTL，整秒取整会延长快照寿命或使 1 秒配置失效。
                    cache.add(key, entries, timeout=ttl - elapsed)
            except Exception as exc:
                logger.warning("MCP log catalog cache write failed: %s", type(exc).__name__)
        return catalog, False
    finally:
        if lock is not None:
            try:
                lock.release()
            except Exception as exc:
                logger.warning("MCP log catalog lock release failed: %s", type(exc).__name__)
