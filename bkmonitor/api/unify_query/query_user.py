"""后台取数使用的可选 BKBase 执行账号。"""

import logging
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from contextlib import contextmanager
from contextvars import ContextVar
from functools import cache
from threading import Lock

logger = logging.getLogger(__name__)
QUERY_USERNAME_HEADER = "X-Bk-Query-Username"

_lookup_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="uq-username")
_lookup_slot = Lock()
_LOOKUP_WAIT_SECONDS = 0.1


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


def _optional_username(bk_tenant_id: str) -> str | None:
    from bkmonitor.utils.user import get_cached_backend_username

    try:
        username = get_cached_backend_username(bk_tenant_id)
        if username is not None:
            return _header_username(username)

        # 每个进程最多一个在途查号。目录服务不可用时，后续任务仍可使用已缓存的账号。
        if not _lookup_slot.acquire(blocking=False):
            return None
        try:
            future = _lookup_executor.submit(get_query_username, bk_tenant_id)
        except Exception:
            _lookup_slot.release()
            raise
        future.add_done_callback(lambda _: _lookup_slot.release())
        return future.result(timeout=_LOOKUP_WAIT_SECONDS)
    except TimeoutError:
        # 迟到的成功结果仍会填充原有后台账号缓存。
        return None
    except Exception:
        logger.exception("optional UQ username lookup failed for tenant %s", bk_tenant_id)
        return None


_backend_lookup = ContextVar("backend_query_username", default=_optional_username)


@contextmanager
def backend_query_batch():
    """同一轮按资源租户复用查号结果，包括失败。下一轮可立即重试。"""
    token = _backend_lookup.set(cache(_optional_username))
    try:
        yield
    finally:
        _backend_lookup.reset(token)


def get_backend_query_username(bk_tenant_id: str) -> str | None:
    return _backend_lookup.get()(bk_tenant_id)


def strip_query_user_on_redirect(response, **kwargs):
    if response.is_redirect:
        # requests 会复制上一跳的 PreparedRequest，只向原始 UQ 地址发送执行账号。
        response.request.headers.pop(QUERY_USERNAME_HEADER, None)
