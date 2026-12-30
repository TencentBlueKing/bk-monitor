"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2026 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from datetime import datetime, timezone
from unittest.mock import ANY, sentinel

import pytest
from django.db import connections, transaction
from django.db.utils import ConnectionHandler

from bkmonitor.utils.time_tools import strftime_local
from rum.constants import DATABASE_CONNECTION_NAME
from rum.task import tasks


@pytest.fixture
def deletion(mocker, settings, django_db_blocker):
    settings.APM_CUSTOM_EVENT_REPORT_CONFIG = {"data_id": 17, "token": sentinel.token}
    app = tasks.RumApplication(id=41, bk_biz_id=7, app_name="test-rum", create_user="test-creator")
    mocker.patch.object(tasks.RumApplication.objects, "filter").return_value.first.return_value = app
    mocker.patch.object(tasks.RumAppConfig, "get_configs_by_category", return_value=[])
    mocker.patch.object(tasks, "refresh_rum_application_config")
    mocker.patch.object(app, "stop_rum")
    mocker.patch.object(app, "delete")
    mocker.patch.object(tasks, "get_user_display_name", side_effect=lambda name, **kwargs: name)
    report = mocker.patch.object(tasks, "custom_report_tool")

    # 使用独立连接验证任务在提交、回滚时的投递行为。
    connection = ConnectionHandler({"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}})["default"]
    with django_db_blocker.unblock():
        original = connections[DATABASE_CONNECTION_NAME]
        connections[DATABASE_CONNECTION_NAME] = connection
        try:
            yield app, report
        finally:
            connections[DATABASE_CONNECTION_NAME] = original
            connection.close()


def test_delete_reports_once_after_commit(deletion):
    app, report = deletion
    with transaction.atomic(using=DATABASE_CONNECTION_NAME):
        tasks.delete_application_async.run(app.bk_biz_id, app.app_name, "test-editor")
        app.delete.assert_called_once_with()
        report.assert_not_called()

    report.assert_called_once_with(17)
    send = report.return_value.send_data_by_http
    send.assert_called_once_with(ANY, sentinel.token)
    (event,) = send.call_args.args[0]
    assert event["event_name"] == "监控平台 RUM 后台"
    assert event["dimension"]["bk_biz_id"] == app.bk_biz_id
    content = event["event"]["content"]
    assert content.startswith("[RUM] [异步删除任务]")
    assert app.create_user not in content
    event_time = datetime.fromtimestamp(event["timestamp"] / 1000, tz=timezone.utc)
    assert f"操作时间：{strftime_local(event_time)}" in content
    tasks.get_user_display_name.assert_called_once_with("test-editor", bk_tenant_id=app.bk_tenant_id)
    for text in (app.app_name, f"应用 ID：{app.id}", "删除人：test-editor", "应用删除成功", "TraceId:"):
        assert text in content


def test_rolled_back_delete_does_not_report(deletion):
    app, report = deletion
    with transaction.atomic(using=DATABASE_CONNECTION_NAME):
        tasks.delete_application_async.run(app.bk_biz_id, app.app_name, "test-editor")
        transaction.set_rollback(True, using=DATABASE_CONNECTION_NAME)
    report.assert_not_called()


@pytest.mark.parametrize("failed_step", ["qps", "stop_rum"])
def test_cleanup_failure_still_deletes_but_reports_partial_failure(deletion, failed_step):
    app, report = deletion
    if failed_step == "qps":
        tasks.RumAppConfig.get_configs_by_category.side_effect = ValueError("internal detail")
        expected = "QPS 配置清理失败"
    else:
        app.stop_rum.side_effect = ValueError("internal detail")
        expected = "数据源停用失败"
    tasks.delete_application_async.run(app.bk_biz_id, app.app_name, "test-editor")
    app.delete.assert_called_once_with()
    send = report.return_value.send_data_by_http
    send.assert_called_once()
    content = send.call_args.args[0][0]["event"]["content"]
    assert "应用已删除" in content and expected in content
    assert "ValueError" in content and "internal detail" not in content


def test_delete_failure_reports_without_suppressing_exception(deletion):
    app, report = deletion
    app.delete.side_effect = RuntimeError("internal detail")
    with pytest.raises(RuntimeError, match="internal detail"):
        tasks.delete_application_async.run(app.bk_biz_id, app.app_name, "test-editor")
    send = report.return_value.send_data_by_http
    send.assert_called_once()
    content = send.call_args.args[0][0]["event"]["content"]
    assert "应用删除失败" in content and "应用删除成功" not in content
    assert "RuntimeError" in content and "internal detail" not in content


def test_missing_application_does_not_report_deletion(deletion):
    app, report = deletion
    tasks.RumApplication.objects.filter.return_value.first.return_value = None
    tasks.delete_application_async.run(app.bk_biz_id, app.app_name)
    report.assert_not_called()


def test_disabled_reporting_does_not_block_deletion(deletion, settings):
    settings.APM_CUSTOM_EVENT_REPORT_CONFIG = {}
    app, report = deletion
    tasks.delete_application_async.run(app.bk_biz_id, app.app_name)
    app.delete.assert_called_once_with()
    report.assert_not_called()


def test_report_failure_does_not_repeat_deletion(deletion):
    app, report = deletion
    report.return_value.send_data_by_http.side_effect = RuntimeError("unavailable")
    tasks.delete_application_async.run(app.bk_biz_id, app.app_name)
    report.return_value.send_data_by_http.assert_called_once()
    app.delete.assert_called_once_with()
