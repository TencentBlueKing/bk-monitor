"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from io import StringIO

import pytest
from django.core.management import call_command, CommandError
from django.utils import timezone

from apm.core.metric_rollup import rpc, tables
from apm.core.metric_rollup.service import configure, reconcile
from apm.models import ApmApplication, MetricDataSource, MetricRollupBinding
from apm.task.tasks import reconcile_metric_rollup, schedule_metric_rollup
from metadata.models import ResultTable, ResultTableOption, TimeSeriesGroup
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
def application(request, mocker):
    table_id = request.getfixturevalue("original_table")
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


def test_reentrant_commands_and_lifecycle(application, mocker):
    probe = mocker.patch("core.drf_resource.api.unify_query.query_data")
    publish = mocker.patch("metadata.models.space.space_table_id_redis.SpaceTableIDRedis.push_table_id_detail")
    source = application.metric_datasource.result_table_id
    route = ResultTableOption.create_option(
        source, ResultTableOption.OPTION_METRIC_ROLLUP_QUERY, [{"target_table_id": "other.minute"}], "test", "system"
    )
    assert "未接入" in command("stop")
    with pytest.raises(CommandError, match="cluster-id"):
        command("start")
    command("start", cluster_id=42)
    command("start")
    binding = MetricRollupBinding.objects.get(pk=application.pk)
    assert tick(binding) == "starting_raw"
    raw = pipeline(binding.raw_table_id)
    ingest = options_for(raw.result_table)["metric_ingest"]
    assert len(ingest["metrics"]) == 8
    assert ingest["dimension_filters"] == {"app_name": "pay"}
    assert ingest["dimensions"]["target"] == "dimension_target"
    assert ingest["dimensions"]["11"] == "dimension_11"
    assert tick(binding) == "starting_raw"
    assert MetricDorisPipeline.objects.count() == 1
    finish(binding.raw_table_id)
    assert tick(binding) == "starting_aggregate"
    agg = pipeline(binding.aggregate_table_id)
    assert agg.source_id == raw.pk
    assert "le" in agg.layout["labels"]
    assert not set(rpc.WITHOUT).intersection(agg.layout["labels"])
    assert tick(binding) == "starting_aggregate"
    finish(binding.aggregate_table_id)
    assert tick(binding) == "configured"
    assert binding.next_check is None
    assert "status=configured" in command("status")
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
    assert tick(binding) == "starting_aggregate"
    finish(binding.aggregate_table_id)
    assert tick(binding) == "configured"
    assert pipeline(binding.raw_table_id).pk == raw.pk
    assert pipeline(binding.aggregate_table_id).pk == agg.pk
    assert MetricDorisPipeline.objects.count() == 2
    probe.assert_not_called()
    publish.assert_not_called()
    route.refresh_from_db()
    assert route.get_value() == [{"target_table_id": "other.minute"}]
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


def test_reject_changed_aggregate_declaration(application):
    binding = configure(application, True, 42)
    assert tick(binding) == "starting_raw"
    finish(binding.raw_table_id)
    assert tick(binding) == "starting_aggregate"
    agg = pipeline(binding.aggregate_table_id)
    option = options_for(agg.result_table)["metric_aggregate"]
    modify(binding.aggregate_table_id, option={"metric_aggregate": {**option, "output_prefix": "changed_"}})
    finish(binding.aggregate_table_id)
    with pytest.raises(ValueError, match="声明"):
        tick(binding)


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


def test_stop_supersedes_queued_start(application):
    binding = configure(application, True, 42)
    assert tick(binding) == "starting_raw"
    finish(binding.raw_table_id)
    configure(application, False, None)
    reconcile(binding)
    assert MetricDorisPipeline.objects.count() == 1
    assert pipeline(binding.raw_table_id).result_table.is_enable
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
