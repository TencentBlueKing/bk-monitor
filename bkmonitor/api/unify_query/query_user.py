"""后台取数使用的可选 BKBase 执行账号。"""

import logging
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from functools import cache
from threading import Lock

logger = logging.getLogger(__name__)
QUERY_USERNAME_HEADER = "X-Bk-Query-Username"

_lookup_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="uq-username")
_lookup_slot = Lock()


def get_query_username(bk_tenant_id: str) -> str | None:
    from bkmonitor.utils.user import get_backend_username

    try:
        username = get_backend_username(bk_tenant_id=bk_tenant_id)
    except Exception:
        logger.exception("resolve UQ execution username for tenant %s failed", bk_tenant_id)
        return None

    return _header_username(username)


def _header_username(username: str | None) -> str | None:
    # 无法用于 HTTP 请求头的账号必须省略，避免影响原查询。
    if (
        isinstance(username, str)
        and username
        and username.isascii()
        and username.isprintable()
        and username == username.strip()
    ):
        return username
    return None


def _warm_username(bk_tenant_id: str) -> None:
    # 查号挂起时不排队，也不占用查询线程。
    if not _lookup_slot.acquire(blocking=False):
        return
    try:
        future = _lookup_executor.submit(get_query_username, bk_tenant_id)
    except Exception:
        _lookup_slot.release()
        logger.exception("submit UQ username lookup failed for tenant %s", bk_tenant_id)
        return
    future.add_done_callback(lambda _: _lookup_slot.release())


_warm_once = ContextVar("warm_query_username", default=None)


@contextmanager
def backend_query_batch():
    """每轮每租户最多发起一次预热，后续查询可以立即使用已填入的账号。"""
    token = _warm_once.set(cache(_warm_username))
    try:
        yield
    finally:
        _warm_once.reset(token)


def get_backend_query_username(bk_tenant_id: str) -> str | None:
    from bkmonitor.utils.user import get_cached_backend_username

    try:
        username = get_cached_backend_username(bk_tenant_id)
        warm = _warm_once.get()
        if username is None and warm:
            warm(bk_tenant_id)
        return _header_username(username)
    except Exception:
        logger.exception("read UQ username failed for tenant %s", bk_tenant_id)
        return None


def strip_query_user_on_redirect(response, **kwargs):
    if response.is_redirect:
        # requests 会复制上一跳的 PreparedRequest，只向原始 UQ 地址发送执行账号。
        response.request.headers.pop(QUERY_USERNAME_HEADER, None)
