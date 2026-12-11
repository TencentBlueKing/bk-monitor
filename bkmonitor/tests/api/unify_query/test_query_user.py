from concurrent.futures import Future
from types import SimpleNamespace

import pytest

from api.unify_query import query_user
from api.unify_query.query_user import backend_query_batch, get_backend_query_username, get_query_username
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
        assert get_query_username(tenant_id) == f"uid-{tenant_id}"
        with backend_query_batch():
            api.unify_query.query_data_by_promql(bk_biz_ids=[biz_id], **params)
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
    with backend_query_batch():
        api.unify_query.query_data_by_promql(bk_biz_ids=[3], **params)
    headers = transport.call_args.kwargs["headers"]
    assert headers["X-Bk-Tenant-Id"] == "context-only"
    assert "X-Bk-Query-Username" not in headers
    assert lookup.call_count == 2


@pytest.mark.parametrize(
    ("render_tenant", "user_tenant", "cached_username", "expected"),
    [
        ("tenant-a", "tenant-a", "uid-a", "uid-a"),
        ("tenant-a", "tenant-a", None, None),
        ("tenant-a", "tenant-a", TimeoutError(), None),
        ("tenant-b", "tenant-a", "uid-a", None),
        ("tenant-a", "tenant-b", "uid-a", None),
        (None, "tenant-a", "uid-a", None),
    ],
)
def test_grafana_query_uses_only_same_tenant_cached_account(
    settings, mocker, render_tenant, user_tenant, cached_username, expected
):
    settings.ENABLE_MULTI_TENANT_MODE = True
    settings.UNIFY_QUERY_ROUTING_RULES = []
    settings.UNIFY_QUERY_URL = "https://query.example.test/"
    request = SimpleNamespace(user=SimpleNamespace(username="admin", tenant_id=user_tenant))
    if render_tenant:
        request.grafana_query_tenant_id = render_tenant
    mocker.patch("api.unify_query.default.get_request", return_value=request)
    mocker.patch("api.unify_query.default.SpaceApi.get_space_detail", return_value=SimpleNamespace(is_global=False))
    mocker.patch("api.unify_query.default.space_uid_to_bk_tenant_id", return_value="tenant-a")
    cached = mocker.patch.object(user, "get_cached_backend_username", return_value=cached_username)
    if isinstance(cached_username, Exception):
        cached.side_effect = cached_username
    warm = mocker.patch.object(query_user, "_warm_username")
    transport = mocker.patch("api.unify_query.default.requests.request")
    transport.return_value.status_code = 200
    transport.return_value.json.return_value = {"series": []}

    for _ in range(2):
        api.unify_query.query_data_by_promql(bk_biz_ids=[1], promql="up", start="100", end="200", step="100s")
    assert transport.call_count == 2
    headers = transport.call_args.kwargs["headers"]
    assert headers["Bk-Query-Source"] == "username:admin"
    assert headers["X-Bk-Tenant-Id"] == "tenant-a"
    assert headers.get("X-Bk-Query-Username") == expected
    assert cached.call_count == int(render_tenant == user_tenant == "tenant-a")
    assert warm.call_count == int(cached_username is None)


@pytest.mark.parametrize("space_uid", [None, "bkcc__0"])
def test_cross_business_statistics_only_send_a_cached_account_with_its_tenant(space_uid, settings, mocker):
    settings.ENABLE_MULTI_TENANT_MODE = True
    mocker.patch("api.unify_query.default.get_request", return_value=None)
    context_tenant = mocker.patch("api.unify_query.default.get_request_tenant_id", return_value=None)
    mocker.patch("api.unify_query.default.SpaceApi.get_space_detail", return_value=None)
    mocker.patch("api.unify_query.default.space_uid_to_bk_tenant_id", side_effect=ValueError)
    cached = mocker.patch.object(user, "get_cached_backend_username", side_effect={"a": "uid-a", "b": "uid-b"}.get)
    transport = mocker.patch("api.unify_query.default.requests.request")
    transport.return_value.status_code = 200
    transport.return_value.json.return_value = {"series": []}

    def query(tenant):
        api.unify_query.query_data(
            query_list=[],
            metric_merge="A",
            start_time="1",
            end_time="2",
            step="1s",
            down_sample_range="",
            space_uid=space_uid,
            bk_tenant_id=tenant,
        )
        return transport.call_args.kwargs

    original = query("a")
    with backend_query_batch(warm=False):
        for tenant in ("a", "b"):
            sent = query(tenant)
            assert sent["json"] == original["json"]
            assert sent["url"] == original["url"]
            assert sent["headers"] == {
                **original["headers"],
                "X-Bk-Tenant-Id": tenant,
                "X-Bk-Query-Username": f"uid-{tenant}",
            }
        cold = query("cold")
        assert cold["headers"] == {**original["headers"], "X-Bk-Tenant-Id": "cold"}
        assert cold["json"] == original["json"]
        context_tenant.return_value = "other"
        assert "X-Bk-Query-Username" not in query("a")["headers"]
    assert cached.call_count == 3
    assert "X-Bk-Query-Username" not in query("a")["headers"]


def test_ts_does_not_use_a_cached_tenant_that_conflicts_with_the_space(settings, mocker):
    settings.ENABLE_MULTI_TENANT_MODE = True
    mocker.patch("api.unify_query.default.get_request", return_value=None)
    mocker.patch(
        "api.unify_query.default.SpaceApi.get_space_detail",
        return_value=SimpleNamespace(is_global=False, bk_biz_id=1, bk_tenant_id="b"),
    )
    mocker.patch("api.unify_query.default.space_uid_to_bk_tenant_id", return_value="a")
    cached = mocker.patch.object(user, "get_cached_backend_username")
    transport = mocker.patch("api.unify_query.default.requests.request")
    transport.return_value.status_code = 200
    transport.return_value.json.return_value = {"series": []}
    with backend_query_batch():
        api.unify_query.query_data(
            query_list=[],
            metric_merge="A",
            start_time="1",
            end_time="2",
            step="1s",
            down_sample_range="",
            space_uid="bkcc__1",
            bk_tenant_id="a",
        )
    sent = transport.call_args.kwargs
    assert sent["headers"]["X-Bk-Tenant-Id"] == "a"
    assert "X-Bk-Query-Username" not in sent["headers"]
    cached.assert_not_called()


def test_cluster_query_threads_inherit_only_an_active_backend_batch(mocker):
    from api.kubernetes.default import FetchUsageRatio

    resource = FetchUsageRatio()
    mocker.patch.object(resource, "build_graph_unify_query_iterable", return_value=["a", "b"])
    mocker.patch.object(resource, "request_graph_unify_query", side_effect=get_backend_query_username)
    mocker.patch.object(user, "get_cached_backend_username", side_effect=lambda tenant: f"uid-{tenant}")
    with backend_query_batch():
        assert resource.request_performance_data({}) == ["uid-a", "uid-b"]
    assert resource.request_performance_data({}) == [None, None]


def test_cluster_query_threads_only_forward_page_source(settings, mocker):
    from django.utils import timezone

    from api.kubernetes.default import FetchK8sNodePerformanceResource
    from bkmonitor.utils.local import local

    settings.UNIFY_QUERY_ROUTING_RULES = []
    settings.UNIFY_QUERY_URL = "https://query.example.test/"
    request = SimpleNamespace(
        user=SimpleNamespace(username="viewer", tenant_id="tenant-a"),
        META={"HTTP_KEEPCOOKIES": "[namespace]"},
        COOKIES={"namespace": "foo"},
    )
    mocker.patch.object(local, "current_request", None, create=True)
    mocker.patch("api.unify_query.default.SpaceApi.get_space_detail", return_value=SimpleNamespace(is_global=False))
    mocker.patch("api.unify_query.default.space_uid_to_bk_tenant_id", return_value="tenant-a")
    transport = mocker.patch("api.unify_query.default.requests.request")
    transport.return_value.status_code = 200
    transport.return_value.json.return_value = {"series": []}

    resource = FetchK8sNodePerformanceResource()
    params = {"bk_biz_id": 1, "bcs_cluster_id": "test", "start_time": 1700000000, "end_time": 1700000600}
    resource.request_performance_data(params)
    original = {call.kwargs["json"]["promql"]: call.kwargs for call in transport.call_args_list}
    assert len(original) == 5

    transport.reset_mock()
    local.current_request = request
    with timezone.override("America/New_York"):
        resource.request_performance_data(params)
    assert transport.call_count == len(original)
    for call in transport.call_args_list:
        before = original[call.kwargs["json"]["promql"]]
        assert call.kwargs["json"] == before["json"]
        assert call.kwargs["headers"] == {**before["headers"], "Bk-Query-Source": "username:viewer"}
        assert "X-Bk-Query-Username" not in call.kwargs["headers"]


def test_metric_discovery_never_waits_for_account_lookup(settings, lookup, mocker):
    from apm.core.discover.metric.service import ServiceDiscover
    from apm.task.tasks import datasource_discover_handler

    settings.ENABLE_MULTI_TENANT_MODE = True
    settings.UNIFY_QUERY_ROUTING_RULES = []
    settings.UNIFY_QUERY_URL = "https://query.example.test/"
    mocker.patch("api.unify_query.default.get_request", return_value=None)
    mocker.patch("api.unify_query.default.SpaceApi.get_space_detail", return_value=SimpleNamespace(is_global=False))
    mocker.patch("api.unify_query.default.space_uid_to_bk_tenant_id", return_value="tenant-a")
    mocker.patch("apm.task.tasks.DiscoverContainer.list_discovers", return_value=[ServiceDiscover])
    mocker.patch.object(ServiceDiscover, "SPLIT_SECONDS", 200)
    heartbeat = mocker.patch("apm.core.discover.metric.service.TopoNode.touch_heartbeat", return_value=True)
    transport = mocker.patch("api.unify_query.default.requests.request")
    transport.return_value.status_code = 200
    transport.return_value.json.return_value = {"series": []}
    source = SimpleNamespace(bk_biz_id=1, app_name="app", result_table_id="1_apm.app")
    lookup.return_value = [{"bk_username": "uid-b"}]
    assert get_query_username("tenant-b") == "uid-b"
    pending = Future()
    wait = mocker.patch.object(pending, "result", side_effect=AssertionError("unexpected wait"))
    submit = mocker.patch.object(query_user._lookup_executor, "submit", return_value=pending)
    try:
        datasource_discover_handler(source, 10, 100)
        submit.assert_called_once_with(get_query_username, "tenant-a")
        wait.assert_not_called()
        assert transport.call_count == 9
        assert heartbeat.call_count == 6
        assert all("X-Bk-Query-Username" not in call.kwargs["headers"] for call in transport.call_args_list)
        with backend_query_batch():
            assert get_backend_query_username("tenant-b") == "uid-b"
    finally:
        pending.set_result(None)

    # 下一轮第一条查询发出后，模拟后台查号完成。其余查询应立即使用刚缓存的账号。
    lookup.return_value = [{"bk_username": "uid-a"}]
    transport.reset_mock()
    pending = Future()
    submit.return_value = pending

    def send(**kwargs):
        if transport.call_count == 1:
            pending.set_result(get_query_username("tenant-a"))
        return transport.return_value

    transport.side_effect = send
    datasource_discover_handler(source, 10, 700)
    assert submit.call_count == 2
    assert lookup.call_count == 2
    usernames = [call.kwargs["headers"].get("X-Bk-Query-Username") for call in transport.call_args_list]
    assert usernames == [None] + ["uid-a"] * 8


def test_parallel_queries_share_one_attempt_per_tenant(mocker):
    from bkmonitor.utils.thread_backend import ThreadPool

    mocker.patch.object(user, "get_cached_backend_username", return_value=None)
    first, second = Future(), Future()
    submit = mocker.patch.object(query_user._lookup_executor, "submit", side_effect=[first, second])
    try:
        with backend_query_batch(), ThreadPool(2) as pool:
            assert pool.apply_async(get_backend_query_username, ("tenant-a",)).get() is None
            assert get_backend_query_username("tenant-b") is None
            submit.assert_called_once_with(get_query_username, "tenant-a")
            first.set_result(None)
            # A 已尝试过，B 上次遇到槽位忙，本轮仍可补取。
            assert list(pool.imap(get_backend_query_username, ["tenant-a", "tenant-b"])) == [None, None]
            assert submit.call_args_list == [
                mocker.call(get_query_username, "tenant-a"),
                mocker.call(get_query_username, "tenant-b"),
            ]
    finally:
        for future in (first, second):
            if not future.done():
                future.set_result(None)


def test_daemon_command_only_uses_local_accounts_and_restores_context(mocker):
    from apm.management.commands.apm_daemon import Command

    mocker.patch.object(user, "get_cached_backend_username", side_effect={"tenant-a": "uid-a", "tenant-b": None}.get)
    submit = mocker.patch.object(query_user._lookup_executor, "submit")

    def inspect_tasks():
        assert get_backend_query_username("tenant-a") == "uid-a"
        assert get_backend_query_username("tenant-b") is None
        raise RuntimeError("stop inspection")

    mocker.patch("apm.management.commands.apm_daemon.DaemonTaskHandler.get_task_info", side_effect=inspect_tasks)
    with pytest.raises(RuntimeError, match="stop inspection"):
        Command().handle(mode="reload", queue="demo")
    submit.assert_not_called()
    assert get_backend_query_username("tenant-a") is None
