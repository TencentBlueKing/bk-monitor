"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import tarfile
import zipfile
from functools import partial
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.test import APIRequestFactory, force_authenticate

from bkmonitor.iam import ActionEnum
from bkmonitor.models import ActionConfig, ActionPlugin
from bkmonitor.utils.archive import iter_archive_files
from bkmonitor.utils.common_utils import fetch_biz_id_from_request
from constants.action import GLOBAL_BIZ_ID, ActionPluginType
from constants.strategy import TargetFieldType
from core.errors.export_import import ExportImportError, UploadPackageError
from core.errors.plugin import PluginParseError
from monitor_web.as_code import resources as as_code_resources
from monitor_web.export_import.constant import ImportDetailStatus
from monitor_web.export_import.import_config import import_strategy
from monitor_web.export_import.resources import (
    ExportPackageRequestSerializer,
    ExportPackageResource,
    GetAllConfigListResource,
    UploadPackageResource,
)
from monitor_web.export_import.views import ExportImportViewSet
from monitor_web.plugin import resources as plugin_resources


def test_export_local_data_without_business():
    serializer = ExportPackageRequestSerializer(data={"json_list_data": [{"id": 1, "name": "example"}]})
    assert serializer.is_valid(), serializer.errors


def test_export_business_configs_need_business_even_with_local_data():
    serializer = ExportPackageRequestSerializer(
        data={"strategy_config_ids": [1], "json_list_data": [{"id": 1, "name": "example"}]}
    )
    assert not serializer.is_valid()


def test_read_configuration_archive_within_limits(monkeypatch):
    monkeypatch.setattr(UploadPackageResource, "MAX_PACKAGE_BYTES", 4)
    contents = BytesIO()
    with zipfile.ZipFile(contents, "w") as package:
        package.writestr("strategy_config_directory/example.json", "{}")
    file = SimpleNamespace(name="example.zip", file=contents)
    assert UploadPackageResource().parse_package_without_decompress(file) == {
        "strategy_config_directory/example.json": b"{}"
    }


def test_read_configuration_archive_rejects_oversized_entries(monkeypatch):
    monkeypatch.setattr(UploadPackageResource, "MAX_PACKAGE_BYTES", 1)
    contents = BytesIO()
    with zipfile.ZipFile(contents, "w") as package:
        package.writestr("strategy_config_directory/example.json", "{}")
    file = SimpleNamespace(name="example.zip", file=contents)
    with pytest.raises(UploadPackageError):
        UploadPackageResource().parse_package_without_decompress(file)


@pytest.mark.parametrize("setting", ["MAX_PACKAGE_MEMBERS", "MAX_PACKAGE_METADATA_BYTES"])
def test_configuration_zip_checks_directory_before_opening(monkeypatch, setting):
    monkeypatch.setattr(UploadPackageResource, setting, 1)
    contents = BytesIO()
    with zipfile.ZipFile(contents, "w") as package:
        package.writestr("strategy_config_directory/a.json", "{}")
        package.writestr("strategy_config_directory/b.json", "{}")
    file = SimpleNamespace(name="example.zip", file=contents)
    with mock.patch.object(zipfile, "ZipFile") as open_package, pytest.raises(UploadPackageError):
        UploadPackageResource().parse_package_without_decompress(file)
    open_package.assert_not_called()


def test_read_configuration_tar_preserves_pax_paths():
    contents = BytesIO()
    name = "strategy_config_directory/" + "example" * 15 + ".json"
    with tarfile.open(fileobj=contents, mode="w:gz", format=tarfile.PAX_FORMAT) as package:
        directory = tarfile.TarInfo("strategy_config_directory")
        directory.type = tarfile.DIRTYPE
        package.addfile(directory)
        link = tarfile.TarInfo("strategy_config_directory/example-link")
        link.type = tarfile.SYMTYPE
        link.linkname = "example.json"
        package.addfile(link)
        member = tarfile.TarInfo(name)
        member.size = 2
        package.addfile(member, BytesIO(b"{}"))
    contents.seek(0)
    file = SimpleNamespace(name="example.tar.gz", file=contents)
    assert UploadPackageResource().parse_package_without_decompress(file) == {name: b"{}"}


def test_read_configuration_tar_rejects_data_on_non_regular_member(monkeypatch):
    def open_package(*, fileobj, tarinfo):
        member = tarinfo("strategy_config_directory")
        member.type = tarfile.DIRTYPE
        member.size = 1
        member.check_skipped_size()

    monkeypatch.setattr(tarfile, "open", open_package)
    with pytest.raises(UploadPackageError):
        UploadPackageResource().parse_package_without_decompress(SimpleNamespace(name="example.tar", file=BytesIO()))


@pytest.mark.parametrize(
    ("biz_id", "granted", "status"),
    [("42", True, 200), ("42", False, 403), (None, False, 403)],
)
def test_upload_package_checks_import_permission(biz_id, granted, status):
    path = "/export_import/upload_package/"
    params = {"file_data": SimpleUploadedFile("example.zip", b"example")}
    if biz_id is not None:
        params["bk_biz_id"] = biz_id
    request = APIRequestFactory().post(path, params, format="multipart")
    request.biz_id = fetch_biz_id_from_request(request, {})
    force_authenticate(request, user=SimpleNamespace(username="example", tenant_id="example"))
    ExportImportViewSet.generate_endpoint()
    view = ExportImportViewSet.as_view({"post": "upload_package"})

    with (
        mock.patch("bkmonitor.iam.drf.is_biz_in_tenant", return_value=True),
        mock.patch("bkmonitor.iam.drf._fw_check_any", side_effect=None if granted else PermissionDenied) as authorize,
        mock.patch.object(UploadPackageResource, "request", return_value={}) as upload,
    ):
        response = view(request)

    assert response.status_code == status
    if biz_id is not None:
        authorize.assert_called_once()
        assert authorize.call_args.args[1] == [ActionEnum.IMPORT_CONFIG]
        assert authorize.call_args.args[2][0].id == biz_id
    else:
        authorize.assert_not_called()
    if granted:
        upload.assert_called_once()
    else:
        upload.assert_not_called()


def make_import_archive(extension, files):
    contents = BytesIO()
    if extension == "zip":
        with zipfile.ZipFile(contents, "w") as archive:
            for name, data in files.items():
                archive.writestr(name, data)
    else:
        with tarfile.open(fileobj=contents, mode="w:gz") as archive:
            for name, data in files.items():
                member = tarfile.TarInfo(name)
                member.size = len(data)
                archive.addfile(member, BytesIO(data))
    contents.seek(0)
    return SimpleNamespace(name=f"example.{extension}", file=contents)


@pytest.mark.parametrize("extension", ["zip", "tgz"])
def test_as_code_import_reads_supported_configs(extension):
    file = make_import_archive(extension, {"./configs/example.yml": b"name: example", "notes.txt": b"notes"})
    assert as_code_resources.ImportConfigFileResource().decompression_and_read(file) == {"example.yml": "name: example"}


@pytest.mark.parametrize("extension", ["zip", "tgz"])
@pytest.mark.parametrize("limits", [{"max_members": 1}, {"max_bytes": 4}])
def test_as_code_import_applies_archive_limits(monkeypatch, extension, limits):
    monkeypatch.setattr(as_code_resources, "iter_archive_files", partial(iter_archive_files, **limits))
    file = make_import_archive(extension, {"configs/example.yml": b"ok", "notes.txt": b"notes"})
    with pytest.raises(ValidationError):
        as_code_resources.ImportConfigFileResource().decompression_and_read(file)


def test_plugin_import_reads_archive_as_paths_and_bytes():
    file = make_import_archive("tar.gz", {"./plugin/info/meta.yaml": b"name: example"})
    resource = plugin_resources.PluginImportResource()
    resource.un_tar_gz_file(file.file)
    assert resource.filename_dict == {Path("plugin/info/meta.yaml"): b"name: example"}


@pytest.mark.parametrize("limits", [{"max_members": 1}, {"max_bytes": 4}])
def test_plugin_import_applies_archive_limits(monkeypatch, limits):
    monkeypatch.setattr(plugin_resources, "iter_archive_files", partial(iter_archive_files, **limits))
    file = make_import_archive("tar.gz", {"plugin/info/meta.yaml": b"ok", "release.md": b"notes"})
    resource = plugin_resources.PluginImportResource()
    with pytest.raises(PluginParseError):
        resource.un_tar_gz_file(file.file)
    assert not resource.filename_dict


@pytest.fixture
def export_config_list_data():
    target_nodes = [{"bk_obj_id": "module", "bk_inst_id": 3}]
    collect = SimpleNamespace(
        id=1,
        bk_biz_id=2,
        name="demo collection",
        plugin_id="demo_plugin",
        deployment_config=SimpleNamespace(target_nodes=target_nodes, target_node_type="TOPO", config_meta_id=1),
    )
    strategy = SimpleNamespace(id=2, name="demo strategy")
    item = SimpleNamespace(
        id=3,
        strategy_id=2,
        target=[[{"field": TargetFieldType.host_topo, "value": target_nodes}]],
    )
    collect_queryset = mock.MagicMock()
    collect_queryset.__iter__.side_effect = lambda: iter([collect])
    collect_queryset.filter.return_value = collect_queryset
    collect_queryset.select_related.return_value = collect_queryset
    strategy_queryset = mock.MagicMock()
    strategy_queryset.__iter__.side_effect = lambda: iter([strategy])
    strategy_queryset.filter.return_value = strategy_queryset
    with (
        mock.patch(
            "monitor_web.export_import.resources.CollectConfigMeta.objects.filter", return_value=collect_queryset
        ),
        mock.patch("monitor_web.export_import.resources.StrategyModel.objects.filter", return_value=strategy_queryset),
        mock.patch("monitor_web.export_import.resources.ItemModel.objects.filter", return_value=[item]),
        mock.patch("monitor_web.export_import.resources.QueryConfigModel.objects.filter", return_value=[]),
        mock.patch(
            "monitor_web.export_import.resources.resource.grafana.get_dashboard_list",
            return_value=[{"uid": "demo", "name": "demo dashboard"}],
        ),
    ):
        yield collect_queryset, strategy_queryset, item


@pytest.mark.parametrize(
    "filters",
    [
        {},
        {"search_value": "demo"},
        {"label": "os"},
        {"cmdb_node": "module|3"},
        {"cmdb_node": "module|3", "search_value": "demo", "label": "os"},
        {"service_category_id": 0},
    ],
)
def test_export_config_list_without_category_skips_unavailable_cmdb(export_config_list_data, filters):
    with mock.patch(
        "monitor_web.export_import.resources.CmdbUtil", side_effect=RuntimeError("CMDB unavailable")
    ) as cmdb:
        result = GetAllConfigListResource().request({"bk_biz_id": 2, **filters})

    cmdb.assert_not_called()
    assert result == {
        "collect_config_list": [{"id": 1, "name": "demo collection", "dependency_plugin": "demo_plugin"}],
        "strategy_config_list": [{"id": 2, "name": "demo strategy", "dependency_collect_config": ""}],
        "view_config_list": [{"id": "demo", "name": "demo dashboard", "dependency_collect_config": []}],
    }


@pytest.mark.parametrize("target_field", [TargetFieldType.host_topo, TargetFieldType.service_topo])
@pytest.mark.parametrize("matches_category", [True, False])
def test_export_config_list_filters_by_service_category(export_config_list_data, target_field, matches_category):
    collect_queryset, strategy_queryset, item = export_config_list_data
    item.target[0][0]["field"] = target_field
    if not matches_category:
        collect_queryset.filter.return_value = []
        strategy_queryset.filter.return_value = []

    with mock.patch("monitor_web.export_import.resources.CmdbUtil") as cmdb:
        cmdb.return_value.get_category_list.return_value = [7] if matches_category else [8]
        result = GetAllConfigListResource().request({"bk_biz_id": 2, "service_category_id": 7})

    cmdb.assert_called_once_with(2)
    assert cmdb.return_value.get_category_list.call_args_list == [
        mock.call(2, [{"bk_obj_id": "module", "bk_inst_id": 3}]),
        mock.call(2, [{"bk_obj_id": "module", "bk_inst_id": 3}]),
    ]
    collect_queryset.filter.assert_called_once_with(id__in=[1] if matches_category else [])
    strategy_queryset.filter.assert_called_once_with(id__in=[2] if matches_category else [])
    assert [config["id"] for config in result["collect_config_list"]] == ([1] if matches_category else [])
    assert [config["id"] for config in result["strategy_config_list"]] == ([2] if matches_category else [])
    assert result["view_config_list"] == [{"id": "demo", "name": "demo dashboard", "dependency_collect_config": []}]


def _resource_with_strategy_condition(condition):
    resource = ExportPackageResource()
    resource.bk_biz_id = 2
    resource.strategy_config_ids = [1]

    strategy = SimpleNamespace(id=1, name="test_strategy")
    item = SimpleNamespace(id=2)
    query_config = SimpleNamespace(config={"agg_condition": [condition]})
    return resource, strategy, item, query_config


def _action_config(timeout):
    return {
        "name": "HTTP callback",
        "plugin_id": 2,
        "bk_biz_id": 2,
        "desc": "",
        "execute_config": {
            "template_detail": {
                "method": "POST",
                "url": "https://example.com",
                "headers": [],
                "authorize": {"auth_type": "none"},
                "body": {"data_type": "raw", "params": [], "content": "", "content_type": "json"},
                "query_params": [],
            },
            "timeout": timeout,
        },
    }


@pytest.mark.django_db(databases="__all__")
@pytest.mark.parametrize("is_overwrite_mode", [False, True])
def test_import_strategy_rejects_action_timeout_over_limit(is_overwrite_mode):
    ActionPlugin.objects.update_or_create(
        id=2,
        defaults={
            "name": "HTTP callback",
            "plugin_type": ActionPluginType.WEBHOOK,
            "plugin_key": ActionPluginType.WEBHOOK,
            "category": "",
            "config_schema": {},
            "backend_config": {},
        },
    )
    if is_overwrite_mode:
        ActionConfig.objects.create(**_action_config(timeout=600))

    parse_instance = SimpleNamespace(
        config={
            "name": "strategy",
            "actions": [{"config": _action_config(timeout=7201)}],
            "notice": {"user_group_list": []},
            "items": [{"query_configs": []}],
        }
    )
    import_record = SimpleNamespace(parse_id=1, save=mock.Mock())

    with (
        mock.patch("monitor_web.export_import.import_config.ImportParse.objects.get", return_value=parse_instance),
        mock.patch("monitor_web.export_import.import_config.resource.strategies.save_strategy_v2") as save_strategy,
    ):
        save_strategy.return_value = {}
        import_strategy(2, SimpleNamespace(id=1), [import_record], is_overwrite_mode=is_overwrite_mode)

    assert import_record.import_status == ImportDetailStatus.FAILED
    assert all(config.execute_config.get("timeout") != 7201 for config in ActionConfig.objects.all())
    if is_overwrite_mode:
        assert ActionConfig.objects.get(name="HTTP callback").execute_config["timeout"] == 600
    save_strategy.assert_not_called()


@pytest.mark.django_db(databases="__all__")
def test_import_strategy_timeout_validation_does_not_request_plugin_detail():
    ActionPlugin.objects.update_or_create(
        id=3,
        defaults={
            "name": "SOPS",
            "plugin_type": ActionPluginType.SOPS,
            "plugin_key": ActionPluginType.SOPS,
            "category": "",
            "config_schema": {},
            "backend_config": {},
        },
    )
    action_config = _action_config(timeout=7200)
    action_config["name"] = "SOPS"
    action_config["plugin_id"] = 3
    action_config["execute_config"]["template_id"] = "template-id"
    parse_instance = SimpleNamespace(
        config={
            "name": "strategy",
            "actions": [{"config": action_config}],
            "notice": {"user_group_list": []},
            "items": [{"query_configs": []}],
        }
    )
    import_record = SimpleNamespace(parse_id=1, save=mock.Mock())

    with (
        mock.patch("monitor_web.export_import.import_config.ImportParse.objects.get", return_value=parse_instance),
        mock.patch("monitor_web.export_import.import_config.resource.strategies.save_strategy_v2") as save_strategy,
        mock.patch.object(ActionPlugin, "perform_resource_request", return_value=[]) as request_plugin_detail,
    ):
        save_strategy.return_value = {"id": 1}
        import_strategy(2, SimpleNamespace(id=1), [import_record])

    assert import_record.import_status == ImportDetailStatus.SUCCESS
    request_plugin_detail.assert_not_called()


def _ensure_webhook_plugin():
    ActionPlugin.objects.update_or_create(
        id=2,
        defaults={
            "name": "HTTP callback",
            "plugin_type": ActionPluginType.WEBHOOK,
            "plugin_key": ActionPluginType.WEBHOOK,
            "category": "",
            "config_schema": {},
            "backend_config": {},
        },
    )


def _import_strategy_with_action(action_config, *, is_overwrite_mode=False, save_strategy_id=1):
    parse_instance = SimpleNamespace(
        config={
            "name": "strategy",
            "actions": [{"config": action_config}],
            "notice": {"user_group_list": []},
            "items": [{"query_configs": []}],
        }
    )
    import_record = SimpleNamespace(parse_id=1, save=mock.Mock())
    with (
        mock.patch("monitor_web.export_import.import_config.ImportParse.objects.get", return_value=parse_instance),
        mock.patch("monitor_web.export_import.import_config.resource.strategies.save_strategy_v2") as save_strategy,
    ):
        save_strategy.return_value = {"id": save_strategy_id} if save_strategy_id else {}
        import_strategy(2, SimpleNamespace(id=1), [import_record], is_overwrite_mode=is_overwrite_mode)
    return import_record


@pytest.mark.django_db(databases="__all__")
@pytest.mark.parametrize("is_overwrite_mode", [False, True])
def test_import_strategy_renames_action_colliding_with_global_builtin(is_overwrite_mode):
    _ensure_webhook_plugin()
    builtin_name = "「快捷」自动授权uwork处理"
    ActionConfig.objects.create(
        **{
            **_action_config(timeout=600),
            "name": builtin_name,
            "bk_biz_id": GLOBAL_BIZ_ID,
            "is_builtin": True,
        }
    )
    imported = _action_config(timeout=600)
    imported["name"] = builtin_name

    import_record = _import_strategy_with_action(imported, is_overwrite_mode=is_overwrite_mode)

    assert import_record.import_status == ImportDetailStatus.SUCCESS
    assert ActionConfig.objects.filter(bk_biz_id=GLOBAL_BIZ_ID, name=builtin_name).exists()
    assert not ActionConfig.objects.filter(bk_biz_id=2, name=builtin_name).exists()
    assert ActionConfig.objects.filter(bk_biz_id=2, name=f"{builtin_name}_clone").exists()


@pytest.mark.django_db(databases="__all__")
def test_import_strategy_overwrite_still_updates_same_biz_action():
    _ensure_webhook_plugin()
    ActionConfig.objects.create(**_action_config(timeout=600))
    imported = _action_config(timeout=600)
    imported["desc"] = "updated by overwrite"

    import_record = _import_strategy_with_action(imported, is_overwrite_mode=True)

    assert import_record.import_status == ImportDetailStatus.SUCCESS
    action = ActionConfig.objects.get(bk_biz_id=2, name="HTTP callback")
    assert action.desc == "updated by overwrite"
    assert ActionConfig.objects.filter(bk_biz_id=2, name="HTTP callback").count() == 1


@pytest.mark.parametrize("invalid_value", ["invalid-id", "²"])
def test_prepare_file_reports_invalid_collect_config_id_value(invalid_value):
    resource, strategy, item, query_config = _resource_with_strategy_condition(
        {"key": "bk_collect_config_id", "method": "eq", "value": [invalid_value]}
    )

    with (
        mock.patch("monitor_web.export_import.resources.StrategyModel.objects.filter", return_value=[strategy]),
        mock.patch("monitor_web.export_import.resources.ItemModel.objects.filter", return_value=[item]),
        mock.patch("monitor_web.export_import.resources.QueryConfigModel.objects.filter", return_value=[query_config]),
        mock.patch("monitor_web.export_import.resources.CollectConfigMeta.objects.filter") as collect_config_filter,
    ):
        collect_config_filter.side_effect = ValueError(f"invalid literal for int() with base 10: '{invalid_value}'")

        with pytest.raises(ExportImportError) as error:
            resource.prepare_file()

    assert str(error.value) == (
        "导入导出模块错误：策略「test_strategy」(ID: 1)的条件字段「bk_collect_config_id」期望为数字采集配置ID，"
        f"实际值为「{invalid_value}」，无法查询关联采集配置"
    )
    collect_config_filter.assert_not_called()


def test_prepare_file_reports_invalid_scalar_collect_config_id_value():
    resource, strategy, item, query_config = _resource_with_strategy_condition(
        {"key": "bk_collect_config_id", "method": "eq", "value": None}
    )

    with (
        mock.patch("monitor_web.export_import.resources.StrategyModel.objects.filter", return_value=[strategy]),
        mock.patch("monitor_web.export_import.resources.ItemModel.objects.filter", return_value=[item]),
        mock.patch("monitor_web.export_import.resources.QueryConfigModel.objects.filter", return_value=[query_config]),
        mock.patch("monitor_web.export_import.resources.CollectConfigMeta.objects.filter") as collect_config_filter,
    ):
        with pytest.raises(ExportImportError) as error:
            resource.prepare_file()

    assert str(error.value) == (
        "导入导出模块错误：策略「test_strategy」(ID: 1)的条件字段「bk_collect_config_id」期望为数字采集配置ID，"
        "实际值为「None」，无法查询关联采集配置"
    )
    collect_config_filter.assert_not_called()


def test_prepare_file_keeps_ignoring_empty_collect_config_id_value():
    resource, strategy, item, query_config = _resource_with_strategy_condition(
        {"key": "bk_collect_config_id", "method": "neq", "value": [""]}
    )

    with (
        mock.patch("monitor_web.export_import.resources.StrategyModel.objects.filter", return_value=[strategy]),
        mock.patch("monitor_web.export_import.resources.ItemModel.objects.filter", return_value=[item]),
        mock.patch("monitor_web.export_import.resources.QueryConfigModel.objects.filter", return_value=[query_config]),
        mock.patch(
            "monitor_web.export_import.resources.CollectConfigMeta.objects.filter", return_value=[]
        ) as filter_mock,
    ):
        resource.prepare_file()

    assert resource.associated_collect_config_list == []
    assert filter_mock.call_args.kwargs["id__in"] == []


@pytest.mark.parametrize(
    ("condition_value", "expected_ids"),
    [
        (["100", "200"], {"100", "200"}),
        ("100(test_collect_config)", {"100"}),
    ],
)
def test_prepare_file_keeps_supported_collect_config_ids(condition_value, expected_ids):
    resource, strategy, item, query_config = _resource_with_strategy_condition(
        {"key": "bk_collect_config_id", "method": "eq", "value": condition_value}
    )

    with (
        mock.patch("monitor_web.export_import.resources.StrategyModel.objects.filter", return_value=[strategy]),
        mock.patch("monitor_web.export_import.resources.ItemModel.objects.filter", return_value=[item]),
        mock.patch("monitor_web.export_import.resources.QueryConfigModel.objects.filter", return_value=[query_config]),
        mock.patch(
            "monitor_web.export_import.resources.CollectConfigMeta.objects.filter", return_value=[]
        ) as filter_mock,
    ):
        resource.prepare_file()

    assert set(resource.associated_collect_config_list) == expected_ids
    assert set(filter_mock.call_args.kwargs["id__in"]) == expected_ids
