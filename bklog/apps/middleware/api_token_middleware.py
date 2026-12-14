import logging

from blueapps.account import get_user_model
from blueapps.account.components.rio.backends import RioBackend
from blueapps.account.components.rio.forms import RioAuthenticationForm
from blueapps.account.conf import ConfFixture
from blueapps.account.handlers.response import ResponseHandler
from blueapps.account.middlewares import LoginRequiredMiddleware
from django.conf import settings
from django.contrib import auth
from django.contrib.auth.backends import ModelBackend
from django.http import HttpResponseForbidden

from apps.constants import ApiTokenAuthType
from apps.log_commons.models import ApiAuthToken


def _redact_rio_signature(record):
    # Blueapps 4.16rc9 的验签失败日志包含服务端计算值和请求签名。
    if isinstance(record.msg, str) and record.msg.startswith("[RIO] login signature error"):
        record.msg = "[RIO] login signature error"
        record.args = ()
    return True


class ApiTokenAuthBackend(ModelBackend):
    def authenticate(self, request, username=None, **kwargs):
        if not username:
            return None
        try:
            user_model = get_user_model()
            user, _ = user_model.objects.get_or_create(username=username, defaults={"nickname": username})
        except Exception:
            return None
        return user


class ApiTokenAuthenticationMiddleware(LoginRequiredMiddleware):
    def __init__(self, get_response):
        super().__init__(get_response)
        if settings.RIO_TOKEN:
            logging.getLogger("component").addFilter(_redact_rio_signature)

    def process_view(self, request, view, *args, **kwargs):
        # 支持两种方式：1. 同时传 space_uid 和 token；2. 只传 token
        if "HTTP_X_BKLOG_TOKEN" not in request.META:
            return self._process_user_login(request, view, *args, **kwargs)

        token = request.META["HTTP_X_BKLOG_TOKEN"]

        # 构建查询条件
        query_kwargs = {"token": token}
        if "HTTP_X_BKLOG_SPACE_UID" in request.META:
            query_kwargs["space_uid"] = request.META["HTTP_X_BKLOG_SPACE_UID"]

        # 统一查询逻辑
        try:
            record = ApiAuthToken.objects.get(**query_kwargs)
        except (ApiAuthToken.DoesNotExist, ApiAuthToken.MultipleObjectsReturned):
            return HttpResponseForbidden("not valid token")

        if record.is_expired():
            return HttpResponseForbidden("token has expired")

        auth_type = record.type.lower()
        # Older share records may have been stored under a service token type.
        if auth_type != ApiTokenAuthType.SEARCH.value.lower() and "expire_period" in record.params:
            return HttpResponseForbidden("not valid token")

        request.token = token
        if auth_type == ApiTokenAuthType.GRAFANA.value.lower():
            from apps.grafana.views import CustomESDatasourceViewSet

            if getattr(view, "cls", None) is not CustomESDatasourceViewSet or not record.space_uid:
                return HttpResponseForbidden("not valid token for this endpoint")
            request.grafana_token_space_uid = record.space_uid
            username = "system"
        elif auth_type == ApiTokenAuthType.CODECC.value.lower():
            from apps.log_search.views.search_views import SearchViewSet

            action = getattr(view, "actions", {}).get(request.method.lower())
            if getattr(view, "cls", None) is not SearchViewSet or action != "search_log_for_code":
                return HttpResponseForbidden("not valid token for this endpoint")
            request.codecc_token_space_uid = record.space_uid
            username = record.created_by
        else:
            return self._process_user_login(request, view, *args, **kwargs)

        user = auth.authenticate(request, username=username)
        if user is None:
            return HttpResponseForbidden("not valid token user")
        # A service token establishes identity for this request only.
        request.user = user

    def _process_user_login(self, request, view, *args, **kwargs):
        if not settings.RIO_TOKEN or not request.is_rio() or getattr(request, "jwt", None):
            return super().process_view(request, view, *args, **kwargs)
        if getattr(view, "login_exempt", False):
            return None

        # Blueapps 默认 RIO 中间件会复用已登录的会话。直连和代理请求均需逐次验签，
        # 仅为本次请求绑定身份，避免覆盖浏览器原有登录态。
        form = RioAuthenticationForm(request.META)
        if form.is_valid():
            data = form.cleaned_data
            user = RioBackend().authenticate(
                request=request,
                timestamp=data["HTTP_TIMESTAMP"],
                signature=data["HTTP_SIGNATURE"],
                staff_id=data["HTTP_STAFFID"],
                staff_name=data["HTTP_STAFFNAME"],
                x_ext_data=data["HTTP_X_EXT_DATA"],
                x_rio_seq=data["HTTP_X_RIO_SEQ"],
            )
            if user is not None and user.is_active:
                request.user = user
                return None
        return ResponseHandler(ConfFixture, settings).build_rio_401_response(request)
