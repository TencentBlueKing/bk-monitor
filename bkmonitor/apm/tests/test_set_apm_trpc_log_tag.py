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
def collector(source):
    return {
        "collector_config_id": source.collector_config_id,
        "bk_biz_id": source.bk_biz_id,
        "bk_data_id": source.bk_data_id,
        "index_set_id": source.index_set_id,
        "collector_config_name": "test-collector",
        "custom_type": "otlp_log",
        "tags": [],
    }


@pytest.fixture
def log_api(mocker, monkeypatch, collector):
    mocker.patch.object(command, "bk_biz_id_to_bk_tenant_id", return_value="test-tenant")
    api = mocker.Mock()
    monkeypatch.setattr(command, "api", api)
    log_api = api.log_search
    log_api.list_collectors.return_value = [collector]
    return log_api


def run(*args, biz_id=1, app_name="test-app"):
    output = StringIO()
    call_command("set_apm_trpc_log_tag", "--bk-biz-id", str(biz_id), "--app-name", app_name, *args, stdout=output)
    return output.getvalue()


def test_updates_only_report_tags_and_checks_result(mocker, settings, collector):
    # 使用真实的日志 API 资源构造请求，覆盖采集项列表过滤参数和写后回读路径。
    settings.BKLOGSEARCH_API_BASE_URL = "https://log.example.invalid"
    mocker.patch.object(command, "bk_biz_id_to_bk_tenant_id", return_value="test-tenant")
    mocker.patch("core.drf_resource.contrib.api.make_userinfo", return_value={})
    request = mocker.patch("requests.Session.request")
    request.return_value.json.side_effect = [
        {"result": True, "code": 0, "data": [collector]},
        {"result": True, "code": 0, "data": None},
        {"result": True, "code": 0, "data": [dict(collector, tags=[{"name": "trpc"}])]},
    ]
    assert "已设置" in run()
    LogDataSource.objects.get.assert_called_once_with(bk_biz_id=1, app_name="test-app")
    before, update, after = request.call_args_list
    for query in (before, after):
        assert query.args == ("GET", "https://log.example.invalid/databus_list_collectors/")
        assert query.kwargs["headers"]["X-Bk-Tenant-Id"] == "test-tenant"
        params = query.kwargs["params"]
        assert params["bk_biz_id"] == 1
        assert params["bk_data_id"] == 2
        assert params["collector_id_list"] == "3"
        assert params["ignore_display_config"] is True
    assert update.kwargs["method"] == "POST"
    assert update.kwargs["url"].endswith("/3/databus_custom_update/")
    assert update.kwargs["headers"]["X-Bk-Tenant-Id"] == "test-tenant"
    assert update.kwargs["json"]["tags"] == ["trpc"]
    assert update.kwargs["json"]["collector_config_name"] == "test-collector"
    assert update.kwargs["json"]["preserve_base_fields"] == ["category_id", "description", "is_display"]
    assert "storage_cluster_id" not in update.kwargs["json"]


def test_existing_tags_require_explicit_replacement(log_api, collector):
    collector["tags"] = [{"name": "other"}, {"name": "trpc"}]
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
    log_api.list_collectors.assert_not_called()


@pytest.mark.parametrize("field", ["collector_config_id", "index_set_id", "result_table_id", "bk_data_id"])
def test_requires_ready_source(source, log_api, field):
    setattr(source, field, None)
    with pytest.raises(CommandError, match="尚未就绪"):
        run()
    log_api.list_collectors.assert_not_called()


@pytest.mark.parametrize("field", ["bk_biz_id", "bk_data_id", "collector_config_id", "index_set_id", "custom_type"])
def test_rejects_mismatched_collector(log_api, collector, field):
    collector[field] = "different"
    with pytest.raises(CommandError, match="不匹配"):
        run()
    log_api.update_custom_report.assert_not_called()


@pytest.mark.parametrize("count", [0, 2])
def test_requires_unique_collector(log_api, count):
    log_api.list_collectors.return_value *= count
    with pytest.raises(CommandError, match="唯一匹配"):
        run()
    log_api.update_custom_report.assert_not_called()


def test_rechecks_collector_binding_after_update(log_api, collector):
    log_api.list_collectors.side_effect = [[collector], [dict(collector, index_set_id=5, tags=[{"name": "trpc"}])]]
    with pytest.raises(CommandError, match="回读校验失败"):
        run()
    log_api.update_custom_report.assert_called_once()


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
    log_api.list_collectors.assert_not_called()


def test_missing_tags_does_not_allow_replacement(log_api, collector):
    collector.pop("tags")
    with pytest.raises(CommandError, match="未返回"):
        run("--replace-report-tags")
    log_api.update_custom_report.assert_not_called()


def test_rejects_missing_tenant(log_api):
    command.bk_biz_id_to_bk_tenant_id.return_value = ""
    with pytest.raises(CommandError, match="租户"):
        run()
    log_api.list_collectors.assert_not_called()


def test_same_name_does_not_prove_tag_origin(log_api, collector):
    collector["tags"] = [{"name": "trpc"}]
    log_api.update_custom_report.return_value = False
    with pytest.raises(CommandError, match="返回更新失败"):
        run()
    log_api.update_custom_report.assert_called_once()
