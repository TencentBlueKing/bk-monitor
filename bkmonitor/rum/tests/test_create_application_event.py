"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2026 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from unittest.mock import ANY, sentinel

import pytest

from rum.task import tasks


@pytest.fixture
def creation(mocker, settings):
    settings.APM_CUSTOM_EVENT_REPORT_CONFIG = {"data_id": 17, "token": sentinel.token}
    application = tasks.RumApplication(id=41, bk_biz_id=7, app_name="test-rum", create_user="test-creator")
    mocker.patch.object(tasks.RumApplication.objects, "get", return_value=application)
    mocker.patch.object(application, "apply_datasource")
    mocker.patch.object(tasks, "get_user_display_name", return_value="test-creator")
    refresh = mocker.patch.object(tasks.RumApplicationConfig, "refresh_k8s")
    retry = mocker.patch.object(tasks.create_application_async, "apply_async")
    report = mocker.patch.object(tasks, "custom_report_tool")
    return application, refresh, retry, report


def test_create_success_reports_datasource_result(creation):
    application, refresh, retry, report = creation
    tasks.create_application_async.run(application.id, {})

    report.assert_called_once_with(17)
    send = report.return_value.send_data_by_http
    send.assert_called_once_with(ANY, sentinel.token)
    (event,) = send.call_args.args[0]
    assert event["event_name"] == "监控平台 RUM 后台"
    assert event["dimension"]["bk_biz_id"] == application.bk_biz_id
    assert event["event"]["content"].startswith("[RUM] ")
    for text in (application.app_name, application.create_user, "数据源创建成功", "TraceId:"):
        assert text in event["event"]["content"]
    refresh.assert_called_once_with([application])
    retry.assert_not_called()


@pytest.mark.parametrize("retry_count", [0, 1, 2])
def test_create_failure_reports_each_attempt_without_raw_error(creation, retry_count):
    application, refresh, retry, report = creation
    application.apply_datasource.side_effect = ValueError("internal detail")
    tasks.create_application_async.run(application.id, {}, retry_count)

    send = report.return_value.send_data_by_http
    send.assert_called_once()
    content = send.call_args.args[0][0]["event"]["content"]
    assert content.startswith("[RUM] ")
    assert "数据源创建失败" in content
    assert f"当前重试次数({retry_count})" in content
    assert "ValueError" in content and "internal detail" not in content
    refresh.assert_not_called()
    if retry_count < 2:
        retry.assert_called_once_with(args=(application.id, {}, retry_count + 1), countdown=(retry_count + 1) * 60)
    else:
        retry.assert_not_called()


@pytest.mark.parametrize("failed", [False, True])
def test_report_error_does_not_change_creation_outcome(creation, failed):
    application, refresh, retry, report = creation
    report.return_value.send_data_by_http.side_effect = RuntimeError("unavailable")
    if failed:
        application.apply_datasource.side_effect = ValueError
    tasks.create_application_async.run(application.id, {})

    application.apply_datasource.assert_called_once_with({})
    assert refresh.call_count == int(not failed)
    assert retry.call_count == int(failed)


@pytest.mark.parametrize("config", [{}, {"data_id": 17}, {"token": sentinel.token}])
def test_incomplete_config_skips_reporting(creation, settings, config):
    application, refresh, retry, report = creation
    settings.APM_CUSTOM_EVENT_REPORT_CONFIG = config
    tasks.create_application_async.run(application.id, {})

    report.assert_not_called()
    refresh.assert_called_once_with([application])
    retry.assert_not_called()
