"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2026 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from types import SimpleNamespace
from unittest import mock

from django.core.exceptions import ObjectDoesNotExist
from django.test import override_settings

from rum_web.handlers.backend_data_handler import RumBackendHandler


def build_handler():
    app = SimpleNamespace(
        application_id=1,
        app_name="example",
        bk_tenant_id="system",
        bk_biz_id=2,
        metric_result_table_id="2_bkrum_metric_example.__default__",
        span_result_table_id="2_bkrum.rum_example",
    )
    return RumBackendHandler(app=app)


def test_data_view_uses_bkbase_histogram_callback():
    panels = build_handler().get_data_view_config()

    assert len(panels) == 2
    assert [panel["targets"][0]["api"] for panel in panels] == [
        "rum_meta.dataHistogram",
        "rum_meta.dataHistogram",
    ]
    assert [panel["targets"][0]["data"] for panel in panels] == [
        {
            "bk_biz_id": 2,
            "app_name": "example",
            "data_view_config": {"grain": "1m"},
        },
        {
            "bk_biz_id": 2,
            "app_name": "example",
            "data_view_config": {"grain": "1d"},
        },
    ]


def test_v4_data_id_resource_uses_rum_databus():
    handler = build_handler()
    bkbase_result_table = SimpleNamespace(
        data_link_name="rum_link",
        bk_tenant_id="system",
        bkbase_data_name="rum_metric_data_id",
    )
    databus_config = SimpleNamespace(namespace="bkmonitor", data_id_name="rum_metric_data_id")
    bkbase_result_tables = mock.MagicMock()
    bkbase_result_tables.order_by.return_value.first.return_value = bkbase_result_table
    databus_configs = mock.MagicMock()
    databus_configs.order_by.return_value = databus_configs
    databus_configs.filter.return_value.first.return_value = databus_config

    with (
        mock.patch(
            "metadata.models.BkBaseResultTable.objects.filter",
            return_value=bkbase_result_tables,
        ) as bkbase_filter,
        mock.patch(
            "metadata.models.DataBusConfig.objects.filter",
            return_value=databus_configs,
        ) as databus_filter,
    ):
        assert handler.v4_data_id_resource == {
            "kind": "DataId",
            "namespace": "bkmonitor",
            "name": "rum_metric_data_id",
        }

    bkbase_filter.assert_called_once_with(
        bk_tenant_id="system",
        monitor_table_id="2_bkrum_metric_example.__default__",
    )
    databus_filter.assert_called_once_with(
        bk_tenant_id="system",
        data_link_name="rum_link",
        source_kind="DataId",
    )
    databus_configs.filter.assert_called_once_with(data_id_name="rum_metric_data_id")


def test_datalink_version_uses_result_table_data_source():
    handler = build_handler()
    result_table = SimpleNamespace(data_source=SimpleNamespace(datalink_version="V3"))
    queryset = mock.MagicMock()
    queryset.first.return_value = result_table

    with mock.patch("metadata.models.ResultTable.objects.filter", return_value=queryset) as result_table_filter:
        assert handler.datalink_version == "V3"

    result_table_filter.assert_called_once_with(
        bk_tenant_id="system",
        table_id="2_bkrum_metric_example.__default__",
    )


def test_datalink_version_falls_back_to_v3_mapping_when_relation_is_missing():
    handler = build_handler()
    result_table = mock.MagicMock()
    type(result_table).data_source = mock.PropertyMock(side_effect=ObjectDoesNotExist)
    queryset = mock.MagicMock()
    queryset.first.return_value = result_table
    handler.__dict__["v4_data_id_resource"] = {}
    handler.__dict__["bk_base_data_info"] = {"vm_result_table_id": "2_bkm_rum_metric"}

    with mock.patch("metadata.models.ResultTable.objects.filter", return_value=queryset):
        assert handler.datalink_version == "V3"


def test_v3_bkbase_mapping_uses_metric_result_table():
    handler = build_handler()
    vm_record = SimpleNamespace(
        bk_base_data_id=123,
        vm_result_table_id="2_bkm_rum_metric",
    )
    queryset = mock.MagicMock()
    queryset.first.return_value = vm_record

    with mock.patch(
        "metadata.models.AccessVMRecord.objects.filter",
        return_value=queryset,
    ) as vm_filter:
        assert handler.bk_base_data_info == {
            "data_id": 123,
            "vm_result_table_id": "2_bkm_rum_metric",
        }

    vm_filter.assert_called_once_with(
        bk_tenant_id="system",
        result_table_id="2_bkrum_metric_example.__default__",
    )


@override_settings(ENABLE_MULTI_TENANT_MODE=False)
def test_data_count_queries_bkbase_data_id():
    handler = build_handler()
    handler.__dict__["datalink_version"] = "V4"
    handler.__dict__["v4_data_id_resource"] = {
        "kind": "DataId",
        "namespace": "bkmonitor",
        "name": "rum_metric_data_id",
    }
    response = [{"values": [[180, 2], [240, "3"]]}]

    with mock.patch(
        "rum_web.handlers.backend_data_handler.api.bkdata.get_v4_metrics_msgs_stat",
        return_value=response,
    ) as query:
        assert handler.get_data_count(125, 245) == 5

    query.assert_called_once_with(
        resource={"kind": "DataId", "namespace": "bkmonitor", "name": "rum_metric_data_id"},
        start=120,
        end=240,
        step="1m",
    )


def test_data_count_queries_v3_bkbase_vm_metrics():
    handler = build_handler()
    handler.__dict__["datalink_version"] = "V3"
    handler.__dict__["bk_base_data_info"] = {"vm_result_table_id": "2_bkm_rum_metric"}
    response = [
        {
            "series": [
                {"output_count": 2, "time": 120},
                {"output_count": 3, "time": 180},
            ]
        }
    ]

    with mock.patch(
        "rum_web.handlers.backend_data_handler.api.bkdata.get_storage_metrics_data_count",
        return_value=response,
    ) as query:
        assert handler.get_data_count(100, 200) == 5

    query.assert_called_once_with(
        data_set_ids=["2_bkm_rum_metric"],
        storages=["vm"],
        start_time=100,
        end_time=200,
    )


def test_data_histogram_formats_bkbase_response():
    handler = build_handler()
    with mock.patch.object(
        handler,
        "_get_data_view",
        return_value=[{"series": [{"output_count": 2, "time": 120}, {"output_count": 3, "time": 180}]}],
    ) as get_data_view:
        result = handler.get_data_histogram(100, 200, grain="1m")

    get_data_view.assert_called_once_with(100, 200, time_grain="1m")
    assert result["series"][0]["datapoints"] == [[2, 120000], [3, 180000]]


@override_settings(ENABLE_MULTI_TENANT_MODE=False)
def test_data_view_returns_empty_when_bkbase_query_fails():
    handler = build_handler()
    handler.__dict__["datalink_version"] = "V4"
    handler.__dict__["v4_data_id_resource"] = {
        "kind": "DataId",
        "namespace": "bkmonitor",
        "name": "rum_metric_data_id",
    }

    with mock.patch(
        "rum_web.handlers.backend_data_handler.api.bkdata.get_v4_metrics_msgs_stat",
        side_effect=RuntimeError("query failed"),
    ):
        assert handler._get_data_view(120, 180) == []


def test_no_data_strategy_uses_view_count():
    handler = build_handler()

    config = handler.get_no_data_strategy_config()

    expected_promql = (
        'sum(sum_over_time({__name__="custom:2_bkrum_metric_example.__default__:view_count"}[1m])) or vector(0)'
    )
    assert config["metric_field"] == "view_count"
    assert config["metric_id"] == expected_promql
    assert config["query_configs"][0]["promql"] == expected_promql
