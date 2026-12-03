"""
Tencent is pleased to support the open source community by making BK-LOG 蓝鲸日志平台 available.
Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
BK-LOG 蓝鲸日志平台 is licensed under the MIT License.
License for BK-LOG 蓝鲸日志平台:
--------------------------------------------------------------------
Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
documentation files (the "Software"), to deal in the Software without restriction, including without limitation
the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software,
and to permit persons to whom the Software is furnished to do so, subject to the following conditions:
The above copyright notice and this permission notice shall be included in all copies or substantial
portions of the Software.
THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT
LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN
NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY,
WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE
SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
We undertake not to change the open source license (MIT license) applicable to the current version of
the project delivered to anyone in the future.
"""

"""
context_processor for common(setting)

除setting外的其他context_processor内容，均采用组件的方式(string)
"""
import datetime  # noqa
from urllib.parse import urlparse, urlsplit, urlunsplit  # noqa

from blueapps.account.conf import ConfFixture  # noqa
from django.conf import settings  # noqa
from django.utils import translation  # noqa
from django.utils.translation import gettext_lazy as _  # noqa

from apps.iam.mode import get_effective_mode
from apps.utils.local import get_request_tenant_id
from iam_engine.core.config import AuthMode


def _normalize_doc_site_url(url):
    """把文档站点根地址规范为以单个斜杠结尾，空值保持为空。"""
    if not url:
        return ""
    parts = urlsplit(url)
    path = f"{parts.path.rstrip('/')}/"
    return urlunsplit((parts.scheme, parts.netloc, path, parts.query, parts.fragment))


def _get_guide_url(request, configured_url, doc_path):
    if request.headers.get("Is-External", "false") == "false" and configured_url:
        return configured_url
    doc_url = (settings.BK_DOC_URL or "").rstrip("/")
    return f"{doc_url}/{doc_path}" if doc_url else ""


def _resolve_iam_urls(mode):
    """按 IAM 模式返回权限中心地址与申请入口地址。"""
    if mode is AuthMode.V4:
        host = settings.BK_IAM_V4_SAAS_HOST.rstrip("/")
        return host, f"{host}/permission/apply"

    host = settings.BK_IAM_SAAS_HOST.rstrip("/")
    return host, f"{host}/apply-join-user-group"


def mysetting(request):
    iam_url, iam_apply_url = _resolve_iam_urls(get_effective_mode())
    bk_login_url_prefix = settings.PAAS_API_HOST if settings.DEPLOY_MODE == "kubernetes" else settings.BK_PAAS_HOST
    if settings.DEFAULT_HTTPS_HOST and settings.BK_COMPONENT_API_URL:
        bk_component_api_url_netloc = urlparse(settings.BK_COMPONENT_API_URL).netloc
        bk_login_url_prefix = (
            urlparse(bk_login_url_prefix)._replace(scheme="https", netloc=bk_component_api_url_netloc).geturl()
        )
    if settings.ESB_DISABLED and not settings.ENABLE_MULTI_TENANT_MODE:
        user_selector_url = f"{settings.SITE_URL}api/v1/list_users/"
    elif settings.USE_APIGW:
        user_selector_url = f"{settings.PAAS_API_HOST}/api/bk-user-web/prod"
    else:
        user_selector_url = f"{bk_login_url_prefix}/api/c/compapi/v2/usermanage/fs_list_users/"

    return {
        "gettext": _,
        "_": _,
        "LANGUAGES": settings.LANGUAGES,
        # 基础信息
        "RUN_MODE": settings.RUN_MODE,
        "ENVIRONMENT": settings.ENVIRONMENT,
        "APP_CODE": settings.APP_CODE,
        "SITE_URL": settings.SITE_URL,
        "AJAX_URL_PREFIX": settings.SITE_URL + "api/v1/",
        "RUN_VER_DISPLAY": settings.RUN_VER_DISPLAY,
        # 远程静态资源url
        "REMOTE_STATIC_URL": settings.REMOTE_STATIC_URL,
        # 静态资源
        "STATIC_URL": settings.STATIC_URL,
        "STATIC_VERSION": settings.STATIC_VERSION,
        "BK_STATIC_URL": settings.STATIC_URL + "dist",
        # 前端运行版本（V2 / V3），供 index.html 选择静态资源目录
        "RUN_WEB_VERSION": (
            "V2"
            if str(getattr(settings, "RUN_WEB_VERSION", "V3") or "V3").strip().upper() == "V2"
            else "V3"
        ),
        # 登录跳转链接
        "LOGIN_URL": ConfFixture.LOGIN_URL,
        "LOGIN_SERVICE_URL": ConfFixture.LOGIN_URL,
        # 'LOGOUT_URL': settings.LOGOUT_URL,
        "BK_PAAS_API_HOST": settings.PAAS_API_HOST,
        "BK_PAAS_HOST": f"{settings.BK_PAAS_HOST}/app/list/",
        "BK_PLAT_HOST": settings.BK_PAAS_HOST
        if not bool(request.headers.get("Is-External", "false"))
        else settings.EXTERNAL_PAAS_HOST,
        "BK_CC_HOST": settings.BK_CC_HOST,
        # 数据平台跳转URL
        "BKDATA_URL": settings.BKDATA_URL,
        "BKBASE_V4_URL": settings.BKBASE_V4_URL,
        # 监控URL
        "MONITOR_URL": settings.MONITOR_URL,
        # 日志采集接入指引
        "COLLECTOR_GUIDE_URL": settings.COLLECTOR_GUIDE_URL,
        # 当前页面，主要为了login_required做跳转用
        "APP_PATH": request.get_full_path(),
        "NOW": datetime.datetime.now(),
        "RUN_VER": settings.RUN_VER,
        "TITLE": settings.HEADER_CONFIG["en"] if translation.get_language() == "en" else settings.HEADER_CONFIG["zh"],
        "TITLE_MENU": settings.TITLE_MENU_CONFIG["en"]
        if translation.get_language() == "en"
        else settings.TITLE_MENU_CONFIG["zh"],
        "BK_DOC_URL": _normalize_doc_site_url(settings.BK_DOC_URL),
        "BK_LOG_ACCESS_GUIDE_URL": _get_guide_url(
            request,
            settings.BK_LOG_ACCESS_GUIDE_URL,
            "markdown/ZH/LogSearch/4.7/UserGuide/QuickStart/guideline_log.md",
        ),
        "BK_LOG_PERMISSION_GUIDE_URL": _get_guide_url(
            request,
            settings.BK_LOG_PERMISSION_GUIDE_URL,
            "markdown/ZH/LogSearch/4.7/UserGuide/QuickStart/perm.md",
        ),
        "BK_DOC_QUERY_URL": settings.BK_DOC_QUERY_URL,
        "BK_FAQ_URL": settings.BK_FAQ_URL
        if request.headers.get("Is-External", "false") == "false"
        else "https://bk.tencent.com/s-mart/community/question",
        "BK_HOT_WARM_CONFIG_URL": settings.BK_HOT_WARM_CONFIG_URL,
        "BIZ_ACCESS_URL": settings.BIZ_ACCESS_URL,
        "DEMO_BIZ_ID": str(settings.DEMO_BIZ_ID),
        "ES_STORAGE_CAPACITY": str(settings.ES_STORAGE_CAPACITY),
        "TAM_AEGIS_KEY": settings.TAM_AEGIS_KEY,
        "ESB_DISABLED": settings.ESB_DISABLED,
        "BK_USER_WEB_API_URL": settings.BK_USER_WEB_API_URL_FRONTEND,
        "BK_USER_WEB_TENANT_ID": get_request_tenant_id() if settings.ESB_DISABLED else "",
        "BK_LOGIN_URL": user_selector_url,
        "MENU_LOGO_URL": f"{settings.STATIC_URL}{settings.MENU_LOGO_URL}",
        "BK_DOC_DATA_URL": settings.BK_DOC_DATA_URL,
        "BK_ARCHIVE_DOC_URL": settings.BK_ARCHIVE_DOC_URL,
        "BK_ASSESSMEN_HOST_COUNT": str(settings.BK_ASSESSMEN_HOST_COUNT),
        "BK_ETL_DOC_URL": settings.BK_ETL_DOC_URL,
        "ENABLE_CHECK_COLLECTOR": "true" if request.user.is_superuser else "false",
        "IS_EXTERNAL": request.headers.get("Is-External", "false"),
        "BCS_WEB_CONSOLE_DOMAIN": settings.BCS_WEB_CONSOLE_DOMAIN,
        "BK_SHARED_RES_URL": settings.BK_SHARED_RES_URL,
        "VERSION": settings.VERSION,
        "BK_USER_URL": settings.BK_USER_HOST,
        "BK_IAM_URL": iam_url,
        "BK_IAM_APPLY_URL": iam_apply_url,
        "SHOW_PERSONAL_SETTINGS": "true" if settings.SHOW_PERSONAL_SETTINGS else "false",
        "TGPA_SDK_DOC_URL": settings.TGPA_SDK_DOC_URL,
        # RUM 配置
        "BKLOG_RUM_SDK": settings.BKLOG_RUM_SDK,
        "BKLOG_RUM_ENDPOINT": settings.BKLOG_RUM_ENDPOINT,
        "BKLOG_RUM_TOKEN": settings.BKLOG_RUM_TOKEN,
        "BKLOG_RUM_ENABLED": str(settings.BKLOG_RUM_ENABLED).lower(),
    }
