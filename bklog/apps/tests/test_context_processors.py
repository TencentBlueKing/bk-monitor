"""日志接入与权限申请指引的配置与内外网契约。"""

from types import SimpleNamespace
from unittest.mock import patch

from django.test import RequestFactory, SimpleTestCase, override_settings

from apps.utils.context_processors import mysetting
from config.env import load_settings


INTERNAL_GUIDE_URL = "https://iwiki.example.test/pages/viewpage.action?pageId=123"
INTERNAL_PERMISSION_GUIDE_URL = "https://iwiki.example.test/pages/viewpage.action?pageId=456"
COMMUNITY_DOC_URL = "https://docs.example.test/"
COMMUNITY_GUIDE_PATH = "markdown/ZH/LogSearch/4.7/UserGuide/QuickStart/guideline_log.md"
COMMUNITY_PERMISSION_GUIDE_PATH = "markdown/ZH/LogSearch/4.7/UserGuide/QuickStart/perm.md"
COLLECTOR_GUIDE_URL = "https://collector.example.test/guide"


@override_settings(
    DEFAULT_HTTPS_HOST="",
    DEPLOY_MODE="",
    PAAS_API_HOST="https://paas.example.test",
    BK_PAAS_HOST="https://paas.example.test",
    EXTERNAL_PAAS_HOST="https://external.example.test",
    USE_APIGW=False,
    SITE_URL="/",
    STATIC_URL="/static/",
    HEADER_CONFIG={"en": "Log", "zh": "日志"},
    TITLE_MENU_CONFIG={"en": "Log", "zh": "日志"},
    MENU_LOGO_URL="logo.svg",
    BK_DOC_URL=COMMUNITY_DOC_URL,
    BK_LOG_ACCESS_GUIDE_URL=INTERNAL_GUIDE_URL,
    BK_LOG_PERMISSION_GUIDE_URL=INTERNAL_PERMISSION_GUIDE_URL,
    COLLECTOR_GUIDE_URL=COLLECTOR_GUIDE_URL,
)
class LogAccessGuideContextTest(SimpleTestCase):
    def setUp(self):
        self.factory = RequestFactory()

    def _context(self, is_external=None):
        headers = {} if is_external is None else {"HTTP_IS_EXTERNAL": is_external}
        request = self.factory.get("/", **headers)
        request.user = SimpleNamespace(is_superuser=False)
        return mysetting(request)

    def _assert_guide_urls(self, context, access_url, permission_url):
        self.assertEqual(context["BK_LOG_ACCESS_GUIDE_URL"], access_url)
        self.assertEqual(context["BK_LOG_PERMISSION_GUIDE_URL"], permission_url)

    @override_settings(BKBASE_V4_URL="https://data.example.test")
    def test_bkbase_v4_url(self):
        self.assertEqual(self._context()["BKBASE_V4_URL"], "https://data.example.test")

    @patch(
        "config.default.BKBASE_V4_URL", "https://override.example.test:8443/v4/webserver/#/data-set?project_id=example"
    )
    @patch("config.env.load_env", return_value={"settings": {"BK_DOMAIN": ".example.test"}})
    def test_bkbase_v4_environment_override(self, _load_env):
        self.assertEqual(load_settings()["BKBASE_V4_URL"], "https://override.example.test:8443")

    @patch("config.default.BKBASE_V4_URL", "")
    @patch("config.default.BK_DOMAIN", "")
    @patch.dict("os.environ", {"BK_BKLOG_HOST": ""})
    def test_bkbase_v4_deployment_url(self):
        for config, expected in (
            ({"BKBASE_V4_URL": "https://custom.test/ui", "BK_DOMAIN": "example.test"}, "https://custom.test"),
            (
                {"BK_DOMAIN": ".example.test", "BK_BKLOG_HOST": "https://logs.custom.test/"},
                "https://bkbase.example.test",
            ),
            (
                {"BK_DOMAIN": "prod.example.test", "BK_BKLOG_HOST": "https://bklog.prod.example.test/"},
                "https://bkbase.prod.example.test",
            ),
            (
                {"BK_BKLOG_HOST": "http://bklog.dev.example.test:8080/"},
                "http://bkbase.dev.example.test:8080",
            ),
            ({"BK_PAAS_HOST": "https://paas.example.test/"}, "https://bkbase.example.test"),
        ):
            with self.subTest(config=config), patch("config.env.load_env", return_value={"settings": config}):
                self.assertEqual(load_settings()["BKBASE_V4_URL"], expected)

    def test_ordinary_requests_use_configured_guide_for_all_versions(self):
        for run_ver in ("tencent", "ee", "ce", "open"):
            for is_external in (None, "false"):
                with self.subTest(run_ver=run_ver, is_external=is_external), override_settings(RUN_VER=run_ver):
                    self._assert_guide_urls(
                        self._context(is_external), INTERNAL_GUIDE_URL, INTERNAL_PERMISSION_GUIDE_URL
                    )

    def test_external_requests_always_use_document_center_for_all_versions(self):
        for run_ver in ("tencent", "ee", "ce", "open"):
            for guide_url, permission_guide_url in (
                (INTERNAL_GUIDE_URL, INTERNAL_PERMISSION_GUIDE_URL),
                ("", ""),
            ):
                with (
                    self.subTest(run_ver=run_ver, guide_url=guide_url),
                    override_settings(
                        RUN_VER=run_ver,
                        BK_LOG_ACCESS_GUIDE_URL=guide_url,
                        BK_LOG_PERMISSION_GUIDE_URL=permission_guide_url,
                    ),
                ):
                    self._assert_guide_urls(
                        self._context("true"),
                        f"{COMMUNITY_DOC_URL}{COMMUNITY_GUIDE_PATH}",
                        f"{COMMUNITY_DOC_URL}{COMMUNITY_PERMISSION_GUIDE_PATH}",
                    )

    def test_unknown_external_header_uses_document_center(self):
        for is_external in ("True", "TRUE", "False", "", "invalid", " false "):
            with self.subTest(is_external=is_external):
                self._assert_guide_urls(
                    self._context(is_external),
                    f"{COMMUNITY_DOC_URL}{COMMUNITY_GUIDE_PATH}",
                    f"{COMMUNITY_DOC_URL}{COMMUNITY_PERMISSION_GUIDE_PATH}",
                )

    @override_settings(BK_LOG_ACCESS_GUIDE_URL="", BK_LOG_PERMISSION_GUIDE_URL="")
    def test_ordinary_requests_without_configuration_use_document_center_for_all_versions(self):
        for run_ver in ("tencent", "ee", "ce", "open"):
            for is_external in (None, "false"):
                with self.subTest(run_ver=run_ver, is_external=is_external), override_settings(RUN_VER=run_ver):
                    self._assert_guide_urls(
                        self._context(is_external),
                        f"{COMMUNITY_DOC_URL}{COMMUNITY_GUIDE_PATH}",
                        f"{COMMUNITY_DOC_URL}{COMMUNITY_PERMISSION_GUIDE_PATH}",
                    )

    def test_document_center_guide_handles_custom_and_missing_roots(self):
        roots = (
            (
                "https://custom.example.test/docs",
                f"https://custom.example.test/docs/{COMMUNITY_GUIDE_PATH}",
                f"https://custom.example.test/docs/{COMMUNITY_PERMISSION_GUIDE_PATH}",
            ),
            (
                "https://custom.example.test/docs/",
                f"https://custom.example.test/docs/{COMMUNITY_GUIDE_PATH}",
                f"https://custom.example.test/docs/{COMMUNITY_PERMISSION_GUIDE_PATH}",
            ),
            (
                "https://custom.example.test/docs///",
                f"https://custom.example.test/docs/{COMMUNITY_GUIDE_PATH}",
                f"https://custom.example.test/docs/{COMMUNITY_PERMISSION_GUIDE_PATH}",
            ),
            ("", "", ""),
            (None, "", ""),
        )
        for is_external, guide_url, permission_guide_url in (
            (None, "", ""),
            ("true", INTERNAL_GUIDE_URL, INTERNAL_PERMISSION_GUIDE_URL),
        ):
            for doc_url, expected_access, expected_permission in roots:
                with (
                    self.subTest(is_external=is_external, doc_url=doc_url),
                    override_settings(
                        BK_DOC_URL=doc_url,
                        BK_LOG_ACCESS_GUIDE_URL=guide_url,
                        BK_LOG_PERMISSION_GUIDE_URL=permission_guide_url,
                    ),
                ):
                    self._assert_guide_urls(self._context(is_external), expected_access, expected_permission)

    def test_configured_guide_does_not_require_document_center_root(self):
        for is_external in (None, "false"):
            for doc_url in ("", None):
                with self.subTest(is_external=is_external, doc_url=doc_url), override_settings(BK_DOC_URL=doc_url):
                    self._assert_guide_urls(
                        self._context(is_external), INTERNAL_GUIDE_URL, INTERNAL_PERMISSION_GUIDE_URL
                    )

    def test_access_and_permission_guides_use_independent_configuration(self):
        configurations = (
            (
                "",
                INTERNAL_PERMISSION_GUIDE_URL,
                f"{COMMUNITY_DOC_URL}{COMMUNITY_GUIDE_PATH}",
                INTERNAL_PERMISSION_GUIDE_URL,
            ),
            (
                INTERNAL_GUIDE_URL,
                "",
                INTERNAL_GUIDE_URL,
                f"{COMMUNITY_DOC_URL}{COMMUNITY_PERMISSION_GUIDE_PATH}",
            ),
        )
        for is_external in (None, "false"):
            for access_url, permission_url, expected_access, expected_permission in configurations:
                with (
                    self.subTest(is_external=is_external, access_url=access_url),
                    override_settings(BK_LOG_ACCESS_GUIDE_URL=access_url, BK_LOG_PERMISSION_GUIDE_URL=permission_url),
                ):
                    self._assert_guide_urls(self._context(is_external), expected_access, expected_permission)

    def test_document_center_root_is_normalized_with_trailing_slash(self):
        roots = (
            (
                "https://apps.example.test/bk--docs--center",
                "https://apps.example.test/bk--docs--center/",
            ),
            (
                "https://apps.example.test/bk--docs--center/",
                "https://apps.example.test/bk--docs--center/",
            ),
            (
                "https://apps.example.test/bk--docs--center///",
                "https://apps.example.test/bk--docs--center/",
            ),
            ("https://docs.example.test/docs?lang=zh", "https://docs.example.test/docs/?lang=zh"),
            ("", ""),
            (None, ""),
        )
        for doc_url, expected in roots:
            with self.subTest(doc_url=doc_url), override_settings(BK_DOC_URL=doc_url):
                self.assertEqual(self._context()["BK_DOC_URL"], expected)

    def test_existing_document_fields_are_unchanged(self):
        for run_ver in ("tencent", "ee"):
            for is_external in (None, "false", "true"):
                with self.subTest(run_ver=run_ver, is_external=is_external), override_settings(RUN_VER=run_ver):
                    context = self._context(is_external)
                    self.assertEqual(context["BK_DOC_URL"], COMMUNITY_DOC_URL)
                    self.assertEqual(context["COLLECTOR_GUIDE_URL"], COLLECTOR_GUIDE_URL)
                    self.assertEqual(context["IS_EXTERNAL"], "false" if is_external is None else is_external)

    def test_run_web_version_defaults_to_v2_and_accepts_v3(self):
        for raw, expected in (
            (None, "V2"),
            ("", "V2"),
            ("invalid", "V2"),
            ("v2", "V2"),
            ("V2", "V2"),
            ("v3", "V3"),
            ("V3", "V3"),
            (" v3 ", "V3"),
        ):
            with self.subTest(raw=raw), override_settings(RUN_WEB_VERSION=raw):
                self.assertEqual(self._context()["RUN_WEB_VERSION"], expected)


@override_settings(
    DEFAULT_HTTPS_HOST="",
    DEPLOY_MODE="",
    PAAS_API_HOST="https://paas.example.test",
    BK_PAAS_HOST="https://paas.example.test",
    EXTERNAL_PAAS_HOST="https://external.example.test",
    SITE_URL="/",
    STATIC_URL="/static/",
    HEADER_CONFIG={"en": "Log", "zh": "日志"},
    TITLE_MENU_CONFIG={"en": "Log", "zh": "日志"},
    MENU_LOGO_URL="logo.svg",
    BK_DOC_URL=COMMUNITY_DOC_URL,
    BK_LOG_ACCESS_GUIDE_URL=INTERNAL_GUIDE_URL,
    BK_LOG_PERMISSION_GUIDE_URL=INTERNAL_PERMISSION_GUIDE_URL,
    COLLECTOR_GUIDE_URL=COLLECTOR_GUIDE_URL,
    BK_COMPONENT_API_URL=None,
    BK_USER_WEB_API_URL_FRONTEND="https://user-web.example.test/api/bk-user-web/prod/",
)
class UserSelectorContextTest(SimpleTestCase):
    """页面注入的人员选择器地址与网关地址取值。"""

    def setUp(self):
        self.factory = RequestFactory()

    def _context(self, esb_disabled, multi_tenant, use_apigw):
        with override_settings(
            ESB_DISABLED=esb_disabled,
            ENABLE_MULTI_TENANT_MODE=multi_tenant,
            USE_APIGW=use_apigw,
        ):
            request = self.factory.get("/")
            request.user = SimpleNamespace(is_superuser=False)
            return mysetting(request)

    def test_esb_disabled_single_tenant_injects_legacy_selector_endpoint(self):
        context = self._context(True, False, True)
        self.assertEqual(context["BK_LOGIN_URL"], "/api/v1/list_users/")
        self.assertEqual(context["BK_USER_WEB_API_URL"], "https://user-web.example.test/api/bk-user-web/prod/")

    def test_multi_tenant_injects_gateway_root(self):
        context = self._context(True, True, True)
        self.assertEqual(context["BK_LOGIN_URL"], "https://paas.example.test/api/bk-user-web/prod")

    def test_esb_selector_endpoint_is_used_without_apigw(self):
        context = self._context(False, False, False)
        self.assertEqual(
            context["BK_LOGIN_URL"],
            "https://paas.example.test/api/c/compapi/v2/usermanage/fs_list_users/",
        )

    def test_apigw_branch_injects_gateway_root(self):
        context = self._context(False, False, True)
        self.assertEqual(context["BK_LOGIN_URL"], "https://paas.example.test/api/bk-user-web/prod")
