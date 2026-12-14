import hashlib
import secrets
import time
from types import SimpleNamespace
from unittest.mock import patch

from blueapps.account.components.rio.backends import RioBackend
from blueapps.account.middlewares import LoginRequiredMiddleware
from blueapps.middleware.request_provider import RequestProvider
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.test import RequestFactory, TestCase, override_settings

from apps.middleware.api_token_middleware import ApiTokenAuthenticationMiddleware


@override_settings(RIO_TOKEN=secrets.token_hex(), ALLOWED_HOSTS=["testserver"])
class TestRioAuthentication(TestCase):
    def setUp(self):
        self.middleware = ApiTokenAuthenticationMiddleware(lambda request: None)
        self.view = SimpleNamespace(login_exempt=False)

    def make_request(self, *, age=0, agent="MicroMessenger", **headers):
        timestamp = str(int(time.time()) - age)
        payload = f"{timestamp}{settings.RIO_TOKEN}seq,1,example,ext{timestamp}"
        meta = {
            "HTTP_USER_AGENT": agent,
            "HTTP_TIMESTAMP": timestamp,
            "HTTP_SIGNATURE": hashlib.sha256(payload.encode()).hexdigest().upper(),
            "HTTP_X_RIO_SEQ": "seq",
            "HTTP_STAFFID": "1",
            "HTTP_STAFFNAME": "example",
            "HTTP_X_EXT_DATA": "ext",
        }
        request = RequestFactory().get("/", **{**meta, **headers})
        request.user = AnonymousUser()
        request.session = {}
        # RequestProvider 是单例，每个子用例都独立走完请求和响应阶段。
        with patch.object(RequestProvider, "_instance", None):
            return RequestProvider(lambda req: req)(request)

    def process(self, request):
        return self.middleware.process_view(request, self.view, (), {})

    def test_signed_request_uses_verified_user_for_this_request_only(self):
        for api in (False, True):
            with self.subTest(api=api), self.settings(BKAPP_IS_BKLOG_API=api):
                request = self.make_request()
                if api:
                    request.META["HTTP_X_SOURCE_APP_CODE"] = "example-app"
                else:
                    request.user = SimpleNamespace(username="previous", is_authenticated=True)
                self.assertIsNone(self.process(request))
                self.assertEqual(request.user, get_user_model().objects.get(username="example"))
                self.assertTrue(request.user.is_authenticated)
                self.assertEqual(request.session, {})
                self.assertFalse(getattr(request, "skip_check", False))

    def test_inactive_user_cannot_log_in(self):
        get_user_model().objects.create(username="example", is_active=False)
        self.assertEqual(self.process(self.make_request()).status_code, 401)

    def test_reject_invalid_signature_even_with_session(self):
        for changes in ({"age": 181}, {"HTTP_STAFFID": ""}, {"HTTP_STAFFNAME": "changed"}):
            with self.subTest(changes=changes):
                request = self.make_request(**changes)
                request.user = SimpleNamespace(is_authenticated=True, username="previous")
                with patch("blueapps.account.components.rio.backends.get_user_model") as model:
                    self.assertEqual(self.process(request).status_code, 401)
                    model.assert_not_called()

    def test_signature_mismatch_does_not_log_signatures(self):
        request = self.make_request(HTTP_SIGNATURE="invalid")
        with self.assertLogs("component", level="ERROR") as captured:
            self.assertEqual(self.process(request).status_code, 401)
        self.assertEqual(captured.records[0].getMessage(), "[RIO] login signature error")

    @override_settings(RIO_TOKEN="")
    def test_disabled_rio_requires_regular_login_even_with_forwarded_headers(self):
        request = self.make_request(HTTP_X_SOURCE_APP_CODE="example-app", HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        with patch.object(LoginRequiredMiddleware, "authenticate", return_value=None) as authenticate:
            self.assertEqual(self.process(request).status_code, 401)
            authenticate.assert_called_once_with(request)

    def test_non_rio_keeps_original_login(self):
        for token, agent in (("", "MicroMessenger"), (settings.RIO_TOKEN, "Chrome")):
            with self.subTest(agent=agent), self.settings(RIO_TOKEN=token):
                request = self.make_request(agent=agent)
                self.assertFalse(request.is_rio())
                with patch.object(LoginRequiredMiddleware, "process_view") as original:
                    self.assertIs(self.process(request), original.return_value)

    def test_gateway_identity_and_exempt_views_do_not_use_rio(self):
        request = self.make_request()
        request.jwt = SimpleNamespace()
        with patch.object(RioBackend, "authenticate") as authenticate:
            with patch.object(LoginRequiredMiddleware, "process_view") as original:
                self.assertIs(self.process(request), original.return_value)
            del request.jwt
            self.view.login_exempt = True
            self.assertIsNone(self.process(request))
            authenticate.assert_not_called()
