"""资源检索 MCP：PromQL 模板、告警上下文、目录裁剪与工具注册。"""

from types import SimpleNamespace

import pytest
from django.urls import include, path, resolve

from core.drf_resource.routers import ResourceRouter
from kernel_api.resource import resource_find
from kernel_api.unified_mcp.dispatcher import TOOL_EXECUTORS
from kernel_api.unified_mcp.registry import NATIVE_PERMISSIONS, load_tool_registry
from kernel_api.views.v4 import resource_find as find_views


def _metric(field, *, source="custom", table="2_bkapm_metric_demo.__default__", name=None, dims=(), defaults=()):
    return {
        "data_source_label": source,
        "result_table_id": table,
        "metric_field": field,
        "promql_metric": name or f"custom:2_bkapm_metric_demo:__default__:{field}",
        "dimensions": [{"id": d, "name": d} for d in dims],
        "default_dimensions": list(defaults),
    }


def test_promql_templates_follow_inferred_metric_type():
    host = _metric(
        "usage",
        source="bk_monitor",
        table="system.cpu_summary",
        name="bkmonitor:system:cpu_summary:usage",
        dims=("bk_target_ip", "bk_target_cloud_id"),
        defaults=("bk_target_ip", "bk_target_cloud_id"),
    )
    assert [t["promql"] for t in resource_find.build_promql_templates(host)] == [
        "avg by (bk_target_ip, bk_target_cloud_id) (bkmonitor:system:cpu_summary:usage)",
        "max by (bk_target_ip, bk_target_cloud_id) (bkmonitor:system:cpu_summary:usage)",
        "topk(10, avg by (bk_target_ip, bk_target_cloud_id) (bkmonitor:system:cpu_summary:usage))",
    ]
    # 主机采集器指标即使以 _count 结尾也是周期值。
    assert resource_find.infer_metric_type({**host, "metric_field": "proc_count"}) == "gauge"

    counter = _metric("bk_apm_count", dims=("service_name", "span_name"))
    assert [t["promql"] for t in resource_find.build_promql_templates(counter)] == [
        "sum by (service_name) (rate(custom:2_bkapm_metric_demo:__default__:bk_apm_count[5m]))",
        "sum by (service_name) (increase(custom:2_bkapm_metric_demo:__default__:bk_apm_count[5m]))",
    ]

    histogram = _metric("duration_bucket", dims=("le", "verb"), defaults=("le",))
    templates = resource_find.build_promql_templates(histogram)
    assert [t["name"] for t in templates] == ["p99", "p95"]
    assert templates[0]["promql"] == (
        "histogram_quantile(0.99, sum by (le) (rate(custom:2_bkapm_metric_demo:__default__:duration_bucket[5m])))"
    )

    gauge_without_dims = _metric("queue_size")
    assert [t["name"] for t in resource_find.build_promql_templates(gauge_without_dims)] == ["avg", "max"]
    assert resource_find.build_promql_templates({**gauge_without_dims, "promql_metric": ""}) == []

    # 瞬时积压/队列聚合总和（*_lag_sum 等）应判为 gauge，而耗时累积 *_duration_sum 保持 counter。
    assert resource_find.infer_metric_type(_metric("kafka_consumergroup_lag_sum")) == "gauge"
    assert resource_find.infer_metric_type(_metric("worker_backlog_sum")) == "gauge"
    assert resource_find.infer_metric_type(_metric("bk_apm_duration_sum")) == "counter"


def test_promql_templates_quote_invalid_names_and_keep_only_metric_labels():
    metric = _metric(
        "rpc_client_handled_total",
        name="custom:2_bkapm_metric_trpc-demo:__default__:rpc_client_handled_total",
        dims=("service_name", "callee_method"),
    )
    templates = resource_find.build_promql_templates(metric, {"service_name": 'a"b\\c', "pod": "not-a-metric-label"})
    assert templates[0]["promql"] == (
        'sum by (service_name) (rate({__name__="custom:2_bkapm_metric_trpc-demo:__default__:rpc_client_handled_total", '
        'service_name="a\\"b\\\\c"}[5m]))'
    )


def test_alert_helpers_map_dimensions_and_drop_display_metrics():
    alert = SimpleNamespace(
        dimensions=[
            {"key": "tags.mount_point", "value": "/data"},
            {"key": "ip", "value": "host-a"},
            {"key": "bk_cloud_id", "value": "0"},
            {"key": "target", "value": "pod-1"},
            {"key": "tags.__name__", "value": "x"},
            {"key": "tags.empty", "value": ""},
        ],
        event=SimpleNamespace(metric=["bk_monitor.system.disk.in_use", "AVG(磁盘空间使用率)", "bk_monitor"]),
    )
    assert resource_find._alert_label_filters(alert) == {
        "mount_point": "/data",
        "bk_target_ip": "host-a",
        "bk_target_cloud_id": "0",
    }
    assert resource_find._alert_metric_ids(alert) == ["bk_monitor.system.disk.in_use"]


def test_find_metrics_combines_conditions_and_handles_alert_without_metrics(mocker):
    item = {**_metric("bk_apm_count", dims=("service_name",)), "metric_id": "custom.x.bk_apm_count", "unit": "none"}
    search = mocker.patch.object(resource_find.FindMetricsResource, "_search", return_value=([item], 1))
    context = {"metric_ids": [], "label_filters": {"service_name": "api"}, "related_tables": []}
    mocker.patch.object(resource_find, "_alert_context", return_value=context)

    result = resource_find.FindMetricsResource().request(bk_biz_id=2, alert_id="1", keyword="apm", table_id="t.x")
    conditions = search.call_args.args[1]
    assert conditions == [{"key": "query", "value": ["apm"]}, {"key": "result_table_id", "value": ["t.x"]}]
    assert result["alert"] is context
    assert result["metrics"][0]["metric_type"] == "counter"
    assert result["metrics"][0]["dimensions"] == ["service_name"]
    assert 'service_name="api"' in result["metrics"][0]["promql_templates"][0]["promql"]

    search.reset_mock()
    result = resource_find.FindMetricsResource().request(bk_biz_id=2, alert_id="1")
    # 空 metric_id 条件会被选择器忽略并返回全业务指标，必须直接返回空。
    search.assert_not_called()
    assert (result["total"], result["metrics"]) == (0, [])


@pytest.mark.django_db(databases="__all__")
def test_find_metrics_searches_cache_within_business(mocker):
    from bkmonitor.models.metric_list_cache import MetricListCache
    from monitor_web.strategies.resources import v2

    mocker.patch.object(resource_find, "get_request_tenant_id", return_value="system")
    mocker.patch.object(v2, "bk_biz_id_to_bk_tenant_id", return_value="system")
    mocker.patch.object(v2, "get_process_extra_dimensions", return_value={})
    mocker.patch.object(v2, "is_ipv6_biz", return_value=False)
    mocker.patch.object(v2.GetMetricListV2Resource, "get_metric_remarks", return_value=[])
    common = {
        "bk_tenant_id": "system",
        "data_type_label": "time_series",
        "result_table_label": "os",
        "data_target": "host_target",
        "collect_config_ids": [],
        "default_dimensions": [],
        "default_condition": [],
    }
    for biz, source, table, field in (
        (0, "bk_monitor", "system.cpu_summary", "usage"),
        (2, "custom", "2_kafka.__default__", "kafka_consumer_lag_total"),
        (3, "custom", "3_kafka.__default__", "kafka_consumer_lag_total"),
    ):
        MetricListCache.objects.create(
            bk_biz_id=biz,
            data_source_label=source,
            result_table_id=table,
            metric_field=field,
            dimensions=[{"id": "topic", "name": "topic"}],
            **common,
        )

    params = {"data_source_label": [], "page": 1, "page_size": 20}
    items, total = resource_find.FindMetricsResource._search(2, [{"key": "query", "value": ["kafka"]}], params)
    assert total == 1 and items[0]["promql_metric"] == "custom:2_kafka:__default__:kafka_consumer_lag_total"
    assert resource_find.build_promql_templates(items[0])[0]["promql"].startswith("sum(rate(custom:2_kafka")

    items, total = resource_find.FindMetricsResource._search(
        2, [{"key": "result_table_id", "value": ["system.cpu_summary"]}], params
    )
    assert (total, items[0]["promql_metric"]) == (1, "bkmonitor:system:cpu_summary:usage")


def test_alert_context_caps_window_and_exposes_strategy_promql(mocker):
    mocker.patch.object(resource_find, "Permission").return_value.is_allowed.return_value = True
    alert = SimpleNamespace(
        id="a1",
        alert_name="pod 状态异常",
        strategy_id="9",
        begin_time=1_800_000_000,
        end_time=None,
        dimensions=[{"key": "tags.namespace", "value": "demo"}],
        event=SimpleNamespace(metric=["MAX(kube_pod_status_phase)"]),
        strategy={"items": [{"query_configs": [{"promql": 'max(kube_pod_status_phase{phase!="Running"})'}, {}]}]},
    )
    mocker.patch.object(resource_find, "ensure_alert_belongs_to_biz", return_value=alert)
    mocker.patch.object(resource_find.time, "time", return_value=1_800_000_000 + 3 * 86400)

    context = resource_find._alert_context(2, "a1")
    assert context["time_range"] == {"start_time": 1_799_998_200, "end_time": 1_799_998_200 + 86400}
    assert context["strategy_promqls"] == ['max(kube_pod_status_phase{phase!="Running"})']
    assert (context["metric_ids"], context["label_filters"]) == ([], {"namespace": "demo"})


def test_alert_context_requires_alert_permission(mocker):
    permission = mocker.patch.object(resource_find, "Permission").return_value
    permission.is_allowed.side_effect = [False, PermissionError("denied")]
    with pytest.raises(PermissionError):
        resource_find._alert_context(2, "1")
    assert [call.args[0].id for call in permission.is_allowed.call_args_list] == ["using_alarm_mcp", "view_event_v2"]


def test_catalog_finds_filter_page_and_trim_fields(mocker):
    mocker.patch.object(
        resource_find.GetIndexSetListResource,
        "request",
        return_value=[
            {
                "index_set_id": index,
                "index_set_name": name,
                "indices": [{"result_table_id": f"2_bklog.{name}"}],
                "tags": [{"name": "无数据"}],
                "permission": {"search_log_v2": True},
                "sort_fields": ["huge"],
            }
            for index, name in ((1, "kafka-broker"), (2, "nginx"), (3, "KAFKA-consumer"))
        ],
    )
    result = resource_find.FindIndexSetsResource().request(bk_biz_id=2, keyword="kafka", page_size=1)
    assert (result["total"], [i["index_set_id"] for i in result["items"]]) == (2, [1])
    assert result["items"][0]["result_table_ids"] == ["2_bklog.kafka-broker"]
    assert result["items"][0]["searchable"] is True and "sort_fields" not in result["items"][0]

    mocker.patch.object(
        resource_find.ListApmApplicationResource,
        "request",
        return_value=[{"id": 7, "app_name": "bk_cmdb", "app_alias": "配置平台", "token": "secret", "trace_config": {}}],
    )
    result = resource_find.FindApmApplicationsResource().request(bk_biz_id=2, keyword="配置")
    assert result["items"] == [
        {
            "application_id": 7,
            "app_name": "bk_cmdb",
            "app_alias": "配置平台",
            "description": None,
            "is_enabled_trace": None,
            "is_enabled_metric": None,
            "is_enabled_log": None,
            "is_enabled_profiling": None,
        }
    ]


def test_find_tools_are_registered_with_domain_permissions_and_routes():
    registry = load_tool_registry(native_tools=tuple(NATIVE_PERMISSIONS))
    router = ResourceRouter()
    router.register_module(find_views)
    urlconf = (path("api/v4/", include(router.urls)),)
    expected = {
        "find_metrics": ("metrics", "using_metrics_mcp", "explore_metric_v2", "POST"),
        "find_index_sets": ("log", "using_log_mcp", "view_business_v2", "GET"),
        "find_apm_applications": ("apm", "using_apm_mcp", "view_business_v2", "GET"),
    }
    for name, (category, action, native, method) in expected.items():
        tool = registry.get(name)
        assert (tool.category, tool.iam_action, tool.native_permission["action_id"], tool.backend_method) == (
            category,
            action,
            native,
            method,
        )
        assert tool.risk == "query" and not tool.requires_confirmation
        assert tool.backend_path == f"/api/v4/resource_find/{name}/"
        assert resolve(tool.backend_path, urlconf=urlconf)
        assert name in TOOL_EXECUTORS
    assert registry.get("execute_range_query").prerequisites[0] == "find_metrics"
