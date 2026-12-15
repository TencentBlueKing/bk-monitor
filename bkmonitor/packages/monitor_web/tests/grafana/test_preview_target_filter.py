from copy import deepcopy

import pytest

from bkmonitor.utils.range import load_agg_condition_instance
from core.errors.api import UnifyQueryLimitError
from monitor_web.cc.resources.cmdb import count_target_instances
from monitor_web.grafana.resources.unify_query import GraphUnifyQueryResource, UnifyQueryRawResource


def preview_params(**overrides):
    payload = {
        "bk_biz_id": 2,
        "target": [
            {"bk_target_ip": "192.0.2.10", "bk_target_cloud_id": 1},
            {"bk_target_ip": "192.0.2.20", "bk_target_cloud_id": 2},
        ],
        "target_filter_type": "post-query",
        "query_configs": [
            {
                "data_source_label": "custom",
                "data_type_label": "event",
                "table": "test_event",
                "metrics": [{"field": "_index", "method": "COUNT", "alias": "a"}],
                "group_by": ["bk_target_ip", "bk_target_cloud_id"],
                "interval": 60,
            }
        ],
        "expression": "a",
        "start_time": 100,
        "end_time": 200,
        **overrides,
    }
    serializer = UnifyQueryRawResource.RequestSerializer(data=payload)
    serializer.is_valid(raise_exception=True)
    return serializer.validated_data


@pytest.fixture
def preview_backend(mocker):
    points = [
        {"id": "first", "bk_target_ip": "192.0.2.10", "bk_target_cloud_id": 1, "status": "active"},
        {"id": "second", "bk_target_ip": "192.0.2.20", "bk_target_cloud_id": "2", "status": "inactive"},
        {"id": "cross-cloud", "bk_target_ip": "192.0.2.10", "bk_target_cloud_id": 2, "status": "active"},
        {"id": "outside", "bk_target_ip": "192.0.2.30", "bk_target_cloud_id": 3, "status": "active"},
        {"id": "missing-cloud", "bk_target_ip": "192.0.2.10", "status": "active"},
        {"id": "missing-ip", "bk_target_cloud_id": 1, "status": "active"},
        {"id": "missing-both", "status": "active"},
    ]
    points[:] = [{"_time_": 150_000, "_result_": 1, **point} for point in points]
    mocker.patch("monitor_web.grafana.resources.unify_query.get_cookies_filter", return_value={})
    mocker.patch.object(UnifyQueryRawResource, "get_metric_info", return_value=[])
    mocker.patch.object(UnifyQueryRawResource, "get_dimension_combination")
    mocker.patch("monitor_web.grafana.resources.unify_query.unify_query_count")
    mocker.patch("monitor_web.grafana.resources.unify_query.safe_push_to_gateway")
    mocker.patch(
        "monitor_web.grafana.resources.unify_query.load_data_source",
        return_value=lambda **kwargs: mocker.Mock(group_by=kwargs["group_by"]),
    )
    query = mocker.patch("monitor_web.grafana.resources.unify_query.UnifyQuery").return_value
    query.query_data_with_stat.side_effect = lambda **kwargs: {"series": deepcopy(points), "series_stat": {}}
    query.query_reference.side_effect = lambda **kwargs: deepcopy(points)
    return points, query


def test_post_filter_preserves_ip_cloud_pairs_and_rejects_missing_identity(preview_backend):
    result = UnifyQueryRawResource().perform_request(preview_params())

    assert [point["id"] for point in result["series"]] == ["first", "second"]


@pytest.mark.parametrize("resource_class", [UnifyQueryRawResource, GraphUnifyQueryResource])
@pytest.mark.parametrize("query_method", [None, "query_reference"])
def test_post_filter_is_shared_by_raw_graph_and_reference_queries(preview_backend, resource_class, query_method):
    result = resource_class()._perform_query(preview_params(), query_method_name=query_method)

    assert [point["id"] for point in result["series"]] == ["first", "second"]


@pytest.mark.parametrize("group_count,post_filter", [(99, False), (100, True)])
def test_auto_threshold_counts_parsed_groups(preview_backend, group_count, post_filter):
    params = preview_params(
        target=[{"bk_target_ip": "192.0.2.10", "bk_target_cloud_id": cloud} for cloud in range(group_count)],
        target_filter_type="auto",
    )

    result = UnifyQueryRawResource().perform_request(params)

    assert bool(params["post_query_filter_dict"]) is post_filter
    if post_filter:
        assert [point["id"] for point in result["series"]] == ["first", "cross-cloud"]
        assert "target" not in params["query_configs"][0]["filter_dict"]
    else:
        assert len(params["query_configs"][0]["filter_dict"]["target"]) == group_count


def test_query_mode_keeps_large_target_in_query(preview_backend):
    params = preview_params(
        target=[{"bk_target_ip": "192.0.2.10", "bk_target_cloud_id": cloud} for cloud in range(100)],
        target_filter_type="query",
    )

    UnifyQueryRawResource().perform_request(params)

    assert len(params["query_configs"][0]["filter_dict"]["target"]) == 100
    assert params["post_query_filter_dict"] == {}


@pytest.mark.parametrize("dimension", ["bk_host_id", "service_instance_id", "bk_target_service_instance_id"])
def test_post_filter_supports_host_and_service_identities(preview_backend, dimension):
    points, _ = preview_backend
    points[:] = [{dimension: 101}, {dimension: "102"}, {"other": 101}]
    params = preview_params(target=[{dimension: 101}])
    params["query_configs"][0]["group_by"] = [dimension]

    result = UnifyQueryRawResource().perform_request(params)

    assert result["series"] == [{dimension: 101}]


def test_post_filter_combines_target_or_groups_with_other_conditions(preview_backend):
    params = preview_params(post_query_filter_dict={"status": "active"})

    result = UnifyQueryRawResource().perform_request(params)

    assert [point["id"] for point in result["series"]] == ["first"]


def test_explicit_post_filter_works_without_target(preview_backend):
    points, _ = preview_backend
    points.append({"id": "missing-status"})
    params = preview_params(target=[], post_query_filter_dict={"status__neq": "active"})

    result = UnifyQueryRawResource().perform_request(params)

    assert [point["id"] for point in result["series"]] == ["second"]


def test_post_filter_also_filters_time_comparison_points(preview_backend):
    _, query = preview_backend
    result = UnifyQueryRawResource().perform_request(preview_params(function={"time_compare": "1h"}))

    assert query.query_data_with_stat.call_count == 2
    assert [(point["id"], point.get("__time_compare")) for point in result["series"]] == [
        ("first", None),
        ("second", None),
        ("first", "1h"),
        ("second", "1h"),
    ]


@pytest.mark.parametrize("target", [[], [[]]])
def test_unconfigured_target_preserves_results(preview_backend, target):
    points, _ = preview_backend

    result = UnifyQueryRawResource().perform_request(preview_params(target=target))

    assert result["series"] == points


def test_empty_resolved_target_stops_before_query(preview_backend, mocker):
    _, query = preview_backend
    mocker.patch("core.drf_resource.resource.cc.parse_topo_target", return_value=None)

    result = UnifyQueryRawResource().perform_request(preview_params())

    assert result["series"] == []
    query.query_data_with_stat.assert_not_called()


def test_condition_loader_keeps_existing_missing_field_default():
    condition = [{"key": "bk_host_id", "method": "eq", "value": [101]}]

    assert load_agg_condition_instance(condition).is_match({})
    assert not load_agg_condition_instance(condition, default_value_if_not_exists=False).is_match({})


def ts_query_config(**overrides):
    config = {
        "data_source_label": "bk_monitor",
        "data_type_label": "time_series",
        "table": "system.cpu_summary",
        "metrics": [{"field": "usage", "method": "AVG", "alias": "a"}],
        "group_by": ["bk_target_ip", "bk_target_cloud_id"],
        "interval": 60,
    }
    config.update(overrides)
    return config


def test_auto_threshold_counts_expanded_instances_within_single_cloud_group(preview_backend):
    # 时序查询在同云区域展开出 100 个 IP（len(target_instances)==1，但总实例数==100），auto 模式应降级为后置过滤
    params = preview_params(
        target=[{"bk_target_ip": f"192.0.2.{i}", "bk_target_cloud_id": 1} for i in range(1, 101)],
        target_filter_type="auto",
        query_configs=[ts_query_config()],
    )

    UnifyQueryRawResource().perform_request(params)

    assert "target" in params["post_query_filter_dict"]
    assert count_target_instances(params["post_query_filter_dict"]["target"]) == 100
    assert "target" not in params["query_configs"][0]["filter_dict"]


@pytest.mark.parametrize(
    "data_source_label,data_type_label",
    [
        ("bk_monitor", "alert"),
        ("bk_fta", "alert"),
        ("bk_fta", "event"),
    ],
)
@pytest.mark.parametrize("multi_cloud", [False, True])
def test_auto_mode_keeps_pre_filter_for_es_alert_aggregations(
    preview_backend, settings, data_source_label, data_type_label, multi_cloud
):
    # 有桶数上限（size=1440）的 ES 告警/事件聚合必须保留前置过滤，且不受 unify-query 实例上限拦截。
    settings.UNIFY_QUERY_MAX_TARGET_INSTANCES = 50
    target = (
        [{"bk_target_ip": "192.0.2.10", "bk_target_cloud_id": cloud} for cloud in range(100)]
        if multi_cloud
        else [{"bk_target_ip": f"192.0.2.{i}", "bk_target_cloud_id": 1} for i in range(1, 101)]
    )
    params = preview_params(
        target=target,
        target_filter_type="auto",
        query_configs=[
            {
                "data_source_label": data_source_label,
                "data_type_label": data_type_label,
                "table": "",
                "metrics": [{"field": "_index", "method": "COUNT", "alias": "a"}],
                "group_by": ["bk_target_ip", "bk_target_cloud_id"],
                "interval": 60,
            }
        ],
    )

    UnifyQueryRawResource().perform_request(params)

    assert "target" in params["query_configs"][0]["filter_dict"]
    assert params["post_query_filter_dict"] == {}


@pytest.mark.parametrize(
    "data_source_label,data_type_label",
    [
        ("custom", "event"),
        ("bk_monitor", "log"),
        ("bk_log_search", "log"),
    ],
)
def test_auto_mode_keeps_pre_filter_for_single_cloud_es_event_and_log(
    preview_backend, data_source_label, data_type_label
):
    # 非时序 ES 事件/日志查询在单云区域（len(target_instances)==1）维持基线前置过滤，避免 ES 桶上限截断后返回空曲线。
    qc = {
        "data_source_label": data_source_label,
        "data_type_label": data_type_label,
        "table": "test_event",
        "metrics": [{"field": "_index", "method": "COUNT", "alias": "a"}],
        "group_by": ["bk_target_ip", "bk_target_cloud_id"],
        "interval": 60,
    }
    if data_source_label == "bk_log_search":
        qc["index_set_id"] = 1
    params = preview_params(
        target=[{"bk_target_ip": f"192.0.2.{i}", "bk_target_cloud_id": 1} for i in range(1, 101)],
        target_filter_type="auto",
        query_configs=[qc],
    )

    UnifyQueryRawResource().perform_request(params)

    assert "target" in params["query_configs"][0]["filter_dict"]
    assert params["post_query_filter_dict"] == {}


def test_series_num_keeps_query_filter_and_enforces_upper_limit(preview_backend, settings):
    settings.UNIFY_QUERY_MAX_TARGET_INSTANCES = 120
    params = preview_params(
        target=[{"bk_target_ip": f"192.0.2.{i}", "bk_target_cloud_id": 1} for i in range(1, 101)],
        target_filter_type="auto",
        series_num=10,
        query_configs=[ts_query_config()],
    )

    UnifyQueryRawResource().perform_request(params)

    # 带 series_num 时不可退化为后置过滤，以保持 TopK 语义
    assert "target" in params["query_configs"][0]["filter_dict"]
    assert params["post_query_filter_dict"] == {}

    # 超过配置上限时在入口直接拒绝
    settings.UNIFY_QUERY_MAX_TARGET_INSTANCES = 50
    over_limit_params = preview_params(
        target=[{"bk_target_ip": f"192.0.2.{i}", "bk_target_cloud_id": 1} for i in range(1, 101)],
        target_filter_type="auto",
        series_num=10,
        query_configs=[ts_query_config()],
    )
    with pytest.raises(UnifyQueryLimitError):
        UnifyQueryRawResource().perform_request(over_limit_params)


def test_query_mode_enforces_target_instance_limit(preview_backend, settings):
    # 默认值为 0（关闭硬拒绝），不误伤存量查询
    settings.UNIFY_QUERY_MAX_TARGET_INSTANCES = 0
    default_params = preview_params(
        target=[{"bk_target_ip": f"192.0.2.{i}", "bk_target_cloud_id": 1} for i in range(1, 101)],
        target_filter_type="query",
        query_configs=[ts_query_config()],
    )
    UnifyQueryRawResource().perform_request(default_params)
    assert "target" in default_params["query_configs"][0]["filter_dict"]

    # 显式开启上限后按配置拦截并返回 HTTP 400
    settings.UNIFY_QUERY_MAX_TARGET_INSTANCES = 50
    params = preview_params(
        target=[{"bk_target_ip": f"192.0.2.{i}", "bk_target_cloud_id": 1} for i in range(1, 101)],
        target_filter_type="query",
        query_configs=[ts_query_config()],
    )

    with pytest.raises(UnifyQueryLimitError) as exc_info:
        UnifyQueryRawResource().perform_request(params)
    assert exc_info.value.status_code == 400


@pytest.mark.parametrize(
    "overrides",
    [
        {"query_configs": [ts_query_config()], "functions": [{"id": "topk", "params": [{"id": "k", "value": "5"}]}]},
        {"query_configs": [ts_query_config()], "expression": "sum(a)"},
        {"query_configs": [ts_query_config(functions=[{"id": "top", "params": [{"id": "n", "value": "5"}]}])]},
        {"query_configs": [ts_query_config(functions=[{"id": "topk", "params": [{"id": "k", "value": "5"}]}])]},
    ],
)
def test_auto_mode_keeps_pre_filter_for_ranking_and_aggregation(preview_backend, mocker, overrides):
    # 存在排序（top/bottom/topk）或聚合表达式时，大分组不能降级到后置过滤，否则会算错排序/聚合。
    mocker.patch("monitor_web.grafana.resources.unify_query.RankProcessor.process_params", side_effect=lambda p: p)
    params = preview_params(
        target=[{"bk_target_ip": f"192.0.2.{i}", "bk_target_cloud_id": 1} for i in range(1, 101)],
        target_filter_type="auto",
        **overrides,
    )

    UnifyQueryRawResource().perform_request(params)

    assert "target" in params["query_configs"][0]["filter_dict"]
    assert params["post_query_filter_dict"] == {}


def test_auto_mode_keeps_pre_filter_for_query_reference_truncation(preview_backend):
    # query_reference 会把 limit 下推到下游截断，auto 模式大分组必须保留前置过滤，避免先截断再过滤丢失目标数据。
    params = preview_params(
        target=[{"bk_target_ip": f"192.0.2.{i}", "bk_target_cloud_id": 1} for i in range(1, 101)],
        target_filter_type="auto",
        query_method="query_reference",
        limit=10,
        query_configs=[ts_query_config()],
    )

    GraphUnifyQueryResource()._perform_query(params, query_method_name="query_reference")

    assert "target" in params["query_configs"][0]["filter_dict"]
    assert params["post_query_filter_dict"] == {}


def test_auto_mode_preserves_prometheus_post_filter_for_100_groups(preview_backend):
    # 原生 PromQL 不消费列表型 filter_dict["target"]；命中 >=100 条件组基线时维持后置过滤，不返回目标外曲线。
    params = preview_params(
        target=[{"bk_target_ip": "192.0.2.10", "bk_target_cloud_id": cloud} for cloud in range(100)],
        target_filter_type="auto",
        query_configs=[
            {
                "data_source_label": "prometheus",
                "data_type_label": "time_series",
                "promql": "up",
                "group_by": ["bk_target_ip", "bk_target_cloud_id"],
                "interval": 60,
            }
        ],
    )

    result = UnifyQueryRawResource().perform_request(params)

    assert "target" in params["post_query_filter_dict"]
    assert "target" not in params["query_configs"][0]["filter_dict"]
    assert [point["id"] for point in result["series"]] == ["first", "cross-cloud"]
