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
from types import SimpleNamespace

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from apm.management.commands import share_apm_trace_to_bkbase as command
from apm.models import TraceDataSource

BIZ = 123
APP = "test-trace-app"
NAMESPACE = "test-project"
DATA_ID = 456


def project(name=NAMESPACE, biz_id=BIZ, key="bk_biz_id"):
    return {"metadata": {"name": name}, "spec": {key: biz_id}}


@pytest.fixture
def dependencies(mocker, monkeypatch, settings):
    settings.ENABLE_MULTI_TENANT_MODE = False
    application = SimpleNamespace(
        bk_tenant_id="test-tenant",
        trace_datasource=TraceDataSource(bk_data_id=DATA_ID, bkdata_datalink_config={"version": 4}),
    )
    apps = mocker.patch.object(command.ApmApplication.objects, "filter")
    apps.return_value.first.return_value = application
    source = command.DataSource(bk_data_id=DATA_ID, created_from="bkdata")
    mocker.patch.object(source, "apply_to_namespace", return_value={"name": "test-data-id"})
    sources = mocker.patch.object(command.DataSource.objects, "filter")
    sources.return_value.first.return_value = source
    registrations = mocker.patch.object(command, "find_registered_bkdata_data_id_name", return_value="test-data-id")
    namespaces = mocker.patch.object(command, "list_bkbase_namespaces", return_value=[project()])
    api = mocker.Mock()
    monkeypatch.setattr(command, "api", api)
    api.bkdata.get_namespace.return_value = project()
    spaces = mocker.Mock()
    monkeypatch.setattr(command, "SpaceApi", spaces)
    return SimpleNamespace(
        application=application,
        apps=apps,
        sources=sources,
        source=source,
        registrations=registrations,
        namespaces=namespaces,
        detail=api.bkdata.get_namespace,
        spaces=spaces,
    )


def run(*extra_args, biz_id=BIZ):
    out = StringIO()
    call_command(command.Command(), "--bk-biz-id", str(biz_id), "--app-name", APP, *extra_args, stdout=out)
    return out.getvalue()


@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize("multi_tenant", [False, True])
def test_direct_target_without_project_lookup(dependencies, settings, dry_run, multi_tenant):
    settings.ENABLE_MULTI_TENANT_MODE = multi_tenant
    tenant = dependencies.application.bk_tenant_id if multi_tenant else "system"
    dependencies.source.bk_tenant_id = tenant
    output = run(
        "--namespace",
        " target-project ",
        "--target-bk-biz-id=789",
        *(["--dry-run"] if dry_run else []),
        biz_id=-42,
    )

    dependencies.apps.assert_called_once_with(bk_biz_id=-42, app_name=APP)
    dependencies.sources.assert_called_once_with(bk_tenant_id=tenant, bk_data_id=DATA_ID)
    dependencies.spaces.get_space_detail.assert_not_called()
    dependencies.namespaces.assert_not_called()
    dependencies.detail.assert_not_called()
    assert "target_bk_biz_id=789, namespace=target-project" in output
    assert "未核验" in output
    if dry_run:
        dependencies.source.apply_to_namespace.assert_not_called()
    else:
        dependencies.source.apply_to_namespace.assert_called_once_with(target_namespace="target-project", bk_biz_id=789)


@pytest.mark.parametrize(
    "args",
    [
        ("--target-bk-biz-id=789",),
        ("--namespace=  ", "--target-bk-biz-id=789"),
        ("--namespace=bklog", "--target-bk-biz-id=789"),
        ("--namespace= bkmonitor ", "--target-bk-biz-id=789"),
        ("--namespace=" + "a" * 65, "--target-bk-biz-id=789"),
        ("--namespace=target", "--target-bk-biz-id=0"),
        ("--namespace=target", "--target-bk-biz-id=-1"),
        ("--namespace=target", "--target-bk-biz-id=invalid"),
    ],
)
def test_invalid_direct_target_does_not_fall_back_to_lookup(dependencies, args):
    with pytest.raises(CommandError):
        run(*args)
    dependencies.apps.assert_not_called()
    dependencies.namespaces.assert_not_called()
    dependencies.detail.assert_not_called()
    dependencies.source.apply_to_namespace.assert_not_called()


def test_uses_the_unique_project_of_the_business(dependencies):
    dependencies.namespaces.return_value = [
        project("bklog"),
        project("bkmonitor"),
        project("another-business", 999),
        project(biz_id=str(BIZ), key="bkBizId"),
    ]

    assert f"{NAMESPACE}/test-data-id" in run()

    dependencies.apps.assert_called_once_with(bk_biz_id=BIZ, app_name=APP)
    dependencies.sources.assert_called_once_with(bk_tenant_id="system", bk_data_id=DATA_ID)
    dependencies.registrations.assert_called_once_with(dependencies.source, "bklog")
    dependencies.namespaces.assert_called_once_with("system")
    dependencies.detail.assert_called_once_with(bk_tenant_id="system", name=NAMESPACE)
    dependencies.source.apply_to_namespace.assert_called_once_with(target_namespace=NAMESPACE, bk_biz_id=BIZ)


def test_container_project_uses_its_related_business(dependencies, settings):
    settings.ENABLE_MULTI_TENANT_MODE = True
    tenant = dependencies.application.bk_tenant_id
    dependencies.source.bk_tenant_id = tenant
    dependencies.registrations.side_effect = [None, "test-data-id"]
    dependencies.spaces.get_space_detail.side_effect = [
        SimpleNamespace(
            bk_tenant_id=tenant, extend={"resources": [{"resource_id": str(BIZ), "resource_type": "bkcc"}]}
        ),
        SimpleNamespace(bk_tenant_id=tenant, bk_biz_id=BIZ),
    ]

    run(biz_id=-42)

    dependencies.sources.assert_called_once_with(bk_tenant_id=tenant, bk_data_id=DATA_ID)
    dependencies.registrations.assert_called_with(dependencies.source, "bkmonitor")
    dependencies.namespaces.assert_called_once_with(tenant)
    dependencies.source.apply_to_namespace.assert_called_once_with(target_namespace=NAMESPACE, bk_biz_id=BIZ)


@pytest.mark.parametrize("other_tenant", [False, True])
def test_missing_or_cross_tenant_business_does_not_share(dependencies, settings, other_tenant):
    settings.ENABLE_MULTI_TENANT_MODE = True
    related = SimpleNamespace(bk_tenant_id="another-tenant", bk_biz_id=BIZ) if other_tenant else None
    dependencies.spaces.get_space_detail.side_effect = [
        SimpleNamespace(
            bk_tenant_id=dependencies.application.bk_tenant_id,
            extend={"resources": [{"resource_id": str(BIZ), "resource_type": "bkcc"}]},
        ),
        related,
    ]

    with pytest.raises(CommandError, match="关联.*业务"):
        run(biz_id=-42)
    dependencies.namespaces.assert_not_called()
    dependencies.source.apply_to_namespace.assert_not_called()


def test_does_not_guess_between_related_businesses(dependencies):
    dependencies.spaces.get_space_detail.return_value = SimpleNamespace(
        extend={
            "resources": [
                {"resource_id": str(BIZ), "resource_type": "bkcc"},
                {"resource_id": "999", "resource_type": "bkcc"},
            ]
        }
    )
    with pytest.raises(CommandError, match="关联多个"):
        run(biz_id=-42)
    dependencies.namespaces.assert_not_called()
    dependencies.source.apply_to_namespace.assert_not_called()


def test_does_not_guess_between_projects(dependencies):
    dependencies.namespaces.return_value = [project(), project("second")]
    with pytest.raises(CommandError, match="--namespace"):
        run()
    dependencies.source.apply_to_namespace.assert_not_called()

    run("--namespace", NAMESPACE)
    dependencies.source.apply_to_namespace.assert_called_once_with(target_namespace=NAMESPACE, bk_biz_id=BIZ)


def test_does_not_select_another_business(dependencies):
    dependencies.namespaces.return_value = [project(biz_id=999)]
    with pytest.raises(CommandError, match="可用.*--namespace"):
        run()
    dependencies.detail.assert_not_called()
    dependencies.source.apply_to_namespace.assert_not_called()


def unlinked_space(dependencies):
    dependencies.spaces.get_space_detail.return_value = SimpleNamespace(extend={"resources": []})


@pytest.mark.parametrize("apm_config", [{}, {"version": 3}])
@pytest.mark.parametrize("dry_run", [False, True])
def test_migrated_trace_uses_metadata_version(dependencies, apm_config, dry_run):
    dependencies.application.trace_datasource.bkdata_datalink_config = apm_config

    output = run("--namespace", NAMESPACE, *(["--dry-run"] if dry_run else []), biz_id=-42)

    assert f"bk_data_id={DATA_ID}" in output
    dependencies.spaces.get_space_detail.assert_not_called()
    if dry_run:
        dependencies.source.apply_to_namespace.assert_not_called()
    else:
        dependencies.source.apply_to_namespace.assert_called_once_with(target_namespace=NAMESPACE, bk_biz_id=BIZ)


@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize("key", ["bk_biz_id", "bkBizId"])
def test_explicit_namespace_does_not_require_related_business(dependencies, dry_run, key):
    unlinked_space(dependencies)
    dependencies.detail.return_value = project(name="dtlinker", biz_id="789", key=key)

    output = run("--namespace", "dtlinker", *(["--dry-run"] if dry_run else []), biz_id=-4243055)

    dependencies.spaces.get_space_detail.assert_not_called()
    dependencies.namespaces.assert_not_called()
    dependencies.detail.assert_called_once_with(bk_tenant_id="system", name="dtlinker")
    assert "target_bk_biz_id=789" in output
    assert "namespace=dtlinker" in output
    if dry_run:
        assert "未提交下发" in output
        dependencies.source.apply_to_namespace.assert_not_called()
    else:
        dependencies.source.apply_to_namespace.assert_called_once_with(target_namespace="dtlinker", bk_biz_id=789)


def test_explicit_namespace_of_another_business_uses_the_project_business(dependencies):
    dependencies.namespaces.return_value = [project()]
    dependencies.detail.return_value = project(name="other-business-project", biz_id=999)

    output = run("--namespace", "other-business-project")

    dependencies.spaces.get_space_detail.assert_not_called()
    assert "target_bk_biz_id=999" in output
    dependencies.source.apply_to_namespace.assert_called_once_with(
        target_namespace="other-business-project", bk_biz_id=999
    )


def test_explicit_namespace_allows_space_with_multiple_related_businesses(dependencies):
    dependencies.spaces.get_space_detail.return_value = SimpleNamespace(
        extend={
            "resources": [
                {"resource_id": str(BIZ), "resource_type": "bkcc"},
                {"resource_id": "999", "resource_type": "bkcc"},
            ]
        }
    )

    run("--namespace", NAMESPACE, biz_id=-42)

    dependencies.spaces.get_space_detail.assert_not_called()
    dependencies.source.apply_to_namespace.assert_called_once_with(target_namespace=NAMESPACE, bk_biz_id=BIZ)


@pytest.mark.parametrize("namespace", ["bkmonitor", "bklog", "", "   ", " bklog "])
def test_explicit_managed_or_empty_namespace_does_not_share(dependencies, namespace):
    with pytest.raises(CommandError, match="受管命名空间|有效的目标"):
        run("--namespace", namespace)
    dependencies.detail.assert_not_called()
    dependencies.source.apply_to_namespace.assert_not_called()


@pytest.mark.parametrize("detail", [None, {}, {"metadata": {"name": NAMESPACE}, "spec": {}}, project(biz_id="")])
def test_explicit_namespace_without_project_or_business_does_not_share(dependencies, detail):
    dependencies.detail.return_value = detail
    with pytest.raises(CommandError, match="不存在或未配置所属业务"):
        run("--namespace", NAMESPACE)
    dependencies.source.apply_to_namespace.assert_not_called()


def test_explicit_namespace_query_failure_does_not_share(dependencies):
    dependencies.detail.side_effect = ValueError("namespace not found")
    with pytest.raises(CommandError, match="查询目标 BKBase 项目失败"):
        run("--namespace", "missing-project", "--dry-run")
    dependencies.source.apply_to_namespace.assert_not_called()


@pytest.mark.parametrize("dry_run", [False, True])
def test_explicit_namespace_keeps_source_checks(dependencies, dry_run):
    dependencies.registrations.return_value = None
    with pytest.raises(CommandError, match="尚未.*登记"):
        run("--namespace", NAMESPACE, *(["--dry-run"] if dry_run else []))
    dependencies.detail.assert_not_called()
    dependencies.source.apply_to_namespace.assert_not_called()


def test_unlinked_space_without_namespace_asks_for_namespace(dependencies):
    unlinked_space(dependencies)
    with pytest.raises(CommandError, match="没有可用的关联 CMDB 业务.*--namespace"):
        run(biz_id=-4243055)
    dependencies.namespaces.assert_not_called()
    dependencies.source.apply_to_namespace.assert_not_called()


def test_rechecks_project_before_sharing(dependencies):
    dependencies.detail.return_value = project(biz_id=999)
    with pytest.raises(CommandError, match="已不属于"):
        run()
    dependencies.source.apply_to_namespace.assert_not_called()


def test_dry_run_does_not_share(dependencies):
    output = run("--dry-run")
    assert f"namespace={NAMESPACE}" in output
    assert "未提交下发" in output
    dependencies.source.apply_to_namespace.assert_not_called()


def test_application_must_exist_in_requested_space(dependencies):
    dependencies.apps.return_value.first.return_value = None
    with pytest.raises(CommandError, match="应用不存在"):
        run()
    dependencies.sources.assert_not_called()
    dependencies.source.apply_to_namespace.assert_not_called()


@pytest.mark.parametrize("direct", [False, True])
@pytest.mark.parametrize(
    "mode, error",
    [("shared", "共享 Trace"), ("missing", "不存在 Trace Data ID"), ("v3", "V4"), ("unregistered", "尚未.*登记")],
)
def test_unsupported_trace_does_not_share(dependencies, mode, error, direct):
    trace = dependencies.application.trace_datasource
    if mode == "shared":
        trace.shared_datasource_id = 1
    elif mode == "missing":
        dependencies.sources.return_value.first.return_value = None
    elif mode == "v3":
        dependencies.source.created_from = "bkgse"
    else:
        dependencies.registrations.return_value = None

    with pytest.raises(CommandError, match=error):
        if direct:
            run("--namespace", NAMESPACE, "--target_bk_biz_id=789")
        else:
            run()
    dependencies.namespaces.assert_not_called()
    dependencies.source.apply_to_namespace.assert_not_called()


def test_failed_apply_does_not_report_success(dependencies):
    dependencies.source.apply_to_namespace.side_effect = ValueError("synthetic apply error")
    with pytest.raises(CommandError, match="下发 Trace Data ID 失败"):
        run()
