"""策略取数使用的可选 BKBase 执行账号。请求路径只读取已解析的用户名。"""

import logging

from cachetools.func import ttl_cache
from django.conf import settings
from django.core.cache import cache

from bkmonitor.utils.user import backend_admin_login, get_backend_username, lookup_backend_username
from constants.common import DEFAULT_TENANT_ID

logger = logging.getLogger(__name__)
QUERY_USERNAME_HEADER = "X-Bk-Query-Username"


def _cache_key(tenant_id: str, login: str) -> str:
    return f"unify_query:backend_username:{settings.ENABLE_MULTI_TENANT_MODE}:{tenant_id}:{login}"


@ttl_cache(maxsize=1000, ttl=60)
def _read_username(key: str) -> str | None:
    try:
        return cache.get(key)
    except Exception:
        logger.exception("read cached UQ execution username failed")
        return None


def get_query_username(bk_tenant_id: str) -> str | None:
    login = backend_admin_login()
    if login is None:
        username = get_backend_username(bk_tenant_id=bk_tenant_id)
    else:
        username = _read_username(_cache_key(bk_tenant_id, login))
    # 无效的可选账号不能令 requests 在发送原查询前抛出 InvalidHeader。
    if (
        isinstance(username, str)
        and username
        and username.isascii()
        and username.isprintable()
        and username == username.strip()
    ):
        return username
    return None


def _strategy_tenants() -> set[str]:
    from alarm_backends.core.cache.strategy import StrategyCacheManager
    from bkm_space.api import SpaceApi

    businesses = set(StrategyCacheManager.get_all_bk_biz_ids())
    return {
        space["bk_tenant_id"]
        for space in SpaceApi.list_spaces_dict()
        if space.get("bk_biz_id") in businesses and space.get("bk_tenant_id")
    }


def refresh_query_usernames():
    """独立于取数和策略刷新，避免 BKUser 不可用时阻塞告警。"""
    login = backend_admin_login()
    if not login or not login.strip() or not (settings.BK_USER_API_BASE_URL or settings.BK_COMPONENT_API_URL):
        return
    from alarm_backends.core.lock.service_lock import renewing_share_lock

    with renewing_share_lock("refresh_uq_query_usernames") as check_lease:
        if check_lease is None:
            return
        tenant_ids = _strategy_tenants() if settings.ENABLE_MULTI_TENANT_MODE else [DEFAULT_TENANT_ID]
        for tenant_id in tenant_ids:
            check_lease()
            key = _cache_key(tenant_id, login)
            try:
                username = lookup_backend_username(tenant_id, login)
            except Exception:
                logger.exception("resolve UQ execution username for tenant %s failed", tenant_id)
                username = None
            check_lease()
            if username:
                cache.set(key, username, timeout=20 * 60)
            else:
                cache.delete(key)
