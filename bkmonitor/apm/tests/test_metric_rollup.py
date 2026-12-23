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
from io import StringIO

import pytest
from django.core.management import call_command, CommandError

from apm.core.metric_rollup import _table_ids, sync_metric_rollup
from apm.models import ApmApplication, MetricDataSource
from apm.resources import CreateApplicationResource
from metadata.models import (
    ClusterInfo,
    DataSource,
    DataSourceResultTable,
    DorisStorage,
    ResultTable,
    ResultTableOption,
    TimeSeriesGroup,
)
from metadata.models.data_link import DataBusConfig, MetricDorisPipeline
from metadata.service.metric_doris import options_for
from metadata.service.metric_doris_reconcile import reconcile_pipeline
from metadata.tests.data_link.test_metric_doris import (
    create,
    modify,
    original_table as original_table,
    setup_links as setup_links,
)

pytestmark = pytest.mark.django_db(databases=["monitor_api", "default"])


@pytest.fixture
def application(request, mocker):
    source_table = request.getfixturevalue("original_table")
    mocker.patch("apm.core.metric_rollup.get_global_user", return_value="tester")
    ClusterInfo.objects.filter(pk=42).update(is_default_cluster=True)
    app = ApmApplication.objects.create(bk_biz_id=2, app_name="pay")
    attach_source(app, source_table)
    return app


def attach_source(app, table_id):
    group = TimeSeriesGroup.objects.create(
        bk_data_id=123456, bk_biz_id=app.bk_biz_id, table_id=table_id, time_series_group_name=app.app_name
    )
    return MetricDataSource.objects.create(
        bk_biz_id=app.bk_biz_id,
        app_name=app.app_name,
        bk_data_id=group.bk_data_id,
        time_series_group_id=group.pk,
        result_table_id=table_id,
    )


def command(action, app):
    out = StringIO()
    call_command("apm_metric_rollup", action, bk_biz_id=app.bk_biz_id, app_name=app.app_name, stdout=out)
    return json.loads(out.getvalue())


def table_ids(app):
    return _table_ids(app.pk, app.metric_datasource.bk_data_id)


def test_submit_and_cancel(application, mocker, django_capture_on_commit_callbacks):
    query = mocker.patch("core.drf_resource.api.unify_query.query_data")
    dispatch = mocker.patch("metadata.task.datalink.reconcile_metric_doris_rt.delay")
    source = application.metric_datasource
    route = ResultTableOption.create_option(
        source.result_table_id, "metric_rollup_query", [{"target_table_id": "other.minute"}], "tester", "system"
    )
    assert command("status", application) == {"enabled": False, "success": False}
    with django_capture_on_commit_callbacks(using="monitor_api", execute=True):
        result = command("request", application)
        dispatch.assert_not_called()
    assert dispatch.call_count == 2
    assert result == {"enabled": True, "success": False}
    raw_id, aggregate_id = table_ids(application)
    raw = ResultTable.objects.get(table_id=raw_id)
    aggregate = ResultTable.objects.get(table_id=aggregate_id)
    assert aggregate.metricdorispipeline.source == raw
    assert set(DorisStorage.objects.values_list("storage_cluster_id", "expire_days")) == {(42, 30)}
    assert all(not config for config in DorisStorage.objects.values_list("doris_storage_config", flat=True))
    ingest = options_for(raw)["metric_ingest"]
    assert len(ingest["metrics"]) == 8
    assert ingest["dimension_filters"] == {"app_name": "pay"}
    assert ingest["dimensions"]["target"] == "dimension_target"
    assert ingest["dimensions"]["11"] == "dimension_11"
    assert "le" in aggregate.metricdorispipeline.layout["labels"]
    assert set(options_for(aggregate)["metric_aggregate"]["without"]) == {"callee_ip", "caller_ip", "instance"}
    with django_capture_on_commit_callbacks(using="monitor_api", execute=True):
        assert result == command("request", application) == command("status", application)
    assert dispatch.call_count == 2
    assert command("cancel", application) == {"enabled": False, "success": False}
    assert command("cancel", application) == {"enabled": False, "success": False}
    assert not ResultTable.objects.filter(pk__in=[raw.pk, aggregate.pk], is_enable=True).exists()
    assert command("request", application) == result
    assert ResultTable.objects.filter(pk__in=[raw.pk, aggregate.pk], is_enable=True).count() == 2
    assert MetricDorisPipeline.objects.count() == 2
    query.assert_not_called()
    route.refresh_from_db()
    assert route.get_value() == [{"target_table_id": "other.minute"}]
    assert ResultTable.objects.get(table_id=source.result_table_id).is_enable
    assert DataBusConfig.objects.get(name="original_shipper").consumer_group == "existing_vm_group"


@pytest.mark.parametrize("requested", [False, True])
def test_new_application_records_request_before_metric_creation(mocker, requested):
    mocker.patch("apm.task.tasks.create_application_async.apply_async")
    params = {
        "bk_biz_id": 2,
        "app_name": "new",
        "app_alias": "new",
        "enabled_metric": True,
        "enabled_log": False,
        "enabled_trace": False,
        "enabled_profiling": False,
        "shared_datasource_types": [],
    }
    if requested:
        params["metric_rollup_requested"] = True
    serializer = CreateApplicationResource.RequestSerializer(data=params)
    serializer.is_valid(raise_exception=True)
    mocker.patch("apm.resources.ApplicationHelper.get_default_storage_config", return_value={})
    CreateApplicationResource().perform_request({**serializer.validated_data, "bk_tenant_id": "system"})
    app = ApmApplication.get_application(2, "new")
    assert app.metric_rollup_requested is requested
    assert command("status", app) == {"enabled": requested, "success": False}


def test_success_requires_both_tables_enabled_and_applied(application):
    command("request", application)
    raw_id, aggregate_id = table_ids(application)
    raw = MetricDorisPipeline.objects.filter(result_table__table_id=raw_id)
    aggregate = MetricDorisPipeline.objects.filter(result_table__table_id=aggregate_id)
    raw.update(phase="")
    aggregate.update(phase="apply", status_reason="apply failed")
    assert command("status", application) == {"enabled": True, "success": False}
    aggregate.update(phase="", status_reason="")
    assert command("status", application) == {"enabled": True, "success": True}
    raw.update(phase="wait")
    assert not command("status", application)["success"]
    raw.update(phase="")
    ResultTable.objects.filter(table_id=aggregate_id).update(is_enable=False)
    assert not command("status", application)["success"]


def test_cleared_configuration_is_not_success(application):
    command("request", application)
    raw_id, aggregate_id = table_ids(application)
    modify(aggregate_id, option={})
    MetricDorisPipeline.objects.filter(result_table__table_id__in=[raw_id, aggregate_id]).update(phase="")
    assert command("status", application) == {"enabled": True, "success": False}


def test_metric_lifecycle(application, mocker, django_capture_on_commit_callbacks):
    mocker.patch.object(MetricDataSource, "start")
    mocker.patch.object(MetricDataSource, "stop")
    command("request", application)
    tables = ResultTable.objects.filter(table_id__in=table_ids(application), is_enable=True)
    with django_capture_on_commit_callbacks(using="monitor_api", execute=True):
        application.stop_metric()
    assert command("status", application) == {"enabled": True, "success": False}
    assert not tables.exists()
    with django_capture_on_commit_callbacks(using="monitor_api", execute=True):
        application.start_metric()
    assert tables.count() == 2
    application.delete(hard=True)
    assert not tables.exists()


def test_reject_ambiguous_source_and_wrong_tenant(application):
    MetricDataSource.objects.create(bk_biz_id=3, app_name=application.app_name, bk_data_id=123456)
    with pytest.raises(CommandError, match="重复"):
        command("request", application)
    assert not command("status", application)["enabled"]
    ApmApplication.objects.filter(pk=application.pk).update(bk_tenant_id="other")
    with pytest.raises(CommandError, match="租户"):
        command("request", application)
    application.refresh_from_db()
    assert not application.metric_rollup_requested


def test_create_after_metric_and_retry_missing_default(application, mocker, django_capture_on_commit_callbacks):
    mocker.patch.object(MetricDataSource, "apply_datasource")
    mocker.patch("apm.models.application.ProfileDataSource.apply_datasource")
    application.metric_rollup_requested = True
    application.save(update_fields=["metric_rollup_requested"])
    ClusterInfo.objects.filter(pk=42).update(is_default_cluster=False)
    with django_capture_on_commit_callbacks(using="monitor_api", execute=True):
        application.apply_datasource(None, None)
    assert command("status", application) == {"enabled": True, "success": False}
    assert not MetricDorisPipeline.objects.exists()
    ClusterInfo.objects.filter(pk=43).update(is_default_cluster=True)
    with django_capture_on_commit_callbacks(using="monitor_api", execute=True):
        application.apply_datasource(None, None)
    assert command("status", application) == {"enabled": True, "success": False}
    assert DorisStorage.objects.filter(storage_cluster_id=43).count() == 2


def test_conflicting_aggregate_rolls_back_both_tables(application, django_capture_on_commit_callbacks, mocker):
    dispatch = mocker.patch("metadata.task.datalink.reconcile_metric_doris_rt.delay")
    conflict = f"timeseries_agg_apm_rpc_123456_{application.pk}_swip1m.__default__"
    create(conflict)
    with django_capture_on_commit_callbacks(using="monitor_api", execute=True):
        with pytest.raises(CommandError, match="不匹配"):
            command("request", application)
    dispatch.assert_not_called()
    assert command("status", application) == {"enabled": False, "success": False}
    assert not MetricDorisPipeline.objects.exists()
    assert DorisStorage.objects.get().table_id == conflict


def test_two_applications_sharing_a_source(application):
    other = ApmApplication.objects.create(bk_biz_id=2, app_name="other")
    source = application.metric_datasource
    MetricDataSource.objects.create(bk_biz_id=2, app_name=other.app_name, **source.to_json())
    command("request", application)
    command("request", other)
    raw_id, aggregate_id = table_ids(other)
    assert raw_id != table_ids(application)[0]
    command("cancel", application)
    raw = ResultTable.objects.get(table_id=raw_id)
    assert raw.is_enable and ResultTable.objects.get(table_id=aggregate_id).is_enable
    assert options_for(raw)["metric_ingest"]["dimension_filters"] == {"app_name": other.app_name}


def test_shared_raw_table_stays_enabled(application):
    command("request", application)
    raw_id, aggregate_id = table_ids(application)
    create("another.__default__")
    modify("another.__default__", option={"metric_aggregate": {"source_table_id": raw_id}})
    command("cancel", application)
    assert not ResultTable.objects.get(table_id=aggregate_id).is_enable
    assert ResultTable.objects.get(table_id=raw_id).is_enable


def test_change_data_id_does_not_leave_old_source_active(application):
    command("request", application)
    before = table_ids(application)
    MetricDorisPipeline.objects.filter(result_table__table_id__in=before).update(phase="")
    assert command("status", application)["success"]
    source = application.metric_datasource
    new_id = source.bk_data_id + 1
    new_table = "secondary.__default__"
    DataSource.objects.create(
        bk_data_id=new_id,
        data_name="second_source",
        mq_cluster_id=41,
        mq_config_id=2,
        is_custom_source=False,
        etl_config="bk_standard_v2_time_series",
    )
    ResultTable.objects.create(
        table_id=new_table, bk_biz_id=2, default_storage="influxdb", is_custom_table=True, schema_type="free"
    )
    DataSourceResultTable.objects.create(table_id=new_table, bk_data_id=new_id)
    TimeSeriesGroup.objects.filter(pk=source.time_series_group_id).update(bk_data_id=new_id, table_id=new_table)
    MetricDataSource.objects.filter(pk=source.pk).update(bk_data_id=new_id, result_table_id=new_table)
    assert command("status", application) == {"enabled": True, "success": False}
    sync_metric_rollup(application.pk)
    after = _table_ids(application.pk, new_id)
    assert not command("status", application)["success"]
    assert not ResultTable.objects.filter(table_id__in=before, is_enable=True).exists()
    assert ResultTable.objects.filter(table_id__in=after, is_enable=True).count() == 2
    assert DataSourceResultTable.objects.filter(table_id__in=after, bk_data_id=new_id).count() == 2


def test_wrong_source_is_rejected_but_cancel_still_works(application):
    command("request", application)
    raw_id, aggregate_id = table_ids(application)
    MetricDataSource.objects.filter(pk=application.metric_datasource.pk).update(bk_data_id=1)
    with pytest.raises(CommandError, match="时序组"):
        command("request", application)
    command("cancel", application)
    assert not ResultTable.objects.get(table_id=raw_id).is_enable
    assert not ResultTable.objects.get(table_id=aggregate_id).is_enable


# AbstractRecordModel.delete 使用本地时间写入软删除时间。
@pytest.mark.filterwarnings("ignore:DateTimeField ApmApplication.update_time received a naive datetime:RuntimeWarning")
def test_unrequested_application_skips_metadata(application, mocker, django_capture_on_commit_callbacks):
    tenant = mocker.patch("apm.core.metric_rollup.bk_biz_id_to_bk_tenant_id")
    mocker.patch.object(MetricDataSource, "start")
    mocker.patch.object(MetricDataSource, "stop")
    with django_capture_on_commit_callbacks(using="monitor_api", execute=True):
        application.stop_metric()
        application.start_metric()
    application.delete()
    assert not ApmApplication.objects.filter(pk=application.pk).exists()
    tenant.assert_not_called()
    assert not MetricDorisPipeline.objects.exists()


def test_metadata_creates_independent_consumer(application, request, mocker):
    _, remote = request.getfixturevalue("setup_links")
    connection = mocker.patch("metadata.service.doris_job.connect_cluster")
    connection.return_value.cursor.return_value.__enter__.return_value.fetchone.return_value = {
        "Create Table": '"dynamic_partition.start" = "-30"'
    }
    command("request", application)
    raw_id, aggregate_id = table_ids(application)
    raw = MetricDorisPipeline.objects.get(result_table__table_id=raw_id)
    reconcile_pipeline(raw.pk)
    raw.refresh_from_db()
    assert (raw.phase, raw.status_reason) == ("", "")
    bus = remote["bklog", "databuses", raw.output.name]
    assert bus["spec"]["consumerGroup"] != DataBusConfig.objects.get(name="original_shipper").consumer_group
    assert bus["metadata"]["annotations"]["task_stopped"] == "false"
    assert MetricDorisPipeline.objects.get(result_table__table_id=aggregate_id).phase == "plan"
