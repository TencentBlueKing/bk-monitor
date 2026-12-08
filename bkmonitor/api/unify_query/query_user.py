"""后台取数使用的可选 BKBase 执行账号。"""

import logging
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Lock

from bkmonitor.utils.local import local

logger = logging.getLogger(__name__)
QUERY_USERNAME_HEADER = "X-Bk-Query-Username"

_lookup_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="uq-username")
_lookup_slot = Lock()
_OUTSIDE_BATCH = object()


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


def _warm_username(bk_tenant_id: str, attempted: set[str]) -> None:
    # 查号挂起时不排队，也不占用查询线程。
    if not _lookup_slot.acquire(blocking=False):
        return
    # 同一批次的并行查询共享记录。槽位忙时跳过的租户仍可在后续查询中补取。
    if bk_tenant_id in attempted:
        _lookup_slot.release()
        return
    attempted.add(bk_tenant_id)
    try:
        future = _lookup_executor.submit(get_query_username, bk_tenant_id)
    except Exception:
        _lookup_slot.release()
        logger.exception("submit UQ username lookup failed for tenant %s", bk_tenant_id)
        return
    future.add_done_callback(lambda _: _lookup_slot.release())


@contextmanager
def backend_query_batch(*, warm: bool = True):
    """仅在后台任务内启用执行账号。项目查询线程会继承 local，共享本轮已尝试的租户。"""
    previous = getattr(local, "uq_username_lookups", _OUTSIDE_BATCH)
    local.uq_username_lookups = set() if warm else None
    try:
        yield
    finally:
        if previous is _OUTSIDE_BATCH:
            del local.uq_username_lookups
        else:
            local.uq_username_lookups = previous


def in_backend_query_batch() -> bool:
    return hasattr(local, "uq_username_lookups")


def query_thread_func(func):
    """后台沿用任务上下文。页面只传 UQ 来源，避免 Cookie 和时区改变查询条件。"""
    from bkmonitor.utils.request import get_request
    from bkmonitor.utils.thread_backend import ThreadPool

    if in_backend_query_batch():
        return ThreadPool.get_func_with_local(func)
    user = getattr(get_request(peaceful=True), "user", None)
    username = _header_username(getattr(user, "username", None))
    if not username:
        return func

    def run(arg):
        local.uq_source_username = username
        try:
            return func(arg)
        finally:
            del local.uq_source_username

    return run


def get_backend_query_username(bk_tenant_id: str) -> str | None:
    attempted = getattr(local, "uq_username_lookups", _OUTSIDE_BATCH)
    if attempted is _OUTSIDE_BATCH:
        return None

    from bkmonitor.utils.user import get_cached_backend_username

    try:
        username = get_cached_backend_username(bk_tenant_id)
        if username is None and attempted is not None:
            _warm_username(bk_tenant_id, attempted)
        return _header_username(username)
    except Exception:
        logger.exception("read UQ username failed for tenant %s", bk_tenant_id)
        return None


def strip_query_user_on_redirect(response, **kwargs):
    if response.is_redirect:
        # requests 会复制上一跳的 PreparedRequest，只向原始 UQ 地址发送执行账号。
        response.request.headers.pop(QUERY_USERNAME_HEADER, None)
