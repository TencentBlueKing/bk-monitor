"""Scoped MCP rate-limit tests, runnable without databases or external services.

PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONPATH=.:bkmonitor bkmonitor/.venv/bin/python -m pytest \
  -c /dev/null -p no:cacheprovider bkmonitor/kernel_api/tests/test_mcp_rate_limit.py
"""

from __future__ import annotations

import ast
import copy
import json
import logging
import re
import secrets
import sys
import time
from pathlib import Path
from types import ModuleType, SimpleNamespace as NS
from unittest.mock import Mock

import django
import pytest
from django.conf import settings
from django.http import HttpResponseForbidden, JsonResponse
from django.test import RequestFactory
from django.utils.functional import empty

BASE = Path(__file__).resolve().parents[2]
if not settings.configured:
    settings.configure(
        SECRET_KEY="offline",
        INSTALLED_APPS=[],
        DATABASES={},
        USE_I18N=False,
        BASE_DIR=str(BASE),
        APP_CODE="monitor",
        BKAPP_DEPLOY_PLATFORM="bkte",
        RSA_PRIVATE_KEY="",
        TRANSLATE_SNMP_TRAP_DIMENSIONS=False,
        SMS_NOTICE_TEMPLATE_MODE="legacy",
        ENABLE_BMW_ROUTE_REFRESH=False,
        ADMIN_UNIFY_QUERY_TARGETS={},
        CACHES={},
    )
    django.setup()

from kernel_api.middlewares import mcp_rate_limit as rl
from kernel_api.unified_mcp import permissions as auth, registry

HASH_TAG_RE = re.compile(r"\{([^{}]+)\}")


def source_method(path: str, name: str, **namespace):
    node = ast.parse((BASE / path).read_text())
    for part in name.split("."):
        node = next(child for child in node.body if getattr(child, "name", None) == part)
    node.decorator_list = []
    tree = ast.Module(
        body=[ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0), node],
        type_ignores=[],
    )
    exec(compile(ast.fix_missing_locations(tree), str(BASE / path), "exec"), namespace)
    return namespace[node.name]


class FakeRedisEval:
    """In-memory implementation of `_RATE_LIMIT_LUA` with virtual clock and Redis Cluster hash-tag check."""

    def __init__(self, clock: list[int]):
        self.clock = clock
        self.store: dict[str, tuple[int, int]] = {}  # key -> (count, expires_at)
        self.eval_calls: list[tuple[tuple[str, ...], tuple[int, ...]]] = []

    def _get(self, key: str) -> tuple[int, int]:
        entry = self.store.get(key)
        if not entry:
            return 0, -2
        count, expires_at = entry
        if self.clock[0] >= expires_at:
            del self.store[key]
            return 0, -2
        return count, max(1, expires_at - self.clock[0])

    def eval(self, script: str, numkeys: int, *args):
        assert script == rl._RATE_LIMIT_LUA
        keys = tuple(args[:numkeys])
        argv = tuple(int(v) for v in args[numkeys:])
        self.eval_calls.append((keys, argv))

        # Verify Redis Cluster hash-tag safety for multi-key Lua calls.
        tags = []
        for key in keys:
            matches = HASH_TAG_RE.findall(key)
            assert len(matches) == 1, f"key must have exactly one cluster hash tag: {key}"
            tags.append(matches[0])
        assert len(set(tags)) == 1, f"multi-key Lua call crosses Redis Cluster slots: {keys}"

        window = argv[0]
        limits = argv[1:]
        assert len(limits) == len(keys)

        for idx, (key, limit) in enumerate(zip(keys, limits), start=1):
            cur, ttl = self._get(key)
            if cur >= limit:
                return [0, idx, cur, ttl if ttl >= 1 else window]

        max_cur = 0
        for key in keys:
            cur, _ = self._get(key)
            new_cur = cur + 1
            if new_cur == 1:
                self.store[key] = (new_cur, self.clock[0] + window)
            else:
                _, expires_at = self.store[key]
                self.store[key] = (new_cur, expires_at)
            max_cur = max(max_cur, new_cur)
        return [1, 0, max_cur, 0]


@pytest.fixture
def fake_redis(monkeypatch):
    clock = [1_700_000_000]
    client = FakeRedisEval(clock)
    monkeypatch.setattr(rl, "_get_redis_client", lambda: client)
    return NS(client=client, clock=clock)


@pytest.fixture(autouse=True)
def reset_settings(monkeypatch):
    monkeypatch.setattr(
        settings,
        "MCP_RATE_LIMIT_CONFIG",
        copy.deepcopy(rl.DEFAULT_MCP_RATE_LIMIT_CONFIG),
        raising=False,
    )
    monkeypatch.setattr(settings, "MCP_NATIVE_PERMISSION_TOOLS", [], raising=False)
    monkeypatch.setattr(settings, "MCP_PERMISSION_EXEMPT_TOOLS", ["list_spaces"], raising=False)
    monkeypatch.setattr(
        settings,
        "MCP_LOG_IAM_PROFILE",
        {"mode": "v3-current", "gateway_url": "https://iam.invalid/"},
        raising=False,
    )
    monkeypatch.setattr(settings, "ENABLE_MULTI_TENANT_MODE", False, raising=False)
    monkeypatch.setattr(settings, "ROLE", "api", raising=False)
    monkeypatch.setattr(settings, "BK_IAM_SYSTEM_ID", "bk_monitorv3", raising=False)
    monkeypatch.setattr(settings, "SAAS_APP_CODE", "monitor-saas", raising=False)
    monkeypatch.setattr(settings, "SAAS_SECRET_KEY", "offline", raising=False)
    monkeypatch.setattr(settings, "OPENCLAW_RECOVERING_MCP_SERVER_NAME", "", raising=False)
    monkeypatch.setattr(settings, "OPENCLAW_RECOVERING_BK_BIZ_ID", 2, raising=False)
    registry._cached_tool_registry.cache_clear()
    registry._cached_route_registry.cache_clear()
    yield
    registry._cached_tool_registry.cache_clear()
    registry._cached_route_registry.cache_clear()


def _make_request(path: str, *, method: str = "POST", body: dict | None = None, server: str = "bk-monitor-prod-log"):
    factory = RequestFactory()
    if method == "GET":
        request = factory.get(path, body or {})
    else:
        request = factory.post(path, json.dumps(body or {}), content_type="application/json")
    request.META["HTTP_X_BKAPI_MCP_SERVER_NAME"] = server
    request.user = NS(username="alice", tenant_id="system", is_authenticated=True)
    request.jwt = NS(is_valid=True, user={"username": "alice", "verified": True})
    return request


def _build_handle_mcp_auth(monkeypatch):
    for name in ("bkmonitor.iam", "bkmonitor.iam.action", "bkmonitor.iam.drf"):
        monkeypatch.setitem(sys.modules, name, ModuleType(name))
    sys.modules["bkmonitor.iam.action"].get_action_by_id = Mock(side_effect=AssertionError("IAM should not be called"))
    sys.modules["bkmonitor.iam.drf"].MCPPermission = Mock(side_effect=AssertionError("IAM should not be called"))

    handle = source_method(
        "kernel_api/middlewares/authentication.py",
        "AuthenticationMiddleware._handle_mcp_auth",
        logger=logging.getLogger("test"),
        logging=logging,
        json=json,
        settings=settings,
        time=time,
        secrets=secrets,
        log_mcp_event=auth.log_mcp_event,
        log_mcp_tool_event=auth.log_mcp_tool_event,
        HttpResponseForbidden=HttpResponseForbidden,
        JsonResponse=JsonResponse,
        OPENCLAW_RECOVERING_MCP_TOOLS={
            "search_openclaw_spans",
            "get_openclaw_trace_detail",
            "search_openclaw_logs",
        },
    )
    extract = source_method(
        "kernel_api/middlewares/authentication.py",
        "AuthenticationMiddleware.extract_tool_name_from_path",
    )
    return handle, extract


# ---------- Config defaults & DynamicSettings integration ----------


def test_static_default_matches_global_config_and_module_default():
    from bkmonitor.define import global_config

    tree = ast.parse((BASE / "config/default.py").read_text())
    assignment = next(
        n
        for n in tree.body
        if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name) and n.target.id == "MCP_RATE_LIMIT_CONFIG"
    )
    namespace = {}
    exec(compile(ast.Module(body=[assignment], type_ignores=[]), "static_config", "exec"), namespace)

    assert "MCP_RATE_LIMIT_CONFIG" in global_config.GLOBAL_CONFIGS
    assert global_config.ADVANCED_OPTIONS["MCP_RATE_LIMIT_CONFIG"].default == namespace["MCP_RATE_LIMIT_CONFIG"]
    assert rl.DEFAULT_MCP_RATE_LIMIT_CONFIG == namespace["MCP_RATE_LIMIT_CONFIG"]


def test_dynamic_settings_updates_rate_limit_config_at_runtime(monkeypatch, fake_redis):
    class TTLCache:
        def __init__(self, clock):
            self.clock = clock
            self.data = {}

        def _live(self, key):
            item = self.data.get(key)
            if item and self.clock[0] >= item[1]:
                self.data.pop(key, None)
                return None
            return item

        def has_key(self, key):
            return self._live(key) is not None

        def get(self, key):
            item = self._live(key)
            return None if item is None else item[0]

        def set(self, key, value, timeout):
            self.data[key] = (value, self.clock[0] + timeout)

        def delete(self, key):
            self.data.pop(key, None)

    class Lazy:
        def __getattr__(self, name):
            return getattr(self._wrapped, name)

        def __setattr__(self, name, value):
            if name == "_wrapped":
                object.__setattr__(self, name, value)
            else:
                setattr(self._wrapped, name, value)

    clock = [0]
    store = {"MCP_RATE_LIMIT_CONFIG": {"enabled": False}}
    db = NS(
        get=lambda key, default=None, raise_exception=False: store.get(key, default),
        set=lambda key, value: store.__setitem__(key, value),
    )
    dyn_cls = source_method(
        "bkmonitor/utils/dynamic_settings.py",
        "DynamicSettings",
        json=json,
        logger=logging.getLogger("test"),
        locmem_cache=TTLCache(clock),
        redis_cache=TTLCache(clock),
        kms=NS(enabled=lambda: False),
        empty=empty,
    )
    proxy = Lazy()
    proxy._wrapped = dyn_cls(NS(MCP_RATE_LIMIT_CONFIG=copy.deepcopy(rl.DEFAULT_MCP_RATE_LIMIT_CONFIG)), db)
    monkeypatch.setattr(rl, "settings", proxy)

    assert rl.evaluate_mcp_rate_limit("alice", "search_logs").allowed is True
    assert fake_redis.client.eval_calls == []

    # Dynamically turn on strict limit via GlobalConfig store and advance past 180s cache TTL.
    store["MCP_RATE_LIMIT_CONFIG"] = {
        "enabled": True,
        "window_seconds": 60,
        "default_tool_limit": 1,
        "tool_limits": {"search_logs": 1},
        "user_limit": 10,
    }
    clock[0] = 181

    assert rl.evaluate_mcp_rate_limit("alice", "search_logs").allowed is True
    blocked = rl.evaluate_mcp_rate_limit("alice", "search_logs")
    assert blocked.allowed is False
    assert blocked.scope == "user_tool"
    assert blocked.limit == 1


def test_partial_and_malformed_config_merges_safely(monkeypatch, fake_redis):
    monkeypatch.setattr(settings, "MCP_RATE_LIMIT_CONFIG", "invalid", raising=False)
    cfg = rl.get_mcp_rate_limit_config()
    assert cfg["enabled"] is False
    assert cfg["window_seconds"] == 60
    assert cfg["default_tool_limit"] == 0
    assert cfg["user_limit"] == 0
    assert cfg["tool_limits"] == {}
    assert cfg["exempt_tools"] == set()

    # Targeted emergency config: only user_overrides is set -> normal users bypass Redis completely.
    monkeypatch.setattr(
        settings,
        "MCP_RATE_LIMIT_CONFIG",
        {"enabled": True, "window_seconds": 0, "user_overrides": {"demo_bot": 1}},
        raising=False,
    )
    cfg = rl.get_mcp_rate_limit_config()
    assert cfg["enabled"] is True
    assert cfg["window_seconds"] == 60
    assert cfg["tool_limits"] == {}
    assert rl.evaluate_mcp_rate_limit("alice", "search_logs").allowed is True
    assert fake_redis.client.eval_calls == []
    assert rl.evaluate_mcp_rate_limit("demo_bot", "search_logs").allowed is True
    assert rl.evaluate_mcp_rate_limit("demo_bot", "search_logs").allowed is False
    assert len(fake_redis.client.eval_calls) == 2


# ---------- Core rate-limiting semantics ----------


def test_user_tool_isolation_and_window_reset(monkeypatch, fake_redis):
    monkeypatch.setattr(
        settings,
        "MCP_RATE_LIMIT_CONFIG",
        {
            "enabled": True,
            "window_seconds": 60,
            "default_tool_limit": 5,
            "tool_limits": {"search_logs": 2},
            "user_limit": 100,
        },
        raising=False,
    )

    assert rl.evaluate_mcp_rate_limit("alice", "search_logs").allowed is True
    assert rl.evaluate_mcp_rate_limit("alice", "search_logs").allowed is True
    d3 = rl.evaluate_mcp_rate_limit("alice", "search_logs")
    assert d3.allowed is False
    assert d3.limited is True
    assert d3.scope == "user_tool"
    assert d3.limit == 2
    assert d3.retry_after == 60

    # Another user or another tool for the same user is unaffected.
    assert rl.evaluate_mcp_rate_limit("bob", "search_logs").allowed is True
    assert rl.evaluate_mcp_rate_limit("alice", "list_alerts").allowed is True

    # After the window expires, alice can query again.
    fake_redis.clock[0] += 60
    assert rl.evaluate_mcp_rate_limit("alice", "search_logs").allowed is True


def test_atomic_user_limit_prevents_cross_tool_bypass_and_quota_pollution(monkeypatch, fake_redis):
    monkeypatch.setattr(
        settings,
        "MCP_RATE_LIMIT_CONFIG",
        {
            "enabled": True,
            "window_seconds": 60,
            "default_tool_limit": 2,
            "tool_limits": {},
            "user_limit": 3,
        },
        raising=False,
    )

    assert rl.evaluate_mcp_rate_limit("alice", "tool_a").allowed is True
    assert rl.evaluate_mcp_rate_limit("alice", "tool_a").allowed is True
    # 3rd call to tool_a is blocked by user_tool (limit=2) and must NOT consume alice's user_limit (currently 2/3)!
    blocked_tool = rl.evaluate_mcp_rate_limit("alice", "tool_a")
    assert blocked_tool.allowed is False
    assert blocked_tool.scope == "user_tool"

    # alice still has 1 remaining call in user_limit for tool_b!
    assert rl.evaluate_mcp_rate_limit("alice", "tool_b").allowed is True
    # Next call on tool_c hits user_limit (3/3).
    blocked_user = rl.evaluate_mcp_rate_limit("alice", "tool_c")
    assert blocked_user.allowed is False
    assert blocked_user.scope == "user"
    assert blocked_user.limit == 3


def test_user_overrides_blocked_whitelist_and_exempt_tools(monkeypatch, fake_redis):
    monkeypatch.setattr(
        settings,
        "MCP_RATE_LIMIT_CONFIG",
        {
            "enabled": True,
            "window_seconds": 60,
            "default_tool_limit": 2,
            "tool_limits": {"search_logs": 1},
            "user_limit": 10,
            "user_overrides": {
                "demo_bot": 1,
                "power_user": {"user_limit": 50, "default_tool_limit": 20, "tool_limits": {"search_logs": 3}},
            },
            "blocked_users": ["abusive_bot"],
            "whitelist_users": ["trusted_user", "abusive_bot"],
            "exempt_tools": ["lookup_tool"],
        },
        raising=False,
    )

    # blocked_users takes precedence over whitelist and exempt_tools, without hitting Redis.
    blocked = rl.evaluate_mcp_rate_limit("abusive_bot", "lookup_tool")
    assert blocked.allowed is False
    assert blocked.reason == "user_blocked"
    assert fake_redis.client.eval_calls == []

    # whitelist_users bypasses completely.
    for _ in range(5):
        assert rl.evaluate_mcp_rate_limit("trusted_user", "search_logs").allowed is True
    assert fake_redis.client.eval_calls == []

    # exempt_tools skips rate limit.
    for _ in range(5):
        assert rl.evaluate_mcp_rate_limit("alice", "lookup_tool").allowed is True
    assert fake_redis.client.eval_calls == []

    # Integer user_override throttles demo_bot across all tools.
    assert rl.evaluate_mcp_rate_limit("demo_bot", "list_alerts").allowed is True
    assert rl.evaluate_mcp_rate_limit("demo_bot", "list_alerts").allowed is False

    # Dict user_override grants higher per-tool quota to power_user.
    for _ in range(3):
        assert rl.evaluate_mcp_rate_limit("power_user", "search_logs").allowed is True
    assert rl.evaluate_mcp_rate_limit("power_user", "search_logs").allowed is False


def test_dry_run_and_fail_open_and_special_characters(monkeypatch, fake_redis):
    monkeypatch.setattr(
        settings,
        "MCP_RATE_LIMIT_CONFIG",
        {
            "enabled": True,
            "dry_run": True,
            "window_seconds": 60,
            "default_tool_limit": 1,
            "tool_limits": {},
            "user_limit": 10,
        },
        raising=False,
    )

    # Special characters in username/tenant cannot break Redis Cluster hash tags.
    assert rl.evaluate_mcp_rate_limit("a{b}:c", "search_logs", tenant_id="t{1}").allowed is True
    dry = rl.evaluate_mcp_rate_limit("a{b}:c", "search_logs", tenant_id="t{1}")
    assert dry.limited is True
    assert dry.dry_run is True
    assert dry.allowed is True

    # Redis error fails open.
    broken = Mock()
    broken.eval.side_effect = ConnectionError("redis down")
    monkeypatch.setattr(rl, "_get_redis_client", lambda: broken)
    d_err = rl.evaluate_mcp_rate_limit("alice", "search_logs")
    assert d_err.allowed is True
    assert d_err.reason == "redis_error"

    # Missing Redis cache fails open.
    monkeypatch.setattr(rl, "_get_redis_client", lambda: None)
    d_none = rl.evaluate_mcp_rate_limit("alice", "search_logs")
    assert d_none.allowed is True
    assert d_none.reason == "redis_unavailable"


def test_tenant_isolation(monkeypatch, fake_redis):
    monkeypatch.setattr(
        settings,
        "MCP_RATE_LIMIT_CONFIG",
        {"enabled": True, "window_seconds": 60, "default_tool_limit": 1, "tool_limits": {}, "user_limit": 10},
        raising=False,
    )
    assert rl.evaluate_mcp_rate_limit("alice", "search_logs", tenant_id="tenant_a").allowed is True
    assert rl.evaluate_mcp_rate_limit("alice", "search_logs", tenant_id="tenant_a").allowed is False
    assert rl.evaluate_mcp_rate_limit("alice", "search_logs", tenant_id="tenant_b").allowed is True


# ---------- AuthenticationMiddleware._handle_mcp_auth integration ----------


def test_standalone_and_unified_share_canonical_tool_bucket(monkeypatch, fake_redis):
    handle, extract = _build_handle_mcp_auth(monkeypatch)
    monkeypatch.setattr(
        settings,
        "MCP_RATE_LIMIT_CONFIG",
        {
            "enabled": True,
            "window_seconds": 60,
            "default_tool_limit": 50,
            "tool_limits": {"search_logs": 2, "analyze_field": 1},
            "user_limit": 100,
        },
        raising=False,
    )
    monkeypatch.setattr(settings, "MCP_NATIVE_PERMISSION_TOOLS", ["search_logs", "analyze_field"], raising=False)

    native_handler = Mock(return_value=JsonResponse({"result": True}))
    report_metric = Mock()
    middleware = NS(
        extract_tool_name_from_path=extract,
        _handle_native_mcp=native_handler,
        _report_mcp_metric=report_metric,
    )

    # 1st call via standalone backend path `/api/v4/log_search/search_log/` -> canonical `search_logs` (1/2)
    req_standalone = _make_request("/api/v4/log_search/search_log/", body={"bk_biz_id": 2})
    resp1 = handle(middleware, req_standalone, "alice")
    assert resp1.status_code == 200

    # 2nd call via Unified execute_tool `tool_name="search_logs"` -> SAME canonical `search_logs` bucket (2/2)
    req_unified = _make_request(
        "/api/v4/unified_mcp/execute_tool/",
        body={"tool_name": "search_logs", "tool_args": {"bk_biz_id": 2}},
        server="bk-monitor-prod-unified",
    )
    resp2 = handle(middleware, req_unified, "alice")
    assert resp2.status_code == 200

    # 3rd call via standalone `search_log` is rejected with 429 before native handler / IAM runs!
    req_blocked = _make_request("/api/v4/log_search/search_log/", body={"bk_biz_id": 2})
    resp3 = handle(middleware, req_blocked, "alice")
    assert resp3.status_code == 429
    assert resp3["Retry-After"] == "60"
    payload = json.loads(resp3.content)
    assert payload["result"] is False
    assert payload["code"] == 429
    assert payload["data"]["tool"] == "search_logs"
    assert payload["data"]["scope"] == "user_tool"
    assert req_blocked.mcp_usage_tool == "search_logs"
    assert req_blocked.unified_mcp_result_code == 429
    assert native_handler.call_count == 2
    report_metric.assert_called_once()
    assert report_metric.call_args.kwargs["status"] == "rate_limited"
    assert report_metric.call_args.kwargs["tool_name"] == "search_logs"

    # Verify reversed backend path `/api/v4/log_search/field_analyze/` maps to canonical `analyze_field` (limit=1).
    req_analyze_1 = _make_request("/api/v4/log_search/field_analyze/", body={"bk_biz_id": 2})
    assert handle(middleware, req_analyze_1, "alice").status_code == 200
    req_analyze_2 = _make_request(
        "/api/v4/unified_mcp/execute_tool/",
        body={"tool_name": "analyze_field", "tool_args": {"bk_biz_id": 2}},
        server="bk-monitor-prod-unified",
    )
    resp_analyze_blocked = handle(middleware, req_analyze_2, "alice")
    assert resp_analyze_blocked.status_code == 429
    assert json.loads(resp_analyze_blocked.content)["data"]["tool"] == "analyze_field"


def test_resolved_readonly_and_openclaw_and_legacy_routes_are_rate_limited(monkeypatch, fake_redis):
    handle, extract = _build_handle_mcp_auth(monkeypatch)
    monkeypatch.setattr(
        settings,
        "MCP_RATE_LIMIT_CONFIG",
        {
            "enabled": True,
            "window_seconds": 60,
            "default_tool_limit": 1,
            "tool_limits": {},
            "user_limit": 100,
        },
        raising=False,
    )
    monkeypatch.setattr(settings, "OPENCLAW_RECOVERING_MCP_SERVER_NAME", "bk-monitor-prod-openclaw", raising=False)

    native_handler = Mock(return_value=JsonResponse({"result": True}))
    report_metric = Mock()
    middleware = NS(
        extract_tool_name_from_path=extract,
        _handle_native_mcp=native_handler,
        _report_mcp_metric=report_metric,
    )

    # 1) resolved_tool branch (`/api/v4/mcp/get_alert_info/`)
    resolved_tool = registry.resolve_readonly_tool("GET", "/api/v4/mcp/get_alert_info/")
    assert resolved_tool is not None
    req_ro_1 = _make_request("/api/v4/mcp/get_alert_info/", method="GET", body={"bk_biz_id": "2", "alert_id": "1"})
    req_ro_2 = _make_request("/api/v4/mcp/get_alert_info/", method="GET", body={"bk_biz_id": "2", "alert_id": "1"})
    assert handle(middleware, req_ro_1, "alice", resolved_tool=resolved_tool).status_code == 200
    resp_ro_2 = handle(middleware, req_ro_2, "alice", resolved_tool=resolved_tool)
    assert resp_ro_2.status_code == 429
    assert json.loads(resp_ro_2.content)["data"]["tool"] == "get_alert_info"

    # 2) OpenClaw branch
    req_oc_1 = _make_request("/api/v4/openclaw/search_openclaw_logs/", server="bk-monitor-prod-openclaw")
    req_oc_2 = _make_request("/api/v4/openclaw/search_openclaw_logs/", server="bk-monitor-prod-openclaw")
    assert handle(middleware, req_oc_1, "alice") is None
    resp_oc_2 = handle(middleware, req_oc_2, "alice")
    assert resp_oc_2.status_code == 429
    assert json.loads(resp_oc_2.content)["data"]["tool"] == "search_openclaw_logs"

    # 3) Legacy non-registry standalone route hits rate limit before IAM runs
    req_legacy_1 = _make_request("/api/v4/custom/legacy_mcp_tool/", body={"bk_biz_id": 2})
    req_legacy_2 = _make_request("/api/v4/custom/legacy_mcp_tool/", body={"bk_biz_id": 2})
    # First call passes rate limit and fails on mocked IAM (proving rate limit ran first, then IAM).
    resp_legacy_1 = handle(middleware, req_legacy_1, "alice")
    assert resp_legacy_1.status_code == 403
    # Second call is stopped at 429 BEFORE IAM!
    resp_legacy_2 = handle(middleware, req_legacy_2, "alice")
    assert resp_legacy_2.status_code == 429
    assert json.loads(resp_legacy_2.content)["data"]["tool"] == "legacy_mcp_tool"


def test_dry_run_in_middleware_reports_metric_and_allows_request(monkeypatch, fake_redis):
    handle, extract = _build_handle_mcp_auth(monkeypatch)
    monkeypatch.setattr(
        settings,
        "MCP_RATE_LIMIT_CONFIG",
        {
            "enabled": True,
            "dry_run": True,
            "window_seconds": 60,
            "default_tool_limit": 1,
            "tool_limits": {},
            "user_limit": 100,
        },
        raising=False,
    )
    monkeypatch.setattr(settings, "MCP_NATIVE_PERMISSION_TOOLS", ["search_logs"], raising=False)

    native_handler = Mock(return_value=JsonResponse({"result": True}))
    report_metric = Mock()
    middleware = NS(
        extract_tool_name_from_path=extract,
        _handle_native_mcp=native_handler,
        _report_mcp_metric=report_metric,
    )

    req_1 = _make_request("/api/v4/log_search/search_log/", body={"bk_biz_id": 2})
    req_2 = _make_request("/api/v4/log_search/search_log/", body={"bk_biz_id": 2})
    assert handle(middleware, req_1, "alice").status_code == 200
    assert handle(middleware, req_2, "alice").status_code == 200
    assert native_handler.call_count == 2
    report_metric.assert_called_once()
    assert report_metric.call_args.kwargs["status"] == "rate_limited"


def test_blocked_users_enforced_even_under_dry_run(monkeypatch, fake_redis):
    monkeypatch.setattr(
        settings,
        "MCP_RATE_LIMIT_CONFIG",
        {
            "enabled": True,
            "dry_run": True,
            "window_seconds": 60,
            "default_tool_limit": 1,
            "blocked_users": ["abusive_bot"],
        },
        raising=False,
    )
    req = _make_request("/api/v4/log_search/search_log/", body={"bk_biz_id": 2})
    resp = rl.check_mcp_rate_limit(req, username="abusive_bot", tool_name="search_logs")
    assert resp is not None
    assert resp.status_code == 429
    assert json.loads(resp.content)["data"]["reason"] == "user_blocked"
    assert fake_redis.client.eval_calls == []


def test_tenant_id_ignores_spoofed_header_in_single_tenant_and_prefers_user_in_multi_tenant(monkeypatch, fake_redis):
    monkeypatch.setattr(
        settings,
        "MCP_RATE_LIMIT_CONFIG",
        {"enabled": True, "window_seconds": 60, "default_tool_limit": 1, "user_limit": 10},
        raising=False,
    )

    # Single-tenant mode: varying HTTP_X_BK_TENANT_ID cannot bypass rate limit.
    monkeypatch.setattr(settings, "ENABLE_MULTI_TENANT_MODE", False, raising=False)
    req_1 = _make_request("/api/v4/log_search/search_log/", body={"bk_biz_id": 2})
    req_1.META["HTTP_X_BK_TENANT_ID"] = "spoofed_a"
    req_2 = _make_request("/api/v4/log_search/search_log/", body={"bk_biz_id": 2})
    req_2.META["HTTP_X_BK_TENANT_ID"] = "spoofed_b"
    assert rl.check_mcp_rate_limit(req_1, username="alice", tool_name="search_logs") is None
    resp_2 = rl.check_mcp_rate_limit(req_2, username="alice", tool_name="search_logs")
    assert resp_2 is not None
    assert resp_2.status_code == 429

    # Multi-tenant mode: prefers authenticated request.user.tenant_id over spoofed header.
    monkeypatch.setattr(settings, "ENABLE_MULTI_TENANT_MODE", True, raising=False)
    req_mt_1 = _make_request("/api/v4/log_search/search_log/", body={"bk_biz_id": 2})
    req_mt_1.user = NS(username="bob", tenant_id="tenant_real", is_authenticated=True)
    req_mt_1.META["HTTP_X_BK_TENANT_ID"] = "spoofed_1"
    req_mt_2 = _make_request("/api/v4/log_search/search_log/", body={"bk_biz_id": 2})
    req_mt_2.user = NS(username="bob", tenant_id="tenant_real", is_authenticated=True)
    req_mt_2.META["HTTP_X_BK_TENANT_ID"] = "spoofed_2"
    assert rl.check_mcp_rate_limit(req_mt_1, username="bob", tool_name="search_logs") is None
    resp_mt_2 = rl.check_mcp_rate_limit(req_mt_2, username="bob", tool_name="search_logs")
    assert resp_mt_2 is not None
    assert resp_mt_2.status_code == 429
