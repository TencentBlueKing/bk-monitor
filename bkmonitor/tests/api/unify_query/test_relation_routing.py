import importlib.util
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import pytest
import requests
from django.conf import settings

if not settings.configured:
    settings.configure(
        APP_CODE="bk_monitorv3",
        ENABLE_MULTI_TENANT_MODE=True,
        RELATION_V1BETA3_BIZ_ID_WHITE_LIST=[],
        REST_FRAMEWORK={},
        SECRET_KEY="example-secret",
        UNIFY_QUERY_ROUTING_RULES=[],
        UNIFY_QUERY_URL="http://unify-query/",
    )

from django.test import override_settings  # noqa: E402

from api.unify_query import query_user  # noqa: E402
from api.unify_query.relation_routing import (  # noqa: E402
    RELATION_MULTI_RESOURCE_PATH,
    RELATION_MULTI_RESOURCE_RANGE_PATH,
    RELATION_MULTI_RESOURCE_RANGE_V1BETA3_PATH,
    RELATION_MULTI_RESOURCE_V1BETA3_PATH,
    resolve_relation_query_path,
)
from bkmonitor.utils import graph_relation  # noqa: E402


def load_default_module(monkeypatch):
    resource_module = ModuleType("core.drf_resource")
    resource_module.Resource = type("Resource", (), {})
    error_module = ModuleType("core.errors.api")
    error_module.BKAPIError = type("BKAPIError", (Exception,), {})
    monkeypatch.setitem(sys.modules, "core.drf_resource", resource_module)
    monkeypatch.setitem(sys.modules, "core.errors.api", error_module)
    request_module = ModuleType("bkmonitor.utils.request")
    request_module.get_request = lambda **kwargs: None
    request_module.get_request_tenant_id = lambda **kwargs: "tenant-a"
    serializer_module = ModuleType("bkmonitor.utils.serializers")
    from rest_framework import serializers

    class TenantIdField(serializers.CharField):
        def __init__(self, **kwargs):
            kwargs.pop("prefer_request_tenant", None)
            super().__init__(**kwargs)

    serializer_module.TenantIdField = TenantIdField
    monkeypatch.setitem(sys.modules, "bkmonitor.utils.request", request_module)
    monkeypatch.setitem(sys.modules, "bkmonitor.utils.serializers", serializer_module)
    source_path = Path(__file__).parents[3] / "api" / "unify_query" / "default.py"
    spec = importlib.util.spec_from_file_location("_relation_default_under_test", source_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    "legacy_path, v1beta3_path",
    [
        (RELATION_MULTI_RESOURCE_PATH, RELATION_MULTI_RESOURCE_V1BETA3_PATH),
        (RELATION_MULTI_RESOURCE_RANGE_PATH, RELATION_MULTI_RESOURCE_RANGE_V1BETA3_PATH),
    ],
)
@pytest.mark.parametrize("biz_id, enabled", [(2, True), ("2", True), (-17, True), (3, False), (None, False)])
@override_settings(RELATION_V1BETA3_BIZ_ID_WHITE_LIST=[2, -17])
def test_query_whitelist_selects_url(legacy_path, v1beta3_path, biz_id, enabled):
    assert resolve_relation_query_path(legacy_path, v1beta3_path, biz_id) == (v1beta3_path if enabled else legacy_path)


@override_settings(RELATION_V1BETA3_BIZ_ID_WHITE_LIST=[2])
def test_removing_business_restores_legacy_url():
    assert resolve_relation_query_path(RELATION_MULTI_RESOURCE_PATH, RELATION_MULTI_RESOURCE_V1BETA3_PATH, 2) == (
        RELATION_MULTI_RESOURCE_V1BETA3_PATH
    )
    with override_settings(RELATION_V1BETA3_BIZ_ID_WHITE_LIST=[]):
        assert (
            resolve_relation_query_path(RELATION_MULTI_RESOURCE_PATH, RELATION_MULTI_RESOURCE_V1BETA3_PATH, 2)
            == RELATION_MULTI_RESOURCE_PATH
        )


@override_settings(RELATION_V1BETA3_BIZ_ID_WHITE_LIST="2, invalid, -17")
def test_query_whitelist_ignores_invalid_values():
    assert graph_relation.get_relation_v1beta3_biz_ids() == {2, -17}


@pytest.mark.parametrize("white_list", [[-1], ["-1"], [2, -1], "-1", "2, -1"])
@pytest.mark.parametrize(
    "biz_id, enabled",
    [(2, True), (5, True), ("8", True), (-57, True), (-1, True), (0, False), ("0", False), (None, False), ("x", False)],
)
def test_minus_one_enables_every_resolved_business(white_list, biz_id, enabled):
    with override_settings(RELATION_V1BETA3_BIZ_ID_WHITE_LIST=white_list):
        assert resolve_relation_query_path(
            RELATION_MULTI_RESOURCE_PATH, RELATION_MULTI_RESOURCE_V1BETA3_PATH, biz_id
        ) == (RELATION_MULTI_RESOURCE_V1BETA3_PATH if enabled else RELATION_MULTI_RESOURCE_PATH)


@override_settings(RELATION_V1BETA3_BIZ_ID_WHITE_LIST=["*", "all", 2])
def test_other_values_do_not_enable_every_business():
    assert resolve_relation_query_path(RELATION_MULTI_RESOURCE_PATH, RELATION_MULTI_RESOURCE_V1BETA3_PATH, 5) == (
        RELATION_MULTI_RESOURCE_PATH
    )
    assert resolve_relation_query_path(RELATION_MULTI_RESOURCE_PATH, RELATION_MULTI_RESOURCE_V1BETA3_PATH, 2) == (
        RELATION_MULTI_RESOURCE_V1BETA3_PATH
    )


@override_settings(RELATION_V1BETA3_BIZ_ID_WHITE_LIST=[], GRAPH_RELATION_V4_BIZ_ID_WHITE_LIST=[2])
def test_old_dual_write_whitelist_does_not_enable_query():
    assert (
        resolve_relation_query_path(RELATION_MULTI_RESOURCE_PATH, RELATION_MULTI_RESOURCE_V1BETA3_PATH, 2)
        == RELATION_MULTI_RESOURCE_PATH
    )


@pytest.mark.parametrize(
    "resource_name, legacy_path, v1beta3_path",
    [
        ("QueryMultiResource", RELATION_MULTI_RESOURCE_PATH, RELATION_MULTI_RESOURCE_V1BETA3_PATH),
        ("QueryMultiResourceRange", RELATION_MULTI_RESOURCE_RANGE_PATH, RELATION_MULTI_RESOURCE_RANGE_V1BETA3_PATH),
        ("GetKubernetesRelationResource", RELATION_MULTI_RESOURCE_PATH, RELATION_MULTI_RESOURCE_V1BETA3_PATH),
        ("QueryMultiResourceV1Beta3", RELATION_MULTI_RESOURCE_V1BETA3_PATH, RELATION_MULTI_RESOURCE_V1BETA3_PATH),
        (
            "QueryMultiResourceRangeV1Beta3",
            RELATION_MULTI_RESOURCE_RANGE_V1BETA3_PATH,
            RELATION_MULTI_RESOURCE_RANGE_V1BETA3_PATH,
        ),
    ],
)
@pytest.mark.parametrize("global_space", [False, True])
@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("biz_id", [2, -17])
def test_managed_query_changes_url_and_preserves_body_and_identity(
    monkeypatch, resource_name, legacy_path, v1beta3_path, global_space, enabled, biz_id
):
    module = load_default_module(monkeypatch)
    space_uid = "bkci__global" if global_space else f"bkcc__{biz_id}"
    sent = {}
    monkeypatch.setattr(module, "get_unify_query_url", lambda uid: "http://unify-query/")
    monkeypatch.setattr(
        module, "get_request", lambda peaceful: SimpleNamespace(user=SimpleNamespace(username=""), biz_id=None)
    )
    monkeypatch.setattr(
        module,
        "SpaceApi",
        SimpleNamespace(get_space_detail=lambda **kwargs: SimpleNamespace(is_global=global_space, bk_biz_id=biz_id)),
    )
    monkeypatch.setattr(
        module,
        "requests",
        SimpleNamespace(
            request=lambda **kwargs: sent.update(kwargs) or SimpleNamespace(status_code=200, json=lambda: {"ok": True})
        ),
    )
    params = {"space_uid": space_uid, "bk_tenant_id": "tenant-a", "query_list": [{"source_type": "pod"}]}
    with override_settings(RELATION_V1BETA3_BIZ_ID_WHITE_LIST=[biz_id] if enabled else []):
        assert getattr(module, resource_name)().perform_request(params.copy()) == {"ok": True}

    assert sent["url"] == "http://unify-query" + (v1beta3_path if enabled else legacy_path)
    assert sent["json"] == params
    expected_headers = {"Bk-Query-Source": "backend", "X-Bk-Tenant-Id": "tenant-a"}
    if global_space:
        expected_headers["X-Bk-Scope-Skip-Space"] = settings.APP_CODE
    else:
        expected_headers["X-Bk-Scope-Space-Uid"] = space_uid
    assert sent["headers"] == expected_headers


@pytest.mark.parametrize(
    ("strategy_ids", "strategy_tenant", "space_tenant", "request_user", "resolved", "source", "expected_user"),
    [
        ("1", "tenant-a", "tenant-a", "", "uid-a", "strategy:1", "uid-a"),
        ("1,2", "tenant-a", "tenant-a", "", "uid-a", "strategy:1,2", "uid-a"),
        ("1", "tenant-a", "tenant-a", "", None, "strategy:1", None),
        ("1", "tenant-a", "tenant-a", "", ValueError("lookup failed"), "strategy:1", None),
        ("1", "tenant-a", "tenant-a", "", "bad\nvalue", "strategy:1", None),
        ("1", "tenant-a", "tenant-a", "", " 用户", "strategy:1", None),
        ("1", None, "tenant-a", "", "uid-a", "strategy:1", None),
        ("1", "tenant-b", "tenant-a", "", "uid-b", "strategy:1", None),
        ("1", "tenant-a", "tenant-b", "", "uid-a", "strategy:1", None),
        ("1", "tenant-a", None, "", "uid-a", "strategy:1", None),
        ("1", "tenant-a", "tenant-a", "viewer", "uid-a", "username:viewer", None),
        (None, None, "tenant-a", "", "uid-a", "backend", None),
    ],
)
@pytest.mark.parametrize("explicit_tenant", [False, True])
@override_settings(APP_CODE="sample-app", SECRET_KEY="example-secret", ENABLE_MULTI_TENANT_MODE=True)
def test_strategy_query_username(
    monkeypatch,
    strategy_ids,
    strategy_tenant,
    space_tenant,
    request_user,
    resolved,
    source,
    expected_user,
    explicit_tenant,
):
    module = load_default_module(monkeypatch)
    monkeypatch.setattr(module, "local", SimpleNamespace(strategy_id=strategy_ids, strategy_tenant_id=strategy_tenant))
    request = SimpleNamespace(
        user=SimpleNamespace(username=request_user),
        headers={"X-Bk-Query-Username": "untrusted", "X-Bk-Query-Signature": "untrusted"},
    )
    monkeypatch.setattr(module, "get_request", lambda **kw: request)
    space = SimpleNamespace(bk_biz_id=1, is_global=False, bk_tenant_id=space_tenant)
    monkeypatch.setattr(module, "SpaceApi", SimpleNamespace(get_space_detail=lambda **kw: space))
    monkeypatch.setattr(module, "space_uid_to_bk_tenant_id", lambda uid: space_tenant)
    monkeypatch.setattr(module, "get_unify_query_url", lambda uid: "http://unify-query/")
    lookup = Mock(side_effect=resolved) if isinstance(resolved, Exception) else Mock(return_value=resolved)
    monkeypatch.setattr(query_user, "time", SimpleNamespace(time=lambda: 1700000000))
    transport = Mock(return_value=SimpleNamespace(status_code=200, json=lambda: {"ok": True}))
    monkeypatch.setitem(sys.modules, "bkmonitor.utils.user", SimpleNamespace(get_backend_username=lookup))
    monkeypatch.setattr(module.requests, "request", transport)

    params = {"space_uid": "bkcc__1", "query_list": []}
    if explicit_tenant:
        params["bk_tenant_id"] = "tenant-a"
    assert module.QueryDataResource().perform_request(params.copy()) == {"ok": True}
    transport.assert_called_once()
    sent = transport.call_args.kwargs
    assert sent["json"] == params
    sent_tenant = "tenant-a" if explicit_tenant else space_tenant or "tenant-a"
    expected_headers = {"Bk-Query-Source": source, "X-Bk-Tenant-Id": sent_tenant, "X-Bk-Scope-Space-Uid": "bkcc__1"}
    if expected_user:
        expected_headers["X-Bk-Query-Username"] = expected_user
        signatures = {
            "strategy:1": "7001f2d630df9d4757f108de1c71ef7447a4a7dd89c677239853d6515333a1c7",
            "strategy:1,2": "fed972558a7f4fc385c3ec4ab4399c56bdb866586579f1f11c005da52e1535d7",
        }
        expected_headers["X-Bk-Query-Signature"] = f"sample-app:1700000000:{signatures[source]}"
    assert sent["headers"] == expected_headers
    if strategy_ids and space_tenant and strategy_tenant == space_tenant and not request_user:
        lookup.assert_called_once_with(bk_tenant_id=space_tenant)
    else:
        lookup.assert_not_called()


@pytest.mark.parametrize(("app_code", "secret"), [("", "example-secret"), ("sample-app", "")])
def test_strategy_without_app_credentials_keeps_original_headers(monkeypatch, app_code, secret):
    lookup = Mock()
    monkeypatch.setattr(query_user, "get_query_username", lookup)
    headers = {"X-Bk-Tenant-Id": "tenant-a", "Bk-Query-Source": "strategy:1"}
    with override_settings(APP_CODE=app_code, SECRET_KEY=secret):
        query_user.add_query_user_headers(headers, "POST", "http://example.test/query/ts")
    assert headers == {"X-Bk-Tenant-Id": "tenant-a", "Bk-Query-Source": "strategy:1"}
    lookup.assert_not_called()


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/query/ts", "9c7fec4506ffedda3d878726a3b94b31db97097f625fcd8c70f5175c32739b64"),
        ("/星/%61", "11e3e3475b08c79daf616c4998bab3e92980aeee4a8fdb7578097ca9a3015536"),
    ],
)
@override_settings(APP_CODE="sample-app", SECRET_KEY="example-secret")
def test_signature_binds_global_scope_and_wire_path(monkeypatch, path, expected):
    monkeypatch.setattr(query_user, "get_query_username", lambda tenant: "uid-a")
    monkeypatch.setattr(query_user, "time", SimpleNamespace(time=lambda: 1700000000))
    headers = {"X-Bk-Tenant-Id": "tenant-a", "Bk-Query-Source": "strategy:1,2", "X-Bk-Scope-Skip-Space": "sample-app"}
    query_user.add_query_user_headers(headers, "post", f"https://example.test{path}?limit=1")
    assert headers["X-Bk-Query-Username"] == "uid-a"
    assert headers["X-Bk-Query-Signature"] == f"sample-app:1700000000:{expected}"


@override_settings(APP_CODE="sample-app", SECRET_KEY="example-secret")
def test_redirect_keeps_original_query_without_forwarding_signed_identity(monkeypatch):
    module = load_default_module(monkeypatch)
    monkeypatch.setattr(module, "local", SimpleNamespace(strategy_id="1", strategy_tenant_id="tenant-a"))
    monkeypatch.setattr(module, "get_unify_query_url", lambda _: "https://source.example.test/")
    monkeypatch.setattr(query_user, "get_query_username", lambda _: "uid-a")
    sent = []

    def send(adapter, request, **kwargs):
        sent.append((request.url, request.headers.copy(), request.body))
        response = requests.Response()
        response.request = request
        response.url = request.url
        response.status_code = 307 if len(sent) == 1 else 200
        response._content = b"{}"
        response._content_consumed = True
        if len(sent) == 1:
            response.headers["Location"] = "https://target.example.test/query/ts"
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    assert module.QueryDataResource().perform_request({"bk_tenant_id": "tenant-a", "query_list": []}) == {}
    first, second = sent
    assert first[0] == "https://source.example.test/query/ts"
    assert first[1]["X-Bk-Query-Username"] == "uid-a"
    assert first[1]["X-Bk-Query-Signature"]
    assert second[0] == "https://target.example.test/query/ts"
    assert "X-Bk-Query-Username" not in second[1]
    assert "X-Bk-Query-Signature" not in second[1]
    assert second[1]["Bk-Query-Source"] == "strategy:1"
    assert first[2] == second[2]
