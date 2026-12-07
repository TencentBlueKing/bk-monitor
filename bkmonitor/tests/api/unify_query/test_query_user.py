from types import SimpleNamespace

import pytest

from api.unify_query.query_user import get_query_username
from bkmonitor.utils import user
from constants.common import DEFAULT_TENANT_ID
from core.drf_resource import api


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


def test_backend_promql_uses_only_the_resource_tenant(settings, lookup, mocker):
    settings.ENABLE_MULTI_TENANT_MODE = True
    settings.UNIFY_QUERY_ROUTING_RULES = []
    settings.UNIFY_QUERY_URL = "https://query.example.test/"
    lookup.side_effect = lambda **kw: [{"bk_username": "uid-" + kw["bk_tenant_id"]}]
    mocker.patch("api.unify_query.default.get_request", return_value=None)
    mocker.patch("api.unify_query.default.SpaceApi.get_space_detail", return_value=SimpleNamespace(is_global=False))
    tenant = mocker.patch("api.unify_query.default.space_uid_to_bk_tenant_id")
    transport = mocker.patch("api.unify_query.default.requests.request")
    transport.return_value.status_code = 200
    transport.return_value.json.return_value = {"series": []}
    params = {"promql": "up", "start": "100", "end": "200", "step": "100s"}

    for biz_id, tenant_id in [(1, "tenant-a"), (2, "tenant-b")]:
        tenant.return_value = tenant_id
        api.unify_query.backend_query_data_by_promql(bk_biz_ids=[biz_id], **params)
        sent = transport.call_args.kwargs
        assert sent["url"] == "https://query.example.test/query/ts/promql"
        assert sent["headers"] == {
            "Bk-Query-Source": "backend",
            "X-Bk-Scope-Space-Uid": f"bkcc__{biz_id}",
            "X-Bk-Tenant-Id": tenant_id,
            "X-Bk-Query-Username": f"uid-{tenant_id}",
        }
        api.unify_query.query_data_by_promql(bk_biz_ids=[biz_id], use_backend_username=True, **params)
        ordinary = transport.call_args.kwargs
        assert ordinary["json"] == sent["json"]
        assert "X-Bk-Query-Username" not in ordinary["headers"]

    tenant.side_effect = ValueError("unknown space")
    mocker.patch("api.unify_query.default.get_request_tenant_id", return_value="context-only")
    api.unify_query.backend_query_data_by_promql(bk_biz_ids=[3], **params)
    headers = transport.call_args.kwargs["headers"]
    assert headers["X-Bk-Tenant-Id"] == "context-only"
    assert "X-Bk-Query-Username" not in headers
    assert lookup.call_count == 2
