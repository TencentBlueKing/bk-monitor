import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from requests.exceptions import ReadTimeout
from rest_framework.exceptions import PermissionDenied

from constants.common import DEFAULT_TENANT_ID
from core.errors.api import BKAPIError
from core.errors.iam import APIPermissionDeniedError
from kernel_api.resource import log_collector_find
from kernel_api.resource.log_collector_find import (
    FindLogCollectorsResource,
    LogCollectorSearchTimeout,
    LogCollectorSearchUnavailable,
)
from kernel_api.unified_mcp import dispatcher, registry


@pytest.mark.parametrize("params", [{}, {"keyword": " "}, {"keyword": "a" * 129}, {"keyword": "app", "bk_biz_id": 0}])
def test_find_collectors_requires_business_and_bounded_keyword(params):
    serializer = FindLogCollectorsResource.RequestSerializer(data={"bk_biz_id": 1, **params})
    assert not serializer.is_valid()


@pytest.fixture
def upstream(monkeypatch, settings):
    settings.ENABLE_MULTI_TENANT_MODE = False
    request = SimpleNamespace(user=SimpleNamespace(username="test-user"))
    monkeypatch.setattr(log_collector_find, "get_request", lambda **kwargs: request)
    client_factory = Mock()
    monkeypatch.setattr(log_collector_find, "LogAccessCollectorResource", client_factory)
    return client_factory.return_value.request.cacheless


def test_find_collectors_passes_keyword_and_page_and_projects_identity(upstream):
    upstream.return_value = {
        "visible_collectors_only": True,
        "total": 3,
        "list": [{"id": 8, "name": "demo", "matched_by": "name", "params": {"path": "fixture"}}],
    }

    result = FindLogCollectorsResource().request(bk_biz_id=2, keyword=" demo ", page=2, page_size=1)

    upstream.assert_called_once_with(
        space_uid="bkcc__2",
        keyword="demo",
        page=2,
        pagesize=1,
        visible_collectors_only=True,
        bk_username="test-user",
        bk_tenant_id=DEFAULT_TENANT_ID,
    )
    assert result == {
        "type": "log_collector",
        "status": "success",
        "items": [
            {
                "type": "log_collector",
                "id": 8,
                "name": "demo",
                "bk_biz_id": 2,
                "matched_by": "name",
                "next_tool": {"name": "get_log_collector", "arguments": {"bk_biz_id": 2, "collector_config_id": 8}},
            }
        ],
        "total": 3,
        "page": 2,
        "page_size": 1,
        "has_more": True,
        "continuation": {"bk_biz_id": 2, "keyword": "demo", "page": 3, "page_size": 1},
    }


@pytest.mark.parametrize("total", [0, 1])
def test_find_collectors_returns_empty_on_no_match_or_page_past_end(upstream, total):
    upstream.return_value = {"visible_collectors_only": True, "total": total, "list": []}

    result = FindLogCollectorsResource().request(bk_biz_id=2, keyword="demo", page=2)

    assert result["status"] == "empty"
    assert result["items"] == []
    assert result["total"] == total
    assert result["has_more"] is False
    assert result["continuation"] is None


@pytest.mark.parametrize(
    "payload",
    [
        {"total": 1, "list": [{"id": 8, "name": "demo"}]},
        {"visible_collectors_only": True, "total": 2, "list": []},
        {"visible_collectors_only": True, "total": 1, "list": [{"id": True, "name": "demo", "matched_by": "name"}]},
    ],
)
def test_find_collectors_rejects_old_or_malformed_upstream_payloads(upstream, payload):
    upstream.return_value = payload
    with pytest.raises(LogCollectorSearchUnavailable):
        FindLogCollectorsResource().request(bk_biz_id=2, keyword="demo")


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (APIPermissionDeniedError(), PermissionDenied),
        (BKAPIError(result={"message": "private detail"}), LogCollectorSearchUnavailable),
        (ReadTimeout("private detail"), LogCollectorSearchTimeout),
    ],
)
def test_find_collectors_distinguishes_denied_unavailable_and_timeout(upstream, error, expected):
    upstream.side_effect = error
    with pytest.raises(expected) as exc:
        FindLogCollectorsResource().request(bk_biz_id=2, keyword="demo")
    assert "private detail" not in str(exc.value)


def test_unified_find_collectors_routes_with_log_collection_business_permission(upstream):
    tool = registry.get_tool_registry().get("find_log_collectors")
    args = {"bk_biz_id": 2, "keyword": "demo"}
    assert tool.resolve_native_permission(args) == registry.get_tool_registry().get(
        "list_log_collectors"
    ).resolve_native_permission(args)
    assert registry.ADDITIONAL_IAM_ACTIONS[tool.name] == ("view_business_v2",)
    upstream.return_value = {"visible_collectors_only": True, "total": 0, "list": []}

    assert dispatcher.dispatch_tool("find_log_collectors", args)["status"] == "empty"


def test_find_collectors_binds_upstream_identity_for_direct_and_unified_requests(monkeypatch, settings):
    settings.ENABLE_MULTI_TENANT_MODE = True
    current_request = SimpleNamespace(user=SimpleNamespace())
    monkeypatch.setattr(log_collector_find, "get_request", lambda **kwargs: current_request)
    response = Mock()
    response.json.return_value = {"data": {"visible_collectors_only": True, "total": 0, "list": []}}
    direct_session, unified_session = Mock(), Mock()
    direct_session.request.return_value = unified_session.request.return_value = response
    sessions = Mock(side_effect=[direct_session, unified_session])
    monkeypatch.setattr("core.drf_resource.contrib.api.requests.session", sessions)

    current_request.user = SimpleNamespace(username="first-user", tenant_id="first-tenant")
    assert FindLogCollectorsResource().request(bk_biz_id=2, keyword="demo")["status"] == "empty"
    current_request.user = SimpleNamespace(username="second-user", tenant_id="second-tenant")
    current_request.native_mcp_tool = "find_log_collectors"
    result = dispatcher.dispatch_tool("find_log_collectors", {"bk_biz_id": 2, "keyword": "demo"})

    assert result["status"] == "empty"
    assert sessions.call_count == 2
    for session, username, tenant_id in (
        (direct_session, "first-user", "first-tenant"),
        (unified_session, "second-user", "second-tenant"),
    ):
        headers = session.request.call_args.kwargs["headers"]
        assert json.loads(headers["x-bkapi-authorization"])["bk_username"] == username
        assert headers["X-Bk-Tenant-Id"] == tenant_id

    current_request.user = SimpleNamespace(username="second-user")
    with pytest.raises(PermissionDenied):
        FindLogCollectorsResource().request(bk_biz_id=2, keyword="demo")
    assert sessions.call_count == 2
