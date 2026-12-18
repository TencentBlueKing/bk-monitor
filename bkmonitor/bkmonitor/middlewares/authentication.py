"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import re

from apigw_manager.apigw.authentication import ApiGatewayJWTMiddleware
from apigw_manager.apigw.providers import PublicKeyProvider
from blueapps.account import get_user_model
from blueapps.account.middlewares import LoginRequiredMiddleware
from django.conf import settings
from django.contrib import auth
from django.contrib.auth.backends import ModelBackend
from django.http import HttpResponseForbidden
from rest_framework.authentication import CSRFCheck, SessionAuthentication
from rest_framework.exceptions import PermissionDenied

from bkmonitor.models import logger
from bkmonitor.utils.user import get_admin_username, get_backend_username
from constants.common import DEFAULT_TENANT_ID
from core.drf_resource.exceptions import CsrfTokenMismatch


class NoCsrfSessionAuthentication(SessionAuthentication):
    def enforce_csrf(self, request):
        request.csrf_processing_done = True


def is_internal_dev_origin(request, **kwargs) -> bool:
    """CORS 信号和会话 CSRF 共用同一条规则，只允许指定来源变更端口。"""
    if settings.ROLE != "web" or settings.WEB_SECURITY_MODE != "internal_dev":
        return False

    origin = request.META.get("HTTP_ORIGIN", "")
    match = re.fullmatch(r"(https?://[a-z0-9.-]+)(?::([1-9][0-9]{0,4}))?", origin)
    if not match or (match[2] is not None and int(match[2]) > 65535):
        return False
    return any(match[1] == source.strip() for source in settings.INTERNAL_DEV_ORIGIN.split("|"))


class BrowserCsrfSessionAuthentication(SessionAuthentication):
    def enforce_csrf(self, request):
        if getattr(request, "api_token_authenticated", False):
            return
        check = CSRFCheck(lambda request: None)
        if is_internal_dev_origin(request):
            # 仅扩展本次 DRF 检查实例的信任来源。
            check.allowed_origins_exact.add(request.META["HTTP_ORIGIN"])
        check.process_request(request)
        reason = check.process_view(request, None, (), {})
        if reason:
            # Django 只返回拒绝原因，精确匹配请求头失配，排除来源、表单和格式错误。
            if reason == check._bad_token_message("incorrect", settings.CSRF_HEADER_NAME):
                raise CsrfTokenMismatch(f"CSRF Failed: {reason}")
            raise PermissionDenied(f"CSRF Failed: {reason}")


class ApiTokenAuthBackend(ModelBackend):
    def authenticate(self, request, username: str, tenant_id: str, **kwargs):
        if not username:
            return None
        try:
            user_model = get_user_model()
            user, _ = user_model.objects.get_or_create(username=username, defaults={"nickname": username})
            # 如果用户没有租户id，或者当前用户是指定租户的管理员，则更新租户id
            if not user.tenant_id or (
                tenant_id
                and user.tenant_id != tenant_id
                and (not settings.ENABLE_MULTI_TENANT_MODE or username == get_admin_username(tenant_id))
            ):
                user.tenant_id = tenant_id
                user.save()
        except Exception:
            logger.exception("ApiTokenAuthBackend authenticate error, username: %s, tenant_id: %s", username, tenant_id)
            return None
        return user


class ApiTokenAuthenticationMiddleware(LoginRequiredMiddleware):
    def api_token_auth(self, request, view, *args, **kwargs):
        from bkmonitor.models import ApiAuthToken

        token = request.META["HTTP_AUTHORIZATION"][7:]
        try:
            record = ApiAuthToken.objects.get(token=token)
        except ApiAuthToken.DoesNotExist:
            record = None

        if not record:
            return HttpResponseForbidden("not valid token")

        if record.is_expired():
            return HttpResponseForbidden("token has expired")

        if not record.is_allowed_view(view):
            return HttpResponseForbidden("api is not allowed")

        if not record.is_allowed_namespace(f"biz#{request.biz_id}"):
            return HttpResponseForbidden(
                f"namespace biz#{request.biz_id} is not allowed in [{','.join(record.namespaces)}]"
            )

        # 与 ApiAuthToken.is_allowed_view 保持一致，按精确类型判断
        token_type = record.type
        # grafana、as_code场景权限模式：使用当前租户的管理员用户
        if token_type in ["as_code", "grafana"]:
            username = get_backend_username(bk_tenant_id=record.bk_tenant_id)
            user = auth.authenticate(username=username, tenant_id=record.bk_tenant_id)
            auth.login(request, user)
            request.skip_check = True
            # 普通业务也能申请自己的 As Code 令牌，不能仅凭上传的分组名赋予平台维护权限。
            request.can_manage_bcs_rules = token_type == "as_code" and (
                "biz#all" in record.namespaces or record.params.get("manage_bcs_rules") is True
            )
        elif token_type == "entity":
            # 实体关系权限模式：替换请求用户为令牌创建者
            username = record.create_user or get_backend_username(bk_tenant_id=record.bk_tenant_id)
            user = auth.authenticate(username=username, tenant_id=record.bk_tenant_id)
            auth.login(request, user)
            request.token = token
            request.skip_check = True
        elif token_type == "user":
            # 用户权限模式：替换请求用户为令牌创建者
            username = record.create_user
            user = auth.authenticate(username=username, tenant_id=record.bk_tenant_id)
            auth.login(request, user)
        else:
            # 观测场景、告警事件场景权限模式：保留原用户信息,判定action是否符合token鉴权场景
            request.token = token
            # 此类令牌没有替换当前用户，浏览器仍须为会话身份提供 CSRF 令牌。
            return
        request.api_token_authenticated = True
        return

    def process_view(self, request, view, *args, **kwargs):
        # 如果请求头中携带了token，则进行token鉴权
        if "HTTP_AUTHORIZATION" in request.META and request.META["HTTP_AUTHORIZATION"].startswith("Bearer "):
            result = self.api_token_auth(request, view, *args, **kwargs)
        else:
            result = super().process_view(request, view, *args, **kwargs)

        if request.user:
            # 验证存储的租户ID是否正确，如果不正确则更新存储的租户ID
            if settings.ENABLE_MULTI_TENANT_MODE and hasattr(request.user, "tenant_id"):
                db_user = get_user_model().objects.get(username=request.user.username)
                if db_user.tenant_id != request.user.tenant_id:
                    logger.error(
                        f"user({db_user.username}) tenant_id is {db_user.tenant_id} not match {request.user.tenant_id}"
                    )
                    db_user.tenant_id = request.user.tenant_id
                    db_user.save()

            # 在不开启租户的情况下，确保user.tenant_id为system，确保后续处理逻辑的统一性
            if not getattr(request.user, "tenant_id", None) or (
                not settings.ENABLE_MULTI_TENANT_MODE and request.user.tenant_id != DEFAULT_TENANT_ID
            ):
                request.user.tenant_id = DEFAULT_TENANT_ID

                if request.user.is_authenticated:
                    request.user.save()
        return result


class SettingsExternalPublicKeyProvider(PublicKeyProvider):
    def provide(self, api_name, jwt_issuer=None):
        """Return the public key specified by Settings"""
        public_key = getattr(settings, "EXTERNAL_APIGW_PUBLIC_KEY", None)
        if not public_key:
            logger.warning(
                "No `EXTERNAL_APIGW_PUBLIC_KEY` can be found in settings, you should either configure it "
                "with a valid value or remove `ApiGatewayJWTExternalMiddleware` middleware entirely"
            )
        return public_key


class ApiGatewayJWTExternalMiddleware(ApiGatewayJWTMiddleware):
    PUBLIC_KEY_PROVIDER_CLS = SettingsExternalPublicKeyProvider
