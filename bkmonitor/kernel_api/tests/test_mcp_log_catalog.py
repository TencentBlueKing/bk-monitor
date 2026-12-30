"""固定索引集读工具从权限检查到实际分发的目录访问测试。"""

import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier, Lock
from types import SimpleNamespace
from unittest.mock import Mock, PropertyMock

import pytest
from django.core.cache import CacheHandler
from django.core.cache.backends.locmem import LocMemCache
from django.test import RequestFactory
from iam import Resource
from rest_framework.exceptions import PermissionDenied, ValidationError

from bkmonitor.utils.request import local
from kernel_api.unified_mcp import dispatcher, log_catalog, permissions, registry


def index_item(index_id=11, biz=7, **extra):
    return {
        "index_set_id": index_id,
        "index_set_name": "synthetic",
        "space_uid": f"bkcc__{biz}",
        "bk_biz_id": biz,
        "is_group": False,
        "is_platform_index": False,
        **extra,
    }


@pytest.fixture
def log_read(monkeypatch, settings):
    settings.MCP_NATIVE_PERMISSION_TOOLS = list(registry.NATIVE_PERMISSIONS)
    settings.MCP_LOG_INDEX_CATALOG_TTL = 0
    settings.ENABLE_MULTI_TENANT_MODE = True
    request = RequestFactory().post("/", {}, content_type="application/json")
    request.user = SimpleNamespace(username="reader", tenant_id="tenant", is_authenticated=True)
    request.jwt = SimpleNamespace(is_valid=True, user={"username": "reader", "verified": True})
    request.META["HTTP_X_BK_TENANT_ID"] = "tenant"
    monkeypatch.setattr(local, "current_request", request, raising=False)
    monkeypatch.setattr("bkmonitor.utils.tenant.is_biz_in_tenant", lambda biz, tenant: True)
    monkeypatch.setattr("bkm_space.utils.bk_biz_id_to_space_uid", lambda biz: f"bkcc__{biz}")
    monkeypatch.setattr("bkm_space.utils.space_uid_to_bk_biz_id", lambda uid: int(uid.split("__")[1]))
    monitor = Mock()
    monitor.make_request.return_value.resources = []
    monitor.iam_client.is_allowed.return_value = True
    monkeypatch.setattr(permissions, "_monitor_permission", lambda user: monitor)
    monkeypatch.setattr(permissions, "_business_resource", lambda biz: Resource("bk_monitorv3", "space", str(biz), {}))
    catalog = Mock(return_value=[index_item()])
    monkeypatch.setattr(permissions, "log_index_sets", catalog)
    second_lookup = Mock(return_value=[index_item()])
    monkeypatch.setattr(dispatcher.GetIndexSetListResource, "request", second_lookup)
    query = Mock(return_value={"list": []})
    monkeypatch.setattr(dispatcher.SearchLogResource, "request", query)
    tool = registry.get_tool_registry().get("search_logs")

    def execute(tool=tool, **overrides):
        args = {"bk_biz_id": "7", "index_set_id": 11, "start_time": "1", "end_time": "2", **overrides}
        return permissions.execute_native_tool(tool, args, request)

    return SimpleNamespace(
        execute=execute,
        request=request,
        catalog=catalog,
        second_lookup=second_lookup,
        query=query,
        monitor=monitor,
        tool=tool,
    )


@pytest.fixture
def shared_cache(log_read, settings, monkeypatch):
    settings.MCP_LOG_INDEX_CATALOG_TTL = 30
    settings.CACHES = {
        **settings.CACHES,
        "mcp_log_catalog": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"},
    }
    cache = LocMemCache("synthetic-log-catalog", {})
    cache.clear()
    locks = {}
    cache.lock = lambda key, timeout: locks.setdefault(key, Lock())
    cache.add = Mock(wraps=cache.add)
    monkeypatch.setattr(log_catalog, "caches", {"mcp_log_catalog": cache})
    return cache


def test_catalog_pool_has_independent_socket_timeouts():
    from config.role.api import _api_caches

    worker = {"redis": {"BACKEND": "django_redis.cache.RedisCache", "LOCATION": "redis://cache.invalid/0"}}
    caches = CacheHandler(_api_caches(worker))
    default = caches["redis"].client.get_client().connection_pool
    catalog = caches["mcp_log_catalog"].client.get_client().connection_pool
    assert default is not catalog
    assert not default.connection_kwargs.get("socket_timeout")
    assert not default.connection_kwargs.get("socket_connect_timeout")
    assert 0 < catalog.connection_kwargs["socket_connect_timeout"] < log_catalog._WAIT_SECONDS
    assert 0 < catalog.connection_kwargs["socket_timeout"] < log_catalog._WAIT_SECONDS
    assert "mcp_log_catalog" not in worker
    assert "mcp_log_catalog" not in _api_caches({})


def test_dynamic_ttl_uses_catalog_pool_only_for_this_setting(monkeypatch):
    from bkmonitor.utils import dynamic_settings
    from config.role.api import DYNAMIC_SETTINGS_REDIS_ALIASES

    default = Mock()
    default.get.return_value = "100"
    catalog = Mock()
    catalog.get.return_value = "15"
    monkeypatch.setattr(dynamic_settings, "locmem_cache", None)
    monkeypatch.setattr(dynamic_settings, "redis_cache", default)
    monkeypatch.setattr(dynamic_settings, "caches", {"mcp_log_catalog": catalog})
    wrapped = SimpleNamespace(
        MCP_LOG_INDEX_CATALOG_TTL=30,
        MCP_MAX_RESPONSE_BYTES=0,
        DYNAMIC_SETTINGS_REDIS_ALIASES=DYNAMIC_SETTINGS_REDIS_ALIASES,
    )
    proxy = dynamic_settings.DynamicSettings(wrapped, Mock())
    assert proxy.MCP_LOG_INDEX_CATALOG_TTL == 15
    assert proxy.MCP_MAX_RESPONSE_BYTES == 100
    catalog.get.assert_called_once_with("MCP_LOG_INDEX_CATALOG_TTL")
    default.get.assert_called_once_with("MCP_MAX_RESPONSE_BYTES")
    proxy.MCP_LOG_INDEX_CATALOG_TTL = 0
    catalog.delete.assert_called_once_with("MCP_LOG_INDEX_CATALOG_TTL")
    default.delete.assert_not_called()


def test_catalog_pool_preserves_double_check_cache_invalidation(monkeypatch):
    from bkmonitor.utils import dynamic_settings
    from config.role.api import DYNAMIC_SETTINGS_REDIS_ALIASES
    from kernel_api.rpc.functions.bkm_cli import double_check_strategy

    locmem, default, catalog = Mock(), Mock(), Mock()
    monkeypatch.setattr(dynamic_settings, "locmem_cache", locmem)
    monkeypatch.setattr(dynamic_settings, "redis_cache", default)
    monkeypatch.setattr(dynamic_settings, "caches", {"mcp_log_catalog": catalog})
    wrapped = SimpleNamespace(DYNAMIC_SETTINGS_REDIS_ALIASES=DYNAMIC_SETTINGS_REDIS_ALIASES)
    proxy = dynamic_settings.DynamicSettings(wrapped, Mock())
    monkeypatch.setattr(double_check_strategy, "settings", SimpleNamespace(_wrapped=proxy))

    double_check_strategy._clear_dynamic_setting_cache(double_check_strategy.CONFIG_KEY)
    locmem.delete.assert_called_once_with(double_check_strategy.CONFIG_KEY)
    default.delete.assert_called_once_with(double_check_strategy.CONFIG_KEY)
    catalog.delete.assert_not_called()


@pytest.mark.parametrize("warm", [False, True])
def test_ttl_db_failure_bypasses_snapshot_without_caching_fallback(log_read, shared_cache, monkeypatch, warm):
    from bkmonitor.utils import dynamic_settings
    from config.role.api import DYNAMIC_SETTINGS_REDIS_ALIASES

    if warm:
        log_read.execute()
        log_read.catalog.reset_mock()
        shared_cache.add.reset_mock()
    locmem = LocMemCache("synthetic-dynamic-settings", {})
    locmem.clear()
    default = Mock()
    default.has_key.return_value = False
    monkeypatch.setattr(dynamic_settings, "locmem_cache", locmem)
    monkeypatch.setattr(dynamic_settings, "redis_cache", default)
    monkeypatch.setattr(dynamic_settings, "caches", {"mcp_log_catalog": shared_cache})
    wrapped = SimpleNamespace(
        CACHES=log_catalog.settings.CACHES,
        MCP_LOG_INDEX_CATALOG_TTL=30,
        MCP_MAX_RESPONSE_BYTES=100,
        DYNAMIC_SETTINGS_REDIS_ALIASES=DYNAMIC_SETTINGS_REDIS_ALIASES,
    )
    model = Mock()
    model.get.side_effect = TimeoutError
    proxy = dynamic_settings.DynamicSettings(wrapped, model)
    monkeypatch.setattr(log_catalog, "settings", proxy)

    # 无论目录快照是否已存在，配置库持续异常时每次都应回源，且不写入临时回退值。
    log_read.execute()
    log_read.execute()
    assert log_read.catalog.call_count == 2
    shared_cache.add.assert_not_called()
    assert not locmem.has_key("MCP_LOG_INDEX_CATALOG_TTL")
    assert not shared_cache.has_key("MCP_LOG_INDEX_CATALOG_TTL")
    assert proxy.MCP_MAX_RESPONSE_BYTES == 100
    model.get.side_effect = lambda name, default, **kwargs: default
    assert proxy.MCP_LOG_INDEX_CATALOG_TTL == 30
    model.get.assert_called_with("MCP_LOG_INDEX_CATALOG_TTL", 30, raise_exception=True)


def test_one_catalog_lookup_per_native_execution_with_cache_disabled(log_read):
    assert log_read.execute() == {"list": []}
    log_read.catalog.assert_called_once_with(log_read.request.user, 7)
    log_read.second_lookup.assert_not_called()
    log_read.query.assert_called_once()
    log_read.catalog.return_value = []
    with pytest.raises(PermissionDenied):
        log_read.execute()
    assert log_read.catalog.call_count == 2
    log_read.query.assert_called_once()


@pytest.mark.parametrize(
    ("name", "resource", "args"),
    [
        ("get_index_set_fields", dispatcher.GetIndexSetFieldListResource, {}),
        ("analyze_field", dispatcher.FieldAnalyzeResource, {"field_name": "level", "start_time": "1", "end_time": "2"}),
        (
            "search_index_set_context",
            dispatcher.SearchIndexSetContextResource,
            {"zero": True, "begin": "0", "dtEventTimeStamp": "1", "serverIp": "localhost", "gseIndex": "1"},
        ),
        (
            "search_log_clustering_pattern",
            dispatcher.SearchLogClusteringPatternResource,
            {"start_time": "1", "end_time": "2", "pattern_level": "01", "show_new_pattern": False},
        ),
    ],
)
def test_share_only_metadata_across_read_tools(log_read, shared_cache, monkeypatch, name, resource, args):
    log_read.catalog.return_value = [index_item(permission={"read": True}, tags=["tag"]), index_item(12)]
    log_read.execute()
    query = Mock(return_value={})
    monkeypatch.setattr(resource, "request", query)
    tool = registry.get_tool_registry().get(name)
    permissions.execute_native_tool(tool, {"bk_biz_id": "7", "index_set_id": 12, **args}, log_read.request)
    log_read.catalog.assert_called_once()
    log_read.second_lookup.assert_not_called()
    assert log_read.monitor.iam_client.is_allowed.call_count == 2
    log_read.query.assert_called_once()
    query.assert_called_once()
    key, entries = shared_cache.add.call_args.args
    assert "reader" not in key and "tenant" not in key
    assert entries["11"] == index_item("11")
    assert 0 < shared_cache.add.call_args.kwargs["timeout"] <= 30


def test_saas_fallback_rechecks_catalog_and_iam_on_every_search(log_read, shared_cache, monkeypatch):
    log_read.monitor.iam_client.is_allowed.return_value = False
    iam = Mock()
    iam.is_allowed.side_effect = [True, True, False]
    monkeypatch.setattr(permissions, "_log_iam", lambda user: iam)
    log_read.query.side_effect = [{"total": 1}, {"total": 2}]
    assert log_read.execute() == {"total": 1}
    assert log_read.execute() == {"total": 2}
    with pytest.raises(permissions.MCPPermissionDenied):
        log_read.execute()
    assert log_read.catalog.call_count == 3
    log_read.second_lookup.assert_not_called()
    assert iam.is_allowed.call_count == log_read.monitor.iam_client.is_allowed.call_count == 3
    assert log_read.query.call_count == 2
    assert permissions.native_log_index_for_dispatch(7) is None


@pytest.mark.parametrize(
    ("catalog", "error"),
    [
        ([index_item(is_platform_index=True)], permissions.UnsupportedLogIndexSet),
        ([index_item(is_group=True)], permissions.UnsupportedLogIndexSet),
        ([index_item(platform_index_owner_space_uid="other")], permissions.UnsupportedLogIndexSet),
        ([], PermissionDenied),
        ([index_item(), index_item("11")], PermissionDenied),
        ([index_item(space_uid="bkcc__8")], PermissionDenied),
        ([index_item(is_group=None)], ValidationError),
    ],
)
def test_snapshot_cannot_authorize_changed_target_via_saas(log_read, shared_cache, monkeypatch, catalog, error):
    log_read.execute()
    log_read.monitor.iam_client.is_allowed.return_value = False
    log_read.catalog.return_value = catalog
    iam = Mock()
    iam.is_allowed.return_value = True
    monkeypatch.setattr(permissions, "_log_iam", lambda user: iam)
    with pytest.raises(error):
        log_read.execute()
    assert log_read.catalog.call_count == 2
    iam.is_allowed.assert_not_called()
    log_read.query.assert_called_once()
    assert permissions.native_log_index_for_dispatch(7) is None


def test_saas_fallback_uses_current_owner_and_propagates_refresh_errors(log_read, shared_cache, monkeypatch):
    log_read.execute()
    log_read.monitor.iam_client.is_allowed.return_value = False
    log_read.catalog.side_effect = [[index_item(biz=8)], permissions.AuthorizationUnavailable()]
    iam = Mock()
    iam.is_allowed.return_value = True
    monkeypatch.setattr(permissions, "_log_iam", lambda user: iam)
    log_read.execute()
    assert iam.is_allowed.call_args.args[0].resources[0].attribute["_bk_iam_path_"] == "/space,8/"
    with pytest.raises(permissions.AuthorizationUnavailable):
        log_read.execute()
    assert log_read.catalog.call_count == 3
    iam.is_allowed.assert_called_once()
    assert log_read.query.call_count == 2
    log_read.second_lookup.assert_not_called()


@pytest.mark.parametrize("failure", ["ttl", "space"])
def test_cache_setup_failure_uses_live_catalog_once(log_read, shared_cache, monkeypatch, failure):
    log_read.execute()
    if failure == "ttl":
        config = Mock(CACHES=log_catalog.settings.CACHES)
        type(config).MCP_LOG_INDEX_CATALOG_TTL = PropertyMock(side_effect=TimeoutError)
        monkeypatch.setattr(log_catalog, "settings", config)
    else:
        # 首次解析用于强制租户边界校验，仅目录缓存再次解析时故障。
        resolve = Mock(side_effect=["bkcc__7", TimeoutError(), "bkcc__7", TimeoutError()])
        monkeypatch.setattr("bkm_space.utils.bk_biz_id_to_space_uid", resolve)
    log_read.catalog.side_effect = [[index_item()], permissions.AuthorizationUnavailable()]
    log_read.execute()
    with pytest.raises(permissions.AuthorizationUnavailable):
        log_read.execute()
    assert log_read.catalog.call_count == 3
    assert log_read.query.call_count == 2
    shared_cache.add.assert_called_once()


@pytest.mark.parametrize("ttl", [0, -1, 31, True, "30"])
def test_disabled_or_invalid_ttl_ignores_existing_snapshot(log_read, shared_cache, settings, ttl):
    log_read.execute()
    settings.MCP_LOG_INDEX_CATALOG_TTL = ttl
    log_read.catalog.return_value = []
    with pytest.raises(PermissionDenied):
        log_read.execute()
    assert log_read.catalog.call_count == 2
    log_read.query.assert_called_once()


@pytest.mark.parametrize("elapsed", [0.25, 1.0])
def test_one_second_ttl_never_extends_past_catalog_load(log_read, shared_cache, settings, monkeypatch, elapsed):
    settings.MCP_LOG_INDEX_CATALOG_TTL = 1
    monkeypatch.setattr(log_catalog, "time", SimpleNamespace(monotonic=Mock(side_effect=[0, elapsed])))
    log_read.execute()
    if elapsed < 1:
        assert shared_cache.add.call_args.kwargs["timeout"] == 1 - elapsed
    else:
        shared_cache.add.assert_not_called()


def test_missing_short_timeout_pool_does_not_use_default_redis(log_read, shared_cache, settings, monkeypatch):
    settings.CACHES = {"redis": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
    monkeypatch.setattr(log_catalog, "caches", {"redis": shared_cache})
    log_read.execute()
    log_read.execute()
    assert log_read.catalog.call_count == 2
    shared_cache.add.assert_not_called()


def test_inconsistent_cached_owner_requires_fresh_lookup(log_read, shared_cache):
    log_read.execute()
    key = shared_cache.add.call_args.args[0]
    shared_cache.set(key, {"11": index_item("11", biz=8)})
    log_read.catalog.return_value = []
    with pytest.raises(PermissionDenied):
        log_read.execute()
    assert log_read.catalog.call_count == 2
    log_read.query.assert_called_once()


@pytest.mark.parametrize("change", ["tenant", "user", "business", "index", "expiry"])
def test_scope_and_expiry_cannot_reuse_visibility(log_read, shared_cache, monkeypatch, change):
    log_read.execute()
    log_read.catalog.return_value = []
    request = log_read.request
    args = {}
    if change == "tenant":
        request.user.tenant_id = request.META["HTTP_X_BK_TENANT_ID"] = "other"
    elif change == "user":
        request.user.username = request.jwt.user["username"] = "other"
    elif change == "business":
        args["bk_biz_id"] = "8"
    elif change == "index":
        args["index_set_id"] = 12
    else:
        monkeypatch.setattr("django.core.cache.backends.locmem.time", SimpleNamespace(time=lambda: time.time() + 31))
    with pytest.raises(PermissionDenied, match="not uniquely visible"):
        log_read.execute(**args)
    assert log_read.catalog.call_count == 2
    log_read.monitor.iam_client.is_allowed.assert_called_once()
    log_read.query.assert_called_once()


@pytest.mark.parametrize(
    "item",
    [
        index_item(biz=8),
        index_item(space_uid="other"),
        index_item(is_platform_index=True),
        index_item(platform_index_owner_space_uid="other"),
        index_item(is_group=True),
        {"index_set_id": 11},
    ],
)
def test_uncacheable_targets_keep_live_ownership_checks(log_read, shared_cache, item):
    log_read.catalog.return_value = [item, index_item(12)]
    log_read.execute()
    log_read.execute()
    assert log_read.catalog.call_count == 2
    log_read.second_lookup.assert_not_called()
    assert set(shared_cache.add.call_args.args[1]) == {"12"}


def test_duplicate_or_absent_targets_do_not_create_grants_or_negative_cache(log_read, shared_cache):
    log_read.catalog.side_effect = [[], [index_item(), index_item("11", is_group=True)], [index_item()]]
    for _ in range(2):
        with pytest.raises(PermissionDenied):
            log_read.execute()
    shared_cache.add.assert_not_called()
    log_read.execute()
    shared_cache.add.assert_called_once()
    log_read.query.assert_called_once()


@pytest.mark.parametrize("failure", ["get", "lock", "add", "release"])
def test_cache_failures_never_duplicate_or_skip_source(log_read, shared_cache, failure):
    broken = Mock(side_effect=RuntimeError("cache unavailable"))
    if failure == "release":
        shared_cache.lock = Mock(return_value=SimpleNamespace(acquire=lambda **kwargs: True, release=broken))
    else:
        setattr(shared_cache, failure, broken)
    log_read.execute()
    broken.assert_called_once()
    log_read.catalog.assert_called_once()
    log_read.second_lookup.assert_not_called()
    log_read.query.assert_called_once()


def test_source_failure_releases_lock_and_fails_closed(log_read, shared_cache):
    log_read.catalog.side_effect = [permissions.AuthorizationUnavailable(), [index_item()]]
    with pytest.raises(permissions.AuthorizationUnavailable):
        log_read.execute()
    log_read.query.assert_not_called()
    shared_cache.add.assert_not_called()
    log_read.execute()
    assert log_read.catalog.call_count == 2
    shared_cache.add.assert_called_once()


def test_lock_timeout_does_not_release_another_workers_lock(log_read, shared_cache, monkeypatch):
    lock = Lock()
    shared_cache.lock = lambda key, timeout: lock
    monkeypatch.setattr(log_catalog, "_WAIT_SECONDS", 0)
    with lock:
        log_read.execute()
        assert lock.locked()
    log_read.catalog.assert_called_once()
    shared_cache.add.assert_not_called()


def test_concurrent_cold_reads_share_one_fetch(log_read, shared_cache):
    start = Barrier(8)

    def load(*args):
        time.sleep(0.05)
        return [index_item()]

    fetch = Mock(side_effect=load)

    def read(_):
        start.wait(timeout=5)
        return log_catalog.read_log_index_catalog(log_read.request.user, 7, 11, fetch)

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(read, range(8)))
    assert all(str(items[0]["index_set_id"]) == "11" for items, _ in results)
    assert sum(hit for _, hit in results) == 7
    fetch.assert_called_once()


def test_dispatch_cannot_switch_indices_and_scope_is_cleared_after_failure(log_read, shared_cache, monkeypatch):
    log_read.catalog.return_value = [index_item(), index_item(12)]
    dispatch = dispatcher.dispatch_tool
    monkeypatch.setattr(dispatcher, "dispatch_tool", lambda name, args: dispatch(name, {**args, "index_set_id": 12}))
    with pytest.raises(ValidationError, match="does not belong"):
        log_read.execute()
    log_read.query.assert_not_called()
    log_read.request.native_mcp_tool = "search_logs"
    log_read.second_lookup.return_value = []
    with pytest.raises(ValidationError, match="does not belong"):
        dispatch("search_logs", {"bk_biz_id": "7", "index_set_id": 11})
    log_read.second_lookup.assert_called_once()


def test_probes_and_transcript_reads_do_not_use_native_cache(log_read, shared_cache):
    log_read.execute()
    log_read.catalog.return_value = []
    with pytest.raises(PermissionDenied):
        permissions.permission_state(log_read.tool, log_read.request, 7, {"index_set_id": 11})
    with permissions.log_catalog_read_scope("tenant", "reader", 7):
        for _ in range(2):
            with pytest.raises(PermissionDenied):
                permissions.session_permission_state(log_read.tool, log_read.request, 7, {"index_set_id": 11})
    assert log_read.catalog.call_count == 3
    log_read.query.assert_called_once()


def test_nested_checks_cannot_consume_or_replace_native_snapshot(log_read, shared_cache):
    log_read.execute()
    log_read.catalog.return_value = []
    with permissions.log_catalog_read_scope("tenant", "reader", 7, native_request=log_read.request):
        permissions.permission_state(log_read.tool, log_read.request, 7, {"index_set_id": 11})
        with pytest.raises(PermissionDenied):
            permissions.ensure_log_index_set_permission(log_read.request, 7, 11)
        with pytest.raises(PermissionDenied):
            permissions.session_permission_state(log_read.tool, log_read.request, 7, {"index_set_id": 11})
        assert permissions.native_log_index_for_dispatch(7) == [{"index_set_id": 11}]
    assert log_read.catalog.call_count == 3
    log_read.query.assert_called_once()


def test_remark_permission_uses_live_owner_even_inside_read_scope(log_read, shared_cache):
    log_read.execute()
    log_read.catalog.return_value = [index_item(biz=8)]
    tool = registry.get_tool_registry().get("set_log_clustering_remark")
    with permissions.log_catalog_read_scope("tenant", "reader", 7, native_request=log_read.request):
        with pytest.raises(PermissionDenied, match="associated space"):
            permissions.permission_state(tool, log_read.request, 7, {"index_set_id": 11})
        assert permissions.native_log_index_for_dispatch(7) == []
    assert log_read.catalog.call_count == 2


def test_write_cannot_reuse_read_snapshot(log_read, shared_cache, monkeypatch):
    log_read.execute()
    log_read.catalog.return_value = []
    write = Mock()
    monkeypatch.setattr(dispatcher, "dispatch_tool", write)
    # 复用同一个索引集契约，只改变风险等级，验证写工具不会使用只读快照。
    tool = replace(log_read.tool, risk="mutation")
    with pytest.raises(PermissionDenied, match="not uniquely visible"):
        log_read.execute(tool)
    assert log_read.catalog.call_count == 2
    write.assert_not_called()
