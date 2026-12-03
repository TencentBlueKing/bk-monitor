"""策略取数使用的可选 BKBase 执行账号。"""

import logging

logger = logging.getLogger(__name__)
QUERY_USERNAME_HEADER = "X-Bk-Query-Username"


def get_query_username(bk_tenant_id: str) -> str | None:
    from bkmonitor.utils.user import get_backend_username

    try:
        username = get_backend_username(bk_tenant_id=bk_tenant_id)
    except Exception:
        logger.exception("resolve UQ execution username for tenant %s failed", bk_tenant_id)
        return None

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


def strip_query_user_on_redirect(response, **kwargs):
    if response.is_redirect:
        # requests 会复制上一跳的 PreparedRequest，只向原始 UQ 地址发送执行账号。
        response.request.headers.pop(QUERY_USERNAME_HEADER, None)
