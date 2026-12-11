from blueapps.account import get_user_model
from blueapps.account.middlewares import LoginRequiredMiddleware
from django.contrib import auth
from django.contrib.auth.backends import ModelBackend
from django.http import HttpResponseForbidden

from apps.constants import ApiTokenAuthType
from apps.log_commons.models import ApiAuthToken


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
    def process_view(self, request, view, *args, **kwargs):
        # 支持两种方式：1. 同时传 space_uid 和 token；2. 只传 token
        if "HTTP_X_BKLOG_TOKEN" not in request.META:
            return super().process_view(request, view, *args, **kwargs)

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
            return super().process_view(request, view, *args, **kwargs)

        user = auth.authenticate(request, username=username)
        if user is None:
            return HttpResponseForbidden("not valid token user")
        # A service token establishes identity for this request only.
        request.user = user
