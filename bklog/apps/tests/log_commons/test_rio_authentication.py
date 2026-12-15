import hashlib
import json
import logging
import os
import secrets
import subprocess
import sys
import time
from functools import lru_cache
from pathlib import Path
from unittest.mock import patch

from blueapps.account.middlewares import LoginRequiredMiddleware
from blueapps.middleware.request_provider import RequestProvider
from django.contrib.auth import BACKEND_SESSION_KEY
from django.http import HttpResponse
from django.test import Client, TestCase, override_settings
from django.urls import include, path

from config.log import redact_rio_credentials


RIO_MIDDLEWARE = "blueapps.account.components.rio.middlewares.RioLoginRequiredMiddleware"
RIO_BACKEND = "blueapps.account.components.rio.backends.RioBackend"
TOKEN_MIDDLEWARE = "apps.middleware.api_token_middleware.ApiTokenAuthenticationMiddleware"


@lru_cache
def login_settings(api, enabled):
    # 中间件和认证后端在启动时按环境组装，单独修改 Django settings 无法验证注册逻辑。
    env = dict(os.environ, DJANGO_SETTINGS_MODULE="settings")
    env.pop("BKAPP_IS_BKLOG_API", None)
    env.pop("BKAPP_RIO_TOKEN", None)
    if api:
        env["BKAPP_IS_BKLOG_API"] = "1"
    if enabled:
        env["BKAPP_RIO_TOKEN"] = secrets.token_hex()
    script = """
import json
from django.conf import settings
print(json.dumps([settings.SESSION_ENGINE, bool(settings.RIO_TOKEN), settings.MIDDLEWARE, settings.AUTHENTICATION_BACKENDS]))
"""
    output = subprocess.check_output(
        [sys.executable, "-c", script], cwd=Path(__file__).resolve().parents[3], env=env, text=True
    )
    return json.loads(output.splitlines()[-1])


urlpatterns = [
    path("", lambda request: HttpResponse(request.user.username)),
    path("account/", include("blueapps.account.urls")),
]


@override_settings(ROOT_URLCONF=__name__, ALLOWED_HOSTS=["testserver"])
class TestRioAuthentication(TestCase):
    def test_only_register_rio_when_configured(self):
        for api in (False, True):
            with self.subTest(api=api):
                _, configured, middleware, backends = login_settings(api, False)
                _, active, enabled_middleware, enabled_backends = login_settings(api, True)
                self.assertFalse(configured)
                self.assertTrue(active)
                self.assertNotIn(RIO_MIDDLEWARE, middleware)
                self.assertNotIn(RIO_BACKEND, backends)
                middleware = middleware.copy()
                middleware.insert(middleware.index(TOKEN_MIDDLEWARE), RIO_MIDDLEWARE)
                self.assertEqual(enabled_middleware, middleware)
                self.assertEqual(enabled_backends.count(RIO_BACKEND), 1)
                self.assertEqual([b for b in enabled_backends if b != RIO_BACKEND], backends)

    def test_native_login_and_session_reuse(self):
        for api in (False, True):
            engine, _, middleware, backends = login_settings(api, True)
            start = middleware.index("blueapps.middleware.request_provider.RequestProvider")
            end = middleware.index(TOKEN_MIDDLEWARE) + 1
            token = secrets.token_hex()
            with (
                self.subTest(api=api),
                patch.object(RequestProvider, "_instance", None),
                self.settings(
                    RIO_TOKEN=token,
                    AUTHENTICATION_BACKENDS=backends,
                    MIDDLEWARE=middleware[start:end],
                    SESSION_ENGINE=engine,
                    CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}},
                ),
            ):
                timestamp = str(int(time.time()))
                payload = f"{timestamp}{token}seq,1,example,ext{timestamp}"
                headers = {
                    "HTTP_USER_AGENT": "MicroMessenger",
                    "HTTP_TIMESTAMP": timestamp,
                    "HTTP_X_RIO_SEQ": "seq",
                    "HTTP_STAFFID": "1",
                    "HTTP_STAFFNAME": "example",
                    "HTTP_X_EXT_DATA": "ext",
                }
                if api:
                    headers["HTTP_X_SOURCE_APP_CODE"] = "example-app"
                client = Client()
                with (
                    patch.object(logging.getLogger("component"), "filters", [redact_rio_credentials]),
                    self.assertLogs("component", level="DEBUG") as captured,
                ):
                    self.assertEqual(client.get("/", **headers).status_code, 401)
                    self.assertEqual(client.get("/", HTTP_SIGNATURE="invalid", **headers).status_code, 401)
                messages = [record.getMessage() for record in captured.records]
                self.assertIn("[RIO] login signature error", messages)
                self.assertNotIn("invalid", str(messages))
                self.assertNotIn("HTTP_STAFFNAME", str(messages))
                headers["HTTP_SIGNATURE"] = hashlib.sha256(payload.encode()).hexdigest().upper()
                self.assertContains(client.get("/", **headers), "example")
                self.assertEqual(client.session[BACKEND_SESSION_KEY], RIO_BACKEND)
                with patch(f"{RIO_BACKEND}.authenticate") as verify:
                    self.assertContains(client.get("/", **headers), "example")
                    verify.assert_not_called()
                with patch.object(LoginRequiredMiddleware, "authenticate", return_value=None) as original:
                    response = client.get("/", HTTP_USER_AGENT="Chrome", HTTP_X_REQUESTED_WITH="XMLHttpRequest")
                    self.assertEqual(response.status_code, 401)
                    original.assert_called_once()
