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

from apm.models import ApmApplication, MetricDataSource
from apm.resources import CreateApplicationResource

pytestmark = pytest.mark.django_db(databases=["monitor_api", "default"])


@pytest.fixture
def application():
    app = ApmApplication.objects.create(bk_biz_id=2, app_name="pay")
    MetricDataSource.objects.create(
        bk_biz_id=app.bk_biz_id,
        app_name=app.app_name,
        bk_data_id=1,
        time_series_group_id=2,
        result_table_id="source.test",
    )
    return app


def command(action, app):
    out = StringIO()
    call_command("apm_metric_rollup", action, bk_biz_id=app.bk_biz_id, app_name=app.app_name, stdout=out)
    return json.loads(out.getvalue())


def test_request_only_describes_business_rules(application, mocker):
    publish = mocker.patch("metadata.models.space.space_table_id_redis.SpaceTableIDRedis.push_table_id_detail")
    query = mocker.patch("core.drf_resource.api.unify_query.query_data")
    create = mocker.patch("core.drf_resource.resource.metadata.create_result_table")
    modify = mocker.patch("core.drf_resource.resource.metadata.modify_result_table")
    assert command("status", application)["status"] == "disabled"
    result = command("request", application)
    application.refresh_from_db()
    requested_at = application.update_time
    assert result == command("request", application) == command("status", application)
    application.refresh_from_db()
    assert application.update_time == requested_at
    assert result["requested"] and result["status"] == "pending_metadata"
    assert result["source"] == application.metric_datasource.to_json()
    assert result["dimension_filters"] == {"app_name": application.app_name}
    assert len(set(result["metrics"])) == 8
    assert {"rpc_client_handled_total", "rpc_server_handled_seconds_bucket"} <= set(result["metrics"])
    assert {"le", "target", "11"} <= set(result["dimensions"])
    assert result["aggregation"] == {
        "function": "sum",
        "window_minutes": 1,
        "without": ["callee_ip", "caller_ip", "instance"],
    }
    cancelled = command("cancel", application)
    assert cancelled == command("cancel", application) == command("status", application)
    assert not cancelled["requested"] and "source" not in cancelled
    for operation in (create, modify, publish, query):
        operation.assert_not_called()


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
    assert command("status", app)["status"] == ("waiting_for_metric" if requested else "disabled")


def test_metric_toggle_and_source_change(application, mocker):
    mocker.patch.object(MetricDataSource, "start")
    mocker.patch.object(MetricDataSource, "stop")
    command("request", application)
    application.stop_metric()
    assert command("status", application)["status"] == "waiting_for_metric"
    application.start_metric()
    MetricDataSource.objects.update(bk_data_id=3)
    assert command("status", application)["source"]["bk_data_id"] == 3
    MetricDataSource.objects.update(time_series_group_id=0)
    assert command("status", application)["status"] == "waiting_for_metric"
    MetricDataSource.objects.update(result_table_id="", time_series_group_id=2)
    assert command("status", application)["status"] == "waiting_for_metric"
    assert not command("cancel", application)["requested"]


def test_reject_ambiguous_source_and_wrong_tenant(application):
    MetricDataSource.objects.create(bk_biz_id=3, app_name=application.app_name, bk_data_id=1)
    with pytest.raises(CommandError, match="重复"):
        command("request", application)
    assert not command("status", application)["requested"]
    ApmApplication.objects.filter(pk=application.pk).update(bk_tenant_id="other")
    with pytest.raises(CommandError, match="租户"):
        command("request", application)
    application.refresh_from_db()
    assert not application.metric_rollup_requested
