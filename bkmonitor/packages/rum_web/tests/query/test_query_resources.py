"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import inspect
from unittest.mock import MagicMock, patch

import pytest

from bkmonitor.data_source import q_to_dict
from bkmonitor.data_source.utils.apm import FilterOperator
from bkmonitor.data_source.utils.query import BaseQuery
from constants.apm import ApmGlobalTablePrefix
from core.drf_resource import Resource
from rum_web.handlers.query.base import BaseRumQuery
from rum_web.query.resources import (
    RumFieldStatisticsGraphResource,
    RumFieldStatisticsInfoResource,
    RumFieldsOptionValuesResource,
    RumFieldsTopKResource,
    RumGenerateQueryStringResource,
    RumRecordDetailResource,
    RumRecordsResource,
    RumStatisticsResource,
    RumTimeSeriesResource,
    RumTotalResource,
    RumViewConfigResource,
)
from rum_web.query.serializers import (
    BaseRumRequestSerializer,
    BaseRumTimeRangeSerializer,
    BaseRumSearchSerializer,
    FilterSerializer,
    QueryStringFilterSerializer,
    RumFieldsOptionValuesRequestSerializer,
    RumFieldsTopKRequestSerializer,
    RumFieldStatisticsGraphRequestSerializer,
    RumFieldStatisticsInfoRequestSerializer,
    RumGenerateQueryStringRequestSerializer,
    RumRecordsRequestSerializer,
    RumStatisticsRequestSerializer,
    RumViewConfigRequestSerializer,
)
from rum_web.query.views import SearchViewSet


# ─────────────────────────────────────────────────────────────────────────────
# [a] 9 个 URL、HTTP 方法、Resource 和 Level 方法一一对应
# ─────────────────────────────────────────────────────────────────────────────

EXPECTED_ROUTES = [
    # (endpoint, http_method, resource_class, level_method)
    ("list_records", "POST", RumRecordsResource, "list_records"),
    ("time_series", "POST", RumTimeSeriesResource, "time_series"),
    ("total", "POST", RumTotalResource, "total"),
    ("view_config", "GET", RumViewConfigResource, "view_config"),
    ("get_fields_option_values", "POST", RumFieldsOptionValuesResource, "get_fields_option_values"),
    ("generate_query_string", "POST", RumGenerateQueryStringResource, "generate_query_string"),
    ("fields_topk", "POST", RumFieldsTopKResource, "field_topk"),
    ("field_statistics_info", "POST", RumFieldStatisticsInfoResource, "field_statistics_info"),
    ("field_statistics_graph", "POST", RumFieldStatisticsGraphResource, "field_statistics_graph"),
    ("record_detail", "POST", RumRecordDetailResource, "record_detail"),
    ("statistics", "POST", RumStatisticsResource, "statistics"),
]


class TestResourceRoutes:
    """[a] URL、HTTP 方法、Resource 和 Level 方法一一对应"""

    def test_search_viewset_has_resource_routes(self):
        assert hasattr(SearchViewSet, "resource_routes")
        assert len(SearchViewSet.resource_routes) > 0

    @pytest.mark.parametrize("endpoint,http_method,resource_cls,_level_method", EXPECTED_ROUTES)
    def test_route_registered(self, endpoint, http_method, resource_cls, _level_method):
        """每个 endpoint 都在 resource_routes 中注册"""
        routes = SearchViewSet.resource_routes
        matched = [r for r in routes if r.endpoint == endpoint]
        assert matched, f"endpoint '{endpoint}' 未在 SearchViewSet.resource_routes 中注册"

    @pytest.mark.parametrize("endpoint,http_method,resource_cls,_level_method", EXPECTED_ROUTES)
    def test_route_http_method(self, endpoint, http_method, resource_cls, _level_method):
        """每个 endpoint 的 HTTP 方法正确"""
        routes = SearchViewSet.resource_routes
        matched = [r for r in routes if r.endpoint == endpoint]
        assert matched
        assert matched[0].method.upper() == http_method

    @pytest.mark.parametrize("endpoint,http_method,resource_cls,_level_method", EXPECTED_ROUTES)
    def test_route_resource_class(self, endpoint, http_method, resource_cls, _level_method):
        """每个 endpoint 绑定的 Resource 类正确"""
        routes = SearchViewSet.resource_routes
        matched = [r for r in routes if r.endpoint == endpoint]
        assert matched
        assert matched[0].resource_class is resource_cls

    @pytest.mark.parametrize("endpoint,http_method,resource_cls,level_method", EXPECTED_ROUTES)
    def test_resource_calls_level_method(self, endpoint, http_method, resource_cls, level_method):
        """Resource.perform_request 内部调用了对应的 Level 方法"""
        source = inspect.getsource(resource_cls.perform_request)
        assert level_method in source, f"{resource_cls.__name__}.perform_request 未调用 Level 方法 '{level_method}'"

    def test_download_topk_endpoint_exists(self):
        """download_topk 通过 @action 注册，不在 resource_routes 中"""
        assert hasattr(SearchViewSet, "download_topk")
        assert callable(SearchViewSet.download_topk)


# ─────────────────────────────────────────────────────────────────────────────
# [b] Resource 不依赖公共基类
# ─────────────────────────────────────────────────────────────────────────────


class TestResourceNoBases:
    """[b] Resource 不依赖公共基类（直接继承 Resource）"""

    @pytest.mark.parametrize(
        "resource_cls",
        [
            RumRecordsResource,
            RumViewConfigResource,
            RumFieldsOptionValuesResource,
            RumGenerateQueryStringResource,
            RumFieldsTopKResource,
            RumFieldStatisticsInfoResource,
            RumFieldStatisticsGraphResource,
        ],
    )
    def test_resource_inherits_directly_from_resource(self, resource_cls):
        assert issubclass(resource_cls, Resource)
        # 直接父类只有 Resource，不存在中间公共基类
        direct_bases = resource_cls.__bases__
        assert Resource in direct_bases, f"{resource_cls.__name__} 应直接继承 Resource"


# ─────────────────────────────────────────────────────────────────────────────
# [c] 请求协议不接受 extra_config，客户端无法覆盖 Level 配置
# ─────────────────────────────────────────────────────────────────────────────


class TestRequestProtocolNoExtraConfig:
    """[c] 请求序列化器不暴露 extra_config 字段"""

    @pytest.mark.parametrize(
        "serializer_cls",
        [
            RumRecordsRequestSerializer,
            RumViewConfigRequestSerializer,
            RumFieldsOptionValuesRequestSerializer,
            RumGenerateQueryStringRequestSerializer,
            RumFieldsTopKRequestSerializer,
            RumFieldStatisticsInfoRequestSerializer,
            RumFieldStatisticsGraphRequestSerializer,
        ],
    )
    def test_serializer_has_no_extra_config_field(self, serializer_cls):
        s = serializer_cls()
        assert "extra_config" not in s.fields, f"{serializer_cls.__name__} 不应暴露 extra_config 字段"


@pytest.mark.parametrize(
    "field_name", ["attributes.view.loading_time", "attributes.view.custom_timings.checkout_ready"]
)
def test_duration_statistics_graph_counts_records_at_raw_bounds(mocker, field_name):
    durations = [10.125, 10.1269]
    field = {"field_name": field_name, "field_type": "double"}
    params = {"bk_biz_id": 2, "app_name": "my_app", "start_time": 1000, "end_time": 2000, "field": field}
    mock_app = MagicMock(bk_biz_id=2, app_name="my_app", span_result_table_id="bk_rum.default.span", retention_days=7)
    mocker.patch("rum_web.query.resources._get_application", return_value=mock_app)
    topk = mocker.patch.object(BaseRumQuery, "query_field_topk")

    def aggregate(start_time, end_time, field_name, method, filters, query_string):
        if method == "count":
            interval = filters[-1]
            assert interval["key"] == field["field_name"]
            assert interval["operator"] == FilterOperator.BETWEEN
            left, right = interval["value"]
            return sum(left <= duration < right for duration in durations)
        return {"min": min(durations), "max": max(durations), "avg": sum(durations) / len(durations)}[method]

    aggregate_mock = mocker.patch.object(BaseRumQuery, "query_field_aggregated_value", side_effect=aggregate)

    info = RumFieldStatisticsInfoResource().request(params)
    assert sorted(call.args[3] for call in aggregate_mock.call_args_list) == ["avg", "max", "min"]
    assert set(info) == {"value_analysis"}
    bounds = info["value_analysis"]
    graph_field = {**field, "values": [bounds["min"], bounds["max"], info.get("distinct_count"), 15]}
    graph = RumFieldStatisticsGraphResource().request({**params, "field": graph_field})

    assert sum(count for count, _ in graph["series"][0]["datapoints"]) == len(durations)
    assert (bounds["min"], bounds["max"]) == tuple(durations)
    topk.assert_not_called()


def test_duration_statistics_graph_preserves_counts_across_drilldowns(mocker):
    field = {"field_name": "elapsed_time", "field_type": "long"}
    params = {"bk_biz_id": 2, "app_name": "my_app", "start_time": 1000, "end_time": 2000, "field": field}
    mock_app = MagicMock(bk_biz_id=2, app_name="my_app", span_result_table_id="bk_rum.default.span", retention_days=7)
    mocker.patch("rum_web.query.resources._get_application", return_value=mock_app)
    topk = mocker.patch.object(BaseRumQuery, "query_field_topk")
    durations = range(10_000)

    def aggregate(start_time, end_time, field_name, method, filters, query_string):
        assert (start_time, end_time) == (params["start_time"], params["end_time"])
        matching = durations
        for condition in filters:
            assert condition["key"] == field["field_name"]
            assert condition["operator"] == FilterOperator.BETWEEN
            left, right = map(int, condition["value"])
            matching = [duration for duration in matching if left <= duration < right]
        if method == "count":
            assert field_name == "_index"
            return len(matching)
        assert field_name == field["field_name"]
        return {"min": min, "max": max, "avg": lambda values: sum(values) / len(values)}[method](matching)

    mocker.patch.object(BaseRumQuery, "query_field_aggregated_value", side_effect=aggregate)

    filters = []
    parent_count = len(durations)
    for expected_count in (10_000, 1000, 100, 10, 1):
        info = RumFieldStatisticsInfoResource().request({**params, "filters": filters})
        assert "distinct_count" not in info
        bounds = info["value_analysis"]
        graph_field = {**field, "values": [bounds["min"], bounds["max"], info.get("distinct_count"), 15]}
        graph = RumFieldStatisticsGraphResource().request({**params, "field": graph_field, "filters": filters})
        datapoints = graph["series"][0]["datapoints"]
        assert sum(count for count, _ in datapoints) == parent_count == expected_count
        if expected_count == 1:
            assert datapoints == [[1, "0-1"]]
            break
        parent_count, interval = next((count, interval) for count, interval in datapoints if count > 0)
        filters.append({"key": field["field_name"], "operator": FilterOperator.BETWEEN, "value": interval.split("-")})

    topk.assert_not_called()


# ─────────────────────────────────────────────────────────────────────────────
# [d] view_config 保留 origin_field，顶层维护全量字段，分组通过字段名引用
# ─────────────────────────────────────────────────────────────────────────────


class TestViewConfigProtocol:
    """[d] view_config 协议结构验证"""

    # mock _query_info_fields 返回的原始字段列表，模拟 ES mapping 查询结果
    MOCK_INFO_FIELDS = [
        {
            "field_name": "span_name",
            "field_type": "keyword",
            "origin_field": "span_name",
            "is_agg": True,
            "is_analyzed": False,
            "is_case_sensitive": True,
            "wildcard_case_insensitive": False,
            "tokenize_on_chars": [],
        },
        {
            "field_name": "attributes.span_type",
            "field_type": "keyword",
            "origin_field": "attributes",
            "is_agg": True,
            "is_analyzed": False,
            "is_case_sensitive": True,
            "wildcard_case_insensitive": False,
            "tokenize_on_chars": [],
        },
    ]

    @pytest.fixture
    def view_config_result(self, mocker):
        """mock 掉 DB 查询和 ES 字段查询，直接调用 RumViewConfigResource 获取返回值"""
        mock_app = MagicMock()
        mock_app.bk_biz_id = 2
        mock_app.app_name = "my_app"
        mock_app.span_result_table_id = "bk_rum.default.span"
        mock_app.retention_days = 7
        mocker.patch("rum_web.query.resources._get_application", return_value=mock_app)
        mocker.patch.object(BaseQuery, "_query_info_fields", return_value=self.MOCK_INFO_FIELDS)

        return RumViewConfigResource().perform_request({"bk_biz_id": 2, "app_name": "my_app", "mode": "span"})

    def test_view_config_fields_have_origin_field(self, view_config_result):
        """每个字段都应包含 origin_field"""
        for field in view_config_result["fields"]:
            assert "origin_field" in field, f"字段 {field['field_name']} 缺少 origin_field"

    def test_view_config_groups_reference_field_names(self, view_config_result):
        """分组通过 field_names 引用字段，而非内嵌完整字段信息"""
        for group in view_config_result["groups"]:
            assert "field_names" in group
            assert isinstance(group["field_names"], list)
            for field_name in group["field_names"]:
                assert isinstance(field_name, str)

    def test_view_config_has_all_required_keys(self, view_config_result):
        required_keys = {
            "default_sort",
            "fields",
            "groups",
            "display_fields",
            "resident_fields",
            "span_type_display_fields",
            "span_type_resident_fields",
        }
        assert required_keys.issubset(view_config_result.keys())

    def test_view_config_resident_fields_is_str_list(self, view_config_result):
        """resident_fields 应为字段名字符串列表"""
        resident_fields = view_config_result["resident_fields"]
        assert isinstance(resident_fields, list)
        for field_name in resident_fields:
            assert isinstance(field_name, str)
        assert resident_fields[1] == "links.trace_id"
        assert "trace_id" not in resident_fields
        assert "status.code" in resident_fields
        assert "attributes.outcome.type" not in resident_fields
        fields = {field["field_name"]: field for field in view_config_result["fields"]}
        assert fields["trace_id"]["is_searchable"]
        assert fields["links.trace_id"]["is_searchable"]
        assert not fields["links.trace_id"]["is_agg"]
        assert fields["status.code"]["field_type"] == "long"
        assert [option["value"] for option in fields["status.code"]["option_values"]] == [0, 1, 2]
        assert "attributes.outcome.type" not in fields

    def test_view_config_nested_field_origin_field_is_top_level(self, view_config_result):
        """嵌套字段的 origin_field 应为顶层字段名"""
        nested_field = next(f for f in view_config_result["fields"] if "." in f["field_name"])
        top_level = nested_field["field_name"].split(".")[0]
        assert nested_field["origin_field"] == top_level


# ─────────────────────────────────────────────────────────────────────────────
# [e] Span 视图返回按类型配置的默认列与分组适用范围
# ─────────────────────────────────────────────────────────────────────────────


class TestSpanViewConfig:
    """[e] Span 视图 span_type_display_fields 和 groups.supported_span_types"""

    def test_span_type_display_fields_is_dict(self):
        from semconv.rum.constants import RumSpanType
        from rum_web.handlers.level.span import SpanLevelHandler

        handler = SpanLevelHandler(
            [
                __import__(
                    "bkmonitor.data_source.utils.apm", fromlist=["TraceDatasourceTarget"]
                ).TraceDatasourceTarget.build(bk_biz_id=2, app_name="my_app", table_id="bk_rum.default.span")
            ]
        )
        with patch.object(handler.query, "query_fields", return_value={}):
            config = handler.view_config(start_time=None, end_time=None)

        assert isinstance(config["span_type_display_fields"], dict)
        for span_type in RumSpanType:
            assert span_type.value in config["span_type_display_fields"]

    def test_resident_fields_are_registered_and_independent_from_columns(self):
        from bkmonitor.data_source.utils.apm import TraceDatasourceTarget
        from rum_web.handlers.level.span import SpanLevelHandler
        from semconv.rum.constants import RumSpanType
        from semconv.rum.trace import SpanSpec

        handler = SpanLevelHandler(
            [TraceDatasourceTarget.build(bk_biz_id=2, app_name="my_app", table_id="bk_rum.default.span")]
        )
        with patch.object(handler.query, "query_fields", return_value={}):
            config = handler.view_config(start_time=None, end_time=None)

        resident_fields = config["span_type_resident_fields"]
        assert set(resident_fields) == set(RumSpanType.values())
        assert all(0 < len(fields) <= 8 for fields in resident_fields.values())
        registered_fields = {field.get_full_field_name() for field in SpanSpec.fields() if field.is_real}
        for fields in [config["resident_fields"], *resident_fields.values()]:
            assert fields
            assert len(set(fields)) == len(fields)
            assert set(fields) <= registered_fields
            assert "end_time" not in fields
            assert "attributes.span_type" not in fields

        # 页面生命周期 Span 的时长不能代表页面加载耗时，指标筛选也不能使用 Span 时长。
        assert "attributes.view.loading_time" in resident_fields["view"]
        assert "elapsed_time" not in resident_fields["view"]
        assert "attributes.vital.metric" in resident_fields["vital"]
        assert "elapsed_time" not in resident_fields["vital"]
        assert "attributes.action.frustration.type" in resident_fields["action"]

        # 修改一次响应里的常驻配置不能污染枚举默认值或表格列配置。
        resident_fields["resource"].clear()
        assert RumSpanType.RESOURCE.resident_fields
        assert config["span_type_display_fields"]["resource"] == RumSpanType.RESOURCE.display_fields

    def test_groups_have_supported_span_types(self):
        from rum_web.handlers.level.span import SpanLevelHandler
        from bkmonitor.data_source.utils.apm import TraceDatasourceTarget

        handler = SpanLevelHandler(
            [TraceDatasourceTarget.build(bk_biz_id=2, app_name="my_app", table_id="bk_rum.default.span")]
        )
        with patch.object(handler.query, "query_fields", return_value={}):
            config = handler.view_config(start_time=None, end_time=None)

        for group in config["groups"]:
            assert "supported_span_types" in group
            assert isinstance(group["supported_span_types"], list)


# ─────────────────────────────────────────────────────────────────────────────
# [f] semconv 只补充别名、单位和枚举选项
# ─────────────────────────────────────────────────────────────────────────────


class TestQueryFieldsSemconvEnrichment:
    """[f] query_fields 通过 SpanSpec 补充 field_alias / field_unit / field_display_type / option_values / is_real"""

    @staticmethod
    def _build_query():
        from bkmonitor.data_source.utils.apm import TraceDatasourceTarget
        from rum_web.handlers.query.span import SpanQuery

        target = TraceDatasourceTarget.build(bk_biz_id=2, app_name="my_app", table_id="bk_rum.default.span")
        return SpanQuery([target])

    def test_enriches_alias_unit_display_type_and_is_real(self, mocker):
        from semconv.rum.trace import SpanSpec

        base_fields = {
            "elapsed_time": {"field_name": "elapsed_time", "field_type": "long", "origin_field": "elapsed_time"},
            "start_time": {"field_name": "start_time", "field_type": "date", "origin_field": "start_time"},
            "attributes.vital.value": {
                "field_name": "attributes.vital.value",
                "field_type": "double",
                "origin_field": "attributes",
            },
        }
        mocker.patch.object(BaseQuery, "_query_fields", return_value=base_fields)

        result = self._build_query().query_fields(None, None)

        elapsed_spec = SpanSpec.from_field("elapsed_time")
        assert result["elapsed_time"]["field_alias"] == (elapsed_spec.field_alias or "elapsed_time")
        assert result["elapsed_time"]["field_unit"] == elapsed_spec.field_unit
        assert result["elapsed_time"]["is_real"] is True

        # start_time 含 DATETIME 展示类型
        assert result["start_time"]["field_display_type"] == "datetime"
        assert result["start_time"]["is_real"] is True
        assert result["attributes.vital.value"]["field_unit"] == "vital"
        assert result["attributes.vital.value"]["field_display_type"] == "duration"

    def test_enriches_option_values_from_enum(self, mocker):
        from semconv.rum.constants import RumSpanType

        base_fields = {
            "attributes.span_type": {
                "field_name": "attributes.span_type",
                "field_type": "keyword",
                "origin_field": "attributes",
            },
        }
        mocker.patch.object(BaseQuery, "_query_fields", return_value=base_fields)

        result = self._build_query().query_fields(None, None)

        option_values = result["attributes.span_type"]["option_values"]
        assert isinstance(option_values, list)
        assert all("value" in item and "alias" in item for item in option_values)

        registered_values = {item["value"] for item in option_values}
        for span_type in RumSpanType:
            assert span_type.value in registered_values

    def test_unknown_field_keeps_name_as_alias_without_extra_keys(self, mocker):
        base_fields = {
            "unknown.field": {"field_name": "unknown.field", "field_type": "keyword", "origin_field": "unknown"},
        }
        mocker.patch.object(BaseQuery, "_query_fields", return_value=base_fields)

        result = self._build_query().query_fields(None, None)

        # 未注册字段：别名为字段名本身，且不上浮单位 / 枚举候选值
        assert result["unknown.field"]["field_alias"] == "unknown.field"
        assert "field_unit" not in result["unknown.field"]
        assert "option_values" not in result["unknown.field"]
        assert result["unknown.field"]["is_real"] is True


# ─────────────────────────────────────────────────────────────────────────────
# 序列化器继承链测试
# ─────────────────────────────────────────────────────────────────────────────


class TestSerializerInheritance:
    """请求序列化器按「应用上下文 → 时间范围 → 检索条件」单链继承"""

    def test_filter_serializer_value_is_string_list(self):
        """FilterSerializer.value 收敛为字符串列表（child=CharField，只接受字符串）"""
        s = FilterSerializer(data={"key": "span_name", "operator": "equal", "value": ["100", "true"]})
        assert s.is_valid(), s.errors
        assert all(isinstance(v, str) for v in s.validated_data["value"])

    def test_filter_serializer_coerces_int_to_string(self):
        """FilterSerializer.value 的 CharField 会将整数强制转换为字符串（DRF 默认行为）"""
        s = FilterSerializer(data={"key": "elapsed_time", "operator": "gt", "value": [100]})
        assert s.is_valid(), s.errors
        assert s.validated_data["value"] == ["100"]

    def test_query_string_filter_serializer_value_preserves_type(self):
        """QueryStringFilterSerializer.value 保留 JSON 原类型"""
        s = QueryStringFilterSerializer(data={"key": "elapsed_time", "operator": "gt", "value": [100, True]})
        s.is_valid()
        values = s.validated_data["value"]
        assert 100 in values
        assert True in values

    def test_base_rum_request_serializer_has_mode(self):
        s = BaseRumRequestSerializer()
        assert "mode" in s.fields
        assert "bk_biz_id" in s.fields
        assert "app_name" in s.fields

    def test_base_rum_time_range_serializer_inherits_base(self):
        assert issubclass(BaseRumTimeRangeSerializer, BaseRumRequestSerializer)

    def test_base_rum_search_serializer_inherits_time_range(self):
        assert issubclass(BaseRumSearchSerializer, BaseRumTimeRangeSerializer)

    def test_records_serializer_inherits_search(self):
        assert issubclass(RumRecordsRequestSerializer, BaseRumSearchSerializer)

    def test_view_config_serializer_allows_optional_time(self):
        """view_config 的 start_time / end_time 允许不传"""
        s = RumViewConfigRequestSerializer(data={"bk_biz_id": 2, "app_name": "my_app", "mode": "span"})
        assert s.is_valid(), s.errors

    def test_generate_query_string_serializer_inherits_base_not_time_range(self):
        """generate_query_string 直接继承 BaseRumRequestSerializer，不需要时间范围"""
        assert issubclass(RumGenerateQueryStringRequestSerializer, BaseRumRequestSerializer)
        assert not issubclass(RumGenerateQueryStringRequestSerializer, BaseRumTimeRangeSerializer)

    def test_generate_query_string_uses_json_filter(self):
        """generate_query_string 使用 QueryStringFilterSerializer，保留 JSON 原类型"""
        s = RumGenerateQueryStringRequestSerializer()
        filters_field = s.fields["filters"]
        child_serializer = filters_field.child
        assert isinstance(child_serializer, QueryStringFilterSerializer)


class TestRumRecordDetailResource:
    def test_request_serializer_requires_record_id(self):
        from rum_web.query.serializers import RumRecordDetailRequestSerializer

        serializer = RumRecordDetailRequestSerializer(data={"bk_biz_id": 2, "app_name": "my_app"})
        assert not serializer.is_valid()
        assert "record_id" in serializer.errors
        assert set(serializer.fields) == {"bk_biz_id", "app_name", "mode", "record_id"}

    def test_resource_preserves_original_record(self, mocker):
        from types import SimpleNamespace
        from rum_web.handlers.query.span import SpanQuery

        application = SimpleNamespace(
            bk_biz_id=2, app_name="my_app", span_result_table_id="bk_rum.default.span", retention_days=7
        )
        get_application = mocker.patch("rum_web.query.resources._get_application", return_value=application)
        span = {
            "span_id": "id",
            "attributes": {"span_type": "error"},
            "events": [{"name": "exception", "attributes": {"exception.type": "TypeError"}}],
        }
        query_detail = mocker.patch.object(SpanQuery, "query_detail", return_value=span)
        result = RumRecordDetailResource().perform_request(
            {"bk_biz_id": 2, "app_name": "my_app", "mode": "span", "record_id": "id"}
        )
        get_application.assert_called_once_with(2, "my_app")
        query_detail.assert_called_once_with("id")
        assert result["origin_data"] is span
        key_info = next(section for section in result["sections"] if section["key"] == "key_info")
        assert key_info["data"]["error_type"] == {"events.attributes.exception.type": "TypeError"}

    @pytest.mark.parametrize(
        "session_user, close_time, view_activity, expected_user",
        [
            pytest.param(None, None, [(3000, "alice"), (4000, ""), (3500, "bob")], "bob", id="open-session"),
            (None, None, [(3000, None), (None, None)], None),
            (None, None, [(900, None)], None),
            (None, None, [], None),
            ("alice", None, [(3000, "bob")], "alice"),
            (None, 2000, [(3000, "bob")], "bob"),
            ("alice", 2000, [(3000, "bob")], "alice"),
        ],
    )
    def test_session_detail_uses_same_overview_for_both_ids(
        self, mocker, session_user, close_time, view_activity, expected_user
    ):
        table_id = ApmGlobalTablePrefix.SHARED + "test"
        app = MagicMock(bk_biz_id=2, app_name="my_app", span_result_table_id=table_id, retention_days=7)
        mocker.patch("rum_web.query.resources._get_application", return_value=app)
        start = {
            "span_id": "start",
            "span_name": "session.start",
            "start_time": 1000,
            "end_time": 1000,
            "attributes": {"span_type": "session", "session.id": "s1", "session.phase": "start"},
        }
        if session_user:
            start["attributes"]["user.id"] = session_user
        lifecycle = [start]
        if close_time:
            lifecycle.append(
                {
                    **start,
                    "span_id": "end",
                    "span_name": "session.end",
                    "end_time": close_time,
                    "attributes": {**start["attributes"], "session.phase": "end"},
                }
            )
        views = [
            {
                "span_id": f"view-{index}",
                "end_time": end_time,
                "attributes": {"span_type": "view", "session.id": "s1", "user.id": user},
            }
            for index, (end_time, user) in enumerate(view_activity)
        ]

        request_data = {"bk_biz_id": 2, "app_name": "my_app"}
        session_query_results = [lifecycle[-1:], [*views, *lifecycle]]
        query_results = [*session_query_results, [start], *session_query_results]
        with (
            patch.object(BaseQuery, "_query_list", side_effect=query_results) as query_list,
            patch.object(BaseQuery, "_query_statistic_group", return_value=[]),
        ):
            result = RumRecordDetailResource().request({**request_data, "mode": "session", "record_id": "s1"})
            assert query_list.call_count == 2
            span_result = RumRecordDetailResource().request({**request_data, "mode": "span", "record_id": "start"})
            assert query_list.call_count == 5

        for call in query_list.call_args_list:
            config = call.args[0][0].query
            where = q_to_dict(config.where)
            assert config.table_name == table_id
            assert where["bk_biz_id__eq"] == 2 and where["app_name__eq"] == "my_app"

        assert result["span_id"] == span_result["span_id"]
        assert result["overview"] == span_result["overview"]
        assert result["sections"] == span_result["sections"]
        items = {item["field_name"]: item["value"] for item in result["overview"]["items"]}
        assert items["start_time"] == 1000
        assert items["attributes.user.id"] == expected_user
        assert items["end_time"] == close_time
        assert span_result["origin_data"] == lifecycle[-1]
        assert span_result["origin_data"]["attributes"].get("user.id") == session_user
        assert result["origin_data"]["attributes"]["session.id"] == "s1"
        assert result["origin_data"]["attributes"]["user.id"] == expected_user
        assert "span_type" not in result["origin_data"]["attributes"]


# ─────────────────────────────────────────────────────────────────────────────
# [g] RumStatistics 请求协议与服务资源
# ─────────────────────────────────────────────────────────────────────────────


class TestRumStatisticsSerializer:
    """RumStatisticsRequestSerializer 协议与校验逻辑"""

    def test_minimal_valid(self):
        """仅传必填项即可通过校验，baseline 默认补入 time_shifts"""
        s = RumStatisticsRequestSerializer(
            data={
                "bk_biz_id": 2,
                "app_name": "my_app",
                "mode": "span",
                "field": "duration",
                "cal_type": "count",
                "group_name": "origin",
            }
        )
        assert s.is_valid(), s.errors
        assert s.validated_data["time_shifts"] == ["0s"]

    def test_baseline_prepended_and_deduped(self):
        """baseline 与 time_shifts 去重保序，且 baseline 一定在最前"""
        s = RumStatisticsRequestSerializer(
            data={
                "bk_biz_id": 2,
                "app_name": "my_app",
                "mode": "span",
                "field": "duration",
                "cal_type": "count",
                "group_name": "origin",
                "baseline": "1d",
                "time_shifts": ["1d", "7d", "0s"],
            }
        )
        assert s.is_valid(), s.errors
        # 去重保序，baseline "1d" 已在其余 shifts 中，结果保持 ["1d", "7d", "0s"]
        assert s.validated_data["time_shifts"] == ["1d", "7d", "0s"]

    def test_time_shifts_exceed_limit_rejected(self):
        """对比时间点超过 2 个（共 3 个以上 time_shift）校验失败"""
        s = RumStatisticsRequestSerializer(
            data={
                "bk_biz_id": 2,
                "app_name": "my_app",
                "mode": "span",
                "field": "duration",
                "cal_type": "count",
                "group_name": "origin",
                "baseline": "0s",
                "time_shifts": ["1d", "7d", "30d"],
            }
        )
        assert not s.is_valid()
        # validate() 抛出的非字段错误归入 non_field_errors
        assert "non_field_errors" in s.errors

    def test_optional_time_allowed(self):
        """start_time / end_time 允许不传"""
        s = RumStatisticsRequestSerializer(
            data={
                "bk_biz_id": 2,
                "app_name": "my_app",
                "mode": "span",
                "field": "duration",
                "cal_type": "count",
                "group_name": "origin",
            }
        )
        assert s.is_valid(), s.errors
        assert "start_time" not in s.validated_data
        assert "end_time" not in s.validated_data

    def test_interval_min_value(self):
        """interval 必须 >= 1"""
        s = RumStatisticsRequestSerializer(
            data={
                "bk_biz_id": 2,
                "app_name": "my_app",
                "mode": "span",
                "field": "duration",
                "cal_type": "count",
                "group_name": "origin",
                "interval": 0,
            }
        )
        assert not s.is_valid()

    @pytest.mark.parametrize("key", ["baseline", "time_shifts"])
    @pytest.mark.parametrize("shift", ["invalid", "1dextra", "1d\\n", "1ms", "1", "d"])
    def test_invalid_time_shift(self, key, shift):
        data = {"bk_biz_id": 2, "app_name": "my_app", "field": "f", "cal_type": "count", "group_name": "origin"}
        data[key] = shift if key == "baseline" else [shift]
        serializer = RumStatisticsRequestSerializer(data=data)
        assert not serializer.is_valid()
        assert "不支持的时间偏移" in str(serializer.errors)

    @pytest.mark.parametrize("shift", ["0s", "3600s", "0.5h", "1d", "7d", "1M", "1y", "-1h", "+1h"])
    def test_valid_time_shift(self, shift):
        serializer = RumStatisticsRequestSerializer(
            data={
                "bk_biz_id": 2,
                "app_name": "my_app",
                "field": "f",
                "cal_type": "count",
                "group_name": "origin",
                "time_shifts": [shift],
            }
        )
        assert serializer.is_valid(), serializer.errors


class TestRumStatisticsResource:
    """RumStatisticsResource 路由与服务调用"""

    def test_resource_registered_in_viewset(self):
        from rum_web.query.views import SearchViewSet

        matched = [r for r in SearchViewSet.resource_routes if r.endpoint == "statistics"]
        assert matched
        assert matched[0].resource_class is RumStatisticsResource

    def test_perform_request_calls_statistics(self, mocker):
        """perform_request 调用 LevelHandler.statistics 并透传统计参数"""
        mock_app = mocker.MagicMock()
        mock_app.bk_biz_id = 2
        mock_app.app_name = "my_app"
        mock_app.span_result_table_id = "bk_rum.default.span"
        mock_app.retention_days = 7
        mocker.patch("rum_web.query.resources._get_application", return_value=mock_app)

        from bkmonitor.data_source.utils.apm import TraceDatasourceTarget
        from rum_web.handlers.level.span import SpanLevelHandler

        handler = SpanLevelHandler(
            [TraceDatasourceTarget.build(bk_biz_id=2, app_name="my_app", table_id="bk_rum.default.span")]
        )
        mock_statistics = mocker.patch.object(handler, "statistics", return_value={"total": 0, "data": []})
        mocker.patch("rum_web.query.resources.RumLevelHandlerFactory.create", return_value=handler)

        payload = {
            "bk_biz_id": 2,
            "app_name": "my_app",
            "mode": "span",
            "field": "duration",
            "cal_type": "count",
            "group_name": "origin",
            "baseline": "0s",
            "time_shifts": ["0s", "1d"],
            "group_by": ["service"],
            "filters": [],
            "query_string": "",
        }
        result = RumStatisticsResource().perform_request(payload)
        mock_statistics.assert_called_once()
        _, kwargs = mock_statistics.call_args
        assert kwargs["field"] == "duration"
        assert kwargs["cal_type"] == "count"
        assert kwargs["baseline"] == "0s"
        assert kwargs["time_shifts"] == ["0s", "1d"]
        assert kwargs["group_by"] == ["service"]
        assert result == {"total": 0, "data": []}
