"""策略取数使用的可选 BKBase 执行账号。"""

import hmac
import logging
import time

import requests
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

logger = logging.getLogger(__name__)
QUERY_USERNAME_HEADER = "X-Bk-Query-Username"
QUERY_SIGNATURE_HEADER = "X-Bk-Query-Signature"
SIGNATURE_DOMAIN = "bk-monitor/uq-query-user/v1"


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


def add_query_user_headers(headers: dict[str, str], method: str, url: str) -> bool:
    """用后台应用身份签发此请求的租户、账号和空间。账号与签名一起发送。"""
    app_code = getattr(settings, "APP_CODE", "")
    try:
        secret = settings.SECRET_KEY
    except ImproperlyConfigured:
        # Django 在 SECRET_KEY 为空时抛出异常，旧配置继续发送原请求。
        return False
    if not app_code or not secret:
        return False

    tenant = headers["X-Bk-Tenant-Id"]
    username = get_query_username(tenant)
    if not username:
        return False

    timestamp = str(int(time.time()))
    signing_key = hmac.digest(secret.encode(), f"{SIGNATURE_DOMAIN}:{app_code}".encode(), "sha256")
    # 与实际发送的请求采用同一套 URL 编码；只准备 URL，不重复准备查询正文。
    prepared_url = requests.PreparedRequest()
    prepared_url.prepare_url(url, None)
    fields = (
        SIGNATURE_DOMAIN,
        app_code,
        timestamp,
        method.upper(),
        prepared_url.path_url.partition("?")[0],
        tenant,
        username,
        headers["Bk-Query-Source"],
        headers.get("X-Bk-Scope-Space-Uid", ""),
        headers.get("X-Bk-Scope-Skip-Space", ""),
    )
    signature = hmac.digest(signing_key, "\n".join(fields).encode(), "sha256").hex()
    headers[QUERY_USERNAME_HEADER] = username
    headers[QUERY_SIGNATURE_HEADER] = f"{app_code}:{timestamp}:{signature}"
    return True


def strip_query_user_on_redirect(response, **kwargs):
    if response.is_redirect:
        # requests 会复制上一跳的 PreparedRequest；仅原始 UQ 请求有权携带此次委托。
        response.request.headers.pop(QUERY_USERNAME_HEADER, None)
        response.request.headers.pop(QUERY_SIGNATURE_HEADER, None)
