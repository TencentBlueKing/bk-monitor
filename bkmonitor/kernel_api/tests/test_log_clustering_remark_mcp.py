"""日志聚类备注从 MCP Resource 到网关 HTTP 请求的离线契约测试。"""

import json
import logging
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests
from django.test import RequestFactory
from django.urls import resolve
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response

from api.log_search import default as log_api
from bkmonitor.utils.request import local
from core.drf_resource.base import Resource
from core.drf_resource.routers import ResourceRouter
from core.errors.api import BKAPIError
from kernel_api.adapters import ApiRenderer
from kernel_api.resource import log_search
from kernel_api.unified_mcp import permissions
from kernel_api.unified_mcp.dispatcher import dispatch_tool

ACTIONS = ("set", "update", "delete")
INDEX = {
    "index_set_id": 5,
    "is_platform_index": False,
    "is_group": False,
    "space_uid": "synthetic",
    "bk_biz_id": 7,
}


def arguments(action):
    params = {
        "bk_biz_id": 7,
        "index_set_id": 5,
        "signature": "s",
        "groups": {"field": "value"},
        "origin_pattern": None,
        "confirm": True,
    }
    if action != "set":
        params["create_time"] = 1000
    if action == "update":
        params.update(old_remark="first", new_remark="next")
    else:
        params["remark"] = "first"
    return params


def receipt(action, username="writer"):
    item = {
        "username": username,
        "create_time": 1000 if action == "delete" else 2000,
        "remark": "next" if action == "update" else "first",
        "internal": 1,
    }
    return {
        "changed": True,
        "affected_remark": item,
        "remark": [] if action == "delete" else [item],
        "groups": arguments(action)["groups"],
        "bk_biz_id": 7,
        "id": 1,
    }


@pytest.fixture
def context(monkeypatch, settings):
    settings.BKLOGSEARCH_API_BASE_URL = "https://gateway.invalid/"
    settings.ENABLE_MULTI_TENANT_MODE = True
    req = RequestFactory().post("/", {}, content_type="application/json")
    req.META.update(HTTP_X_BK_TENANT_ID="a", HTTP_X_BKAPI_MCP_SERVER_NAME="test-prod-log-clustering-edit")
    req.user = SimpleNamespace(username="writer", tenant_id="a", is_authenticated=True)
    req.jwt = SimpleNamespace(is_valid=True, user={"username": "writer", "verified": True})
    monkeypatch.setattr(local, "current_request", req, raising=False)
    monkeypatch.setattr(
        "bkmonitor.utils.tenant.is_biz_in_tenant", lambda biz, tenant: biz == 7 and tenant in {"a", "b"}
    )
    monkeypatch.setattr("bkm_space.utils.bk_biz_id_to_space_uid", lambda biz: "synthetic")
    monkeypatch.setattr("bkm_space.utils.space_uid_to_bk_biz_id", lambda uid: {"synthetic": 7, "other": 8}.get(uid))
    catalog = Mock(return_value=[INDEX])
    monkeypatch.setattr(permissions, "log_index_sets", catalog)
    monkeypatch.setattr(log_api.LogSearchAPIGWResource, "METRIC_REPORT_NOW", False)
    send = Mock()
    monkeypatch.setattr(requests.Session, "request", send)
    return SimpleNamespace(req=req, catalog=catalog, send=send)


def test_post_routes_resolve_to_log_search_viewset():
    # 只加载日志 ViewSet，避免要求 Web 测试环境同时初始化全部 Worker 服务。
    path = Path(__file__).resolve().parents[1] / "views/v4/log_search.py"
    spec = spec_from_file_location("log_search_views", path)
    views = module_from_spec(spec)
    spec.loader.exec_module(views)
    router = ResourceRouter()
    router.register_module(views)
    for action in ACTIONS:
        name = f"{action}_log_clustering_remark"
        match = resolve(f"/log_search/{name}/", urlconf=tuple(router.urls))
        assert match.func.cls is views.LogSearchViewSet
        assert match.func.actions["post"] == name


@pytest.mark.parametrize(
    "action,method,path",
    [("set", "POST", "remark"), ("update", "PUT", "update_remark"), ("delete", "DELETE", "delete_remark")],
)
def test_write_uses_json_body_and_returns_only_public_fields(context, action, method, path, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    span = Mock()
    monkeypatch.setattr(Resource, "record_request_data_to_span", span)
    context.send.return_value.json.return_value = {"result": True, "code": 0, "data": receipt(action)}
    args = arguments(action)
    result = dispatch_tool(f"{action}_log_clustering_remark", args)
    assert result == {
        "operation": action,
        "changed": True,
        "signature": "s",
        "groups": args["groups"],
        "bk_biz_id": 7,
        "index_set_id": 5,
        "affected_remark": result["affected_remark"],
        "remark": [] if action == "delete" else [result["affected_remark"]],
    }
    assert result["affected_remark"] == {
        "username": "writer",
        "create_time": 1000 if action == "delete" else 2000,
        "remark": "next" if action == "update" else "first",
    }
    context.catalog.assert_called_once_with(context.req.user, 7)
    context.send.assert_called_once()
    sent = context.send.call_args.kwargs
    assert sent["method"] == method
    assert sent["url"] == f"https://gateway.invalid/internal/pattern/5/{path}/"
    expected = {k: v for k, v in args.items() if k not in ("confirm", "index_set_id")}
    assert sent["json"] == {**expected, "origin_pattern": ""}
    assert "data" not in sent and "params" not in sent
    assert json.loads(sent["headers"]["x-bkapi-authorization"])["bk_username"] == "writer"
    assert sent["headers"]["X-Bk-Tenant-Id"] == "a"
    span.assert_not_called()
    assert "first" not in caplog.text


def test_user_and_tenant_are_request_scoped(context, monkeypatch):
    sessions = []

    def send(session, **kwargs):
        sessions.append(session)
        return context.send(**kwargs)

    monkeypatch.setattr(requests.Session, "request", send)
    for username, tenant in (("writer", "a"), ("other", "b"), ("writer", "a")):
        context.req.user.username = context.req.jwt.user["username"] = username
        context.req.user.tenant_id = context.req.META["HTTP_X_BK_TENANT_ID"] = tenant
        context.send.return_value.json.return_value = {"data": receipt("set", username)}
        dispatch_tool("set_log_clustering_remark", arguments("set"))
        headers = context.send.call_args.kwargs["headers"]
        assert json.loads(headers["x-bkapi-authorization"])["bk_username"] == username
        assert headers["X-Bk-Tenant-Id"] == tenant
    assert len(set(sessions)) == 3


@pytest.mark.parametrize("action", ACTIONS)
@pytest.mark.parametrize("biz_id", [7, "7"])
def test_bk_biz_id_accepts_int_and_strict_numeric_string(context, action, biz_id):
    context.send.return_value.json.return_value = {"result": True, "code": 0, "data": receipt(action)}
    result = dispatch_tool(f"{action}_log_clustering_remark", {**arguments(action), "bk_biz_id": biz_id})
    assert result["bk_biz_id"] == 7
    assert result["changed"] is True


@pytest.mark.parametrize("action", ACTIONS)
@pytest.mark.parametrize(
    "invalid",
    [
        {"bk_biz_id": True},
        {"bk_biz_id": 7.0},
        {"bk_biz_id": "7.0"},
        {"bk_biz_id": "abc"},
        {"index_set_id": "5"},
        {"index_set_id": 5.0},
        {"index_set_id": 0},
        {"signature": " "},
        {"signature": 1},
        {"origin_pattern": 1},
        {"groups": []},
        {"groups": {"x": 2}},
        {"groups": {1: "x"}},
        {"confirm": False},
        {"confirm": "true"},
        {"confirm": 1},
        {"confirm": None},
        {"bk_username": "other"},
        {"bk_tenant_id": "b"},
        {"unknown": True},
    ],
)
def test_strict_arguments(context, action, invalid):
    with pytest.raises(ValidationError):
        dispatch_tool(f"{action}_log_clustering_remark", {**arguments(action), **invalid})
    context.catalog.assert_not_called()
    context.send.assert_not_called()


@pytest.mark.parametrize("action", ACTIONS)
def test_all_fields_required(context, action):
    args = arguments(action)
    for field in args:
        with pytest.raises(ValidationError):
            dispatch_tool(f"{action}_log_clustering_remark", {k: v for k, v in args.items() if k != field})
    context.send.assert_not_called()


@pytest.mark.parametrize(
    "action,invalid",
    [
        ("set", {"remark": " "}),
        ("update", {"old_remark": "  "}),
        ("update", {"new_remark": "\t "}),
        ("delete", {"remark": "  "}),
        ("delete", {"remark": 1}),
        ("update", {"old_remark": ""}),
        ("update", {"new_remark": "first"}),
        ("update", {"new_remark": 1}),
        ("delete", {"create_time": 0}),
        ("update", {"create_time": True}),
        ("delete", {"create_time": "1000"}),
        ("update", {"create_time": 1000.0}),
    ],
)
def test_action_specific_validation(context, action, invalid):
    with pytest.raises(ValidationError):
        dispatch_tool(f"{action}_log_clustering_remark", {**arguments(action), **invalid})
    context.send.assert_not_called()


@pytest.mark.parametrize(
    "catalog",
    [
        [],
        [INDEX, INDEX],
        [{**INDEX, "is_group": True}],
        [{**INDEX, "is_platform_index": True}],
        [{**INDEX, "platform_index_owner_space_uid": "synthetic"}],
        [{**INDEX, "space_uid": "unknown"}],
        [{**INDEX, "space_uid": "other"}],
        [{**INDEX, "space_uid": "other", "bk_biz_id": 8}],
        [{"index_set_id": 5}],
    ],
)
def test_only_unique_local_ordinary_index_sets_are_writable(context, catalog):
    context.catalog.return_value = catalog
    with pytest.raises((PermissionDenied, ValidationError)):
        dispatch_tool("set_log_clustering_remark", arguments("set"))
    context.send.assert_not_called()


@pytest.mark.parametrize("mode", ["missing", "anonymous", "tenant", "jwt", "business"])
def test_principal_is_mandatory(context, mode):
    args = arguments("set")
    if mode == "missing":
        context.req.user = None
    elif mode == "anonymous":
        context.req.user.is_authenticated = False
    elif mode == "tenant":
        context.req.META["HTTP_X_BK_TENANT_ID"] = "b"
    elif mode == "jwt":
        context.req.jwt.user["username"] = "other"
    else:
        args["bk_biz_id"] = 8
    with pytest.raises(PermissionDenied):
        dispatch_tool("set_log_clustering_remark", args)
    context.catalog.assert_not_called()
    context.send.assert_not_called()


@pytest.mark.parametrize("action", ["update", "delete"])
@pytest.mark.parametrize("mode", ["missing", "empty", "unchanged", "wrong_author", "still_present", "no_receipt"])
def test_no_match_never_reports_success(context, action, mode):
    data = receipt(action)
    if mode == "missing":
        data = None
    elif mode == "empty":
        data = {}
    elif mode == "unchanged":
        data["changed"] = False
    elif mode == "wrong_author":
        data["affected_remark"]["username"] = "other"
    elif mode == "still_present":
        data["remark"].append(receipt("delete")["affected_remark"])
    else:
        data.pop("affected_remark")
    context.send.return_value.json.return_value = {"data": data}
    with pytest.raises(ValidationError, match="create_time"):
        dispatch_tool(f"{action}_log_clustering_remark", arguments(action))
    context.send.assert_called_once()


def test_upstream_echo_is_not_logged(context, caplog):
    args = {**arguments("set"), "origin_pattern": "sensitive-template", "remark": "sensitive-note"}
    context.send.return_value.json.return_value = {
        "result": False,
        "code": 1,
        "message": "sensitive-template sensitive-note",
    }
    with pytest.raises(BKAPIError) as exc:
        dispatch_tool("set_log_clustering_remark", args)
    assert "sensitive-" not in str(exc.value) + caplog.text


@pytest.mark.parametrize("action", ACTIONS)
def test_upstream_permission_denied_code_maps_to_403(context, action, caplog):
    args = arguments(action)
    context.send.return_value.json.return_value = {
        "result": False,
        "code": 3600403,
        "message": "sensitive-upstream-biz-detail",
    }
    with pytest.raises(PermissionDenied, match="当前空间不能写入该聚类备注") as exc:
        dispatch_tool(f"{action}_log_clustering_remark", args)
    assert "sensitive-" not in str(exc.value) + caplog.text


@pytest.mark.parametrize("unified", [False, True])
def test_middleware_maps_upstream_3600403_to_http_403(context, monkeypatch, settings, unified):
    from kernel_api.middlewares import authentication
    from kernel_api.resource import unified_mcp

    name = "set_log_clustering_remark"
    settings.MCP_NATIVE_PERMISSION_TOOLS = []
    path = "/api/v4/unified_mcp/execute_tool/" if unified else f"/api/v4/log_search/{name}/"
    args = arguments("set")
    req = RequestFactory().post(
        path,
        {"tool_name": name, "tool_args": args} if unified else args,
        content_type="application/json",
        HTTP_X_BK_TENANT_ID="a",
        HTTP_X_BKAPI_MCP_SERVER_NAME="test-prod-unified" if unified else "test-prod-log-clustering-edit",
    )
    monkeypatch.setattr(local, "current_request", req)
    middleware = authentication.AuthenticationMiddleware(lambda request: None)
    monkeypatch.setattr(middleware, "use_apigw_auth", lambda request: True)
    monkeypatch.setattr(middleware, "get_apigw_public_keys", lambda: {})
    monkeypatch.setattr(middleware, "_report_mcp_metric", Mock())
    monkeypatch.setattr("kernel_api.middlewares.mcp_rate_limit.check_mcp_rate_limit", Mock(return_value=None))
    context.req.jwt.app = {"app_code": "client"}
    context.req.jwt.validate = lambda: (True, "")
    monkeypatch.setattr(authentication, "BkJWTClient", Mock(return_value=context.req.jwt))
    monkeypatch.setattr(authentication.auth, "authenticate", Mock(return_value=context.req.user))
    permission = Mock()
    permission.is_allowed_by_biz.return_value = True
    monkeypatch.setattr(unified_mcp, "get_permission_client", lambda: permission)
    context.send.return_value.json.return_value = {
        "result": False,
        "code": 3600403,
        "message": "sensitive-biz-mismatch",
    }
    response = middleware.process_view(req, SimpleNamespace())
    assert response.status_code == 403
    payload = json.loads(response.content)
    assert "当前空间不能写入该聚类备注" in payload["message"]
    assert "sensitive-" not in payload["message"]


@pytest.mark.parametrize("fields,values,expected", [([], [], {}), (["a", "b"], ["1", "2"], {"a": "1", "b": "2"})])
def test_search_adds_reusable_groups(monkeypatch, fields, values, expected):
    monkeypatch.setattr(log_search, "call_log_api", lambda *args, **kwargs: [{"group": values, "signature": "s"}])
    rows = log_search.SearchLogClusteringPatternResource().perform_request({"group_by": fields})
    assert rows == [{"group": values, "groups": expected, "signature": "s"}]


def test_search_rejects_duplicate_group_by(monkeypatch):
    monkeypatch.setattr(log_search, "call_log_api", lambda *args, **kwargs: [{"group": ["1", "2"]}])
    with pytest.raises(ValidationError):
        log_search.SearchLogClusteringPatternResource().perform_request({"group_by": ["a", "a"]})


@pytest.mark.parametrize("fields,values", [(["a"], []), ([], ["1"]), (["a"], "1"), (["a"], [1])])
def test_search_omits_groups_without_failing_on_mismatched_group(monkeypatch, fields, values):
    monkeypatch.setattr(log_search, "call_log_api", lambda *args, **kwargs: [{"group": values, "signature": "s"}])
    rows = log_search.SearchLogClusteringPatternResource().perform_request({"group_by": fields})
    assert rows == [{"group": values, "signature": "s"}]


@pytest.mark.parametrize("native", [False, True])
@pytest.mark.parametrize("unified", [False, True])
@pytest.mark.parametrize("mode", ["success", "foreign", "query_override", "string_confirm", "size_limit"])
def test_middleware_to_delete_request(context, monkeypatch, settings, native, unified, mode):
    """只替换网关验签、IAM 与外部 I/O，走中间件、实际分发和 Resource。"""
    from kernel_api.middlewares import authentication
    from kernel_api.resource import unified_mcp

    name = "delete_log_clustering_remark"
    settings.MCP_NATIVE_PERMISSION_TOOLS = [name] if native else []
    path = "/api/v4/unified_mcp/execute_tool/" if unified else f"/api/v4/log_search/{name}/"
    if mode == "size_limit":
        # 同一回执在独立入口可返回，套上 Unified 外层后超限。两种权限路径均应生效。
        settings.MCP_MAX_RESPONSE_BYTES = 380
    args = arguments("delete")
    args["groups"] = {"app_id": "a", "app_code": "b", "bk_biz_id": "2"}
    if mode == "foreign":
        context.catalog.return_value = [{**INDEX, "space_uid": "other", "bk_biz_id": 8}]
    if mode == "query_override":
        path += "?bk_biz_id=8"
    if mode == "string_confirm":
        args["confirm"] = "true"
    req = RequestFactory().post(
        path,
        {"tool_name": name, "tool_args": args} if unified else args,
        content_type="application/json",
        HTTP_X_BK_TENANT_ID="a",
        HTTP_X_BKAPI_MCP_SERVER_NAME="test-prod-unified" if unified else "test-prod-log-clustering-edit",
    )
    monkeypatch.setattr(local, "current_request", req)
    middleware = authentication.AuthenticationMiddleware(lambda request: None)
    monkeypatch.setattr(middleware, "use_apigw_auth", lambda request: True)
    monkeypatch.setattr(middleware, "get_apigw_public_keys", lambda: {})
    monkeypatch.setattr(middleware, "_report_mcp_metric", Mock())
    monkeypatch.setattr("kernel_api.middlewares.mcp_rate_limit.check_mcp_rate_limit", Mock(return_value=None))
    context.req.jwt.app = {"app_code": "client"}
    context.req.jwt.validate = lambda: (True, "")
    monkeypatch.setattr(authentication, "BkJWTClient", Mock(return_value=context.req.jwt))
    monkeypatch.setattr(authentication.auth, "authenticate", Mock(return_value=context.req.user))
    permission = Mock()
    permission.is_allowed_by_biz.return_value = True
    monkeypatch.setattr(unified_mcp, "get_permission_client", lambda: permission)
    native_check = Mock(return_value={"state": "granted", "authorization_source": "native", "native_authorized": True})
    monkeypatch.setattr(permissions, "permission_state", native_check)
    context.send.return_value.json.return_value = {"data": {**receipt("delete"), "groups": args["groups"]}}
    response = middleware.process_view(req, SimpleNamespace())
    if mode == "size_limit" and unified:
        assert response.status_code == 400
        assert json.loads(response.content)["data"]["reason"] == "result_too_large"
        context.send.assert_called_once()
        return
    if mode not in ("success", "size_limit"):
        assert response.status_code == (403 if mode == "foreign" else 400)
        context.send.assert_not_called()
        return
    assert response.status_code == 200
    result = json.loads(response.content)["data"]
    if unified:
        assert result["tool_name"] == name
        result = result["data"]
    assert result["changed"] and result["remark"] == []
    assert result["groups"] == args["groups"]
    context.send.assert_called_once()
    assert context.send.call_args.kwargs["method"] == "DELETE"
    if native:
        native_check.assert_called_once()
    else:
        permission.is_allowed_by_biz.assert_called_once_with(7, "using_log_mcp", raise_exception=True)


@pytest.mark.parametrize("action", ACTIONS)
def test_remark_whitespace_round_trip(context, action):
    args = arguments(action)
    if action == "update":
        args.update(old_remark=" first ", new_remark=" first  ")
    else:
        args["remark"] = " first "
    data = receipt(action)
    text = args.get("new_remark", args.get("remark"))
    data["affected_remark"]["remark"] = text
    context.send.return_value.json.return_value = {"data": data}
    result = dispatch_tool(f"{action}_log_clustering_remark", args)
    sent = context.send.call_args.kwargs["json"]
    assert all(sent[k] == v for k, v in args.items() if k.endswith("remark"))
    assert result["affected_remark"]["remark"] == text


@pytest.mark.parametrize("action", ACTIONS)
@pytest.mark.parametrize("groups", [None, {}, {"bk_biz_id": "2", "space_uid": "extra"}])
def test_missing_or_changed_groups_reject_receipt(context, action, groups):
    data = receipt(action)
    if groups is None:
        data.pop("groups")
    else:
        data["groups"] = groups
    context.send.return_value.json.return_value = {"data": data}
    with pytest.raises(ValidationError):
        dispatch_tool(f"{action}_log_clustering_remark", {**arguments(action), "groups": {"bk_biz_id": "2"}})


@pytest.mark.parametrize("action", ACTIONS)
@pytest.mark.parametrize("legacy", [False, True])
def test_render_search_and_write_preserves_dimension_names(context, monkeypatch, action, legacy):
    groups = {"app_id": "a|b", "app_code": "", "bk_app_code": "c", "biz_id": "1", "bk_biz_id": "2"}
    row = {"signature": "s", "group": list(groups.values()), "biz_id": 7}
    if not legacy:
        row.update(groups=groups, group=["legacy"])
    monkeypatch.setattr(log_search, "call_log_api", lambda *args, **kwargs: [row])
    rows = log_search.SearchLogClusteringPatternResource().perform_request({"group_by": list(groups)})

    def render(value):
        return json.loads(ApiRenderer().render(value, renderer_context={"response": Response()}))["data"]

    rendered = render(rows)[0]
    assert rendered["groups"] == groups
    assert rendered["bk_biz_id"] == 7
    assert render({"groups": {"biz_id": 1}}) == {"groups": {"bk_biz_id": 1}}
    context.send.return_value.json.return_value = {"data": {**receipt(action), "groups": groups}}
    args = {**arguments(action), "groups": rendered["groups"]}
    result = dispatch_tool(f"{action}_log_clustering_remark", args)
    assert context.send.call_args.kwargs["json"]["groups"] == groups
    assert render(result)["groups"] == groups


@pytest.mark.parametrize("groups", [None, [], {"wrong": "x"}, {"a": 1}])
def test_invalid_downstream_groups_do_not_become_write_arguments(monkeypatch, groups):
    row = {"group": ["v"], "groups": groups}
    monkeypatch.setattr(log_search, "call_log_api", lambda *args, **kwargs: [row])
    assert log_search.SearchLogClusteringPatternResource().perform_request({"group_by": ["a"]}) == [{"group": ["v"]}]


@pytest.mark.parametrize("action", ACTIONS)
@pytest.mark.parametrize("business", [8, 7.0, "7", None])
def test_mismatched_remark_business_never_returns_shared_content(context, action, business):
    context.send.return_value.json.return_value = {"data": {**receipt(action), "bk_biz_id": business}}
    with pytest.raises(ValidationError):
        dispatch_tool(f"{action}_log_clustering_remark", arguments(action))


@pytest.mark.parametrize("code", [36102005, 36102001])
@pytest.mark.parametrize("action", ACTIONS)
def test_upstream_clustering_disabled_code_maps_to_validation_error(context, action, code):
    context.send.return_value.json.return_value = {"result": False, "code": code, "message": "raw secret detail"}
    with pytest.raises(ValidationError) as exc_info:
        dispatch_tool(f"{action}_log_clustering_remark", arguments(action))
    assert "未开启日志聚类" in str(exc_info.value)
    assert "raw secret detail" not in str(exc_info.value)


@pytest.mark.parametrize("action", ACTIONS)
@pytest.mark.parametrize("timeout", [requests.ReadTimeout, requests.ConnectTimeout, TimeoutError])
def test_upstream_read_timeout_maps_to_504_without_leaking_body(context, action, timeout):
    from api.log_search.default import ClusteringRemarkTimeoutError
    from kernel_api.unified_mcp.errors import build_mcp_error

    context.send.side_effect = timeout("secret-remark-body-timeout")
    with pytest.raises(ClusteringRemarkTimeoutError) as exc_info:
        dispatch_tool(f"{action}_log_clustering_remark", arguments(action))
    status_code, status, message, _data = build_mcp_error(exc_info.value, "trace-1", "req-1")
    assert status_code == 504
    assert _data["error_code"] == 3300504
    assert status == "error"
    assert "search_log_clustering_pattern" in message
    assert "不要自动重试" in message
    assert "retry later" not in message.lower()
    assert "secret-remark-body-timeout" not in message


@pytest.mark.parametrize("field", ["bk_username", "bk_tenant_id"])
@pytest.mark.parametrize("value", [" ", None, 1])
def test_downstream_requires_explicit_identity_without_cache(context, field, value):
    client = log_api.SetPatternRemarkResource()
    assert not client._need_cache_wrap()
    identity = {"bk_username": "writer", "bk_tenant_id": "a", field: value}
    with pytest.raises(ValidationError):
        client.request(index_set_id=5, **identity)
    context.send.assert_not_called()


def test_malformed_upstream_body_is_sanitized(context):
    context.send.return_value.json.side_effect = requests.exceptions.JSONDecodeError("raw detail", "invalid", 0)
    with pytest.raises(BKAPIError) as exc:
        dispatch_tool("set_log_clustering_remark", arguments("set"))
    assert "raw detail" not in str(exc.value)


@pytest.mark.parametrize("action", ACTIONS)
def test_upstream_http_504_maps_to_504_timeout_without_leaking_body(context, action):
    import requests as req

    from api.log_search.default import ClusteringRemarkTimeoutError
    from kernel_api.unified_mcp.errors import build_mcp_error

    response = Mock(status_code=504, content=b"secret-gateway-504-body")
    response.raise_for_status.side_effect = req.HTTPError("504 Gateway Timeout", response=response)
    context.send.return_value = response

    with pytest.raises(ClusteringRemarkTimeoutError) as exc_info:
        dispatch_tool(f"{action}_log_clustering_remark", arguments(action))
    status_code, status, message, _data = build_mcp_error(exc_info.value, "trace-1", "req-1")
    assert status_code == 504
    assert status == "error"
    assert "search_log_clustering_pattern" in message
    assert "不要自动重试" in message
    assert "secret-gateway-504-body" not in message


@pytest.mark.parametrize("action", ACTIONS)
def test_upstream_http_502_maps_to_sanitized_api_error(context, action):
    import requests as req

    from core.errors.api import BKAPIError

    response = Mock(status_code=502, content=b"secret-gateway-502-body")
    response.raise_for_status.side_effect = req.HTTPError("502 Bad Gateway", response=response)
    context.send.return_value = response

    with pytest.raises(BKAPIError) as exc_info:
        dispatch_tool(f"{action}_log_clustering_remark", arguments(action))
    assert "secret-gateway-502-body" not in str(exc_info.value)


@pytest.mark.parametrize("action", ACTIONS)
def test_response_body_read_timeout_after_headers_maps_to_504(context, action):
    import requests as req
    from urllib3.exceptions import ReadTimeoutError

    from api.log_search.default import ClusteringRemarkTimeoutError
    from kernel_api.unified_mcp.errors import build_mcp_error

    # 模拟收到响应头后读取正文触发 urllib3 ReadTimeoutError：
    # 真实 requests.Response.iter_content 会将其包装为 requests.ConnectionError(ReadTimeoutError)。
    raw = Mock()
    raw.stream.side_effect = ReadTimeoutError(None, "/internal/pattern/7/remark/", "Read timed out.")
    response = req.Response()
    response.status_code = 200
    response.raw = raw
    context.send.return_value = response

    with pytest.raises(ClusteringRemarkTimeoutError) as exc_info:
        dispatch_tool(f"{action}_log_clustering_remark", arguments(action))
    status_code, status, message, _data = build_mcp_error(exc_info.value, "trace-1", "req-1")
    assert status_code == 504
    assert status == "error"
    assert "search_log_clustering_pattern" in message
    assert "不要自动重试" in message
    assert "retry later" not in message.lower()


@pytest.mark.parametrize("action", ACTIONS)
def test_chunked_body_protocol_timeout_maps_to_504(context, action):
    import requests as req
    from urllib3.exceptions import ProtocolError, ReadTimeoutError

    from api.log_search.default import ClusteringRemarkTimeoutError
    from kernel_api.unified_mcp.errors import build_mcp_error

    # 分块读取正文触发 ProtocolError(ReadTimeoutError) -> requests 包装为 ChunkedEncodingError。
    raw = Mock()
    raw.stream.side_effect = ProtocolError(
        "Connection broken: ReadTimeoutError",
        ReadTimeoutError(None, "/internal/pattern/7/remark/", "Read timed out."),
    )
    response = req.Response()
    response.status_code = 200
    response.raw = raw
    context.send.return_value = response

    with pytest.raises(ClusteringRemarkTimeoutError) as exc_info:
        dispatch_tool(f"{action}_log_clustering_remark", arguments(action))
    status_code, status, message, _data = build_mcp_error(exc_info.value, "trace-1", "req-1")
    assert status_code == 504
    assert status == "error"
    assert "search_log_clustering_pattern" in message
    assert "不要自动重试" in message


@pytest.mark.parametrize("action", ACTIONS)
def test_connection_failure_requires_readback_before_retry(context, action):
    from kernel_api.unified_mcp.errors import build_mcp_error

    context.send.side_effect = requests.ConnectionError("synthetic connection detail")
    with pytest.raises(log_api.ClusteringRemarkConnectionError) as exc:
        dispatch_tool(f"{action}_log_clustering_remark", arguments(action))
    status_code, status, message, data = build_mcp_error(exc.value)
    assert status_code == 502
    assert status == "error"
    assert data["error_code"] == 3300502
    assert "search_log_clustering_pattern" in message and "本人备注" in message
    assert "不要自动重试" in message and "retry later" not in message.lower()
    assert "synthetic connection detail" not in message
    context.send.assert_called_once()
