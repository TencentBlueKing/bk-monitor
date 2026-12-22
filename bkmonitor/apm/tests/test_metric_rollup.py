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
from datetime import timedelta
from io import StringIO

import pytest
from django.core.management import call_command, CommandError
from django.utils import timezone

from apm.core.metric_rollup import query, rpc, tables
from apm.core.metric_rollup.service import configure
from apm.models import ApmApplication, MetricDataSource, MetricRollupBinding
from apm.task.tasks import reconcile_metric_rollup, schedule_metric_rollup
from metadata.models import ResultTable, TimeSeriesGroup
from metadata.models.data_link import DataBusConfig, MetricDorisPipeline
from metadata.service.metric_doris import options_for
from metadata.tests.data_link.test_metric_doris import (
    create,
    modify,
    original_table as original_table,
    setup_links as setup_links,
)

pytestmark = pytest.mark.django_db(databases=["monitor_api", "default"])


@pytest.fixture
def application(request, mocker, settings):
    table_id = request.getfixturevalue("original_table")
    settings.APM_CUSTOM_METRIC_SDK_MAPPING_CONFIG = {}
    mocker.patch.object(tables, "get_global_user", return_value="tester")
    app = ApmApplication.objects.create(bk_biz_id=2, app_name="pay")
    group = TimeSeriesGroup.objects.create(
        bk_data_id=123456, bk_biz_id=2, table_id=table_id, time_series_group_name="pay"
    )
    MetricDataSource.objects.create(
        bk_biz_id=2, app_name="pay", bk_data_id=123456, time_series_group_id=group.pk, result_table_id=table_id
    )
    return app


def command(action, **options):
    out = StringIO()
    call_command("apm_metric_rollup", action, bk_biz_id=2, app_name="pay", stdout=out, **options)
    return out.getvalue()


def tick(binding):
    MetricRollupBinding.objects.filter(pk=binding.pk).update(next_check=timezone.now())
    reconcile_metric_rollup.run(binding.pk)
    binding.refresh_from_db()
    return binding.status


def pipeline(table_id):
    return MetricDorisPipeline.objects.get(result_table__table_id=table_id)


def finish(table_id):
    MetricDorisPipeline.objects.filter(result_table__table_id=table_id).update(phase="")


def test_reentrant_commands_and_lifecycle(application, mocker, settings):
    probe = mocker.patch.object(query, "has_samples", return_value=False)
    assert "未接入" in command("stop")
    with pytest.raises(CommandError, match="cluster-id"):
        command("start")
    command("start", cluster_id=42)
    command("start")
    with pytest.raises(CommandError, match="就绪"):
        command("route-on", available_from=60)
    binding = MetricRollupBinding.objects.get(pk=application.pk)
    assert tick(binding) == "starting_raw"
    raw = pipeline(binding.raw_table_id)
    ingest = options_for(raw.result_table)["metric_ingest"]
    assert len(ingest["metrics"]) == 8
    assert ingest["dimension_filters"] == {"app_name": "pay"}
    assert ingest["dimensions"]["target"] == "dimension_target"
    assert ingest["dimensions"]["11"] == "dimension_11"
    assert tick(binding) == "starting_raw"
    probe.assert_not_called()
    finish(binding.raw_table_id)
    assert tick(binding) == "waiting_for_raw_samples"
    assert MetricDorisPipeline.objects.count() == 1
    probe.return_value = True
    assert tick(binding) == "starting_aggregate"
    agg = pipeline(binding.aggregate_table_id)
    assert agg.source_id == raw.pk
    assert "le" in agg.layout["labels"]
    assert not set(rpc.WITHOUT).intersection(agg.layout["labels"])
    finish(binding.aggregate_table_id)
    assert tick(binding) == "ready"
    assert binding.next_check is None
    patch = json.loads(command("mapping"))
    config = patch["2-pay"]["pre_calculate"]
    assert not config["enabled"]
    for name in ingest["metrics"]:
        rule = config["metrics"][name][0]
        assert rule["metric"] == "metric_value"
        assert rule["filter_dict"] == {"metric_name__eq": ["sum_without_ip_" + name]}
        assert rule["drop_labels"] == ["callee_ip", "caller_ip", "instance"]
    config["enabled"] = True
    settings.APM_CUSTOM_METRIC_SDK_MAPPING_CONFIG = patch
    with pytest.raises(CommandError, match="pre_calculate"):
        command("stop")
    config["enabled"] = False
    command("stop")
    command("stop")
    assert tick(binding) == "stopping_aggregate"
    assert not pipeline(binding.aggregate_table_id).result_table.is_enable
    assert tick(binding) == "stopping_aggregate"
    assert pipeline(binding.raw_table_id).result_table.is_enable
    finish(binding.aggregate_table_id)
    assert tick(binding) == "stopping_raw"
    finish(binding.raw_table_id)
    assert tick(binding) == "stopped"
    command("start")
    assert tick(binding) == "starting_raw"
    finish(binding.raw_table_id)
    probe.return_value = False
    assert tick(binding) == "waiting_for_raw_samples"
    probe.return_value = True
    assert tick(binding) == "starting_aggregate"
    assert pipeline(binding.raw_table_id).pk == raw.pk
    assert pipeline(binding.aggregate_table_id).pk == agg.pk
    assert MetricDorisPipeline.objects.count() == 2
    assert application.metric_datasource.result_table_id == "original.__default__"
    assert ResultTable.objects.get(table_id="original.__default__").is_enable
    assert DataBusConfig.objects.get(name="original_shipper").consumer_group == "existing_vm_group"


def test_reject_wrong_cluster_ambiguous_source_and_conflict(application):
    with pytest.raises(ValueError, match="集群"):
        configure(application, True, 41)
    other = MetricDataSource.objects.create(bk_data_id=123456, bk_biz_id=3, app_name="pay")
    with pytest.raises(ValueError, match="重复"):
        configure(application, True, 42)
    other.delete()
    binding = configure(application, True, 42)
    with pytest.raises(ValueError, match="迁移"):
        configure(application, True, 43)
    ResultTable.objects.create(
        table_id=binding.raw_table_id, bk_tenant_id="system", bk_biz_id=2, default_storage="doris", is_custom_table=True
    )
    with pytest.raises(ValueError, match="归属"):
        tick(binding)
    assert not MetricDorisPipeline.objects.exists()


def test_default_only_applies_to_new_applications(application, mocker, settings):
    mocker.patch("apm.task.tasks.create_application_async.apply_async")
    mocker.patch.object(MetricDataSource, "start")
    mocker.patch.object(MetricDataSource, "stop")
    settings.APM_METRIC_ROLLUP_DEFAULT_CLUSTERS = {"system": 42}
    application.start_metric()
    assert not MetricRollupBinding.objects.exists()
    result = ApmApplication.create_application("system", 2, "new", "new", "", {})
    app = ApmApplication.objects.get(pk=result["application_id"])
    binding = MetricRollupBinding.objects.get(pk=app.pk)
    assert binding.cluster_id == 42 and binding.next_check is None
    app.stop_metric()
    reconcile_metric_rollup.run(app.pk)
    binding.refresh_from_db()
    assert binding.status == "stopped" and binding.enabled
    configure(app, False, None)
    app.start_metric()
    dispatch = mocker.patch.object(reconcile_metric_rollup, "delay")
    schedule_metric_rollup.run()
    dispatch.assert_called_once_with(app.pk)
    reconcile_metric_rollup.run(app.pk)
    binding.refresh_from_db()
    assert not binding.enabled and not binding.next_check
    assert not MetricDorisPipeline.objects.exists()


@pytest.mark.parametrize(("value", "partial", "expected"), [(None, False, False), (0, False, True), (12, True, False)])
def test_sample_gate(value, partial, expected, mocker):
    probe = mocker.patch(
        "apm.core.metric_rollup.query.api.unify_query.query_data",
        return_value={
            "series": [{"columns": ["_time", "_value"], "values": [[1, value]]}],
            "status": {"is_partial": partial},
        },
    )
    mocker.patch.object(query, "bk_biz_id_to_space_uid", return_value="bkcc__2")
    binding = MetricRollupBinding(
        bk_tenant_id="system", bk_biz_id=2, app_name="pay", started_at=timezone.now() - timedelta(minutes=1)
    )
    assert query.has_samples(binding, "logical") is expected
    assert probe.call_args.kwargs["query_list"][0]["table_id"] == "logical"


@pytest.fixture
def ready_binding(application, mocker):
    mocker.patch.object(query, "has_samples", return_value=True)
    binding = configure(application, True, 42)
    assert tick(binding) == "starting_raw"
    finish(binding.raw_table_id)
    binding.started_at = timezone.now() - timedelta(hours=1)
    binding.save()
    assert tick(binding) == "starting_aggregate"
    finish(binding.aggregate_table_id)
    assert tick(binding) == "ready"
    return binding


def test_route_checks_current_tables_and_source(ready_binding):
    end = int(timezone.now().timestamp()) // 60 * 60 - 600
    shared = MetricDataSource.objects.create(
        bk_biz_id=3, app_name="other", result_table_id=ready_binding.source_table_id
    )
    with pytest.raises(CommandError, match="共享原指标表"):
        command("route-on", available_from=end)
    shared.delete()

    agg = pipeline(ready_binding.aggregate_table_id)
    option = options_for(agg.result_table)["metric_aggregate"]
    modify(ready_binding.aggregate_table_id, option={"metric_aggregate": {**option, "output_prefix": "changed_"}})
    finish(ready_binding.aggregate_table_id)
    with pytest.raises(CommandError, match="声明"):
        command("route-on", available_from=end)
    ready_binding.refresh_from_db()
    assert ready_binding.available_from is None and not ready_binding.publish_pending


def test_rollup_opt_in_and_disable_before_stop(ready_binding, mocker):
    option_model = query.ResultTableOption
    name = option_model.OPTION_METRIC_ROLLUP_QUERY
    other = {"target_table_id": "other.minute", "metrics": ["other"]}
    option = option_model.create_option("original.__default__", name, [other], "test", "system")
    publish = mocker.patch.object(query.SpaceTableIDRedis, "push_table_id_detail")
    binding = ready_binding
    end = int(timezone.now().timestamp()) // 60 * 60 - 600
    option.refresh_from_db()
    assert option.get_value() == [other]
    with pytest.raises(CommandError, match="完整分钟"):
        command("route-on", available_from=end + 1)
    command("route-on", available_from=end)
    command("route-on", available_from=end)
    publish.assert_not_called()
    tick(binding)
    publish.assert_called_once_with(bk_tenant_id="system", table_id_list=["original.__default__"], is_publish=True)
    option.refresh_from_db()
    previous, rule = option.get_value()
    assert previous == other
    assert rule["target_table_id"] == binding.aggregate_table_id
    assert rule["window"] == "1m" and rule["available_from"] == end
    mapping = rule["rewrite"]["dimensions"]["mapping"]
    assert mapping["le"] == "le" and mapping["service_name"] == "service_name"
    assert not set(mapping).intersection(rpc.WITHOUT)
    for metric in rpc.METRICS:
        assert rule["rewrite"]["metrics"][metric] == {
            "field": "metric_value",
            "filters": {"metric_name": "sum_without_ip_" + metric},
            "aggregate_method": "sum",
        }
    command("route-off")
    tick(binding)
    option.refresh_from_db()
    assert option.get_value() == [other]
    command("route-on", available_from=end)
    tick(binding)
    command("stop")
    tick(binding)
    assert binding.publish_pending and not binding.available_from
    option.refresh_from_db()
    assert option.get_value() == [other]
    publish.side_effect = RuntimeError("refresh")
    with pytest.raises(RuntimeError):
        tick(binding)
    assert pipeline(binding.aggregate_table_id).result_table.is_enable
    publish.side_effect = None
    tick(binding)
    assert not binding.publish_pending
    assert tick(binding) == "stopping_aggregate"


def test_default_is_applied_after_metric_and_retry_preserves_vm(application, mocker, settings):
    settings.APM_METRIC_ROLLUP_DEFAULT_CLUSTERS = {"system": 42}
    mocker.patch("apm.task.tasks.create_application_async.apply_async")
    mocker.patch("apm.models.application.ProfileDataSource.apply_datasource")
    mocker.patch.object(MetricDataSource, "apply_datasource")
    app_id = ApmApplication.create_application("system", 2, "new", "new", "", {})["application_id"]
    app = ApmApplication.objects.get(pk=app_id)
    app.apply_datasource(None, None)
    with pytest.raises(ValueError, match="未就绪"):
        reconcile_metric_rollup.run(app.pk)
    binding = MetricRollupBinding.objects.get(pk=app.pk)
    assert binding.status == "error:ValueError" and binding.next_check > timezone.now()
    assert not MetricDorisPipeline.objects.exists()
    ds = application.metric_datasource
    MetricDataSource.objects.create(
        bk_biz_id=2,
        app_name="new",
        bk_data_id=ds.bk_data_id,
        time_series_group_id=ds.time_series_group_id,
        result_table_id=ds.result_table_id,
    )
    app.apply_datasource(None, None)
    reconcile_metric_rollup.run(app.pk)
    binding.refresh_from_db()
    assert binding.status == "starting_raw"
    assert binding.bk_data_id == ds.bk_data_id
    assert options_for(pipeline(binding.raw_table_id).result_table)["metric_ingest"]["dimension_filters"] == {
        "app_name": "new"
    }
    app_id = app.pk
    app.delete(hard=True)
    reconcile_metric_rollup.run(app_id)
    assert not pipeline(binding.raw_table_id).result_table.is_enable


@pytest.mark.parametrize("failed", [False, True])
def test_stop_during_sample_probe_wins(application, mocker, failed):
    binding = configure(application, True, 42)
    assert tick(binding) == "starting_raw"
    finish(binding.raw_table_id)

    def stop(*args):
        configure(application, False, None)
        if failed:
            raise RuntimeError("probe")
        return True

    mocker.patch.object(query, "has_samples", side_effect=stop)
    if failed:
        with pytest.raises(RuntimeError, match="probe"):
            tick(binding)
        binding.refresh_from_db()
        assert binding.next_check <= timezone.now()
    else:
        tick(binding)
    assert not binding.enabled
    assert MetricDorisPipeline.objects.count() == 1
    assert tick(binding) == "stopping_raw"


def test_other_aggregate_prevents_raw_shutdown(application):
    binding = configure(application, True, 42)
    assert tick(binding) == "starting_raw"
    finish(binding.raw_table_id)
    other = "other_agg.__default__"
    create(other)
    modify(other, option={"metric_aggregate": {"source_table_id": binding.raw_table_id}})
    configure(application, False, None)
    assert tick(binding) == "waiting_for_dependents"
    assert pipeline(binding.raw_table_id).result_table.is_enable
