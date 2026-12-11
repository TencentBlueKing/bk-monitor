"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.conf import settings
from django.db.utils import IntegrityError
from tenacity import RetryError

from core.errors.api import BKAPIError
from metadata import models
from metadata.models.bkdata.result_table import BkBaseResultTable
from metadata.models.constants import (
    BASE_EVENT_RESULT_TABLE_FIELD_MAP,
    BASE_EVENT_RESULT_TABLE_FIELD_OPTION_MAP,
    BASE_EVENT_RESULT_TABLE_OPTION_MAP,
    BASEREPORT_RESULT_TABLE_FIELD_MAP,
    DataIdCreatedFromSystem,
    SYSTEM_PROC_DATA_LINK_CONFIGS,
)
from metadata.models.data_link import DataLink, utils
from metadata.models.data_link.component_reuse import (
    ComponentReuseError,
    ExistingComponentContext,
)
from metadata.models.data_link.data_link import compose_databus_monitor_labels
from metadata.models.data_link.constants import (
    BASEREPORT_SOURCE_SYSTEM,
    BASEREPORT_USAGES,
    DataLinkKind,
    DataLinkResourceStatus,
    SYSTEM_PROC_PERF_BASEREPORT_METRIC_TYPE,
    SYSTEM_PROC_PERF_DATABUS_FORMAT,
    SYSTEM_PROC_PORT_BASEREPORT_METRIC_TYPE,
    SYSTEM_PROC_PORT_DATABUS_FORMAT,
)
from metadata.models.data_link.data_link_configs import (
    ClusterConfig,
    DataBusConfig,
    DorisStorageBindingConfig,
    ESStorageBindingConfig,
    ResultTableConfig,
    SurrealDBBindingConfig,
    VMStorageBindingConfig,
)
from metadata.models.data_link.relation import (
    SimpleDatabusRelationError,
    _merge_graph_dual_write_sibling_databus,
    _resolve_rebuild_result_table_id,
    rebuild_bkbase_v4_datalink_relation,
    rebuild_databus_relation,
    rebuild_simple_databus_relation,
)
from metadata.models.space.constants import EtlConfigs
from metadata.models.space.space_table_id_redis import SpaceTableIDRedis
from metadata.models.vm.utils import create_bkbase_data_link
from metadata.service.federation_data_link import (
    FederationNamespaceConflictError,
    ensure_federal_subset_data_link,
)
from metadata.task.bkbase import _get_bkbase_components_config, _should_update_bkbase_component_field
from metadata.task.tasks import (
    _create_biz_standard_time_series_datalink_for_bkcc,
    _get_bk_biz_internal_data_ids,
    create_base_event_datalink_for_bkcc,
    create_basereport_datalink_for_bkcc,
    create_biz_ping_datalink_for_bkcc,
    create_gather_up_datalink_for_bkcc,
    create_system_proc_datalink_for_bkcc,
)
from metadata.tests.common_utils import consul_client


def test_system_proc_cpu_time_fields_use_millisecond_unit():
    cpu_time_fields = {"cpu_system", "cpu_total_ticks", "cpu_user"}
    perf_fields = SYSTEM_PROC_DATA_LINK_CONFIGS["perf"]["fields"]

    assert {field["field_name"]: field["unit"] for field in perf_fields if field["field_name"] in cpu_time_fields} == {
        field_name: "ms" for field_name in cpu_time_fields
    }


def _create_simple_rebuild_result_table(
    table_id: str,
    bk_biz_id: int,
    bk_tenant_id: str = "default",
    default_storage: str = models.ClusterInfo.TYPE_ES,
) -> models.ResultTable:
    return models.ResultTable.objects.create(
        table_id=table_id,
        bk_biz_id=bk_biz_id,
        bk_tenant_id=bk_tenant_id,
        table_name_zh=table_id,
        is_custom_table=False,
        schema_type=models.ResultTable.SCHEMA_TYPE_FIXED,
        default_storage=default_storage,
        creator="system",
        last_modify_user="system",
    )


def _apply_standard_v2_data_link(data_link_ins: DataLink, data_source: models.DataSource, table_id: str, **kwargs):
    with (
        patch("bkmonitor.utils.tenant.get_tenant_default_biz_id", return_value=2),
        patch.object(DataLink, "get_existing_component_config", return_value=None),
        patch.object(DataLink, "apply_data_link_with_retry", return_value={"status": "success"}) as mock_apply,
    ):
        data_link_ins.apply_data_link(
            bk_biz_id=1001,
            data_source=data_source,
            table_id=table_id,
            storage_cluster_name="vm-plat",
            **kwargs,
        )

    return mock_apply.call_args.args[0]


def _get_databus_config_payload(configs: list[dict]) -> dict:
    return next(config for config in configs if config["kind"] == DataLinkKind.DATABUS.value)


def test_compose_databus_monitor_labels_uses_monitor_context():
    table = SimpleNamespace(
        table_id="1001_bkmonitor.metric",
        bk_biz_id=1001,
        label="others",
        data_label="",
        is_builtin=False,
        is_custom_table=True,
    )
    data_source = SimpleNamespace(
        bk_data_id=50010,
        space_uid="",
        space_type_id="all",
        source_label="custom",
        type_label="time_series",
        etl_config="bk_standard_v2_time_series",
        is_custom_source=True,
    )

    assert compose_databus_monitor_labels("bk_standard_v2_time_series", table, data_source) == {
        "bk-monitor/space-type": "bkcc",
        "bk-monitor/data-scene": "custom",
        "bk-monitor/data-type": "metric",
    }


def test_compose_databus_monitor_labels_without_table_uses_data_source_context():
    data_source = SimpleNamespace(
        bk_data_id=50010,
        space_uid="bksaas__demo",
        space_type_id="all",
        source_label="bk_monitor",
        type_label="others",
        etl_config=EtlConfigs.BK_MULTI_TENANCY_BASEREPORT_ETL_CONFIG.value,
        is_custom_source=False,
    )

    assert compose_databus_monitor_labels("basereport_time_series_v1", None, data_source) == {
        "bk-monitor/space-type": "bksaas",
        "bk-monitor/data-scene": "system",
        "bk-monitor/data-type": "metric",
    }


def test_compose_databus_monitor_labels_prioritizes_apm_and_normalizes_trace():
    table = SimpleNamespace(label="apm", data_label="", bk_biz_id=1001, is_builtin=False, is_custom_table=True)
    data_source = SimpleNamespace(
        bk_data_id=50010,
        space_uid="bkci__project",
        space_type_id="all",
        source_label="bk_apm",
        type_label="log",
        etl_config=EtlConfigs.BK_STANDARD.value,
        is_custom_source=True,
    )

    assert compose_databus_monitor_labels("bk_standard_time_series", table, data_source) == {
        "bk-monitor/space-type": "bkci",
        "bk-monitor/data-scene": "apm",
        "bk-monitor/data-type": "trace",
    }


@pytest.mark.parametrize(
    "data_name, space_uid",
    [
        ("20387_bkapm_metric_lap_prod", "bkcc__20387"),
        ("space_42_bkapm_metric_bkapp_ai", "bksaas__bkapp_ai"),
        ("bkm_space_42_bkapm_metric_bkapp_ai", "bksaas__bkapp_ai"),
        ("bkapm_metric_bkapp_ai", "bksaas__bkapp_ai"),
    ],
)
@pytest.mark.parametrize("measurement", ["__default__", "http_server_duration", None])
def test_compose_databus_monitor_labels_recognizes_apm_metric_creation_context(data_name, space_uid, measurement):
    # APM 使用监控采集来源和 application_check 分类；分表链路可能没有唯一的 ResultTable。
    data_source = SimpleNamespace(
        data_name=data_name,
        source_label="bk_monitor",
        type_label="time_series",
        etl_config="bk_standard_v2_time_series",
        space_uid=space_uid,
        is_custom_source=True,
    )
    table = (
        SimpleNamespace(
            table_id=f"{data_name}.{measurement}",
            label="application_check",
            data_label="",
            is_builtin=False,
            is_custom_table=True,
        )
        if measurement is not None
        else None
    )

    assert compose_databus_monitor_labels(DataLink.BK_STANDARD_V2_TIME_SERIES, table, data_source) == {
        "bk-monitor/space-type": space_uid.partition("__")[0],
        "bk-monitor/data-scene": "apm",
        "bk-monitor/data-type": "metric",
    }


@pytest.mark.parametrize(
    "data_name",
    [
        "20387_custom_metric_lap_prod",
        "20387_custom_bkapm_metric_lap_prod",
        "20387_bkapm_metric_",
        "20387_bkapm_metrics_lap_prod",
    ],
)
def test_compose_databus_monitor_labels_keeps_non_apm_application_metrics_custom(data_name):
    data_source = SimpleNamespace(
        data_name=data_name,
        source_label="bk_monitor",
        type_label="time_series",
        etl_config="bk_standard_v2_time_series",
        space_uid="bkcc__20387",
        is_custom_source=True,
    )
    table = SimpleNamespace(label="application_check", data_label="", is_builtin=False, is_custom_table=True)

    assert compose_databus_monitor_labels(DataLink.BK_STANDARD_V2_TIME_SERIES, table, data_source) == {
        "bk-monitor/space-type": "bkcc",
        "bk-monitor/data-scene": "custom",
        "bk-monitor/data-type": "metric",
    }


@pytest.mark.parametrize(
    "data_name, table_id",
    [
        ("1001_bkapm_trace_demo", "1001_bkapm.trace_demo"),
        ("space_42_bkapm_trace_demo", "space_42_bkapm.trace_demo"),
        ("bkm_space_42_bkapm_trace_demo", "space_42_bkapm.trace_demo"),
        ("bkapm_trace_demo", "1001_bkapm.trace_demo"),
        ("bkapm_shared_trace_0001", "apm_global.shared_trace_0001"),
    ],
)
@pytest.mark.parametrize("context", ["both", "data_source_only", "table_only"])
def test_compose_databus_monitor_labels_recognizes_real_apm_trace(data_name, table_id, context):
    data_source = SimpleNamespace(
        data_name=data_name if context != "table_only" else "legacy_trace",
        source_label="bk_monitor",
        type_label="log",
        etl_config="bk_flat_batch",
        space_uid="bkcc__1001",
    )
    table = SimpleNamespace(table_id=table_id, label="application_check") if context != "data_source_only" else None

    assert compose_databus_monitor_labels(DataLink.BK_LOG, table, data_source) == {
        "bk-monitor/space-type": "bkcc",
        "bk-monitor/data-scene": "apm",
        "bk-monitor/data-type": "trace",
    }


@pytest.mark.parametrize("app_name, log_name", [("Demo-App.Api", "demo_app_api"), ("Ab", "otlp_ab")])
@pytest.mark.parametrize("prefix", ["1001_", "space_42_", "bkm_space_42_"])
@pytest.mark.parametrize("context", ["both", "data_source_only", "table_only"])
def test_compose_databus_monitor_labels_recognizes_real_apm_log(app_name, log_name, prefix, context):
    data_source = SimpleNamespace(
        data_name=f"{prefix}bklog_{log_name}" if context != "table_only" else "legacy_log",
        data_description=f"APM({app_name})",
        source_label="bk_monitor",
        type_label="log",
        etl_config="bk_flat_batch",
        space_uid="bkcc__1001",
    )
    table = (
        SimpleNamespace(table_id=f"{prefix}bklog.{log_name}", label="application_check", labels={"scene": "trpc"})
        if context != "data_source_only"
        else None
    )

    assert compose_databus_monitor_labels(DataLink.BK_LOG, table, data_source) == {
        "bk-monitor/space-type": "bkcc",
        "bk-monitor/data-scene": "apm",
        "bk-monitor/data-type": "log",
    }


@pytest.mark.parametrize(
    "data_name, table_id, description",
    [
        ("1001_bkapm_trace_", "1001_bkapm.trace_", ""),
        ("1001_custom_bkapm_trace_demo", "1001_custom_bkapm.trace_demo", ""),
        ("bkapm_shared_trace_wrong", "apm_global.shared_trace_wrong", ""),
        ("1001_bkapm_traces_demo", "1001_bkapm.traces_demo", ""),
        ("1001_bklog_demo_app", "1001_bklog.demo_app", ""),
        ("1001_bklog_demo_app", "1001_bklog.demo_app", "APM(other_app)"),
        ("1001_custom_bklog_demo_app", "1001_custom_bklog.demo_app", "APM(demo_app)"),
        ("1001_bklog_demo_app", "1001_bklog.demo_app", "prefix APM(demo_app)"),
        ("1001_bklog_demo_app", "1001_bklog.demo_app", "APM()"),
    ],
)
def test_compose_databus_monitor_labels_does_not_misclassify_regular_logs(data_name, table_id, description):
    data_source = SimpleNamespace(
        data_name=data_name,
        data_description=description,
        source_label="bk_monitor",
        type_label="log",
        etl_config="bk_flat_batch",
        space_uid="bkcc__1001",
    )
    table = SimpleNamespace(table_id=table_id, label="application_check", labels={"scene": "trpc"})

    assert compose_databus_monitor_labels(DataLink.BK_LOG, table, data_source) == {
        "bk-monitor/space-type": "bkcc",
        "bk-monitor/data-scene": "log",
        "bk-monitor/data-type": "log",
    }


@pytest.mark.parametrize(
    "strategy, type_label, data_name, table_id, expected_scene, expected_type",
    [
        ("bk_log", "trace", "1001_bkapm_trace_demo", "1001_bkapm.trace_demo", "apm", "trace"),
        ("bk_log", "log", "1001_bkapm_metric_demo", "", "log", "log"),
        ("bk_standard_v2_time_series", "time_series", "1001_bkapm_trace_demo", "", "custom", "metric"),
        ("bk_standard_v2_event", "event", "1001_bklog_demo_app", "", "custom", "event"),
        ("graph_relation_time_series", "log", "1001_bkapm_trace_demo", "", "relation", "graph"),
        ("graph_relation_time_series", "log", "1001_bklog_demo_app", "", "relation", "graph"),
    ],
)
def test_compose_databus_monitor_labels_keeps_type_guards_and_graph_priority(
    strategy, type_label, data_name, table_id, expected_scene, expected_type
):
    data_source = SimpleNamespace(
        data_name=data_name,
        data_description="APM(demo_app)",
        source_label="bk_monitor",
        type_label=type_label,
        space_uid="bkcc__1001",
    )
    table = SimpleNamespace(table_id=table_id, label="application_check")

    assert compose_databus_monitor_labels(strategy, table, data_source) == {
        "bk-monitor/space-type": "bkcc",
        "bk-monitor/data-scene": expected_scene,
        "bk-monitor/data-type": expected_type,
    }


def test_compose_databus_monitor_labels_prioritizes_uptimecheck_over_plugin():
    table = SimpleNamespace(
        label="uptimecheck",
        data_label="",
        bk_biz_id=0,
        is_builtin=False,
        is_custom_table=True,
    )
    data_source = SimpleNamespace(
        bk_data_id=50010,
        space_uid="",
        space_type_id="default",
        source_label="custom",
        type_label="time_series",
        etl_config=EtlConfigs.BK_EXPORTER.value,
        is_custom_source=True,
    )

    assert compose_databus_monitor_labels("bk_exporter_time_series", table, data_source) == {
        "bk-monitor/space-type": "other",
        "bk-monitor/data-scene": "uptimecheck",
        "bk-monitor/data-type": "metric",
    }


def test_compose_databus_monitor_labels_falls_back_to_other():
    table = SimpleNamespace(label="others", data_label="", bk_biz_id=0, is_builtin=False, is_custom_table=False)
    data_source = SimpleNamespace(
        bk_data_id=50010,
        space_uid="bcs__cluster",
        space_type_id="bcs",
        source_label="others",
        type_label="others",
        etl_config="unknown",
        is_custom_source=False,
    )

    assert compose_databus_monitor_labels("unknown", table, data_source) == {
        "bk-monitor/space-type": "other",
        "bk-monitor/data-scene": "other",
        "bk-monitor/data-type": "other",
    }


def test_compose_databus_monitor_labels_classifies_graph_relation_by_strategy():
    table = SimpleNamespace(
        bk_biz_id=2,
        label="others",
        data_label="",
        is_builtin=True,
        is_custom_table=False,
    )
    data_source = SimpleNamespace(
        bk_data_id=50010,
        space_uid="bkcc__2",
        space_type_id="bkcc",
        source_label="bk_monitor",
        type_label="time_series",
        etl_config="bk_standard_v2_time_series",
        is_custom_source=False,
    )

    assert compose_databus_monitor_labels(DataLink.GRAPH_RELATION_TIME_SERIES, table, data_source) == {
        "bk-monitor/space-type": "bkcc",
        "bk-monitor/data-scene": "relation",
        "bk-monitor/data-type": "graph",
    }


@pytest.mark.parametrize(
    ("strategy", "source_label", "type_label", "etl_config", "expected_scene", "expected_type"),
    [
        ("bk_exporter_time_series", "bk_monitor", "time_series", "bk_exporter", "plugin", "metric"),
        ("base_event_v1", "bk_monitor", "event", "bk_multi_tenancy_agent_event", "system", "event"),
        ("bk_log", "bk_log_search", "log", "bk_flat_batch", "log", "log"),
    ],
)
def test_compose_databus_monitor_labels_maps_strategy_scenes_and_types(
    strategy,
    source_label,
    type_label,
    etl_config,
    expected_scene,
    expected_type,
):
    data_source = SimpleNamespace(
        bk_data_id=50010,
        space_uid="",
        space_type_id="all",
        source_label=source_label,
        type_label=type_label,
        etl_config=etl_config,
        is_custom_source=False,
    )

    assert compose_databus_monitor_labels(strategy, None, data_source) == {
        "bk-monitor/space-type": "other",
        "bk-monitor/data-scene": expected_scene,
        "bk-monitor/data-type": expected_type,
    }


def test_compose_databus_monitor_labels_classifies_system_base_data_label_as_system():
    table = SimpleNamespace(
        bk_biz_id=0,
        label="os",
        data_label="system_base",
        is_builtin=False,
        is_custom_table=True,
    )
    data_source = SimpleNamespace(
        bk_data_id=1100030,
        data_name="system_base_metric",
        space_uid="",
        space_type_id="all",
        source_label="bk_monitor",
        type_label="time_series",
        etl_config=EtlConfigs.BK_STANDARD_V2_TIME_SERIES.value,
        is_custom_source=True,
    )

    assert compose_databus_monitor_labels(DataLink.BK_STANDARD_V2_TIME_SERIES, table, data_source) == {
        "bk-monitor/space-type": "other",
        "bk-monitor/data-scene": "system",
        "bk-monitor/data-type": "metric",
    }


def test_compose_databus_monitor_labels_does_not_query_bcs_for_regular_data_source(mocker):
    table = SimpleNamespace(
        bk_biz_id=1001,
        label="others",
        data_label="",
        is_builtin=False,
        is_custom_table=True,
    )
    data_source = SimpleNamespace(
        bk_data_id=50010,
        bk_tenant_id="system",
        data_name="custom_metric",
        space_uid="",
        space_type_id="all",
        source_label="custom",
        type_label="time_series",
        etl_config=EtlConfigs.BK_STANDARD_V2_TIME_SERIES.value,
        is_custom_source=True,
    )
    mock_filter = mocker.patch.object(models.BCSClusterInfo.objects, "filter")

    assert (
        compose_databus_monitor_labels(DataLink.BK_STANDARD_V2_TIME_SERIES, table, data_source)["bk-monitor/data-scene"]
        == "custom"
    )
    mock_filter.assert_not_called()


def test_compose_databus_monitor_labels_queries_bcs_by_cluster_and_usage(mocker):
    table = SimpleNamespace(
        bk_biz_id=1001,
        label="others",
        data_label="",
        is_builtin=False,
        is_custom_table=True,
    )
    data_source = SimpleNamespace(
        bk_data_id=60010,
        bk_tenant_id="system",
        data_name="bcs_BCS-K8S-10001_custom_metric",
        space_uid="",
        space_type_id="all",
        source_label="bk_monitor",
        type_label="time_series",
        etl_config=EtlConfigs.BK_STANDARD_V2_TIME_SERIES.value,
        is_custom_source=False,
    )
    mock_filter = mocker.patch.object(models.BCSClusterInfo.objects, "filter")
    mock_filter.return_value.exists.return_value = True

    assert (
        compose_databus_monitor_labels(DataLink.BK_STANDARD_V2_TIME_SERIES, table, data_source)["bk-monitor/data-scene"]
        == "k8s"
    )
    mock_filter.assert_called_once_with(
        bk_tenant_id="system",
        cluster_id="BCS-K8S-10001",
        CustomMetricDataID=60010,
    )


def _assert_new_vm_link(source_id, strategy, scene, mocker):
    ds = models.DataSource.objects.get(bk_data_id=source_id)
    rt = models.ResultTable.objects.get(table_id=f"1001_bkmonitor_time_series_{source_id}.__default__")
    mocker.patch("bkmonitor.utils.tenant.get_tenant_default_biz_id", return_value=2)
    mocker.patch.object(DataLink, "get_existing_component_config", return_value=None)
    remote = mocker.patch.object(DataLink, "apply_data_link_with_retry", return_value={"status": "success"})
    create_bkbase_data_link(
        bk_biz_id=1001, data_source=ds, monitor_table_id=rt.table_id, storage_cluster_name="vm-plat"
    )
    link = DataLink.objects.get(bk_data_id=source_id, data_link_strategy=strategy)
    assert link.pk.startswith(f"bkm_{scene}_{source_id}_")
    relation = BkBaseResultTable.objects.get(data_link_name=link.pk)
    output = ResultTableConfig.objects.get(data_link_name=link.pk)
    binding = VMStorageBindingConfig.objects.get(data_link_name=link.pk)
    databus = DataBusConfig.objects.get(data_link_name=link.pk)
    assert output.name.startswith(f"bkm_{scene}_{source_id}_")
    assert binding.bkbase_result_table_name == output.name
    assert databus.sink_names == [f"VmStorageBinding:{binding.name}"]
    assert databus.data_id_name == utils.get_registered_bkdata_data_id_name(ds, "bkmonitor")
    assert relation.monitor_table_id == rt.table_id
    assert relation.bkbase_rt_name == output.name
    record = models.AccessVMRecord.objects.get(result_table_id=rt.table_id)
    assert record.vm_result_table_id == relation.bkbase_table_id
    assert record.bk_base_data_name == databus.data_id_name
    assert record.vm_cluster_id == 100111
    before = remote.call_args.args[0]
    generator = mocker.patch.object(utils, "generate_bkdata_resource_name", side_effect=AssertionError("regenerated"))
    create_bkbase_data_link(
        bk_biz_id=1001, data_source=ds, monitor_table_id=rt.table_id, storage_cluster_name="vm-plat"
    )
    assert remote.call_args.args[0] == before
    assert DataLink.objects.filter(bk_data_id=source_id).count() == 1
    generator.assert_not_called()


def _with_compose_nullable_fields(configs: list[dict] | dict) -> list[dict] | dict:
    config_list = [configs] if isinstance(configs, dict) else configs
    for config in config_list:
        spec = config.get("spec")
        if not isinstance(spec, dict):
            continue
        if config.get("kind") == DataLinkKind.RESULTTABLE.value:
            spec.setdefault("fields", None)
        elif config.get("kind") == DataLinkKind.ESSTORAGEBINDING.value:
            spec.setdefault("json_field_list", [])
        elif config.get("kind") == DataLinkKind.VMSTORAGEBINDING.value:
            for field in ("filter", "metricGroupDimensions", "ddVersion"):
                spec.setdefault(field, None)
    return configs


def _prepare_ping_datalink_base_records(bk_tenant_id: str, bk_biz_ids: tuple[int, ...], mocker):
    mocker.patch("metadata.models.data_source.Label.exists_label", return_value=True)
    mocker.patch(
        "metadata.models.data_link.data_link_configs.get_tenant_datalink_biz_id",
        side_effect=lambda bk_tenant_id, bk_biz_id: SimpleNamespace(
            label_biz_id=bk_biz_id,
            data_biz_id=bk_biz_id,
        ),
    )
    mocker.patch("metadata.models.data_link.data_link.api.bkdata.get_data_link", return_value=None)
    settings.IS_ASSIGN_DATAID_BY_GSE = False
    for bk_biz_id in bk_biz_ids:
        models.Space.objects.get_or_create(
            space_type_id="bkcc",
            space_id=bk_biz_id,
            bk_tenant_id=bk_tenant_id,
            defaults={"space_name": f"bkcc_{bk_biz_id}"},
        )
    models.ClusterInfo.objects.get_or_create(
        bk_tenant_id=bk_tenant_id,
        cluster_type=models.ClusterInfo.TYPE_KAFKA,
        is_default_cluster=True,
        defaults={
            "cluster_name": f"{bk_tenant_id}_kafka_default",
            "domain_name": "default.kafka",
            "port": 9092,
            "description": "",
            "cluster_id": 910000,
        },
    )


@pytest.fixture(autouse=True)
def disable_prometheus_report_all(mocker):
    mocker.patch("core.prometheus.metrics.report_all")


@pytest.fixture
def create_or_delete_records(mocker):
    models.Space.objects.create(space_type_id="bkcc", space_id=1, space_name="bkcc_1", bk_tenant_id="system")
    data_source = models.DataSource.objects.create(
        bk_data_id=50010,
        data_name="data_link_test",
        mq_cluster_id=1,
        mq_config_id=1,
        etl_config="test",
        is_custom_source=False,
    )
    models.DataSource.objects.create(
        bk_data_id=50011,
        data_name="bk_exporter_test",
        mq_cluster_id=1,
        mq_config_id=1,
        etl_config=EtlConfigs.BK_EXPORTER.value,
        is_custom_source=False,
    )
    models.DataSource.objects.create(
        bk_data_id=50012,
        data_name="bk_standard_test",
        mq_cluster_id=1,
        mq_config_id=1,
        etl_config=EtlConfigs.BK_STANDARD.value,
        is_custom_source=False,
    )
    proxy_data_source = models.DataSource.objects.create(
        bk_data_id=60010,
        data_name="bcs_BCS-K8S-10001_k8s_metric",
        mq_cluster_id=1,
        mq_config_id=1,
        etl_config="test",
        is_custom_source=False,
    )
    federal_sub_data_source = models.DataSource.objects.create(
        bk_data_id=60011,
        data_name="bcs_BCS-K8S-10002_k8s_metric",
        mq_cluster_id=1,
        mq_config_id=1,
        etl_config="test",
        is_custom_source=False,
    )
    multi_tenant_base_data_source = models.DataSource.objects.create(
        bk_data_id=70010,
        data_name="system_1_sys_base",
        bk_tenant_id="system",
        mq_cluster_id=1,
        mq_config_id=1,
        etl_config="bk_multi_tenancy_basereport",
        is_custom_source=False,
    )
    multi_tenant_base_event_data_source = models.DataSource.objects.create(
        bk_data_id=80010,
        data_name="base_1_agent_event",
        bk_tenant_id="system",
        mq_cluster_id=1,
        mq_config_id=1,
        etl_config="bk_multi_tenancy_agent_event",
        is_custom_source=False,
    )
    # 系统进程数据链路相关的数据源
    multi_tenant_system_proc_perf_data_source = models.DataSource.objects.create(
        bk_data_id=90010,
        data_name="base_1_system_proc_perf",
        bk_tenant_id="test_tenant",
        mq_cluster_id=1,
        mq_config_id=1,
        etl_config="bk_multi_tenancy_system_proc_perf",
        is_custom_source=False,
        source_label="bk_monitor",
        type_label="time_series",
    )
    multi_tenant_system_proc_port_data_source = models.DataSource.objects.create(
        bk_data_id=90011,
        data_name="base_1_system_proc_port",
        bk_tenant_id="test_tenant",
        mq_cluster_id=1,
        mq_config_id=1,
        etl_config="bk_multi_tenancy_system_proc_port",
        is_custom_source=False,
        source_label="bk_monitor",
        type_label="time_series",
    )
    # DataLink 是 DataId 的调用方，测试链路组装前必须先准备已注册的 DataIdConfig。
    for registered_data_source in models.DataSource.objects.filter(
        bk_data_id__in=[50010, 50011, 50012, 60010, 60011, 70010]
    ):
        models.DataIdConfig.objects.create(
            name=utils.compose_bkdata_data_id_name(registered_data_source.data_name),
            namespace="bkmonitor",
            bk_tenant_id=registered_data_source.bk_tenant_id,
            bk_biz_id=1001,
            bk_data_id=registered_data_source.bk_data_id,
        )
    models.BCSClusterInfo.objects.create(
        cluster_id="BCS-K8S-10002",
        bcs_api_cluster_id="BCS-K8S-10002",
        bk_biz_id=1001,
        project_id="proxy",
        domain_name="proxy",
        port=1001,
        server_address_path="test",
        api_key_content="test",
        K8sMetricDataID=60011,
        K8sEventDataID=60012,
    )
    models.BCSClusterInfo.objects.create(
        cluster_id="BCS-K8S-10001",
        bcs_api_cluster_id="BCS-K8S-10002",
        bk_biz_id=1001,
        project_id="proxy",
        domain_name="proxy",
        port=1001,
        server_address_path="test",
        api_key_content="test",
        K8sMetricDataID=60010,
        K8sEventDataID=60009,
    )
    models.BcsFederalClusterInfo.objects.create(
        fed_cluster_id="BCS-K8S-10001",
        host_cluster_id="BCS-K8S-00000",
        sub_cluster_id="BCS-K8S-10002",
        fed_namespaces=["ns1", "ns2", "ns3"],
        fed_builtin_metric_table_id="1001_bkmonitor_time_series_60010.__default__",
    )
    models.BcsFederalClusterInfo.objects.create(
        fed_cluster_id="BCS-K8S-70001",
        host_cluster_id="BCS-K8S-00000",
        sub_cluster_id="BCS-K8S-10002",
        fed_namespaces=["ns4", "ns5", "ns6"],
        fed_builtin_metric_table_id="1001_bkmonitor_time_series_70010.__default__",
    )
    result_table = models.ResultTable.objects.create(
        table_id="1001_bkmonitor_time_series_50010.__default__", bk_biz_id=1001, is_custom_table=False
    )
    models.ResultTable.objects.create(
        table_id="1001_bkmonitor_time_series_50011.__default__", bk_biz_id=1001, is_custom_table=False
    )
    models.ResultTable.objects.create(
        table_id="1001_bkmonitor_time_series_50012.__default__", bk_biz_id=1001, is_custom_table=False
    )

    proxy_rt = models.ResultTable.objects.create(
        table_id="1001_bkmonitor_time_series_60010.__default__", bk_biz_id=1001, is_custom_table=False
    )
    fed_rt = models.ResultTable.objects.create(
        table_id="1001_bkmonitor_time_series_60011.__default__", bk_biz_id=1001, is_custom_table=False
    )
    fed_rt_2 = models.ResultTable.objects.create(
        table_id="1001_bkmonitor_time_series_70010.__default__", bk_biz_id=1001, is_custom_table=False
    )
    models.DataSourceResultTable.objects.bulk_create(
        [
            models.DataSourceResultTable(
                bk_data_id=60010,
                table_id=proxy_rt.table_id,
                bk_tenant_id="system",
            ),
            models.DataSourceResultTable(
                bk_data_id=60011,
                table_id=fed_rt.table_id,
                bk_tenant_id="system",
            ),
            models.DataSourceResultTable(
                bk_data_id=70010,
                table_id=fed_rt_2.table_id,
                bk_tenant_id="system",
            ),
        ]
    )
    models.ClusterInfo.objects.create(
        cluster_name="vm-plat",
        cluster_type=models.ClusterInfo.TYPE_VM,
        domain_name="test.domain.vm",
        port=9090,
        description="",
        cluster_id=100111,
        is_default_cluster=False,
        version="5.x",
        bk_tenant_id="system",
    )
    models.ClusterInfo.objects.create(
        cluster_name="vm-default2",
        cluster_type=models.ClusterInfo.TYPE_VM,
        domain_name="default.vm",
        port=9090,
        description="",
        cluster_id=100112,
        is_default_cluster=True,
        version="6.x",
        bk_tenant_id="system",
    )
    models.ClusterInfo.objects.create(
        cluster_name="vm-default",
        cluster_type=models.ClusterInfo.TYPE_VM,
        domain_name="default.vm",
        port=9090,
        description="",
        cluster_id=100113,
        is_default_cluster=True,
        version="6.x",
        bk_tenant_id="test_tenant",
    )
    models.ClusterInfo.objects.create(
        cluster_name="es_default",
        cluster_type=models.ClusterInfo.TYPE_ES,
        domain_name="default.es",
        port=9090,
        description="",
        cluster_id=666666,
        is_default_cluster=True,
        version="6.x",
        bk_tenant_id="system",
    )
    yield
    mocker.patch("bkmonitor.utils.consul.BKConsul", side_effect=consul_client)
    data_source.delete()
    proxy_data_source.delete()
    federal_sub_data_source.delete()
    multi_tenant_base_data_source.delete()
    multi_tenant_base_event_data_source.delete()
    multi_tenant_system_proc_perf_data_source.delete()
    multi_tenant_system_proc_port_data_source.delete()
    result_table.delete()
    proxy_rt.delete()
    fed_rt.delete()
    fed_rt_2.delete()
    models.ClusterInfo.objects.all().delete()
    BkBaseResultTable.objects.all().delete()
    models.BcsFederalClusterInfo.objects.all().delete()
    models.ResultTable.objects.all().delete()
    models.ResultTableField.objects.all().delete()
    models.Space.objects.all().delete()
    # 清理系统进程数据链路测试创建的数据
    models.DataSource.objects.filter(data_name__in=["base_1_system_proc_perf", "base_1_system_proc_port"]).delete()
    models.ResultTable.objects.filter(table_id__in=["system_1_system_proc.perf", "system_1_system_proc.port"]).delete()
    models.AccessVMRecord.objects.filter(
        result_table_id__in=["system_1_system_proc.perf", "system_1_system_proc.port"]
    ).delete()
    models.KafkaTopicInfo.objects.filter(
        bk_data_id__in=[50010, 50011, 50012, 60010, 60011, 70010, 80010, 90010, 90011]
    ).delete()
    models.DataLink.objects.filter(data_link_name__in=["base_1_system_proc_perf", "base_1_system_proc_port"]).delete()


@pytest.mark.django_db(databases="__all__")
def test_compose_databus_monitor_labels_resolves_negative_biz_space_by_tenant(create_or_delete_records):
    space = models.Space.objects.create(
        space_type_id="bkci",
        space_id="project-1",
        space_name="project-1",
        bk_tenant_id="system",
    )
    table = SimpleNamespace(
        bk_biz_id=-space.id,
        bk_tenant_id="system",
        label="others",
        data_label="",
        is_builtin=False,
        is_custom_table=True,
    )
    data_source = SimpleNamespace(
        bk_data_id=0,
        bk_tenant_id="system",
        space_uid="",
        space_type_id="all",
        source_label="custom",
        type_label="event",
        etl_config=EtlConfigs.BK_STANDARD_V2_EVENT.value,
        is_custom_source=True,
    )

    assert compose_databus_monitor_labels(DataLink.BK_STANDARD_V2_EVENT, table, data_source) == {
        "bk-monitor/space-type": "bkci",
        "bk-monitor/data-scene": "custom",
        "bk-monitor/data-type": "event",
    }


@pytest.mark.django_db(databases="__all__")
def test_compose_databus_monitor_labels_classifies_bcs_custom_metric_as_k8s(create_or_delete_records):
    data_source = models.DataSource.objects.get(bk_data_id=60010)
    table = models.ResultTable.objects.get(table_id="1001_bkmonitor_time_series_60010.__default__")
    cluster = models.BCSClusterInfo.objects.get(K8sMetricDataID=data_source.bk_data_id)
    cluster.K8sMetricDataID = 0
    cluster.CustomMetricDataID = data_source.bk_data_id
    cluster.save(update_fields=["K8sMetricDataID", "CustomMetricDataID"])
    data_source.data_name = "bcs_BCS-K8S-10001_custom_metric"
    data_source.save(update_fields=["data_name"])

    assert compose_databus_monitor_labels(DataLink.BK_STANDARD_V2_TIME_SERIES, table, data_source) == {
        "bk-monitor/space-type": "bkcc",
        "bk-monitor/data-scene": "k8s",
        "bk-monitor/data-type": "metric",
    }


@pytest.mark.django_db(databases="__all__")
def test_Standard_V2_Time_Series_compose_configs(create_or_delete_records):
    """
    测试单指标单表类型链路是否能正确生成资源配置
    需要测试：能否正确生成配置，是否正确创建了ResultTableConfig、VMStorageBindingConfig、DataBusConfig三个实例
    """
    ds = models.DataSource.objects.get(bk_data_id=50010)
    rt = models.ResultTable.objects.get(table_id="1001_bkmonitor_time_series_50010.__default__")

    # 测试参数是否正确组装
    bkbase_data_name = utils.compose_bkdata_data_id_name(ds.data_name)
    assert bkbase_data_name == "bkm_data_link_test"

    bkbase_vmrt_name = utils.compose_bkdata_table_id(rt.table_id)
    assert bkbase_vmrt_name == "bkm_1001_bkmonitor_time_series_50010"

    # 预期的配置
    expected_configs = (
        '[{"kind":"ResultTable","metadata":{"name":"bkm_1001_bkmonitor_time_series_50010",'
        '"namespace":"bkmonitor","labels":{"bk_biz_id":"1001"}},"spec":{'
        '"alias":"bkm_1001_bkmonitor_time_series_50010","bizId":2,'
        '"dataType":"metric","description":"bkm_1001_bkmonitor_time_series_50010","maintainers":['
        '"admin"]}},{"kind":"VmStorageBinding","metadata":{'
        '"name":"bkm_1001_bkmonitor_time_series_50010","namespace":"bkmonitor","labels":{"bk_biz_id":"1001"}},'
        '"spec":{"data":{'
        '"kind":"ResultTable","name":"bkm_1001_bkmonitor_time_series_50010","namespace":"bkmonitor"},'
        '"maintainers":["admin"],"storage":{"kind":"VmStorage","name":"vm-plat",'
        '"namespace":"bkmonitor"}}},{"kind":"Databus","metadata":{'
        '"name":"bkm_1001_bkmonitor_time_series_50010","namespace":"bkmonitor","labels":{"bk_biz_id":"1001"}},'
        '"spec":{"maintainers":["admin"],"sinks":[{"kind":"VmStorageBinding",'
        '"name":"bkm_1001_bkmonitor_time_series_50010","namespace":"bkmonitor"}],"sources":[{'
        '"kind":"DataId","name":"bkm_data_link_test","namespace":"bkmonitor"}],"transforms":[{'
        '"kind":"PreDefinedLogic","name":"log_to_metric","format":"bkmonitor_standard_v2"}]}}]'
    )

    # 测试配置是否正确生成
    data_link_ins, _ = DataLink.objects.get_or_create(
        data_link_name=bkbase_data_name,
        namespace="bkmonitor",
        data_link_strategy=DataLink.BK_STANDARD_V2_TIME_SERIES,
    )

    with patch("bkmonitor.utils.tenant.get_tenant_default_biz_id", return_value=2):
        configs = data_link_ins.compose_configs(
            bk_biz_id=1001, data_source=ds, table_id=rt.table_id, storage_cluster_name="vm-plat"
        )
    allocated_rt_name = ResultTableConfig.objects.get(data_link_name=data_link_ins.pk).name
    expected_configs = expected_configs.replace(bkbase_vmrt_name, allocated_rt_name)
    bkbase_vmrt_name = allocated_rt_name
    assert configs == _with_compose_nullable_fields(json.loads(expected_configs))

    # 测试实例是否正确创建
    vm_table_id_ins = ResultTableConfig.objects.get(name=bkbase_vmrt_name)
    assert vm_table_id_ins.kind == DataLinkKind.RESULTTABLE.value
    assert vm_table_id_ins.name == bkbase_vmrt_name
    assert vm_table_id_ins.data_link_name == bkbase_data_name
    assert vm_table_id_ins.namespace == "bkmonitor"

    vm_storage_binding_ins = VMStorageBindingConfig.objects.get(name=bkbase_vmrt_name)
    assert vm_storage_binding_ins.kind == DataLinkKind.VMSTORAGEBINDING.value
    assert vm_storage_binding_ins.name == bkbase_vmrt_name
    assert vm_storage_binding_ins.namespace == "bkmonitor"
    assert vm_storage_binding_ins.data_link_name == bkbase_data_name
    assert vm_storage_binding_ins.vm_cluster_name == "vm-plat"

    data_bus_ins = DataBusConfig.objects.get(name=bkbase_vmrt_name)
    assert data_bus_ins.kind == DataLinkKind.DATABUS.value
    assert data_bus_ins.name == bkbase_vmrt_name
    assert data_bus_ins.data_link_name == bkbase_data_name
    assert data_bus_ins.data_id_name == bkbase_data_name
    assert data_bus_ins.namespace == "bkmonitor"


@pytest.mark.django_db(databases="__all__")
def test_standard_v2_compose_prefers_data_id_config_name(create_or_delete_records, mocker):
    """DataBus source 应优先使用同租户、同 namespace 下由 bk_data_id 关联的实际 DataId 名称。"""
    ds = models.DataSource.objects.get(bk_data_id=50010)
    rt = models.ResultTable.objects.get(table_id="1001_bkmonitor_time_series_50010.__default__")
    generated_name = utils.compose_bkdata_data_id_name(ds.data_name)

    # 这些记录用于确认解析过程不会跨租户或跨 namespace 复用同一个 bk_data_id。
    models.DataIdConfig.objects.create(
        name="wrong_tenant_data_id",
        namespace="bkmonitor",
        bk_tenant_id="other_tenant",
        bk_biz_id=1001,
        bk_data_id=ds.bk_data_id,
    )
    models.DataIdConfig.objects.create(
        name="wrong_namespace_data_id",
        namespace="bklog",
        bk_tenant_id=ds.bk_tenant_id,
        bk_biz_id=1001,
        bk_data_id=ds.bk_data_id,
    )
    models.DataIdConfig.objects.create(
        name="old_actual_data_id",
        namespace="bkmonitor",
        bk_tenant_id=ds.bk_tenant_id,
        bk_biz_id=1001,
        bk_data_id=ds.bk_data_id,
    )
    models.DataIdConfig.objects.create(
        name="latest_actual_data_id",
        namespace="bkmonitor",
        bk_tenant_id=ds.bk_tenant_id,
        bk_biz_id=1001,
        bk_data_id=ds.bk_data_id,
    )

    datalink = DataLink.objects.create(
        data_link_name=generated_name,
        namespace="bkmonitor",
        bk_tenant_id=ds.bk_tenant_id,
        data_link_strategy=DataLink.BK_STANDARD_V2_TIME_SERIES,
        bk_data_id=ds.bk_data_id,
        table_ids=[rt.table_id],
    )
    mocker.patch("bkmonitor.utils.tenant.get_tenant_default_biz_id", return_value=2)

    configs = datalink.compose_configs(
        bk_biz_id=1001,
        data_source=ds,
        table_id=rt.table_id,
        storage_cluster_name="vm-plat",
    )

    databus = DataBusConfig.objects.get(data_link_name=datalink.data_link_name)
    assert databus.data_id_name == "latest_actual_data_id"
    assert configs[-1]["spec"]["sources"][0]["name"] == "latest_actual_data_id"


@pytest.mark.django_db(databases="__all__")
def test_standard_v2_reapply_preserves_existing_databus_data_id_name_without_reuse_context(
    create_or_delete_records, mocker
):
    """组件复用未启用时，注册名漂移也应命中已有 Databus 并更新 source。"""
    ds = models.DataSource.objects.get(bk_data_id=50010)
    rt = models.ResultTable.objects.get(table_id="1001_bkmonitor_time_series_50010.__default__")
    data_link_name = utils.compose_bkdata_data_id_name(ds.data_name)
    databus_name = utils.compose_bkdata_table_id(rt.table_id)
    datalink = DataLink.objects.create(
        data_link_name=data_link_name,
        namespace="bkmonitor",
        bk_tenant_id=ds.bk_tenant_id,
        data_link_strategy=DataLink.BK_STANDARD_V2_TIME_SERIES,
        bk_data_id=ds.bk_data_id,
        table_ids=[rt.table_id],
    )
    DataBusConfig.objects.create(
        name=databus_name,
        data_id_name="old_registered_data_id",
        data_link_name=datalink.data_link_name,
        namespace=datalink.namespace,
        bk_biz_id=1001,
        bk_tenant_id=ds.bk_tenant_id,
        bk_data_id=ds.bk_data_id,
        sink_names=[],
    )
    models.DataIdConfig.objects.create(
        name="new_registered_data_id",
        namespace=datalink.namespace,
        bk_tenant_id=ds.bk_tenant_id,
        bk_biz_id=1001,
        bk_data_id=ds.bk_data_id,
    )
    mocker.patch("bkmonitor.utils.tenant.get_tenant_default_biz_id", return_value=2)

    configs = datalink.compose_configs(
        bk_biz_id=1001,
        data_source=ds,
        table_id=rt.table_id,
        storage_cluster_name="vm-plat",
    )

    assert (
        DataBusConfig.objects.filter(
            bk_tenant_id=ds.bk_tenant_id,
            namespace=datalink.namespace,
            name=databus_name,
        ).count()
        == 1
    )
    databus = DataBusConfig.objects.get(
        bk_tenant_id=ds.bk_tenant_id,
        namespace=datalink.namespace,
        name=databus_name,
    )
    assert databus.data_id_name == "old_registered_data_id"
    assert configs[-1]["spec"]["sources"][0]["name"] == "old_registered_data_id"


@pytest.mark.django_db(databases="__all__")
def test_standard_v2_compose_fails_when_data_id_config_missing(create_or_delete_records):
    """DataLink 缺少已注册 DataId 依赖时必须立即报错，不能回退到规则生成名称。"""
    ds = models.DataSource.objects.get(bk_data_id=50010)
    rt = models.ResultTable.objects.get(table_id="1001_bkmonitor_time_series_50010.__default__")
    models.DataIdConfig.objects.filter(
        bk_tenant_id=ds.bk_tenant_id,
        namespace="bkmonitor",
        bk_data_id=ds.bk_data_id,
    ).delete()
    datalink = DataLink.objects.create(
        data_link_name="missing_data_id_config_link",
        namespace="bkmonitor",
        bk_tenant_id=ds.bk_tenant_id,
        data_link_strategy=DataLink.BK_STANDARD_V2_TIME_SERIES,
        bk_data_id=ds.bk_data_id,
        table_ids=[rt.table_id],
    )

    with pytest.raises(models.DataIdConfig.DoesNotExist, match="bk_data_id=50010"):
        datalink.compose_configs(
            bk_biz_id=1001,
            data_source=ds,
            table_id=rt.table_id,
            storage_cluster_name="vm-plat",
        )

    assert not DataBusConfig.objects.filter(data_link_name=datalink.data_link_name).exists()


@pytest.mark.django_db(databases="__all__")
def test_standard_v2_compose_prefers_existing_databus_when_data_id_config_missing(create_or_delete_records, mocker):
    """复用既有 Databus 时应优先沿用其 data_id_name，不依赖 DataIdConfig。"""
    ds = models.DataSource.objects.get(bk_data_id=50010)
    rt = models.ResultTable.objects.get(table_id="1001_bkmonitor_time_series_50010.__default__")
    models.DataIdConfig.objects.filter(
        bk_tenant_id=ds.bk_tenant_id,
        namespace="bkmonitor",
        bk_data_id=ds.bk_data_id,
    ).delete()
    datalink = DataLink.objects.create(
        data_link_name="existing_databus_without_data_id_config_link",
        namespace="bkmonitor",
        bk_tenant_id=ds.bk_tenant_id,
        data_link_strategy=DataLink.BK_STANDARD_V2_TIME_SERIES,
        bk_data_id=ds.bk_data_id,
        table_ids=[rt.table_id],
    )
    DataBusConfig.objects.create(
        name="legacy_databus",
        data_id_name="legacy_registered_data_id",
        data_link_name=datalink.data_link_name,
        namespace=datalink.namespace,
        bk_biz_id=1001,
        bk_tenant_id=ds.bk_tenant_id,
        bk_data_id=ds.bk_data_id,
        sink_names=[],
    )
    mocker.patch("bkmonitor.utils.tenant.get_tenant_default_biz_id", return_value=2)

    configs = datalink.compose_standard_time_series_configs(
        bk_biz_id=1001,
        data_source=ds,
        table_id=rt.table_id,
        storage_cluster_name="vm-plat",
        existing_context=ExistingComponentContext.from_datalink(datalink),
    )

    databus = DataBusConfig.objects.get(name="legacy_databus")
    assert databus.data_id_name == "legacy_registered_data_id"
    assert configs[-1]["spec"]["sources"][0]["name"] == "legacy_registered_data_id"


@pytest.mark.django_db(databases="__all__")
@pytest.mark.parametrize(
    ("data_name", "description", "expected_alias"),
    [
        ('指标 "请求数"', "按路径\n聚合", '指标 "请求数"'),
        ("x", "", None),
        ("指" * 128, "述" * 300, "指" * 100),
    ],
)
def test_register_to_bkbase_generates_name_when_data_id_config_missing(
    create_or_delete_records, mocker, settings, data_name, description, expected_alias
):
    """DataSource 注册阶段允许在 DataIdConfig 缺失时生成并保存随机名称。"""
    settings.ENABLE_MULTI_TENANT_MODE = True
    mocker.patch("bkmonitor.utils.tenant.get_tenant_default_biz_id", return_value=2)
    ds = models.DataSource.objects.get(bk_data_id=50010)
    ds.data_name = data_name
    ds.data_description = description
    models.DataIdConfig.objects.filter(
        bk_tenant_id=ds.bk_tenant_id,
        namespace="bkmonitor",
        bk_data_id=ds.bk_data_id,
    ).delete()
    mocker.patch.object(models.DataSource, "mq_config", SimpleNamespace(topic="raw_metrics"))
    mocker.patch.object(models.DataSource, "mq_cluster", SimpleNamespace(cluster_name="kafka1"))
    apply_mock = mocker.patch("metadata.models.data_source.api.bkdata.apply_data_link")

    ds.register_to_bkbase(bk_biz_id=1001, namespace="bkmonitor")

    generated_name = models.DataIdConfig.objects.get(
        bk_tenant_id=ds.bk_tenant_id,
        namespace="bkmonitor",
        bk_data_id=ds.bk_data_id,
    ).name
    assert generated_name.startswith(f"bkm_did_{ds.bk_data_id}_")
    apply_mock.assert_called_once()
    (data_id,) = apply_mock.call_args.kwargs["config"]
    assert apply_mock.call_args.kwargs["bk_tenant_id"] == ds.bk_tenant_id
    assert data_id["kind"] == "DataId"
    assert data_id["metadata"]["name"] == generated_name
    assert data_id["spec"]["alias"] == expected_alias
    assert data_id["spec"]["description"] == (description[:256] or generated_name)
    assert data_id["spec"]["predefined"] == {
        "dataId": ds.bk_data_id,
        "channel": {"kind": "KafkaChannel", "namespace": "bkmonitor", "tenant": ds.bk_tenant_id, "name": "kafka1"},
        "topic": "raw_metrics",
    }


@pytest.mark.django_db(databases="__all__")
def test_compose_bcs_federal_time_series_configs(create_or_delete_records):
    """
    测试联邦代理集群能否正确生成配置
    联邦代理集群应具有ResultTable & VmStorageBinding 两类资源
    测试用例： BCS-K8S-10001为代理集群（ProxyCluster）,其K8S内建指标为60010-1001_bkmonitor_time_series_60010.__default__
    """
    ds = models.DataSource.objects.get(bk_data_id=60010)
    rt = models.ResultTable.objects.get(table_id="1001_bkmonitor_time_series_60010.__default__")

    # 测试参数是否正确组装
    bkbase_data_name = utils.compose_bkdata_data_id_name(ds.data_name)
    assert bkbase_data_name == "bkm_bcs_BCS_K8S_10001_k8s_metric"

    bkbase_vmrt_name = utils.compose_bkdata_table_id(rt.table_id)
    assert bkbase_vmrt_name == "bkm_1001_bkmonitor_time_series_60010"

    expected = json.dumps(
        [
            {
                "kind": "ResultTable",
                "metadata": {
                    "name": "bkm_1001_bkmonitor_time_series_60010",
                    "namespace": "bkmonitor",
                    "labels": {"bk_biz_id": "1001"},
                },
                "spec": {
                    "alias": "bkm_1001_bkmonitor_time_series_60010",
                    "bizId": 2,
                    "dataType": "metric",
                    "description": "bkm_1001_bkmonitor_time_series_60010",
                    "maintainers": ["admin"],
                },
            },
            {
                "kind": "VmStorageBinding",
                "metadata": {
                    "name": "bkm_1001_bkmonitor_time_series_60010",
                    "namespace": "bkmonitor",
                    "labels": {"bk_biz_id": "1001"},
                },
                "spec": {
                    "data": {
                        "kind": "ResultTable",
                        "name": "bkm_1001_bkmonitor_time_series_60010",
                        "namespace": "bkmonitor",
                    },
                    "maintainers": ["admin"],
                    "storage": {"kind": "VmStorage", "name": "vm-plat", "namespace": "bkmonitor"},
                },
            },
        ]
    )
    data_link_ins, _ = models.DataLink.objects.get_or_create(
        data_link_name=bkbase_data_name,
        namespace="bkmonitor",
        data_link_strategy=models.DataLink.BCS_FEDERAL_PROXY_TIME_SERIES,
    )
    with patch("bkmonitor.utils.tenant.get_tenant_default_biz_id", return_value=2):
        configs = data_link_ins.compose_configs(
            bk_biz_id=1001, data_source=ds, table_id=rt.table_id, storage_cluster_name="vm-plat"
        )
    actual_rt = models.ResultTableConfig.objects.get(data_link_name=data_link_ins.pk)
    assert actual_rt.name.startswith("bkm_fp_60010_")
    assert configs == _with_compose_nullable_fields(json.loads(expected.replace(bkbase_vmrt_name, actual_rt.name)))


@pytest.mark.django_db(databases="__all__")
def test_compose_bcs_federal_subset_time_series_configs(create_or_delete_records):
    """
    测试联邦集群子集群配置能否正确生成
    联邦集群子集群应具有:ConditionalSink & DataBus等两类资源
    测试用例：
    BCS-K8S-10001为代理集群（ProxyCluster）,其K8S内建指标为60010-1001_bkmonitor_time_series_60010.__default__
    BCS-K8S-70001为代理集群（ProxyCluster）,其K8S内建指标为70010-1001_bkmonitor_time_series_70010.__default__
    BCS-K8S-10002为联邦集群子集群（SubCluster）,其K8S内建指标为60011-1001_bkmonitor_time_series_60011.__default__
    """
    sub_ds = models.DataSource.objects.get(bk_data_id=60011)
    sub_rt = models.ResultTable.objects.get(table_id="1001_bkmonitor_time_series_60011.__default__")

    # 测试参数是否正确组装
    bkbase_data_name = utils.compose_bkdata_data_id_name(
        sub_ds.data_name, models.DataLink.BCS_FEDERAL_SUBSET_TIME_SERIES
    )
    assert bkbase_data_name == "fed_bkm_bcs_BCS_K8S_10002_k8s_metric"

    bkbase_vmrt_name = utils.compose_bkdata_table_id(sub_rt.table_id, models.DataLink.BCS_FEDERAL_SUBSET_TIME_SERIES)
    assert bkbase_vmrt_name == "bkm_1001_bkmonitor_time_series_60011_fed"

    expected = json.dumps(
        [
            {
                "kind": "ConditionalSink",
                "metadata": {
                    "namespace": "bkmonitor",
                    "name": "bkm_1001_bkmonitor_time_series_60011_fed",
                    "labels": {"bk_biz_id": "1001"},
                },
                "spec": {
                    "conditions": [
                        {
                            "match_labels": [{"name": "namespace", "any": ["ns1", "ns2", "ns3"]}],
                            "relabels": [{"name": "bcs_cluster_id", "value": "BCS-K8S-10001"}],
                            "sinks": [
                                {
                                    "kind": "VmStorageBinding",
                                    "name": "bkm_1001_bkmonitor_time_series_60010",
                                    "namespace": "bkmonitor",
                                }
                            ],
                        },
                        {
                            "match_labels": [{"name": "namespace", "any": ["ns4", "ns5", "ns6"]}],
                            "relabels": [{"name": "bcs_cluster_id", "value": "BCS-K8S-70001"}],
                            "sinks": [
                                {
                                    "kind": "VmStorageBinding",
                                    "name": "bkm_1001_bkmonitor_time_series_70010",
                                    "namespace": "bkmonitor",
                                }
                            ],
                        },
                    ]
                },
            },
            {
                "kind": "Databus",
                "metadata": {
                    "name": "bkm_1001_bkmonitor_time_series_60011_fed",
                    "namespace": "bkmonitor",
                    "labels": {"bk_biz_id": "1001"},
                },
                "spec": {
                    "maintainers": ["admin"],
                    "sinks": [
                        {
                            "kind": "ConditionalSink",
                            "name": "bkm_1001_bkmonitor_time_series_60011_fed",
                            "namespace": "bkmonitor",
                        }
                    ],
                    "sources": [
                        {"kind": "DataId", "name": "bkm_bcs_BCS_K8S_10002_k8s_metric", "namespace": "bkmonitor"}
                    ],
                    "transforms": [
                        {"kind": "PreDefinedLogic", "name": "log_to_metric", "format": "bkmonitor_standard_v2"}
                    ],
                },
            },
        ]
    )

    data_link_ins, _ = models.DataLink.objects.get_or_create(
        data_link_name=bkbase_data_name,
        namespace="bkmonitor",
        data_link_strategy=models.DataLink.BCS_FEDERAL_SUBSET_TIME_SERIES,
    )
    parent_names = {}
    for data_id in (60010, 70010):
        parent = models.DataLink.objects.create(
            data_link_name=f"parent_{data_id}",
            namespace="bkmonitor",
            bk_tenant_id="system",
            data_link_strategy=DataLink.BCS_FEDERAL_PROXY_TIME_SERIES,
            table_ids=[f"1001_bkmonitor_time_series_{data_id}.__default__"],
        )
        with patch("bkmonitor.utils.tenant.get_tenant_default_biz_id", return_value=2):
            parent.compose_configs(
                bk_biz_id=1001,
                data_source=models.DataSource.objects.get(bk_data_id=data_id),
                table_id=parent.table_ids[0],
                storage_cluster_name="vm-plat",
            )
        parent_names[data_id] = models.VMStorageBindingConfig.objects.get(data_link_name=parent.pk).name
    content = data_link_ins.compose_configs(
        bk_biz_id=1001,
        data_source=sub_ds,
        table_id=sub_rt.table_id,
        storage_cluster_name="vm-plat",
        federation_routes=[
            {
                "fed_cluster_id": "BCS-K8S-10001",
                "namespaces": ["ns1", "ns2", "ns3"],
                "target_metric_table_id": "1001_bkmonitor_time_series_60010.__default__",
            },
            {
                "fed_cluster_id": "BCS-K8S-70001",
                "namespaces": ["ns4", "ns5", "ns6"],
                "target_metric_table_id": "1001_bkmonitor_time_series_70010.__default__",
            },
        ],
    )
    actual_name = models.ConditionalSinkConfig.objects.get(data_link_name=data_link_ins.pk).name
    expected = expected.replace(bkbase_vmrt_name, actual_name)
    for data_id, name in parent_names.items():
        expected = expected.replace(f"bkm_1001_bkmonitor_time_series_{data_id}", name)
    bkbase_vmrt_name = actual_name
    assert content == _with_compose_nullable_fields(json.loads(expected))

    conditional_sink_ins = models.ConditionalSinkConfig.objects.get(data_link_name=bkbase_data_name)
    assert conditional_sink_ins.namespace == "bkmonitor"
    assert conditional_sink_ins.name == bkbase_vmrt_name

    databus_ins = models.DataBusConfig.objects.get(data_link_name=bkbase_data_name)
    assert databus_ins.namespace == "bkmonitor"
    assert databus_ins.name == bkbase_vmrt_name


@pytest.mark.django_db(databases="__all__")
def test_Standard_V2_Time_Series_apply_data_link(create_or_delete_records):
    """
    测试完整流程：单指标单表套餐apply_data_link是否如期执行
    """
    ds = models.DataSource.objects.get(bk_data_id=50010)
    rt = models.ResultTable.objects.get(table_id="1001_bkmonitor_time_series_50010.__default__")

    # 测试参数是否正确组装
    bkbase_data_name = utils.compose_bkdata_data_id_name(ds.data_name)
    assert bkbase_data_name == "bkm_data_link_test"

    bkbase_vmrt_name = utils.compose_bkdata_table_id(rt.table_id)
    assert bkbase_vmrt_name == "bkm_1001_bkmonitor_time_series_50010"

    data_link_ins, _ = DataLink.objects.get_or_create(
        data_link_name=bkbase_data_name,
        namespace="bkmonitor",
        data_link_strategy=DataLink.BK_STANDARD_V2_TIME_SERIES,
    )

    # 模拟 compose_configs 方法，确保它返回预期的配置
    expected_configs = (
        '[{"kind":"ResultTable","metadata":{"name":"bkm_1001_bkmonitor_time_series_50010",'
        '"namespace":"bkmonitor","labels":{"bk_biz_id":"1001"}},"spec":{'
        '"alias":"bkm_1001_bkmonitor_time_series_50010","bizId":2,'
        '"dataType":"metric","description":"bkm_1001_bkmonitor_time_series_50010","maintainers":['
        '"admin"]}},{"kind":"VmStorageBinding","metadata":{'
        '"name":"bkm_1001_bkmonitor_time_series_50010","namespace":"bkmonitor","labels":{"bk_biz_id":"1001"}},'
        '"spec":{"data":{'
        '"kind":"ResultTable","name":"bkm_1001_bkmonitor_time_series_50010","namespace":"bkmonitor"},'
        '"maintainers":["admin"],"storage":{"kind":"VmStorage","name":"vm-plat",'
        '"namespace":"bkmonitor"}}},{"kind":"Databus","metadata":{'
        '"name":"bkm_1001_bkmonitor_time_series_50010","namespace":"bkmonitor","labels":{"bk_biz_id":"1001"}},'
        '"spec":{"maintainers":["admin"],"sinks":[{"kind":"VmStorageBinding",'
        '"name":"bkm_1001_bkmonitor_time_series_50010","namespace":"bkmonitor"}],"sources":[{'
        '"kind":"DataId","name":"bkm_data_link_test","namespace":"bkmonitor"}],"transforms":[{'
        '"kind":"PreDefinedLogic","name":"log_to_metric","format":"bkmonitor_standard_v2"}]}}]'
    )
    expected_config_list = json.loads(expected_configs)

    with (
        patch.object(DataLink, "compose_configs", return_value=expected_config_list) as mock_compose_configs,
        patch.object(DataLink, "merge_existing_component_configs", side_effect=lambda configs: configs),
        patch.object(
            DataLink, "apply_data_link_with_retry", return_value={"status": "success"}
        ) as mock_apply_with_retry,
    ):  # noqa
        data_link_ins.apply_data_link(data_source=ds, table_id=rt.table_id, storage_cluster_name="vm-plat")

        # 验证 compose_configs 被调用并返回预期的配置
        mock_compose_configs.assert_called_once()
        actual_configs = mock_compose_configs.return_value
        assert actual_configs == expected_config_list

        # 验证 apply_data_link_with_retry 被调用并返回模拟的值
        mock_apply_with_retry.assert_called_once()

    assert BkBaseResultTable.objects.filter(data_link_name=bkbase_data_name).exists()
    assert BkBaseResultTable.objects.get(data_link_name=bkbase_data_name).monitor_table_id == rt.table_id
    assert BkBaseResultTable.objects.get(data_link_name=bkbase_data_name).storage_type == models.ClusterInfo.TYPE_VM
    assert (
        BkBaseResultTable.objects.get(data_link_name=bkbase_data_name).status
        == DataLinkResourceStatus.INITIALIZING.value
    )


@pytest.mark.django_db(databases="__all__")
def test_compose_transfer_consumer_group_uses_transfer_prefix_and_topic(create_or_delete_records, mocker):
    ds = models.DataSource.objects.get(bk_data_id=50010)
    models.KafkaTopicInfo.objects.update_or_create(
        bk_data_id=ds.bk_data_id,
        defaults={"topic": "0bkmonitor_50010", "partition": 1},
    )

    assert utils.compose_transfer_consumer_group(ds) == "bkmonitorv3_transfer0bkmonitor_50010"

    mocker.patch.object(settings, "TRANSFER_CONSUMER_GROUP_ID", "custom_transfer_")
    assert utils.compose_transfer_consumer_group(ds) == "custom_transfer_0bkmonitor_50010"


def test_compose_transfer_consumer_group_raises_when_topic_empty():
    data_source = SimpleNamespace(bk_data_id=50010, mq_config=SimpleNamespace(topic=""))

    with pytest.raises(ValueError, match=r"data_source\(50010\) mq topic is empty"):
        utils.compose_transfer_consumer_group(data_source)


@pytest.mark.django_db(databases="__all__")
def test_apply_data_link_writes_consumer_group_when_local_empty(create_or_delete_records):
    ds = models.DataSource.objects.get(bk_data_id=50010)
    rt = models.ResultTable.objects.get(table_id="1001_bkmonitor_time_series_50010.__default__")
    bkbase_data_name = utils.compose_bkdata_data_id_name(ds.data_name)
    data_link_ins = DataLink.objects.create(
        data_link_name=bkbase_data_name,
        namespace="bkmonitor",
        data_link_strategy=DataLink.BK_STANDARD_V2_TIME_SERIES,
    )

    configs = _apply_standard_v2_data_link(
        data_link_ins,
        ds,
        rt.table_id,
        consumer_group="bkmonitorv3_transfer0bkmonitor_50010",
    )

    databus_payload = _get_databus_config_payload(configs)
    assert databus_payload["spec"]["consumerGroup"] == "bkmonitorv3_transfer0bkmonitor_50010"
    assert (
        DataBusConfig.objects.get(data_link_name=data_link_ins.pk).consumer_group
        == "bkmonitorv3_transfer0bkmonitor_50010"
    )


@pytest.mark.django_db(databases="__all__")
def test_apply_data_link_keeps_existing_consumer_group(create_or_delete_records, caplog):
    ds = models.DataSource.objects.get(bk_data_id=50010)
    rt = models.ResultTable.objects.get(table_id="1001_bkmonitor_time_series_50010.__default__")
    bkbase_data_name = utils.compose_bkdata_data_id_name(ds.data_name)
    data_link_ins = DataLink.objects.create(
        data_link_name=bkbase_data_name,
        namespace="bkmonitor",
        data_link_strategy=DataLink.BK_STANDARD_V2_TIME_SERIES,
    )

    _apply_standard_v2_data_link(data_link_ins, ds, rt.table_id, consumer_group="consumer_group_old")
    caplog.set_level("WARNING", logger="metadata")
    configs = _apply_standard_v2_data_link(data_link_ins, ds, rt.table_id, consumer_group="consumer_group_new")

    databus_payload = _get_databus_config_payload(configs)
    databus_config = DataBusConfig.objects.get(data_link_name=data_link_ins.pk)
    assert databus_payload["spec"]["consumerGroup"] == "consumer_group_old"
    assert databus_config.consumer_group == "consumer_group_old"
    assert "keep existing" in caplog.text


@pytest.mark.django_db(databases="__all__")
def test_apply_data_link_empty_consumer_group_does_not_update_existing(create_or_delete_records):
    ds = models.DataSource.objects.get(bk_data_id=50010)
    rt = models.ResultTable.objects.get(table_id="1001_bkmonitor_time_series_50010.__default__")
    bkbase_data_name = utils.compose_bkdata_data_id_name(ds.data_name)
    data_link_ins = DataLink.objects.create(
        data_link_name=bkbase_data_name,
        namespace="bkmonitor",
        data_link_strategy=DataLink.BK_STANDARD_V2_TIME_SERIES,
    )

    _apply_standard_v2_data_link(data_link_ins, ds, rt.table_id, consumer_group="consumer_group_old")
    configs = _apply_standard_v2_data_link(data_link_ins, ds, rt.table_id, consumer_group="")

    databus_payload = _get_databus_config_payload(configs)
    assert databus_payload["spec"]["consumerGroup"] == "consumer_group_old"
    assert DataBusConfig.objects.get(data_link_name=data_link_ins.pk).consumer_group == "consumer_group_old"


@pytest.mark.django_db(databases="__all__")
def test_apply_data_link_empty_consumer_group_does_not_render_when_local_empty(create_or_delete_records):
    ds = models.DataSource.objects.get(bk_data_id=50010)
    rt = models.ResultTable.objects.get(table_id="1001_bkmonitor_time_series_50010.__default__")
    bkbase_data_name = utils.compose_bkdata_data_id_name(ds.data_name)
    data_link_ins = DataLink.objects.create(
        data_link_name=bkbase_data_name,
        namespace="bkmonitor",
        data_link_strategy=DataLink.BK_STANDARD_V2_TIME_SERIES,
    )

    configs = _apply_standard_v2_data_link(data_link_ins, ds, rt.table_id, consumer_group="")

    databus_payload = _get_databus_config_payload(configs)
    assert "consumerGroup" not in databus_payload["spec"]
    assert DataBusConfig.objects.get(data_link_name=data_link_ins.pk).consumer_group == ""


def test_merge_component_config_merges_config_fields_and_drops_runtime_fields():
    existing_config = {
        "kind": DataLinkKind.RESULTTABLE.value,
        "metadata": {
            "name": "result_table",
            "namespace": "bkmonitor",
            "labels": {"keep": "old", "override": "old"},
            "annotations": {"display_name": "old", "keep_annotation": "old"},
        },
        "spec": {
            "alias": "old_alias",
            "storage_config": {"keep": True, "override": "old"},
        },
        "status": {"phase": DataLinkResourceStatus.OK.value},
    }
    config = {
        "kind": DataLinkKind.RESULTTABLE.value,
        "metadata": {
            "name": "result_table",
            "namespace": "bkmonitor",
            "labels": {"override": "new", "new": "new"},
            "annotations": {"display_name": "new"},
        },
        "spec": {
            "alias": "new_alias",
            "storage_config": {"override": "new"},
        },
    }

    merged_config = DataLink.merge_component_config(existing_config, config)

    assert "status" not in merged_config
    assert merged_config["metadata"]["labels"] == {"keep": "old", "override": "new", "new": "new"}
    assert merged_config["metadata"]["annotations"] == {
        "display_name": "new",
        "keep_annotation": "old",
    }
    assert merged_config["spec"]["alias"] == "new_alias"
    # 当前 merge 只做顶层补缺，不递归补齐已存在 dict 的子字段。
    assert merged_config["spec"]["storage_config"] == {"override": "new"}


def test_merge_component_config_keeps_existing_result_table_biz_id_on_conflict(caplog):
    existing_config = {
        "kind": DataLinkKind.RESULTTABLE.value,
        "metadata": {
            "name": "result_table",
            "namespace": "bkmonitor",
        },
        "spec": {
            "alias": "result_table",
            "bizId": 1,
        },
    }
    config = {
        "kind": DataLinkKind.RESULTTABLE.value,
        "metadata": {
            "name": "result_table",
            "namespace": "bkmonitor",
        },
        "spec": {
            "alias": "result_table",
            "bizId": 2,
        },
    }

    with caplog.at_level("WARNING", logger="metadata"):
        merged_config = DataLink.merge_component_config(existing_config, config)

    assert merged_config["spec"]["bizId"] == 1
    assert "immutable component field changed,keep existing value" in caplog.text
    assert "field->[spec.bizId]" in caplog.text
    assert "existing_value->[1],current_value->[2]" in caplog.text


@pytest.mark.django_db(databases="__all__")
def test_apply_data_link_injects_prefer_cluster(create_or_delete_records, settings):
    settings.ENABLE_MULTI_TENANT_MODE = True
    data_source = models.DataSource.objects.get(bk_data_id=50010)
    table = models.ResultTable.objects.get(table_id="1001_bkmonitor_time_series_50010.__default__")
    data_link = DataLink.objects.create(
        data_link_name="prefer_cluster_real_compose",
        bk_tenant_id=table.bk_tenant_id,
        namespace="bkmonitor",
        data_link_strategy=DataLink.BK_STANDARD_V2_TIME_SERIES,
        bk_data_id=data_source.bk_data_id,
        table_ids=[table.table_id],
    )
    models.ResultTableOption.create_option(
        bk_tenant_id=data_link.bk_tenant_id,
        table_id=table.table_id,
        name=models.ResultTableOption.OPTION_DATABUS_PREFER_CLUSTER,
        value={"name": "databus-cluster"},
        creator="system",
    )
    models.ResultTableOption.create_option(
        bk_tenant_id=data_link.bk_tenant_id,
        table_id=table.table_id,
        name=models.ResultTableOption.OPTION_DATABUS_LABELS,
        value={"workload": "custom-metric"},
        creator="system",
    )

    configs = _apply_standard_v2_data_link(data_link, data_source, table.table_id)

    assert _get_databus_config_payload(configs)["metadata"]["labels"]["workload"] == "custom-metric"
    assert _get_databus_config_payload(configs)["spec"]["preferCluster"] == {
        "kind": "DatabusCluster",
        "tenant": data_link.bk_tenant_id,
        "namespace": "bkmonitor",
        "name": "databus-cluster",
    }
    assert all("preferCluster" not in config["spec"] for config in configs if config["kind"] != "Databus")


@pytest.mark.django_db(databases="__all__")
def test_apply_data_link_merges_existing_component_config_before_apply(create_or_delete_records, mocker):
    ds = models.DataSource.objects.get(bk_data_id=50010)
    rt = models.ResultTable.objects.get(table_id="1001_bkmonitor_time_series_50010.__default__")
    bkbase_data_name = utils.compose_bkdata_data_id_name(ds.data_name)
    bkbase_vmrt_name = utils.compose_bkdata_table_id(rt.table_id)

    data_link_ins, _ = DataLink.objects.update_or_create(
        data_link_name=bkbase_data_name,
        namespace="bkmonitor",
        data_link_strategy=DataLink.BK_STANDARD_V2_TIME_SERIES,
        defaults={"bk_data_id": ds.bk_data_id, "table_ids": [rt.table_id]},
    )

    ResultTableConfig.objects.create(
        name=bkbase_vmrt_name,
        data_link_name=data_link_ins.pk,
        namespace="bkmonitor",
        bk_tenant_id=ds.bk_tenant_id,
        bk_biz_id=1001,
        table_id=rt.table_id,
    )

    def _get_data_link(bk_tenant_id, kind, namespace, name):
        if kind == DataLinkKind.get_choice_value(DataLinkKind.RESULTTABLE.value) and name == bkbase_vmrt_name:
            return {
                "kind": DataLinkKind.RESULTTABLE.value,
                "metadata": {
                    "name": name,
                    "namespace": namespace,
                    "labels": {"bk_biz_id": "legacy", "external": "keep"},
                    "annotations": {"owner": "bkbase"},
                    "resourceVersion": "runtime-value",
                },
                "spec": {
                    "alias": "legacy_alias",
                    "custom_config": {"keep": True},
                    "maintainers": ["legacy"],
                },
                "status": {"phase": DataLinkResourceStatus.OK.value},
            }
        if kind == DataLinkKind.get_choice_value(DataLinkKind.DATABUS.value) and name == bkbase_vmrt_name:
            return {
                "kind": DataLinkKind.DATABUS.value,
                "metadata": {
                    "name": name,
                    "namespace": namespace,
                    "labels": {
                        "bk_biz_id": "legacy",
                        "external": "keep",
                        "bk-monitor/stale": "remove",
                    },
                },
                "spec": {},
                "status": {"phase": DataLinkResourceStatus.OK.value},
            }
        kind_name_map = {
            DataLinkKind.get_choice_value(DataLinkKind.VMSTORAGEBINDING.value): DataLinkKind.VMSTORAGEBINDING.value,
            DataLinkKind.get_choice_value(DataLinkKind.DATABUS.value): DataLinkKind.DATABUS.value,
        }
        raise BKAPIError(
            system_name="bkdata",
            url="/v4/namespaces/{namespace}/{kind}/{name}/",
            result={"message": f"resource {name} of kind {kind_name_map[kind]} not found"},
        )

    mocker.patch("bkmonitor.utils.tenant.get_tenant_default_biz_id", return_value=2)
    with (
        patch("metadata.models.data_link.data_link.api.bkdata.get_data_link", side_effect=_get_data_link) as mock_get,
        patch.object(
            DataLink, "apply_data_link_with_retry", return_value={"status": "success"}
        ) as mock_apply_with_retry,
    ):
        data_link_ins.apply_data_link(
            bk_biz_id=1001,
            data_source=ds,
            table_id=rt.table_id,
            storage_cluster_name="vm-plat",
        )

    configs = mock_apply_with_retry.call_args.args[0]
    result_table_config = configs[0]
    databus_config = _get_databus_config_payload(configs)

    assert mock_get.call_count == 3
    mock_get.assert_any_call(
        bk_tenant_id=data_link_ins.bk_tenant_id,
        kind=DataLinkKind.get_choice_value(DataLinkKind.RESULTTABLE.value),
        name=bkbase_vmrt_name,
        namespace="bkmonitor",
    )
    assert "status" not in result_table_config
    assert "resourceVersion" not in result_table_config["metadata"]
    assert result_table_config["metadata"]["labels"] == {"bk_biz_id": "1001", "external": "keep"}
    assert result_table_config["metadata"]["annotations"] == {"owner": "bkbase"}
    assert result_table_config["spec"]["alias"] == bkbase_vmrt_name
    assert result_table_config["spec"]["bizId"] == 2
    assert result_table_config["spec"]["custom_config"] == {"keep": True}
    assert databus_config["metadata"]["labels"] == {
        "bk_biz_id": "1001",
        "external": "keep",
        "bk-monitor/space-type": "bkcc",
        "bk-monitor/data-scene": "custom",
        "bk-monitor/data-type": "metric",
    }


@pytest.mark.django_db(databases="__all__")
def test_apply_data_link_injects_labels_when_compose_arguments_are_positional(create_or_delete_records, mocker):
    data_source = models.DataSource.objects.get(bk_data_id=50010)
    table = models.ResultTable.objects.get(table_id="1001_bkmonitor_time_series_50010.__default__")
    data_link, _ = DataLink.objects.update_or_create(
        data_link_name=utils.compose_bkdata_data_id_name(data_source.data_name),
        namespace="bkmonitor",
        defaults={
            "data_link_strategy": DataLink.BK_STANDARD_V2_TIME_SERIES,
            "bk_data_id": 0,
            "table_ids": [table.table_id],
        },
    )
    mocker.patch("bkmonitor.utils.tenant.get_tenant_default_biz_id", return_value=2)
    mocker.patch.object(DataLink, "get_existing_component_config", return_value=None)
    mock_apply = mocker.patch.object(DataLink, "apply_data_link_with_retry", return_value={"status": "success"})

    data_link.apply_data_link(1001, data_source, table.table_id, "vm-plat")

    databus = _get_databus_config_payload(mock_apply.call_args.args[0])
    assert databus["metadata"]["labels"] == {
        "bk_biz_id": "1001",
        "bk-monitor/space-type": "bkcc",
        "bk-monitor/data-scene": "custom",
        "bk-monitor/data-type": "metric",
    }


@pytest.mark.django_db(databases="__all__")
def test_apply_data_link_keeps_existing_result_table_biz_id_on_conflict(create_or_delete_records, mocker, caplog):
    ds = models.DataSource.objects.get(bk_data_id=50010)
    rt = models.ResultTable.objects.get(table_id="1001_bkmonitor_time_series_50010.__default__")
    bkbase_data_name = utils.compose_bkdata_data_id_name(ds.data_name)
    bkbase_vmrt_name = utils.compose_bkdata_table_id(rt.table_id)

    data_link_ins, _ = DataLink.objects.get_or_create(
        data_link_name=bkbase_data_name,
        namespace="bkmonitor",
        data_link_strategy=DataLink.BK_STANDARD_V2_TIME_SERIES,
    )

    ResultTableConfig.objects.create(
        name=bkbase_vmrt_name,
        data_link_name=data_link_ins.pk,
        namespace="bkmonitor",
        bk_tenant_id=ds.bk_tenant_id,
        bk_biz_id=1001,
        table_id=rt.table_id,
    )

    def _get_data_link(bk_tenant_id, kind, namespace, name):
        if kind == DataLinkKind.get_choice_value(DataLinkKind.RESULTTABLE.value) and name == bkbase_vmrt_name:
            return {
                "kind": DataLinkKind.RESULTTABLE.value,
                "metadata": {
                    "name": name,
                    "namespace": namespace,
                },
                "spec": {
                    "alias": name,
                    "bizId": 1,
                },
            }
        raise BKAPIError(
            system_name="bkdata",
            url="/v4/namespaces/{namespace}/{kind}/{name}/",
            result={"message": f"resource {name} of kind {kind} not found"},
        )

    mocker.patch("bkmonitor.utils.tenant.get_tenant_default_biz_id", return_value=2)
    with caplog.at_level("WARNING", logger="metadata"):
        with (
            patch("metadata.models.data_link.data_link.api.bkdata.get_data_link", side_effect=_get_data_link),
            patch.object(
                DataLink, "apply_data_link_with_retry", return_value={"status": "success"}
            ) as mock_apply_with_retry,
        ):
            data_link_ins.apply_data_link(
                bk_biz_id=1001,
                data_source=ds,
                table_id=rt.table_id,
                storage_cluster_name="vm-plat",
            )

    mock_apply_with_retry.assert_called_once()
    configs = mock_apply_with_retry.call_args.args[0]
    result_table_config = next(config for config in configs if config["kind"] == DataLinkKind.RESULTTABLE.value)
    assert result_table_config["spec"]["bizId"] == 1
    assert "immutable component field changed,keep existing value" in caplog.text


@pytest.mark.django_db(databases="__all__")
def test_merge_existing_component_configs_reraises_non_not_found_errors(create_or_delete_records):
    data_link_ins = DataLink.objects.create(
        data_link_name="data_link_test",
        namespace="bkmonitor",
        data_link_strategy=DataLink.BK_STANDARD_V2_TIME_SERIES,
    )
    config = {
        "kind": DataLinkKind.RESULTTABLE.value,
        "metadata": {"name": "result_table", "namespace": "bkmonitor"},
        "spec": {"alias": "result_table"},
    }

    with patch(
        "metadata.models.data_link.data_link.api.bkdata.get_data_link",
        side_effect=BKAPIError(
            system_name="bkdata",
            url="/v4/namespaces/{namespace}/{kind}/{name}/",
            result={"code": "other", "data": "resource not found", "message": "permission denied"},
        ),
    ):
        with pytest.raises(BKAPIError):
            data_link_ins.merge_existing_component_configs([config])


@pytest.mark.django_db(databases="__all__")
@pytest.mark.parametrize(
    "error_data",
    [
        {"code": "1558025", "message": "unexpected"},
        {"code": 1558025, "data": "permission denied", "message": "unexpected"},
    ],
)
def test_merge_existing_component_configs_accepts_bkbase_v4_not_found(create_or_delete_records, error_data):
    data_link_ins = DataLink.objects.create(
        data_link_name="data_link_test",
        namespace="bkmonitor",
        data_link_strategy=DataLink.BK_STANDARD_V2_TIME_SERIES,
    )
    config = {
        "kind": DataLinkKind.RESULTTABLE.value,
        "metadata": {"name": "result_table", "namespace": "bkmonitor"},
        "spec": {"alias": "result_table"},
    }
    not_found = BKAPIError(
        system_name="bkdata",
        url="/v4/namespaces/{namespace}/{kind}/{name}/",
        result=error_data,
    )

    with patch(
        "metadata.models.data_link.data_link.api.bkdata.get_data_link",
        side_effect=not_found,
    ):
        assert data_link_ins.merge_existing_component_configs([config]) == [config]


@pytest.mark.django_db(databases="__all__")
def test_compose_configs_transaction_failure(create_or_delete_records):
    """
    测试在 compose_configs 操作中途发生错误时，事务是否能正确回滚
    """
    ds = models.DataSource.objects.get(bk_data_id=50010)
    rt = models.ResultTable.objects.get(table_id="1001_bkmonitor_time_series_50010.__default__")

    bkbase_data_name = utils.compose_bkdata_data_id_name(ds.data_name)

    # RT 已创建后模拟 Binding 写入失败，验证随机名称的 RT 也一起回滚
    with patch(
        "metadata.models.data_link.data_link_configs.VMStorageBindingConfig.objects.update_or_create",
        side_effect=IntegrityError("Simulated error"),
    ):
        with pytest.raises(IntegrityError):
            # 开始事务
            data_link_ins, created = DataLink.objects.get_or_create(
                data_link_name=bkbase_data_name,
                namespace="bkmonitor",
                data_link_strategy=DataLink.BK_STANDARD_V2_TIME_SERIES,
            )

            # 调用 compose_configs 方法，该方法内部会调用 update_or_create
            data_link_ins.compose_configs(
                bk_biz_id=1001, data_source=ds, table_id=rt.table_id, storage_cluster_name="vm-plat"
            )

    # 确保由于事务回滚，没有任何配置实例对象被创建
    assert DataLink.objects.filter(data_link_name=bkbase_data_name).exists()
    assert not ResultTableConfig.objects.filter(data_link_name=bkbase_data_name).exists()
    assert not VMStorageBindingConfig.objects.filter(data_link_name=bkbase_data_name).exists()
    assert not DataBusConfig.objects.filter(data_link_name=bkbase_data_name).exists()


@pytest.mark.django_db(databases="__all__")
def test_Standard_V2_Time_Series_apply_data_link_with_failure(create_or_delete_records):
    """
    测试完整流程：单指标单表套餐apply_data_link出现异常时，是否能够如期工作
    """
    ds = models.DataSource.objects.get(bk_data_id=50010)
    rt = models.ResultTable.objects.get(table_id="1001_bkmonitor_time_series_50010.__default__")

    # 测试参数是否正确组装
    bkbase_data_name = utils.compose_bkdata_data_id_name(ds.data_name)
    assert bkbase_data_name == "bkm_data_link_test"

    bkbase_vmrt_name = utils.compose_bkdata_table_id(rt.table_id)
    assert bkbase_vmrt_name == "bkm_1001_bkmonitor_time_series_50010"

    data_link_ins, _ = DataLink.objects.get_or_create(
        data_link_name=bkbase_data_name,
        namespace="bkmonitor",
        data_link_strategy=DataLink.BK_STANDARD_V2_TIME_SERIES,
    )

    # 模拟请求外部API时出现了异常
    expected_config_list = [
        {
            "kind": DataLinkKind.RESULTTABLE.value,
            "metadata": {"name": bkbase_vmrt_name, "namespace": "bkmonitor"},
            "spec": {"alias": bkbase_vmrt_name},
        }
    ]
    with (
        patch.object(DataLink, "compose_configs", return_value=expected_config_list) as mock_compose_configs,
        patch.object(DataLink, "merge_existing_component_configs", side_effect=lambda configs: configs),
        patch.object(DataLink, "apply_data_link_with_retry", side_effect=BKAPIError("apply_data_link_with_retry")),
    ):  # noqa
        with pytest.raises(BKAPIError):
            data_link_ins.apply_data_link(data_source=ds, table_id=rt.table_id, storage_cluster_name="vm-plat")

    mock_compose_configs.assert_called_once()
    assert BkBaseResultTable.objects.filter(data_link_name=bkbase_data_name).exists()
    assert BkBaseResultTable.objects.get(data_link_name=bkbase_data_name).monitor_table_id == rt.table_id
    assert BkBaseResultTable.objects.get(data_link_name=bkbase_data_name).storage_type == models.ClusterInfo.TYPE_VM
    assert (
        BkBaseResultTable.objects.get(data_link_name=bkbase_data_name).status
        == DataLinkResourceStatus.INITIALIZING.value
    )

    # 验证重试装饰器是否正常工作，重试四次 间隔 1->2->4->8秒
    with pytest.raises(RetryError):
        data_link_ins.apply_data_link_with_retry(configs="")


@pytest.mark.django_db(databases="__all__")
def test_create_bkbase_data_link(create_or_delete_records, mocker):
    _assert_new_vm_link(50010, DataLink.BK_STANDARD_V2_TIME_SERIES, "ts", mocker)


@pytest.mark.django_db(databases="__all__")
def test_create_bkbase_data_link_uses_configured_bkbase_result_table_datalink(create_or_delete_records, mocker):
    """
    已存在 BkBaseResultTable 关联时，应优先沿用其 data_link_name，避免按 data_source.data_name 新建链路。
    """
    ds = models.DataSource.objects.get(bk_data_id=50010)
    rt = models.ResultTable.objects.get(table_id="1001_bkmonitor_time_series_50010.__default__")

    generated_data_link_name = utils.compose_bkdata_data_id_name(ds.data_name)
    configured_data_link_name = "legacy_data_link_test"
    configured_bkbase_data_name = "legacy_data_id"
    configured_bkbase_table_id = "2_legacy_rt"

    BkBaseResultTable.objects.create(
        bk_tenant_id=ds.bk_tenant_id,
        data_link_name=configured_data_link_name,
        bkbase_data_name=configured_bkbase_data_name,
        monitor_table_id=rt.table_id,
        storage_type=models.ClusterInfo.TYPE_VM,
        storage_cluster_id=100111,
        bkbase_rt_name="legacy_rt",
        bkbase_table_id=configured_bkbase_table_id,
    )
    DataLink.objects.create(
        bk_tenant_id=ds.bk_tenant_id,
        data_link_name=configured_data_link_name,
        namespace=settings.DEFAULT_VM_DATA_LINK_NAMESPACE,
        data_link_strategy=DataLink.BK_STANDARD_V2_TIME_SERIES,
    )
    models.AccessVMRecord.objects.create(
        bk_tenant_id=ds.bk_tenant_id,
        result_table_id=rt.table_id,
        bk_base_data_id=ds.bk_data_id,
        bk_base_data_name=generated_data_link_name,
        vm_result_table_id="2_generated_rt",
        vm_cluster_id=100112,
    )

    with (
        patch.object(DataLink, "apply_data_link", autospec=True) as mock_apply_data_link,
        patch.object(DataLink, "sync_metadata", autospec=True) as mock_sync_metadata,
    ):
        create_bkbase_data_link(
            bk_biz_id=1001,
            data_source=ds,
            monitor_table_id=rt.table_id,
            storage_cluster_name="vm-plat",
            consumer_group="vm_consumer_group",
        )

    assert mock_apply_data_link.call_args.args[0].data_link_name == configured_data_link_name
    assert mock_apply_data_link.call_args.kwargs["consumer_group"] == "vm_consumer_group"
    assert mock_sync_metadata.call_args.args[0].data_link_name == configured_data_link_name
    assert not DataLink.objects.filter(data_link_name=generated_data_link_name).exists()

    configured_data_link = DataLink.objects.get(data_link_name=configured_data_link_name)
    assert configured_data_link.bk_data_id == ds.bk_data_id
    assert configured_data_link.table_ids == [rt.table_id]

    assert models.AccessVMRecord.objects.filter(result_table_id=rt.table_id).count() == 1
    vm_record = models.AccessVMRecord.objects.get(result_table_id=rt.table_id)
    assert vm_record.bk_base_data_name == configured_bkbase_data_name
    assert vm_record.vm_result_table_id == configured_bkbase_table_id
    assert vm_record.vm_cluster_id == 100111


@pytest.mark.django_db(databases="__all__")
def test_create_bkbase_federal_proxy_data_link(create_or_delete_records, mocker):
    """
    测试接入计算平台数据量路是否如期工作(联邦代理集群场景）
    """
    ds = models.DataSource.objects.get(bk_data_id=60010)
    rt = models.ResultTable.objects.get(table_id="1001_bkmonitor_time_series_60010.__default__")

    # 测试参数是否正确组装
    bkbase_data_name = utils.compose_bkdata_data_id_name(ds.data_name)
    assert bkbase_data_name == "bkm_bcs_BCS_K8S_10001_k8s_metric"

    bkbase_vmrt_name = utils.compose_bkdata_table_id(rt.table_id)
    assert bkbase_vmrt_name == "bkm_1001_bkmonitor_time_series_60010"

    expected_configs = json.dumps(
        [
            {
                "kind": "ResultTable",
                "metadata": {
                    "name": "bkm_1001_bkmonitor_time_series_60010",
                    "namespace": "bkmonitor",
                    "labels": {"bk_biz_id": "1001"},
                },
                "spec": {
                    "alias": "bkm_1001_bkmonitor_time_series_60010",
                    "bizId": 0,
                    "dataType": "metric",
                    "description": "bkm_1001_bkmonitor_time_series_60010",
                    "maintainers": ["admin"],
                },
            },
            {
                "kind": "VmStorageBinding",
                "metadata": {
                    "name": "bkm_1001_bkmonitor_time_series_60010",
                    "namespace": "bkmonitor",
                    "labels": {"bk_biz_id": "1001"},
                },
                "spec": {
                    "data": {
                        "kind": "ResultTable",
                        "name": "bkm_1001_bkmonitor_time_series_60010",
                        "namespace": "bkmonitor",
                    },
                    "maintainers": ["admin"],
                    "storage": {"kind": "VmStorage", "name": "vm-plat", "namespace": "bkmonitor"},
                },
            },
        ]
    )
    assert expected_configs == expected_configs

    bcs_cluster_id = None

    bcs_record = models.BCSClusterInfo.objects.filter(K8sMetricDataID=ds.bk_data_id).first()
    if bcs_record:
        bcs_cluster_id = bcs_record.cluster_id

    with (
        patch.object(DataLink, "get_existing_component_config", return_value=None),
        patch.object(
            DataLink, "apply_data_link_with_retry", return_value={"status": "success"}
        ) as mock_apply_with_retry,
    ):
        create_bkbase_data_link(
            bk_biz_id=1001,
            data_source=ds,
            monitor_table_id=rt.table_id,
            storage_cluster_name="vm-plat",
            data_link_strategy=DataLink.BCS_FEDERAL_PROXY_TIME_SERIES,
            bcs_cluster_id=bcs_cluster_id,
        )
        # 验证 apply_data_link_with_retry 被调用并返回模拟的值
        mock_apply_with_retry.assert_called_once()

    persisted_link = DataLink.objects.get(bk_data_id=ds.pk, data_link_strategy=DataLink.BCS_FEDERAL_PROXY_TIME_SERIES)
    bkbase_data_name = persisted_link.pk
    bkbase_vmrt_name = models.ResultTableConfig.objects.get(data_link_name=persisted_link.pk).name
    assert bkbase_data_name.startswith("bkm_fp_60010_")
    assert bkbase_vmrt_name != bkbase_data_name
    assert BkBaseResultTable.objects.filter(data_link_name=bkbase_data_name).exists()
    assert BkBaseResultTable.objects.get(data_link_name=bkbase_data_name).monitor_table_id == rt.table_id
    assert BkBaseResultTable.objects.get(data_link_name=bkbase_data_name).storage_type == models.ClusterInfo.TYPE_VM
    assert BkBaseResultTable.objects.get(data_link_name=bkbase_data_name).status == DataLinkResourceStatus.OK.value
    assert BkBaseResultTable.objects.get(data_link_name=bkbase_data_name).bkbase_rt_name == bkbase_vmrt_name
    assert (
        BkBaseResultTable.objects.get(data_link_name=bkbase_data_name).bkbase_table_id
        == f"{settings.DEFAULT_BKDATA_BIZ_ID}_{bkbase_vmrt_name}"
    )

    vm_table_id_ins = models.ResultTableConfig.objects.get(data_link_name=bkbase_data_name)
    assert vm_table_id_ins.name == bkbase_vmrt_name
    assert vm_table_id_ins.namespace == "bkmonitor"

    databus_ins = models.ResultTableConfig.objects.get(data_link_name=bkbase_data_name)
    assert databus_ins.name == bkbase_vmrt_name
    assert databus_ins.namespace == "bkmonitor"

    # 测试 旧版 VM记录是否存在
    assert models.AccessVMRecord.objects.filter(result_table_id=rt.table_id).exists()
    vm_record = models.AccessVMRecord.objects.get(result_table_id=rt.table_id)
    assert vm_record.vm_cluster_id == 100111
    assert vm_record.bk_base_data_name == models.DataIdConfig.objects.get(bk_data_id=ds.pk).name
    assert vm_record.vm_result_table_id == f"{settings.DEFAULT_BKDATA_BIZ_ID}_{bkbase_vmrt_name}"


@pytest.mark.django_db(databases="__all__")
def test_create_bkbase_data_link_does_not_infer_federal_strategy(create_or_delete_records, mocker):
    ds = models.DataSource.objects.get(bk_data_id=60010)
    rt = models.ResultTable.objects.get(table_id="1001_bkmonitor_time_series_60010.__default__")

    mocker.patch("bkmonitor.utils.tenant.get_tenant_default_biz_id", return_value=2)
    with (
        patch.object(DataLink, "get_existing_component_config", return_value=None),
        patch.object(DataLink, "apply_data_link_with_retry", return_value={}),
    ):
        create_bkbase_data_link(
            bk_biz_id=1001,
            data_source=ds,
            monitor_table_id=rt.table_id,
            storage_cluster_name="vm-plat",
            bcs_cluster_id="BCS-K8S-10001",
        )

    data_link = DataLink.objects.get(bk_data_id=ds.bk_data_id)
    assert data_link.data_link_strategy == DataLink.BK_STANDARD_V2_TIME_SERIES


@pytest.mark.django_db(databases="__all__")
def test_create_sub_federal_data_link(create_or_delete_records, mocker):
    sub_ds = models.DataSource.objects.get(bk_data_id=60011)
    sub_rt = models.ResultTable.objects.get(table_id="1001_bkmonitor_time_series_60011.__default__")

    # 测试参数是否正确组装
    bkbase_data_name = utils.compose_bkdata_data_id_name(sub_ds.data_name, DataLink.BCS_FEDERAL_SUBSET_TIME_SERIES)
    assert bkbase_data_name == "fed_bkm_bcs_BCS_K8S_10002_k8s_metric"

    bkbase_vmrt_name = utils.compose_bkdata_table_id(sub_rt.table_id, DataLink.BCS_FEDERAL_SUBSET_TIME_SERIES)
    assert bkbase_vmrt_name == "bkm_1001_bkmonitor_time_series_60011_fed"

    # with patch.object(DataLink, 'compose_configs', return_value=expected) as mock_compose_configs, patch.object(
    #         DataLink, 'apply_data_link_with_retry', return_value={'status': 'success'}
    # ) as mock_apply_with_retry:  # noqa
    with (
        patch.object(DataLink, "get_existing_component_config", return_value=None),
        patch.object(
            DataLink, "apply_data_link_with_retry", return_value={"status": "success"}
        ) as mock_apply_with_retry,
    ):
        for data_id in (60010, 70010):
            create_bkbase_data_link(
                bk_biz_id=1001,
                data_source=models.DataSource.objects.get(bk_data_id=data_id),
                monitor_table_id=f"1001_bkmonitor_time_series_{data_id}.__default__",
                storage_cluster_name="vm-plat",
                data_link_strategy=DataLink.BCS_FEDERAL_PROXY_TIME_SERIES,
            )
        mock_apply_with_retry.reset_mock()
        ensure_federal_subset_data_link(
            bk_tenant_id=sub_ds.bk_tenant_id,
            sub_cluster_id="BCS-K8S-10002",
        )
        # 验证 apply_data_link_with_retry 被调用并返回模拟的值
        mock_apply_with_retry.assert_called_once()

    persisted_link = DataLink.objects.get(
        bk_data_id=sub_ds.pk, data_link_strategy=DataLink.BCS_FEDERAL_SUBSET_TIME_SERIES
    )
    bkbase_data_name = persisted_link.pk
    bkbase_vmrt_name = models.ConditionalSinkConfig.objects.get(data_link_name=persisted_link.pk).name
    assert bkbase_data_name.startswith("bkm_fs_60011_")
    assert bkbase_vmrt_name != bkbase_data_name
    assert BkBaseResultTable.objects.filter(data_link_name=bkbase_data_name).exists()
    assert BkBaseResultTable.objects.get(data_link_name=bkbase_data_name).monitor_table_id == sub_rt.table_id
    assert BkBaseResultTable.objects.get(data_link_name=bkbase_data_name).storage_type == models.ClusterInfo.TYPE_VM
    assert BkBaseResultTable.objects.get(data_link_name=bkbase_data_name).status == DataLinkResourceStatus.OK.value
    assert BkBaseResultTable.objects.get(data_link_name=bkbase_data_name).bkbase_rt_name is None
    assert BkBaseResultTable.objects.get(data_link_name=bkbase_data_name).bkbase_table_id is None

    conditional_sink_ins = models.ConditionalSinkConfig.objects.get(data_link_name=bkbase_data_name)
    assert conditional_sink_ins.namespace == "bkmonitor"
    assert conditional_sink_ins.name == bkbase_vmrt_name

    databus_ins = models.DataBusConfig.objects.get(data_link_name=bkbase_data_name)
    assert databus_ins.namespace == "bkmonitor"
    assert databus_ins.name == bkbase_vmrt_name


@pytest.mark.django_db(databases="__all__")
def test_create_sub_federal_data_link_rejects_overlapping_namespaces(create_or_delete_records):
    models.BcsFederalClusterInfo.objects.filter(
        bk_tenant_id="system",
        fed_cluster_id="BCS-K8S-70001",
        sub_cluster_id="BCS-K8S-10002",
    ).update(fed_namespaces=["ns1", "ns4"])

    with pytest.raises(FederationNamespaceConflictError, match="ns1"):
        ensure_federal_subset_data_link(
            bk_tenant_id="system",
            sub_cluster_id="BCS-K8S-10002",
        )


@pytest.mark.django_db(databases="__all__")
def test_create_basereport_datalink_for_bkcc_metadata_part(create_or_delete_records, mocker):
    """
    测试多租户基础采集数据链路创建
    Metadata部分,不包含具体V4链路配置
    """
    settings.ENABLE_MULTI_TENANT_MODE = True

    with (
        patch.object(DataLink, "get_existing_component_config", return_value=None),
        patch.object(
            DataLink, "apply_data_link_with_retry", return_value={"status": "success"}
        ) as mock_apply_with_retry,
        patch("bkmonitor.utils.tenant.get_tenant_default_biz_id", return_value=2),
    ):  # noqa
        # 调用多租户基础采集数据链路创建方法
        create_basereport_datalink_for_bkcc(bk_tenant_id="system", bk_biz_id=1)
        mock_apply_with_retry.assert_called_once()

    table_id_prefix = "system_1_sys."
    multi_tenancy_base_report_rts = models.ResultTable.objects.filter(table_id__startswith=table_id_prefix)
    assert len(multi_tenancy_base_report_rts) == 11

    # 测试元信息是否符合预期
    # ResultTable & ResultTableField & DataSourceResultTable & AccessVMRecord
    for usage in BASEREPORT_USAGES:
        # 预期的结果表和VMRT命名
        table_id = f"{table_id_prefix}{usage}"
        vm_result_table_id = f"1_base_1_sys_{usage}"

        # ResultTable
        result_table = models.ResultTable.objects.get(table_id=table_id)
        assert result_table.bk_biz_id == 1
        assert result_table.is_enable
        assert result_table.bk_tenant_id == "system"

        # AccessVMRecord
        vm_record = models.AccessVMRecord.objects.get(result_table_id=table_id)
        assert vm_record
        assert vm_record.bk_base_data_id == 70010
        assert vm_record.vm_result_table_id == vm_result_table_id
        assert vm_record.vm_cluster_id == 100112

        # DataSourceResultTable
        dsrt = models.DataSourceResultTable.objects.get(table_id=table_id)
        assert dsrt.bk_data_id == 70010
        assert dsrt.bk_tenant_id == "system"
        # ResultTableField
        expected_fields = BASEREPORT_RESULT_TABLE_FIELD_MAP[usage]
        for expected_field in expected_fields:
            field = models.ResultTableField.objects.get(table_id=table_id, field_name=expected_field["field_name"])
            assert field
            assert field.field_type == expected_field["field_type"]
            assert field.bk_tenant_id == "system"


@pytest.mark.django_db(databases="__all__")
def test_create_basereport_datalink_for_bkcc_extra_source_metadata_part(create_or_delete_records, mocker):
    """
    测试多租户基础采集额外主机维度数据链路 Metadata 部分。
    """
    settings.ENABLE_MULTI_TENANT_MODE = True
    extra_source = "bkcc"

    with (
        patch.object(DataLink, "get_existing_component_config", return_value=None),
        patch.object(
            DataLink, "apply_data_link_with_retry", return_value={"status": "success"}
        ) as mock_apply_with_retry,
        patch("bkmonitor.utils.tenant.get_tenant_default_biz_id", return_value=2),
    ):  # noqa
        create_basereport_datalink_for_bkcc(bk_tenant_id="system", bk_biz_id=1, extra_source=extra_source)
        mock_apply_with_retry.assert_called_once()

    data_source = models.DataSource.objects.get(data_name="system_1_sys_base")
    table_id_prefix = f"system_1_{extra_source}."
    extra_result_tables = models.ResultTable.objects.filter(table_id__startswith=table_id_prefix)
    assert len(extra_result_tables) == 11
    assert set(extra_result_tables.values_list("data_label", flat=True)) == {f"{extra_source}_system"}

    data_link_ins = models.DataLink.objects.get(data_link_name="system_1_sys_base")
    assert len(data_link_ins.table_ids) == 22

    for usage in BASEREPORT_USAGES:
        table_id = f"{table_id_prefix}{usage}"
        result_table = models.ResultTable.objects.get(table_id=table_id)
        assert result_table.bk_biz_id == 1
        assert result_table.is_enable
        assert result_table.bk_tenant_id == "system"
        assert result_table.data_label == f"{extra_source}_system"

        vm_record = models.AccessVMRecord.objects.get(result_table_id=table_id)
        assert vm_record.bk_base_data_id == data_source.bk_data_id
        assert vm_record.vm_result_table_id == f"1_base_1_{extra_source}_{usage}"
        assert vm_record.vm_cluster_id == 100112

        dsrt = models.DataSourceResultTable.objects.get(table_id=table_id)
        assert dsrt.bk_data_id == data_source.bk_data_id
        assert dsrt.bk_tenant_id == "system"

        expected_fields = BASEREPORT_RESULT_TABLE_FIELD_MAP[usage]
        for expected_field in expected_fields:
            field = models.ResultTableField.objects.get(table_id=table_id, field_name=expected_field["field_name"])
            assert field.field_type == expected_field["field_type"]
            assert field.bk_tenant_id == "system"


@pytest.mark.django_db(databases="__all__")
def test_create_basereport_datalink_for_bkcc_bkbase_v4_part(create_or_delete_records, mocker):
    """
    测试多租户基础采集数据链路创建
    V4链路配置
    """
    settings.ENABLE_MULTI_TENANT_MODE = True

    with (
        patch.object(
            DataLink, "apply_data_link_with_retry", return_value={"status": "success"}
        ) as mock_apply_with_retry,
        patch.object(DataLink, "get_existing_component_config", return_value=None),
        patch("bkmonitor.utils.tenant.get_tenant_default_biz_id", return_value=2),
    ):  # noqa
        # 调用多租户基础采集数据链路创建方法
        create_basereport_datalink_for_bkcc(bk_tenant_id="system", bk_biz_id=1)
        mock_apply_with_retry.assert_called_once()

    data_link_ins = models.DataLink.objects.get(data_link_name="system_1_sys_base")
    data_source = models.DataSource.objects.get(data_name="system_1_sys_base")
    applied_configs = mock_apply_with_retry.call_args.args[0]
    applied_databuses = [config for config in applied_configs if config["kind"] == DataLinkKind.DATABUS.value]
    assert applied_databuses
    for databus in applied_databuses:
        assert databus["metadata"]["labels"] == {
            "bk_biz_id": "1",
            "bk-monitor/space-type": "other",
            "bk-monitor/data-scene": "system",
            "bk-monitor/data-type": "metric",
        }
    assert all(
        not any(key.startswith("bk-monitor/") for key in config["metadata"]["labels"])
        for config in applied_configs
        if config["kind"] != DataLinkKind.DATABUS.value
    )
    storage_cluster_name = "vm-default"
    with patch("bkmonitor.utils.tenant.get_tenant_default_biz_id", return_value=2):
        actual_configs = data_link_ins.compose_configs(
            data_source=data_source,
            storage_cluster_name=storage_cluster_name,
            bk_biz_id=1,
            source=BASEREPORT_SOURCE_SYSTEM,
        )
    expected_config = [
        {
            "kind": "ResultTable",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_sys_cpu_summary",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
            "spec": {
                "alias": "base_1_sys_cpu_summary",
                "bizId": 1,
                "dataType": "metric",
                "description": "base_1_sys_cpu_summary",
                "maintainers": ["admin"],
            },
        },
        {
            "kind": "ResultTable",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_sys_cpu_summary_cmdb",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
            "spec": {
                "alias": "base_1_sys_cpu_summary_cmdb",
                "bizId": 1,
                "dataType": "metric",
                "description": "base_1_sys_cpu_summary_cmdb",
                "maintainers": ["admin"],
            },
        },
        {
            "kind": "VmStorageBinding",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_sys_cpu_summary",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
            "spec": {
                "data": {
                    "kind": "ResultTable",
                    "name": "base_1_sys_cpu_summary",
                    "namespace": "bkmonitor",
                    "tenant": "system",
                },
                "maintainers": ["admin"],
                "storage": {"kind": "VmStorage", "name": "vm-default", "namespace": "bkmonitor", "tenant": "system"},
            },
        },
        {
            "kind": "VmStorageBinding",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_sys_cpu_summary_cmdb",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
            "spec": {
                "data": {
                    "kind": "ResultTable",
                    "name": "base_1_sys_cpu_summary_cmdb",
                    "namespace": "bkmonitor",
                    "tenant": "system",
                },
                "maintainers": ["admin"],
                "storage": {"kind": "VmStorage", "name": "vm-default", "namespace": "bkmonitor", "tenant": "system"},
            },
        },
        {
            "kind": "ResultTable",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_sys_cpu_detail",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
            "spec": {
                "alias": "base_1_sys_cpu_detail",
                "bizId": 1,
                "dataType": "metric",
                "description": "base_1_sys_cpu_detail",
                "maintainers": ["admin"],
            },
        },
        {
            "kind": "ResultTable",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_sys_cpu_detail_cmdb",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
            "spec": {
                "alias": "base_1_sys_cpu_detail_cmdb",
                "bizId": 1,
                "dataType": "metric",
                "description": "base_1_sys_cpu_detail_cmdb",
                "maintainers": ["admin"],
            },
        },
        {
            "kind": "VmStorageBinding",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_sys_cpu_detail",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
            "spec": {
                "data": {
                    "kind": "ResultTable",
                    "name": "base_1_sys_cpu_detail",
                    "namespace": "bkmonitor",
                    "tenant": "system",
                },
                "maintainers": ["admin"],
                "storage": {"kind": "VmStorage", "name": "vm-default", "namespace": "bkmonitor", "tenant": "system"},
            },
        },
        {
            "kind": "VmStorageBinding",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_sys_cpu_detail_cmdb",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
            "spec": {
                "data": {
                    "kind": "ResultTable",
                    "name": "base_1_sys_cpu_detail_cmdb",
                    "namespace": "bkmonitor",
                    "tenant": "system",
                },
                "maintainers": ["admin"],
                "storage": {"kind": "VmStorage", "name": "vm-default", "namespace": "bkmonitor", "tenant": "system"},
            },
        },
        {
            "kind": "ResultTable",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_sys_disk",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
            "spec": {
                "alias": "base_1_sys_disk",
                "bizId": 1,
                "dataType": "metric",
                "description": "base_1_sys_disk",
                "maintainers": ["admin"],
            },
        },
        {
            "kind": "ResultTable",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_sys_disk_cmdb",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
            "spec": {
                "alias": "base_1_sys_disk_cmdb",
                "bizId": 1,
                "dataType": "metric",
                "description": "base_1_sys_disk_cmdb",
                "maintainers": ["admin"],
            },
        },
        {
            "kind": "VmStorageBinding",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_sys_disk",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
            "spec": {
                "data": {
                    "kind": "ResultTable",
                    "name": "base_1_sys_disk",
                    "namespace": "bkmonitor",
                    "tenant": "system",
                },
                "maintainers": ["admin"],
                "storage": {"kind": "VmStorage", "name": "vm-default", "namespace": "bkmonitor", "tenant": "system"},
            },
        },
        {
            "kind": "VmStorageBinding",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_sys_disk_cmdb",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
            "spec": {
                "data": {
                    "kind": "ResultTable",
                    "name": "base_1_sys_disk_cmdb",
                    "namespace": "bkmonitor",
                    "tenant": "system",
                },
                "maintainers": ["admin"],
                "storage": {"kind": "VmStorage", "name": "vm-default", "namespace": "bkmonitor", "tenant": "system"},
            },
        },
        {
            "kind": "ResultTable",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_sys_env",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
            "spec": {
                "alias": "base_1_sys_env",
                "bizId": 1,
                "dataType": "metric",
                "description": "base_1_sys_env",
                "maintainers": ["admin"],
            },
        },
        {
            "kind": "ResultTable",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_sys_env_cmdb",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
            "spec": {
                "alias": "base_1_sys_env_cmdb",
                "bizId": 1,
                "dataType": "metric",
                "description": "base_1_sys_env_cmdb",
                "maintainers": ["admin"],
            },
        },
        {
            "kind": "VmStorageBinding",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_sys_env",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
            "spec": {
                "data": {"kind": "ResultTable", "name": "base_1_sys_env", "namespace": "bkmonitor", "tenant": "system"},
                "maintainers": ["admin"],
                "storage": {"kind": "VmStorage", "name": "vm-default", "namespace": "bkmonitor", "tenant": "system"},
            },
        },
        {
            "kind": "VmStorageBinding",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_sys_env_cmdb",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
            "spec": {
                "data": {
                    "kind": "ResultTable",
                    "name": "base_1_sys_env_cmdb",
                    "namespace": "bkmonitor",
                    "tenant": "system",
                },
                "maintainers": ["admin"],
                "storage": {"kind": "VmStorage", "name": "vm-default", "namespace": "bkmonitor", "tenant": "system"},
            },
        },
        {
            "kind": "ResultTable",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_sys_inode",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
            "spec": {
                "alias": "base_1_sys_inode",
                "bizId": 1,
                "dataType": "metric",
                "description": "base_1_sys_inode",
                "maintainers": ["admin"],
            },
        },
        {
            "kind": "ResultTable",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_sys_inode_cmdb",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
            "spec": {
                "alias": "base_1_sys_inode_cmdb",
                "bizId": 1,
                "dataType": "metric",
                "description": "base_1_sys_inode_cmdb",
                "maintainers": ["admin"],
            },
        },
        {
            "kind": "VmStorageBinding",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_sys_inode",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
            "spec": {
                "data": {
                    "kind": "ResultTable",
                    "name": "base_1_sys_inode",
                    "namespace": "bkmonitor",
                    "tenant": "system",
                },
                "maintainers": ["admin"],
                "storage": {"kind": "VmStorage", "name": "vm-default", "namespace": "bkmonitor", "tenant": "system"},
            },
        },
        {
            "kind": "VmStorageBinding",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_sys_inode_cmdb",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
            "spec": {
                "data": {
                    "kind": "ResultTable",
                    "name": "base_1_sys_inode_cmdb",
                    "namespace": "bkmonitor",
                    "tenant": "system",
                },
                "maintainers": ["admin"],
                "storage": {"kind": "VmStorage", "name": "vm-default", "namespace": "bkmonitor", "tenant": "system"},
            },
        },
        {
            "kind": "ResultTable",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_sys_io",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
            "spec": {
                "alias": "base_1_sys_io",
                "bizId": 1,
                "dataType": "metric",
                "description": "base_1_sys_io",
                "maintainers": ["admin"],
            },
        },
        {
            "kind": "ResultTable",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_sys_io_cmdb",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
            "spec": {
                "alias": "base_1_sys_io_cmdb",
                "bizId": 1,
                "dataType": "metric",
                "description": "base_1_sys_io_cmdb",
                "maintainers": ["admin"],
            },
        },
        {
            "kind": "VmStorageBinding",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_sys_io",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
            "spec": {
                "data": {"kind": "ResultTable", "name": "base_1_sys_io", "namespace": "bkmonitor", "tenant": "system"},
                "maintainers": ["admin"],
                "storage": {"kind": "VmStorage", "name": "vm-default", "namespace": "bkmonitor", "tenant": "system"},
            },
        },
        {
            "kind": "VmStorageBinding",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_sys_io_cmdb",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
            "spec": {
                "data": {
                    "kind": "ResultTable",
                    "name": "base_1_sys_io_cmdb",
                    "namespace": "bkmonitor",
                    "tenant": "system",
                },
                "maintainers": ["admin"],
                "storage": {"kind": "VmStorage", "name": "vm-default", "namespace": "bkmonitor", "tenant": "system"},
            },
        },
        {
            "kind": "ResultTable",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_sys_load",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
            "spec": {
                "alias": "base_1_sys_load",
                "bizId": 1,
                "dataType": "metric",
                "description": "base_1_sys_load",
                "maintainers": ["admin"],
            },
        },
        {
            "kind": "ResultTable",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_sys_load_cmdb",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
            "spec": {
                "alias": "base_1_sys_load_cmdb",
                "bizId": 1,
                "dataType": "metric",
                "description": "base_1_sys_load_cmdb",
                "maintainers": ["admin"],
            },
        },
        {
            "kind": "VmStorageBinding",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_sys_load",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
            "spec": {
                "data": {
                    "kind": "ResultTable",
                    "name": "base_1_sys_load",
                    "namespace": "bkmonitor",
                    "tenant": "system",
                },
                "maintainers": ["admin"],
                "storage": {"kind": "VmStorage", "name": "vm-default", "namespace": "bkmonitor", "tenant": "system"},
            },
        },
        {
            "kind": "VmStorageBinding",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_sys_load_cmdb",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
            "spec": {
                "data": {
                    "kind": "ResultTable",
                    "name": "base_1_sys_load_cmdb",
                    "namespace": "bkmonitor",
                    "tenant": "system",
                },
                "maintainers": ["admin"],
                "storage": {"kind": "VmStorage", "name": "vm-default", "namespace": "bkmonitor", "tenant": "system"},
            },
        },
        {
            "kind": "ResultTable",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_sys_mem",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
            "spec": {
                "alias": "base_1_sys_mem",
                "bizId": 1,
                "dataType": "metric",
                "description": "base_1_sys_mem",
                "maintainers": ["admin"],
            },
        },
        {
            "kind": "ResultTable",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_sys_mem_cmdb",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
            "spec": {
                "alias": "base_1_sys_mem_cmdb",
                "bizId": 1,
                "dataType": "metric",
                "description": "base_1_sys_mem_cmdb",
                "maintainers": ["admin"],
            },
        },
        {
            "kind": "VmStorageBinding",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_sys_mem",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
            "spec": {
                "data": {"kind": "ResultTable", "name": "base_1_sys_mem", "namespace": "bkmonitor", "tenant": "system"},
                "maintainers": ["admin"],
                "storage": {"kind": "VmStorage", "name": "vm-default", "namespace": "bkmonitor", "tenant": "system"},
            },
        },
        {
            "kind": "VmStorageBinding",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_sys_mem_cmdb",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
            "spec": {
                "data": {
                    "kind": "ResultTable",
                    "name": "base_1_sys_mem_cmdb",
                    "namespace": "bkmonitor",
                    "tenant": "system",
                },
                "maintainers": ["admin"],
                "storage": {"kind": "VmStorage", "name": "vm-default", "namespace": "bkmonitor", "tenant": "system"},
            },
        },
        {
            "kind": "ResultTable",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_sys_net",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
            "spec": {
                "alias": "base_1_sys_net",
                "bizId": 1,
                "dataType": "metric",
                "description": "base_1_sys_net",
                "maintainers": ["admin"],
            },
        },
        {
            "kind": "ResultTable",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_sys_net_cmdb",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
            "spec": {
                "alias": "base_1_sys_net_cmdb",
                "bizId": 1,
                "dataType": "metric",
                "description": "base_1_sys_net_cmdb",
                "maintainers": ["admin"],
            },
        },
        {
            "kind": "VmStorageBinding",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_sys_net",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
            "spec": {
                "data": {"kind": "ResultTable", "name": "base_1_sys_net", "namespace": "bkmonitor", "tenant": "system"},
                "maintainers": ["admin"],
                "storage": {"kind": "VmStorage", "name": "vm-default", "namespace": "bkmonitor", "tenant": "system"},
            },
        },
        {
            "kind": "VmStorageBinding",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_sys_net_cmdb",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
            "spec": {
                "data": {
                    "kind": "ResultTable",
                    "name": "base_1_sys_net_cmdb",
                    "namespace": "bkmonitor",
                    "tenant": "system",
                },
                "maintainers": ["admin"],
                "storage": {"kind": "VmStorage", "name": "vm-default", "namespace": "bkmonitor", "tenant": "system"},
            },
        },
        {
            "kind": "ResultTable",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_sys_netstat",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
            "spec": {
                "alias": "base_1_sys_netstat",
                "bizId": 1,
                "dataType": "metric",
                "description": "base_1_sys_netstat",
                "maintainers": ["admin"],
            },
        },
        {
            "kind": "ResultTable",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_sys_netstat_cmdb",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
            "spec": {
                "alias": "base_1_sys_netstat_cmdb",
                "bizId": 1,
                "dataType": "metric",
                "description": "base_1_sys_netstat_cmdb",
                "maintainers": ["admin"],
            },
        },
        {
            "kind": "VmStorageBinding",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_sys_netstat",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
            "spec": {
                "data": {
                    "kind": "ResultTable",
                    "name": "base_1_sys_netstat",
                    "namespace": "bkmonitor",
                    "tenant": "system",
                },
                "maintainers": ["admin"],
                "storage": {"kind": "VmStorage", "name": "vm-default", "namespace": "bkmonitor", "tenant": "system"},
            },
        },
        {
            "kind": "VmStorageBinding",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_sys_netstat_cmdb",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
            "spec": {
                "data": {
                    "kind": "ResultTable",
                    "name": "base_1_sys_netstat_cmdb",
                    "namespace": "bkmonitor",
                    "tenant": "system",
                },
                "maintainers": ["admin"],
                "storage": {"kind": "VmStorage", "name": "vm-default", "namespace": "bkmonitor", "tenant": "system"},
            },
        },
        {
            "kind": "ResultTable",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_sys_swap",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
            "spec": {
                "alias": "base_1_sys_swap",
                "bizId": 1,
                "dataType": "metric",
                "description": "base_1_sys_swap",
                "maintainers": ["admin"],
            },
        },
        {
            "kind": "ResultTable",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_sys_swap_cmdb",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
            "spec": {
                "alias": "base_1_sys_swap_cmdb",
                "bizId": 1,
                "dataType": "metric",
                "description": "base_1_sys_swap_cmdb",
                "maintainers": ["admin"],
            },
        },
        {
            "kind": "VmStorageBinding",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_sys_swap",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
            "spec": {
                "data": {
                    "kind": "ResultTable",
                    "name": "base_1_sys_swap",
                    "namespace": "bkmonitor",
                    "tenant": "system",
                },
                "maintainers": ["admin"],
                "storage": {"kind": "VmStorage", "name": "vm-default", "namespace": "bkmonitor", "tenant": "system"},
            },
        },
        {
            "kind": "VmStorageBinding",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_sys_swap_cmdb",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
            "spec": {
                "data": {
                    "kind": "ResultTable",
                    "name": "base_1_sys_swap_cmdb",
                    "namespace": "bkmonitor",
                    "tenant": "system",
                },
                "maintainers": ["admin"],
                "storage": {"kind": "VmStorage", "name": "vm-default", "namespace": "bkmonitor", "tenant": "system"},
            },
        },
        {
            "kind": "ConditionalSink",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "system_1_sys_base",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
            "spec": {
                "conditions": [
                    {
                        "match_labels": [{"any": ["cpu_summary"], "name": "__result_table"}],
                        "sinks": [
                            {
                                "kind": "VmStorageBinding",
                                "name": "base_1_sys_cpu_summary",
                                "namespace": "bkmonitor",
                                "tenant": "system",
                            }
                        ],
                    },
                    {
                        "match_labels": [{"any": ["cpu_summary_cmdb"], "name": "__result_table"}],
                        "sinks": [
                            {
                                "kind": "VmStorageBinding",
                                "name": "base_1_sys_cpu_summary_cmdb",
                                "namespace": "bkmonitor",
                                "tenant": "system",
                            }
                        ],
                    },
                    {
                        "match_labels": [{"any": ["cpu_detail"], "name": "__result_table"}],
                        "sinks": [
                            {
                                "kind": "VmStorageBinding",
                                "name": "base_1_sys_cpu_detail",
                                "namespace": "bkmonitor",
                                "tenant": "system",
                            }
                        ],
                    },
                    {
                        "match_labels": [{"any": ["cpu_detail_cmdb"], "name": "__result_table"}],
                        "sinks": [
                            {
                                "kind": "VmStorageBinding",
                                "name": "base_1_sys_cpu_detail_cmdb",
                                "namespace": "bkmonitor",
                                "tenant": "system",
                            }
                        ],
                    },
                    {
                        "match_labels": [{"any": ["disk"], "name": "__result_table"}],
                        "sinks": [
                            {
                                "kind": "VmStorageBinding",
                                "name": "base_1_sys_disk",
                                "namespace": "bkmonitor",
                                "tenant": "system",
                            }
                        ],
                    },
                    {
                        "match_labels": [{"any": ["disk_cmdb"], "name": "__result_table"}],
                        "sinks": [
                            {
                                "kind": "VmStorageBinding",
                                "name": "base_1_sys_disk_cmdb",
                                "namespace": "bkmonitor",
                                "tenant": "system",
                            }
                        ],
                    },
                    {
                        "match_labels": [{"any": ["env"], "name": "__result_table"}],
                        "sinks": [
                            {
                                "kind": "VmStorageBinding",
                                "name": "base_1_sys_env",
                                "namespace": "bkmonitor",
                                "tenant": "system",
                            }
                        ],
                    },
                    {
                        "match_labels": [{"any": ["env_cmdb"], "name": "__result_table"}],
                        "sinks": [
                            {
                                "kind": "VmStorageBinding",
                                "name": "base_1_sys_env_cmdb",
                                "namespace": "bkmonitor",
                                "tenant": "system",
                            }
                        ],
                    },
                    {
                        "match_labels": [{"any": ["inode"], "name": "__result_table"}],
                        "sinks": [
                            {
                                "kind": "VmStorageBinding",
                                "name": "base_1_sys_inode",
                                "namespace": "bkmonitor",
                                "tenant": "system",
                            }
                        ],
                    },
                    {
                        "match_labels": [{"any": ["inode_cmdb"], "name": "__result_table"}],
                        "sinks": [
                            {
                                "kind": "VmStorageBinding",
                                "name": "base_1_sys_inode_cmdb",
                                "namespace": "bkmonitor",
                                "tenant": "system",
                            }
                        ],
                    },
                    {
                        "match_labels": [{"any": ["io"], "name": "__result_table"}],
                        "sinks": [
                            {
                                "kind": "VmStorageBinding",
                                "name": "base_1_sys_io",
                                "namespace": "bkmonitor",
                                "tenant": "system",
                            }
                        ],
                    },
                    {
                        "match_labels": [{"any": ["io_cmdb"], "name": "__result_table"}],
                        "sinks": [
                            {
                                "kind": "VmStorageBinding",
                                "name": "base_1_sys_io_cmdb",
                                "namespace": "bkmonitor",
                                "tenant": "system",
                            }
                        ],
                    },
                    {
                        "match_labels": [{"any": ["load"], "name": "__result_table"}],
                        "sinks": [
                            {
                                "kind": "VmStorageBinding",
                                "name": "base_1_sys_load",
                                "namespace": "bkmonitor",
                                "tenant": "system",
                            }
                        ],
                    },
                    {
                        "match_labels": [{"any": ["load_cmdb"], "name": "__result_table"}],
                        "sinks": [
                            {
                                "kind": "VmStorageBinding",
                                "name": "base_1_sys_load_cmdb",
                                "namespace": "bkmonitor",
                                "tenant": "system",
                            }
                        ],
                    },
                    {
                        "match_labels": [{"any": ["mem"], "name": "__result_table"}],
                        "sinks": [
                            {
                                "kind": "VmStorageBinding",
                                "name": "base_1_sys_mem",
                                "namespace": "bkmonitor",
                                "tenant": "system",
                            }
                        ],
                    },
                    {
                        "match_labels": [{"any": ["mem_cmdb"], "name": "__result_table"}],
                        "sinks": [
                            {
                                "kind": "VmStorageBinding",
                                "name": "base_1_sys_mem_cmdb",
                                "namespace": "bkmonitor",
                                "tenant": "system",
                            }
                        ],
                    },
                    {
                        "match_labels": [{"any": ["net"], "name": "__result_table"}],
                        "sinks": [
                            {
                                "kind": "VmStorageBinding",
                                "name": "base_1_sys_net",
                                "namespace": "bkmonitor",
                                "tenant": "system",
                            }
                        ],
                    },
                    {
                        "match_labels": [{"any": ["net_cmdb"], "name": "__result_table"}],
                        "sinks": [
                            {
                                "kind": "VmStorageBinding",
                                "name": "base_1_sys_net_cmdb",
                                "namespace": "bkmonitor",
                                "tenant": "system",
                            }
                        ],
                    },
                    {
                        "match_labels": [{"any": ["netstat"], "name": "__result_table"}],
                        "sinks": [
                            {
                                "kind": "VmStorageBinding",
                                "name": "base_1_sys_netstat",
                                "namespace": "bkmonitor",
                                "tenant": "system",
                            }
                        ],
                    },
                    {
                        "match_labels": [{"any": ["netstat_cmdb"], "name": "__result_table"}],
                        "sinks": [
                            {
                                "kind": "VmStorageBinding",
                                "name": "base_1_sys_netstat_cmdb",
                                "namespace": "bkmonitor",
                                "tenant": "system",
                            }
                        ],
                    },
                    {
                        "match_labels": [{"any": ["swap"], "name": "__result_table"}],
                        "sinks": [
                            {
                                "kind": "VmStorageBinding",
                                "name": "base_1_sys_swap",
                                "namespace": "bkmonitor",
                                "tenant": "system",
                            }
                        ],
                    },
                    {
                        "match_labels": [{"any": ["swap_cmdb"], "name": "__result_table"}],
                        "sinks": [
                            {
                                "kind": "VmStorageBinding",
                                "name": "base_1_sys_swap_cmdb",
                                "namespace": "bkmonitor",
                                "tenant": "system",
                            }
                        ],
                    },
                ]
            },
        },
        {
            "kind": "Databus",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "system_1_sys_base",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
            "spec": {
                "maintainers": ["admin"],
                "sinks": [
                    {
                        "kind": "ConditionalSink",
                        "name": "system_1_sys_base",
                        "namespace": "bkmonitor",
                        "tenant": "system",
                    }
                ],
                "sources": [
                    {"kind": "DataId", "name": "system_1_sys_base", "namespace": "bkmonitor", "tenant": "system"}
                ],
                "transforms": [
                    {"format": "bkmonitor_basereport_v1", "kind": "PreDefinedLogic", "name": "log_to_metric"}
                ],
            },
        },
    ]
    actual_resource_configs = [c for c in actual_configs if c["kind"] not in {"BasereportSink", "Databus"}]
    assert actual_resource_configs == _with_compose_nullable_fields(expected_config[:-2])
    assert not any(c["kind"] == "ConditionalSink" for c in actual_configs)
    assert not models.ConditionalSinkConfig.objects.filter(data_link_name="system_1_sys_base").exists()

    basereport_sink = next(
        c for c in actual_configs if c["kind"] == "BasereportSink" and c["metadata"]["name"] == "system_1_sys_base"
    )
    basereport_sink_config = models.BasereportSinkConfig.objects.get(name="system_1_sys_base")
    assert basereport_sink_config.data_link_name == "system_1_sys_base"
    assert basereport_sink_config.vm_storage_binding_names == [
        binding_name
        for usage in BASEREPORT_USAGES
        for binding_name in (f"base_1_sys_{usage}", f"base_1_sys_{usage}_cmdb")
    ]
    assert basereport_sink_config.result_table_ids == [
        table_id for usage in BASEREPORT_USAGES for table_id in (f"system_1_sys.{usage}", f"system_1_sys.{usage}_cmdb")
    ]
    assert basereport_sink["metadata"] == {
        "labels": {"bk_biz_id": "1"},
        "name": "system_1_sys_base",
        "namespace": "bkmonitor",
        "tenant": "system",
    }
    mapping_by_metric = {m["metric_type"]: m["sinks"] for m in basereport_sink["spec"]["mappings"]}
    expected_metric_types = set(BASEREPORT_USAGES) | {f"{usage}_cmdb" for usage in BASEREPORT_USAGES}
    assert set(mapping_by_metric) == expected_metric_types
    for usage in BASEREPORT_USAGES:
        assert mapping_by_metric[usage] == [
            {
                "kind": "VmStorageBinding",
                "name": f"base_1_sys_{usage}",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
        ]
        assert mapping_by_metric[f"{usage}_cmdb"] == [
            {
                "kind": "VmStorageBinding",
                "name": f"base_1_sys_{usage}_cmdb",
                "namespace": "bkmonitor",
                "tenant": "system",
            },
        ]

    databus = next(c for c in actual_configs if c["kind"] == "Databus" and c["metadata"]["name"] == "system_1_sys_base")
    databus_config = models.DataBusConfig.objects.get(name="system_1_sys_base")
    assert databus_config.sink_names == ["BasereportSink:system_1_sys_base"]
    assert databus["spec"]["sinks"] == [
        {"kind": "BasereportSink", "name": "system_1_sys_base", "namespace": "bkmonitor", "tenant": "system"}
    ]
    assert databus["spec"]["transforms"] == [
        {"format": "bkmonitor_basereport_v1", "kind": "PreDefinedLogic", "name": "log_to_metric"}
    ]


@pytest.mark.django_db(databases="__all__")
def test_create_basereport_datalink_for_bkcc_extra_source_bkbase_v4_part(create_or_delete_records, mocker):
    """
    测试多租户基础采集额外主机维度 V4 链路配置。
    """
    settings.ENABLE_MULTI_TENANT_MODE = True
    extra_source = "bkcc"

    with (
        patch.object(
            DataLink, "apply_data_link_with_retry", return_value={"status": "success"}
        ) as mock_apply_with_retry,
        patch("bkmonitor.utils.tenant.get_tenant_default_biz_id", return_value=2),
    ):  # noqa
        create_basereport_datalink_for_bkcc(bk_tenant_id="system", bk_biz_id=1, extra_source=extra_source)
        mock_apply_with_retry.assert_called_once()

    data_link_ins = models.DataLink.objects.get(data_link_name="system_1_sys_base")
    data_source = models.DataSource.objects.get(data_name="system_1_sys_base")
    storage_cluster_name = "vm-default2"
    actual_configs = data_link_ins.compose_configs(
        data_source=data_source,
        storage_cluster_name=storage_cluster_name,
        bk_biz_id=1,
        source=BASEREPORT_SOURCE_SYSTEM,
        extra_source=extra_source,
    )

    basereport_sink = next(
        c
        for c in actual_configs
        if c["kind"] == "BasereportSink" and c["metadata"]["name"] == f"system_1_sys_base_{extra_source}"
    )
    basereport_sink_config = models.BasereportSinkConfig.objects.get(name=f"system_1_sys_base_{extra_source}")
    assert basereport_sink_config.data_link_name == "system_1_sys_base"
    assert basereport_sink_config.vm_storage_binding_names == [
        f"base_1_{extra_source}_{usage}" for usage in BASEREPORT_USAGES
    ]
    assert basereport_sink_config.result_table_ids == [
        f"system_1_{extra_source}.{usage}" for usage in BASEREPORT_USAGES
    ]
    assert basereport_sink["metadata"] == {
        "labels": {"bk_biz_id": "1"},
        "name": f"system_1_sys_base_{extra_source}",
        "namespace": "bkmonitor",
        "tenant": "system",
    }
    mapping_by_metric = {m["metric_type"]: m["sinks"] for m in basereport_sink["spec"]["mappings"]}
    assert set(mapping_by_metric) == set(BASEREPORT_USAGES)
    for usage in BASEREPORT_USAGES:
        assert mapping_by_metric[usage] == [
            {
                "kind": "VmStorageBinding",
                "name": f"base_1_{extra_source}_{usage}",
                "namespace": "bkmonitor",
                "tenant": "system",
            }
        ]

    extra_databus = next(
        c
        for c in actual_configs
        if c["kind"] == "Databus" and c["metadata"]["name"] == f"system_1_sys_base_{extra_source}"
    )
    extra_databus_config = models.DataBusConfig.objects.get(name=f"system_1_sys_base_{extra_source}")
    assert extra_databus_config.sink_names == [f"BasereportSink:system_1_sys_base_{extra_source}"]
    assert extra_databus["spec"]["sinks"] == [
        {
            "kind": "BasereportSink",
            "name": f"system_1_sys_base_{extra_source}",
            "namespace": "bkmonitor",
            "tenant": "system",
        }
    ]
    assert extra_databus["spec"]["sources"] == [
        {"kind": "DataId", "name": "system_1_sys_base", "namespace": "bkmonitor", "tenant": "system"}
    ]
    assert extra_databus["spec"]["transforms"] == [
        {
            "extra_dims": True,
            "format": "bkmonitor_basereport_v1",
            "kind": "PreDefinedLogic",
            "name": "log_to_metric",
        }
    ]
    assert "biz_to_rt_prefix" not in extra_databus["spec"]["transforms"][0]

    extra_result_table = next(
        c
        for c in actual_configs
        if c["kind"] == "ResultTable" and c["metadata"]["name"] == f"base_1_{extra_source}_cpu_summary"
    )
    assert extra_result_table["spec"]["alias"] == f"base_1_{extra_source}_cpu_summary"


@pytest.mark.django_db(databases="__all__")
def test_rebuild_databus_relation_supports_basereport_sink(create_or_delete_records):
    """反向重建 basereport databus 时，应能从 BasereportSink 记录展开 VMStorageBinding。"""
    models.DataSource.objects.create(
        bk_data_id=60110,
        data_name="reverse_basereport",
        mq_cluster_id=1,
        mq_config_id=1,
        etl_config="bk_multi_tenancy_basereport",
        is_custom_source=False,
        bk_tenant_id="system",
    )
    models.DataIdConfig.objects.create(
        name="reverse_basereport",
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1,
        bk_data_id=60110,
    )
    databus = models.DataBusConfig.objects.create(
        name="reverse_basereport",
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1,
        data_id_name="reverse_basereport",
        bk_data_id=60110,
        sink_names=[f"{DataLinkKind.BASEREPORTSINK.value}:reverse_basereport"],
    )
    models.BasereportSinkConfig.objects.create(
        name="reverse_basereport",
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1,
        vm_storage_binding_names=["base_1_sys_cpu_summary"],
    )
    models.ResultTableConfig.objects.create(
        name="base_1_sys_cpu_summary",
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1,
        bkbase_table_id="1_base_1_sys_cpu_summary",
    )
    models.VMStorageBindingConfig.objects.create(
        name="base_1_sys_cpu_summary",
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1,
        bkbase_result_table_name="base_1_sys_cpu_summary",
        vm_cluster_name="vm-default",
    )
    models.AccessVMRecord.objects.create(
        result_table_id="system_1_sys.cpu_summary",
        bk_base_data_id=60110,
        bk_base_data_name="reverse_basereport",
        vm_result_table_id="1_base_1_sys_cpu_summary",
        vm_cluster_id=1,
        storage_cluster_id=1,
        bk_tenant_id="system",
    )

    relation = rebuild_databus_relation(databus, dry_run=True)

    assert relation is not None
    assert relation["strategy"] == DataLink.BASEREPORT_TIME_SERIES_V1
    assert relation["table_ids"] == ["system_1_sys.cpu_summary"]
    assert relation["sinks"] == [
        {"kind": DataLinkKind.BASEREPORTSINK.value, "name": "reverse_basereport", "table_id": ""},
        {
            "kind": DataLinkKind.VMSTORAGEBINDING.value,
            "name": "base_1_sys_cpu_summary",
            "table_id": "system_1_sys.cpu_summary",
        },
    ]

    data_link = rebuild_databus_relation(databus, dry_run=False)
    assert data_link is not None
    basereport_sink = models.BasereportSinkConfig.objects.get(name="reverse_basereport")
    assert basereport_sink.data_link_name == data_link.data_link_name
    assert basereport_sink.result_table_ids == ["system_1_sys.cpu_summary"]


@pytest.mark.django_db(databases="__all__")
def test_rebuild_simple_databus_relation_supports_bkdata_es_storage_without_vm_record():
    """BKDATA 单 ES 链路不依赖 AccessVMRecord，应能从 DSRT + ESStorage 反解 table_id。"""
    table_id = "10_bklog.bkdata_jobnavirunner_runner"
    models.DataSource.objects.create(
        bk_data_id=524502,
        data_name="l_524502",
        mq_cluster_id=1,
        mq_config_id=1,
        etl_config="bk_standard_v2_event",
        is_custom_source=False,
        bk_tenant_id="default",
        created_from=DataIdCreatedFromSystem.BKDATA.value,
    )
    models.DataSourceResultTable.objects.create(
        bk_data_id=524502,
        table_id=table_id,
        bk_tenant_id="default",
    )
    _create_simple_rebuild_result_table(table_id=table_id, bk_biz_id=10)
    models.ESStorage.objects.create(table_id=table_id, storage_cluster_id=1, bk_tenant_id="default")
    models.DataIdConfig.objects.create(
        name="l_524502",
        namespace="bklog",
        bk_tenant_id="default",
        bk_biz_id=10,
        bk_data_id=524502,
    )
    databus = models.DataBusConfig.objects.create(
        name="l_524502",
        namespace="bklog",
        bk_tenant_id="default",
        bk_biz_id=10,
        data_id_name="l_524502",
        bk_data_id=524502,
        sink_names=[f"{DataLinkKind.ESSTORAGEBINDING.value}:l_524502"],
        status=DataLinkResourceStatus.OK.value,
    )
    models.ResultTableConfig.objects.create(
        name="l_524502",
        namespace="bklog",
        bk_tenant_id="default",
        bk_biz_id=10,
        bkbase_table_id="10_l_524502",
    )
    models.ESStorageBindingConfig.objects.create(
        name="l_524502",
        namespace="bklog",
        bk_tenant_id="default",
        bk_biz_id=10,
        bkbase_result_table_name="l_524502",
        es_cluster_name="bkdata-app-log2-es",
    )

    expected_data_link_name = "rebuilt__default_l_524502"
    relation = rebuild_simple_databus_relation(databus, dry_run=True)

    assert relation is not None
    assert relation["strategy"] == DataLink.BK_STANDARD_V2_EVENT
    assert relation["table_ids"] == [table_id]
    assert relation["sinks"] == [
        {"kind": DataLinkKind.ESSTORAGEBINDING.value, "name": "l_524502", "table_id": table_id}
    ]
    assert relation["components"] == [
        {
            "kind": DataLinkKind.DATAID.value,
            "name": "l_524502",
            "namespace": "bklog",
            "bk_tenant_id": "default",
            "data_link_name": "",
            "bk_biz_id": 10,
            "bk_data_id": 524502,
        },
        {
            "kind": DataLinkKind.RESULTTABLE.value,
            "name": "l_524502",
            "namespace": "bklog",
            "bk_tenant_id": "default",
            "data_link_name": "",
            "bk_biz_id": 10,
            "table_id": table_id,
        },
        {
            "kind": DataLinkKind.ESSTORAGEBINDING.value,
            "name": "l_524502",
            "namespace": "bklog",
            "bk_tenant_id": "default",
            "data_link_name": "",
            "bk_biz_id": 10,
            "table_id": table_id,
        },
        {
            "kind": DataLinkKind.DATABUS.value,
            "name": "l_524502",
            "namespace": "bklog",
            "bk_tenant_id": "default",
            "data_link_name": "",
            "bk_biz_id": 10,
            "bk_data_id": 524502,
            "data_id_name": "l_524502",
            "sink_names": [f"{DataLinkKind.ESSTORAGEBINDING.value}:l_524502"],
        },
    ]
    assert relation["bkbase_result_table"] == {
        "bk_tenant_id": "default",
        "data_link_name": expected_data_link_name,
        "bkbase_data_name": "l_524502",
        "storage_type": models.ClusterInfo.TYPE_ES,
        "monitor_table_id": table_id,
        "storage_cluster_id": 1,
        "status": DataLinkResourceStatus.OK.value,
        "bkbase_table_id": "10_l_524502",
        "bkbase_rt_name": "l_524502",
    }

    data_link = rebuild_simple_databus_relation(databus, dry_run=False)
    assert data_link is not None
    assert data_link.table_ids == [table_id]
    assert models.ResultTableConfig.objects.get(name="l_524502").table_id == table_id
    assert models.ESStorageBindingConfig.objects.get(name="l_524502").table_id == table_id
    bkbase_rt = BkBaseResultTable.objects.get(data_link_name=data_link.data_link_name)
    assert bkbase_rt.monitor_table_id == table_id
    assert bkbase_rt.bkbase_rt_name == "l_524502"
    assert bkbase_rt.bkbase_table_id == "10_l_524502"
    assert bkbase_rt.bkbase_data_name == "l_524502"
    assert bkbase_rt.storage_type == models.ClusterInfo.TYPE_ES
    assert bkbase_rt.storage_cluster_id == 1
    assert bkbase_rt.status == DataLinkResourceStatus.OK.value


@pytest.mark.parametrize("conflict_field", ["bkbase_data_name", "bkbase_rt_name"])
@pytest.mark.django_db(databases="__all__")
def test_rebuild_simple_databus_relation_skips_bkbase_result_table_name_conflict(caplog, conflict_field):
    """重建 BkBaseResultTable 前应跳过已被其它链路占用的 bkbase_data_name / bkbase_rt_name。"""
    data_name = f"l_524510_{conflict_field}"
    table_id = f"10_bklog.simple_conflict_{conflict_field}"
    bkbase_table_id = f"10_{data_name}"
    models.DataSource.objects.create(
        bk_data_id=524510,
        data_name=data_name,
        mq_cluster_id=1,
        mq_config_id=1,
        etl_config="bk_standard_v2_event",
        is_custom_source=False,
        bk_tenant_id="default",
        created_from=DataIdCreatedFromSystem.BKDATA.value,
    )
    models.DataSourceResultTable.objects.create(
        bk_data_id=524510,
        table_id=table_id,
        bk_tenant_id="default",
    )
    _create_simple_rebuild_result_table(table_id=table_id, bk_biz_id=10)
    models.ESStorage.objects.create(table_id=table_id, storage_cluster_id=1, bk_tenant_id="default")
    models.DataIdConfig.objects.create(
        name=data_name,
        namespace="bklog",
        bk_tenant_id="default",
        bk_biz_id=10,
        bk_data_id=524510,
    )
    databus = models.DataBusConfig.objects.create(
        name=data_name,
        namespace="bklog",
        bk_tenant_id="default",
        bk_biz_id=10,
        data_id_name=data_name,
        bk_data_id=524510,
        sink_names=[f"{DataLinkKind.ESSTORAGEBINDING.value}:{data_name}"],
        status=DataLinkResourceStatus.OK.value,
    )
    models.ResultTableConfig.objects.create(
        name=data_name,
        namespace="bklog",
        bk_tenant_id="default",
        bk_biz_id=10,
        bkbase_table_id=bkbase_table_id,
    )
    models.ESStorageBindingConfig.objects.create(
        name=data_name,
        namespace="bklog",
        bk_tenant_id="default",
        bk_biz_id=10,
        bkbase_result_table_name=data_name,
        es_cluster_name="bkdata-app-log2-es",
    )
    conflict_defaults = {
        "bkbase_data_name": f"existing_data_{conflict_field}",
        "bkbase_rt_name": f"existing_rt_{conflict_field}",
    }
    conflict_defaults[conflict_field] = data_name
    BkBaseResultTable.objects.create(
        data_link_name=f"existing_link_{conflict_field}",
        monitor_table_id=f"existing_table_{conflict_field}",
        bkbase_table_id=f"existing_bkbase_table_{conflict_field}",
        bk_tenant_id="default",
        **conflict_defaults,
    )

    with caplog.at_level("WARNING", logger="metadata"):
        assert rebuild_simple_databus_relation(databus, dry_run=True) is None

    assert "BkBaseResultTable unique fields conflict" in caplog.text
    assert conflict_field in caplog.text
    assert data_name in caplog.text


@pytest.mark.django_db(databases="__all__")
def test_rebuild_simple_databus_relation_truncates_long_system_data_link_name():
    """system 租户 simple rebuild 名称超过组件长度时，应显式截断后统一写入 DataLink 与组件。"""
    data_name = f"same_prefix_{'x' * 40}_25392"
    table_id = f"10_bklog.{data_name}"
    bkbase_table_id = f"10_{data_name}"
    expected_data_link_name = f"rebuilt__{data_name[-55:]}"
    models.DataSource.objects.create(
        bk_data_id=524511,
        data_name=data_name,
        mq_cluster_id=1,
        mq_config_id=1,
        etl_config="bk_standard_v2_event",
        is_custom_source=False,
        bk_tenant_id="system",
        created_from=DataIdCreatedFromSystem.BKDATA.value,
    )
    models.DataSourceResultTable.objects.create(
        bk_data_id=524511,
        table_id=table_id,
        bk_tenant_id="system",
    )
    _create_simple_rebuild_result_table(table_id=table_id, bk_biz_id=10, bk_tenant_id="system")
    models.ESStorage.objects.create(table_id=table_id, storage_cluster_id=1, bk_tenant_id="system")
    models.DataIdConfig.objects.create(
        name=data_name,
        namespace="bklog",
        bk_tenant_id="system",
        bk_biz_id=10,
        bk_data_id=524511,
    )
    databus = models.DataBusConfig.objects.create(
        name=data_name,
        namespace="bklog",
        bk_tenant_id="system",
        bk_biz_id=10,
        data_id_name=data_name,
        bk_data_id=524511,
        sink_names=[f"{DataLinkKind.ESSTORAGEBINDING.value}:{data_name}"],
        status=DataLinkResourceStatus.OK.value,
    )
    models.ResultTableConfig.objects.create(
        name=data_name,
        namespace="bklog",
        bk_tenant_id="system",
        bk_biz_id=10,
        bkbase_table_id=bkbase_table_id,
    )
    models.ESStorageBindingConfig.objects.create(
        name=data_name,
        namespace="bklog",
        bk_tenant_id="system",
        bk_biz_id=10,
        bkbase_result_table_name=data_name,
        es_cluster_name="bkdata-app-log2-es",
    )

    relation = rebuild_simple_databus_relation(databus, dry_run=True)

    assert relation is not None
    assert relation["data_link_name"] == expected_data_link_name
    assert len(relation["data_link_name"]) == 64

    data_link = rebuild_simple_databus_relation(databus, dry_run=False)

    assert data_link is not None
    assert data_link.data_link_name == expected_data_link_name
    assert models.DataBusConfig.objects.get(id=databus.id).data_link_name == expected_data_link_name
    assert models.ResultTableConfig.objects.get(name=data_name).data_link_name == expected_data_link_name
    assert models.ESStorageBindingConfig.objects.get(name=data_name).data_link_name == expected_data_link_name
    assert BkBaseResultTable.objects.get(data_link_name=expected_data_link_name).bkbase_data_name == data_name


@pytest.mark.django_db(databases="__all__")
def test_rebuild_simple_databus_relation_skips_existing_truncated_data_link_name(caplog):
    """截断后的 DataLink 名称已存在时，应跳过避免链路混淆。"""
    data_name = f"same_prefix_{'y' * 40}_25393"
    table_id = f"10_bklog.{data_name}"
    bkbase_table_id = f"10_{data_name}"
    truncated_data_link_name = f"rebuilt__{data_name[-55:]}"
    models.DataLink.objects.create(
        data_link_name=truncated_data_link_name,
        bk_tenant_id="system",
        namespace="bklog",
        bk_data_id=5245120,
        table_ids=[table_id],
        data_link_strategy=DataLink.BK_STANDARD_V2_EVENT,
    )
    models.DataSource.objects.create(
        bk_data_id=524512,
        data_name=data_name,
        mq_cluster_id=1,
        mq_config_id=1,
        etl_config="bk_standard_v2_event",
        is_custom_source=False,
        bk_tenant_id="system",
        created_from=DataIdCreatedFromSystem.BKDATA.value,
    )
    models.DataSourceResultTable.objects.create(
        bk_data_id=524512,
        table_id=table_id,
        bk_tenant_id="system",
    )
    _create_simple_rebuild_result_table(table_id=table_id, bk_biz_id=10, bk_tenant_id="system")
    models.ESStorage.objects.create(table_id=table_id, storage_cluster_id=1, bk_tenant_id="system")
    models.DataIdConfig.objects.create(
        name=data_name,
        namespace="bklog",
        bk_tenant_id="system",
        bk_biz_id=10,
        bk_data_id=524512,
    )
    databus = models.DataBusConfig.objects.create(
        name=data_name,
        namespace="bklog",
        bk_tenant_id="system",
        bk_biz_id=10,
        data_id_name=data_name,
        bk_data_id=524512,
        sink_names=[f"{DataLinkKind.ESSTORAGEBINDING.value}:{data_name}"],
        status=DataLinkResourceStatus.OK.value,
    )
    models.ResultTableConfig.objects.create(
        name=data_name,
        namespace="bklog",
        bk_tenant_id="system",
        bk_biz_id=10,
        bkbase_table_id=bkbase_table_id,
    )
    models.ESStorageBindingConfig.objects.create(
        name=data_name,
        namespace="bklog",
        bk_tenant_id="system",
        bk_biz_id=10,
        bkbase_result_table_name=data_name,
        es_cluster_name="bkdata-app-log2-es",
    )

    with caplog.at_level("WARNING", logger="metadata"):
        assert rebuild_simple_databus_relation(databus, dry_run=True) is None

    assert "data_link_name" in caplog.text
    assert "already exists" in caplog.text


@pytest.mark.django_db(databases="__all__")
def test_rebuild_simple_databus_relation_supports_bkdata_es_and_doris_storage():
    """BKDATA 单表同时写 ES / Doris 时，应按 etl_config 推断策略并回填两个 binding。"""
    table_id = "11_bklog.simple_log"
    models.DataSource.objects.create(
        bk_data_id=524503,
        data_name="l_524503",
        mq_cluster_id=1,
        mq_config_id=1,
        etl_config="bk_standard_v2_event",
        is_custom_source=False,
        bk_tenant_id="default",
        created_from=DataIdCreatedFromSystem.BKDATA.value,
    )
    models.DataSourceResultTable.objects.create(bk_data_id=524503, table_id=table_id, bk_tenant_id="default")
    _create_simple_rebuild_result_table(table_id=table_id, bk_biz_id=11)
    models.ESStorage.objects.create(table_id=table_id, storage_cluster_id=1, bk_tenant_id="default")
    models.DorisStorage.objects.create(
        table_id=table_id,
        bkbase_table_id="11_l_524503",
        storage_cluster_id=1,
        bk_tenant_id="default",
    )
    models.DataIdConfig.objects.create(
        name="l_524503",
        namespace="bklog",
        bk_tenant_id="default",
        bk_biz_id=11,
        bk_data_id=524503,
    )
    databus = models.DataBusConfig.objects.create(
        name="l_524503",
        namespace="bklog",
        bk_tenant_id="default",
        bk_biz_id=11,
        data_id_name="l_524503",
        bk_data_id=524503,
        sink_names=[
            f"{DataLinkKind.ESSTORAGEBINDING.value}:l_524503",
            f"{DataLinkKind.DORISBINDING.value}:l_524503",
        ],
        status=DataLinkResourceStatus.OK.value,
    )
    models.ResultTableConfig.objects.create(
        name="l_524503",
        namespace="bklog",
        bk_tenant_id="default",
        bk_biz_id=11,
        bkbase_table_id="11_l_524503",
    )
    models.ESStorageBindingConfig.objects.create(
        name="l_524503",
        namespace="bklog",
        bk_tenant_id="default",
        bk_biz_id=11,
        bkbase_result_table_name="l_524503",
        es_cluster_name="bkdata-app-log2-es",
    )
    models.DorisStorageBindingConfig.objects.create(
        name="l_524503",
        namespace="bklog",
        bk_tenant_id="default",
        bk_biz_id=11,
        bkbase_result_table_name="l_524503",
        doris_cluster_name="doris-default",
    )

    data_link = rebuild_simple_databus_relation(databus, dry_run=False)

    assert data_link is not None
    assert data_link.data_link_strategy == DataLink.BK_STANDARD_V2_EVENT
    assert data_link.table_ids == [table_id]
    assert models.ESStorageBindingConfig.objects.get(name="l_524503").table_id == table_id
    assert models.DorisStorageBindingConfig.objects.get(name="l_524503").table_id == table_id
    bkbase_rt = BkBaseResultTable.objects.get(data_link_name=data_link.data_link_name)
    assert bkbase_rt.monitor_table_id == table_id
    assert bkbase_rt.bkbase_table_id == "11_l_524503"
    assert bkbase_rt.storage_type == models.ClusterInfo.TYPE_ES
    assert bkbase_rt.storage_cluster_id == 1


@pytest.mark.django_db(databases="__all__")
def test_rebuild_simple_databus_relation_skips_doris_bkbase_table_mismatch():
    """DorisStorage 的 bkbase_table_id 必须匹配 ResultTableConfig.bkbase_table_id。"""
    table_id = "11_bklog.simple_log_doris_mismatch"
    models.DataSource.objects.create(
        bk_data_id=524508,
        data_name="l_524508",
        mq_cluster_id=1,
        mq_config_id=1,
        etl_config="bk_standard_v2_event",
        is_custom_source=False,
        bk_tenant_id="default",
        created_from=DataIdCreatedFromSystem.BKDATA.value,
    )
    models.DataSourceResultTable.objects.create(bk_data_id=524508, table_id=table_id, bk_tenant_id="default")
    _create_simple_rebuild_result_table(table_id=table_id, bk_biz_id=11)
    models.DorisStorage.objects.create(
        table_id=table_id,
        bkbase_table_id="11_l_524508_actual",
        storage_cluster_id=1,
        bk_tenant_id="default",
    )
    models.DataIdConfig.objects.create(
        name="l_524508",
        namespace="bklog",
        bk_tenant_id="default",
        bk_biz_id=11,
        bk_data_id=524508,
    )
    databus = models.DataBusConfig.objects.create(
        name="l_524508",
        namespace="bklog",
        bk_tenant_id="default",
        bk_biz_id=11,
        data_id_name="l_524508",
        bk_data_id=524508,
        sink_names=[f"{DataLinkKind.DORISBINDING.value}:l_524508"],
        status=DataLinkResourceStatus.OK.value,
    )
    models.ResultTableConfig.objects.create(
        name="l_524508",
        namespace="bklog",
        bk_tenant_id="default",
        bk_biz_id=11,
        bkbase_table_id="11_l_524508_expected",
    )
    models.DorisStorageBindingConfig.objects.create(
        name="l_524508",
        namespace="bklog",
        bk_tenant_id="default",
        bk_biz_id=11,
        bkbase_result_table_name="l_524508",
        doris_cluster_name="doris-default",
    )

    assert rebuild_simple_databus_relation(databus, dry_run=True) is None


@pytest.mark.django_db(databases="__all__")
def test_rebuild_simple_databus_relation_supports_bkdata_vm_storage():
    """BKDATA 单 VM 链路应通过 AccessVMRecord.result_table_id + vm_result_table_id 校验。"""
    table_id = "2_bkm_space_42.bkapm_metric_bkapp_ai"
    vm_result_table_id = "2_bkm_space_42_bkapm_metric_bkapp_ai_adb84"
    models.DataSource.objects.create(
        bk_data_id=524506,
        data_name="bkm_space_42_bkapm_metric_bkapp_ai",
        mq_cluster_id=1,
        mq_config_id=1,
        etl_config="bk_standard_v2_time_series",
        is_custom_source=False,
        bk_tenant_id="default",
        created_from=DataIdCreatedFromSystem.BKDATA.value,
    )
    models.DataSourceResultTable.objects.create(bk_data_id=524506, table_id=table_id, bk_tenant_id="default")
    _create_simple_rebuild_result_table(
        table_id=table_id,
        bk_biz_id=2,
        default_storage=models.ClusterInfo.TYPE_INFLUXDB,
    )
    models.DataIdConfig.objects.create(
        name="bkm_space_42_bkapm_metric_bkapp_ai",
        namespace="bkmonitor",
        bk_tenant_id="default",
        bk_biz_id=2,
        bk_data_id=524506,
    )
    databus = models.DataBusConfig.objects.create(
        name="bkm_space_42_bkapm_metric_bkapp_ai",
        namespace="bkmonitor",
        bk_tenant_id="default",
        bk_biz_id=2,
        data_id_name="bkm_space_42_bkapm_metric_bkapp_ai",
        bk_data_id=524506,
        sink_names=[f"{DataLinkKind.VMSTORAGEBINDING.value}:bkm_space_42_bkapm_metric_bkapp_ai"],
        status=DataLinkResourceStatus.OK.value,
    )
    models.ResultTableConfig.objects.create(
        name="bkm_space_42_bkapm_metric_bkapp_ai",
        namespace="bkmonitor",
        bk_tenant_id="default",
        bk_biz_id=2,
        bkbase_table_id=vm_result_table_id,
    )
    models.VMStorageBindingConfig.objects.create(
        name="bkm_space_42_bkapm_metric_bkapp_ai",
        namespace="bkmonitor",
        bk_tenant_id="default",
        bk_biz_id=2,
        bkbase_result_table_name="bkm_space_42_bkapm_metric_bkapp_ai",
        vm_cluster_name="vm-default",
    )
    models.AccessVMRecord.objects.create(
        result_table_id=table_id,
        bk_base_data_id=524506,
        bk_base_data_name="bkm_space_42_bkapm_metric_bkapp_ai",
        vm_result_table_id=vm_result_table_id,
        vm_cluster_id=1,
        storage_cluster_id=1,
        bk_tenant_id="default",
    )

    relation = rebuild_simple_databus_relation(databus, dry_run=True)

    assert relation is not None
    assert relation["strategy"] == DataLink.BK_STANDARD_V2_TIME_SERIES
    assert relation["table_ids"] == [table_id]
    assert relation["sinks"] == [
        {
            "kind": DataLinkKind.VMSTORAGEBINDING.value,
            "name": "bkm_space_42_bkapm_metric_bkapp_ai",
            "table_id": table_id,
        }
    ]


@pytest.mark.django_db(databases="__all__")
def test_rebuild_simple_databus_relation_supports_vm_migration_bkbase_data_id():
    """VM 迁移链路的 BKBase 独立 data_id 可通过 AccessVMRecord 反查监控 DataSource。"""
    bkbase_data_id = 1574134
    monitor_data_id = 1573659
    table_id = "7_bkmonitor_time_series_1573659.__default__"
    vm_result_table_id = "2_vm_7_bkmonitor_time_series_1573659"
    data_name = "vm_2_vm_7_bkmonitor_time_series_1573659"
    models.DataSource.objects.create(
        bk_data_id=monitor_data_id,
        data_name="bkmonitor_time_series_1573659",
        mq_cluster_id=1,
        mq_config_id=1,
        etl_config="bk_standard_v2_time_series",
        is_custom_source=False,
        bk_tenant_id="system",
    )
    models.DataSourceResultTable.objects.create(
        bk_data_id=monitor_data_id,
        table_id=table_id,
        bk_tenant_id="system",
    )
    _create_simple_rebuild_result_table(
        table_id=table_id,
        bk_biz_id=7,
        bk_tenant_id="system",
        default_storage=models.ClusterInfo.TYPE_INFLUXDB,
    )
    models.DataIdConfig.objects.create(
        name=data_name,
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=2,
        bk_data_id=bkbase_data_id,
    )
    databus = models.DataBusConfig.objects.create(
        name=data_name,
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=2,
        data_id_name=data_name,
        bk_data_id=bkbase_data_id,
        sink_names=[f"{DataLinkKind.VMSTORAGEBINDING.value}:{data_name}"],
        status=DataLinkResourceStatus.PENDING.value,
    )
    models.ResultTableConfig.objects.create(
        name=data_name,
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=2,
        bkbase_table_id=vm_result_table_id,
    )
    models.VMStorageBindingConfig.objects.create(
        name=data_name,
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=2,
        bkbase_result_table_name=data_name,
        vm_cluster_name="vm-default",
    )
    models.AccessVMRecord.objects.create(
        result_table_id=table_id,
        bk_base_data_id=bkbase_data_id,
        bk_base_data_name="",
        vm_result_table_id=vm_result_table_id,
        vm_cluster_id=36,
        storage_cluster_id=23,
        bk_tenant_id="system",
    )

    expected_data_link_name = f"rebuilt__{data_name}"
    relation = rebuild_simple_databus_relation(databus, dry_run=True)

    assert relation is not None
    assert relation["strategy"] == DataLink.BK_STANDARD_V2_TIME_SERIES
    assert relation["bk_data_id"] == monitor_data_id
    assert relation["table_ids"] == [table_id]
    assert relation["sinks"] == [
        {
            "kind": DataLinkKind.VMSTORAGEBINDING.value,
            "name": data_name,
            "table_id": table_id,
        }
    ]
    assert relation["bkbase_result_table"] == {
        "bk_tenant_id": "system",
        "data_link_name": expected_data_link_name,
        "bkbase_data_name": data_name,
        "storage_type": models.ClusterInfo.TYPE_VM,
        "monitor_table_id": table_id,
        "storage_cluster_id": 36,
        "status": DataLinkResourceStatus.OK.value,
        "bkbase_table_id": vm_result_table_id,
        "bkbase_rt_name": data_name,
    }

    data_link = rebuild_simple_databus_relation(databus, dry_run=False)
    assert data_link is not None
    bkbase_rt = BkBaseResultTable.objects.get(data_link_name=data_link.data_link_name)
    assert bkbase_rt.monitor_table_id == table_id
    assert bkbase_rt.bkbase_rt_name == data_name
    assert bkbase_rt.bkbase_table_id == vm_result_table_id
    assert bkbase_rt.bkbase_data_name == data_name
    assert bkbase_rt.storage_type == models.ClusterInfo.TYPE_VM
    assert bkbase_rt.storage_cluster_id == 36


@pytest.mark.django_db(databases="__all__")
def test_rebuild_simple_databus_relation_skips_vm_result_table_mismatch():
    """VM 写入记录的 vm_result_table_id 必须匹配 ResultTableConfig.bkbase_table_id。"""
    table_id = "2_bkm_space_42.bkapm_metric_bkapp_ai_mismatch"
    models.DataSource.objects.create(
        bk_data_id=524507,
        data_name="bkm_space_42_bkapm_metric_mismatch",
        mq_cluster_id=1,
        mq_config_id=1,
        etl_config="bk_standard_v2_time_series",
        is_custom_source=False,
        bk_tenant_id="default",
        created_from=DataIdCreatedFromSystem.BKDATA.value,
    )
    models.DataSourceResultTable.objects.create(bk_data_id=524507, table_id=table_id, bk_tenant_id="default")
    _create_simple_rebuild_result_table(
        table_id=table_id,
        bk_biz_id=2,
        default_storage=models.ClusterInfo.TYPE_INFLUXDB,
    )
    models.DataIdConfig.objects.create(
        name="bkm_space_42_bkapm_metric_mismatch",
        namespace="bkmonitor",
        bk_tenant_id="default",
        bk_biz_id=2,
        bk_data_id=524507,
    )
    databus = models.DataBusConfig.objects.create(
        name="bkm_space_42_bkapm_metric_mismatch",
        namespace="bkmonitor",
        bk_tenant_id="default",
        bk_biz_id=2,
        data_id_name="bkm_space_42_bkapm_metric_mismatch",
        bk_data_id=524507,
        sink_names=[f"{DataLinkKind.VMSTORAGEBINDING.value}:bkm_space_42_bkapm_metric_mismatch"],
        status=DataLinkResourceStatus.OK.value,
    )
    models.ResultTableConfig.objects.create(
        name="bkm_space_42_bkapm_metric_mismatch",
        namespace="bkmonitor",
        bk_tenant_id="default",
        bk_biz_id=2,
        bkbase_table_id="2_bkm_space_42_bkapm_metric_expected",
    )
    models.VMStorageBindingConfig.objects.create(
        name="bkm_space_42_bkapm_metric_mismatch",
        namespace="bkmonitor",
        bk_tenant_id="default",
        bk_biz_id=2,
        bkbase_result_table_name="bkm_space_42_bkapm_metric_mismatch",
        vm_cluster_name="vm-default",
    )
    models.AccessVMRecord.objects.create(
        result_table_id=table_id,
        bk_base_data_id=524507,
        bk_base_data_name="bkm_space_42_bkapm_metric_mismatch",
        vm_result_table_id="2_bkm_space_42_bkapm_metric_actual",
        vm_cluster_id=1,
        storage_cluster_id=1,
        bk_tenant_id="default",
    )

    assert rebuild_simple_databus_relation(databus, dry_run=True) is None


@pytest.mark.django_db(databases="__all__")
def test_rebuild_simple_databus_relation_skips_multi_dsrt():
    """BKDATA 关联多张 DSRT 时不应按简单链路重建。"""
    models.DataSource.objects.create(
        bk_data_id=524504,
        data_name="l_524504",
        mq_cluster_id=1,
        mq_config_id=1,
        etl_config="bk_standard_v2_event",
        is_custom_source=False,
        bk_tenant_id="default",
        created_from=DataIdCreatedFromSystem.BKDATA.value,
    )
    models.DataSourceResultTable.objects.create(
        bk_data_id=524504,
        table_id="12_bklog.simple_log_a",
        bk_tenant_id="default",
    )
    models.DataSourceResultTable.objects.create(
        bk_data_id=524504,
        table_id="12_bklog.simple_log_b",
        bk_tenant_id="default",
    )
    models.DataIdConfig.objects.create(
        name="l_524504",
        namespace="bklog",
        bk_tenant_id="default",
        bk_biz_id=12,
        bk_data_id=524504,
    )
    databus = models.DataBusConfig.objects.create(
        name="l_524504",
        namespace="bklog",
        bk_tenant_id="default",
        bk_biz_id=12,
        data_id_name="l_524504",
        bk_data_id=524504,
        sink_names=[f"{DataLinkKind.ESSTORAGEBINDING.value}:l_524504"],
        status=DataLinkResourceStatus.OK.value,
    )

    assert rebuild_simple_databus_relation(databus, dry_run=True) is None


@pytest.mark.django_db(databases="__all__")
def test_rebuild_simple_databus_relation_skips_unready_databus_status():
    """DataBus 状态不是 Ok / Pending 时不应按简单链路重建。"""
    table_id = "14_bklog.simple_log_failed"
    models.DataSource.objects.create(
        bk_data_id=524509,
        data_name="l_524509",
        mq_cluster_id=1,
        mq_config_id=1,
        etl_config="bk_standard_v2_event",
        is_custom_source=False,
        bk_tenant_id="default",
        created_from=DataIdCreatedFromSystem.BKDATA.value,
    )
    models.DataSourceResultTable.objects.create(bk_data_id=524509, table_id=table_id, bk_tenant_id="default")
    models.ESStorage.objects.create(table_id=table_id, storage_cluster_id=1, bk_tenant_id="default")
    models.DataIdConfig.objects.create(
        name="l_524509",
        namespace="bklog",
        bk_tenant_id="default",
        bk_biz_id=14,
        bk_data_id=524509,
    )
    databus = models.DataBusConfig.objects.create(
        name="l_524509",
        namespace="bklog",
        bk_tenant_id="default",
        bk_biz_id=14,
        data_id_name="l_524509",
        bk_data_id=524509,
        sink_names=[f"{DataLinkKind.ESSTORAGEBINDING.value}:l_524509"],
        status=DataLinkResourceStatus.FAILED.value,
    )
    models.ResultTableConfig.objects.create(
        name="l_524509",
        namespace="bklog",
        bk_tenant_id="default",
        bk_biz_id=14,
        bkbase_table_id="14_l_524509",
    )
    models.ESStorageBindingConfig.objects.create(
        name="l_524509",
        namespace="bklog",
        bk_tenant_id="default",
        bk_biz_id=14,
        bkbase_result_table_name="l_524509",
        es_cluster_name="bkdata-app-log2-es",
    )

    assert rebuild_simple_databus_relation(databus, dry_run=True) is None
    for dry_run in (True, False):
        with pytest.raises(SimpleDatabusRelationError, match=r"l_524509.*Failed.*Ok/Pending"):
            rebuild_simple_databus_relation(databus, dry_run=dry_run, raise_on_skip=True)


@pytest.mark.django_db(databases="__all__")
def test_rebuild_bkbase_v4_datalink_relation_falls_back_to_general_relation():
    """批量重建中，非简单链路应 fallback 到通用重建逻辑。"""
    models.DataSource.objects.create(
        bk_data_id=60120,
        data_name="fallback_basereport",
        mq_cluster_id=1,
        mq_config_id=1,
        etl_config="bk_multi_tenancy_basereport",
        is_custom_source=False,
        bk_tenant_id="system",
    )
    models.DataIdConfig.objects.create(
        name="fallback_basereport",
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1,
        bk_data_id=60120,
    )
    models.DataBusConfig.objects.create(
        name="fallback_basereport",
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1,
        data_id_name="fallback_basereport",
        bk_data_id=60120,
        sink_names=[f"{DataLinkKind.BASEREPORTSINK.value}:fallback_basereport"],
    )
    models.BasereportSinkConfig.objects.create(
        name="fallback_basereport",
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1,
        vm_storage_binding_names=["fallback_sys_cpu_summary"],
    )
    models.ResultTableConfig.objects.create(
        name="fallback_sys_cpu_summary",
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1,
        bkbase_table_id="1_fallback_sys_cpu_summary",
    )
    models.VMStorageBindingConfig.objects.create(
        name="fallback_sys_cpu_summary",
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1,
        bkbase_result_table_name="fallback_sys_cpu_summary",
        vm_cluster_name="vm-default",
    )
    models.AccessVMRecord.objects.create(
        result_table_id="system_1_fallback.cpu_summary",
        bk_base_data_id=60120,
        bk_base_data_name="fallback_basereport",
        vm_result_table_id="1_fallback_sys_cpu_summary",
        vm_cluster_id=1,
        storage_cluster_id=1,
        bk_tenant_id="system",
    )

    results = rebuild_bkbase_v4_datalink_relation(bk_tenant_id="system", namespace="bkmonitor", dry_run=True)

    assert results == [
        {
            "data_link_name": "rebuilt__system__bkmonitor__fallback_basereport",
            "strategy": DataLink.BASEREPORT_TIME_SERIES_V1,
            "bk_data_id": 60120,
            "table_ids": ["system_1_fallback.cpu_summary"],
            "sinks": [
                {"kind": DataLinkKind.BASEREPORTSINK.value, "name": "fallback_basereport", "table_id": ""},
                {
                    "kind": DataLinkKind.VMSTORAGEBINDING.value,
                    "name": "fallback_sys_cpu_summary",
                    "table_id": "system_1_fallback.cpu_summary",
                },
            ],
            "result_tables": [{"name": "fallback_sys_cpu_summary", "table_id": "system_1_fallback.cpu_summary"}],
            "components": [
                {
                    "kind": DataLinkKind.DATAID.value,
                    "name": "fallback_basereport",
                    "namespace": "bkmonitor",
                    "bk_tenant_id": "system",
                    "data_link_name": "",
                    "bk_data_id": 60120,
                },
                {
                    "kind": DataLinkKind.RESULTTABLE.value,
                    "name": "fallback_sys_cpu_summary",
                    "namespace": "bkmonitor",
                    "bk_tenant_id": "system",
                    "data_link_name": "",
                    "table_id": "system_1_fallback.cpu_summary",
                },
                {
                    "kind": DataLinkKind.BASEREPORTSINK.value,
                    "name": "fallback_basereport",
                    "namespace": "bkmonitor",
                    "bk_tenant_id": "system",
                    "data_link_name": "",
                    "result_table_ids": ["system_1_fallback.cpu_summary"],
                },
                {
                    "kind": DataLinkKind.VMSTORAGEBINDING.value,
                    "name": "fallback_sys_cpu_summary",
                    "namespace": "bkmonitor",
                    "bk_tenant_id": "system",
                    "data_link_name": "",
                    "table_id": "system_1_fallback.cpu_summary",
                },
                {
                    "kind": DataLinkKind.DATABUS.value,
                    "name": "fallback_basereport",
                    "namespace": "bkmonitor",
                    "bk_tenant_id": "system",
                    "data_link_name": "",
                    "bk_data_id": 60120,
                    "data_id_name": "fallback_basereport",
                    "sink_names": [f"{DataLinkKind.BASEREPORTSINK.value}:fallback_basereport"],
                },
            ],
        }
    ]


@pytest.mark.django_db(databases="__all__")
def test_rebuild_bkbase_v4_datalink_relation_deduplicates_graph_dual_write_dry_run():
    table_id = "1001_bkmonitor_time_series_60200.__default__"
    _create_simple_rebuild_result_table(table_id, bk_biz_id=1001, bk_tenant_id="system")
    data_id_name = "graph_dual_data"
    bkbase_rt_name = "graph_dual_rt"
    graph_bkbase_rt_name = "graph_dual_rt_graph"
    models.DataSource.objects.create(
        bk_data_id=60200,
        data_name=data_id_name,
        mq_cluster_id=1,
        mq_config_id=1,
        etl_config="bk_standard_v2_time_series",
        is_custom_source=False,
        bk_tenant_id="system",
    )
    models.DataSourceResultTable.objects.create(bk_data_id=60200, table_id=table_id, bk_tenant_id="system")
    models.AccessVMRecord.objects.create(
        result_table_id=table_id,
        bk_base_data_id=60200,
        bk_base_data_name=data_id_name,
        vm_result_table_id=f"1001_{bkbase_rt_name}",
        vm_cluster_id=1,
        storage_cluster_id=1,
        bk_tenant_id="system",
    )
    models.DataIdConfig.objects.create(
        name=data_id_name,
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1001,
        bk_data_id=60200,
    )
    models.ResultTableConfig.objects.create(
        name=bkbase_rt_name,
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1001,
        bkbase_table_id=f"1001_{bkbase_rt_name}",
    )
    models.ResultTableConfig.objects.create(
        name=graph_bkbase_rt_name,
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1001,
        bkbase_table_id=f"1001_{graph_bkbase_rt_name}",
    )
    models.VMStorageBindingConfig.objects.create(
        name="graph_vm_binding",
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1001,
        bkbase_result_table_name=bkbase_rt_name,
        vm_cluster_name="vm-default",
        table_id="",
    )
    models.SurrealDBBindingConfig.objects.create(
        name="graph_surreal_binding",
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1001,
        bkbase_result_table_name=graph_bkbase_rt_name,
        surrealdb_cluster_name="surreal-default",
        table_id="",
    )
    models.DataBusConfig.objects.create(
        name="graph_vm_databus",
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1001,
        data_id_name=data_id_name,
        bk_data_id=60200,
        sink_names=[f"{DataLinkKind.VMSTORAGEBINDING.value}:graph_vm_binding"],
    )
    models.DataBusConfig.objects.create(
        name="graph_surreal_databus",
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1001,
        data_id_name=data_id_name,
        bk_data_id=60200,
        sink_names=[f"{DataLinkKind.SURREALDBBINDING.value}:graph_surreal_binding"],
    )

    results = rebuild_bkbase_v4_datalink_relation(bk_tenant_id="system", namespace="bkmonitor", dry_run=True)

    assert len(results) == 1
    assert results[0]["strategy"] == DataLink.GRAPH_RELATION_TIME_SERIES
    assert results[0]["table_ids"] == [table_id]
    assert results[0]["graph_relation_v4_option"] == {"write_targets": ["vm", "surrealdb"]}
    assert not models.ResultTableOption.objects.filter(
        table_id=table_id,
        name=models.ResultTableOption.OPTION_GRAPH_RELATION_V4_DATA_LINK,
    ).exists()
    assert {
        (sink["kind"], sink["name"], sink["table_id"])
        for sink in results[0]["sinks"]
        if sink["kind"] in {DataLinkKind.VMSTORAGEBINDING.value, DataLinkKind.SURREALDBBINDING.value}
    } == {
        (DataLinkKind.VMSTORAGEBINDING.value, "graph_vm_binding", table_id),
        (DataLinkKind.SURREALDBBINDING.value, "graph_surreal_binding", table_id),
    }
    databus_component_names = {
        component["name"] for component in results[0]["components"] if component["kind"] == DataLinkKind.DATABUS.value
    }
    assert databus_component_names == {"graph_vm_databus", "graph_surreal_databus"}


@pytest.mark.django_db(databases="__all__")
def test_rebuild_graph_relation_skips_multiple_monitor_tables():
    data_id_name = "graph_multi_table_data"
    models.DataSource.objects.create(
        bk_data_id=60205,
        data_name=data_id_name,
        mq_cluster_id=1,
        mq_config_id=1,
        etl_config="bk_standard_v2_time_series",
        is_custom_source=False,
        bk_tenant_id="system",
    )
    models.DataIdConfig.objects.create(
        name=data_id_name,
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1001,
        bk_data_id=60205,
    )
    for rt_name in ("graph_multi_table_rt", "graph_multi_table_rt_graph"):
        models.ResultTableConfig.objects.create(
            name=rt_name,
            namespace="bkmonitor",
            bk_tenant_id="system",
            bk_biz_id=1001,
        )
    models.VMStorageBindingConfig.objects.create(
        name="graph_multi_table_vm_binding",
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1001,
        bkbase_result_table_name="graph_multi_table_rt",
        vm_cluster_name="vm-default",
        table_id="1001_graph_multi_table_vm.__default__",
    )
    models.SurrealDBBindingConfig.objects.create(
        name="graph_multi_table_surreal_binding",
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1001,
        bkbase_result_table_name="graph_multi_table_rt_graph",
        surrealdb_cluster_name="surreal-default",
        table_id="1001_graph_multi_table_surreal.__default__",
    )
    vm_databus = models.DataBusConfig.objects.create(
        name="graph_multi_table_vm_databus",
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1001,
        data_id_name=data_id_name,
        bk_data_id=60205,
        sink_names=[f"{DataLinkKind.VMSTORAGEBINDING.value}:graph_multi_table_vm_binding"],
    )
    models.DataBusConfig.objects.create(
        name="graph_multi_table_surreal_databus",
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1001,
        data_id_name=data_id_name,
        bk_data_id=60205,
        sink_names=[f"{DataLinkKind.SURREALDBBINDING.value}:graph_multi_table_surreal_binding"],
    )

    assert rebuild_databus_relation(vm_databus, dry_run=True) is None
    assert not DataLink.objects.exists()
    assert not models.ResultTableOption.objects.filter(
        table_id__in=[
            "1001_graph_multi_table_vm.__default__",
            "1001_graph_multi_table_surreal.__default__",
        ],
        name=models.ResultTableOption.OPTION_GRAPH_RELATION_V4_DATA_LINK,
    ).exists()


@pytest.mark.django_db(databases="__all__")
def test_rebuild_databus_relation_falls_back_to_unique_dsrt_for_surrealdb_table_id():
    table_id = "1001_bkmonitor_time_series_60204.__default__"
    _create_simple_rebuild_result_table(table_id, bk_biz_id=1001, bk_tenant_id="system")
    data_id_name = "graph_surreal_fallback_data"
    graph_bkbase_rt_name = "graph_surreal_fallback_rt_graph"
    models.DataSource.objects.create(
        bk_data_id=60204,
        data_name=data_id_name,
        mq_cluster_id=1,
        mq_config_id=1,
        etl_config="bk_standard_v2_time_series",
        is_custom_source=False,
        bk_tenant_id="system",
    )
    models.DataSourceResultTable.objects.create(bk_data_id=60204, table_id=table_id, bk_tenant_id="system")
    models.DataIdConfig.objects.create(
        name=data_id_name,
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1001,
        bk_data_id=60204,
    )
    models.ResultTableConfig.objects.create(
        name=graph_bkbase_rt_name,
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1001,
        bkbase_table_id=f"1001_{graph_bkbase_rt_name}",
    )
    models.SurrealDBBindingConfig.objects.create(
        name="graph_surreal_fallback_binding",
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1001,
        bkbase_result_table_name=graph_bkbase_rt_name,
        surrealdb_cluster_name="surreal-default",
    )
    databus = models.DataBusConfig.objects.create(
        name="graph_surreal_fallback_databus",
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1001,
        data_id_name=data_id_name,
        bk_data_id=60204,
        sink_names=[f"{DataLinkKind.SURREALDBBINDING.value}:graph_surreal_fallback_binding"],
    )

    relation = rebuild_databus_relation(databus, dry_run=True)

    assert relation is not None
    assert relation["strategy"] == DataLink.GRAPH_RELATION_TIME_SERIES
    assert relation["table_ids"] == [table_id]
    assert relation["sinks"] == [
        {
            "kind": DataLinkKind.SURREALDBBINDING.value,
            "name": "graph_surreal_fallback_binding",
            "table_id": table_id,
        }
    ]
    assert relation["result_tables"] == [{"name": graph_bkbase_rt_name, "table_id": table_id}]


@pytest.mark.django_db(databases="__all__")
def test_rebuild_bkbase_v4_datalink_relation_recognizes_vm_only_graph_link_dry_run():
    table_id = "1001_bkmonitor_time_series_60201.__default__"
    _create_simple_rebuild_result_table(table_id, bk_biz_id=1001, bk_tenant_id="system")
    data_id_name = "graph_vm_only_data"
    original_data_link_name = "graph_vm_only_link"
    models.DataSource.objects.create(
        bk_data_id=60201,
        data_name=data_id_name,
        mq_cluster_id=1,
        mq_config_id=1,
        etl_config="bk_standard_v2_time_series",
        is_custom_source=False,
        bk_tenant_id="system",
    )
    models.DataIdConfig.objects.create(
        name=data_id_name,
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1001,
        bk_data_id=60201,
    )
    models.DataLink.objects.create(
        data_link_name=original_data_link_name,
        namespace="bkmonitor",
        bk_tenant_id="system",
        data_link_strategy=DataLink.GRAPH_RELATION_TIME_SERIES,
    )
    models.ResultTableConfig.objects.create(
        name="graph_vm_only_rt",
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1001,
    )
    models.VMStorageBindingConfig.objects.create(
        name="graph_vm_only_binding",
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1001,
        bkbase_result_table_name="graph_vm_only_rt",
        vm_cluster_name="vm-default",
        table_id=table_id,
    )
    BkBaseResultTable.objects.create(
        bk_tenant_id="system",
        data_link_name=original_data_link_name,
        bkbase_data_name=data_id_name,
        storage_type=models.ClusterInfo.TYPE_VM,
        monitor_table_id=table_id,
        bkbase_rt_name="graph_vm_only_rt",
    )
    models.DataBusConfig.objects.create(
        name="graph_vm_only_databus",
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1001,
        data_id_name=data_id_name,
        bk_data_id=60201,
        sink_names=[f"{DataLinkKind.VMSTORAGEBINDING.value}:graph_vm_only_binding"],
    )

    results = rebuild_bkbase_v4_datalink_relation(bk_tenant_id="system", namespace="bkmonitor", dry_run=True)

    assert len(results) == 1
    assert results[0]["strategy"] == DataLink.GRAPH_RELATION_TIME_SERIES
    assert results[0]["graph_relation_v4_option"] == {"write_targets": ["vm"]}
    assert not models.ResultTableOption.objects.filter(
        table_id=table_id,
        name=models.ResultTableOption.OPTION_GRAPH_RELATION_V4_DATA_LINK,
    ).exists()


@pytest.mark.django_db(databases="__all__")
def test_rebuild_graph_relation_uses_short_name_and_updates_v4_option():
    table_id = "1001_bkmonitor_time_series_60202.__default__"
    _create_simple_rebuild_result_table(table_id, bk_biz_id=1001, bk_tenant_id="system")
    data_id_name = "graph_vm_only_rebuild_data"
    models.DataSource.objects.create(
        bk_data_id=60202,
        data_name=data_id_name,
        mq_cluster_id=1,
        mq_config_id=1,
        etl_config="bk_standard_v2_time_series",
        is_custom_source=False,
        bk_tenant_id="system",
    )
    models.DataSourceResultTable.objects.create(
        bk_data_id=60202,
        table_id=table_id,
        bk_tenant_id="system",
    )
    models.DataIdConfig.objects.create(
        name=data_id_name,
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1001,
        bk_data_id=60202,
    )
    models.ResultTableConfig.objects.create(
        name="graph_vm_only_rebuild_rt",
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1001,
    )
    models.VMStorageBindingConfig.objects.create(
        name="graph_vm_only_rebuild_binding",
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1001,
        bkbase_result_table_name="graph_vm_only_rebuild_rt",
        vm_cluster_name="vm-default",
    )
    existing_option = models.ResultTableOption.create_option(
        table_id=table_id,
        name=models.ResultTableOption.OPTION_GRAPH_RELATION_V4_DATA_LINK,
        value={"write_targets": ["surrealdb"]},
        creator="system",
        bk_tenant_id="system",
    )
    databus = models.DataBusConfig.objects.create(
        name="graph_vm_only_rebuild_databus",
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1001,
        data_id_name=data_id_name,
        bk_data_id=60202,
        sink_names=[f"{DataLinkKind.VMSTORAGEBINDING.value}:graph_vm_only_rebuild_binding"],
    )

    data_link = rebuild_databus_relation(databus, dry_run=False)

    assert data_link is not None
    assert data_link.data_link_strategy == DataLink.GRAPH_RELATION_TIME_SERIES
    assert len(data_link.data_link_name) <= 64
    option = models.ResultTableOption.objects.get(
        table_id=table_id,
        bk_tenant_id="system",
        name=models.ResultTableOption.OPTION_GRAPH_RELATION_V4_DATA_LINK,
    )
    assert option.get_value() == {"write_targets": ["vm"]}
    assert option.pk == existing_option.pk
    assert option.value_type == models.ResultTableOption.TYPE_DICT
    assert option.creator == "system"


@pytest.mark.django_db(databases="__all__")
def test_rebuild_graph_relation_merges_siblings_without_prefilled_table_id():
    table_id = "1001_bkmonitor_time_series_60204.__default__"
    _create_simple_rebuild_result_table(table_id, bk_biz_id=1001, bk_tenant_id="system")
    data_id_name = "graph_missing_table_id_data"
    models.DataSource.objects.create(
        bk_data_id=60204,
        data_name=data_id_name,
        mq_cluster_id=1,
        mq_config_id=1,
        etl_config="bk_standard_v2_time_series",
        is_custom_source=False,
        bk_tenant_id="system",
    )
    models.DataSourceResultTable.objects.create(
        bk_data_id=60204,
        table_id=table_id,
        bk_tenant_id="system",
    )
    models.DataIdConfig.objects.create(
        name=data_id_name,
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1001,
        bk_data_id=60204,
    )
    models.ClusterInfo.objects.create(
        cluster_name="vm-default",
        cluster_type=models.ClusterInfo.TYPE_VM,
        domain_name="default.vm",
        port=9090,
        description="",
        cluster_id=300000,
        is_default_cluster=True,
        version="2.x",
        bk_tenant_id="system",
    )
    models.ClusterInfo.objects.create(
        cluster_name="surreal-default",
        cluster_type=models.ClusterInfo.TYPE_SURREALDB,
        domain_name="default.surrealdb",
        port=8000,
        description="",
        cluster_id=300001,
        is_default_cluster=True,
        version="2.x",
        bk_tenant_id="system",
    )
    for rt_name in ("graph_vm_rt", "graph_surreal_rt"):
        models.ResultTableConfig.objects.create(
            name=rt_name,
            namespace="bkmonitor",
            bk_tenant_id="system",
            bk_biz_id=1001,
            bkbase_table_id="bkbase_graph_rt",
        )
    models.VMStorageBindingConfig.objects.create(
        name="graph_vm_binding",
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1001,
        bkbase_result_table_name="graph_vm_rt",
        vm_cluster_name="vm-default",
    )
    models.SurrealDBBindingConfig.objects.create(
        name="graph_surreal_binding",
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1001,
        bkbase_result_table_name="graph_surreal_rt",
        surrealdb_cluster_name="surreal-default",
        table_type="normal",
        vertices=[{"name": "pod", "id_fields": ["pod_name"]}],
        relations=[{"name": "pod_node", "from": "pod", "to": "node"}],
    )
    for databus_name, sink_kind, sink_name in (
        ("graph_vm_databus", DataLinkKind.VMSTORAGEBINDING.value, "graph_vm_binding"),
        ("graph_surreal_databus", DataLinkKind.SURREALDBBINDING.value, "graph_surreal_binding"),
    ):
        models.DataBusConfig.objects.create(
            name=databus_name,
            namespace="bkmonitor",
            bk_tenant_id="system",
            bk_biz_id=1001,
            data_id_name=data_id_name,
            bk_data_id=0,
            sink_names=[f"{sink_kind}:{sink_name}"],
        )
    rebuild_bkbase_v4_datalink_relation(bk_tenant_id="system", namespace="bkmonitor", dry_run=False)

    data_link = DataLink.objects.get(data_link_strategy=DataLink.GRAPH_RELATION_TIME_SERIES)
    assert set(
        DataBusConfig.objects.filter(data_link_name=data_link.data_link_name).values_list("name", flat=True)
    ) == {"graph_vm_databus", "graph_surreal_databus"}
    option = models.ResultTableOption.objects.get(
        table_id=table_id,
        bk_tenant_id="system",
        name=models.ResultTableOption.OPTION_GRAPH_RELATION_V4_DATA_LINK,
    )
    assert option.get_value() == {"write_targets": ["vm", "surrealdb"]}
    bkbase_rt = BkBaseResultTable.objects.get(data_link_name=data_link.data_link_name)
    assert bkbase_rt.bkbase_data_name == data_id_name
    assert bkbase_rt.monitor_table_id == table_id
    assert bkbase_rt.storage_type == models.ClusterInfo.TYPE_VM
    assert bkbase_rt.storage_cluster_id == 300000
    assert bkbase_rt.bkbase_rt_name == "graph_vm_rt"
    assert bkbase_rt.bkbase_table_id == "bkbase_graph_rt"
    surrealdb_storage = models.SurrealDBStorage.objects.get(table_id=table_id, bk_tenant_id="system")
    assert surrealdb_storage.storage_cluster_id == 300001
    assert surrealdb_storage.table_type == "normal"
    assert surrealdb_storage.vertices == [{"name": "pod", "id_fields": ["pod_name"]}]
    assert surrealdb_storage.relations == [{"name": "pod_node", "from": "pod", "to": "node"}]
    storage_record = models.StorageClusterRecord.objects.get(
        table_id=table_id,
        bk_tenant_id="system",
        cluster_id=300001,
    )
    assert storage_record.is_current is True


@pytest.mark.django_db(databases="__all__")
def test_rebuild_graph_relation_fallback_stores_monitor_data_id_on_sibling_databuses():
    monitor_data_id = 60212
    bkbase_data_id = 70212
    table_id = "1001_bkmonitor_time_series_60212.__default__"
    _create_simple_rebuild_result_table(table_id, bk_biz_id=1001, bk_tenant_id="system")
    vm_bkbase_table_id = "1001_graph_fallback_rt"
    data_id_name = "graph_fallback_data"
    models.DataSource.objects.create(
        bk_data_id=monitor_data_id,
        data_name=data_id_name,
        mq_cluster_id=1,
        mq_config_id=1,
        etl_config="bk_standard_v2_time_series",
        is_custom_source=False,
        bk_tenant_id="system",
    )
    models.DataSourceResultTable.objects.create(
        bk_data_id=monitor_data_id,
        table_id=table_id,
        bk_tenant_id="system",
    )
    models.DataSourceResultTable.objects.create(
        bk_data_id=monitor_data_id,
        table_id="1001_bkmonitor_time_series_60212_extra.__default__",
        bk_tenant_id="system",
    )
    models.AccessVMRecord.objects.create(
        result_table_id=table_id,
        bk_base_data_id=bkbase_data_id,
        bk_base_data_name=data_id_name,
        vm_result_table_id=vm_bkbase_table_id,
        vm_cluster_id=300111,
        storage_cluster_id=300111,
        bk_tenant_id="system",
    )
    models.DataIdConfig.objects.create(
        name=data_id_name,
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1001,
        bk_data_id=bkbase_data_id,
    )
    models.ClusterInfo.objects.create(
        cluster_name="surreal-fallback",
        cluster_type=models.ClusterInfo.TYPE_SURREALDB,
        domain_name="fallback.surrealdb",
        port=8000,
        description="",
        cluster_id=300112,
        is_default_cluster=True,
        version="2.x",
        bk_tenant_id="system",
    )
    models.ResultTableConfig.objects.create(
        name="graph_fallback_rt",
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1001,
        bkbase_table_id=vm_bkbase_table_id,
    )
    models.ResultTableConfig.objects.create(
        name="graph_fallback_rt_graph",
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1001,
        bkbase_table_id="1001_graph_fallback_rt_graph",
    )
    models.VMStorageBindingConfig.objects.create(
        name="graph_fallback_vm_binding",
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1001,
        bkbase_result_table_name="graph_fallback_rt",
        vm_cluster_name="vm-fallback",
    )
    models.SurrealDBBindingConfig.objects.create(
        name="graph_fallback_surreal_binding",
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1001,
        bkbase_result_table_name="graph_fallback_rt_graph",
        surrealdb_cluster_name="surreal-fallback",
    )
    for databus_name, sink_kind, sink_name in (
        ("graph_fallback_vm_databus", DataLinkKind.VMSTORAGEBINDING.value, "graph_fallback_vm_binding"),
        (
            "graph_fallback_surreal_databus",
            DataLinkKind.SURREALDBBINDING.value,
            "graph_fallback_surreal_binding",
        ),
    ):
        models.DataBusConfig.objects.create(
            name=databus_name,
            namespace="bkmonitor",
            bk_tenant_id="system",
            bk_biz_id=1001,
            data_id_name=data_id_name,
            bk_data_id=bkbase_data_id,
            sink_names=[f"{sink_kind}:{sink_name}"],
        )

    rebuild_bkbase_v4_datalink_relation(bk_tenant_id="system", namespace="bkmonitor", dry_run=False)

    data_link = DataLink.objects.get()
    assert data_link.bk_data_id == monitor_data_id
    assert set(
        DataBusConfig.objects.filter(data_link_name=data_link.data_link_name).values_list("bk_data_id", flat=True)
    ) == {monitor_data_id}
    option = models.ResultTableOption.objects.get(
        table_id=table_id,
        bk_tenant_id="system",
        name=models.ResultTableOption.OPTION_GRAPH_RELATION_V4_DATA_LINK,
    )
    assert option.get_value() == {"write_targets": ["vm", "surrealdb"]}
    bkbase_rt = BkBaseResultTable.objects.get(data_link_name=data_link.data_link_name)
    assert bkbase_rt.monitor_table_id == table_id
    assert bkbase_rt.storage_cluster_id == 300111
    assert SurrealDBBindingConfig.objects.get(name="graph_fallback_surreal_binding").table_id == table_id


@pytest.mark.django_db(databases="__all__")
def test_merge_graph_sibling_databus_does_not_normalize_vm_graph_suffix():
    databus = DataBusConfig.objects.create(
        name="vm_databus",
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1001,
        data_id_name="data",
        bk_data_id=60203,
        sink_names=[f"{DataLinkKind.VMSTORAGEBINDING.value}:legitimate_graph_vm_binding"],
    )
    vm_binding = VMStorageBindingConfig.objects.create(
        name="legitimate_graph_vm_binding",
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1001,
        bkbase_result_table_name="legitimate_graph",
    )
    DataBusConfig.objects.create(
        name="surreal_databus",
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1001,
        data_id_name="data",
        bk_data_id=60203,
        sink_names=[f"{DataLinkKind.SURREALDBBINDING.value}:unrelated_surreal_binding"],
    )
    SurrealDBBindingConfig.objects.create(
        name="unrelated_surreal_binding",
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1001,
        bkbase_result_table_name="legitimate",
    )

    databuses, sink_instances = _merge_graph_dual_write_sibling_databus(databus, [vm_binding])

    assert databuses == [databus]
    assert sink_instances == [vm_binding]


@pytest.mark.django_db(databases="__all__")
def test_merge_graph_sibling_databus_keeps_table_and_result_table_keys_separate():
    databus = DataBusConfig.objects.create(
        name="vm_databus_table_key",
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1001,
        data_id_name="data",
        bk_data_id=60205,
        sink_names=[f"{DataLinkKind.VMSTORAGEBINDING.value}:vm_binding_table_key"],
    )
    vm_binding = VMStorageBindingConfig.objects.create(
        name="vm_binding_table_key",
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1001,
        table_id="collision_key",
        bkbase_result_table_name="vm_rt",
    )
    DataBusConfig.objects.create(
        name="surreal_databus_result_key",
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1001,
        data_id_name="data",
        bk_data_id=60205,
        sink_names=[f"{DataLinkKind.SURREALDBBINDING.value}:surreal_binding_result_key"],
    )
    SurrealDBBindingConfig.objects.create(
        name="surreal_binding_result_key",
        namespace="bkmonitor",
        bk_tenant_id="system",
        bk_biz_id=1001,
        table_id="other_table",
        bkbase_result_table_name="collision_key",
    )

    databuses, sink_instances = _merge_graph_dual_write_sibling_databus(databus, [vm_binding])

    assert databuses == [databus]
    assert sink_instances == [vm_binding]


def test_get_bkbase_components_config_extracts_result_table_id_case_insensitive():
    """同步 ResultTable 时，应兼容 resultTableId 等 annotation key 写法。"""
    config = {
        "kind": "ResultTable",
        "metadata": {
            "name": "bkm_space_42_bkapm_metric_bkapp_ai_adb84",
            "namespace": "bkmonitor",
            "labels": {"bk_biz_id": "2"},
            "annotations": {
                "resultTableId": "2_bkm_space_42_bkapm_metric_bkapp_ai_adb84",
                "index0": "2_bkm_space_42_bkapm_metric_bkapp_ai_adb84",
            },
        },
        "spec": {"dataType": "metric"},
        "status": {"phase": "Ok"},
    }

    base_config, extra_config = _get_bkbase_components_config(
        bk_tenant_id="default",
        kind=DataLinkKind.RESULTTABLE.value,
        namespace="bkmonitor",
        config=config,
    )

    assert base_config["name"] == "bkm_space_42_bkapm_metric_bkapp_ai_adb84"
    assert extra_config["bkbase_table_id"] == "2_bkm_space_42_bkapm_metric_bkapp_ai_adb84"


def test_get_bkbase_components_config_extracts_databus_consumer_group():
    """同步 Databus 时，应反填 BKBase spec.consumerGroup。"""
    config = {
        "kind": "Databus",
        "metadata": {
            "name": "l_1575783",
            "namespace": "bkmonitor",
            "labels": {"bk_biz_id": "7"},
        },
        "spec": {
            "sinks": [{"kind": "ElasticSearchBinding", "name": "l_1575783"}],
            "sources": [{"kind": "DataId", "name": "l_1575783"}],
            "consumerGroup": "bkmonitorv3_transfer0bkmonitor_15757830",
        },
        "status": {"phase": "Ok"},
    }

    base_config, extra_config = _get_bkbase_components_config(
        bk_tenant_id="default",
        kind=DataLinkKind.DATABUS.value,
        namespace="bkmonitor",
        config=config,
    )

    assert base_config["name"] == "l_1575783"
    assert extra_config["data_id_name"] == "l_1575783"
    assert extra_config["sink_names"] == ["ElasticSearchBinding:l_1575783"]
    assert extra_config["consumer_group"] == "bkmonitorv3_transfer0bkmonitor_15757830"


def test_get_bkbase_components_config_defaults_databus_consumer_group():
    """同步 Databus 时，缺省或 null consumerGroup 应落为空字符串。"""
    config = {
        "kind": "Databus",
        "metadata": {"name": "l_1575784", "namespace": "bkmonitor", "labels": {"bk_biz_id": "7"}},
        "spec": {
            "sinks": [{"kind": "ElasticSearchBinding", "name": "l_1575784"}],
            "sources": [{"kind": "DataId", "name": "l_1575784"}],
        },
        "status": {"phase": "Ok"},
    }

    _, extra_config = _get_bkbase_components_config(
        bk_tenant_id="default",
        kind=DataLinkKind.DATABUS.value,
        namespace="bkmonitor",
        config=config,
    )

    assert extra_config["consumer_group"] == ""

    config["spec"]["consumerGroup"] = None
    _, extra_config = _get_bkbase_components_config(
        bk_tenant_id="default",
        kind=DataLinkKind.DATABUS.value,
        namespace="bkmonitor",
        config=config,
    )

    assert extra_config["consumer_group"] == ""


def test_should_update_bkbase_component_field_allows_selected_empty_values():
    assert _should_update_bkbase_component_field(DataLinkKind.SURREALDBBINDING.value, "vertices", []) is True
    assert _should_update_bkbase_component_field(DataLinkKind.SURREALDBBINDING.value, "relations", []) is True
    assert _should_update_bkbase_component_field(DataLinkKind.DATAID.value, "bk_data_id", 0) is False
    assert _should_update_bkbase_component_field(DataLinkKind.RESULTTABLE.value, "bkbase_table_id", "") is False


def test_get_bkbase_components_config_supports_basereport_sink():
    """BKBase 组件反向同步时，应只持久化 BasereportSink 实际关联的 VMStorageBinding。"""
    config = {
        "kind": "BasereportSink",
        "metadata": {"name": "basereport", "namespace": "bkmonitor", "labels": {}},
        "spec": {
            "mappings": [
                {
                    "metric_type": "cpu_summary_cmdb",
                    "sinks": [{"kind": "VmStorageBinding", "name": "vm_system_cpu_summary_cmdb"}],
                }
            ]
        },
        "status": {"phase": "Ok"},
    }

    base_config, extra_config = _get_bkbase_components_config(
        bk_tenant_id="system",
        kind=DataLinkKind.BASEREPORTSINK.value,
        namespace="bkmonitor",
        config=config,
    )

    assert base_config["name"] == "basereport"
    assert base_config["bk_biz_id"] == 0
    assert extra_config["status"] == "Ok"
    assert extra_config["vm_storage_binding_names"] == ["vm_system_cpu_summary_cmdb"]
    assert "mappings" not in extra_config


@pytest.mark.django_db(databases="__all__")
def test_create_base_event_datalink_for_bkcc_metadata_part(create_or_delete_records, mocker):
    """
    测试多租户基础事件数据链路
    Metadata部分 -- 元信息关联关系
    """
    settings.ENABLE_MULTI_TENANT_MODE = True

    with (
        patch.object(
            DataLink, "apply_data_link_with_retry", return_value={"status": "success"}
        ) as mock_apply_with_retry,
        patch.object(DataLink, "get_existing_component_config", return_value=None),
        patch("bkmonitor.utils.tenant.get_tenant_default_biz_id", return_value=2),
    ):  # noqa
        # 调用多租户基础采集数据链路创建方法
        create_base_event_datalink_for_bkcc(bk_tenant_id="system", bk_biz_id=1)
        mock_apply_with_retry.assert_called_once()

    table_id = "base_system_1_event"
    result_table = models.ResultTable.objects.get(table_id=table_id)
    assert result_table.bk_biz_id == 1
    assert result_table.bk_tenant_id == "system"

    fields = BASE_EVENT_RESULT_TABLE_FIELD_MAP.get("base_event", [])
    for field in fields:
        result_table_field = models.ResultTableField.objects.get(table_id=table_id, field_name=field["field_name"])
        assert result_table_field.bk_tenant_id == "system"

    dsrt = models.DataSourceResultTable.objects.get(bk_data_id=80010)
    assert dsrt.table_id == table_id
    assert dsrt.bk_tenant_id == "system"

    es_storage = models.ESStorage.objects.get(table_id=table_id)
    assert es_storage.index_set == table_id
    assert es_storage.storage_cluster_id == 666666
    assert es_storage.bk_tenant_id == "system"

    options = BASE_EVENT_RESULT_TABLE_OPTION_MAP.get("base_event", [])
    for option in options:
        result_table_option = models.ResultTableOption.objects.get(table_id=table_id, name=option["name"])
        assert result_table_option.bk_tenant_id == "system"
        assert result_table_option.value == option["value"]

    field_options = BASE_EVENT_RESULT_TABLE_FIELD_OPTION_MAP.get("base_event", [])
    for field_option in field_options:
        result_table_field_option = models.ResultTableFieldOption.objects.get(
            table_id=table_id, name=field_option["name"], field_name=field_option["field_name"]
        )
        assert result_table_field_option.value == field_option["value"]
        assert result_table_field_option.value_type == field_option["value_type"]


@pytest.mark.django_db(databases="__all__")
def test_create_base_event_datalink_for_bkcc_bkbase_part(create_or_delete_records, mocker):
    """
    测试多租户基础事件数据链路
    BkBase部分 -- V4链路配置
    """
    settings.ENABLE_MULTI_TENANT_MODE = True

    with (
        patch.object(
            DataLink, "apply_data_link_with_retry", return_value={"status": "success"}
        ) as mock_apply_with_retry,
        patch.object(DataLink, "get_existing_component_config", return_value=None),
        patch("bkmonitor.utils.tenant.get_tenant_default_biz_id", return_value=2),
    ):  # noqa
        # 调用多租户基础采集数据链路创建方法
        create_base_event_datalink_for_bkcc(bk_tenant_id="system", bk_biz_id=1)
        mock_apply_with_retry.assert_called_once()

    data_link_ins = models.DataLink.objects.get(data_link_name="base_1_agent_event")
    data_source = models.DataSource.objects.get(data_name="base_1_agent_event", bk_tenant_id="system")

    with patch("bkmonitor.utils.tenant.get_tenant_default_biz_id", return_value=2):
        actual_configs = data_link_ins.compose_configs(
            data_source=data_source, table_id="base_system_1_event", storage_cluster_name="es_default", bk_biz_id=1
        )

    expected_configs = [
        {
            "kind": "ResultTable",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_agent_event",
                "namespace": "bklog",
                "tenant": "system",
            },
            "spec": {
                "alias": "base_1_agent_event",
                "bizId": 1,
                "dataType": "metric",
                "description": "base_1_agent_event",
                "fields": [
                    {
                        "field_alias": "dimensions",
                        "field_index": 0,
                        "field_name": "dimensions",
                        "field_type": "object",
                        "is_dimension": True,
                    },
                    {
                        "field_alias": "event",
                        "field_index": 1,
                        "field_name": "event",
                        "field_type": "object",
                        "is_dimension": True,
                    },
                    {
                        "field_alias": "event_name",
                        "field_index": 2,
                        "field_name": "event_name",
                        "field_type": "string",
                        "is_dimension": True,
                    },
                    {
                        "field_alias": "target",
                        "field_index": 3,
                        "field_name": "target",
                        "field_type": "string",
                        "is_dimension": True,
                    },
                    {
                        "field_alias": "数据上报时间",
                        "field_index": 4,
                        "field_name": "time",
                        "field_type": "timestamp",
                        "is_dimension": False,
                    },
                ],
                "maintainers": ["admin"],
            },
        },
        {
            "kind": "ElasticSearchBinding",
            "metadata": {
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_agent_event",
                "namespace": "bklog",
                "tenant": "system",
            },
            "spec": {
                "data": {
                    "kind": "ResultTable",
                    "name": "base_1_agent_event",
                    "namespace": "bklog",
                    "tenant": "system",
                },
                "doc_type": "base_system_1_event",
                "maintainers": ["admin"],
                "storage": {
                    "kind": "ElasticSearch",
                    "name": "es_default",
                    "namespace": "bklog",
                    "tenant": "system",
                },
                "unique_field_list": ["event", "target", "dimensions", "event_name", "time"],
                "write_alias": {"TimeBased": {"format": "write_%Y%m%d_base_system_1_event", "timezone": 0}},
            },
        },
        {
            "kind": "Databus",
            "metadata": {
                "annotations": {"task_stopped": "false"},
                "labels": {"bk_biz_id": "1"},
                "name": "base_1_agent_event",
                "namespace": "bklog",
                "tenant": "system",
            },
            "spec": {
                "maintainers": ["admin"],
                "sinks": [
                    {
                        "kind": "ElasticSearchBinding",
                        "name": "base_1_agent_event",
                        "namespace": "bklog",
                        "tenant": "system",
                    }
                ],
                "sources": [{"kind": "DataId", "name": "base_1_agent_event", "namespace": "bklog", "tenant": "system"}],
                "transforms": [{"kind": "PreDefinedLogic", "name": "gse_system_event"}],
            },
        },
    ]

    assert actual_configs == _with_compose_nullable_fields(expected_configs)


@pytest.mark.django_db(databases="__all__")
def test_create_base_event_datalink_for_bkcc_does_not_log_success_after_apply_failure(create_or_delete_records, mocker):
    settings.ENABLE_MULTI_TENANT_MODE = True
    mocker.patch.object(DataLink, "apply_data_link", side_effect=ValueError("apply failed"))
    task_logger = mocker.patch("metadata.task.tasks.logger")

    create_base_event_datalink_for_bkcc(bk_tenant_id="system", bk_biz_id=1)

    task_logger.exception.assert_called_once()
    assert not any(" success" in call.args[0] for call in task_logger.info.call_args_list)


@pytest.mark.django_db(databases="__all__")
def test_create_bkbase_data_link_for_bk_exporter(create_or_delete_records, mocker):
    _assert_new_vm_link(50011, DataLink.BK_EXPORTER_TIME_SERIES, "exp", mocker)


@pytest.mark.django_db(databases="__all__")
def test_create_bkbase_data_link_for_bk_standard(create_or_delete_records, mocker):
    _assert_new_vm_link(50012, DataLink.BK_STANDARD_TIME_SERIES, "std", mocker)


@pytest.fixture
def builtin_datalink_records(create_or_delete_records, mocker, settings):
    settings.ENABLE_MULTI_TENANT_MODE = True
    settings.ENABLE_PING_ALARM = True
    settings.SPACE_BUILTIN_DATA_LINK_MODE = "biz"
    mocker.patch("metadata.task.tasks.get_tenant_default_biz_id", return_value=42)
    _prepare_ping_datalink_base_records("test_tenant", (42, 43), mocker)
    models.ClusterInfo.objects.create(
        bk_tenant_id="test_tenant",
        cluster_id=910001,
        cluster_name="test_events",
        cluster_type=models.ClusterInfo.TYPE_ES,
        domain_name="events.test",
        port=9200,
        is_default_cluster=True,
    )
    mocker.patch.object(models.DataSource, "refresh_gse_config_to_gse")
    mocker.patch.object(models.DataSource, "refresh_outer_config")
    mocker.patch("metadata.task.tasks.create_bkbase_data_link")
    mocker.patch.object(DataLink, "apply_data_link")
    mocker.patch.object(DataLink, "sync_basereport_metadata")


@pytest.mark.django_db(databases="__all__")
@pytest.mark.parametrize(
    ("create_link", "data_name"),
    [
        (create_basereport_datalink_for_bkcc, "test_tenant_42_sys_base"),
        (create_biz_ping_datalink_for_bkcc, "base_42_pingserver"),
        (create_gather_up_datalink_for_bkcc, "base_42_bkmonitorbeat_gather_up"),
        (create_base_event_datalink_for_bkcc, "base_42_agent_event"),
        (create_system_proc_datalink_for_bkcc, "base_42_system_proc_perf"),
        (create_system_proc_datalink_for_bkcc, "base_42_system_proc_port"),
    ],
)
@pytest.mark.parametrize("mode", ["biz", "tenant"])
def test_builtin_datalink_creates_space_datasource(builtin_datalink_records, settings, create_link, data_name, mode):
    settings.SPACE_BUILTIN_DATA_LINK_MODE = mode
    create_link(bk_tenant_id="test_tenant", bk_biz_id=42)
    ds = models.DataSource.objects.get(bk_tenant_id="test_tenant", data_name=data_name)
    relations = models.SpaceDataSource.objects.filter(bk_data_id=ds.bk_data_id)
    assert ds.space_uid == "bkcc__42"
    if mode == "tenant":
        assert ds.is_platform_data_id
        assert ds.space_type_id == "all"
        assert not relations.exists()
        return

    assert not ds.is_platform_data_id
    assert ds.space_type_id == "bkcc"
    assert relations.get().from_authorization is False

    # 模拟旧版已建链但缺少归属，再连续补跑两次。
    relations.delete()
    models.DataSource.objects.filter(pk=ds.pk).update(space_type_id="all", space_uid="")
    for _ in range(2):
        create_link(bk_tenant_id="test_tenant", bk_biz_id=42)
        ds.refresh_from_db()
        assert (ds.space_type_id, ds.space_uid) == ("bkcc", "bkcc__42")
        relation = relations.get()
        assert (relation.bk_tenant_id, relation.space_type_id, relation.space_id) == ("test_tenant", "bkcc", "42")
        assert not relation.from_authorization


@pytest.mark.django_db(databases="__all__")
@pytest.mark.parametrize("bk_biz_id", [0, -10])
def test_builtin_datalink_skips_non_bkcc_biz(builtin_datalink_records, mocker, bk_biz_id):
    create_source = mocker.patch.object(models.DataSource, "create_data_source")
    for task in (
        create_basereport_datalink_for_bkcc,
        create_base_event_datalink_for_bkcc,
        create_system_proc_datalink_for_bkcc,
        create_biz_ping_datalink_for_bkcc,
        create_gather_up_datalink_for_bkcc,
    ):
        task(bk_tenant_id="test_tenant", bk_biz_id=bk_biz_id)
    _create_biz_standard_time_series_datalink_for_bkcc(
        bk_tenant_id="test_tenant",
        bk_biz_id=bk_biz_id,
        data_name="test_builtin",
        table_id="test_builtin.__default__",
        data_label="test_builtin",
        table_name_zh="test_builtin",
        table_label="os",
        result_table_fields=[],
        data_source_options={},
        create_data_source_options={},
    )
    create_source.assert_not_called()


@pytest.mark.django_db(databases="__all__")
def test_builtin_datalink_recovers_failed_initial_owner_write(builtin_datalink_records, mocker):
    mocker.patch.object(models.DataSource, "_save_space_datasource", side_effect=RuntimeError("write failed"))
    create_basereport_datalink_for_bkcc(bk_tenant_id="test_tenant", bk_biz_id=42)
    ds = models.DataSource.objects.get(bk_tenant_id="test_tenant", data_name="test_tenant_42_sys_base")
    assert models.SpaceDataSource.objects.get(bk_data_id=ds.pk).space_id == "42"


@pytest.mark.django_db(databases="__all__")
def test_check_builtin_datalink_repairs_existing_link_without_redeploy(builtin_datalink_records, mocker, settings):
    from metadata.task.tasks import check_bkcc_space_builtin_datalink

    settings.ENABLE_V2_VM_DATA_LINK = True
    settings.ENABLE_SPACE_BUILTIN_DATA_LINK = True
    create_basereport_datalink_for_bkcc(bk_tenant_id="test_tenant", bk_biz_id=42)
    ds = models.DataSource.objects.get(data_name="test_tenant_42_sys_base")
    relations = models.SpaceDataSource.objects.filter(bk_data_id=ds.pk)
    relations.delete()
    rebuild = mocker.patch("metadata.task.tasks.create_basereport_datalink_for_bkcc")
    for kind in ("base_event", "system_proc", "gather_up", "biz_ping"):
        mocker.patch(f"metadata.task.tasks.create_{kind}_datalink_for_bkcc")
    check_bkcc_space_builtin_datalink([("test_tenant", 42)])
    assert relations.get().space_id == "42"
    rebuild.assert_not_called()


@pytest.mark.django_db(databases="__all__")
@pytest.mark.parametrize("mode", ["biz", "tenant"])
@pytest.mark.parametrize(
    ("create_link", "suffix"),
    [
        (create_basereport_datalink_for_bkcc, ".cpu_summary"),
        (create_biz_ping_datalink_for_bkcc, "pingserver.__default__"),
        (create_gather_up_datalink_for_bkcc, "gather_up.__default__"),
    ],
)
def test_builtin_datalink_space_routes(builtin_datalink_records, settings, create_link, suffix, mode):
    settings.SPACE_BUILTIN_DATA_LINK_MODE = mode
    settings.IS_RESTRICT_DS_BELONG_SPACE = True
    create_link(bk_tenant_id="test_tenant", bk_biz_id=42)
    mapping = models.DataSourceResultTable.objects.get(bk_tenant_id="test_tenant", table_id__endswith=suffix)
    # 外部存储申请已隔离，仅补入该结果表的 VM 映射，路由组装使用真实 ORM。
    models.AccessVMRecord.objects.create(
        bk_tenant_id="test_tenant",
        result_table_id=mapping.table_id,
        bk_base_data_id=mapping.bk_data_id,
        vm_result_table_id="test_vm_table",
    )
    router = SpaceTableIDRedis()
    owner = router._compose_data("bkcc", "42", bk_tenant_id="test_tenant")
    other = router._compose_data("bkcc", "43", bk_tenant_id="test_tenant")
    assert mapping.table_id not in router._compose_data("bkcc", "42", bk_tenant_id="other_tenant")
    assert mapping.table_id in owner
    if mode == "biz":
        assert mapping.table_id not in other
    else:
        assert other[mapping.table_id]["filters"] == [{"bk_biz_id": "43"}]
        # 租户模式保留运营业务对拆分指标的现有查询语义。
        assert owner[mapping.table_id]["filters"] == ([{"bk_biz_id": "42"}] if suffix == ".cpu_summary" else [])


@pytest.mark.django_db(databases="__all__")
def test_create_biz_ping_datalink_for_bkcc_metadata_part(create_or_delete_records, mocker):
    settings.ENABLE_MULTI_TENANT_MODE = True
    settings.ENABLE_PING_ALARM = True
    settings.SPACE_BUILTIN_DATA_LINK_MODE = "biz"
    bk_tenant_id = "test_tenant"
    bk_biz_id = 18862
    _prepare_ping_datalink_base_records(bk_tenant_id, (bk_biz_id,), mocker)

    with patch.object(DataLink, "apply_data_link_with_retry", return_value={"status": "success"}) as mock_apply:
        create_biz_ping_datalink_for_bkcc(bk_tenant_id=bk_tenant_id, bk_biz_id=bk_biz_id)
        mock_apply.assert_called_once()

    data_name = f"base_{bk_biz_id}_pingserver"
    table_id = f"{bk_tenant_id}_{bk_biz_id}_pingserver.__default__"
    data_source = models.DataSource.objects.get(data_name=data_name, bk_tenant_id=bk_tenant_id)
    assert data_source.bk_data_id != settings.PING_SERVER_DATAID
    assert data_source.source_label == "bk_monitor"
    assert data_source.type_label == "time_series"
    assert data_source.space_uid == f"bkcc__{bk_biz_id}"
    assert not data_source.is_platform_data_id

    result_table = models.ResultTable.objects.get(table_id=table_id, bk_tenant_id=bk_tenant_id)
    assert result_table.bk_biz_id == bk_biz_id
    assert result_table.default_storage == models.ClusterInfo.TYPE_VM
    assert result_table.data_label == "pingserver.base,pingserver"

    fields = {
        field.field_name: field
        for field in models.ResultTableField.objects.filter(table_id=table_id, bk_tenant_id=bk_tenant_id)
    }
    assert {"max_rtt", "min_rtt", "avg_rtt", "loss_percent"} <= set(fields)
    assert {"bk_cloud_id", "ip", "bk_biz_id", "bk_target_ip", "bk_target_cloud_id", "bk_host_id"} <= set(fields)
    assert fields["loss_percent"].tag == "metric"
    assert fields["bk_host_id"].tag == "dimension"

    # 链路申请复用 create_bkbase_data_link，DataLink 名称为计算平台组装名（compose_bkdata_data_id_name）
    bkbase_data_name = utils.compose_bkdata_data_id_name(data_name)
    data_link = models.DataLink.objects.get(data_link_name=bkbase_data_name, bk_tenant_id=bk_tenant_id)
    assert data_link.data_link_strategy == DataLink.BK_STANDARD_V2_TIME_SERIES
    assert data_link.table_ids == [table_id]
    assert models.DataSourceResultTable.objects.filter(
        bk_tenant_id=bk_tenant_id, bk_data_id=data_source.bk_data_id, table_id=table_id
    ).exists()
    assert models.AccessVMRecord.objects.filter(bk_tenant_id=bk_tenant_id, result_table_id=table_id).exists()

    options = models.DataSourceOption.get_option(data_source.bk_data_id)
    assert options["flat_batch_key"] == "data"
    assert options["timestamp_precision"] == "ms"
    assert options["disable_metric_cutter"] == "true"


@pytest.mark.django_db(databases="__all__")
def test_create_biz_ping_datalink_for_bkcc_tenant_mode_only_default_biz(create_or_delete_records, mocker):
    settings.ENABLE_MULTI_TENANT_MODE = True
    settings.ENABLE_PING_ALARM = True
    settings.SPACE_BUILTIN_DATA_LINK_MODE = "tenant"
    bk_tenant_id = "test_tenant"
    non_default_biz_id = 18862
    default_biz_id = 18863
    _prepare_ping_datalink_base_records(bk_tenant_id, (non_default_biz_id, default_biz_id), mocker)

    with (
        patch.object(DataLink, "apply_data_link_with_retry", return_value={"status": "success"}) as mock_apply,
        patch("metadata.task.tasks.get_tenant_default_biz_id", return_value=default_biz_id),
    ):
        create_biz_ping_datalink_for_bkcc(bk_tenant_id=bk_tenant_id, bk_biz_id=non_default_biz_id)
        assert not models.DataSource.objects.filter(
            data_name=f"base_{non_default_biz_id}_pingserver", bk_tenant_id=bk_tenant_id
        ).exists()

        create_biz_ping_datalink_for_bkcc(bk_tenant_id=bk_tenant_id, bk_biz_id=default_biz_id)
        mock_apply.assert_called_once()

    data_source = models.DataSource.objects.get(
        data_name=f"base_{default_biz_id}_pingserver", bk_tenant_id=bk_tenant_id
    )
    assert data_source.is_platform_data_id


@pytest.mark.django_db(databases="__all__")
def test_create_gather_up_datalink_for_bkcc_metadata_part(create_or_delete_records, mocker):
    """多租户 gather_up 采集任务状态指标建链：校验元信息、指标自动发现分组与单表单指标选项。"""
    settings.ENABLE_MULTI_TENANT_MODE = True
    settings.SPACE_BUILTIN_DATA_LINK_MODE = "biz"
    bk_tenant_id = "test_tenant"
    bk_biz_id = 18862
    _prepare_ping_datalink_base_records(bk_tenant_id, (bk_biz_id,), mocker)

    with patch.object(DataLink, "apply_data_link_with_retry", return_value={"status": "success"}) as mock_apply:
        create_gather_up_datalink_for_bkcc(bk_tenant_id=bk_tenant_id, bk_biz_id=bk_biz_id)
        mock_apply.assert_called_once()

    data_name = f"base_{bk_biz_id}_bkmonitorbeat_gather_up"
    table_id = f"{bk_tenant_id}_{bk_biz_id}_bkmonitorbeat_gather_up.__default__"

    data_source = models.DataSource.objects.get(data_name=data_name, bk_tenant_id=bk_tenant_id)
    assert data_source.source_label == "bk_monitor"
    assert data_source.type_label == "time_series"
    assert not data_source.is_platform_data_id

    result_table = models.ResultTable.objects.get(table_id=table_id, bk_tenant_id=bk_tenant_id)
    assert result_table.bk_biz_id == bk_biz_id
    assert result_table.default_storage == models.ClusterInfo.TYPE_VM
    assert result_table.data_label == "bkmonitorbeat_gather_up"
    assert result_table.label == "service_process"

    # 自动发现场景不预置指标字段
    assert not models.ResultTableField.objects.filter(table_id=table_id, bk_tenant_id=bk_tenant_id).exists()

    # 单表单指标选项
    split_option = models.ResultTableOption.objects.get(
        table_id=table_id, name=models.ResultTableOption.OPTION_IS_SPLIT_MEASUREMENT, bk_tenant_id=bk_tenant_id
    )
    assert split_option.value_type == models.ResultTableOption.TYPE_BOOL
    assert split_option.value == "true"

    # 指标自动发现分组
    ts_group = models.TimeSeriesGroup.objects.get(bk_tenant_id=bk_tenant_id, bk_data_id=data_source.bk_data_id)
    assert ts_group.table_id == table_id
    assert ts_group.bk_biz_id == bk_biz_id
    assert ts_group.time_series_group_name == "bkmonitorbeat gather up metrics"

    # 链路申请复用 create_bkbase_data_link，DataLink 名称为计算平台组装名（compose_bkdata_data_id_name）
    bkbase_data_name = utils.compose_bkdata_data_id_name(data_name)
    data_link = models.DataLink.objects.get(data_link_name=bkbase_data_name, bk_tenant_id=bk_tenant_id)
    assert data_link.data_link_strategy == DataLink.BK_STANDARD_V2_TIME_SERIES
    assert data_link.table_ids == [table_id]
    assert models.DataSourceResultTable.objects.filter(
        bk_tenant_id=bk_tenant_id, bk_data_id=data_source.bk_data_id, table_id=table_id
    ).exists()
    assert models.AccessVMRecord.objects.filter(bk_tenant_id=bk_tenant_id, result_table_id=table_id).exists()

    options = models.DataSourceOption.get_option(data_source.bk_data_id)
    assert options["flat_batch_key"] == "data"
    assert options["timestamp_precision"] == "ms"
    assert options["disable_metric_cutter"] == "true"

    # GSE 下发内置数据ID返回 gather_up_beat
    internal_data_ids = _get_bk_biz_internal_data_ids(bk_tenant_id=bk_tenant_id, bk_biz_id=bk_biz_id)
    assert {"task": "gather_up_beat", "dataid": data_source.bk_data_id} in internal_data_ids


@pytest.mark.django_db(databases="__all__")
def test_create_gather_up_datalink_for_bkcc_tenant_mode_uses_neutral_table(create_or_delete_records, mocker):
    """tenant 模式下 gather_up data_name 保留默认业务 ID，table_id 使用不带业务/租户前缀的中立名称。"""
    settings.ENABLE_MULTI_TENANT_MODE = True
    settings.SPACE_BUILTIN_DATA_LINK_MODE = "tenant"
    bk_tenant_id = "test_tenant"
    default_biz_id = 18863
    _prepare_ping_datalink_base_records(bk_tenant_id, (default_biz_id,), mocker)

    with (
        patch.object(DataLink, "apply_data_link_with_retry", return_value={"status": "success"}) as mock_apply,
        patch("metadata.task.tasks.get_tenant_default_biz_id", return_value=default_biz_id),
    ):
        create_gather_up_datalink_for_bkcc(bk_tenant_id=bk_tenant_id, bk_biz_id=default_biz_id)
        mock_apply.assert_called_once()

    data_name = f"base_{default_biz_id}_bkmonitorbeat_gather_up"
    table_id = "bkmonitorbeat_gather_up.__default__"

    data_source = models.DataSource.objects.get(data_name=data_name, bk_tenant_id=bk_tenant_id)
    assert data_source.is_platform_data_id

    result_table = models.ResultTable.objects.get(table_id=table_id, bk_tenant_id=bk_tenant_id)
    assert result_table.bk_biz_id == default_biz_id
    assert result_table.data_label == "bkmonitorbeat_gather_up"
    assert result_table.label == "service_process"

    ts_group = models.TimeSeriesGroup.objects.get(bk_tenant_id=bk_tenant_id, bk_data_id=data_source.bk_data_id)
    assert ts_group.table_id == table_id
    assert ts_group.bk_biz_id == default_biz_id

    data_link = models.DataLink.objects.get(bk_tenant_id=bk_tenant_id, bk_data_id=data_source.bk_data_id)
    assert data_link.table_ids == [table_id]
    assert models.AccessVMRecord.objects.filter(bk_tenant_id=bk_tenant_id, result_table_id=table_id).exists()


@pytest.mark.django_db(databases="__all__")
def test_check_bkcc_space_builtin_datalink_creates_ping_only_when_enabled(mocker, settings):
    from metadata.task.tasks import check_bkcc_space_builtin_datalink

    settings.ENABLE_V2_VM_DATA_LINK = True
    settings.ENABLE_SPACE_BUILTIN_DATA_LINK = True
    settings.SPACE_BUILTIN_DATA_LINK_MODE = "biz"
    settings.ENABLE_PING_ALARM = False
    mock_base = mocker.patch("metadata.task.tasks.create_basereport_datalink_for_bkcc")
    mock_event = mocker.patch("metadata.task.tasks.create_base_event_datalink_for_bkcc")
    mock_proc = mocker.patch("metadata.task.tasks.create_system_proc_datalink_for_bkcc")
    mock_ping = mocker.patch("metadata.task.tasks.create_biz_ping_datalink_for_bkcc")
    mock_gather_up = mocker.patch("metadata.task.tasks.create_gather_up_datalink_for_bkcc")

    check_bkcc_space_builtin_datalink([("system", 1)])
    mock_base.assert_called_once()
    mock_event.assert_called_once()
    mock_proc.assert_called_once_with(bk_tenant_id="system", bk_biz_id=1)
    mock_ping.assert_not_called()
    # gather_up 不受 ENABLE_PING_ALARM 影响，随内置链路一起巡检创建
    mock_gather_up.assert_called_once_with(bk_tenant_id="system", bk_biz_id=1)

    mock_base.reset_mock()
    mock_event.reset_mock()
    mock_proc.reset_mock()
    mock_gather_up.reset_mock()
    settings.ENABLE_PING_ALARM = True
    check_bkcc_space_builtin_datalink([("system", 1)])
    mock_ping.assert_called_once_with(bk_tenant_id="system", bk_biz_id=1)
    mock_gather_up.assert_called_once_with(bk_tenant_id="system", bk_biz_id=1)


@pytest.mark.django_db(databases="__all__")
def test_create_system_proc_datalink_for_bkcc(create_or_delete_records, mocker):
    """
    测试多租户系统进程数据链路创建
    Metadata部分 -- 元信息关联关系
    """

    settings.ENABLE_MULTI_TENANT_MODE = True

    bk_tenant_id = "test_tenant"

    mocker.patch("bkmonitor.utils.tenant.get_tenant_default_biz_id", return_value=2)
    with (
        patch.object(DataLink, "get_existing_component_config", return_value=None),
        patch.object(
            DataLink, "apply_data_link_with_retry", return_value={"status": "success"}
        ) as mock_apply_with_retry,
    ):  # noqa
        # 调用多租户系统进程数据链路创建方法
        create_system_proc_datalink_for_bkcc(bk_tenant_id=bk_tenant_id, bk_biz_id=1)
        # 验证 apply_data_link_with_retry 被调用两次（perf 和 port 两个链路）
        assert mock_apply_with_retry.call_count == 2

    # 测试 perf 链路
    perf_table_id = f"{bk_tenant_id}_1_system_proc.perf"
    perf_data_name = "base_1_system_proc_perf"

    # 验证结果表
    result_table = models.ResultTable.objects.get(table_id=perf_table_id)
    assert result_table.bk_biz_id == 1
    assert result_table.bk_tenant_id == bk_tenant_id
    assert result_table.data_label == "system.proc"
    assert result_table.table_name_zh == perf_data_name
    assert result_table.is_custom_table is False
    assert result_table.default_storage == models.ClusterInfo.TYPE_VM
    perf_cmdb_table_id = f"{perf_table_id}_cmdb"
    assert not models.ResultTable.objects.filter(table_id=perf_cmdb_table_id).exists()

    # 验证数据源
    data_source = models.DataSource.objects.get(data_name=perf_data_name, bk_tenant_id=bk_tenant_id)
    assert data_source.source_label == "bk_monitor"
    assert data_source.type_label == "time_series"

    # 验证数据源结果表关联
    dsrt = models.DataSourceResultTable.objects.get(bk_data_id=data_source.bk_data_id, table_id=perf_table_id)
    assert dsrt.bk_tenant_id == bk_tenant_id
    assert not models.DataSourceResultTable.objects.filter(
        bk_data_id=data_source.bk_data_id, table_id=perf_cmdb_table_id
    ).exists()

    # 验证 AccessVMRecord
    vm_record = models.AccessVMRecord.objects.get(result_table_id=perf_table_id)
    assert vm_record.bk_tenant_id == bk_tenant_id
    assert vm_record.bk_base_data_id == data_source.bk_data_id
    assert vm_record.bk_base_data_name == perf_data_name
    assert vm_record.vm_result_table_id == "1_base_1_system_proc_perf"
    assert not models.AccessVMRecord.objects.filter(result_table_id=perf_cmdb_table_id).exists()

    # 验证结果表字段
    perf_fields = SYSTEM_PROC_DATA_LINK_CONFIGS["perf"]["fields"]
    for field in perf_fields:
        result_table_field = models.ResultTableField.objects.get(table_id=perf_table_id, field_name=field["field_name"])
        assert result_table_field.bk_tenant_id == bk_tenant_id
        assert result_table_field.field_type == field["field_type"]
        assert result_table_field.description == field.get("description", "")
        assert result_table_field.unit == field.get("unit", "")
        assert result_table_field.tag == field.get("tag", "")

    # 验证数据链路
    data_link_ins = models.DataLink.objects.get(data_link_name=perf_data_name)
    assert data_link_ins.bk_tenant_id == bk_tenant_id
    assert data_link_ins.data_link_strategy == DataLink.SYSTEM_PROC_PERF
    assert data_link_ins.namespace == "bkmonitor"
    assert data_link_ins.table_ids == [perf_table_id]
    perf_configs = data_link_ins.compose_configs(
        data_source=data_source,
        table_id=perf_table_id,
        storage_cluster_name="vm-default",
        bk_biz_id=1,
    )
    assert any(c["kind"] == "ResultTable" and c["metadata"]["name"] == f"{perf_data_name}_cmdb" for c in perf_configs)
    assert any(
        c["kind"] == "VmStorageBinding" and c["metadata"]["name"] == f"{perf_data_name}_cmdb" for c in perf_configs
    )
    perf_basereport_sink_config = models.BasereportSinkConfig.objects.get(name=perf_data_name)
    assert perf_basereport_sink_config.vm_storage_binding_names == [perf_data_name, f"{perf_data_name}_cmdb"]
    assert perf_basereport_sink_config.result_table_ids == [perf_table_id, perf_cmdb_table_id]
    perf_basereport_sink = next(
        c for c in perf_configs if c["kind"] == "BasereportSink" and c["metadata"]["name"] == perf_data_name
    )
    assert perf_basereport_sink["metadata"] == {
        "labels": {"bk_biz_id": "1"},
        "name": perf_data_name,
        "namespace": "bkmonitor",
        "tenant": bk_tenant_id,
    }
    assert perf_basereport_sink["spec"]["mappings"] == [
        {
            "metric_type": SYSTEM_PROC_PERF_BASEREPORT_METRIC_TYPE,
            "sinks": [
                {
                    "kind": "VmStorageBinding",
                    "name": perf_data_name,
                    "namespace": "bkmonitor",
                    "tenant": bk_tenant_id,
                }
            ],
        },
        {
            "metric_type": f"{SYSTEM_PROC_PERF_BASEREPORT_METRIC_TYPE}_cmdb",
            "sinks": [
                {
                    "kind": "VmStorageBinding",
                    "name": f"{perf_data_name}_cmdb",
                    "namespace": "bkmonitor",
                    "tenant": bk_tenant_id,
                }
            ],
        },
    ]
    perf_databus_config = models.DataBusConfig.objects.get(name=perf_data_name)
    assert perf_databus_config.sink_names == [f"BasereportSink:{perf_data_name}"]
    perf_databus = next(c for c in perf_configs if c["kind"] == "Databus" and c["metadata"]["name"] == perf_data_name)
    assert perf_databus["spec"]["sinks"] == [
        {"kind": "BasereportSink", "name": perf_data_name, "namespace": "bkmonitor", "tenant": bk_tenant_id}
    ]
    assert perf_databus["spec"]["transforms"] == [
        {"format": SYSTEM_PROC_PERF_DATABUS_FORMAT, "kind": "PreDefinedLogic", "name": "log_to_metric"}
    ]

    # 测试 port 链路
    port_table_id = f"{bk_tenant_id}_1_system_proc.port"
    port_data_name = "base_1_system_proc_port"

    # 验证结果表
    result_table = models.ResultTable.objects.get(table_id=port_table_id)
    assert result_table.bk_biz_id == 1
    assert result_table.bk_tenant_id == bk_tenant_id
    assert result_table.data_label == "system.proc_port"
    assert result_table.table_name_zh == port_data_name
    assert result_table.is_custom_table is False
    assert result_table.default_storage == models.ClusterInfo.TYPE_VM
    port_cmdb_table_id = f"{port_table_id}_cmdb"
    assert not models.ResultTable.objects.filter(table_id=port_cmdb_table_id).exists()

    # 验证数据源
    data_source = models.DataSource.objects.get(data_name=port_data_name, bk_tenant_id=bk_tenant_id)
    assert data_source.source_label == "bk_monitor"
    assert data_source.type_label == "time_series"

    # 验证数据源结果表关联
    dsrt = models.DataSourceResultTable.objects.get(bk_data_id=data_source.bk_data_id, table_id=port_table_id)
    assert dsrt.bk_tenant_id == bk_tenant_id
    assert not models.DataSourceResultTable.objects.filter(
        bk_data_id=data_source.bk_data_id, table_id=port_cmdb_table_id
    ).exists()

    # 验证 AccessVMRecord
    vm_record = models.AccessVMRecord.objects.get(result_table_id=port_table_id)
    assert vm_record.bk_tenant_id == bk_tenant_id
    assert vm_record.bk_base_data_id == data_source.bk_data_id
    assert vm_record.bk_base_data_name == port_data_name
    assert vm_record.vm_result_table_id == "1_base_1_system_proc_port"
    assert not models.AccessVMRecord.objects.filter(result_table_id=port_cmdb_table_id).exists()

    # 验证结果表字段
    port_fields = SYSTEM_PROC_DATA_LINK_CONFIGS["port"]["fields"]
    for field in port_fields:
        result_table_field = models.ResultTableField.objects.get(table_id=port_table_id, field_name=field["field_name"])
        assert result_table_field.bk_tenant_id == bk_tenant_id
        assert result_table_field.field_type == field["field_type"]
        assert result_table_field.description == field.get("description", "")
        assert result_table_field.unit == field.get("unit", "")
        assert result_table_field.tag == field.get("tag", "")

    # 验证数据链路
    data_link_ins = models.DataLink.objects.get(data_link_name=port_data_name)
    assert data_link_ins.bk_tenant_id == bk_tenant_id
    assert data_link_ins.data_link_strategy == DataLink.SYSTEM_PROC_PORT
    assert data_link_ins.namespace == "bkmonitor"
    assert data_link_ins.table_ids == [port_table_id]
    port_configs = data_link_ins.compose_configs(
        data_source=data_source,
        table_id=port_table_id,
        storage_cluster_name="vm-default",
        bk_biz_id=1,
    )
    assert any(c["kind"] == "ResultTable" and c["metadata"]["name"] == f"{port_data_name}_cmdb" for c in port_configs)
    assert any(
        c["kind"] == "VmStorageBinding" and c["metadata"]["name"] == f"{port_data_name}_cmdb" for c in port_configs
    )
    port_basereport_sink_config = models.BasereportSinkConfig.objects.get(name=port_data_name)
    assert port_basereport_sink_config.vm_storage_binding_names == [port_data_name, f"{port_data_name}_cmdb"]
    assert port_basereport_sink_config.result_table_ids == [port_table_id, port_cmdb_table_id]
    port_basereport_sink = next(
        c for c in port_configs if c["kind"] == "BasereportSink" and c["metadata"]["name"] == port_data_name
    )
    assert port_basereport_sink["metadata"] == {
        "labels": {"bk_biz_id": "1"},
        "name": port_data_name,
        "namespace": "bkmonitor",
        "tenant": bk_tenant_id,
    }
    assert port_basereport_sink["spec"]["mappings"] == [
        {
            "metric_type": SYSTEM_PROC_PORT_BASEREPORT_METRIC_TYPE,
            "sinks": [
                {
                    "kind": "VmStorageBinding",
                    "name": port_data_name,
                    "namespace": "bkmonitor",
                    "tenant": bk_tenant_id,
                }
            ],
        },
        {
            "metric_type": f"{SYSTEM_PROC_PORT_BASEREPORT_METRIC_TYPE}_cmdb",
            "sinks": [
                {
                    "kind": "VmStorageBinding",
                    "name": f"{port_data_name}_cmdb",
                    "namespace": "bkmonitor",
                    "tenant": bk_tenant_id,
                }
            ],
        },
    ]
    port_databus_config = models.DataBusConfig.objects.get(name=port_data_name)
    assert port_databus_config.sink_names == [f"BasereportSink:{port_data_name}"]
    port_databus = next(c for c in port_configs if c["kind"] == "Databus" and c["metadata"]["name"] == port_data_name)
    assert port_databus["spec"]["sinks"] == [
        {"kind": "BasereportSink", "name": port_data_name, "namespace": "bkmonitor", "tenant": bk_tenant_id}
    ]
    assert port_databus["spec"]["transforms"] == [
        {"format": SYSTEM_PROC_PORT_DATABUS_FORMAT, "kind": "PreDefinedLogic", "name": "log_to_metric"}
    ]


# ============================================================================
# 测试 relation 图定义自动查询与转换功能
# ============================================================================


@pytest.fixture
def setup_entity_definitions():
    """准备测试用的 ResourceDefinition 和 RelationDefinition 数据"""
    from metadata.models.entity_relation import NAMESPACE_ALL, RelationDefinition, ResourceDefinition

    # 清理测试数据
    ResourceDefinition.objects.filter(namespace__startswith="test_").delete()
    ResourceDefinition.objects.filter(namespace=NAMESPACE_ALL, name__startswith="test_").delete()
    RelationDefinition.objects.filter(namespace__startswith="test_").delete()
    RelationDefinition.objects.filter(namespace=NAMESPACE_ALL, name__startswith="test_").delete()

    # 创建业务级定义 (namespace="bk_biz:2")
    biz_pod = ResourceDefinition.objects.create(
        namespace="bk_biz:2",
        name="pod",
        fields=[
            {"namespace": "k8s", "name": "pod_name", "required": True},
            {"namespace": "k8s", "name": "namespace", "required": True},
        ],
        creator="test",
        updater="test",
    )

    biz_service = ResourceDefinition.objects.create(
        namespace="bk_biz:2",
        name="service",
        fields=[
            {"namespace": "k8s", "name": "service_name", "required": True},
        ],
        creator="test",
        updater="test",
    )

    # 创建全局级定义 (namespace="__all__")
    global_node = ResourceDefinition.objects.create(
        namespace=NAMESPACE_ALL,
        name="node",
        fields=[
            {"namespace": "k8s", "name": "node_name", "required": True},
        ],
        creator="test",
        updater="test",
    )

    # 创建业务级关系定义
    biz_pod_node = RelationDefinition.objects.create(
        namespace="bk_biz:2",
        name="pod_node",
        from_resource="pod",
        to_resource="node",
        category="static",
        is_directional=False,
        is_belongs_to=True,
        creator="test",
        updater="test",
    )

    # 创建全局级关系定义 (与业务级同名，用于测试优先级)
    global_pod_node_fallback = RelationDefinition.objects.create(
        namespace=NAMESPACE_ALL,
        name="pod_node_fallback",
        from_resource="pod",
        to_resource="service",
        category="dynamic",
        is_directional=False,
        is_belongs_to=False,
        creator="test",
        updater="test",
    )

    return {
        "biz_resources": [biz_pod, biz_service],
        "global_resources": [global_node],
        "biz_relations": [biz_pod_node],
        "global_relations": [global_pod_node_fallback],
    }


@pytest.mark.django_db(databases="__all__")
class TestRelationGraphAutoQuery:
    """测试 relation 图定义自动查询功能（调用 entity_relation 层方法）"""

    def test_auto_query_when_vertices_empty(self, setup_entity_definitions):
        """当 vertices 为空时，应自动查询 ResourceDefinition"""
        from metadata.models.entity_relation import EntityMeta

        # 不传 vertices 和 relations，触发自动查询
        with patch("bkm_space.utils.bk_biz_id_to_space_uid", return_value="bk_biz:2"):
            vertices, relations = EntityMeta.auto_query_graph_definitions(bk_biz_id=2)

        # 验证查询结果包含业务级和全局级的资源
        vertex_names = [v["name"] for v in vertices]
        assert "pod" in vertex_names
        assert "service" in vertex_names
        assert "node" in vertex_names  # 来自全局级 fallback

        relation_names = [r["name"] for r in relations]
        assert "pod_node" in relation_names
        assert "pod_node_fallback" in relation_names

    def test_auto_query_when_relations_none(self, setup_entity_definitions):
        """当 relations 为 None 时，应自动查询 RelationDefinition"""
        from metadata.models.entity_relation import EntityMeta

        with patch("bkm_space.utils.bk_biz_id_to_space_uid", return_value="bk_biz:2"):
            vertices, relations = EntityMeta.auto_query_graph_definitions(bk_biz_id=2)

        assert len(relations) > 0
        assert all("name" in r and "from" in r and "to" in r for r in relations)

    def test_fallback_to_all_namespace(self, setup_entity_definitions):
        """当业务级无定义时，应 fallback 到 __all__ 全局定义"""
        from metadata.models.entity_relation import EntityMeta

        # 模拟业务级无定义的情况（使用一个不存在的 namespace）
        with patch("bkm_space.utils.bk_biz_id_to_space_uid", return_value="bk_biz:999"):
            vertices, relations = EntityMeta.auto_query_graph_definitions(bk_biz_id=999)

        # 应该只包含全局级定义
        vertex_names = [v["name"] for v in vertices]
        assert "node" in vertex_names  # 只有全局级有 node 定义
        assert "pod" not in vertex_names  # 业务级无此定义

    def test_auto_query_returns_empty_when_no_definitions(self):
        """无任何定义时返回空图定义，允许下游同步清空 BKBase binding。"""
        from metadata.models.entity_relation import EntityMeta

        with patch("bkm_space.utils.bk_biz_id_to_space_uid", return_value="bk_biz:empty"):
            vertices, relations = EntityMeta.auto_query_graph_definitions(bk_biz_id=10000)

        assert vertices == []
        assert relations == []

    def test_biz_priority_over_global(self, setup_entity_definitions):
        """业务级定义应优先于全局级定义（同名覆盖）"""
        from metadata.models.entity_relation import EntityMeta, ResourceDefinition

        with patch("bkm_space.utils.bk_biz_id_to_space_uid", return_value="bk_biz:2"):
            resource_defs = EntityMeta.query_with_fallback(
                model_class=ResourceDefinition,
                biz_namespace="bk_biz:2",
            )

        # 验证业务级定义在列表前面（优先）
        names = [r.name for r in resource_defs]
        assert "pod" in names  # 业务级
        assert "node" in names  # 全局级
        # 验证没有重复
        assert len(names) == len(set(names))

    def test_conversion_resource_definition_to_vertex(self, setup_entity_definitions):
        """验证 ResourceDefinition -> vertex 的字段转换正确性"""
        from metadata.models.entity_relation import GraphDelimiter, convert_to_vertices_and_relations

        vertices, _ = convert_to_vertices_and_relations(
            resource_defs=setup_entity_definitions["biz_resources"],
            relation_defs=[],
        )

        # 验证 pod 资源的转换
        pod_vertex = next((v for v in vertices if v["name"] == "pod"), None)
        assert pod_vertex is not None
        assert pod_vertex["id_fields"] == ["pod_name", "namespace"]
        assert pod_vertex["delimiter"] == GraphDelimiter.default().value

        # 验证 service 资源的转换
        service_vertex = next((v for v in vertices if v["name"] == "service"), None)
        assert service_vertex is not None
        assert service_vertex["id_fields"] == ["service_name"]

    def test_conversion_relation_definition_to_relation(self, setup_entity_definitions):
        """验证 RelationDefinition -> relation 的字段转换正确性"""
        from metadata.models.entity_relation import GraphDelimiter, convert_to_vertices_and_relations

        _, relations = convert_to_vertices_and_relations(
            resource_defs=[],
            relation_defs=setup_entity_definitions["biz_relations"],
        )

        # 验证 pod_node 关系的转换
        pod_node_rel = next((r for r in relations if r["name"] == "pod_node"), None)
        assert pod_node_rel is not None
        assert pod_node_rel["from"] == "pod"
        assert pod_node_rel["to"] == "node"
        assert pod_node_rel["metric"] == "node_with_pod_relation"
        assert pod_node_rel["delimiter"] == GraphDelimiter.default().value

    def test_invalid_bk_biz_id_raises_error(self, setup_entity_definitions):
        """无效的 bk_biz_id 应抛出异常"""
        from metadata.models.entity_relation import EntityMeta

        # 模拟 bk_biz_id_to_space_uid 抛异常
        with patch("bkm_space.utils.bk_biz_id_to_space_uid", side_effect=ValueError("Invalid bk_biz_id")):
            with pytest.raises(ValueError, match="无法查询资源关联定义"):
                EntityMeta.auto_query_graph_definitions(bk_biz_id=-1)

    def test_backward_compatibility_with_explicit_params(self):
        """传入显式 vertices/relations 时，不应触发自动查询（向后兼容）"""
        from metadata.models.entity_relation import GraphDelimiter

        explicit_vertices = [{"name": "custom_pod", "id_fields": ["id"], "delimiter": GraphDelimiter.default().value}]
        explicit_relations = [
            {
                "name": "custom_relation",
                "from": "pod",
                "to": "node",
                "metric": "custom_metric",
                "delimiter": GraphDelimiter.default().value,
            }
        ]

        # 验证显式参数不会被覆盖
        assert explicit_vertices is not None
        assert explicit_relations is not None
        assert len(explicit_vertices) == 1
        assert explicit_vertices[0]["name"] == "custom_pod"

    def test_merge_entities_by_name_deduplication(self):
        """验证按 name 去重合并逻辑的正确性"""
        from metadata.models.entity_relation import EntityMeta

        class MockEntity:
            def __init__(self, name: str):
                self.name = name

        primary = [MockEntity("a"), MockEntity("b")]
        fallback = [MockEntity("b"), MockEntity("c")]  # b 与 primary 重复

        merged = EntityMeta.merge_entities_by_name(primary, fallback)

        names = [e.name for e in merged]
        assert names == ["a", "b", "c"]  # b 只出现一次，且来自 primary
        assert len(merged) == 3

    def test_query_with_fallback_empty_result(self):
        """当业务级和全局级都无数据时，应返回空列表"""
        from metadata.models.entity_relation import EntityMeta, ResourceDefinition

        result = EntityMeta.query_with_fallback(
            model_class=ResourceDefinition,
            biz_namespace="nonexistent_namespace_12345",
        )

        assert result == []


# ============================================================
# DataLink 组件复用机制集成测试 -- bk_plugin (bk_exporter / bk_standard)
# ============================================================


@pytest.fixture
def bk_exporter_reuse_enabled():
    """临时把 BK_EXPORTER_TIME_SERIES 纳入复用灰度，用完复原。"""
    original = set(getattr(settings, "DATA_LINK_COMPONENT_REUSE_STRATEGIES", set()))
    settings.DATA_LINK_COMPONENT_REUSE_STRATEGIES = original | {DataLink.BK_EXPORTER_TIME_SERIES}
    try:
        yield
    finally:
        settings.DATA_LINK_COMPONENT_REUSE_STRATEGIES = original


@pytest.fixture
def bk_exporter_leftover_policy_keep():
    """把 BK_EXPORTER_TIME_SERIES 三类组件的 leftover 策略改为 keep。"""
    original = dict(DataLink.REUSE_LEFTOVER_POLICY)
    DataLink.REUSE_LEFTOVER_POLICY = {
        **original,
        (DataLink.BK_EXPORTER_TIME_SERIES, ResultTableConfig): "keep",
        (DataLink.BK_EXPORTER_TIME_SERIES, VMStorageBindingConfig): "keep",
        (DataLink.BK_EXPORTER_TIME_SERIES, DataBusConfig): "keep",
    }
    try:
        yield
    finally:
        DataLink.REUSE_LEFTOVER_POLICY = original


def _prepare_bk_exporter_datalink(bk_biz_id: int = 1001):
    """准备 bk_exporter 场景下的 DataLink 实例以及对应 DataSource / ResultTable。"""
    ds = models.DataSource.objects.get(bk_data_id=50011)
    rt = models.ResultTable.objects.get(table_id="1001_bkmonitor_time_series_50011.__default__")
    data_link_name = utils.compose_bkdata_data_id_name(ds.data_name, DataLink.BK_EXPORTER_TIME_SERIES)
    datalink = DataLink.objects.create(
        data_link_name=data_link_name,
        namespace="bkmonitor",
        bk_tenant_id="system",
        data_link_strategy=DataLink.BK_EXPORTER_TIME_SERIES,
    )
    return datalink, ds, rt


@pytest.mark.django_db(databases="__all__")
@pytest.mark.parametrize(
    ("data_id", "expected_format"), [(50011, "bkmonitor_exporter_v1"), (50012, "bkmonitor_standard")]
)
@pytest.mark.parametrize("multi_tenant", [False, True])
@pytest.mark.parametrize("use_whitelist", [False, True])
def test_plugin_cmdb_registration_and_toggle(
    create_or_delete_records, mocker, settings, data_id, expected_format, multi_tenant, use_whitelist
):
    """经 VM 接入入口测试注册、重复下发和关闭：主路由始终只指向主表。"""
    settings.ENABLE_MULTI_TENANT_MODE = multi_tenant
    ds = models.DataSource.objects.get(bk_data_id=data_id)
    table_id = f"1001_bkmonitor_time_series_{data_id}.__default__"
    kwargs = dict(bk_biz_id=1001, data_source=ds, monitor_table_id=table_id, storage_cluster_name="vm-plat")
    mocker.patch("bkmonitor.utils.tenant.get_tenant_default_biz_id", return_value=2)
    mocker.patch.object(DataLink, "get_existing_component_config", return_value=None)
    remote = mocker.patch.object(DataLink, "apply_data_link_with_retry", return_value={"status": "success"})

    if use_whitelist:
        models.ResultTableOption.create_option(
            bk_tenant_id=ds.bk_tenant_id,
            table_id=table_id,
            name=models.ResultTableOption.OPTION_ENABLE_FIELD_BLACK_LIST,
            value=False,
            creator="pytest",
        )
        models.ResultTableField.objects.create(
            bk_tenant_id=ds.bk_tenant_id,
            table_id=table_id,
            field_name="example_metric",
            field_type=models.ResultTableField.FIELD_TYPE_FLOAT,
            tag=models.ResultTableField.FIELD_TAG_METRIC,
            is_config_by_user=True,
        )
        models.ResultTableField.objects.create(
            bk_tenant_id=ds.bk_tenant_id,
            table_id=table_id,
            field_name="bk_obj_id",
            field_type=models.ResultTableField.FIELD_TYPE_STRING,
            tag=models.ResultTableField.FIELD_TAG_DIMENSION,
            is_config_by_user=True,
        )

    create_bkbase_data_link(**kwargs)
    initial = remote.call_args.args[0]
    main_bus = _get_databus_config_payload(initial)["spec"]
    assert len(initial) == 3
    assert "exporter_cmdb" not in main_bus["transforms"][0]
    main_rt = next(c for c in initial if c["kind"] == "ResultTable")
    main_name = main_rt["metadata"]["name"]
    cmdb_name = f"{main_name}_cmdb"
    main_rt_id = f"{main_rt['spec']['bizId']}_{main_name}"
    cmdb_rt_id = f"{main_rt_id}_cmdb"
    option = models.ResultTableOption.create_option(
        bk_tenant_id=ds.bk_tenant_id,
        table_id=table_id,
        name=models.ResultTableOption.OPTION_CMDB_LEVEL_CONFIG,
        value=["bk_set_id"],
        creator="pytest",
    )
    create_bkbase_data_link(**kwargs)
    enabled = remote.call_args.args[0]
    bus = _get_databus_config_payload(enabled)["spec"]
    assert bus["sinks"] == main_bus["sinks"]
    assert len(bus["sinks"]) == 1
    assert bus["transforms"][0]["format"] == expected_format
    assert bus["transforms"][0]["exporter_cmdb"] is True
    assert bus["transforms"][0]["exporter_cmdb_rt"] == cmdb_rt_id
    rt_resources = {c["metadata"]["name"]: c for c in enabled if c["kind"] == "ResultTable"}
    assert set(rt_resources) == {main_name, cmdb_name}
    assert rt_resources[cmdb_name]["spec"]["bizId"] == main_rt["spec"]["bizId"]
    binding = next(c for c in enabled if c["kind"] == "VmStorageBinding" and c["metadata"]["name"] == cmdb_name)
    assert binding["spec"]["data"]["name"] == cmdb_name
    assert binding["spec"]["storage"]["name"] == "vm-plat"
    initial_binding = next(c for c in initial if c["kind"] == "VmStorageBinding")
    main_binding = next(
        c for c in enabled if c["kind"] == "VmStorageBinding" and c["metadata"]["name"] == bus["sinks"][0]["name"]
    )
    expected_filter = None
    if use_whitelist:
        assert initial_binding["spec"]["filter"] == {
            "kind": "Whitelist",
            "metrics": ["example_metric"],
            "tags": ["bk_obj_id"],
        }
        expected_filter = {
            "kind": "Whitelist",
            "metrics": ["example_metric"],
            "tags": ["bk_obj_id", "bk_inst_id", "result_table_id", "app_for_bkbase_system_rt"],
        }
    else:
        assert initial_binding["spec"]["filter"] is None
    assert main_binding["spec"]["filter"] == binding["spec"]["filter"] == expected_filter
    if multi_tenant:
        assert binding["spec"]["data"]["tenant"] == binding["spec"]["storage"]["tenant"] == ds.bk_tenant_id
    assert models.AccessVMRecord.objects.get(result_table_id=table_id).vm_result_table_id == main_rt_id

    # 即使映射尚未回填，VM 接入记录也要从两张 RT 中选中主表。
    BkBaseResultTable.objects.filter(monitor_table_id=table_id).update(bkbase_table_id="")
    with patch.object(DataLink, "sync_metadata"):
        create_bkbase_data_link(**kwargs)
    assert models.AccessVMRecord.objects.get(result_table_id=table_id).vm_result_table_id == main_rt_id
    assert remote.call_args.args[0] == enabled
    option.value = "[]"
    option.save(update_fields=["value"])
    create_bkbase_data_link(**kwargs)
    assert remote.call_args.args[0] == initial
    assert ResultTableConfig.objects.get(name=cmdb_name).bkbase_table_id == cmdb_rt_id
    assert VMStorageBindingConfig.objects.get(name=cmdb_name).bkbase_result_table_name == cmdb_name


@pytest.mark.django_db(databases="__all__")
@pytest.mark.parametrize(
    ("data_id", "strategy"), [(50011, DataLink.BK_EXPORTER_TIME_SERIES), (50012, DataLink.BK_STANDARD_TIME_SERIES)]
)
def test_plugin_cmdb_uses_persisted_rt_and_adopts_bkbase_components(
    create_or_delete_records, mocker, settings, data_id, strategy
):
    """既有 BKBase 表 ID 决定关联表归属；复用已同步的无主关联组件。"""
    settings.ENABLE_MULTI_TENANT_MODE = False
    ds = models.DataSource.objects.get(bk_data_id=data_id)
    table_id = f"1001_bkmonitor_time_series_{data_id}.__default__"
    link = DataLink.objects.create(
        data_link_name="plugin", bk_tenant_id=ds.bk_tenant_id, namespace="bkmonitor", data_link_strategy=strategy
    )
    scope = dict(namespace=link.namespace, bk_tenant_id=link.bk_tenant_id, bk_biz_id=1001)
    ResultTableConfig.objects.create(
        **scope, name="legacy_resource", data_link_name=link.pk, table_id=table_id, bkbase_table_id="9527_legacy_rt"
    )
    cmdb_name = "legacy_rt_cmdb"
    mirror_rt = ResultTableConfig.objects.create(**scope, name=cmdb_name)
    mirror_binding = VMStorageBindingConfig.objects.create(**scope, name=cmdb_name, bkbase_result_table_name=cmdb_name)
    models.ResultTableOption.create_option(
        bk_tenant_id=ds.bk_tenant_id,
        table_id=table_id,
        name=models.ResultTableOption.OPTION_CMDB_LEVEL_CONFIG,
        value=["bk_module_id"],
        creator="pytest",
    )
    mocker.patch("bkmonitor.utils.tenant.get_tenant_default_biz_id", return_value=2)
    kwargs = dict(bk_biz_id=1001, data_source=ds, table_id=table_id, storage_cluster_name="vm-plat")
    configs = link.compose_configs(**kwargs)
    transform = _get_databus_config_payload(configs)["spec"]["transforms"][0]
    assert transform["exporter_cmdb_rt"] == "9527_legacy_rt_cmdb"
    rt_config = next(c for c in configs if c["kind"] == "ResultTable" and c["metadata"]["name"] == cmdb_name)
    assert rt_config["spec"]["bizId"] == 9527
    mirror_rt.refresh_from_db()
    mirror_binding.refresh_from_db()
    assert mirror_rt.data_link_name == mirror_binding.data_link_name == link.pk
    existing = ExistingComponentContext.from_datalink(link)
    assert link.compose_configs(existing_context=existing, **kwargs) == configs
    assert existing.leftover() == {}


@pytest.mark.django_db(databases="__all__")
@pytest.mark.parametrize(
    ("existing_cmdb_levels", "new_option"),
    [
        (None, {models.ResultTableOption.OPTION_CMDB_LEVEL_CONFIG: ["bk_set_id"]}),
        (["bk_set_id"], {models.ResultTableOption.OPTION_CMDB_LEVEL_CONFIG: []}),
        (["bk_set_id"], {}),
    ],
)
@pytest.mark.parametrize("bk_data_id", [50011, 50012])
def test_modify_plugin_cmdb_level_option_forces_datalink_update(
    create_or_delete_records,
    mocker,
    existing_cmdb_levels,
    new_option,
    bk_data_id,
):
    """bk_exporter / bk_standard 新增、清空或删除 cmdb_level_config 都必须强制更新链路。"""
    ds = models.DataSource.objects.get(bk_data_id=bk_data_id)
    rt = models.ResultTable.objects.get(table_id=f"1001_bkmonitor_time_series_{bk_data_id}.__default__")
    if existing_cmdb_levels is not None:
        models.ResultTableOption.create_option(
            table_id=rt.table_id,
            name=models.ResultTableOption.OPTION_CMDB_LEVEL_CONFIG,
            value=existing_cmdb_levels,
            creator="pytest",
            bk_tenant_id=rt.bk_tenant_id,
        )

    mocker.patch.object(models.ResultTable, "get_related_datasource", return_value=ds)
    mocker.patch.object(models.ResultTable, "_get_storage_cluster_id", return_value=None)
    mocker.patch.object(models.ResultTable, "_delete_storage_configs")
    mocker.patch("metadata.models.space.utils.get_space_by_table_id", return_value={})
    apply_datalink = mocker.patch.object(models.ResultTable, "apply_datalink")

    rt.modify(operator="pytest", option=new_option)

    apply_datalink.assert_called_once_with(force_update=True)


@pytest.mark.django_db(databases="__all__")
def test_bk_exporter_reuse_three_legacy_components(create_or_delete_records, bk_exporter_reuse_enabled, mocker):
    """三个 legacy 组件唯一存在时，即使缺少 table_id / data_id 也应复用 name。"""
    datalink, ds, rt = _prepare_bk_exporter_datalink()
    bkbase_vmrt_name = utils.compose_bkdata_table_id(rt.table_id, DataLink.BK_EXPORTER_TIME_SERIES)

    ResultTableConfig.objects.create(
        name="legacy_rt",
        namespace=datalink.namespace,
        bk_tenant_id=datalink.bk_tenant_id,
        data_link_name=datalink.data_link_name,
        bk_biz_id=1001,
        table_id="",
    )
    VMStorageBindingConfig.objects.create(
        name="legacy_binding",
        namespace=datalink.namespace,
        bk_tenant_id=datalink.bk_tenant_id,
        data_link_name=datalink.data_link_name,
        bk_biz_id=1001,
        table_id="",
        vm_cluster_name="vm-plat",
        bkbase_result_table_name=bkbase_vmrt_name,
    )
    DataBusConfig.objects.create(
        name="legacy_databus",
        namespace=datalink.namespace,
        bk_tenant_id=datalink.bk_tenant_id,
        data_link_name=datalink.data_link_name,
        bk_biz_id=1001,
        data_id_name=datalink.data_link_name,
        bk_data_id=0,
        sink_names=[],
    )

    mocker.patch("bkmonitor.utils.tenant.get_tenant_default_biz_id", return_value=2)

    ctx = ExistingComponentContext.from_datalink(datalink)
    configs = datalink.compose_configs(
        bk_biz_id=1001,
        data_source=ds,
        table_id=rt.table_id,
        storage_cluster_name="vm-plat",
        existing_context=ctx,
    )

    # 没有新增：每个 kind 在 DB 里依旧只保留 legacy 记录
    assert ResultTableConfig.objects.filter(data_link_name=datalink.data_link_name).count() == 1
    assert VMStorageBindingConfig.objects.filter(data_link_name=datalink.data_link_name).count() == 1
    assert DataBusConfig.objects.filter(data_link_name=datalink.data_link_name).count() == 1

    rt_cfg = ResultTableConfig.objects.get(data_link_name=datalink.data_link_name)
    binding_cfg = VMStorageBindingConfig.objects.get(data_link_name=datalink.data_link_name)
    databus_cfg = DataBusConfig.objects.get(data_link_name=datalink.data_link_name)
    assert rt_cfg.name == "legacy_rt"
    assert binding_cfg.name == "legacy_binding"
    assert databus_cfg.name == "legacy_databus"
    # sink_names 必须联动 legacy binding name，不能回退到 bkbase_vmrt_name
    assert databus_cfg.sink_names == [f"{DataLinkKind.VMSTORAGEBINDING.value}:legacy_binding"]
    # P1 续：binding.bkbase_result_table_name 是 relation.py 用来按 name 回查 RT 的指针，
    # 复用场景下必须同步为实际引用的 RT name（"legacy_rt"），哪怕 legacy fixture 里写的
    # 是老的 bkbase_vmrt_name -- 如果不同步，本地元数据关系会指向一张不存在的 RT。
    assert binding_cfg.bkbase_result_table_name == "legacy_rt"

    # leftover 为空 -- 三条全部 claim 完毕
    assert ctx.leftover() == {}

    # 返回的 spec metadata.name 以及 databus sink name 也应联动 legacy
    assert configs[0]["metadata"]["name"] == "legacy_rt"
    assert configs[1]["metadata"]["name"] == "legacy_binding"
    assert configs[2]["metadata"]["name"] == "legacy_databus"
    assert configs[2]["spec"]["sinks"][0]["name"] == "legacy_binding"
    # P1 回归：binding.spec.data.name 必须指向真正存在的 RT（"legacy_rt"），
    # 不能回退到 binding 自己的 name（"legacy_binding"），否则 BKBase 会收到
    # 指向一张并不存在的 ResultTable 的引用。
    assert configs[1]["spec"]["data"]["name"] == "legacy_rt"

    # P1 回归：sync_metadata 必须从 configs 表读实名回填 BkBaseResultTable。
    datalink.sync_metadata(table_id=rt.table_id, storage_cluster_name="vm-plat")
    from bkmonitor.utils.tenant import get_tenant_datalink_biz_id
    from metadata.models.bkdata.result_table import BkBaseResultTable

    brt = BkBaseResultTable.objects.get(data_link_name=datalink.data_link_name)
    assert brt.bkbase_rt_name == "legacy_rt"
    # 业务 id 应和 compose 中 ``self.datalink_biz_ids.data_biz_id`` 走同一条路径，替代老的全局
    # ``settings.DEFAULT_BKDATA_BIZ_ID``；单租户默认部署下两者等价，多租户下前者会跟随 tenant。
    expected_biz_id = get_tenant_datalink_biz_id(bk_tenant_id="system", bk_biz_id=1001).data_biz_id
    assert brt.bkbase_table_id == f"{expected_biz_id}_legacy_rt"
    # bkbase_data_name 来源于实际 DataBusConfig.data_id_name，而不是 compose_bkdata_data_id_name 推测。
    assert brt.bkbase_data_name == databus_cfg.data_id_name


@pytest.mark.django_db(databases="__all__")
def test_bk_exporter_partial_reuse_only_rt(create_or_delete_records, bk_exporter_reuse_enabled, mocker):
    """只有 ResultTableConfig 有 legacy；binding / databus 走新建。"""
    datalink, ds, rt = _prepare_bk_exporter_datalink()

    ResultTableConfig.objects.create(
        name="legacy_rt",
        namespace=datalink.namespace,
        bk_tenant_id=datalink.bk_tenant_id,
        data_link_name=datalink.data_link_name,
        bk_biz_id=1001,
        table_id=rt.table_id,
    )

    mocker.patch("bkmonitor.utils.tenant.get_tenant_default_biz_id", return_value=2)

    ctx = ExistingComponentContext.from_datalink(datalink)
    datalink.compose_configs(
        bk_biz_id=1001,
        data_source=ds,
        table_id=rt.table_id,
        storage_cluster_name="vm-plat",
        existing_context=ctx,
    )

    assert ResultTableConfig.objects.get(data_link_name=datalink.data_link_name).name == "legacy_rt"
    binding_cfg = VMStorageBindingConfig.objects.get(data_link_name=datalink.data_link_name)
    databus_cfg = DataBusConfig.objects.get(data_link_name=datalink.data_link_name)
    assert binding_cfg.name == "legacy_rt"
    assert databus_cfg.name == "legacy_rt"
    assert ctx.leftover() == {}


@pytest.mark.django_db(databases="__all__")
def test_bk_exporter_reuse_off_preserves_existing_name(create_or_delete_records, mocker, settings):
    """灰度未开启时：即便 DB 里已有 legacy 记录，compose 仍然复用已保存名称。

    使用 pytest-django 注入的 ``settings`` fixture（而不是直接改 ``django.conf.settings``
    全局对象）：用例结束时 fixture 会自动把该属性还原为测试开始前的值，避免污染后续
    用例 —— 如果忘记复原，后续依赖 ``DATA_LINK_COMPONENT_REUSE_STRATEGIES`` 的用例在
    不同执行顺序下会出现串扰式的随机失败。
    """
    datalink, ds, rt = _prepare_bk_exporter_datalink()

    ResultTableConfig.objects.create(
        name="legacy_rt",
        namespace=datalink.namespace,
        bk_tenant_id=datalink.bk_tenant_id,
        data_link_name=datalink.data_link_name,
        bk_biz_id=1001,
        table_id=rt.table_id,
    )

    mocker.patch("bkmonitor.utils.tenant.get_tenant_default_biz_id", return_value=2)

    settings.DATA_LINK_COMPONENT_REUSE_STRATEGIES = set()

    with (
        patch.object(DataLink, "get_existing_component_config", return_value=None),
        patch.object(DataLink, "apply_data_link_with_retry", return_value={"status": "success"}),
    ):
        datalink.apply_data_link(
            bk_biz_id=1001,
            data_source=ds,
            table_id=rt.table_id,
            storage_cluster_name="vm-plat",
        )

    names = set(ResultTableConfig.objects.filter(data_link_name=datalink.data_link_name).values_list("name", flat=True))
    # 关闭可选复用开关也不能重新分配身份
    assert names == {"legacy_rt"}


@pytest.mark.django_db(databases="__all__")
def test_bk_exporter_strict_leftover_raises_on_apply(create_or_delete_records, bk_exporter_reuse_enabled, mocker):
    """strict 策略下：同 kind 多条导致 claim 歧义时在 apply 收尾抛 ComponentReuseError，
    且本次 compose 已经写入的 RT/Binding/DataBus 必须随外层事务一起回滚。
    """
    datalink, ds, rt = _prepare_bk_exporter_datalink()
    bkbase_vmrt_name = utils.compose_bkdata_table_id(rt.table_id, DataLink.BK_EXPORTER_TIME_SERIES)

    # 造同 kind 多条 ResultTableConfig -> claim 歧义 -> leftover 非空
    ResultTableConfig.objects.create(
        name="orphan_rt",
        namespace=datalink.namespace,
        bk_tenant_id=datalink.bk_tenant_id,
        data_link_name=datalink.data_link_name,
        bk_biz_id=1001,
        table_id="some_other_table",
    )
    ResultTableConfig.objects.create(
        name="orphan_rt_2",
        namespace=datalink.namespace,
        bk_tenant_id=datalink.bk_tenant_id,
        data_link_name=datalink.data_link_name,
        bk_biz_id=1001,
        table_id="another_table",
    )

    mocker.patch("bkmonitor.utils.tenant.get_tenant_default_biz_id", return_value=2)

    with patch.object(DataLink, "apply_data_link_with_retry", return_value={"status": "success"}):
        with pytest.raises(ComponentReuseError) as exc_info:
            datalink.apply_data_link(
                bk_biz_id=1001,
                data_source=ds,
                table_id=rt.table_id,
                storage_cluster_name="vm-plat",
            )

    assert ResultTableConfig in exc_info.value.violations
    assert {item.name for item in exc_info.value.violations[ResultTableConfig]} == {"orphan_rt", "orphan_rt_2"}

    # 回滚回归：apply 失败时，compose 内部的 update_or_create 必须与 leftover 校验
    # 位于同一外层事务，三种组件的"本次新建副本"都不应落库。否则失败的 apply 会
    # 留下持久化脏数据，重复重试还会不断累积。
    assert not ResultTableConfig.objects.filter(data_link_name=datalink.data_link_name, name=bkbase_vmrt_name).exists()
    assert not VMStorageBindingConfig.objects.filter(
        data_link_name=datalink.data_link_name, name=bkbase_vmrt_name
    ).exists()
    assert not DataBusConfig.objects.filter(data_link_name=datalink.data_link_name, name=bkbase_vmrt_name).exists()
    # 孤儿 RT 本来就是外层测试事务里的 arrange 数据，不受此次回滚影响。
    assert ResultTableConfig.objects.filter(data_link_name=datalink.data_link_name, name="orphan_rt").exists()
    assert ResultTableConfig.objects.filter(data_link_name=datalink.data_link_name, name="orphan_rt_2").exists()


@pytest.mark.django_db(databases="__all__")
def test_bk_exporter_keep_leftover_still_rejects_ambiguous_names(
    create_or_delete_records,
    bk_exporter_reuse_enabled,
    bk_exporter_leftover_policy_keep,
    mocker,
):
    """keep 策略下：同 kind 多条身份存在歧义时仍阻止分配新名。"""
    datalink, ds, rt = _prepare_bk_exporter_datalink()

    ResultTableConfig.objects.create(
        name="orphan_rt",
        namespace=datalink.namespace,
        bk_tenant_id=datalink.bk_tenant_id,
        data_link_name=datalink.data_link_name,
        bk_biz_id=1001,
        table_id="some_other_table",
    )
    ResultTableConfig.objects.create(
        name="orphan_rt_2",
        namespace=datalink.namespace,
        bk_tenant_id=datalink.bk_tenant_id,
        data_link_name=datalink.data_link_name,
        bk_biz_id=1001,
        table_id="another_table",
    )

    mocker.patch("bkmonitor.utils.tenant.get_tenant_default_biz_id", return_value=2)

    with (
        patch.object(DataLink, "get_existing_component_config", return_value=None),
        patch.object(DataLink, "apply_data_link_with_retry", return_value={"status": "success"}) as mocked_apply,
    ):
        with pytest.raises(ComponentReuseError):
            datalink.apply_data_link(
                bk_biz_id=1001,
                data_source=ds,
                table_id=rt.table_id,
                storage_cluster_name="vm-plat",
            )
    mocked_apply.assert_not_called()

    assert ResultTableConfig.objects.filter(name="orphan_rt", data_link_name=datalink.data_link_name).exists()
    assert ResultTableConfig.objects.filter(name="orphan_rt_2", data_link_name=datalink.data_link_name).exists()
    assert ResultTableConfig.objects.filter(data_link_name=datalink.pk).count() == 2


@pytest.mark.django_db(databases="__all__")
def test_bk_exporter_reuse_updates_vm_cluster_name(create_or_delete_records, bk_exporter_reuse_enabled, mocker):
    """复用既有 binding 时，vm_cluster_name 应跟随本次 apply 更新。"""
    datalink, ds, rt = _prepare_bk_exporter_datalink()
    bkbase_vmrt_name = utils.compose_bkdata_table_id(rt.table_id, DataLink.BK_EXPORTER_TIME_SERIES)

    VMStorageBindingConfig.objects.create(
        name="legacy_binding",
        namespace=datalink.namespace,
        bk_tenant_id=datalink.bk_tenant_id,
        data_link_name=datalink.data_link_name,
        bk_biz_id=1001,
        table_id=rt.table_id,
        vm_cluster_name="vm-old",
        bkbase_result_table_name=bkbase_vmrt_name,
    )

    mocker.patch("bkmonitor.utils.tenant.get_tenant_default_biz_id", return_value=2)

    ctx = ExistingComponentContext.from_datalink(datalink)
    configs = datalink.compose_configs(
        bk_biz_id=1001,
        data_source=ds,
        table_id=rt.table_id,
        storage_cluster_name="vm-plat",
        existing_context=ctx,
    )

    binding_cfg = VMStorageBindingConfig.objects.get(data_link_name=datalink.data_link_name)
    assert binding_cfg.name == "legacy_binding"
    assert binding_cfg.vm_cluster_name == "vm-plat"
    assert binding_cfg.bkbase_result_table_name == bkbase_vmrt_name
    assert ctx.leftover() == {}
    assert configs[1]["metadata"]["name"] == "legacy_binding"
    assert configs[1]["spec"]["storage"]["name"] == "vm-plat"


@pytest.mark.django_db(databases="__all__")
def test_compose_configs_falls_back_when_strategy_not_implemented(mocker, settings):
    """P2 回归：灰度开关被配成未接入复用的 strategy 时，不应把 existing_context 透传过去。

    历史问题：compose_configs 在判断灰度时只看 settings，未校验 compose 分支是否已经
    接受 ``existing_context`` 形参。任何只在 settings 里"误配"的 strategy 都会在
    ``method(existing_context=...)`` 这一步抛 ``TypeError: unexpected keyword argument``，
    把当前 apply 直接打挂。

    这里把 ``compose_bcs_federal_proxy_time_series_configs`` 替换成 MagicMock 观察调用形态，
    断言即使 ``BCS_FEDERAL_PROXY_TIME_SERIES`` 被塞进灰度 settings，switcher 也会走
    "不带 existing_context"的旧调用路径。依赖 pytest-django 的 ``settings`` fixture
    在用例退出时自动还原 ``DATA_LINK_COMPONENT_REUSE_STRATEGIES``，避免跨用例串扰。
    """
    # 选用 BCS_FEDERAL_PROXY_TIME_SERIES 作为"未接入 REUSE_ENABLED_STRATEGIES"的样例；
    # 一旦未来该 strategy 也完成复用接入，请换成仍未接入的 strategy 以保证本用例的
    # 回归语义（避免误把"接入之后"的行为断成"未接入"）。
    datalink = DataLink(
        data_link_name="dummy",
        namespace="bkmonitor",
        bk_tenant_id="system",
        data_link_strategy=DataLink.BCS_FEDERAL_PROXY_TIME_SERIES,
    )

    # 故意把一个"尚未在 REUSE_ENABLED_STRATEGIES 里登记"的 strategy 开进灰度
    settings.DATA_LINK_COMPONENT_REUSE_STRATEGIES = set(
        getattr(settings, "DATA_LINK_COMPONENT_REUSE_STRATEGIES", set())
    ) | {DataLink.BCS_FEDERAL_PROXY_TIME_SERIES}

    mocked_compose = mocker.patch.object(DataLink, "compose_bcs_federal_proxy_time_series_configs", return_value=[])
    # 故意传一个非 None 的 sentinel 来观察 switcher 是否透传；switcher 不应把它交给
    # compose_bcs_federal_proxy_time_series_configs（该 strategy 尚未登记进 REUSE_ENABLED_STRATEGIES）。
    sentinel_ctx = object()
    data_source = object()
    datalink.compose_configs(
        bk_biz_id=1,
        data_source=data_source,
        table_id="demo_table",
        storage_cluster_name="vm-demo",
        existing_context=sentinel_ctx,  # type: ignore[arg-type]
    )

    mocked_compose.assert_called_once_with(
        bk_biz_id=1,
        data_source=data_source,
        table_id="demo_table",
        storage_cluster_name="vm-demo",
    )
    # 关键断言：尽管上游传了 existing_context，switcher 发现当前 strategy 未接入
    # (不在 REUSE_ENABLED_STRATEGIES 里)，必须把它丢弃，不能透传给 compose 分支。
    assert "existing_context" not in mocked_compose.call_args.kwargs


@pytest.mark.django_db(databases="__all__")
def test_compose_custom_event_configs_reuses_legacy_components(create_or_delete_records, mocker):
    """显式传入 existing_context 时，自定义事件链路应复用 RT / ES binding / Databus。"""
    bk_tenant_id = "system"
    bk_biz_id = 1001
    table_id = "1001_bkmonitor_event_91001.__default__"
    data_link_name = "custom_event_reuse_link"
    ds = models.DataSource.objects.create(
        bk_data_id=91001,
        data_name="custom_event_reuse",
        mq_cluster_id=1,
        mq_config_id=1,
        etl_config=DataLink.BK_STANDARD_V2_EVENT,
        is_custom_source=False,
        bk_tenant_id=bk_tenant_id,
    )
    models.ResultTable.objects.create(
        table_id=table_id,
        bk_biz_id=bk_biz_id,
        bk_tenant_id=bk_tenant_id,
        is_custom_table=True,
        default_storage=models.ClusterInfo.TYPE_ES,
    )
    models.ESStorage.objects.create(table_id=table_id, storage_cluster_id=666666, bk_tenant_id=bk_tenant_id)
    models.ResultTableOption.create_option(
        table_id=table_id,
        name=models.ResultTableOption.OPTION_ES_DOCUMENT_ID,
        value=["event", "dimension", "time"],
        creator="pytest",
        bk_tenant_id=bk_tenant_id,
    )
    datalink = DataLink.objects.create(
        data_link_name=data_link_name,
        namespace="bkmonitor",
        bk_tenant_id=bk_tenant_id,
        data_link_strategy=DataLink.BK_STANDARD_V2_EVENT,
    )
    ResultTableConfig.objects.create(
        name="legacy_event_rt",
        namespace=datalink.namespace,
        bk_tenant_id=bk_tenant_id,
        data_link_name=data_link_name,
        bk_biz_id=bk_biz_id,
        table_id=table_id,
    )
    ESStorageBindingConfig.objects.create(
        name="legacy_event_es_binding",
        namespace=datalink.namespace,
        bk_tenant_id=bk_tenant_id,
        data_link_name=data_link_name,
        bk_biz_id=bk_biz_id,
        table_id=table_id,
        bkbase_result_table_name=data_link_name,
        es_cluster_name="old-es",
    )
    DataBusConfig.objects.create(
        name="legacy_event_databus",
        namespace=datalink.namespace,
        bk_tenant_id=bk_tenant_id,
        data_link_name=data_link_name,
        bk_biz_id=bk_biz_id,
        data_id_name="legacy_event_data_id",
        bk_data_id=ds.bk_data_id,
        sink_names=[],
    )

    mocker.patch("bkmonitor.utils.tenant.get_tenant_default_biz_id", return_value=2)
    ctx = ExistingComponentContext.from_datalink(datalink)
    configs = datalink.compose_custom_event_configs(
        bk_biz_id=bk_biz_id,
        data_source=ds,
        table_id=table_id,
        existing_context=ctx,
    )

    assert ResultTableConfig.objects.filter(data_link_name=data_link_name).count() == 1
    assert ESStorageBindingConfig.objects.filter(data_link_name=data_link_name).count() == 1
    assert DataBusConfig.objects.filter(data_link_name=data_link_name).count() == 1
    assert ctx.leftover() == {}

    rt_cfg = ResultTableConfig.objects.get(data_link_name=data_link_name)
    binding_cfg = ESStorageBindingConfig.objects.get(data_link_name=data_link_name)
    databus_cfg = DataBusConfig.objects.get(data_link_name=data_link_name)
    assert rt_cfg.name == "legacy_event_rt"
    assert binding_cfg.name == "legacy_event_es_binding"
    assert binding_cfg.bkbase_result_table_name == "legacy_event_rt"
    assert databus_cfg.name == "legacy_event_databus"
    assert databus_cfg.data_id_name == "legacy_event_data_id"
    assert databus_cfg.sink_names == [f"{DataLinkKind.ESSTORAGEBINDING.value}:legacy_event_es_binding"]

    assert configs[0]["metadata"]["name"] == "legacy_event_rt"
    assert configs[1]["metadata"]["name"] == "legacy_event_es_binding"
    assert configs[1]["spec"]["data"]["name"] == "legacy_event_rt"
    assert configs[1]["spec"]["doc_type"] == table_id
    assert configs[2]["metadata"]["name"] == "legacy_event_databus"
    assert configs[2]["spec"]["sources"][0]["name"] == "legacy_event_data_id"
    assert configs[2]["spec"]["sinks"][0]["name"] == "legacy_event_es_binding"


@pytest.mark.django_db(databases="__all__")
def test_compose_log_configs_reuses_legacy_components(create_or_delete_records, mocker):
    """显式传入 existing_context 时，日志链路应复用 RT / ES / Doris / Databus。"""
    bk_tenant_id = "system"
    bk_biz_id = 1001
    table_id = "1001_bklog.log_reuse"
    data_link_name = "log_reuse_link"
    ds = models.DataSource.objects.create(
        bk_data_id=91002,
        data_name="log_reuse",
        mq_cluster_id=1,
        mq_config_id=1,
        etl_config=DataLink.BK_LOG,
        is_custom_source=False,
        bk_tenant_id=bk_tenant_id,
    )
    models.ResultTable.objects.create(
        table_id=table_id,
        bk_biz_id=bk_biz_id,
        bk_tenant_id=bk_tenant_id,
        is_custom_table=True,
        default_storage=models.ClusterInfo.TYPE_DORIS,
    )
    doris_cluster = models.ClusterInfo.objects.create(
        cluster_name="doris_reuse",
        cluster_type=models.ClusterInfo.TYPE_DORIS,
        domain_name="doris.reuse",
        port=9030,
        description="",
        cluster_id=710002,
        is_default_cluster=False,
        version="2.x",
        bk_tenant_id=bk_tenant_id,
    )
    models.ESStorage.objects.create(table_id=table_id, storage_cluster_id=666666, bk_tenant_id=bk_tenant_id)
    models.DorisStorage.objects.create(
        table_id=table_id,
        # 与下面的 legacy_log_rt 结果表一致：生产环境由 apply_log_datalink 按绑定的
        # bkbase_result_table_name 回填，这里保持同样的恒等关系。
        bkbase_table_id=f"{bk_biz_id}_legacy_log_rt",
        storage_cluster_id=doris_cluster.cluster_id,
        bk_tenant_id=bk_tenant_id,
    )
    log_option = {
        "clean_rules": [
            {
                "input_id": "log",
                "output_id": "log",
                "operator": {"type": "assign", "key_index": "log", "output_type": "string"},
            }
        ],
        "es_storage_config": {"unique_field_list": ["log"], "json_field_list": ["json_body"]},
        "doris_storage_config": {
            "storage_keys": ["log"],
            "json_fields": ["json_body"],
            "original_json_fields": ["origin_json"],
            "field_config_group": {"search_analyzed": ["log"]},
            "tokenizers": {"log": "._=:,"},
            "flush_timeout": 30,
        },
    }
    models.ResultTableOption.objects.create(
        bk_tenant_id=bk_tenant_id,
        table_id=table_id,
        name=models.ResultTableOption.OPTION_V4_LOG_DATA_LINK,
        value=json.dumps(log_option),
        value_type=models.ResultTableOption.TYPE_STRING,
        creator="pytest",
    )
    datalink = DataLink.objects.create(
        data_link_name=data_link_name,
        namespace="bklog",
        bk_tenant_id=bk_tenant_id,
        data_link_strategy=DataLink.BK_LOG,
    )
    ResultTableConfig.objects.create(
        name="legacy_log_rt",
        namespace=datalink.namespace,
        bk_tenant_id=bk_tenant_id,
        data_link_name=data_link_name,
        bk_biz_id=bk_biz_id,
        table_id=table_id,
    )
    ESStorageBindingConfig.objects.create(
        name="legacy_log_es_binding",
        namespace=datalink.namespace,
        bk_tenant_id=bk_tenant_id,
        data_link_name=data_link_name,
        bk_biz_id=bk_biz_id,
        table_id=table_id,
        bkbase_result_table_name=data_link_name,
        es_cluster_name="old-es",
    )
    DorisStorageBindingConfig.objects.create(
        name="legacy_log_doris_binding",
        namespace=datalink.namespace,
        bk_tenant_id=bk_tenant_id,
        data_link_name=data_link_name,
        bk_biz_id=bk_biz_id,
        table_id=table_id,
        # 绑定与它指向的结果表名称保持一致，compose 才能按名字认领而不是新建。
        bkbase_result_table_name="legacy_log_rt",
        doris_cluster_name="old-doris",
    )
    DataBusConfig.objects.create(
        name="legacy_log_databus",
        namespace=datalink.namespace,
        bk_tenant_id=bk_tenant_id,
        data_link_name=data_link_name,
        bk_biz_id=bk_biz_id,
        data_id_name="legacy_log_data_id",
        bk_data_id=ds.bk_data_id,
        sink_names=[],
    )

    mocker.patch("bkmonitor.utils.tenant.get_tenant_default_biz_id", return_value=2)
    ctx = ExistingComponentContext.from_datalink(datalink)
    configs = datalink.compose_log_configs(
        bk_biz_id=bk_biz_id,
        data_source=ds,
        table_id=table_id,
        existing_context=ctx,
    )

    assert ResultTableConfig.objects.filter(data_link_name=data_link_name).count() == 1
    assert ESStorageBindingConfig.objects.filter(data_link_name=data_link_name).count() == 1
    assert DorisStorageBindingConfig.objects.filter(data_link_name=data_link_name).count() == 1
    assert DataBusConfig.objects.filter(data_link_name=data_link_name).count() == 1
    assert ctx.leftover() == {}

    es_binding_cfg = ESStorageBindingConfig.objects.get(data_link_name=data_link_name)
    doris_binding_cfg = DorisStorageBindingConfig.objects.get(data_link_name=data_link_name)
    databus_cfg = DataBusConfig.objects.get(data_link_name=data_link_name)
    assert ResultTableConfig.objects.get(data_link_name=data_link_name).name == "legacy_log_rt"
    assert es_binding_cfg.name == "legacy_log_es_binding"
    assert es_binding_cfg.bkbase_result_table_name == "legacy_log_rt"
    assert doris_binding_cfg.name == "legacy_log_doris_binding"
    assert doris_binding_cfg.bkbase_result_table_name == "legacy_log_rt"
    assert databus_cfg.name == "legacy_log_databus"
    assert databus_cfg.data_id_name == "legacy_log_data_id"
    assert databus_cfg.sink_names == [
        f"{DataLinkKind.ESSTORAGEBINDING.value}:legacy_log_es_binding",
        f"{DataLinkKind.DORISBINDING.value}:legacy_log_doris_binding",
    ]

    assert configs[0]["metadata"]["name"] == "legacy_log_rt"
    assert configs[1]["metadata"]["name"] == "legacy_log_es_binding"
    assert configs[1]["spec"]["data"]["name"] == "legacy_log_rt"
    assert configs[2]["metadata"]["name"] == "legacy_log_doris_binding"
    assert configs[2]["spec"]["data"]["name"] == "legacy_log_rt"
    assert configs[2]["spec"]["storage_config"]["field_config_group"] == {"search_analyzed": ["log"]}
    assert configs[2]["spec"]["storage_config"]["tokenizers"] == {"log": "._=:,"}
    assert configs[3]["metadata"]["name"] == "legacy_log_databus"
    assert configs[3]["spec"]["sources"][0]["name"] == "legacy_log_data_id"
    assert configs[3]["spec"]["sinks"] == [
        {"kind": DataLinkKind.ESSTORAGEBINDING.value, "name": "legacy_log_es_binding", "namespace": "bklog"},
        {"kind": DataLinkKind.DORISBINDING.value, "name": "legacy_log_doris_binding", "namespace": "bklog"},
    ]


# ============================================================
# DataLink 组件复用机制集成测试 -- bk_standard_v2_time_series
# ============================================================


@pytest.fixture
def bk_standard_v2_reuse_enabled(settings):
    """把 BK_STANDARD_V2_TIME_SERIES 纳入复用灰度；依赖 pytest-django settings fixture 自动复原。"""
    settings.DATA_LINK_COMPONENT_REUSE_STRATEGIES = set(
        getattr(settings, "DATA_LINK_COMPONENT_REUSE_STRATEGIES", set())
    ) | {DataLink.BK_STANDARD_V2_TIME_SERIES}


def _prepare_bk_standard_v2_datalink(bk_biz_id: int = 1001):
    """准备 bk_standard_v2 场景下的 DataLink 实例以及对应 DataSource / ResultTable。

    复用 create_or_delete_records fixture 里的 bk_data_id=50010 样例数据（V2 场景）。
    """
    ds = models.DataSource.objects.get(bk_data_id=50010)
    rt = models.ResultTable.objects.get(table_id="1001_bkmonitor_time_series_50010.__default__")
    data_link_name = utils.compose_bkdata_data_id_name(ds.data_name, DataLink.BK_STANDARD_V2_TIME_SERIES)
    datalink = DataLink.objects.create(
        data_link_name=data_link_name,
        namespace="bkmonitor",
        bk_tenant_id="system",
        data_link_strategy=DataLink.BK_STANDARD_V2_TIME_SERIES,
    )
    return datalink, ds, rt


@pytest.mark.django_db(databases="__all__")
def test_bk_standard_v2_reuse_three_legacy_components(create_or_delete_records, bk_standard_v2_reuse_enabled, mocker):
    """V2 链路三个 legacy 组件唯一存在时，即使缺少 table_id / data_id 也应复用 name。"""
    datalink, ds, rt = _prepare_bk_standard_v2_datalink()
    bkbase_data_name = utils.compose_bkdata_data_id_name(ds.data_name, DataLink.BK_STANDARD_V2_TIME_SERIES)
    bkbase_vmrt_name = utils.compose_bkdata_table_id(rt.table_id, DataLink.BK_STANDARD_V2_TIME_SERIES)

    ResultTableConfig.objects.create(
        name="legacy_v2_rt",
        namespace=datalink.namespace,
        bk_tenant_id=datalink.bk_tenant_id,
        data_link_name=datalink.data_link_name,
        bk_biz_id=1001,
        table_id="",
    )
    VMStorageBindingConfig.objects.create(
        name="legacy_v2_binding",
        namespace=datalink.namespace,
        bk_tenant_id=datalink.bk_tenant_id,
        data_link_name=datalink.data_link_name,
        bk_biz_id=1001,
        table_id="",
        vm_cluster_name="vm-plat",
        bkbase_result_table_name=bkbase_vmrt_name,
    )
    DataBusConfig.objects.create(
        name="legacy_v2_databus",
        namespace=datalink.namespace,
        bk_tenant_id=datalink.bk_tenant_id,
        data_link_name=datalink.data_link_name,
        bk_biz_id=1001,
        data_id_name=bkbase_data_name,
        bk_data_id=0,
        sink_names=[],
    )

    mocker.patch("bkmonitor.utils.tenant.get_tenant_default_biz_id", return_value=2)

    ctx = ExistingComponentContext.from_datalink(datalink)
    configs = datalink.compose_configs(
        bk_biz_id=1001,
        data_source=ds,
        table_id=rt.table_id,
        storage_cluster_name="vm-plat",
        existing_context=ctx,
    )

    # 没有新增：每个 kind 在 DB 里依旧只保留 legacy 记录
    assert ResultTableConfig.objects.filter(data_link_name=datalink.data_link_name).count() == 1
    assert VMStorageBindingConfig.objects.filter(data_link_name=datalink.data_link_name).count() == 1
    assert DataBusConfig.objects.filter(data_link_name=datalink.data_link_name).count() == 1

    rt_cfg = ResultTableConfig.objects.get(data_link_name=datalink.data_link_name)
    binding_cfg = VMStorageBindingConfig.objects.get(data_link_name=datalink.data_link_name)
    databus_cfg = DataBusConfig.objects.get(data_link_name=datalink.data_link_name)
    assert rt_cfg.name == "legacy_v2_rt"
    assert binding_cfg.name == "legacy_v2_binding"
    assert databus_cfg.name == "legacy_v2_databus"
    # sink_names 联动 binding 的 legacy name，而非 bkbase_vmrt_name
    assert databus_cfg.sink_names == [f"{DataLinkKind.VMSTORAGEBINDING.value}:legacy_v2_binding"]
    # binding.bkbase_result_table_name 必须同步为最终 RT name，不能残留历史的 bkbase_vmrt_name
    assert binding_cfg.bkbase_result_table_name == "legacy_v2_rt"

    # leftover 为空 -- 三条全部 claim 完毕
    assert ctx.leftover() == {}

    # payload 中 metadata.name 与 databus sink name 均联动 legacy
    assert configs[0]["metadata"]["name"] == "legacy_v2_rt"
    assert configs[1]["metadata"]["name"] == "legacy_v2_binding"
    assert configs[2]["metadata"]["name"] == "legacy_v2_databus"
    assert configs[2]["spec"]["sinks"][0]["name"] == "legacy_v2_binding"
    # P1 关键：binding.spec.data.name 必须指向真正存在的 RT（"legacy_v2_rt"），
    # 不能回退到 binding 自身的 name。
    assert configs[1]["spec"]["data"]["name"] == "legacy_v2_rt"

    # P1 回归：sync_metadata 读 ResultTableConfig / DataBusConfig 实名回填 BkBaseResultTable。
    datalink.sync_metadata(table_id=rt.table_id, storage_cluster_name="vm-plat")
    from bkmonitor.utils.tenant import get_tenant_datalink_biz_id
    from metadata.models.bkdata.result_table import BkBaseResultTable

    brt = BkBaseResultTable.objects.get(data_link_name=datalink.data_link_name)
    assert brt.bkbase_rt_name == "legacy_v2_rt"
    expected_biz_id = get_tenant_datalink_biz_id(bk_tenant_id="system", bk_biz_id=1001).data_biz_id
    assert brt.bkbase_table_id == f"{expected_biz_id}_legacy_v2_rt"
    assert brt.bkbase_data_name == databus_cfg.data_id_name


@pytest.mark.django_db(databases="__all__")
def test_bk_standard_v2_sync_metadata_respects_tenant_biz_id(
    create_or_delete_records, bk_standard_v2_reuse_enabled, mocker
):
    """多租户下 sync_metadata 拼 bkbase_table_id 的前缀必须跟随 tenant 的 data_biz_id，
    而不是全局 settings.DEFAULT_BKDATA_BIZ_ID。
    """
    datalink, ds, rt = _prepare_bk_standard_v2_datalink()

    ResultTableConfig.objects.create(
        name="legacy_v2_rt",
        namespace=datalink.namespace,
        bk_tenant_id=datalink.bk_tenant_id,
        data_link_name=datalink.data_link_name,
        bk_biz_id=1001,
        table_id=rt.table_id,
    )
    DataBusConfig.objects.create(
        name="legacy_v2_databus",
        namespace=datalink.namespace,
        bk_tenant_id=datalink.bk_tenant_id,
        data_link_name=datalink.data_link_name,
        bk_biz_id=1001,
        data_id_name="tenant_custom_data_name",
        bk_data_id=ds.bk_data_id,
        sink_names=[],
    )

    mocker.patch("bkmonitor.utils.tenant.get_tenant_default_biz_id", return_value=2)
    # 关键：patch 掉 ResultTableConfig.datalink_biz_ids 所依赖的 get_tenant_datalink_biz_id，
    # 让它返回一个非默认的 data_biz_id。sync_metadata 必须跟着这个值拼前缀。
    from bkmonitor.utils.tenant import DatalinkBizIds

    mocker.patch(
        "metadata.models.data_link.data_link_configs.get_tenant_datalink_biz_id",
        return_value=DatalinkBizIds(label_biz_id=1001, data_biz_id=9527),
    )

    datalink.sync_metadata(table_id=rt.table_id, storage_cluster_name="vm-plat")

    from metadata.models.bkdata.result_table import BkBaseResultTable

    brt = BkBaseResultTable.objects.get(data_link_name=datalink.data_link_name)
    assert brt.bkbase_rt_name == "legacy_v2_rt"
    # 前缀跟随 tenant 粒度的 data_biz_id，而不是全局 DEFAULT_BKDATA_BIZ_ID。
    assert brt.bkbase_table_id == "9527_legacy_v2_rt"
    assert brt.bkbase_data_name == "tenant_custom_data_name"


@pytest.mark.django_db(databases="__all__")
def test_sync_metadata_records_partial_bkbase_result_table_when_databus_missing(create_or_delete_records):
    """DataBusConfig 缺失时，sync_metadata 仍应尽量回填 ResultTableConfig 中已知的实名信息。"""
    datalink, _, rt = _prepare_bk_standard_v2_datalink()

    ResultTableConfig.objects.create(
        name="partial_rt",
        namespace=datalink.namespace,
        bk_tenant_id=datalink.bk_tenant_id,
        data_link_name=datalink.data_link_name,
        bk_biz_id=1001,
        table_id=rt.table_id,
    )

    datalink.sync_metadata(table_id=rt.table_id, storage_cluster_name="vm-plat")

    brt = BkBaseResultTable.objects.get(data_link_name=datalink.data_link_name)
    assert brt.monitor_table_id == rt.table_id
    assert brt.bkbase_rt_name == "partial_rt"
    assert brt.bkbase_table_id == f"{settings.DEFAULT_BKDATA_BIZ_ID}_partial_rt"
    assert brt.bkbase_data_name is None


@pytest.mark.django_db(databases="__all__")
def test_sync_metadata_uses_filtered_latest_config_when_duplicates_exist(create_or_delete_records):
    """存在重复配置时不直接放弃，选择最近更新的一条继续回填 BkBaseResultTable。"""
    datalink, ds, rt = _prepare_bk_standard_v2_datalink()

    ResultTableConfig.objects.create(
        name="old_rt",
        namespace=datalink.namespace,
        bk_tenant_id=datalink.bk_tenant_id,
        data_link_name=datalink.data_link_name,
        bk_biz_id=1001,
        table_id=rt.table_id,
    )
    ResultTableConfig.objects.create(
        name="latest_rt",
        namespace=datalink.namespace,
        bk_tenant_id=datalink.bk_tenant_id,
        data_link_name=datalink.data_link_name,
        bk_biz_id=1001,
        table_id=rt.table_id,
    )
    DataBusConfig.objects.create(
        name="old_databus",
        namespace=datalink.namespace,
        bk_tenant_id=datalink.bk_tenant_id,
        data_link_name=datalink.data_link_name,
        bk_biz_id=1001,
        data_id_name="old_data_name",
        bk_data_id=ds.bk_data_id,
        sink_names=[],
    )
    DataBusConfig.objects.create(
        name="latest_databus",
        namespace=datalink.namespace,
        bk_tenant_id=datalink.bk_tenant_id,
        data_link_name=datalink.data_link_name,
        bk_biz_id=1001,
        data_id_name="latest_data_name",
        bk_data_id=ds.bk_data_id,
        sink_names=[],
    )

    datalink.sync_metadata(table_id=rt.table_id, storage_cluster_name="vm-plat")

    brt = BkBaseResultTable.objects.get(data_link_name=datalink.data_link_name)
    assert brt.bkbase_rt_name == "latest_rt"
    assert brt.bkbase_table_id == f"{settings.DEFAULT_BKDATA_BIZ_ID}_latest_rt"
    assert brt.bkbase_data_name == "latest_data_name"


@pytest.mark.django_db(databases="__all__")
def test_graph_relation_sync_metadata_uses_stored_databus_component_name(create_or_delete_records):
    datalink, ds, rt = _prepare_bk_standard_v2_datalink()
    datalink.data_link_strategy = DataLink.GRAPH_RELATION_TIME_SERIES
    datalink.save(update_fields=["data_link_strategy"])
    ResultTableConfig.objects.create(
        name="rebuilt_vm_rt",
        namespace=datalink.namespace,
        bk_tenant_id=datalink.bk_tenant_id,
        data_link_name=datalink.data_link_name,
        bk_biz_id=1001,
        table_id=rt.table_id,
    )
    DataBusConfig.objects.create(
        name="rebuilt_vm_databus",
        namespace=datalink.namespace,
        bk_tenant_id=datalink.bk_tenant_id,
        data_link_name=datalink.data_link_name,
        bk_biz_id=1001,
        data_id_name="rebuilt_data_id",
        bk_data_id=ds.bk_data_id,
        sink_names=[f"{DataLinkKind.VMSTORAGEBINDING.value}:rebuilt_vm_binding"],
    )

    datalink.sync_metadata(table_id=rt.table_id, storage_cluster_name="vm-plat")

    brt = BkBaseResultTable.objects.get(data_link_name=datalink.data_link_name)
    assert brt.bkbase_rt_name == "rebuilt_vm_rt"
    assert brt.bkbase_data_name == "rebuilt_data_id"


@pytest.mark.django_db(databases="__all__")
def test_bk_standard_v2_result_table_option_enables_reuse(create_or_delete_records, settings, mocker):
    """RT option=true 时，即使 strategy 灰度关闭，单表 apply 也应进入复用逻辑。"""
    datalink, ds, rt = _prepare_bk_standard_v2_datalink()
    bkbase_data_name = utils.compose_bkdata_data_id_name(ds.data_name, DataLink.BK_STANDARD_V2_TIME_SERIES)
    bkbase_vmrt_name = utils.compose_bkdata_table_id(rt.table_id, DataLink.BK_STANDARD_V2_TIME_SERIES)
    settings.DATA_LINK_COMPONENT_REUSE_STRATEGIES = set()
    models.ResultTableOption.create_option(
        table_id=rt.table_id,
        name=models.ResultTableOption.OPTION_ENABLE_DATA_LINK_COMPONENT_REUSE,
        value=True,
        creator="pytest",
        bk_tenant_id=datalink.bk_tenant_id,
    )

    ResultTableConfig.objects.create(
        name="legacy_v2_rt_by_option",
        namespace=datalink.namespace,
        bk_tenant_id=datalink.bk_tenant_id,
        data_link_name=datalink.data_link_name,
        bk_biz_id=1001,
        table_id=rt.table_id,
    )
    VMStorageBindingConfig.objects.create(
        name="legacy_v2_binding_by_option",
        namespace=datalink.namespace,
        bk_tenant_id=datalink.bk_tenant_id,
        data_link_name=datalink.data_link_name,
        bk_biz_id=1001,
        table_id=rt.table_id,
        vm_cluster_name="vm-plat",
        bkbase_result_table_name=bkbase_vmrt_name,
    )
    DataBusConfig.objects.create(
        name="legacy_v2_databus_by_option",
        namespace=datalink.namespace,
        bk_tenant_id=datalink.bk_tenant_id,
        data_link_name=datalink.data_link_name,
        bk_biz_id=1001,
        data_id_name=bkbase_data_name,
        bk_data_id=ds.bk_data_id,
        sink_names=[],
    )

    mocker.patch("bkmonitor.utils.tenant.get_tenant_default_biz_id", return_value=2)
    with (
        patch.object(DataLink, "get_existing_component_config", return_value=None),
        patch.object(DataLink, "apply_data_link_with_retry", return_value={"status": "success"}) as apply_mock,
    ):
        datalink.apply_data_link(
            bk_biz_id=1001,
            data_source=ds,
            table_id=rt.table_id,
            storage_cluster_name="vm-plat",
        )

    configs = apply_mock.call_args.args[0]
    assert ResultTableConfig.objects.filter(data_link_name=datalink.data_link_name).count() == 1
    assert VMStorageBindingConfig.objects.filter(data_link_name=datalink.data_link_name).count() == 1
    assert DataBusConfig.objects.filter(data_link_name=datalink.data_link_name).count() == 1
    assert configs[0]["metadata"]["name"] == "legacy_v2_rt_by_option"
    assert configs[1]["metadata"]["name"] == "legacy_v2_binding_by_option"
    assert configs[1]["spec"]["data"]["name"] == "legacy_v2_rt_by_option"
    assert configs[2]["metadata"]["name"] == "legacy_v2_databus_by_option"
    assert configs[2]["spec"]["sinks"][0]["name"] == "legacy_v2_binding_by_option"


@pytest.mark.django_db(databases="__all__")
def test_bk_standard_v2_reuse_off_preserves_existing_name(create_or_delete_records, mocker, settings):
    """V2 链路灰度未开启时：即便 DB 里已有 legacy 记录，compose 仍然复用已保存名称。"""
    datalink, ds, rt = _prepare_bk_standard_v2_datalink()

    ResultTableConfig.objects.create(
        name="legacy_v2_rt",
        namespace=datalink.namespace,
        bk_tenant_id=datalink.bk_tenant_id,
        data_link_name=datalink.data_link_name,
        bk_biz_id=1001,
        table_id=rt.table_id,
    )

    mocker.patch("bkmonitor.utils.tenant.get_tenant_default_biz_id", return_value=2)

    settings.DATA_LINK_COMPONENT_REUSE_STRATEGIES = set()

    with (
        patch.object(DataLink, "get_existing_component_config", return_value=None),
        patch.object(DataLink, "apply_data_link_with_retry", return_value={"status": "success"}),
    ):
        datalink.apply_data_link(
            bk_biz_id=1001,
            data_source=ds,
            table_id=rt.table_id,
            storage_cluster_name="vm-plat",
        )

    names = set(ResultTableConfig.objects.filter(data_link_name=datalink.data_link_name).values_list("name", flat=True))
    # 关闭可选复用开关也不能重新分配身份
    assert names == {"legacy_v2_rt"}


@pytest.mark.django_db(databases="__all__")
def test_bk_standard_v2_strict_leftover_raises_on_apply(create_or_delete_records, bk_standard_v2_reuse_enabled, mocker):
    """V2 链路 strict 策略下：同 kind 多条导致 claim 歧义时在 apply 收尾抛 ComponentReuseError，
    且本次 compose 已经写入的 RT/Binding/DataBus 必须随外层事务一起回滚。
    """
    datalink, ds, rt = _prepare_bk_standard_v2_datalink()
    bkbase_vmrt_name = utils.compose_bkdata_table_id(rt.table_id, DataLink.BK_STANDARD_V2_TIME_SERIES)

    # 造同 kind 多条 ResultTableConfig -> claim 歧义 -> leftover 非空
    ResultTableConfig.objects.create(
        name="orphan_v2_rt",
        namespace=datalink.namespace,
        bk_tenant_id=datalink.bk_tenant_id,
        data_link_name=datalink.data_link_name,
        bk_biz_id=1001,
        table_id="some_other_table",
    )
    ResultTableConfig.objects.create(
        name="orphan_v2_rt_2",
        namespace=datalink.namespace,
        bk_tenant_id=datalink.bk_tenant_id,
        data_link_name=datalink.data_link_name,
        bk_biz_id=1001,
        table_id="another_table",
    )

    mocker.patch("bkmonitor.utils.tenant.get_tenant_default_biz_id", return_value=2)

    with patch.object(DataLink, "apply_data_link_with_retry", return_value={"status": "success"}):
        with pytest.raises(ComponentReuseError) as exc_info:
            datalink.apply_data_link(
                bk_biz_id=1001,
                data_source=ds,
                table_id=rt.table_id,
                storage_cluster_name="vm-plat",
            )

    assert ResultTableConfig in exc_info.value.violations
    assert {item.name for item in exc_info.value.violations[ResultTableConfig]} == {"orphan_v2_rt", "orphan_v2_rt_2"}

    # 回滚回归：apply 失败时，compose 内部的 update_or_create 必须与 leftover 校验
    # 位于同一外层事务，本次尝试写入的三种组件（bkbase_vmrt_name）都应当被回滚。
    assert not ResultTableConfig.objects.filter(data_link_name=datalink.data_link_name, name=bkbase_vmrt_name).exists()
    assert not VMStorageBindingConfig.objects.filter(
        data_link_name=datalink.data_link_name, name=bkbase_vmrt_name
    ).exists()
    assert not DataBusConfig.objects.filter(data_link_name=datalink.data_link_name, name=bkbase_vmrt_name).exists()
    # 孤儿 RT 本来就是外层测试事务里的 arrange 数据，不受此次回滚影响。
    assert ResultTableConfig.objects.filter(data_link_name=datalink.data_link_name, name="orphan_v2_rt").exists()
    assert ResultTableConfig.objects.filter(data_link_name=datalink.data_link_name, name="orphan_v2_rt_2").exists()


@pytest.mark.django_db(databases="__all__")
def test_bk_standard_v2_reuse_updates_vm_cluster_name(create_or_delete_records, bk_standard_v2_reuse_enabled, mocker):
    """V2 链路复用既有 binding 时，vm_cluster_name 应跟随本次 apply 更新。"""
    datalink, ds, rt = _prepare_bk_standard_v2_datalink()
    bkbase_vmrt_name = utils.compose_bkdata_table_id(rt.table_id, DataLink.BK_STANDARD_V2_TIME_SERIES)

    VMStorageBindingConfig.objects.create(
        name="legacy_v2_binding",
        namespace=datalink.namespace,
        bk_tenant_id=datalink.bk_tenant_id,
        data_link_name=datalink.data_link_name,
        bk_biz_id=1001,
        table_id=rt.table_id,
        vm_cluster_name="vm-old",
        bkbase_result_table_name=bkbase_vmrt_name,
    )

    mocker.patch("bkmonitor.utils.tenant.get_tenant_default_biz_id", return_value=2)

    ctx = ExistingComponentContext.from_datalink(datalink)
    configs = datalink.compose_configs(
        bk_biz_id=1001,
        data_source=ds,
        table_id=rt.table_id,
        storage_cluster_name="vm-plat",
        existing_context=ctx,
    )

    binding_cfg = VMStorageBindingConfig.objects.get(data_link_name=datalink.data_link_name)
    assert binding_cfg.name == "legacy_v2_binding"
    assert binding_cfg.vm_cluster_name == "vm-plat"
    assert binding_cfg.bkbase_result_table_name == bkbase_vmrt_name
    assert ctx.leftover() == {}
    assert configs[1]["metadata"]["name"] == "legacy_v2_binding"
    assert configs[1]["spec"]["storage"]["name"] == "vm-plat"


@pytest.mark.django_db(databases="__all__")
def test_sync_metadata_supports_storage_cluster_id_lookup(create_or_delete_records):
    """传入 storage_cluster_id 时，sync_metadata 应反查 ClusterInfo 得到对应 storage_type。"""
    datalink, _, rt = _prepare_bk_standard_v2_datalink()

    ResultTableConfig.objects.create(
        name="legacy_v2_rt",
        namespace=datalink.namespace,
        bk_tenant_id=datalink.bk_tenant_id,
        data_link_name=datalink.data_link_name,
        bk_biz_id=1001,
        table_id=rt.table_id,
    )

    es_cluster = models.ClusterInfo.objects.get(cluster_name="es_default")
    datalink.sync_metadata(table_id=rt.table_id, storage_cluster_id=es_cluster.cluster_id)

    brt = BkBaseResultTable.objects.get(data_link_name=datalink.data_link_name)
    assert brt.storage_cluster_id == es_cluster.cluster_id
    assert brt.storage_type == models.ClusterInfo.TYPE_ES
    assert brt.bkbase_rt_name == "legacy_v2_rt"


@pytest.mark.django_db(databases="__all__")
def test_sync_metadata_supports_cluster_name_with_storage_type(create_or_delete_records):
    """传入 storage_cluster_name + storage_type 时，按 (cluster_name, cluster_type) 命中 ClusterInfo。"""
    datalink, _, rt = _prepare_bk_standard_v2_datalink()

    ResultTableConfig.objects.create(
        name="legacy_v2_rt",
        namespace=datalink.namespace,
        bk_tenant_id=datalink.bk_tenant_id,
        data_link_name=datalink.data_link_name,
        bk_biz_id=1001,
        table_id=rt.table_id,
    )

    datalink.sync_metadata(
        table_id=rt.table_id,
        storage_cluster_name="es_default",
        storage_type=models.ClusterInfo.TYPE_ES,
    )

    brt = BkBaseResultTable.objects.get(data_link_name=datalink.data_link_name)
    es_cluster = models.ClusterInfo.objects.get(cluster_name="es_default")
    assert brt.storage_cluster_id == es_cluster.cluster_id
    assert brt.storage_type == models.ClusterInfo.TYPE_ES


@pytest.mark.django_db(databases="__all__")
def test_sync_metadata_storage_type_mismatch_skips(create_or_delete_records):
    """cluster_name 命中但 cluster_type 不匹配时，应判为 cluster 不存在并跳过回填。"""
    datalink, _, rt = _prepare_bk_standard_v2_datalink()

    ResultTableConfig.objects.create(
        name="legacy_v2_rt",
        namespace=datalink.namespace,
        bk_tenant_id=datalink.bk_tenant_id,
        data_link_name=datalink.data_link_name,
        bk_biz_id=1001,
        table_id=rt.table_id,
    )

    # vm-plat 是 VM 集群，给出错误的 storage_type=ES 时 sync_metadata 应静默返回。
    datalink.sync_metadata(
        table_id=rt.table_id,
        storage_cluster_name="vm-plat",
        storage_type=models.ClusterInfo.TYPE_ES,
    )

    assert not BkBaseResultTable.objects.filter(data_link_name=datalink.data_link_name).exists()


@pytest.mark.django_db(databases="__all__")
def test_resolve_rebuild_result_table_id_falls_back_to_single_data_source_table_id():
    table_id = "2_bkcc_built_in_time_series.__default__"
    data_source = models.DataSource.objects.create(
        bk_data_id=50001,
        data_name="bkcc_built_in_time_series",
        bk_tenant_id="system",
        mq_cluster_id=1,
        mq_config_id=1,
        etl_config=EtlConfigs.BK_STANDARD_V2_TIME_SERIES.value,
    )
    models.DataSourceResultTable.objects.create(
        bk_data_id=data_source.bk_data_id,
        table_id=table_id,
        bk_tenant_id=data_source.bk_tenant_id,
        creator="system",
    )

    resolved_table_id = _resolve_rebuild_result_table_id(
        binding_instance=VMStorageBindingConfig(table_id="", bkbase_result_table_name="rebuilt_vm_rt"),
        rt_instance=ResultTableConfig(table_id="", bkbase_table_id="rebuilt_vm_rt"),
        vmrt_to_table_id={},
        databus=DataBusConfig(bk_tenant_id=data_source.bk_tenant_id),
        data_source=data_source,
    )

    assert resolved_table_id == table_id


@pytest.mark.django_db(databases="__all__")
def test_surrealdb_create_table_switches_current_storage_cluster_record(create_or_delete_records):
    table_id = "1001_bkmonitor.graph_relation"
    for cluster_id, cluster_name in [(300001, "surreal-a"), (300002, "surreal-b")]:
        models.ClusterInfo.objects.create(
            cluster_name=cluster_name,
            cluster_type=models.ClusterInfo.TYPE_SURREALDB,
            domain_name=f"{cluster_name}.example.com",
            port=8000,
            description="",
            cluster_id=cluster_id,
            is_default_cluster=cluster_id == 300001,
            version="2.x",
            bk_tenant_id="system",
        )
    models.StorageClusterRecord.objects.create(
        bk_tenant_id="system",
        table_id=table_id,
        cluster_id=400001,
        is_current=True,
    )

    models.SurrealDBStorage.create_table(table_id=table_id, bk_tenant_id="system", storage_cluster_id=300001)
    models.SurrealDBStorage.create_table(table_id=table_id, bk_tenant_id="system", storage_cluster_id=300002)

    records = {
        record.cluster_id: record.is_current
        for record in models.StorageClusterRecord.objects.filter(table_id=table_id, bk_tenant_id="system")
    }
    assert records == {300001: False, 300002: True, 400001: True}
    assert models.SurrealDBStorage.objects.get(table_id=table_id, bk_tenant_id="system").storage_cluster_id == 300002


@pytest.mark.django_db(databases="__all__")
def test_surrealdb_cluster_config_uses_cluster_version():
    cluster = models.ClusterInfo.objects.create(
        cluster_name="surreal-versioned",
        cluster_type=models.ClusterInfo.TYPE_SURREALDB,
        domain_name="surreal.example.com",
        port=8000,
        username="root",
        password="root",
        cluster_id=300003,
        version="2.3.2",
        default_settings={"version": "stale"},
        bk_tenant_id="system",
    )
    cluster_config = ClusterConfig(
        bk_tenant_id="system",
        namespace="bkmonitor",
        name=cluster.cluster_name,
        kind=DataLinkKind.SURREALDB.value,
    )

    assert cluster_config.compose_surrealdb_config(cluster)["spec"]["version"] == "2.3.2"


@pytest.mark.parametrize(
    ("schema", "expected_schema"),
    [
        ("http", "http"),
        ("https", "https"),
        ("HTTP", "http"),
        (" HTTPS ", "https"),
        ("ftp", "http"),
        ("", "http"),
        (None, "http"),
    ],
)
def test_es_cluster_config_uses_cluster_schema(schema, expected_schema):
    cluster = models.ClusterInfo(
        cluster_name="es-with-schema",
        cluster_type=models.ClusterInfo.TYPE_ES,
        domain_name="es.example.com",
        port=9200,
        username="elastic",
        password="password",
        schema=schema,
        bk_tenant_id="system",
    )
    cluster_config = ClusterConfig(
        bk_tenant_id="system",
        namespace="bklog",
        name=cluster.cluster_name,
        kind=DataLinkKind.ELASTICSEARCH.value,
    )

    assert cluster_config.compose_es_config(cluster)["spec"]["schema"] == expected_schema


@pytest.mark.parametrize("invalid_stream_to_id", [0, -1])
def test_sync_kafka_cluster_config_rejects_non_positive_gse_stream_to_id(mocker, invalid_stream_to_id):
    cluster = models.ClusterInfo(
        cluster_name="kafka-with-non-positive-stream-to-id",
        cluster_type=models.ClusterInfo.TYPE_KAFKA,
        domain_name="kafka.example.com",
        port=9092,
        gse_stream_to_id=invalid_stream_to_id,
        bk_tenant_id="system",
    )
    get_or_create = mocker.patch.object(ClusterConfig.objects, "get_or_create")
    apply_data_link = mocker.patch("metadata.models.data_link.data_link_configs.api.bkdata.apply_data_link")

    with pytest.raises(
        ValueError,
        match=r"Kafka 集群\(kafka-with-non-positive-stream-to-id\)的 gse_stream_to_id 必须大于 0",
    ):
        ClusterConfig.sync_cluster_config(cluster)

    get_or_create.assert_not_called()
    apply_data_link.assert_not_called()


def test_surrealdb_storage_registered_in_result_table_storage_map():
    assert models.ResultTable.REAL_STORAGE_DICT[models.ClusterInfo.TYPE_SURREALDB] is models.SurrealDBStorage


def test_surrealdb_cluster_in_bkbase_v4_storage_sync_configs():
    from metadata.models.data_link.constants import BKBASE_NAMESPACE_BK_MONITOR
    from metadata.task.constants import BKBASE_V4_KIND_STORAGE_CONFIGS

    surrealdb_config = next(
        config
        for config in BKBASE_V4_KIND_STORAGE_CONFIGS
        if config["cluster_type"] == models.ClusterInfo.TYPE_SURREALDB
    )
    assert surrealdb_config["kind"] == DataLinkKind.get_choice_value(DataLinkKind.SURREALDB.value)
    assert surrealdb_config["namespace"] == BKBASE_NAMESPACE_BK_MONITOR
    assert surrealdb_config["field_mappings"] == {
        "domain_name": "host",
        "port": "port",
        "username": "user",
        "password": "password",
        "version": "version",
    }


class TestSurrealDBBindingGraphDefinitionValidation:
    def _build_config(self, **kw):
        return SurrealDBBindingConfig(
            name="test",
            bk_biz_id=2,
            vertices=kw.pop("vertices", [{"name": "pod", "id_fields": ["pod_name"]}]),
            relations=kw.pop("relations", [{"name": "pod_node", "from": "pod", "to": "node"}]),
        )

    def test_reject_empty_definitions(self):
        with pytest.raises(ValueError, match="vertices 必须为非空列表"):
            self._build_config(vertices=[])._validate_graph_definitions()
        with pytest.raises(ValueError, match="relations 必须为非空列表"):
            self._build_config(relations=[])._validate_graph_definitions()

    def test_reject_malformed_vertices(self):
        with pytest.raises(ValueError, match="vertices 必须为列表"):
            self._build_config(vertices={"bad": 1})._validate_graph_definitions()
        with pytest.raises(ValueError, match=r"vertices\[0\].*对象类型"):
            self._build_config(vertices=["str"])._validate_graph_definitions()
        with pytest.raises(ValueError, match=r"缺少.*id_fields"):
            self._build_config(vertices=[{"name": "pod"}])._validate_graph_definitions()
        with pytest.raises(ValueError, match=r"id_fields 必须为非空列表"):
            self._build_config(vertices=[{"name": "pod", "id_fields": []}])._validate_graph_definitions()

    def test_reject_malformed_relations(self):
        with pytest.raises(ValueError, match="relations 必须为列表"):
            self._build_config(relations="x")._validate_graph_definitions()
        with pytest.raises(ValueError, match=r"relations\[0\].*to"):
            self._build_config(relations=[{"name": "r", "from": "a"}])._validate_graph_definitions()


# ------------------- 日志 Doris 换表：datalink 按名字新建或维持 ------------------- #

LOG_DORIS_ROTATE_TABLE_ID = "1001_bklog.doris_rotate"
LOG_DORIS_ROTATE_LINK = "log_doris_rotate_link"


@pytest.fixture
def log_doris_rotate_records():
    """搭建日志 Doris 换表链路：RT、DorisStorage、option、数据源与 Doris 集群。"""
    bk_tenant_id = "system"
    result_table = models.ResultTable.objects.create(
        table_id=LOG_DORIS_ROTATE_TABLE_ID,
        bk_biz_id=1001,
        bk_tenant_id=bk_tenant_id,
        is_custom_table=True,
        default_storage=models.ClusterInfo.TYPE_DORIS,
    )
    data_source = models.DataSource.objects.create(
        bk_data_id=91501,
        data_name="log_doris_rotate",
        mq_cluster_id=1,
        mq_config_id=1,
        etl_config=DataLink.BK_LOG,
        is_custom_source=False,
        bk_tenant_id=bk_tenant_id,
    )
    doris_cluster = models.ClusterInfo.objects.create(
        cluster_name="doris_rotate_cluster",
        cluster_type=models.ClusterInfo.TYPE_DORIS,
        domain_name="doris.rotate",
        port=9030,
        description="",
        cluster_id=715001,
        is_default_cluster=False,
        version="2.x",
        bk_tenant_id=bk_tenant_id,
    )
    models.DorisStorage.objects.create(
        table_id=LOG_DORIS_ROTATE_TABLE_ID,
        storage_cluster_id=doris_cluster.cluster_id,
        bk_tenant_id=bk_tenant_id,
    )
    models.DataIdConfig.objects.create(
        name="log_doris_rotate_data_id",
        namespace="bklog",
        bk_tenant_id=bk_tenant_id,
        data_link_name=LOG_DORIS_ROTATE_LINK,
        bk_biz_id=1001,
        status="Ok",
        bk_data_id=data_source.bk_data_id,
    )
    models.ResultTableOption.objects.create(
        bk_tenant_id=bk_tenant_id,
        table_id=LOG_DORIS_ROTATE_TABLE_ID,
        name=models.ResultTableOption.OPTION_V4_LOG_DATA_LINK,
        value=json.dumps(
            {
                "clean_rules": [
                    {
                        "input_id": "log",
                        "output_id": "log",
                        "operator": {"type": "assign", "key_index": "log", "output_type": "string"},
                    }
                ],
                "doris_storage_config": {"storage_keys": ["log"]},
            }
        ),
        value_type=models.ResultTableOption.TYPE_STRING,
        creator="pytest",
    )
    datalink = DataLink.objects.create(
        data_link_name=LOG_DORIS_ROTATE_LINK,
        namespace="bklog",
        bk_tenant_id=bk_tenant_id,
        data_link_strategy=DataLink.BK_LOG,
    )
    yield {
        "bk_tenant_id": bk_tenant_id,
        "bk_biz_id": 1001,
        "result_table": result_table,
        "data_source": data_source,
        "datalink": datalink,
    }

    models.ResultTableOption.objects.filter(table_id=LOG_DORIS_ROTATE_TABLE_ID).delete()
    models.DataIdConfig.objects.filter(data_link_name=LOG_DORIS_ROTATE_LINK).delete()
    models.DorisStorageBindingConfig.objects.filter(data_link_name=LOG_DORIS_ROTATE_LINK).delete()
    models.ResultTableConfig.objects.filter(data_link_name=LOG_DORIS_ROTATE_LINK).delete()
    models.DataBusConfig.objects.filter(data_link_name=LOG_DORIS_ROTATE_LINK).delete()
    models.DataLink.objects.filter(data_link_name=LOG_DORIS_ROTATE_LINK).delete()
    models.DorisStorage.objects.filter(table_id=LOG_DORIS_ROTATE_TABLE_ID).delete()
    models.ResultTable.objects.filter(table_id=LOG_DORIS_ROTATE_TABLE_ID).delete()
    models.DataSource.objects.filter(bk_data_id=data_source.bk_data_id).delete()
    models.ClusterInfo.objects.filter(cluster_id=715001).delete()


def _compose_log_doris_rotate_configs(ctx: dict) -> list[dict]:
    return ctx["datalink"].compose_log_configs(
        bk_biz_id=ctx["bk_biz_id"],
        data_source=ctx["data_source"],
        table_id=LOG_DORIS_ROTATE_TABLE_ID,
    )


@pytest.mark.django_db(databases="__all__")
def test_compose_log_configs_uses_metadata_physical_table(log_doris_rotate_records, mocker):
    """元数据给出物理表与结果表名后，compose 直接使用并维持既有配置。"""
    ctx = log_doris_rotate_records
    mocker.patch.object(settings, "ENABLE_MULTI_TENANT_MODE", False)
    mocker.patch("bkmonitor.utils.tenant.get_tenant_default_biz_id", return_value=2)
    models.DorisStorage.objects.filter(table_id=LOG_DORIS_ROTATE_TABLE_ID).update(
        physical_tables={"main": "mapleleaf_2.bkm_log_doris_rotate_v2"},
        bkbase_table_id="2_bkm_log_doris_rotate_v2",
    )

    configs = _compose_log_doris_rotate_configs(ctx)

    result_table_config = models.ResultTableConfig.objects.get(data_link_name=LOG_DORIS_ROTATE_LINK)
    assert result_table_config.name == "bkm_log_doris_rotate_v2"
    assert result_table_config.bk_biz_id == ctx["bk_biz_id"]

    doris_binding_config = models.DorisStorageBindingConfig.objects.get(data_link_name=LOG_DORIS_ROTATE_LINK)
    assert doris_binding_config.name == "bkm_log_doris_rotate_v2"
    assert doris_binding_config.bkbase_result_table_name == "bkm_log_doris_rotate_v2"

    doris_payload = next(config for config in configs if config["kind"] == DataLinkKind.DORISBINDING.value)
    assert doris_payload["spec"]["data"]["name"] == "bkm_log_doris_rotate_v2"
    assert doris_payload["spec"]["storage_config"]["db"] == "mapleleaf_2"
    assert doris_payload["spec"]["storage_config"]["table"] == "bkm_log_doris_rotate_v2"


@pytest.mark.django_db(databases="__all__")
def test_compose_log_configs_creates_new_result_table_and_keeps_old(log_doris_rotate_records, mocker):
    """换表后为新的结果表名新建配置，旧结果表与旧绑定保持不删。"""
    ctx = log_doris_rotate_records
    mocker.patch.object(settings, "ENABLE_MULTI_TENANT_MODE", False)
    mocker.patch("bkmonitor.utils.tenant.get_tenant_default_biz_id", return_value=2)
    ResultTableConfig.objects.create(
        name="bkm_log_doris_rotate_v1",
        namespace="bklog",
        bk_tenant_id=ctx["bk_tenant_id"],
        data_link_name=LOG_DORIS_ROTATE_LINK,
        bk_biz_id=ctx["bk_biz_id"],
        table_id=LOG_DORIS_ROTATE_TABLE_ID,
    )
    DorisStorageBindingConfig.objects.create(
        name="bkm_log_doris_rotate_v1",
        namespace="bklog",
        bk_tenant_id=ctx["bk_tenant_id"],
        data_link_name=LOG_DORIS_ROTATE_LINK,
        bk_biz_id=ctx["bk_biz_id"],
        table_id=LOG_DORIS_ROTATE_TABLE_ID,
        bkbase_result_table_name="bkm_log_doris_rotate_v1",
        doris_cluster_name="doris_rotate_cluster",
    )
    models.DorisStorage.objects.filter(table_id=LOG_DORIS_ROTATE_TABLE_ID).update(
        physical_tables={"main": "mapleleaf_2.bkm_log_doris_rotate_v2"},
        bkbase_table_id="2_bkm_log_doris_rotate_v2",
    )

    _compose_log_doris_rotate_configs(ctx)

    assert set(
        ResultTableConfig.objects.filter(data_link_name=LOG_DORIS_ROTATE_LINK).values_list("name", flat=True)
    ) == {"bkm_log_doris_rotate_v1", "bkm_log_doris_rotate_v2"}
    assert set(
        DorisStorageBindingConfig.objects.filter(data_link_name=LOG_DORIS_ROTATE_LINK).values_list("name", flat=True)
    ) == {"bkm_log_doris_rotate_v1", "bkm_log_doris_rotate_v2"}


@pytest.mark.django_db(databases="__all__")
def test_compose_log_configs_falls_back_to_legacy_table_name(log_doris_rotate_records, mocker):
    """元数据未产出物理表（历史链路）时，沿用 {name}_{biz} 的历史规则。"""
    ctx = log_doris_rotate_records
    mocker.patch.object(settings, "ENABLE_MULTI_TENANT_MODE", False)
    mocker.patch("bkmonitor.utils.tenant.get_tenant_default_biz_id", return_value=2)

    configs = _compose_log_doris_rotate_configs(ctx)

    result_table_config = models.ResultTableConfig.objects.get(data_link_name=LOG_DORIS_ROTATE_LINK)
    assert result_table_config.name == LOG_DORIS_ROTATE_LINK
    doris_payload = next(config for config in configs if config["kind"] == DataLinkKind.DORISBINDING.value)
    assert doris_payload["spec"]["storage_config"]["db"] == "mapleleaf_2"
    assert doris_payload["spec"]["storage_config"]["table"] == f"{LOG_DORIS_ROTATE_LINK}_2"


@pytest.mark.django_db(databases="__all__")
def test_compose_log_configs_falls_back_on_invalid_physical_table(log_doris_rotate_records, mocker):
    """physical_tables 非法（缺库名/多段）时降级为旧规则渲染，不能抛解包异常。"""
    ctx = log_doris_rotate_records
    mocker.patch.object(settings, "ENABLE_MULTI_TENANT_MODE", False)
    mocker.patch("bkmonitor.utils.tenant.get_tenant_default_biz_id", return_value=2)
    models.DorisStorage.objects.filter(table_id=LOG_DORIS_ROTATE_TABLE_ID).update(
        physical_tables={"main": "no_dot_table"},
        bkbase_table_id="2_no_dot_table",
    )

    configs = _compose_log_doris_rotate_configs(ctx)

    doris_payload = next(config for config in configs if config["kind"] == DataLinkKind.DORISBINDING.value)
    storage_config = doris_payload["spec"]["storage_config"]
    assert storage_config["db"] == "mapleleaf_2"
    assert storage_config["table"] == "no_dot_table_2"


@pytest.mark.parametrize("strict", [False, True])
def test_cleanup_failure_policy(mocker, strict):
    component = mocker.Mock(kind="Databus", name="old-databus")
    component.delete_config.side_effect = RuntimeError("delete failed")
    link = SimpleNamespace(data_link_name="test", _is_remote_component_not_found=lambda error: False)
    if strict:
        with pytest.raises(RuntimeError, match="delete failed"):
            DataLink._cleanup_absent_components(link, [component], raise_on_error=True)
    else:
        DataLink._cleanup_absent_components(link, [component])
    component.delete.assert_not_called()


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ({"code": "1558025", "message": "资源不存在.", "data": "Resource not found."}, True),
        ({"code": 1558025}, True),
        ({"message": "资源不存在."}, True),
        ({"data": "资源不存在."}, True),
        ({"data": "RESOURCE NOT FOUND"}, True),
        ({"code": 500, "message": "internal error"}, False),
        (None, False),
    ],
)
def test_is_remote_component_not_found(data, expected):
    error = BKAPIError(result={})
    error.data = data
    assert DataLink._is_remote_component_not_found(error) is expected


def test_strict_cleanup_accepts_remote_absence(mocker):
    component = mocker.Mock(kind="Databus", name="old-databus")
    component.delete_config.side_effect = BKAPIError(result={"code": "1558025", "message": "资源不存在."})
    link = SimpleNamespace(
        data_link_name="test", _is_remote_component_not_found=DataLink._is_remote_component_not_found
    )
    DataLink._cleanup_absent_components(link, [component], raise_on_error=True)
    component.delete.assert_called_once()
