"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2026 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from unittest import mock

import pytest
from django.db import transaction
from django.db.utils import ConnectionHandler
from iam import Resource

from bkmonitor.iam import Permission, ResourceEnum
from rum_web.models import application as application_module
from rum_web.models.application import Application


@pytest.fixture
def application(monkeypatch):
    app = Application(
        application_id=42,
        bk_tenant_id="test-tenant",
        bk_biz_id=7,
        app_name="test-rum",
        create_user="test-creator",
        update_user="test-updater",
    )
    api = mock.Mock()
    api.rum_api.create_application.return_value = {"application_id": app.application_id}
    monkeypatch.setattr(application_module, "api", api)
    monkeypatch.setattr(application_module, "get_global_user", lambda: app.create_user)
    monkeypatch.setattr(Application, "objects", mock.Mock(**{"create.return_value": app, "get.return_value": app}))
    monkeypatch.setattr(
        ResourceEnum.BUSINESS,
        "create_simple_instance",
        lambda space_id: Resource(ResourceEnum.BUSINESS.system_id, "space", str(space_id), {}),
    )
    for method in ("set_init_datasource_config", "set_init_apdex_config", "set_init_qps_config"):
        monkeypatch.setattr(app, method, mock.Mock())
    return app


@pytest.fixture
def atomic_db(monkeypatch, django_db_blocker):
    # Exercise commit/rollback without running the unrelated application migrations.
    connection = ConnectionHandler({"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}})["default"]
    monkeypatch.setattr(transaction, "get_connection", lambda using=None: connection)
    with django_db_blocker.unblock():
        yield
        connection.close()


def create_application(app):
    return Application.create_application(app.bk_tenant_id, app.bk_biz_id, app.app_name, "Test app", "")


def test_creation_grants_app_and_space_permissions_after_commit(application, atomic_db):
    with mock.patch.object(Permission, "grant_creator_action", autospec=True) as grant:
        with transaction.atomic():
            assert create_application(application) is application
            grant.assert_not_called()

        app_grant, space_grant = grant.call_args_list
        permission, resource = app_grant.args
        assert permission.username == application.create_user
        assert app_grant.kwargs["creator"] == application.create_user
        assert permission.bk_tenant_id == application.bk_tenant_id
        assert resource.type == "rum_application"
        assert resource.id == str(application.application_id)
        assert resource.attribute["name"] == application.app_name
        assert resource.attribute["_bk_iam_path_"] == f"/space,{application.bk_biz_id}/"
        assert space_grant.args[0] is permission
        assert space_grant.args[1].type == "space"
        assert space_grant.args[1].id == str(application.bk_biz_id)
        assert space_grant.kwargs["creator"] == application.create_user


def test_rolled_back_creation_does_not_grant_permissions(application, atomic_db):
    with (
        mock.patch.object(Permission, "grant_creator_action", autospec=True) as grant,
        pytest.raises(ValueError, match="rollback"),
        transaction.atomic(),
    ):
        create_application(application)
        raise ValueError("rollback")

    grant.assert_not_called()


def test_creation_with_unknown_creator_does_not_grant_to_fallback_user(application, atomic_db):
    application.create_user = "unknown"
    with mock.patch.object(Permission, "grant_creator_action", autospec=True) as grant:
        assert create_application(application) is application

    grant.assert_not_called()


def test_iam_error_does_not_fail_committed_creation(application, atomic_db, caplog):
    with mock.patch.object(Permission, "grant_creator_action", side_effect=RuntimeError("test authorization failure")):
        assert create_application(application) is application

    assert "test authorization failure" in caplog.text
