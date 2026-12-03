import pytest

from api.unify_query.query_user import get_query_username
from bkmonitor.utils import user
from constants.common import DEFAULT_TENANT_ID


@pytest.fixture
def lookup(mocker):
    user.get_admin_username.cache_clear()
    user._single_tenant_admin_username.cache_clear()
    try:
        yield mocker.patch("core.drf_resource.api.bk_login.batch_lookup_virtual_user")
    finally:
        user.get_admin_username.cache_clear()
        user._single_tenant_admin_username.cache_clear()


def test_lookup_reuses_backend_cache_per_tenant(settings, lookup):
    settings.ENABLE_MULTI_TENANT_MODE = True
    settings.BK_ADMIN_USERNAME = None
    lookup.side_effect = lambda **kw: [{"bk_username": "uid-" + kw["bk_tenant_id"]}]
    for _ in range(2):
        assert get_query_username("tenant-a") == "uid-tenant-a"
        assert get_query_username("tenant-b") == "uid-tenant-b"
    assert [c.kwargs for c in lookup.call_args_list] == [
        {"bk_tenant_id": tenant, "lookup_field": "login_name", "lookups": "bk_admin"}
        for tenant in ("tenant-a", "tenant-b")
    ]


def test_single_tenant_backend_account(settings, lookup):
    settings.ENABLE_MULTI_TENANT_MODE = False
    settings.COMMON_USERNAME = "legacy"
    settings.BK_ADMIN_USERNAME = ""
    assert get_query_username(DEFAULT_TENANT_ID) == "legacy"
    lookup.assert_not_called()

    settings.BK_ADMIN_USERNAME = "configured"
    lookup.side_effect = [OSError("directory unavailable"), [{"bk_username": "resolved"}]]
    assert get_query_username(DEFAULT_TENANT_ID) is None
    assert get_query_username(DEFAULT_TENANT_ID) == "resolved"
    assert get_query_username(DEFAULT_TENANT_ID) == "resolved"
    assert [c.kwargs for c in lookup.call_args_list] == [
        {"bk_tenant_id": "default", "lookup_field": "login_name", "lookups": "configured"}
    ] * 2
