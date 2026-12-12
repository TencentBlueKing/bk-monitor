"""find_metrics(mode=diagnostic) 专用合成单测：覆盖三路径、实体身份、PromQL、策略快照、预算、24h分段与权限边界。"""

from types import SimpleNamespace

import promql_parser
import pytest
import yaml
from jsonschema import Draft7Validator
from rest_framework.exceptions import PermissionDenied, ValidationError

from bkmonitor.models.metric_list_cache import MetricListCache
from kernel_api.resource import metric_find_diagnostic as diag
from kernel_api.resource import resource_find
from kernel_api.unified_mcp import registry as mcp_registry
from kernel_api.unified_mcp.permissions import AuthorizationUnavailable
from metadata.models import TimeSeriesGroup


def _patch_catalog_runtime(mocker, tenant_id: str = "system"):
    from monitor_web.strategies.resources import v2

    mocker.patch.object(resource_find, "get_request_tenant_id", return_value=tenant_id)
    mocker.patch.object(diag, "get_request_tenant_id", return_value=tenant_id)
    mocker.patch.object(v2, "bk_biz_id_to_bk_tenant_id", return_value=tenant_id)
    mocker.patch.object(v2, "get_process_extra_dimensions", return_value={})
    mocker.patch.object(v2, "is_ipv6_biz", return_value=False)
    mocker.patch.object(v2.GetMetricListV2Resource, "get_metric_remarks", return_value=[])


def _seed_metric(
    *,
    bk_biz_id: int = 2,
    data_source_label: str = "bk_monitor",
    result_table_id: str = "system.cpu_summary",
    result_table_name: str = "CPU",
    metric_field: str = "usage",
    metric_field_name: str = "CPU使用率",
    dimensions: list[str] | tuple[str, ...] = ("bk_target_ip", "bk_target_cloud_id"),
    default_dimensions: list[str] | tuple[str, ...] = (),
    unit: str = "percent",
    description: str = "",
    data_label: str = "",
    related_name: str = "",
    use_frequency: int = 10,
    bk_tenant_id: str = "system",
):
    return MetricListCache.objects.create(
        bk_tenant_id=bk_tenant_id,
        bk_biz_id=bk_biz_id,
        data_source_label=data_source_label,
        data_type_label="time_series",
        result_table_id=result_table_id,
        result_table_name=result_table_name,
        result_table_label="os",
        metric_field=metric_field,
        metric_field_name=metric_field_name,
        unit=unit,
        description=description,
        data_label=data_label,
        related_name=related_name,
        dimensions=[{"id": d, "name": d} for d in dimensions],
        default_dimensions=list(default_dimensions),
        default_condition=[],
        collect_config_ids=[],
        data_target="host_target",
        use_frequency=use_frequency,
    )


def _synthetic_alert(
    *,
    alert_id: str = "alert-101",
    alert_name: str = "synthetic alert",
    strategy_id: str = "501",
    begin_time: int = 1_800_000_000,
    end_time: int | None = 1_800_003_600,
    target_type: str = "",
    target: str = "",
    ip: str | None = None,
    bk_cloud_id: str | int | None = None,
    bk_host_id: str | int | None = None,
    event_metrics: list[str] | None = None,
    event_tags: list[dict] | None = None,
    dimensions: list[dict] | None = None,
    strategy: dict | None = None,
    bk_biz_id: int = 2,
):
    event = SimpleNamespace(
        bk_biz_id=bk_biz_id,
        target_type=target_type,
        target=target,
        ip=ip,
        ipv6=None,
        bk_cloud_id=bk_cloud_id,
        bk_host_id=bk_host_id,
        bk_service_instance_id=None,
        metric=list(event_metrics or []),
        tags=list(event_tags or []),
        extra_info={},
    )
    return SimpleNamespace(
        id=alert_id,
        alert_name=alert_name,
        strategy_id=strategy_id,
        begin_time=begin_time,
        end_time=end_time,
        dimensions=list(dimensions or []),
        event=event,
        strategy=strategy or {},
    )


def _assert_valid_promql(expr: str) -> None:
    parsed = promql_parser.parse(expr)
    assert parsed is not None


def test_legacy_mode_contract_unchanged_and_diagnostic_requires_input(mocker):
    item = {
        "data_source_label": "custom",
        "result_table_id": "2_demo.__default__",
        "metric_field": "requests_total",
        "promql_metric": "custom:2_demo:__default__:requests_total",
        "dimensions": [{"id": "service_name", "name": "service_name"}],
        "default_dimensions": [],
        "metric_id": "custom.2_demo.__default__.requests_total",
    }
    mocker.patch.object(resource_find.FindMetricsResource, "_search", return_value=([item], 1))

    res = resource_find.FindMetricsResource().request(bk_biz_id=2, keyword="requests")
    assert set(res.keys()) == {"total", "page", "page_size", "metrics"}
    assert res["total"] == 1
    assert res["metrics"][0]["metric_field"] == "requests_total"

    res_explicit = resource_find.FindMetricsResource().request(bk_biz_id=2, keyword="requests", mode="legacy")
    assert res_explicit == res

    with pytest.raises(ValidationError):
        resource_find.FindMetricsResource().request(bk_biz_id=2, mode="diagnostic")


def test_permission_denied_and_iam_unavailable_fail_closed_without_leakage(mocker):
    ensure_alert = mocker.patch.object(resource_find, "ensure_alert_belongs_to_biz")
    permission = mocker.patch.object(resource_find, "Permission").return_value

    # 1. 明确拒绝 USING_ALARM_MCP，回退 VIEW_EVENT 也拒绝 -> 抛出 PermissionDenied，绝不读取告警
    permission.is_allowed.side_effect = [False, False]
    with pytest.raises(PermissionDenied):
        resource_find.FindMetricsResource().request(bk_biz_id=2, alert_id="secret-alert", mode="diagnostic")
    ensure_alert.assert_not_called()
    assert [c.args[0].id for c in permission.is_allowed.call_args_list] == ["using_alarm_mcp", "view_event_v2"]

    # 2. IAM 服务异常（超时/不可用）-> 直接 503 AuthorizationUnavailable，禁止回退 VIEW_EVENT
    permission.is_allowed.reset_mock(side_effect=True)
    permission.is_allowed.side_effect = TimeoutError("iam timeout")
    with pytest.raises(AuthorizationUnavailable):
        resource_find.FindMetricsResource().request(bk_biz_id=2, alert_id="secret-alert", mode="diagnostic")
    ensure_alert.assert_not_called()
    assert [c.args[0].id for c in permission.is_allowed.call_args_list] == ["using_alarm_mcp"]

    # 3. IAM 返回非布尔值 -> 严格失败关闭
    permission.is_allowed.reset_mock(side_effect=True)
    permission.is_allowed.return_value = "allow"
    with pytest.raises(AuthorizationUnavailable):
        resource_find.FindMetricsResource().request(bk_biz_id=2, alert_id="secret-alert", mode="diagnostic")
    ensure_alert.assert_not_called()

    # 4. USING_ALARM_MCP 明确 False，但兜底 VIEW_EVENT 期间 IAM 故障 -> 503
    permission.is_allowed.reset_mock(side_effect=True)
    permission.is_allowed.side_effect = [False, RuntimeError("iam 502")]
    with pytest.raises(AuthorizationUnavailable):
        resource_find.FindMetricsResource().request(bk_biz_id=2, alert_id="secret-alert", mode="diagnostic")
    ensure_alert.assert_not_called()


@pytest.mark.django_db(databases="__all__")
def test_path1_host_alert_only_discovers_non_trigger_metrics_without_probing(mocker):
    _patch_catalog_runtime(mocker)
    mocker.patch.object(resource_find, "Permission").return_value.is_allowed.return_value = True

    _seed_metric(bk_biz_id=0, result_table_id="system.cpu_summary", metric_field="usage", metric_field_name="CPU使用率")
    _seed_metric(bk_biz_id=0, result_table_id="system.mem", metric_field="pct_used", metric_field_name="内存使用率")
    _seed_metric(bk_biz_id=0, result_table_id="system.load", metric_field="load5", metric_field_name="5分钟负载")
    # 同表业务/自定义指标（带主机身份维度与 bk_data_id）
    _seed_metric(
        bk_biz_id=2,
        data_source_label="custom",
        result_table_id="2_app_runtime.__default__",
        metric_field="gc_pause_seconds_total",
        metric_field_name="GC停顿总耗时",
        dimensions=("bk_target_ip", "bk_target_cloud_id", "bk_data_id"),
    )
    # 缺少云区域维度的不完整主机指标 -> 绝不可绑定为主机实体指标
    _seed_metric(
        bk_biz_id=2,
        data_source_label="custom",
        result_table_id="2_app_runtime.__default__",
        metric_field="ip_only_metric",
        dimensions=("bk_target_ip",),
    )

    alert = _synthetic_alert(
        target_type="HOST",
        ip="host-1",
        bk_cloud_id=0,
        event_metrics=["bk_monitor.system.cpu_summary.usage"],
        event_tags=[{"key": "bk_data_id", "value": "1500099"}],
        strategy={
            "items": [
                {
                    "query_configs": [
                        {
                            "data_source_label": "bk_monitor",
                            "data_type_label": "time_series",
                            "result_table_id": "system.cpu_summary",
                            "metric_field": "usage",
                        }
                    ]
                },
                {
                    "query_configs": [
                        {
                            "data_source_label": "custom",
                            "data_type_label": "time_series",
                            "result_table_id": "2_app_runtime.__default__",
                            "metric_field": "other_trigger_missing",
                        }
                    ]
                },
            ]
        },
    )
    mocker.patch.object(resource_find, "ensure_alert_belongs_to_biz", return_value=alert)

    # 确认不会触发任何主动曲线探测
    from kernel_api.resource import mcp_metrics_query

    probe_spy = mocker.spy(mcp_metrics_query, "execute_range_query")

    res = resource_find.FindMetricsResource().request(bk_biz_id=2, alert_id="alert-101", mode="diagnostic")

    probe_spy.assert_not_called()
    assert res["mode"] == "diagnostic"
    assert res["branch"] == "alert_only"
    assert res["active_probe_executed"] is False
    assert res["probe_status"] == "not_probed"
    assert res["entity_resolution"]["status"] == "resolved"
    assert res["entity_resolution"]["selected_entity_ref"] == "host:ip=host-1,cloud=0"

    # 触发指标
    trigger_fields = [c["metric_field"] for c in res["trigger_metrics"]["items"]]
    assert trigger_fields == ["usage"]

    # 不预给指标名即可发现同主机非触发系统指标 + 关联表业务指标，且排除触发指标和不完整维度指标
    obj_items = res["alert_object_metrics"]["items"]
    obj_fields = [c["metric_field"] for c in obj_items]
    assert "pct_used" in obj_fields
    assert "load5" in obj_fields
    assert "gc_pause_seconds_total" in obj_fields
    assert "usage" not in obj_fields
    assert "ip_only_metric" not in obj_fields

    # 系统指标与关联表业务指标分别注明来源
    by_field = {c["metric_field"]: c for c in obj_items}
    assert by_field["pct_used"]["source"] == "builtin_entity_catalog"
    assert by_field["pct_used"]["category"] == "system"
    assert by_field["pct_used"]["verification_status"] == "catalog_entity_bound"
    assert by_field["gc_pause_seconds_total"]["source"] == "related_table_catalog"
    assert by_field["gc_pause_seconds_total"]["category"] == "business"
    # bk_data_id 作为数据源维度被保留在 selector 与 by(...) 中
    assert by_field["gc_pause_seconds_total"]["applied_labels"]["bk_data_id"] == "1500099"

    # 校验所有生成的 PromQL 合法且带完整主机身份
    for item in [*res["trigger_metrics"]["items"], *obj_items]:
        assert len(item["templates"]) == 1  # 默认仅返回 1 条最相关模板
        assert item["available_template_count"] >= 2
        promql_str = item["templates"][0]["promql"]
        _assert_valid_promql(promql_str)
        assert 'bk_target_ip="host-1"' in promql_str
        assert 'bk_target_cloud_id="0"' in promql_str
        assert item["templates"][0]["entity_scoped"] is True


@pytest.mark.django_db(databases="__all__")
def test_path1_pod_and_pure_log_alerts_discover_entity_metrics(mocker):
    _patch_catalog_runtime(mocker)
    mocker.patch.object(resource_find, "Permission").return_value.is_allowed.return_value = True

    _seed_metric(
        bk_biz_id=0,
        result_table_id="bcs_container.k8s",
        metric_field="container_memory_working_set_bytes",
        dimensions=("bcs_cluster_id", "namespace", "pod_name"),
        unit="bytes",
    )
    _seed_metric(
        bk_biz_id=0,
        result_table_id="bcs_container.k8s",
        metric_field="container_cpu_usage_seconds_total",
        dimensions=("bcs_cluster_id", "namespace", "pod"),
        unit="s",
    )
    _seed_metric(bk_biz_id=0, result_table_id="system.mem", metric_field="pct_used")

    # 1. Pod 状态告警（使用 pod_name）：按各指标真实目录维度匹配 pod_name 或 pod
    pod_alert = _synthetic_alert(
        target_type="K8S-POD",
        target="worker-0",
        event_metrics=["MAX(kube_pod_status_phase)"],
        dimensions=[
            {"key": "tags.bcs_cluster_id", "value": "BCS-K8S-00001"},
            {"key": "tags.namespace", "value": "ns-alpha"},
            {"key": "tags.pod_name", "value": "worker-0"},
        ],
        strategy={"items": [{"query_configs": [{"promql": 'max(kube_pod_status_phase{phase!="Running"})'}]}]},
    )
    mocker.patch.object(resource_find, "ensure_alert_belongs_to_biz", return_value=pod_alert)
    res = resource_find.FindMetricsResource().request(
        bk_biz_id=2, alert_id="pod-1", mode="diagnostic", include_all_templates=True
    )

    assert res["entities"][0]["entity_type"] == "k8s_pod"
    assert any("UID" in note for note in res["entities"][0]["identity_notes"])
    by_field = {c["metric_field"]: c for c in res["alert_object_metrics"]["items"]}
    assert "container_memory_working_set_bytes" in by_field
    assert "container_cpu_usage_seconds_total" in by_field
    # 第一个指标目录只有 pod_name，第二个目录只有 pod -> 按目录核验别名
    mem_promql = by_field["container_memory_working_set_bytes"]["templates"][0]["promql"]
    cpu_promql = by_field["container_cpu_usage_seconds_total"]["templates"][0]["promql"]
    _assert_valid_promql(mem_promql)
    _assert_valid_promql(cpu_promql)
    assert 'pod_name="worker-0"' in mem_promql
    assert 'bcs_cluster_id="BCS-K8S-00001"' in mem_promql
    assert 'namespace="ns-alpha"' in mem_promql
    assert 'pod="worker-0"' in cpu_promql
    assert len(by_field["container_memory_working_set_bytes"]["templates"]) == 3  # include_all_templates=True

    # 2. 纯日志告警（无触发时序指标），只要有完整主机实体仍能发现对象指标
    log_alert = _synthetic_alert(
        target_type="HOST",
        ip="host-9",
        bk_cloud_id="1",
        event_metrics=[],
        strategy={"items": [{"query_configs": [{"data_source_label": "bk_log_search", "data_type_label": "log"}]}]},
    )
    mocker.patch.object(resource_find, "ensure_alert_belongs_to_biz", return_value=log_alert)
    res_log = resource_find.FindMetricsResource().request(bk_biz_id=2, alert_id="log-1", mode="diagnostic")
    assert res_log["trigger_metrics"]["items"] == []
    assert [c["metric_field"] for c in res_log["alert_object_metrics"]["items"]] == ["pct_used"]


@pytest.mark.django_db(databases="__all__")
def test_identity_strictness_missing_cloud_ambiguous_entities_and_non_pod_types(mocker):
    _patch_catalog_runtime(mocker)
    mocker.patch.object(resource_find, "Permission").return_value.is_allowed.return_value = True
    _seed_metric(bk_biz_id=0, result_table_id="system.cpu_summary", metric_field="usage")
    _seed_metric(bk_biz_id=0, result_table_id="system.mem", metric_field="pct_used")
    _seed_metric(
        bk_biz_id=0,
        result_table_id="bcs_container.k8s",
        metric_field="container_memory_working_set_bytes",
        dimensions=("bcs_cluster_id", "namespace", "pod"),
    )

    # 1. 缺失云区域 ID -> 绝不补 0，绝不生成实体 PromQL
    no_cloud_alert = _synthetic_alert(
        target_type="HOST",
        ip="host-5",
        bk_cloud_id=None,
        event_metrics=["bk_monitor.system.cpu_summary.usage"],
    )
    mocker.patch.object(resource_find, "ensure_alert_belongs_to_biz", return_value=no_cloud_alert)
    res = resource_find.FindMetricsResource().request(bk_biz_id=2, alert_id="h-nocloud", mode="diagnostic")
    assert res["status"] == "incomplete_entity"
    assert res["entity_resolution"]["status"] == "incomplete"
    assert "bk_target_cloud_id" in res["entity_resolution"]["missing_keys"]
    assert res["alert_object_metrics"]["items"] == []
    assert res["trigger_metrics"]["items"][0]["templates"] == []

    # 2. Pod 缺失 bcs_cluster_id（空字符串视同缺失）
    no_cluster_pod = _synthetic_alert(
        target_type="K8S-POD",
        dimensions=[
            {"key": "tags.bcs_cluster_id", "value": ""},
            {"key": "tags.namespace", "value": "ns-a"},
            {"key": "tags.pod", "value": "web-0"},
        ],
    )
    mocker.patch.object(resource_find, "ensure_alert_belongs_to_biz", return_value=no_cluster_pod)
    res_pod = resource_find.FindMetricsResource().request(bk_biz_id=2, alert_id="p-nocluster", mode="diagnostic")
    assert res_pod["entity_resolution"]["status"] == "incomplete"
    assert res_pod["entity_resolution"]["missing_keys"] == ["bcs_cluster_id"]
    assert res_pod["alert_object_metrics"]["items"] == []

    # 3. 同名 Pod 出现在不同集群（多实体歧义）-> 绝不猜第一个；传 entity_ref 后才绑定
    multi_pod = _synthetic_alert(
        target_type="K8S-POD",
        event_tags=[
            {"key": "bcs_cluster_id", "value": "BCS-K8S-00001"},
            {"key": "namespace", "value": "ns-a"},
            {"key": "pod", "value": "web-0"},
        ],
        dimensions=[{"key": "tags.bcs_cluster_id", "value": "BCS-K8S-00002"}],
    )
    mocker.patch.object(resource_find, "ensure_alert_belongs_to_biz", return_value=multi_pod)
    res_ambig = resource_find.FindMetricsResource().request(bk_biz_id=2, alert_id="p-ambig", mode="diagnostic")
    assert res_ambig["status"] == "entity_selection_required"
    assert res_ambig["entity_resolution"]["status"] == "ambiguous"
    assert len(res_ambig["entities"]) == 2
    assert res_ambig["alert_object_metrics"]["items"] == []

    chosen_ref = "k8s_pod:cluster=BCS-K8S-00002,ns=ns-a,pod=web-0"
    res_chosen = resource_find.FindMetricsResource().request(
        bk_biz_id=2, alert_id="p-ambig", mode="diagnostic", entity_ref=chosen_ref
    )
    assert res_chosen["entity_resolution"]["selected_entity_ref"] == chosen_ref
    assert 'bcs_cluster_id="BCS-K8S-00002"' in res_chosen["alert_object_metrics"]["items"][0]["templates"][0]["promql"]

    # 4. Node / Workload / APM Service 绝不当成 Pod；纯共享维度(topic/app_name)绝不当成主机或 Pod
    for ttype, dims, expected_etype in (
        ("K8S-NODE", [{"key": "tags.bcs_cluster_id", "value": "c1"}, {"key": "tags.node", "value": "n1"}], "k8s_node"),
        (
            "K8S-WORKLOAD",
            [
                {"key": "tags.bcs_cluster_id", "value": "c1"},
                {"key": "tags.namespace", "value": "ns"},
                {"key": "tags.workload_name", "value": "deploy-a"},
            ],
            "k8s_workload",
        ),
        ("APM-SERVICE", [], "apm_service"),
    ):
        a = _synthetic_alert(
            target_type=ttype,
            target="app1:svc1" if ttype == "APM-SERVICE" else "",
            dimensions=dims,
        )
        extracted = diag.extract_alert_entities(a)
        assert extracted["entities"][0]["entity_type"] == expected_etype
        assert extracted["entities"][0]["entity_type"] != "k8s_pod"

    shared_only = _synthetic_alert(
        dimensions=[{"key": "tags.topic", "value": "orders"}, {"key": "tags.app_name", "value": "shop"}]
    )
    ext_shared = diag.extract_alert_entities(shared_only)
    selected, resolution = diag.resolve_selected_entity(ext_shared)
    assert selected is None
    assert resolution["status"] == "shared_dimensions_only"
    assert ext_shared["shared_dimensions"] == {"app_name": "shop", "topic": "orders"}


@pytest.mark.django_db(databases="__all__")
def test_path2_multi_term_cross_field_synonyms_and_business_vs_entity_scope(mocker):
    _patch_catalog_runtime(mocker)
    mocker.patch.object(resource_find, "Permission").return_value.is_allowed.return_value = True

    # 跨字段命中：table 含 kafka，description 含 lag，且仅含 topic（无 Pod 身份维度）
    _seed_metric(
        bk_biz_id=2,
        data_source_label="custom",
        result_table_id="2_kafka_cluster.__default__",
        metric_field="consumer_offset_gap",
        metric_field_name="消费偏移差",
        description="Kafka consumer lag count by topic",
        dimensions=("topic", "consumer_group"),
        unit="short",
    )
    # 带连字符的表名 + 直方图 + Pod 身份维度（直接命中 kafka + latency）
    _seed_metric(
        bk_biz_id=2,
        data_source_label="custom",
        result_table_id="2_kafka-svc.__default__",
        metric_field="kafka_produce_latency_bucket",
        metric_field_name="生产延迟直方图",
        description="Kafka produce latency seconds",
        dimensions=("bcs_cluster_id", "namespace", "pod", "le"),
        unit="s",
    )
    # 业务 3 指标（跨业务隔离，绝不可被业务 2 召回）
    _seed_metric(
        bk_biz_id=3,
        data_source_label="custom",
        result_table_id="3_kafka.__default__",
        metric_field="kafka_consumer_lag_total",
        dimensions=("topic",),
    )

    pod_alert = _synthetic_alert(
        target_type="K8S-POD",
        dimensions=[
            {"key": "tags.bcs_cluster_id", "value": "BCS-K8S-00001"},
            {"key": "tags.namespace", "value": "ns-msg"},
            {"key": "tags.pod", "value": "consumer-0"},
            {"key": "tags.topic", "value": "orders"},
        ],
    )
    mocker.patch.object(resource_find, "ensure_alert_belongs_to_biz", return_value=pod_alert)

    # 1. 多词跨字段 "kafka lag"：召回 description 里的 lag，且标注为共享维度/非 Pod 实体，不伪造实体模板
    res_lag = resource_find.FindMetricsResource().request(
        bk_biz_id=2, alert_id="a-pod", keyword="kafka lag", mode="diagnostic"
    )
    assert res_lag["branch"] == "keyword_search"
    items_lag = res_lag["keyword_matches"]["items"]
    assert items_lag[0]["metric_field"] == "consumer_offset_gap"
    assert items_lag[0]["match_info"]["match_type"] == "all_terms"
    assert "description" in items_lag[0]["match_info"]["matched_fields"]["lag"]
    assert items_lag[0]["scope"] == "shared_dimension"
    assert items_lag[0]["entity_ref"] is None
    assert items_lag[0]["templates"] == []
    assert items_lag[0]["verification_status"] == "catalog_only"
    assert set(items_lag[0]["missing_labels"]) == {"bcs_cluster_id", "namespace", "pod|pod_name"}

    # 2. "kafka latency"：直接命中直方图排第一（带 __name__ 选择器与 le+实体维度），同义扩展 lag 排第二且带语义提醒
    res_lat = resource_find.FindMetricsResource().request(
        bk_biz_id=2, alert_id="a-pod", keyword="kafka latency", mode="diagnostic"
    )
    items_lat = res_lat["keyword_matches"]["items"]
    assert [c["metric_field"] for c in items_lat[:2]] == ["kafka_produce_latency_bucket", "consumer_offset_gap"]
    hist_tpl = items_lat[0]["templates"][0]["promql"]
    _assert_valid_promql(hist_tpl)
    assert '__name__="custom:2_kafka-svc:__default__:kafka_produce_latency_bucket"' in hist_tpl
    assert "sum by (le, bcs_cluster_id, namespace, pod)" in hist_tpl
    assert items_lat[1]["match_info"]["match_type"] == "synonym_expanded"
    assert "消息积压" in items_lat[1]["match_info"]["synonym_expansions"][0]["semantic_note"]

    # 3. 超过 4 词截断
    res_many = resource_find.FindMetricsResource().request(
        bk_biz_id=2, alert_id="a-pod", keyword="kafka lag one two three", mode="diagnostic"
    )
    assert res_many["query_meta"]["keyword_truncated"] is True
    assert len(res_many["query_meta"]["terms"]) == 4

    # 4. data_source_label 不可放宽
    res_ds = resource_find.FindMetricsResource().request(
        bk_biz_id=2,
        alert_id="a-pod",
        keyword="kafka lag",
        data_source_label=["bk_monitor"],
        mode="diagnostic",
    )
    assert res_ds["keyword_matches"]["items"] == []


@pytest.mark.django_db(databases="__all__")
def test_path3_table_scoped_filtering_and_unknown_or_empty_tables(mocker):
    _patch_catalog_runtime(mocker)
    mocker.patch.object(resource_find, "Permission").return_value.is_allowed.return_value = True

    _seed_metric(
        bk_biz_id=2,
        data_source_label="custom",
        result_table_id="2_orders.__default__",
        metric_field="orders_created_total",
        description="created orders counter",
        dimensions=("bk_target_ip", "bk_target_cloud_id"),
    )
    _seed_metric(
        bk_biz_id=2,
        data_source_label="custom",
        result_table_id="2_orders.__default__",
        metric_field="orders_failed_total",
        description="failed orders counter",
        dimensions=("bk_target_ip", "bk_target_cloud_id"),
    )
    # 其他表也有 orders 指标 -> 三参数同传时绝不能泄露到表内过滤结果
    _seed_metric(
        bk_biz_id=2,
        data_source_label="custom",
        result_table_id="2_other.__default__",
        metric_field="orders_failed_total",
        dimensions=("bk_target_ip", "bk_target_cloud_id"),
    )
    # 业务 3 的私有表 -> 业务 2 查该表应报 unknown_or_inaccessible_table，不泄露结构
    _seed_metric(
        bk_biz_id=3,
        data_source_label="custom",
        result_table_id="3_private.__default__",
        metric_field="secret_metric",
        dimensions=("bk_target_ip",),
    )
    # 已知空表（属于业务 2 的 TimeSeriesGroup，但 MetricListCache 中无指标）
    TimeSeriesGroup.objects.create(
        bk_tenant_id="system",
        bk_biz_id=2,
        bk_data_id=20001,
        time_series_group_name="empty_group",
        table_id="2_empty_known.__default__",
        label="other_rt",
        is_delete=False,
    )

    host_alert = _synthetic_alert(target_type="HOST", ip="host-1", bk_cloud_id="0")
    mocker.patch.object(resource_find, "ensure_alert_belongs_to_biz", return_value=host_alert)

    # 1. alert_id + table_id + keyword 三参数同传 -> 严格表内过滤，不并行扫全局
    res = resource_find.FindMetricsResource().request(
        bk_biz_id=2,
        alert_id="a1",
        table_id="2_orders.__default__",
        keyword="failed",
        mode="diagnostic",
    )
    assert res["branch"] == "table_filter"
    assert res["table_metrics"]["table_status"] == "ok"
    assert [c["metric_field"] for c in res["table_metrics"]["items"]] == ["orders_failed_total"]
    assert res["keyword_matches"]["items"] == []
    assert res["alert_object_metrics"]["items"] == []

    # 2. 表内无关键词命中
    res_nomatch = resource_find.FindMetricsResource().request(
        bk_biz_id=2, table_id="2_orders.__default__", keyword="nonexistent", mode="diagnostic"
    )
    assert res_nomatch["table_metrics"]["table_status"] == "no_keyword_match_in_table"
    assert res_nomatch["table_metrics"]["items"] == []

    # 3. 已知空表
    res_empty = resource_find.FindMetricsResource().request(
        bk_biz_id=2, table_id="2_empty_known.__default__", mode="diagnostic"
    )
    assert res_empty["table_metrics"]["table_status"] == "known_empty_table"
    assert res_empty["table_metrics"]["items"] == []

    # 4. 跨业务表或未知表 -> 不返回表结构
    res_other_biz = resource_find.FindMetricsResource().request(
        bk_biz_id=2, table_id="3_private.__default__", mode="diagnostic"
    )
    assert res_other_biz["status"] == "unknown_table"
    assert res_other_biz["table_metrics"]["table_status"] == "unknown_or_inaccessible_table"
    assert res_other_biz["table_metrics"]["items"] == []


@pytest.mark.django_db(databases="__all__")
def test_strategy_snapshot_all_items_promql_ast_unparsed_and_apm_mapping(mocker):
    _patch_catalog_runtime(mocker)
    mocker.patch.object(resource_find, "Permission").return_value.is_allowed.return_value = True

    _seed_metric(
        bk_biz_id=2,
        data_source_label="custom",
        result_table_id="2_bkapm_metric_demo.__default__",
        metric_field="bk_apm_count",
        dimensions=("service_name",),
    )

    # 模拟权威 APM Application 映射（绝不靠字符串前缀改写）
    from apm_web.models import Application

    mock_qs = mocker.MagicMock()
    mock_qs.filter.return_value.values.return_value.__getitem__.return_value = [
        {
            "app_name": "demo",
            "trace_result_table_id": "2_bkapm.trace_demo",
            "metric_result_table_id": "2_bkapm_metric_demo.__default__",
        }
    ]
    mocker.patch.object(Application.objects, "filter", return_value=mock_qs)

    alert = _synthetic_alert(
        target_type="APM-SERVICE",
        target="demo:order-api",
        strategy={
            "items": [
                {
                    "query_configs": [
                        {
                            "data_source_label": "prometheus",
                            "data_type_label": "time_series",
                            "promql": (
                                "sum by (service_name) (rate(custom:2_bkapm_metric_demo:__default__:bk_apm_count"
                                '{status!="ok"}[5m])) / sum by (service_name) (rate(other_metric[5m]))'
                            ),
                        },
                        {
                            "data_source_label": "bk_apm",
                            "data_type_label": "log",
                            "result_table_id": "2_bkapm.trace_demo",
                        },
                    ]
                },
                {
                    "query_configs": [
                        {
                            "data_source_label": "prometheus",
                            "data_type_label": "time_series",
                            # 蓝鲸点号扩展语法无法被标准 promql_parser 解析 -> 必须标 unparsed 且禁止正则猜表
                            "promql": 'bkmonitor:system.cpu_summary:usage{bk_target_ip="host-1"}',
                        },
                        {
                            "data_source_label": "prometheus",
                            "data_type_label": "time_series",
                            # 重复公式应去重
                            "promql": 'bkmonitor:system.cpu_summary:usage{bk_target_ip="host-1"}',
                        },
                    ]
                },
            ]
        },
    )
    mocker.patch.object(resource_find, "ensure_alert_belongs_to_biz", return_value=alert)

    res = resource_find.FindMetricsResource().request(bk_biz_id=2, alert_id="apm-1", mode="diagnostic")

    assert len(res["strategy_promqls"]) == 2
    parsed_entry, unparsed_entry = res["strategy_promqls"]
    assert parsed_entry["parse_status"] == "parsed"
    assert parsed_entry["item_index"] == 0
    assert parsed_entry["compound_semantics"]["has_binary_expr"] is True
    assert parsed_entry["compound_semantics"]["has_aggregation"] is True
    assert "rate" in parsed_entry["compound_semantics"]["functions"]
    assert parsed_entry["selectors"][0]["matchers"] == [{"name": "status", "op": "!=", "value": "ok"}]

    assert unparsed_entry["parse_status"] == "unparsed"
    assert unparsed_entry["item_index"] == 1
    assert unparsed_entry["selectors"] == []

    # related_tables 仅包含经过目录/权威映射确认的表，绝不含从 unparsed PromQL 正则猜出的 system.cpu_summary
    rt_map = {t["table_id"]: t for t in res["related_tables"]}
    assert "2_bkapm_metric_demo.__default__" in rt_map
    assert rt_map["2_bkapm_metric_demo.__default__"]["catalog_exists"] is True
    assert "apm_authoritative_mapping" in rt_map["2_bkapm_metric_demo.__default__"]["sources"]
    assert "system.cpu_summary" not in rt_map


def test_fault_window_24h_segmentation_priority_step_and_rate_window():
    begin = 1_800_000_000
    # 5 天持续告警
    now = begin + 5 * 86400

    page1 = diag.build_fault_window_plan(begin, None, now=now, window_page=1)
    aw1 = page1["analysis_window"]
    assert aw1["start_time"] == begin - 1800
    assert aw1["end_time"] == now
    assert aw1["is_ongoing"] is True
    assert aw1["exceeds_single_query_limit"] is True
    assert aw1["total_segments"] == 6  # 5 天 + 30 分钟
    assert aw1["has_more"] is True
    assert aw1["next_window_page"] == 2
    assert [s["priority"] for s in aw1["segments"]] == ["onset", "latest"]
    for seg in aw1["segments"]:
        assert seg["duration_seconds"] <= 86400
        # 24h / 120 = 720s -> 向上取支持粒度 15m (900s)；rate_window 单独计算 >= 2*step
        if seg["duration_seconds"] == 86400:
            assert seg["recommended_step"] == "15m"
            assert seg["recommended_rate_window"] == "30m"

    page2 = diag.build_fault_window_plan(begin, None, now=now, window_page=2)
    assert [s["priority"] for s in page2["analysis_window"]["segments"]] == ["middle", "middle"]
    assert page2["analysis_window"]["has_more"] is True

    # 探测短窗与分析窗分离
    pw = page1["probe_window"]
    assert pw["end_time"] - pw["start_time"] == 1200
    assert pw["start_time"] == begin - 300


@pytest.mark.django_db(databases="__all__")
def test_budgets_candidate_limit_and_catalog_scan_truncation(mocker):
    _patch_catalog_runtime(mocker)
    for i in range(8):
        _seed_metric(
            bk_biz_id=2,
            data_source_label="custom",
            result_table_id="2_bulk.__default__",
            metric_field=f"bulk_metric_{i:02d}",
            dimensions=("service_name",),
        )

    # 1. candidate_limit 截断
    res = resource_find.FindMetricsResource().request(
        bk_biz_id=2, keyword="bulk_metric", mode="diagnostic", candidate_limit=3
    )
    km = res["keyword_matches"]
    assert km["returned_count"] == 3
    assert km["total"] == 8
    assert km["has_more"] is True
    assert km["truncated"] is True
    assert km["truncation_reason"] == "candidate_limit"

    # 2. 扫描上限截断 -> total 必须为 None，绝不报假总数
    mocker.patch.object(diag, "MAX_CATALOG_SCAN", 4)
    res_scan = resource_find.FindMetricsResource().request(
        bk_biz_id=2, keyword="bulk_metric", mode="diagnostic", candidate_limit=3
    )
    km_scan = res_scan["keyword_matches"]
    assert km_scan["total"] is None
    assert km_scan["has_more"] is True
    assert km_scan["truncated"] is True
    assert km_scan["truncation_reason"] == "catalog_scan_limit"


def test_metrics_mcp_yaml_exposes_diagnostic_schema_with_valid_defaults():
    yaml_path = mcp_registry._catalog_root() / "metrics_mcp.yaml"
    doc = yaml.safe_load(yaml_path.read_text())
    op = doc["paths"]["/mcp/find_metrics/"]["post"]
    schema = mcp_registry._extract_input_schema(op)
    props = schema["properties"]

    for field in ("mode", "candidate_limit", "include_all_templates", "window_page", "entity_ref"):
        assert field in props

    # 所有 default 严格匹配 Draft7 JSON Schema 类型
    for prop_schema in props.values():
        if "default" in prop_schema:
            assert not list(Draft7Validator(prop_schema).iter_errors(prop_schema["default"])), prop_schema

    # Unified MCP registry 也能直接发现新参数
    reg = mcp_registry.load_tool_registry(native_tools=tuple(mcp_registry.NATIVE_PERMISSIONS))
    tool = reg.get("find_metrics")
    assert set(tool.input_schema["properties"]["mode"]["enum"]) == {"legacy", "diagnostic"}


@pytest.mark.django_db(databases="__all__")
def test_exact_channels_pod_uid_and_same_ip_different_clouds(mocker):
    _patch_catalog_runtime(mocker)
    mocker.patch.object(resource_find, "Permission").return_value.is_allowed.return_value = True

    _seed_metric(
        bk_biz_id=0,
        result_table_id="bcs_container.k8s",
        metric_field="container_memory_working_set_bytes",
        dimensions=("bcs_cluster_id", "namespace", "pod", "uid"),
    )
    _seed_metric(
        bk_biz_id=2,
        data_source_label="custom",
        result_table_id="2_exact_demo.__default__",
        metric_field="queue_depth",
        description="queue depth in memory",
        dimensions=("bk_host_id",),
    )

    # 1. Pod 带 UID：UID 同时进入 selector 与 by(...)，且不再报缺 UID 提示
    pod_uid_alert = _synthetic_alert(
        target_type="K8S-POD",
        dimensions=[
            {"key": "tags.bcs_cluster_id", "value": "BCS-K8S-00001"},
            {"key": "tags.namespace", "value": "ns-a"},
            {"key": "tags.pod", "value": "web-0"},
            {"key": "tags.uid", "value": "uid-abc-123"},
        ],
    )
    mocker.patch.object(resource_find, "ensure_alert_belongs_to_biz", return_value=pod_uid_alert)
    res_uid = resource_find.FindMetricsResource().request(bk_biz_id=2, alert_id="p-uid", mode="diagnostic")
    assert res_uid["entities"][0]["identity_notes"] == []
    tpl = res_uid["alert_object_metrics"]["items"][0]["templates"][0]["promql"]
    _assert_valid_promql(tpl)
    assert 'uid="uid-abc-123"' in tpl
    assert "by (bcs_cluster_id, namespace, pod, uid)" in tpl

    # 2. 同 IP 不同云区域（0 与 2）冲突 -> 绝不合并或默认选第一个
    conflict_cloud_alert = _synthetic_alert(
        target_type="HOST",
        ip="host-1",
        bk_cloud_id=0,
        dimensions=[{"key": "bk_cloud_id", "value": "2"}],
    )
    mocker.patch.object(resource_find, "ensure_alert_belongs_to_biz", return_value=conflict_cloud_alert)
    res_conflict = resource_find.FindMetricsResource().request(bk_biz_id=2, alert_id="h-conflict", mode="diagnostic")
    assert res_conflict["entity_resolution"]["status"] == "ambiguous"
    assert {e["entity_ref"] for e in res_conflict["entities"]} == {
        "host:ip=host-1,cloud=0",
        "host:ip=host-1,cloud=2",
    }

    # 3. 精确 metric_id 与精确 PromQL 名称通道，以及 host_id 优先绑定
    host_id_alert = _synthetic_alert(target_type="HOST", bk_host_id="9001")
    mocker.patch.object(resource_find, "ensure_alert_belongs_to_biz", return_value=host_id_alert)
    res_mid = resource_find.FindMetricsResource().request(
        bk_biz_id=2,
        alert_id="h-id",
        keyword="custom.2_exact_demo.__default__.queue_depth",
        mode="diagnostic",
    )
    assert res_mid["keyword_matches"]["items"][0]["match_info"]["match_type"] == "exact_id"
    assert 'bk_host_id="9001"' in res_mid["keyword_matches"]["items"][0]["templates"][0]["promql"]

    res_promql = resource_find.FindMetricsResource().request(
        bk_biz_id=2,
        keyword="custom:2_exact_demo:__default__:queue_depth",
        mode="diagnostic",
    )
    assert res_promql["keyword_matches"]["items"][0]["match_info"]["match_type"] == "exact_promql"

    # 4. 表内过滤支持仅在 description 中命中的关键词，且数据源过滤区分 empty_for_data_source
    res_desc = resource_find.FindMetricsResource().request(
        bk_biz_id=2, table_id="2_exact_demo.__default__", keyword="memory", mode="diagnostic"
    )
    assert [c["metric_field"] for c in res_desc["table_metrics"]["items"]] == ["queue_depth"]

    res_ds_empty = resource_find.FindMetricsResource().request(
        bk_biz_id=2,
        table_id="2_exact_demo.__default__",
        data_source_label=["bk_monitor"],
        mode="diagnostic",
    )
    assert res_ds_empty["table_metrics"]["table_status"] == "empty_for_data_source"


@pytest.mark.parametrize(
    ("kind", "axes"),
    [
        ("HOST", (("ip", "host-1", "host-2"), ("bk_cloud_id", "1", "2"))),
        ("K8S-POD", (("bcs_cluster_id", "a", "b"), ("pod", "p", "q"))),
    ],
)
def test_unpaired_dimensions_do_not_create_entity_combinations(kind, axes):
    tags = [{"key": key, "value": value} for key, first, second in axes for value in (first, second)]
    tags.append({"key": "unrelated_annotation", "value": "extra"})
    alert = _synthetic_alert(target_type=kind, event_tags=tags)
    data = diag.extract_alert_entities(alert)
    assert "unrelated_annotation" not in data["label_filters"]
    assert all(not row["identity_complete"] for row in data["entities"])
    assert diag.resolve_selected_entity(data)[0] is None


def test_diagnostic_rejects_alert_from_other_tenant(settings, mocker):
    settings.ENABLE_MULTI_TENANT_MODE = True
    alert = _synthetic_alert(target_type="HOST")
    alert.bk_tenant_id = "tenant-a"
    mocker.patch.object(diag, "get_request_tenant_id", return_value="tenant-b")
    mocker.patch.object(resource_find, "Permission").return_value.is_allowed.return_value = True
    mocker.patch.object(resource_find, "ensure_alert_belongs_to_biz", return_value=alert)
    with pytest.raises(PermissionDenied):
        resource_find.FindMetricsResource().request(mode="diagnostic", bk_biz_id=2, alert_id="sample")


@pytest.mark.django_db(databases="__all__")
def test_apm_service_alert_isolates_app_tables_and_blocks_cross_app_leakage(mocker):
    """APM 服务告警仅绑定当前应用的结果表，禁止在 alert_only 与 keyword_search 中串入同业务其他 APM 应用表。"""
    _patch_catalog_runtime(mocker)
    mocker.patch.object(resource_find, "Permission").return_value.is_allowed.return_value = True

    # 字母序靠前的其他应用表、目标应用表、以及易发生前缀冲突的 demo_v2 应用表
    for table_id in (
        "2_bkapm_metric_alpha.__default__",
        "2_bkapm_metric_demo.__default__",
        "2_bkapm_metric_demo_v2.__default__",
    ):
        for field in ("bk_apm_count", "bk_apm_duration_bucket", "bk_apm_duration_sum", "bk_apm_total"):
            dims = ("service_name", "app_name", "le") if field.endswith("_bucket") else ("service_name", "app_name")
            _seed_metric(
                bk_biz_id=2,
                data_source_label="custom",
                result_table_id=table_id,
                metric_field=field,
                dimensions=dims,
            )

    from apm_web.models import Application

    mock_qs = mocker.MagicMock()
    mock_qs.filter.return_value.values.return_value.__getitem__.return_value = [
        {
            "app_name": "demo",
            "trace_result_table_id": "2_bkapm.trace_demo",
            "metric_result_table_id": "2_bkapm_metric_demo.__default__",
        }
    ]
    mocker.patch.object(Application.objects, "filter", return_value=mock_qs)

    apm_alert = _synthetic_alert(
        target_type="APM-SERVICE",
        target="demo:order-api",
        dimensions=[
            {"key": "app_name", "value": "demo"},
            {"key": "tags.service_name", "value": "order-api"},
        ],
        event_metrics=["custom.2_bkapm_metric_demo.__default__.bk_apm_count"],
    )
    mocker.patch.object(resource_find, "ensure_alert_belongs_to_biz", return_value=apm_alert)

    # 1. Path 1 (alert_only)：alert_object_metrics 只能来自 2_bkapm_metric_demo.__default__
    res = resource_find.FindMetricsResource().request(
        bk_biz_id=2, alert_id="apm-iso-1", mode="diagnostic", candidate_limit=10
    )
    assert res["branch"] == "alert_only"
    aom_items = res["alert_object_metrics"]["items"]
    assert aom_items
    assert {item["result_table_id"] for item in aom_items} == {"2_bkapm_metric_demo.__default__"}
    assert "bk_apm_count" not in {item["metric_field"] for item in aom_items}
    assert {"bk_apm_duration_bucket", "bk_apm_duration_sum", "bk_apm_total"}.issubset(
        {item["metric_field"] for item in aom_items}
    )
    for item in aom_items:
        assert item["scope"] == "entity"
        _assert_valid_promql(item["templates"][0]["promql"])

    # 2. Path 2 (alert_id + keyword)：其他应用表（含前缀冲突 demo_v2）绝不能标记为 entity 或生成实体模板
    res_kw = resource_find.FindMetricsResource().request(
        bk_biz_id=2, alert_id="apm-iso-1", keyword="duration sum", mode="diagnostic", candidate_limit=10
    )
    kw_by_table = {item["result_table_id"]: item for item in res_kw["keyword_matches"]["items"]}
    assert kw_by_table["2_bkapm_metric_demo.__default__"]["scope"] == "entity"
    assert kw_by_table["2_bkapm_metric_demo.__default__"]["templates"]
    for other_table in ("2_bkapm_metric_alpha.__default__", "2_bkapm_metric_demo_v2.__default__"):
        assert kw_by_table[other_table]["scope"] != "entity"
        assert kw_by_table[other_table]["templates"] == []

    # 3. 无权威关联表时，APM 内置扫描不得退化为跨全业务扫其他 APM 应用表
    mock_empty_qs = mocker.MagicMock()
    mock_empty_qs.filter.return_value.values.return_value.__getitem__.return_value = []
    mocker.patch.object(Application.objects, "filter", return_value=mock_empty_qs)
    apm_alert_no_table = _synthetic_alert(
        target_type="APM-SERVICE",
        target="unknown_app:order-api",
        dimensions=[
            {"key": "app_name", "value": "unknown_app"},
            {"key": "tags.service_name", "value": "order-api"},
        ],
        event_metrics=[],
    )
    mocker.patch.object(resource_find, "ensure_alert_belongs_to_biz", return_value=apm_alert_no_table)
    res_no_table = resource_find.FindMetricsResource().request(
        bk_biz_id=2, alert_id="apm-iso-2", mode="diagnostic", candidate_limit=10
    )
    assert res_no_table["alert_object_metrics"]["items"] == []


@pytest.mark.django_db(databases="__all__")
def test_catalog_scope_prioritizes_top10_and_gauge_sum_inference(mocker):
    """无实体过滤的目录检索默认优先 topk(10, ...) 防大基数；瞬时 *_lag_sum 识别为 gauge 而非 counter。"""
    _patch_catalog_runtime(mocker)

    _seed_metric(
        bk_biz_id=2,
        data_source_label="bk_monitor",
        result_table_id="",
        metric_field="kube_pod_container_resource_requests_memory_bytes",
        dimensions=("pod", "namespace"),
        default_dimensions=("pod",),
    )
    _seed_metric(
        bk_biz_id=2,
        data_source_label="bk_monitor",
        result_table_id="",
        metric_field="container_cpu_usage_seconds_total",
        dimensions=("pod", "namespace"),
        default_dimensions=("pod",),
    )
    _seed_metric(
        bk_biz_id=2,
        data_source_label="custom",
        result_table_id="2_svc.__default__",
        metric_field="http_request_duration_bucket",
        dimensions=("service_name", "le"),
        default_dimensions=("service_name",),
    )
    _seed_metric(
        bk_biz_id=2,
        data_source_label="bk_monitor",
        result_table_id="exporter_kafka.__default__",
        metric_field="kafka_consumergroup_lag_sum",
        dimensions=("bk_target_ip", "topic"),
        default_dimensions=("bk_target_ip",),
    )
    _seed_metric(
        bk_biz_id=2,
        data_source_label="custom",
        result_table_id="2_svc.__default__",
        metric_field="http_request_duration_sum",
        dimensions=("service_name",),
        default_dimensions=("service_name",),
    )

    # 1. Gauge (无实体)：默认首条为 top10，全量包含 top10/avg/max
    res_gauge = resource_find.FindMetricsResource().request(
        bk_biz_id=2, keyword="requests memory", mode="diagnostic", include_all_templates=True
    )
    g_item = res_gauge["keyword_matches"]["items"][0]
    assert [t["name"] for t in g_item["templates"]] == ["top10", "avg", "max"]
    assert g_item["templates"][0]["promql"].startswith("topk(10, avg by (pod)")
    _assert_valid_promql(g_item["templates"][0]["promql"])

    # 2. Counter (无实体)：默认首条为 top10 rate，全量包含 top10/rate/increase
    res_cnt = resource_find.FindMetricsResource().request(
        bk_biz_id=2, keyword="container cpu usage", mode="diagnostic", include_all_templates=True
    )
    c_item = res_cnt["keyword_matches"]["items"][0]
    assert [t["name"] for t in c_item["templates"]] == ["top10", "rate", "increase"]
    assert c_item["templates"][0]["promql"].startswith("topk(10, sum by (pod) (rate(")
    _assert_valid_promql(c_item["templates"][0]["promql"])

    # 3. Histogram (无实体)：默认首条为 top10 P99，全量包含 top10/p99/p95
    res_hist = resource_find.FindMetricsResource().request(
        bk_biz_id=2, keyword="http request duration bucket", mode="diagnostic", include_all_templates=True
    )
    h_item = res_hist["keyword_matches"]["items"][0]
    assert [t["name"] for t in h_item["templates"]] == ["top10", "p99", "p95"]
    assert h_item["templates"][0]["promql"].startswith("topk(10, histogram_quantile(0.99,")
    _assert_valid_promql(h_item["templates"][0]["promql"])

    # 4. 瞬时聚合 *_lag_sum 推断为 gauge（不生成 rate()），耗时 *_duration_sum 保持 counter
    res_lag = resource_find.FindMetricsResource().request(
        bk_biz_id=2, keyword="kafka lag sum", mode="diagnostic", include_all_templates=True
    )
    lag_item = res_lag["keyword_matches"]["items"][0]
    assert lag_item["metric_field"] == "kafka_consumergroup_lag_sum"
    assert lag_item["metric_type"] == "gauge"
    assert lag_item["metric_type_source"] == "gauge_sum_rule"
    assert "rate(" not in lag_item["templates"][0]["promql"]
    _assert_valid_promql(lag_item["templates"][0]["promql"])

    res_dur_sum = resource_find.FindMetricsResource().request(
        bk_biz_id=2, keyword="http request duration sum", mode="diagnostic"
    )
    dur_item = res_dur_sum["keyword_matches"]["items"][0]
    assert dur_item["metric_field"] == "http_request_duration_sum"
    assert dur_item["metric_type"] == "counter"
    assert "rate(" in dur_item["templates"][0]["promql"]
    _assert_valid_promql(dur_item["templates"][0]["promql"])
