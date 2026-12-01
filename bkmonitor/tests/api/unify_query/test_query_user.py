import sys
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from django.test import override_settings

from api.unify_query import query_user
from constants.common import DEFAULT_TENANT_ID


@pytest.fixture
def accounts(monkeypatch):
    from django.core.cache.backends.locmem import LocMemCache

    store = LocMemCache("uq-execution-user-test", {})
    store.clear()
    query_user._read_username.cache_clear()
    monkeypatch.setattr(query_user, "cache", store)
    lookup = Mock()
    gateway = SimpleNamespace(bk_login=SimpleNamespace(batch_lookup_virtual_user=lookup))
    monkeypatch.setitem(sys.modules, "core.drf_resource", SimpleNamespace(api=gateway))
    monkeypatch.setitem(
        sys.modules,
        "alarm_backends.core.lock.service_lock",
        SimpleNamespace(renewing_share_lock=lambda name: nullcontext(lambda: None)),
    )
    yield lookup
    query_user._read_username.cache_clear()
    store.clear()


@override_settings(ENABLE_MULTI_TENANT_MODE=True, BK_ADMIN_USERNAME=None, BK_USER_API_BASE_URL="http://bk-user/")
def test_tenant_lookup_and_optional_header_after_refresh(accounts, monkeypatch):
    monkeypatch.setattr(query_user, "_strategy_tenants", lambda: ["tenant-a", "tenant-b"])
    accounts.side_effect = [[{"bk_username": "uid-a"}], [{"bk_username": "uid-b"}]]
    query_user.refresh_query_usernames()
    assert [c.kwargs for c in accounts.call_args_list] == [
        {"bk_tenant_id": tenant, "lookup_field": "login_name", "lookups": "bk_admin"}
        for tenant in ("tenant-a", "tenant-b")
    ]
    for _ in range(2):
        assert query_user.get_query_username("tenant-a") == "uid-a"
        assert query_user.get_query_username("tenant-b") == "uid-b"
        assert query_user.get_query_username("other-tenant") is None
    assert accounts.call_count == 2

    accounts.side_effect = [OSError("directory unavailable"), [{"bk_username": "new-b"}]]
    query_user.refresh_query_usernames()
    query_user._read_username.cache_clear()
    assert query_user.get_query_username("tenant-a") is None
    assert query_user.get_query_username("tenant-b") == "new-b"


@override_settings(
    ENABLE_MULTI_TENANT_MODE=False, BK_ADMIN_USERNAME="configured", BK_USER_API_BASE_URL="http://bk-user/"
)
def test_explicit_single_tenant_login(accounts):
    accounts.return_value = [{"bk_username": "uid-single"}]
    assert query_user.get_query_username(DEFAULT_TENANT_ID) is None
    query_user.refresh_query_usernames()
    query_user._read_username.cache_clear()
    assert query_user.get_query_username(DEFAULT_TENANT_ID) == "uid-single"
    accounts.assert_called_once_with(bk_tenant_id="default", lookup_field="login_name", lookups="configured")
    with override_settings(BK_ADMIN_USERNAME="different"):
        assert query_user.get_query_username(DEFAULT_TENANT_ID) is None


@pytest.mark.parametrize("multi_tenant,login,expected", [(False, None, "legacy"), (True, None, None), (True, "", None)])
@override_settings(BK_USER_API_BASE_URL="", BK_COMPONENT_API_URL="", COMMON_USERNAME="legacy")
def test_old_configuration_without_directory(accounts, multi_tenant, login, expected):
    with override_settings(ENABLE_MULTI_TENANT_MODE=multi_tenant, BK_ADMIN_USERNAME=login):
        query_user.refresh_query_usernames()
        assert query_user.get_query_username(DEFAULT_TENANT_ID) == expected
    accounts.assert_not_called()


@pytest.mark.parametrize("invalid", ["", " bad", "a\nb", "用户", 1])
@override_settings(ENABLE_MULTI_TENANT_MODE=True, BK_ADMIN_USERNAME="lookup")
def test_unusable_cached_value_omits_header(accounts, monkeypatch, invalid):
    monkeypatch.setattr(query_user.cache, "get", lambda key: invalid)
    assert query_user.get_query_username("tenant-a") is None
    accounts.assert_not_called()


@override_settings(ENABLE_MULTI_TENANT_MODE=True, BK_ADMIN_USERNAME="lookup")
def test_unavailable_cache_does_not_trigger_synchronous_lookup(accounts, monkeypatch):
    monkeypatch.setattr(query_user.cache, "get", Mock(side_effect=OSError("cache unavailable")))
    for _ in range(2):
        assert query_user.get_query_username("tenant-a") is None
    query_user.cache.get.assert_called_once()
    accounts.assert_not_called()
