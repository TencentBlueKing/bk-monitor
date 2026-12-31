from types import SimpleNamespace
from unittest import mock

from opentelemetry.semconv.trace import SpanAttributes

from apm_web.constants import CategoryCachedEnum
from apm_web.metric.resources import EndpointListResource


def _make_request_data(**overrides):
    base = {
        "bk_biz_id": 2,
        "app_name": "demo_app",
        "start_time": 1700000000,
        "end_time": 1700003600,
        "keyword": "",
        "filter": "",
        "service_name": "",
        "page": 1,
        "page_size": 20,
        "filter_dict": {},
        "filter_fields": {},
        "sort": "",
        "status": "all",
    }
    base.update(overrides)
    return base


def test_list_endpoints_synthesizes_from_metrics_when_db_empty():
    application = SimpleNamespace(bk_biz_id=2, app_name="demo_app")
    endpoints_metric = {
        "GET /orders|2|svc-api||||GET|": {
            "request_count": 120,
            "error_count": 0,
            "avg_duration": 15.0,
            "error_rate": 0.0,
            "apdex": "satisfied",
        },
        "SELECT users|3|svc-api|mysql||||": {
            "request_count": 60,
            "error_count": 3,
            "avg_duration": 8.0,
            "error_rate": 5.0,
        },
        "produce|4|svc-worker||kafka|||orders-topic": {
            "request_count": 20,
            "error_count": 0,
            "avg_duration": 4.0,
            "error_rate": 0.0,
        },
        "internal|task|1|svc-worker|||||": {
            "request_count": 10,
            "error_count": 0,
            "avg_duration": 2.0,
            "error_rate": 0.0,
        },
    }

    resource = EndpointListResource()
    with (
        mock.patch("apm_web.metric.resources.Application.objects.get", return_value=application),
        mock.patch("apm_web.metric.resources.api.apm_api.query_endpoint", return_value=[]),
        mock.patch("apm_web.metric.resources.ENDPOINT_LIST", return_value=endpoints_metric),
        mock.patch("apm_web.metric.resources.ServiceHandler.get_node", return_value=None),
    ):
        endpoints, metric = resource.list_endpoints(_make_request_data(), "")

    assert metric == endpoints_metric
    by_name = {item["endpoint_name"]: item for item in endpoints}
    assert set(by_name) == {"GET /orders", "SELECT users", "produce", "internal|task"}

    http_item = by_name["GET /orders"]
    assert http_item["service_name"] == "svc-api"
    assert http_item["category"] == CategoryCachedEnum.HTTP.value
    assert http_item["category_kind"] == "GET"
    assert http_item["origin_kind"] == 2
    assert http_item["request_count"]["label"] == 120
    assert http_item["status"]["type"] == "success"

    db_item = by_name["SELECT users"]
    assert db_item["category"] == CategoryCachedEnum.DB.value
    assert db_item["category_kind"] == "mysql"
    assert db_item["request_count"]["label"] == 60
    assert db_item["error_count"]["label"] == 3
    assert db_item["status"]["type"] == "failed"
    assert db_item["extra_filter_dict"]["value"] == {"kind": 3, "db_system": "mysql"}

    mq_item = by_name["produce"]
    assert mq_item["category"] == CategoryCachedEnum.MESSAGING.value
    assert mq_item["category_kind"] == "kafka"
    assert mq_item["request_count"]["label"] == 20
    assert mq_item["status"]["type"] == "success"

    pipe_item = by_name["internal|task"]
    assert pipe_item["category"] == CategoryCachedEnum.OTHER.value
    assert pipe_item["category_kind"] == "--"
    assert pipe_item["request_count"]["label"] == 10

    status_count = resource.calc_status_count(endpoints, endpoints_metric)
    assert status_count == {"success": 3, "failed": 1, "disabled": 0}


def test_list_endpoints_deduplicates_with_db_and_respects_filters():
    application = SimpleNamespace(bk_biz_id=2, app_name="demo_app")
    db_endpoints = [
        {
            "endpoint_name": "GET /orders",
            "kind": 2,
            "service_name": "svc-api",
            "category_kind": {"key": SpanAttributes.HTTP_METHOD, "value": "GET"},
            "category": CategoryCachedEnum.HTTP.value,
            "extra_data": None,
            "app_name": "demo_app",
        }
    ]
    endpoints_metric = {
        "GET /orders|2|svc-api||||GET|": {"request_count": 50, "error_count": 0},
        "POST /orders|2|svc-api||||POST|": {"request_count": 30, "error_count": 1},
        "SELECT users|3|svc-api|mysql||||": {"request_count": 20, "error_count": 0},
    }

    resource = EndpointListResource()
    with (
        mock.patch("apm_web.metric.resources.Application.objects.get", return_value=application),
        mock.patch("apm_web.metric.resources.api.apm_api.query_endpoint", return_value=db_endpoints),
        mock.patch("apm_web.metric.resources.ENDPOINT_LIST", return_value=endpoints_metric),
        mock.patch("apm_web.metric.resources.ServiceHandler.get_node", return_value=None),
    ):
        endpoints, _ = resource.list_endpoints(_make_request_data(filter=CategoryCachedEnum.HTTP.value), "")

    assert [item["endpoint_name"] for item in endpoints] == ["GET /orders", "POST /orders"]
    assert endpoints[0]["request_count"]["label"] == 50
    assert endpoints[1]["request_count"]["label"] == 30


def test_list_endpoints_synthesizes_remote_service_and_skips_unscoped_instance_fallback():
    application = SimpleNamespace(bk_biz_id=2, app_name="demo_app")
    remote_node = {
        "topo_key": "http:remote.example",
        "extra_data": {"kind": "remote_service", "category": "http", "predicate_value": "remote.example"},
    }
    remote_metrics = {
        "GET /health|3|caller-a||||GET|": {"request_count": 10, "error_count": 0},
        "GET /health|3|caller-b||||GET|": {"request_count": 5, "error_count": 0},
    }

    resource = EndpointListResource()
    with (
        mock.patch("apm_web.metric.resources.Application.objects.get", return_value=application),
        mock.patch("apm_web.metric.resources.api.apm_api.query_endpoint", return_value=[]),
        mock.patch("apm_web.metric.resources.ServiceHandler.get_service_metric", return_value=remote_metrics),
        mock.patch("apm_web.metric.resources.ServiceHandler.get_node", return_value=remote_node),
    ):
        endpoints, _ = resource.list_endpoints(
            _make_request_data(service_name="http:remote.example"), "http:remote.example"
        )

    assert len(endpoints) == 1
    assert endpoints[0]["service_name"] == "http:remote.example"
    assert endpoints[0]["endpoint_name"] == "GET /health"
    assert endpoints[0]["request_count"]["label"] == 10

    with (
        mock.patch("apm_web.metric.resources.Application.objects.get", return_value=application),
        mock.patch("apm_web.metric.resources.api.apm_api.query_endpoint", return_value=[]),
        mock.patch("apm_web.metric.resources.ENDPOINT_LIST", return_value=remote_metrics),
        mock.patch("apm_web.metric.resources.ServiceHandler.get_node", return_value=None),
    ):
        unscoped_endpoints, _ = resource.list_endpoints(
            _make_request_data(view_options={"bk_instance_id": "inst-1"}),
            "",
        )

    assert unscoped_endpoints == []
