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
from django.core.exceptions import ObjectDoesNotExist
from django.core.management import call_command, CommandError

from apm.core.metric_precalculation import _table_ids, sync_metric_precalculation
from apm.models import ApmApplication, MetricDataSource
from apm.resources import CreateApplicationResource

pytestmark = pytest.mark.django_db(databases=["monitor_api", "default"])


@pytest.fixture
def application(mocker):
    mocker.patch("apm.core.metric_precalculation.get_global_user", return_value="tester")
    app = ApmApplication.objects.create(bk_biz_id=2, app_name="pay")
    MetricDataSource.objects.create(bk_biz_id=app.bk_biz_id, app_name=app.app_name, bk_data_id=123456)
    return app


@pytest.fixture
def metadata(mocker):
    api = mocker.Mock()
    mocker.patch("apm.core.metric_precalculation.resource", new=mocker.Mock(metadata=api))
    api.query_result_table_source.side_effect = ObjectDoesNotExist
    api.query_data_link_metadata.return_value = []
    api.query_data_source.return_value = {"result_table_list": []}
    return api


def command(action, app):
    out = StringIO()
    call_command("apm_metric_precalculation", action, bk_biz_id=app.bk_biz_id, app_name=app.app_name, stdout=out)
    return json.loads(out.getvalue())


def test_request_with_only_data_id(application, metadata):
    assert command("status", application) == {"enabled": False, "success": False}
    assert command("request", application) == {"enabled": True, "success": False}
    raw, aggregate = [call.kwargs for call in metadata.create_result_table.call_args_list]
    assert raw["bk_data_id"] == aggregate["bk_data_id"] == 123456
    assert raw["bk_tenant_id"] == aggregate["bk_tenant_id"] == application.bk_tenant_id
    assert raw["bk_biz_id"] == aggregate["bk_biz_id"] == application.bk_biz_id
    ingest = raw["option"]["metric_ingest"]
    assert len(ingest["metrics"]) == 8
    assert ingest["dimension_filters"] == {"app_name": "pay"}
    assert ingest["dimensions"]["target"] == "dimension_target"
    assert ingest["dimensions"]["11"] == "dimension_11"
    assert "le" in ingest["dimensions"]
    assert aggregate["option"]["metric_aggregate"] == {
        "source_table_id": raw["table_id"],
        "without": ["callee_ip", "caller_ip", "instance"],
        "window_minutes": 1,
        "output_prefix": "sum_without_ip_",
    }
    assert all("default_storage_config" not in table for table in (raw, aggregate))
    metadata.modify_result_table.assert_not_called()


@pytest.fixture
def tables(application, metadata):
    command("request", application)
    tables = {
        c.kwargs["table_id"]: {**c.kwargs, "is_enable": True} for c in metadata.create_result_table.call_args_list
    }

    def query(**params):
        if params["table_id"] not in tables:
            raise ObjectDoesNotExist
        return tables[params["table_id"]]

    def modify(table_id, is_enable, **kwargs):
        tables[table_id]["is_enable"] = is_enable

    metadata.query_result_table_source.side_effect = query
    metadata.modify_result_table.side_effect = modify
    return tables


@pytest.fixture
def published(application, metadata, tables):
    rows = {
        table_id: {
            "bk_tenant_id": application.bk_tenant_id,
            "data_id": 123456,
            "result_table_id": table_id,
            "is_result_table_enabled": True,
            "bkbase_status": "Ok",
            "bkbase_table_id": table_id,
        }
        for table_id in tables
    }
    metadata.query_data_link_metadata.side_effect = lambda **params: [rows[params["result_table_id"]]]
    return rows


def test_status_requires_both_published_tables(application, published):
    assert command("status", application) == {"enabled": True, "success": True}


@pytest.mark.parametrize(
    "table,field,value",
    [
        (0, "bk_tenant_id", "other"),
        (1, "data_id", 7),
        (0, "bkbase_table_id", None),
        (1, "bkbase_status", "Initializing"),
        (0, "is_result_table_enabled", False),
    ],
)
def test_unconfirmed_access(application, published, table, field, value):
    list(published.values())[table][field] = value
    assert command("status", application) == {"enabled": True, "success": False}


def test_cancel_and_reenable(application, metadata, tables):
    raw, aggregate = tables
    assert command("cancel", application) == {"enabled": False, "success": False}
    command("request", application)
    assert [(c.kwargs["table_id"], c.kwargs["is_enable"]) for c in metadata.modify_result_table.call_args_list] == [
        (aggregate, False),
        (raw, False),
        (raw, True),
        (aggregate, True),
    ]
    assert all("option" not in c.kwargs for c in metadata.modify_result_table.call_args_list)


def test_shared_raw_table_stays_enabled(application, metadata, tables):
    raw, aggregate = tables
    metadata.query_data_source.return_value = {
        "result_table_list": [{"result_table": "other", "option": {"metric_aggregate": {"source_table_id": raw}}}]
    }
    command("cancel", application)
    metadata.modify_result_table.assert_called_once_with(
        bk_tenant_id=application.bk_tenant_id, table_id=aggregate, operator="tester", is_enable=False
    )


def test_conflicting_table_is_not_taken_over(application, metadata, tables):
    tables[next(reversed(tables))]["option"] = {}
    with pytest.raises(CommandError, match="不匹配"):
        command("cancel", application)
    metadata.modify_result_table.assert_not_called()
    application.refresh_from_db()
    assert application.metric_precalculation_requested


def test_change_data_id(application, metadata, tables):
    MetricDataSource.objects.filter(pk=application.metric_datasource.pk).update(bk_data_id=123457)
    assert not command("status", application)["success"]

    sync_metric_precalculation(application.pk)
    assert [c.kwargs["table_id"] for c in metadata.modify_result_table.call_args_list] == list(reversed(tables))
    assert [c.kwargs["table_id"] for c in metadata.create_result_table.call_args_list[-2:]] == list(
        _table_ids(application.pk, 123457)
    )


def test_cancel_after_removing_metric_source(application, metadata, tables):
    application.metric_datasource.delete()
    assert command("cancel", application) == {"enabled": False, "success": False}
    assert [c.kwargs["table_id"] for c in metadata.modify_result_table.call_args_list] == list(reversed(tables))
    assert all(not table["is_enable"] for table in tables.values())
    application.refresh_from_db()
    assert application.metric_precalculation_data_id is None


def test_metric_lifecycle(application, metadata, tables, mocker, django_capture_on_commit_callbacks):
    mocker.patch.object(MetricDataSource, "start")
    mocker.patch.object(MetricDataSource, "stop")
    with django_capture_on_commit_callbacks(using="monitor_api", execute=True):
        application.stop_metric()
    assert command("status", application) == {"enabled": True, "success": False}
    with django_capture_on_commit_callbacks(using="monitor_api", execute=True):
        application.start_metric()
    application.delete(hard=True)
    assert [c.kwargs["is_enable"] for c in metadata.modify_result_table.call_args_list] == [
        False,
        False,
        True,
        True,
        False,
        False,
    ]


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
        params["metric_precalculation_requested"] = True
    serializer = CreateApplicationResource.RequestSerializer(data=params)
    serializer.is_valid(raise_exception=True)
    mocker.patch("apm.resources.ApplicationHelper.get_default_storage_config", return_value={})
    CreateApplicationResource().perform_request({**serializer.validated_data, "bk_tenant_id": "system"})
    app = ApmApplication.get_application(2, "new")
    assert app.metric_precalculation_requested is requested
    assert command("status", app) == {"enabled": requested, "success": False}


def test_reject_ambiguous_source_and_wrong_tenant(application):
    MetricDataSource.objects.create(bk_biz_id=3, app_name=application.app_name, bk_data_id=123456)
    with pytest.raises(CommandError, match="重复"):
        command("request", application)
    assert not command("status", application)["enabled"]
    ApmApplication.objects.filter(pk=application.pk).update(bk_tenant_id="other")
    with pytest.raises(CommandError, match="租户"):
        command("request", application)
    application.refresh_from_db()
    assert not application.metric_precalculation_requested


# AbstractRecordModel.delete 使用本地时间写入软删除时间。
@pytest.mark.filterwarnings("ignore:DateTimeField ApmApplication.update_time received a naive datetime:RuntimeWarning")
def test_unrequested_application_skips_metadata(application, metadata, mocker, django_capture_on_commit_callbacks):
    tenant = mocker.patch("apm.core.metric_precalculation.bk_biz_id_to_bk_tenant_id")
    mocker.patch.object(MetricDataSource, "start")
    mocker.patch.object(MetricDataSource, "stop")
    with django_capture_on_commit_callbacks(using="monitor_api", execute=True):
        application.stop_metric()
        application.start_metric()
    application.delete()
    assert not ApmApplication.objects.filter(pk=application.pk).exists()
    tenant.assert_not_called()
    assert not metadata.mock_calls
