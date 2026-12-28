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

from apm.constants import DATABASE_CONNECTION_NAME
from apm.models import ApmApplication, MetricDataSource

pytestmark = pytest.mark.django_db(databases=[DATABASE_CONNECTION_NAME])


@pytest.fixture
def application(mocker):
    mocker.patch("apm.core.metric_rollup.bk_biz_id_to_bk_tenant_id", return_value="tenant-a")
    mocker.patch("apm.core.metric_rollup.get_global_user", return_value="tester")
    app = ApmApplication.objects.create(bk_biz_id=2, app_name="pay")
    MetricDataSource.objects.create(bk_biz_id=app.bk_biz_id, app_name=app.app_name, bk_data_id=123456)
    return app


@pytest.fixture
def metadata(mocker):
    api = mocker.Mock()
    mocker.patch("apm.core.metric_rollup.resource", new=mocker.Mock(metadata=api))
    api.query_result_table_source.side_effect = ObjectDoesNotExist
    api.query_metric_rollup.return_value = {"success": False}
    api.query_data_source.return_value = {"result_table_list": []}
    return api


def command(action, app, *args):
    out = StringIO()
    call_command("apm_metric_rollup", action, *args, bk_biz_id=app.bk_biz_id, app_name=app.app_name, stdout=out)
    return json.loads(out.getvalue())


def test_request_with_only_data_id(application, metadata):
    assert command("status", application) == {"enabled": False, "success": False}
    assert command("request", application) == {"enabled": True, "success": False}
    raw, aggregate = [call.kwargs for call in metadata.create_result_table.call_args_list]
    assert raw["bk_data_id"] == aggregate["bk_data_id"] == 123456
    assert raw["bk_tenant_id"] == aggregate["bk_tenant_id"] == "tenant-a"
    assert raw["bk_biz_id"] == aggregate["bk_biz_id"] == application.bk_biz_id
    ingest = raw["option"]["metric_ingest"]
    assert "query_table_id" not in ingest
    assert len(ingest["metrics"]) == 8
    assert ingest["dimension_filters"] == {"app_name": "pay"}
    dimensions = ingest["dimensions"]
    assert dimensions["target"] == "dimension_target"
    assert {"app_name", "scope_name", "service_name", "le", "caller_ip", "callee_ip", "instance"} <= dimensions.keys()
    assert dimensions.keys().isdisjoint({"monitor_name", "node", "max_field", "_group", "11"})
    assert aggregate["option"]["metric_aggregate"] == {
        "source_table_id": raw["table_id"],
        "query_table_id": "auto",
        "without": ["callee_ip", "caller_ip", "instance", "target"],
        "window_minutes": 1,
        "output_prefix": "sum_without_ip_",
        "time_function": "increase",
    }
    assert raw["default_storage_config"] == {"expire_days": 1}
    assert not aggregate.get("default_storage_config")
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

    def modify(table_id, is_enable, option=None, **kwargs):
        tables[table_id]["is_enable"] = is_enable
        if option is not None:
            tables[table_id]["option"] = option

    metadata.query_result_table_source.side_effect = query
    metadata.modify_result_table.side_effect = modify
    return tables


@pytest.mark.parametrize("legacy_route", [{}, {"query_table_id": "original.__default__"}])
def test_request_switches_to_auto_once(application, metadata, tables, legacy_route):
    _, aggregate = tables
    command("request", application, "--delta", "order")
    options = tables[aggregate]["option"]
    options["need_add_time"] = False
    stored = options["metric_aggregate"]
    stored["lookback_minutes"] = 20
    stored.pop("query_table_id", None)
    stored.update(legacy_route)
    expected = {**options, "metric_aggregate": {**stored, "query_table_id": "auto"}}

    metadata.reset_mock()
    command("request", application)
    command("request", application)
    metadata.create_result_table.assert_not_called()
    metadata.modify_result_table.assert_called_once_with(
        bk_tenant_id="tenant-a", table_id=aggregate, operator="tester", is_enable=True, option=expected
    )


@pytest.mark.parametrize("success", [False, True])
def test_status_uses_aggregate_result(application, metadata, tables, success):
    _, aggregate = tables
    metadata.query_metric_rollup.reset_mock()
    metadata.query_metric_rollup.return_value = {"success": success}
    assert command("status", application) == {"enabled": True, "success": success}
    metadata.query_metric_rollup.assert_called_once_with(bk_tenant_id="tenant-a", table_id=aggregate)


@pytest.mark.parametrize("flag", ["--delta", "--cumulative"])
def test_mixed_services(application, metadata, flag):
    command("request", application, flag, "user", "order", "user")
    aggregate = metadata.create_result_table.call_args.kwargs["option"]["metric_aggregate"]
    assert "time_function" not in aggregate
    selected, fallback = aggregate["rules"]
    assert selected["filters"] == [{"field": "service_name", "operator": "in", "value": ["order", "user"]}]
    assert fallback["filters"] == []
    assert selected.get("time_function") == ("increase" if flag == "--cumulative" else None)
    assert fallback.get("time_function") == ("increase" if flag == "--delta" else None)


def test_delta_without_services_sums_all_samples(application, metadata):
    command("request", application, "--delta")
    aggregate = metadata.create_result_table.call_args.kwargs["option"]["metric_aggregate"]
    assert "time_function" not in aggregate and "rules" not in aggregate


def test_explicit_mode_requires_data_id(application, metadata):
    MetricDataSource.objects.filter(bk_biz_id=application.bk_biz_id, app_name=application.app_name).update(
        bk_data_id=-1
    )
    with pytest.raises(CommandError, match="数据源就绪"):
        command("request", application, "--delta")
    assert not command("status", application)["enabled"]
    assert not metadata.mock_calls


def test_update_calculation_and_resume(application, metadata, tables):
    _, aggregate = tables
    options = tables[aggregate]["option"]
    options["metric_aggregate"]["lookback_minutes"] = 20
    options["need_add_time"] = False
    command("request", application, "--delta", "order", "user")
    command("request", application, "--delta", "user", "order")
    assert metadata.modify_result_table.call_count == 1
    command("cancel", application)
    command("request", application)
    options = tables[aggregate]["option"]
    assert options["need_add_time"] is False
    assert options["metric_aggregate"]["lookback_minutes"] == 20
    assert "rules" in options["metric_aggregate"]
    assert "time_function" not in options["metric_aggregate"]

    command("request", application, "--delta")
    stored = tables[aggregate]["option"]["metric_aggregate"]
    assert "rules" not in stored and "time_function" not in stored
    command("request", application)
    assert tables[aggregate]["option"]["metric_aggregate"] == stored
    command("request", application, "--cumulative")
    assert tables[aggregate]["option"]["metric_aggregate"] == {**stored, "time_function": "increase"}


@pytest.mark.parametrize(
    "args", [("request", "--delta", "--cumulative"), ("cancel", "--delta"), ("status", "--cumulative")]
)
def test_invalid_mode(application, metadata, args):
    with pytest.raises(CommandError):
        command(args[0], application, *args[1:])
    assert not metadata.mock_calls


def test_repeat_request_and_cancel(application, metadata, tables):
    raw, aggregate = tables
    assert command("request", application)["enabled"]
    for _ in range(2):
        assert command("cancel", application) == {"enabled": False, "success": False}
    for _ in range(2):
        assert command("request", application)["enabled"]
    assert metadata.create_result_table.call_count == 2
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
        bk_tenant_id="tenant-a", table_id=aggregate, operator="tester", is_enable=False
    )


def test_conflicting_table_is_not_taken_over(application, metadata, tables):
    tables[next(reversed(tables))]["option"] = {}
    with pytest.raises(CommandError, match="不匹配"):
        command("cancel", application)
    metadata.modify_result_table.assert_not_called()
    application.refresh_from_db()
    assert application.is_enabled_metric_rollup


def test_metric_lifecycle(application, metadata, tables, mocker, django_capture_on_commit_callbacks):
    mocker.patch.object(MetricDataSource, "start")
    mocker.patch.object(MetricDataSource, "stop")
    with django_capture_on_commit_callbacks(using=DATABASE_CONNECTION_NAME, execute=True):
        application.stop_metric()
    assert command("status", application) == {"enabled": True, "success": False}
    with django_capture_on_commit_callbacks(using=DATABASE_CONNECTION_NAME, execute=True):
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


def test_retry_request_after_aggregate_creation_failed(application, metadata):
    metadata.create_result_table.side_effect = [None, ValueError("汇总表创建失败")]
    with pytest.raises(CommandError, match="汇总表创建失败"):
        command("request", application)
    assert not command("status", application)["enabled"]

    # 重试时明细表已存在，只需补建汇总表。
    raw, aggregate = metadata.create_result_table.call_args_list
    metadata.query_result_table_source.side_effect = [{**raw.kwargs, "is_enable": True}, ObjectDoesNotExist]
    metadata.create_result_table.reset_mock(side_effect=True)
    assert command("request", application)["enabled"]
    metadata.create_result_table.assert_called_once_with(**aggregate.kwargs)
    metadata.modify_result_table.assert_not_called()


# AbstractRecordModel.delete 使用本地时间写入软删除时间。
@pytest.mark.parametrize("failure", ["timeout", "conflict"])
@pytest.mark.filterwarnings("ignore:DateTimeField ApmApplication.update_time received a naive datetime:RuntimeWarning")
def test_delete_continues_when_rollup_stop_fails(application, metadata, tables, failure):
    _, aggregate = tables
    metadata.query_result_table_source.reset_mock()
    if failure == "timeout":
        metadata.query_result_table_source.side_effect = TimeoutError
    else:
        tables[aggregate]["option"] = {}

    application.delete()

    metadata.query_result_table_source.assert_called_once_with(bk_tenant_id="tenant-a", table_id=aggregate)
    assert ApmApplication.origin_objects.get(pk=application.pk).is_deleted
    metadata.modify_result_table.assert_not_called()


@pytest.mark.filterwarnings("ignore:DateTimeField ApmApplication.update_time received a naive datetime:RuntimeWarning")
def test_disabled_rollup_skips_metadata(application, metadata, mocker, django_capture_on_commit_callbacks):
    mocker.patch.object(MetricDataSource, "start")
    mocker.patch.object(MetricDataSource, "stop")
    with django_capture_on_commit_callbacks(using=DATABASE_CONNECTION_NAME, execute=True):
        application.stop_metric()
        application.start_metric()
    application.delete()
    assert not ApmApplication.objects.filter(pk=application.pk).exists()
    assert not metadata.mock_calls
