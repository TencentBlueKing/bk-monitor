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
from django.core.management import CommandError, call_command

from apm.management.commands import set_apm_trpc_log_tag as command
from apm.models import LogDataSource
from core.errors.api import BKAPIError


@pytest.fixture
def source(mocker):
    source = LogDataSource(
        bk_biz_id=1,
        app_name="test-app",
        bk_data_id=2,
        result_table_id="test.logs",
        collector_config_id=3,
        index_set_id=4,
    )
    mocker.patch.object(LogDataSource.objects, "get", return_value=source)
    return source


@pytest.fixture
def log_api(mocker, monkeypatch, source):
    mocker.patch.object(command, "bk_biz_id_to_bk_tenant_id", return_value="test-tenant")
    mocker.patch.object(command, "bk_biz_id_to_space_uid", return_value="test-space")
    api = mocker.Mock()
    monkeypatch.setattr(command, "api", api)
    log_api = api.log_search
    log_api.data_bus_collectors.return_value = {
        "bk_biz_id": source.bk_biz_id,
        "bk_data_id": source.bk_data_id,
        "index_set_id": source.index_set_id,
        "collector_config_name": "test-collector",
        "custom_type": "otlp_log",
    }
    log_api.get_index_set.return_value = {"space_uid": "test-space", "tags": []}
    return log_api


def run(*args, biz_id=1, app_name="test-app"):
    output = StringIO()
    call_command("set_apm_trpc_log_tag", "--bk-biz-id", str(biz_id), "--app-name", app_name, *args, stdout=output)
    return output.getvalue()


def test_updates_only_report_tags_and_checks_result(log_api):
    log_api.get_index_set.side_effect = [
        {"space_uid": "test-space", "tags": []},
        {"space_uid": "test-space", "tags": [{"name": "trpc"}]},
    ]
    assert "已设置" in run()
    LogDataSource.objects.get.assert_called_once_with(bk_biz_id=1, app_name="test-app")
    log_api.data_bus_collectors.assert_called_once_with(bk_tenant_id="test-tenant", collector_config_id=3)
    log_api.update_custom_report.assert_called_once_with(
        bk_tenant_id="test-tenant",
        collector_config_id=3,
        collector_config_name="test-collector",
        preserve_base_fields=["category_id", "description", "is_display"],
        tags=["trpc"],
    )
    assert log_api.get_index_set.call_count == 2
    log_api.get_index_set.assert_called_with(bk_tenant_id="test-tenant", index_set_id=4)


def test_existing_tags_require_explicit_replacement(log_api):
    log_api.get_index_set.return_value["tags"] = [{"name": "other"}, {"name": "trpc"}]
    assert "other" in run("--dry-run")
    with pytest.raises(CommandError, match="--replace-report-tags"):
        run()
    log_api.update_custom_report.assert_not_called()
    run("--replace-report-tags")
    assert log_api.update_custom_report.call_args.kwargs["tags"] == ["trpc"]


def test_dry_run_does_not_write(log_api):
    assert "index_set_id=4" in run("--dry-run")
    log_api.update_custom_report.assert_not_called()


@pytest.mark.parametrize("error", [LogDataSource.DoesNotExist, LogDataSource.MultipleObjectsReturned])
def test_requires_unique_source(log_api, error):
    LogDataSource.objects.get.side_effect = error
    with pytest.raises(CommandError, match="日志数据源"):
        run()
    log_api.data_bus_collectors.assert_not_called()


@pytest.mark.parametrize("field", ["collector_config_id", "index_set_id", "result_table_id", "bk_data_id"])
def test_requires_ready_source(source, log_api, field):
    setattr(source, field, None)
    with pytest.raises(CommandError, match="尚未就绪"):
        run()
    log_api.data_bus_collectors.assert_not_called()


@pytest.mark.parametrize("field", ["bk_biz_id", "bk_data_id", "index_set_id", "custom_type"])
def test_rejects_mismatched_collector(log_api, field):
    log_api.data_bus_collectors.return_value[field] = "different"
    with pytest.raises(CommandError, match="不匹配"):
        run()
    log_api.update_custom_report.assert_not_called()


def test_rejects_wrong_space(log_api):
    log_api.get_index_set.return_value["space_uid"] = "other"
    with pytest.raises(CommandError, match="不属于"):
        run()
    log_api.update_custom_report.assert_not_called()


def test_update_error_is_reported(log_api):
    log_api.update_custom_report.side_effect = BKAPIError(result="failed")
    with pytest.raises(CommandError, match="更新日志上报标签失败"):
        run()


def test_does_not_report_success_when_tag_missing_after_update(log_api):
    with pytest.raises(CommandError, match="回读校验失败"):
        run()
    log_api.update_custom_report.assert_called_once()


@pytest.mark.parametrize(("biz_id", "app_name"), [(0, "test-app"), (1, "  ")])
def test_rejects_empty_target(source, biz_id, app_name):
    with pytest.raises(CommandError, match="请指定"):
        run(biz_id=biz_id, app_name=app_name)
    LogDataSource.objects.get.assert_not_called()


def test_rejects_shared_source(source, log_api):
    source.shared_datasource_id = 5
    with pytest.raises(CommandError, match="共享"):
        run()
    log_api.data_bus_collectors.assert_not_called()


def test_missing_tags_does_not_allow_replacement(log_api):
    log_api.get_index_set.return_value.pop("tags")
    with pytest.raises(CommandError, match="未返回"):
        run("--replace-report-tags")
    log_api.update_custom_report.assert_not_called()


def test_rejects_missing_tenant(log_api):
    command.bk_biz_id_to_bk_tenant_id.return_value = ""
    with pytest.raises(CommandError, match="租户"):
        run()
    log_api.data_bus_collectors.assert_not_called()


def test_same_name_does_not_prove_tag_origin(log_api):
    log_api.get_index_set.return_value["tags"] = [{"name": "trpc"}]
    log_api.update_custom_report.return_value = False
    with pytest.raises(CommandError, match="返回更新失败"):
        run()
    log_api.update_custom_report.assert_called_once()
