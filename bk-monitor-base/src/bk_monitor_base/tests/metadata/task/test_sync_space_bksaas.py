"""蓝鲸应用空间资源刷新：PaaS 调用失败的应用保留已有登记，只有明确的空结果才写空。

运行真实的集群命名空间接口函数、bulk_request 与刷新任务，只替换 PaaS 客户端、ORM 管理器和 Redis 推送。
"""

import copy
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from bk_monitor_base.infras.third_party_api.bk_paas import api as bk_paas_api
from bk_monitor_base.infras.third_party_api.errors import BkApiError
from bk_monitor_base.metadata.task import sync_space

SHARED = "shared"


class FakeSpaceResourceManager:
    """只保存 dimension_values；filter 返回副本，必须经 bulk_update/bulk_create 才会落库。"""

    def __init__(self, stored: dict[str, list[dict[str, Any]]]) -> None:
        self.stored = stored

    def filter(self, space_type_id: str, space_id__in: Any) -> list[SimpleNamespace]:
        space_ids = set(space_id__in)
        return [
            SimpleNamespace(space_type_id=space_type_id, space_id=space_id, dimension_values=copy.deepcopy(values))
            for space_id, values in self.stored.items()
            if space_id in space_ids
        ]

    def bulk_update(self, objs: list[Any], fields: list[str], batch_size: int | None = None) -> None:
        for obj in objs:
            self.stored[obj.space_id] = copy.deepcopy(obj.dimension_values)

    def bulk_create(self, objs: list[Any], batch_size: int | None = None) -> None:
        for obj in objs:
            self.stored[obj.space_id] = copy.deepcopy(obj.dimension_values)


def registration(cluster_id: str, *namespaces: str) -> list[dict[str, Any]]:
    """刷新任务写入的 dimension_values 形状。"""
    return [{"cluster_id": cluster_id, "namespace": list(namespaces), "cluster_type": SHARED}]


def cluster_answer(cluster_id: str, *namespaces: str) -> list[dict[str, Any]]:
    """PaaS 接口返回的集群命名空间列表形状。"""
    return [{"bcs_cluster_id": cluster_id, "namespace": ns, "environment": "prod"} for ns in namespaces]


def gateway_error() -> BkApiError:
    return BkApiError(module="bk_paas", action="get_app_cluster_namespace", method="GET", url="", message="error")


@pytest.fixture
def refresh_env(monkeypatch: pytest.MonkeyPatch) -> Any:
    """按 {app_code: (已有登记或 None, PaaS 返回或异常)} 准备环境，返回执行刷新的函数及观测对象。"""
    stored: dict[str, list[dict[str, Any]]] = {}
    answers: dict[str, Any] = {}
    spaces: list[SimpleNamespace] = []
    authorize = Mock()
    logger = Mock()

    def fake_client(bk_tenant_id: str, params: dict[str, Any]) -> Any:
        answer = answers[params["app_code"]]
        if isinstance(answer, Exception):
            raise answer
        return copy.deepcopy(answer)

    monkeypatch.setattr(sync_space.settings.blueking, "esb_enabled", True)
    monkeypatch.setattr(bk_paas_api, "get_app_cluster_namespace_client", fake_client)
    monkeypatch.setattr(sync_space.models.Space, "objects", SimpleNamespace(filter=lambda space_type_id: list(spaces)))
    monkeypatch.setattr(sync_space.models.SpaceResource, "objects", FakeSpaceResourceManager(stored))
    monkeypatch.setattr(sync_space, "authorize_paas_space_cluster_data_source", authorize)
    monkeypatch.setattr(sync_space, "SpaceTableIDRedis", Mock())
    monkeypatch.setattr(sync_space, "bulk_handle", Mock())
    monkeypatch.setattr(sync_space, "RedisTools", Mock())
    monkeypatch.setattr(sync_space, "logger", logger)

    def run(apps: dict[str, tuple[list[dict[str, Any]] | None, Any]]) -> None:
        for app_code, (previous, answer) in apps.items():
            spaces.append(SimpleNamespace(space_id=app_code, space_type_id="bksaas", bk_tenant_id="tenant-a"))
            if previous is not None:
                stored[app_code] = previous
            answers[app_code] = answer
        # 跳过分布式锁，直接执行任务本体
        sync_space.refresh_bksaas_space_resouce.__wrapped__()

    return SimpleNamespace(run=run, stored=stored, authorize=authorize, logger=logger)


def _error_log_args(logger: Mock) -> list[tuple[Any, ...]]:
    return [call.args for call in logger.error.call_args_list]


def test_failed_call_keeps_previous_dimension_values(refresh_env: Any) -> None:
    """调用失败的应用保留已有登记且不参与重新授权，同批其他应用照常更新，失败数被记录。"""
    failed_previous = registration("BCS-K8S-00001", "bkapp-failed-app-prod")

    refresh_env.run(
        {
            "failed-app": (failed_previous, gateway_error()),
            "healthy-app": (
                registration("BCS-K8S-00001", "bkapp-healthy-app-stag"),
                cluster_answer("BCS-K8S-00002", "bkapp-healthy-app-prod"),
            ),
        }
    )

    assert refresh_env.stored["failed-app"] == failed_previous
    assert refresh_env.stored["healthy-app"] == registration("BCS-K8S-00002", "bkapp-healthy-app-prod")
    assert refresh_env.authorize.call_args.args[0] == {"healthy-app": {"BCS-K8S-00002"}}
    assert any(1 in args and 2 in args for args in _error_log_args(refresh_env.logger))


def test_explicit_empty_answer_writes_empty(refresh_env: Any) -> None:
    """PaaS 明确返回空列表时写入空登记，不记失败。"""
    refresh_env.run(
        {
            "empty-app": (registration("BCS-K8S-00001", "bkapp-empty-app-prod"), []),
            "healthy-app": (None, cluster_answer("BCS-K8S-00001", "bkapp-healthy-app-prod")),
        }
    )

    assert refresh_env.stored["empty-app"] == []
    assert refresh_env.stored["healthy-app"] == registration("BCS-K8S-00001", "bkapp-healthy-app-prod")
    assert _error_log_args(refresh_env.logger) == []


def test_whole_batch_failure_keeps_every_registration(refresh_env: Any) -> None:
    """整批调用全部失败时任务不中断，所有已有登记保持不变。"""
    previous = {f"app-{index}": registration("BCS-K8S-00001", f"bkapp-app-{index}-prod") for index in range(3)}

    refresh_env.run(
        {app_code: (values, ConnectionError("refused")) for app_code, values in copy.deepcopy(previous).items()}
    )

    assert refresh_env.stored == previous
    assert refresh_env.authorize.call_args.args[0] == {}
    assert any(3 in args for args in _error_log_args(refresh_env.logger))


@pytest.fixture
def gateway_refresh(monkeypatch: pytest.MonkeyPatch, requests_mock: Any) -> Any:
    """通过真实 HTTP 客户端、批量请求、ORM 和推送分组执行刷新，只替换外部服务。"""
    root = "https://gateway.example.test/prod"
    config = sync_space.settings.blueking
    monkeypatch.setattr(config, "esb_enabled", False)
    monkeypatch.setattr(config, "enable_multi_tenancy", True)
    monkeypatch.setattr(
        "bk_monitor_base.infras.third_party_api.api_client.get_tenant_admin_username", Mock(return_value="admin")
    )
    monkeypatch.setattr(config, "paasv3_apigw_base_url", root)
    monkeypatch.setattr(config, "api_configs", {})
    monkeypatch.setattr(sync_space.settings.metadata, "bkpaas_authorized_data_id_list", [3, 4])
    monkeypatch.setattr(sync_space, "cached_cluster_k8s_data_id", lambda: {"a": 1, "b": 2, "c": 3, "pending": 0})
    monkeypatch.setattr(sync_space, "SpaceTableIDRedis", Mock())
    monkeypatch.setattr(sync_space, "RedisTools", Mock())

    def prepare(app: str, answer: Any, existing: tuple[int, ...] = ()) -> None:
        """准备合成的空间、已有授权和网关响应。"""
        space = {"space_type_id": "bksaas", "space_id": app, "bk_tenant_id": "tenant-a"}
        sync_space.models.Space.objects.create(**space, space_name=app)
        if existing:
            sync_space.models.SpaceResource.objects.create(
                **space, resource_type="bksaas", resource_id=app, dimension_values=registration("a", "old")
            )
        for data_id in existing:
            sync_space.models.SpaceDataSource.objects.create(**space, bk_data_id=data_id, from_authorization=True)
        requests_mock.get(f"{root}/system/bkapps/applications/{app}/cluster_namespaces/", json=answer)

    return prepare


@pytest.mark.parametrize(
    ("initial", "clusters", "expected"),
    [
        ((), ["a", "pending"], {1}),
        ((1,), ["a"], {1}),
        ((1,), ["a", "b"], {1, 2}),
        ((1,), ["b"], {2}),
        ((1,), [], set()),
    ],
)
def test_gateway_refresh_grants_and_publishes(
    gateway_refresh: Any, initial: tuple[int, ...], clusters: list[str], expected: set[int]
) -> None:
    """首次同步、无变化、增量、换绑和解绑均应正确落库，重复刷新不重建授权且继续推送路由。"""
    gateway_refresh("app", [cluster_answer(cluster, "ns")[0] for cluster in clusters], initial)
    sources = sync_space.models.SpaceDataSource.objects.filter(space_type_id="bksaas", space_id="app")
    before = dict(sources.values_list("bk_data_id", "pk"))
    sync_space.refresh_bksaas_space_resouce.__wrapped__()
    first = dict(sources.values_list("bk_data_id", "pk"))
    assert set(first) == expected | {3, 4}
    assert all(first[key] == before[key] for key in before.keys() & first.keys())
    assert set(sources.values_list("bk_tenant_id", flat=True)) == {"tenant-a"}
    resource = sync_space.models.SpaceResource.objects.get(space_type_id="bksaas", space_id="app")
    assert resource.bk_tenant_id == "tenant-a"
    assert resource.dimension_values == [registration(cluster, "ns")[0] for cluster in clusters]

    sync_space.refresh_bksaas_space_resouce.__wrapped__()
    assert dict(sources.values_list("bk_data_id", "pk")) == first
    assert sync_space.SpaceTableIDRedis.return_value.push_multi_space_table_ids.call_count == 2
    sync_space.RedisTools.publish.assert_called_with(sync_space.SPACE_TO_RESULT_TABLE_CHANNEL, ["bksaas__app|tenant-a"])


def test_gateway_refresh_isolates_failures_and_preserves_other_sources(gateway_refresh: Any) -> None:
    """失败应用原样保留，成功解绑只撤销集群授权，保留自有、公共和非集群数据源。"""
    gateway_refresh("failed", {"result": False, "data": []}, (1,))
    gateway_refresh("empty", [], (1, 3, 5))
    sources = sync_space.models.SpaceDataSource.objects.filter(space_type_id="bksaas")
    sync_space.models.SpaceDataSource.objects.create(
        space_type_id="bksaas", space_id="empty", bk_data_id=2, bk_tenant_id="tenant-a", from_authorization=False
    )

    sync_space.refresh_bksaas_space_resouce.__wrapped__()

    assert set(sources.filter(space_id="failed").values_list("bk_data_id", flat=True)) == {1}
    assert set(sources.filter(space_id="empty").values_list("bk_data_id", flat=True)) == {2, 3, 4, 5}
    assert sync_space.models.SpaceResource.objects.get(space_id="failed").dimension_values == registration("a", "old")


def test_gateway_grant_failure_rolls_back_only_affected_space(
    gateway_refresh: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """写授权失败要回滚已写的登记和删除，同批其他应用仍可提交。"""
    from django.db import IntegrityError
    from django.db.models import QuerySet

    gateway_refresh("failed", cluster_answer("b", "new"), (1, 3))
    sync_space.models.SpaceDataSource.objects.filter(space_id="failed").update(bk_tenant_id="system")
    gateway_refresh("healthy", cluster_answer("b", "new"), (1,))
    gateway_refresh("unavailable", {"result": False, "data": []}, (1,))
    logger = Mock()
    monkeypatch.setattr(sync_space, "logger", logger)
    bulk_create = QuerySet.bulk_create

    def fail_one(queryset: Any, rows: list[Any], **kwargs: Any) -> Any:
        if rows[0].space_id == "failed":
            raise IntegrityError("grant failed")
        return bulk_create(queryset, rows, **kwargs)

    monkeypatch.setattr(QuerySet, "bulk_create", fail_one)
    sync_space.refresh_bksaas_space_resouce.__wrapped__()

    assert logger.info.call_args.args[1:] == (3, 2)

    sources = sync_space.models.SpaceDataSource.objects.filter(space_type_id="bksaas")
    assert set(sources.filter(space_id="failed").values_list("bk_data_id", "bk_tenant_id")) == {
        (1, "system"),
        (3, "system"),
    }
    assert set(sources.filter(space_id="healthy").values_list("bk_data_id", flat=True)) == {2, 3, 4}
    assert sync_space.models.SpaceResource.objects.get(space_id="failed").dimension_values == registration("a", "old")
    assert sync_space.models.SpaceResource.objects.get(space_id="healthy").dimension_values == registration("b", "new")


@pytest.mark.parametrize("switch", [None, "true", ""])
def test_legacy_refresh_keeps_original_authorization(
    refresh_env: Any, monkeypatch: pytest.MonkeyPatch, switch: str | None
) -> None:
    """开启、未配置或空值时仍按原流程授权，不进入网关同步。"""
    from bk_monitor_base.config.blueking import BlueKingConfig

    monkeypatch.delenv("BKPAAS_ESB_ENABLED", raising=False)
    if switch is not None:
        monkeypatch.setenv("BKPAAS_ESB_ENABLED", switch)
    monkeypatch.setattr(sync_space.settings, "blueking", BlueKingConfig())
    gateway = Mock()
    monkeypatch.setattr(sync_space, "sync_paas_space_resources", gateway)

    refresh_env.run({"app": (None, cluster_answer("a", "ns"))})

    gateway.assert_not_called()
    refresh_env.authorize.assert_called_once_with({"app": {"a"}})
    assert refresh_env.stored["app"] == registration("a", "ns")


def test_gateway_repairs_only_managed_tenants(gateway_refresh: Any) -> None:
    """仅授权租户错误时也要原地纠正，不改空间自有数据源和无关授权。"""
    gateway_refresh("app", cluster_answer("a", "old"), (1, 3, 4, 5))
    sources = sync_space.models.SpaceDataSource.objects.filter(space_id="app")
    sources.update(bk_tenant_id="system")
    sync_space.models.SpaceDataSource.objects.create(
        space_type_id="bksaas", space_id="app", bk_data_id=2, from_authorization=False
    )
    before = dict(sources.values_list("bk_data_id", "pk"))

    sync_space.refresh_bksaas_space_resouce.__wrapped__()

    assert dict(sources.values_list("bk_data_id", "pk")) == before
    assert set(sources.filter(bk_tenant_id="tenant-a").values_list("bk_data_id", flat=True)) == {1, 3, 4}
    assert set(sources.filter(bk_tenant_id="system").values_list("bk_data_id", flat=True)) == {2, 5}


@pytest.mark.parametrize("esb_enabled", [False, True])
def test_paas_create_and_route_tenant(monkeypatch: pytest.MonkeyPatch, esb_enabled: bool) -> None:
    """关闭 ESB 后新建空间和两种路由查询均使用实际租户，原路径保留默认租户。"""
    from bk_monitor_base.metadata.models.space import utils
    from bk_monitor_base.metadata.models.space.space_table_id_redis import SpaceTableIDRedis

    monkeypatch.setattr(sync_space.settings.blueking, "esb_enabled", esb_enabled)
    monkeypatch.setattr(sync_space.settings.blueking, "enable_multi_tenancy", True)
    monkeypatch.setattr(sync_space.settings.metadata, "bkpaas_authorized_data_id_list", [3])
    client = Mock(return_value=cluster_answer("a", "ns"))
    monkeypatch.setattr(bk_paas_api, "get_app_cluster_namespace_client", client)
    sync_space.models.BCSClusterInfo.objects.create(
        cluster_id="a", bk_tenant_id="tenant-a", bk_biz_id=1, port=1, K8sMetricDataID=1
    )
    sync_space.models.DataSourceResultTable.objects.create(
        bk_data_id=1, table_id="cluster.metric", bk_tenant_id="tenant-a"
    )

    utils.create_space("tenant-a", "creator", "app", "bksaas", "app")

    tenant = "system" if esb_enabled else "tenant-a"
    assert client.call_args.kwargs["bk_tenant_id"] == tenant
    assert sync_space.models.SpaceResource.objects.get(space_id="app").bk_tenant_id == tenant
    sources = sync_space.models.SpaceDataSource.objects.filter(space_id="app")
    assert set(sources.values_list("bk_data_id", "bk_tenant_id")) == {(1, tenant), (3, tenant)}
    for tables in (None, ["cluster.metric"]):
        routes = SpaceTableIDRedis()._compose_bksaas_space_cluster_table_ids(
            "bksaas", "app", table_id_list=tables, bk_tenant_id="tenant-a"
        )
        assert set(routes) == (set() if esb_enabled else {"cluster.metric"})
