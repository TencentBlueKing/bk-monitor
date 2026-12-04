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

import pytest

from bkmonitor.data_source.utils.apm import APMQueryFilterMixin, TraceDatasourceTarget
from bkmonitor.data_source.utils.query import BaseQuery
from rum_web.handlers.level.span import SpanLevelHandler
from rum_web.handlers.query.span import SpanQuery
from rum_web.query.serializers import RumTimeSeriesRequestSerializer


def _make_target(table_id: str = "bk_rum.default.span") -> TraceDatasourceTarget:
    return TraceDatasourceTarget.build(bk_biz_id=2, app_name="my_app", table_id=table_id)


class TestSpanQuery:
    """test_query.py 验收断言"""

    # [a] Query 复用 BaseQuery
    def test_span_query_inherits_base_query(self):
        assert issubclass(SpanQuery, BaseQuery)

    def test_span_query_inherits_apm_filter_mixin(self):
        assert issubclass(SpanQuery, APMQueryFilterMixin)

    # [b] 接收 list[TraceDatasourceTarget]
    def test_accepts_data_sources_list(self):
        data_sources = [_make_target()]
        query = SpanQuery(data_sources)
        assert query.data_sources is data_sources

    def test_accepts_multiple_data_sources(self):
        data_sources = [_make_target("bk_rum.biz2.span"), _make_target("bk_rum.biz3.span")]
        query = SpanQuery(data_sources)
        assert len(query.data_sources) == 2

    # [c] 具备 7 项原子能力（均为公开方法）
    @pytest.mark.parametrize(
        "method_name",
        [
            "query_list",
            "query_total",
            "query_field_topk",
            "query_option_values",
            "query_graph_config",
            "query_field_aggregated_value",
            "query_fields",
        ],
    )
    def test_has_public_query_method(self, method_name: str):
        assert hasattr(SpanQuery, method_name), f"SpanQuery 缺少公开查询方法: {method_name}"
        assert callable(getattr(SpanQuery, method_name))

    def test_query_list_signature(self):
        sig = inspect.signature(SpanQuery.query_list)
        params = list(sig.parameters)
        assert "start_time" in params
        assert "end_time" in params
        assert "offset" in params
        assert "limit" in params
        assert "filters" in params
        assert "query_string" in params
        assert "sort" in params

    def test_query_field_topk_signature(self):
        sig = inspect.signature(SpanQuery.query_field_topk)
        params = list(sig.parameters)
        assert "field" in params
        assert "limit" in params

    def test_query_fields_signature(self):
        sig = inspect.signature(SpanQuery.query_fields)
        params = list(sig.parameters)
        assert "start_time" in params
        assert "end_time" in params

    def test_default_sort_defined(self):
        assert SpanQuery.DEFAULT_SORT == ["-end_time"]

    def test_default_time_field_defined(self):
        assert SpanQuery.DEFAULT_TIME_FIELD == "end_time"


class TestSpanQueryDetail:
    @pytest.mark.parametrize("records", [[], [{"span_id": "id", "attributes": {"span_type": "resource"}}]])
    def test_query_detail_returns_record_or_empty_dict(self, records, mocker):
        from bkmonitor.data_source.utils.apm import FilterOperator

        query = SpanQuery([_make_target()])
        query_list = mocker.patch.object(query, "query_list", return_value=records)
        result = query.query_detail("id")
        assert result == (records[0] if records else {})
        query_list.assert_called_once_with(
            start_time=None,
            end_time=None,
            offset=0,
            limit=1,
            filters=[{"key": "span_id", "value": ["id"], "operator": FilterOperator.EQUAL}],
        )

    def test_list_query_requires_explicit_range_and_pagination(self):
        query = SpanQuery([_make_target()])
        with pytest.raises(TypeError):
            query.query_list()


START, END = 1786000000, 1786003600
ID_FILTER = {"key": "attributes.session.id", "operator": "equal", "value": ["s1"]}
ERROR_FILTER = {"key": "attributes.span_type", "operator": "equal", "value": ["error"]}


class TestIsIdQuery:
    @pytest.mark.parametrize(
        "query_string,expected",
        [
            # 冒号后有无空格、值有无引号都应识别
            ('span_id: "abc"', True),
            ('span_id:"abc"', True),
            ("span_id: abc", True),
            ("span_id :abc", True),
            ('(span_id: "abc")', True),
            ('attributes.session.id: "s1"', True),
            ("attributes.view.id:v1", True),
            # 引号内的运算符、字段名和连字符不是语法。
            ('status.code: 2 AND attributes.session.id: "s1"', True),
            ('span_id: "a-1" AND resource.url: "/foo-bar"', True),
            (r'message: "NOT FOUND OR \"bad\"" AND span_id: "a"', True),
            (r'message: "span_id: \"a\" AND name: x"', False),
            # OR 的每个分支都必须受约束，AND 只需一个必选条件锁定 ID。
            ('attributes.view.id: "v1" OR name: x', False),
            ("attributes.view.id:v1 OR name: x", False),
            ('span_id: "a" OR attributes.view.id: "v1"', True),
            ('span_id: "a" AND (name: x OR status.code: 2)', True),
            ('(span_id: "a" AND name: x) OR (span_id: "b" AND name: y)', True),
            ('(span_id: "a" AND name: x) OR (name: y AND status.code: 2)', False),
            ('NOT span_id: "a" AND span_id: "b"', True),
            ('span_id: "a" AND name: [a TO b]', True),
            ('span_id: "a" AND duration: >=10', True),
            # 不推测隐式连接、符号写法或未分组的混合运算符。
            ('span_id: "a" name: x', False),
            ('span_id: "a" AND name: x status.code: 2', False),
            ('span_id: "a" || name: x', False),
            ('span_id: "a" AND name:x||y', False),
            ('span_id: "a" AND NOT name:x||y', False),
            ('span_id: "a" AND name: x OR span_id: "b"', False),
            ('span_id: "a" AND', False),
            # 同一 ID 字段下的精确值组
            ('span_id: ("a" OR "b")', True),
            ('span_id: ("a" AND "b")', True),
            ('span_id: ("a" OR "AND") AND name: "x"', True),
            ('span_id: ("a" OR "b*")', False),
            ('span_id: ("a" "b") AND attributes.view.id: "v1"', False),
            ('span_id: ("a" OR)', False),
            ('span_id: ("a" OR "b") OR name: "x"', False),
            ('message: "mentions span_id: abc"', False),
            # 字段名前缀不同：不能被当成 span_id
            ('parent_span_id: "abc"', False),
            ('attributes.parent_span_id: "abc"', False),
            ('x.span_id: "abc"', False),
            ('span_id_x: "abc"', False),
            # 取反
            ('NOT span_id: "abc"', False),
            ('NOT (span_id: "abc")', False),
            ('NOT span_id: ("a" OR "b")', False),
            ('-span_id: "abc"', False),
            ("!span_id: abc", False),
            # 通配、空值、范围
            ('span_id: "abc*"', False),
            ("span_id: abc*", False),
            ('span_id: "a?c"', False),
            ('span_id: ""', False),
            ("span_id: [a TO b]", False),
            ("", False),
            (None, False),
        ],
    )
    def test_query_string(self, query_string, expected):
        assert SpanQuery.is_id_query(None, query_string) is expected

    @pytest.mark.parametrize(
        "filters,expected",
        [
            ([ID_FILTER], True),
            ([{"key": "span_id", "operator": "equal", "value": ["a"]}], True),
            ([{"key": "span_id", "operator": "not_equal", "value": ["a"]}], False),
            ([{"key": "parent_span_id", "operator": "equal", "value": ["a"]}], False),
            ([{**ID_FILTER, "value": []}, ERROR_FILTER], False),
            ([{**ID_FILTER, "value": ["", " "]}], False),
            ([], False),
        ],
    )
    def test_filters(self, filters, expected):
        assert SpanQuery.is_id_query(filters, "") is expected

    @pytest.mark.parametrize(
        "filters,expected",
        [
            ([{"key": "span_id", "operator": "equal", "value": ["a"]}], True),
            ([{"key": "span_id", "operator": "equal", "value": ["a", "b"]}], True),
            ([{"key": "span_id", "operator": "not_equal", "value": ["a"]}], False),
            ([{"key": "span_id", "operator": "not_equal", "value": ["a", "b"]}], False),
            ([ID_FILTER, ERROR_FILTER], True),
            ([ID_FILTER, {**ERROR_FILTER, "operator": "not_equal"}], True),
            ([ID_FILTER, {"key": "duration", "operator": "between", "value": [1, 10]}], True),
            ([ID_FILTER, {"key": "virtual.browser", "operator": "not_equal", "value": ["Chrome --"]}], True),
        ],
    )
    def test_structured_and_query_string_round_trip(self, filters, expected):
        """结构化筛选与切换语句模式后生成的查询字符串，判定结果需一致。"""
        query_string = SpanLevelHandler([_make_target()]).generate_query_string(filters)
        assert SpanQuery.is_id_query(filters) is SpanQuery.is_id_query([], query_string) is expected


class TestIdQueryTimeRange:
    @pytest.fixture
    def query(self) -> SpanQuery:
        return SpanQuery([_make_target()])

    @pytest.mark.parametrize(
        "method,args,result",
        [("query_list", (0, 10), []), ("query_group_list", ("attributes.session.id",), []), ("query_total", (), 0)],
    )
    @pytest.mark.parametrize(
        "conditions,expected",
        [
            ({"filters": [ID_FILTER, ERROR_FILTER]}, (None, None)),
            ({"query_string": 'attributes.session.id: "s1" AND attributes.span_type: "error"'}, (None, None)),
            ({"query_string": 'span_id: ("a" OR "b")'}, (None, None)),
            ({"query_string": 'span_id: "a" AND NOT name: x'}, (None, None)),
            ({"query_string": 'span_id: "a" OR span_id: "b"'}, (None, None)),
            ({"query_string": 'NOT span_id: "a"'}, (START, END)),
            ({"query_string": 'span_id: "a" OR name: x'}, (START, END)),
            ({"filters": [{**ID_FILTER, "value": []}, ERROR_FILTER]}, (START, END)),
        ],
    )
    def test_list_and_total_time_range(self, mocker, query, method, args, result, conditions, expected):
        mocked = mocker.patch.object(query, f"_{method}", return_value=result)
        getattr(query, method)(START, END, *args, **conditions)
        assert mocked.call_args.args[1:3] == expected

    @pytest.mark.parametrize(
        "method,args",
        [
            ("query_field_topk", ("resource.url",)),
            ("query_option_values", (["resource.url"], 10)),
            ("query_graph_config", ("resource.url",)),
            ("query_field_aggregated_value", ("resource.url", "count")),
        ],
    )
    def test_field_queries_keep_page_time_range(self, mocker, query, method, args):
        mocked = mocker.patch.object(BaseQuery, f"_{method}", return_value={})
        getattr(query, method)(START, END, *args, filters=[ID_FILTER], query_string="")
        assert mocked.call_args.args[1:3] == (START, END)

    @pytest.mark.parametrize(
        "conditions,interval,expected_interval,uses_retention",
        [
            ({"filters": [ID_FILTER]}, "auto", 7200, True),
            ({"filters": [ID_FILTER]}, 30, 30, True),
            ({"query_string": 'span_id: ("a" OR "b")'}, "auto", 7200, True),
            ({"query_string": 'span_id: "a" OR name: x'}, "auto", 60, False),
            ({}, "auto", 60, False),
        ],
    )
    def test_time_series_interval_matches_effective_window(
        self, mocker, conditions, interval, expected_interval, uses_retention
    ):
        handler = SpanLevelHandler([_make_target()])
        effective_start, effective_end = (
            (END - 7 * 86400, END + handler.query.TIME_PADDING) if uses_retention else (START, END)
        )
        window = mocker.patch.object(
            handler.query, "_get_time_range", return_value=(effective_start * 1000, effective_end * 1000)
        )
        graph = mocker.patch.object(handler, "_query_graph", return_value={"series": []})

        serializer = RumTimeSeriesRequestSerializer(
            data={"bk_biz_id": 2, "app_name": "my_app", "start_time": START, "end_time": END, "interval": interval}
        )
        serializer.is_valid(raise_exception=True)
        result = handler.time_series(START, END, serializer.validated_data["interval"], [], **conditions)

        requested_window = (None, None) if uses_retention else (START, END)
        window.assert_called_once_with(*requested_window)
        config = graph.call_args.args[0]
        assert (config["start_time"], config["end_time"]) == (effective_start * 1000, effective_end * 1000)
        actual_interval = config["query_configs"][0]["interval"]
        assert result["query_config"]["interval"] == actual_interval == expected_interval
