"""最小宿主设置；所有平台资源和认证请求由测试显式替换。"""

import sys
from pathlib import Path
from types import SimpleNamespace

from django.conf import settings
from django.test import override_settings
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "bkmonitor"))
if not settings.configured:
    settings.configure(
        DEFAULT_CHARSET="utf-8",
        SECRET_KEY="synthetic-test-only",
        INSTALLED_APPS=[],
        BK_IAM_SYSTEM_ID="bk_monitorv3",
    )


@pytest.fixture(autouse=True)
def isolated_cache():
    from django.core.cache import cache

    with override_settings(
        CACHES={
            "default": {
                "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
                "LOCATION": "ai-agent-unit-tests",
            }
        }
    ):
        cache.clear()
        yield
        cache.clear()


@pytest.fixture
def authorized_web_history(monkeypatch):
    """隔离宿主的 Web 轮次鉴权，卡片引用和权限仍由真实的回放逻辑校验。"""

    def authorized(session_code, username, biz, session, records, protected, *, cards_only=None):
        assert session_code and username and biz
        return protected.copy()

    monkeypatch.setitem(sys.modules, "ai_whale.mcp.sessions", SimpleNamespace(authorized_web_turns=authorized))
