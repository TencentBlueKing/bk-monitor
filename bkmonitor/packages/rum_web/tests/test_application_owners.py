"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2026 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from datetime import timedelta
from importlib import import_module
from unittest import mock

import pytest
from django.db import connections, transaction
from django.db.migrations.state import ProjectState
from django.db.utils import ConnectionHandler
from django.utils import timezone
from iam import Resource

from bkmonitor.iam import Permission, ResourceEnum
from bkmonitor.utils.time_tools import strftime_local
from rum_web import tasks
from rum_web.meta.resources import (
    CreateApplicationResource,
    GetApplicationInfoByAppNameResource,
    ListApplicationResource,
    SetupApplicationResource,
    StartDataSourceResource,
    StopDataSourceResource,
)
from rum_web.models import application as application_module
from rum_web.models.application import Application

APP = {"bk_biz_id": 7, "app_name": "test-rum"}


@pytest.fixture
def application_db(django_db_blocker):
    connection = ConnectionHandler({"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}})["default"]
    with django_db_blocker.unblock():
        original = connections["default"]
        connections["default"] = connection
        try:
            initial = import_module("rum_web.migrations.0001_initial").Migration("0001_initial", "rum_web")
            add_owners = import_module("rum_web.migrations.0002_application_owners").Migration(
                "0002_application_owners", "rum_web"
            )
            with connection.schema_editor() as editor:
                state = initial.apply(ProjectState(), editor)
            state.apps.get_model("rum_web", "Application").objects.create(
                application_id=41, bk_biz_id=7, app_name="legacy-rum", app_alias="Legacy"
            )
            with connection.schema_editor() as editor:
                add_owners.apply(state, editor)
            yield
        finally:
            connections["default"] = original
            connection.close()


@pytest.fixture
def iam_grant(application_db, monkeypatch, settings):
    settings.ENABLE_MULTI_TENANT_MODE = False
    username = mock.Mock(return_value="test-creator")
    for module in ("bkmonitor.utils.model_manager", "rum_web.models.application", "rum_web.meta.resources"):
        monkeypatch.setattr(f"{module}.get_global_user", username)
    api = mock.Mock()
    api.rum_api.create_application.return_value = {"application_id": 42}
    monkeypatch.setattr("rum_web.models.application.api", api)
    monkeypatch.setattr("rum_web.meta.resources.api", api)
    monkeypatch.setattr("rum_web.tasks.report_rum_application_event.delay", mock.Mock())
    monkeypatch.setattr(
        ResourceEnum.BUSINESS,
        "create_simple_instance",
        lambda space_id: Resource(ResourceEnum.BUSINESS.system_id, "space", str(space_id), {}),
    )
    with mock.patch.object(Permission, "grant_creator_action", autospec=True) as grant:
        yield grant, username


def grant_targets(grant):
    return [(resource.type, resource.id, kwargs["creator"]) for (_, resource), kwargs in grant.call_args_list]


def test_legacy_application_defaults_to_no_owners(application_db):
    assert Application.objects.get(application_id=41).owners == []


def test_create_reports_once_after_commit(iam_grant, settings, mocker):
    settings.APM_CUSTOM_EVENT_REPORT_CONFIG = {"data_id": 17, "token": mock.sentinel.token}
    report = mocker.patch.object(tasks, "custom_report_tool")
    mocker.patch("bkm_space.api.SpaceApi.get_space_detail", return_value=None)
    task = tasks.report_rum_application_event
    with transaction.atomic():
        response = CreateApplicationResource().request(APP)
        task.delay.assert_not_called()

    task.delay.assert_called_once_with(
        APP["bk_biz_id"], response["application_id"], rum_event=tasks.RUMEvent.APP_CREATE
    )
    task.run(*task.delay.call_args.args, **task.delay.call_args.kwargs)
    report.assert_called_once_with(17)
    send = report.return_value.send_data_by_http
    send.assert_called_once_with(mock.ANY, mock.sentinel.token)
    (event,) = send.call_args.args[0]
    assert event["event_name"] == "监控平台新RUM应用创建"
    assert event["dimension"]["bk_biz_id"] == APP["bk_biz_id"]
    assert event["event"]["content"].startswith("[RUM] ")
    assert APP["app_name"] in event["event"]["content"]
    assert "test-creator" in event["event"]["content"]


@pytest.mark.parametrize(
    ("resource", "params"),
    [
        (SetupApplicationResource, {"description": "Changed"}),
        (StartDataSourceResource, {}),
        (StopDataSourceResource, {}),
    ],
)
def test_update_reports_committed_time_and_user(iam_grant, settings, mocker, resource, params):
    _, username = iam_grant
    settings.APM_CUSTOM_EVENT_REPORT_CONFIG = {"data_id": 17, "token": mock.sentinel.token}
    report = mocker.patch.object(tasks, "custom_report_tool")
    mocker.patch("bkm_space.api.SpaceApi.get_space_detail", return_value=None)
    response = CreateApplicationResource().request(APP)
    task = tasks.report_rum_application_event
    task.delay.reset_mock()
    username.return_value = "test-editor"
    Application.objects.filter(**APP).update(update_time=timezone.now() - timedelta(days=1))
    before = timezone.now()
    with transaction.atomic():
        resource().request({**APP, **params})
        app = Application.objects.get(**APP)
        assert before <= app.update_time <= timezone.now()
        task.delay.assert_not_called()

    task.delay.assert_called_once_with(
        APP["bk_biz_id"], response["application_id"], rum_event=tasks.RUMEvent.APP_UPDATE
    )
    task.run(*task.delay.call_args.args, **task.delay.call_args.kwargs)

    report.assert_called_once_with(17)
    send = report.return_value.send_data_by_http
    send.assert_called_once_with(mock.ANY, mock.sentinel.token)
    (event,) = send.call_args.args[0]
    assert event["event_name"] == "监控平台RUM应用更新"
    assert "更新者：test-editor" in event["event"]["content"]
    assert f"更新时间：{strftime_local(app.update_time)}" in event["event"]["content"]
    assert event["event"]["content"].startswith("[RUM] ")


def test_rolled_back_create_does_not_report(iam_grant):
    with pytest.raises(RuntimeError, match="rollback"), transaction.atomic():
        CreateApplicationResource().request(APP)
        raise RuntimeError("rollback")
    tasks.report_rum_application_event.delay.assert_not_called()


def test_create_and_read_owners_and_grant_app_and_space_permissions(iam_grant):
    grant, _ = iam_grant
    with transaction.atomic():
        response = CreateApplicationResource().request(
            {**APP, "owners": [" test-owner ", "test-owner", "test-creator"]}
        )
        assert response["owners"] == ["test-creator", "test-owner"]
        grant.assert_not_called()

    assert grant_targets(grant) == [
        ("rum_application", "42", "test-creator"),
        ("space", "7", "test-creator"),
        ("rum_application", "42", "test-owner"),
        ("space", "7", "test-owner"),
    ]
    assert all(call.args[0].username == "test-creator" for call in grant.call_args_list)
    assert GetApplicationInfoByAppNameResource().request(APP)["owners"] == response["owners"]
    assert "owners" not in ListApplicationResource.ApplicationSerializer(Application.objects.get(**APP)).data


def test_setup_grants_only_added_owners_once_and_uses_editor_identity(iam_grant):
    grant, username = iam_grant
    assert CreateApplicationResource().request(APP)["owners"] == ["test-creator"]
    grant.reset_mock()
    username.return_value = "test-editor"
    payload = {
        **APP,
        "app_alias": "New alias",
        "description": "New description",
        "owners": ["test-owner", "test-owner"],
    }
    with transaction.atomic():
        response = SetupApplicationResource().request(payload)
        assert response["owners"] == ["test-owner"]
        assert response["app_alias"] == "New alias"
        assert response["description"] == "New description"
        grant.assert_not_called()

    assert grant_targets(grant) == [("rum_application", "42", "test-owner"), ("space", "7", "test-owner")]
    assert all(call.args[0].username == "test-editor" for call in grant.call_args_list)
    grant.reset_mock()
    SetupApplicationResource().request(payload)
    grant.assert_not_called()


def test_omitting_owners_preserves_them_and_empty_owners_clears_only_the_list(iam_grant):
    grant, _ = iam_grant
    CreateApplicationResource().request(APP)
    grant.reset_mock()
    assert SetupApplicationResource().request({**APP, "description": "Changed"})["owners"] == ["test-creator"]
    assert SetupApplicationResource().request({**APP, "owners": []})["owners"] == []
    assert Application.objects.get(**APP).owners == []
    grant.assert_not_called()


def test_rolled_back_setup_does_not_authorize_owners_or_report(iam_grant):
    grant, _ = iam_grant
    CreateApplicationResource().request(APP)
    grant.reset_mock()
    tasks.report_rum_application_event.delay.reset_mock()
    with pytest.raises(RuntimeError, match="rollback"), transaction.atomic():
        SetupApplicationResource().request({**APP, "owners": ["test-owner"]})
        raise RuntimeError("rollback")
    assert Application.objects.get(**APP).owners == ["test-creator"]
    tasks.report_rum_application_event.delay.assert_not_called()
    grant.assert_not_called()


def test_grant_failure_does_not_block_other_owners_or_creation(iam_grant):
    grant, _ = iam_grant
    grant.side_effect = [
        None,
        None,
        RuntimeError("test app grant failed"),
        RuntimeError("test space grant failed"),
        None,
        None,
    ]
    response = CreateApplicationResource().request({**APP, "owners": ["test-owner", "test-other-owner"]})

    assert response["owners"] == ["test-creator", "test-owner", "test-other-owner"]
    assert grant_targets(grant) == [
        ("rum_application", "42", "test-creator"),
        ("space", "7", "test-creator"),
        ("rum_application", "42", "test-owner"),
        ("space", "7", "test-owner"),
        ("rum_application", "42", "test-other-owner"),
        ("space", "7", "test-other-owner"),
    ]


def test_datasource_sync_does_not_overwrite_owners_updated_since_the_app_was_loaded(iam_grant):
    CreateApplicationResource().request(APP)
    stale_app = Application.objects.get(**APP)
    SetupApplicationResource().request({**APP, "owners": ["test-owner"]})
    application_module.api.rum_api.detail_application.return_value = {
        "rum_config": {"result_table_id": "test-span"},
        "metric_config": {"result_table_id": "test-metric", "time_series_group_id": 1},
    }

    stale_app.sync_datasource()

    app = Application.objects.get(**APP)
    assert app.owners == ["test-owner"]
    assert app.span_result_table_id == "test-span"
