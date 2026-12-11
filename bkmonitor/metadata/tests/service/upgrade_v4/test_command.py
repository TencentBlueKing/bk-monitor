"""分步命令的选择边界、失败报告和独立重试。"""

import importlib
import json
from io import StringIO
from pathlib import Path

import pytest
from django.core.management.base import CommandError

from metadata.management.commands.upgrade_v4 import Command, route_targets
from metadata.service import upgrade_v4 as upgrade

command_module = importlib.import_module("metadata.management.commands.upgrade_v4")


def invoke(*args):
    command = Command(stdout=StringIO(), stderr=StringIO())
    options = vars(command.create_parser("manage.py", "upgrade_v4").parse_args(args))
    command.handle(**options)
    return json.loads(command.stdout.getvalue())


def prepared(*items):
    return {"results": list(items), "routes": {"mode": "none"}}


def success(data_id=1, table="rt1", space="2"):
    return {"item": data_id, "success": True, "data_id": data_id, "table_ids": [table], "spaces": [["bkcc", space]]}


def write_report(tmp_path, name, *items):
    path = tmp_path / name
    path.write_text(json.dumps({"step": "prepare", **prepared(*items)}))
    return str(path)


@pytest.mark.parametrize(
    "args",
    [
        (),
        ("prepare", "plugin"),
        ("prepare", "plugin", "--all", "--data-ids", "1", "--vm-cluster-name", "vm"),
        ("prepare", "plugin", "--task-ids", "1", "--vm-cluster-name", "vm"),
        ("prepare", "plugin", "--data-ids", "1"),
        ("prepare", "builtin-metric", "--all", "--vm-cluster-name", "vm"),
        ("finalize", "--all"),
        ("run-all",),
    ],
)
def test_invalid_scope_never_starts_migration(mocker, args):
    migrate = mocker.patch.object(upgrade, "migrate_plugins")
    finalize = mocker.patch.object(upgrade, "finalize_transfer")
    with pytest.raises(CommandError):
        invoke(*args)
    migrate.assert_not_called()
    finalize.assert_not_called()


def test_prepare_only_runs_selected_scene_and_no_followup(mocker):
    migrate = mocker.patch.object(upgrade, "migrate_plugins", return_value=prepared(success()))
    routes = mocker.patch.object(upgrade, "refresh_routes")
    finalize = mocker.patch.object(upgrade, "finalize_transfer")
    state = mocker.patch.object(command_module, "component_status")
    report = invoke("prepare", "plugin", "--data-ids", "1", "--vm-cluster-name", "vm")
    migrate.assert_called_once_with(data_ids=[1], vm_cluster_name="vm", route_refresh="none")
    routes.assert_not_called()
    finalize.assert_not_called()
    state.assert_not_called()
    assert report["success"] and report["targets"]["table_ids"] == ["rt1"]


def test_all_is_only_current_scene(mocker):
    migrate = mocker.patch.object(upgrade, "migrate_custom_metrics", return_value=prepared(success()))
    plugin = mocker.patch.object(upgrade, "migrate_plugins")
    invoke("prepare", "custom-metric", "--all", "--vm-cluster-name", "vm")
    migrate.assert_called_once_with(data_ids=None, bk_biz_ids=None, vm_cluster_name="vm", route_refresh="none")
    plugin.assert_not_called()


def test_container_event_only_needs_no_vm(mocker):
    migrate = mocker.patch.object(upgrade, "migrate_containers", return_value=prepared(success()))
    invoke("prepare", "container", "--bcs-cluster-ids", "BCS-1", "--kind", "events")
    migrate.assert_called_once_with(
        cluster_ids=["BCS-1"], bk_biz_ids=None, metrics=False, events=True, route_refresh="none"
    )


def test_prepare_failure_report_preserves_success_and_can_refresh_without_reapplying(mocker, tmp_path):
    migrate = mocker.patch.object(
        upgrade,
        "migrate_plugins",
        return_value=prepared(success(), {"item": 2, "success": False, "error": "apply failed"}),
    )
    path = tmp_path / "prepare.json"
    with pytest.raises(CommandError):
        invoke("prepare", "plugin", "--data-ids", "1", "2", "--vm-cluster-name", "vm", "--output", str(path))
    report = json.loads(path.read_text())
    assert report["results"][1]["error"] == "apply failed"
    assert report["targets"] == {"table_ids": ["rt1"], "spaces": [["bkcc", "2"]]}
    refresh = mocker.patch.object(upgrade, "refresh_routes", return_value={})
    invoke("routes", "--from-report", str(path), "--mode", "rt_and_data_label")
    refresh.assert_called_once_with(
        table_ids=["rt1"], spaces=[("bkcc", "2")], mode="rt_and_data_label", is_publish=True
    )
    assert migrate.call_count == 1


def test_route_error_does_not_lose_completed_prepare_results(mocker, tmp_path):
    migrate = mocker.patch.object(upgrade, "migrate_plugins", return_value=prepared(success()))
    mocker.patch.object(upgrade, "refresh_routes", side_effect=RuntimeError("redis unavailable"))
    path = tmp_path / "prepare.json"
    with pytest.raises(CommandError):
        invoke(
            "prepare",
            "plugin",
            "--data-ids",
            "1",
            "--vm-cluster-name",
            "vm",
            "--route-refresh",
            "rt",
            "--output",
            str(path),
        )
    result = json.loads(path.read_text())
    assert result["results"][0]["success"]
    assert result["route_error"] == "redis unavailable"
    assert result["targets"]["table_ids"] == ["rt1"]
    assert migrate.call_count == 1


def test_merge_reports_only_refreshes_selected_space_once(mocker, tmp_path):
    first = write_report(tmp_path, "first.json", success(), {**success(9), "skipped": "disabled"})
    second = write_report(tmp_path, "second.json", success(2, "rt2"), {"item": 3, "success": False})
    refresh = mocker.patch.object(upgrade, "refresh_routes", return_value={})
    invoke("routes", "--from-report", first, second, "--mode", "space", "--no-publish")
    refresh.assert_called_once_with(table_ids=["rt1", "rt2"], spaces=[("bkcc", "2")], mode="space", is_publish=False)


def test_status_pending_does_not_apply_or_finalize(mocker, tmp_path):
    state = mocker.patch.object(
        command_module,
        "component_status",
        return_value={"ready": False, "links": ["link"], "components": [{"status": "Pending"}]},
    )
    migrate = mocker.patch.object(upgrade, "migrate_plugins")
    finalize = mocker.patch.object(upgrade, "finalize_transfer")
    path = tmp_path / "status.json"
    with pytest.raises(CommandError):
        invoke("status", "--data-ids", "1", "--output", str(path))
    assert not json.loads(path.read_text())["results"][0]["components_ok"]
    state.assert_called_once_with(1)
    migrate.assert_not_called()
    finalize.assert_not_called()


def test_status_report_selects_only_successful_non_skipped_dataids(mocker, tmp_path):
    path = write_report(tmp_path, "prepare.json", success(), success(), {**success(3), "skipped": "disabled"})
    state = mocker.patch.object(
        command_module,
        "component_status",
        return_value={"ready": True, "links": ["l"], "components": [{"status": "Ok"}]},
    )
    assert invoke("status", "--from-report", path)["success"]
    state.assert_called_once_with(1)


def test_finalize_continues_after_one_failure_and_same_selection_can_retry(mocker, tmp_path):
    finalize = mocker.patch.object(upgrade, "finalize_transfer", side_effect=[RuntimeError("consul"), [2], [1], [2]])
    path = tmp_path / "finalize.json"
    with pytest.raises(CommandError):
        invoke("finalize", "--skip-status-check", "--data-ids", "1", "2", "--output", str(path))
    assert [item["success"] for item in json.loads(path.read_text())["results"]] == [False, True]
    assert invoke("finalize", "--skip-status-check", "--data-ids", "1", "2")["success"]
    assert [call.args[0] for call in finalize.call_args_list] == [[1], [2], [1], [2]]


def test_unwritable_report_and_input_output_overlap_have_no_side_effect(mocker, tmp_path):
    finalize = mocker.patch.object(upgrade, "finalize_transfer")
    with pytest.raises(CommandError):
        invoke("finalize", "--data-ids", "1", "--output", str(tmp_path / "missing" / "out.json"))
    finalize.assert_not_called()
    path = write_report(tmp_path, "input.json", success())
    with pytest.raises(CommandError):
        invoke("routes", "--from-report", path, "--mode", "all", "--output", path)
    assert json.loads(Path(path).read_text())["step"] == "prepare"


def test_wrong_report_step_rejected_before_refresh(mocker, tmp_path):
    path = tmp_path / "status.json"
    path.write_text('{"step": "status", "results": []}')
    refresh = mocker.patch.object(upgrade, "refresh_routes")
    with pytest.raises(CommandError):
        invoke("routes", "--from-report", str(path), "--mode", "all")
    refresh.assert_not_called()


def test_check_missing_or_unregistered_cluster_is_not_reported_ready(mocker):
    mocker.patch.object(upgrade, "check_bkbase_api", return_value={"success": True})
    mocker.patch.object(
        upgrade, "check_settings", return_value={"single_tenant": True, "v4_enabled": True, "data_bk_biz_id": 1}
    )
    check = mocker.patch.object(
        upgrade,
        "check_cluster_registration",
        return_value=[{"cluster_id": 1, "namespaces": {"bklog": {"registered": False}}}],
    )
    register = mocker.patch.object(upgrade, "register_clusters")
    with pytest.raises(CommandError):
        invoke("check", "--storage-cluster-ids", "1", "2")
    check.assert_called_once_with([1, 2])
    register.assert_not_called()


def test_switch_and_deploy_are_independent(mocker):
    switch = mocker.patch.object(upgrade, "switch_uptimecheck_tasks", return_value=[])
    deploy = mocker.patch.object(upgrade, "deploy_uptimecheck_tasks", return_value=[])
    invoke("switch-uptime", "--task-ids", "1")
    switch.assert_called_once_with([1], deploy=False)
    deploy.assert_not_called()
    invoke("deploy-uptime", "--task-ids", "1")
    deploy.assert_called_once_with([1])


def test_no_route_targets_is_empty_not_full_tenant():
    assert route_targets([]) == {"table_ids": [], "spaces": []}


def test_real_management_execute_keeps_django_system_check_method(mocker):
    mocker.patch.object(upgrade, "check_bkbase_api", return_value={"success": True})
    from django.core.management.base import BaseCommand

    checks = mocker.patch.object(BaseCommand, "check")
    mocker.patch.object(
        upgrade, "check_settings", return_value={"single_tenant": True, "v4_enabled": True, "data_bk_biz_id": 1}
    )
    command = Command(stdout=StringIO(), stderr=StringIO())
    options = vars(command.create_parser("manage.py", "upgrade_v4").parse_args(["check"]))
    command.execute(**options)
    checks.assert_called_once()
    assert json.loads(command.stdout.getvalue())["success"]


@pytest.mark.parametrize("check", [False, True])
def test_prepare_status_check_is_opt_in(mocker, check):
    mocker.patch.object(upgrade, "migrate_plugins", return_value=prepared(success()))
    state = mocker.patch.object(
        command_module,
        "component_status",
        return_value={"ready": True, "links": ["l"], "components": [{"status": "Ok"}]},
    )
    routes = mocker.patch.object(upgrade, "refresh_routes")
    args = ["prepare", "plugin", "--data-ids", "1", "--vm-cluster-name", "vm"]
    if check:
        args.append("--check-status")
    report = invoke(*args)
    assert state.call_count == int(check)
    assert ("status" in report) == check
    routes.assert_not_called()


def test_finalize_optional_check_skips_pending_but_continues_ready(mocker):
    state = mocker.patch.object(
        command_module,
        "component_status",
        side_effect=[
            {"ready": False, "links": ["l1"], "components": [{"status": "Pending"}]},
            {"ready": True, "links": ["l2"], "components": [{"status": "Ok"}]},
        ],
    )
    finalize = mocker.patch.object(upgrade, "finalize_transfer", return_value=[2])
    with pytest.raises(CommandError):
        invoke("finalize", "--data-ids", "1", "2", "--check-status")
    assert state.call_count == 2
    finalize.assert_called_once_with([2])


def test_finalize_skip_status_check_does_not_query_status(mocker):
    state = mocker.patch.object(command_module, "component_status")
    mocker.patch.object(upgrade, "finalize_transfer", return_value=[1])
    invoke("finalize", "--skip-status-check", "--data-ids", "1")
    state.assert_not_called()


def test_storage_command_defaults_and_skip_status(mocker):
    storage = mocker.patch.object(upgrade, "prepare_storage", return_value={"success": True})
    invoke("prepare-storage")
    storage.assert_called_once_with(None, register=True, check_status=True, wait_timeout=60, poll_interval=5)
    invoke("prepare-storage", "--storage-cluster-ids", "7", "--skip-status")
    assert storage.call_args.args == ([7],)
    assert not storage.call_args.kwargs["check_status"]
    invoke("storage-status", "--wait-timeout", "0")
    assert not storage.call_args.kwargs["register"]


@pytest.mark.parametrize("args", [("--wait-timeout", "-1"), ("--poll-interval", "0")])
def test_storage_invalid_wait_parameters_do_not_register(mocker, args):
    storage = mocker.patch.object(upgrade, "prepare_storage")
    with pytest.raises(CommandError):
        invoke("prepare-storage", *args)
    storage.assert_not_called()


def test_inventory_is_independent_and_supports_local_scope(mocker):
    inventory = mocker.patch.object(upgrade, "inventory", return_value={"success": True, "items": []})
    storage = mocker.patch.object(upgrade, "prepare_storage")
    migrate = mocker.patch.object(upgrade, "migrate_plugins")
    invoke("inventory", "--scene", "plugin", "--data-ids", "7")
    inventory.assert_called_once_with([7], scene="plugin")
    storage.assert_not_called()
    migrate.assert_not_called()


def test_check_api_failure_returns_nonzero_and_no_register(mocker):
    mocker.patch.object(
        upgrade, "check_settings", return_value={"single_tenant": True, "v4_enabled": True, "data_bk_biz_id": 1}
    )
    mocker.patch.object(upgrade, "check_bkbase_api", return_value={"success": False})
    storage = mocker.patch.object(upgrade, "prepare_storage")
    with pytest.raises(CommandError):
        invoke("check")
    storage.assert_not_called()


@pytest.fixture(autouse=True)
def runtime_is_deployed(mocker):
    mocker.patch.object(upgrade, "check_unify_query_api", return_value={"success": True})
    mocker.patch.object(upgrade, "check_runtime", return_value={"success": True, "results": []})


def test_finalize_refuses_missing_components_even_when_existing_ones_are_ok(mocker):
    verification = importlib.import_module("metadata.service.upgrade_v4.verification")
    mocker.patch.object(
        verification,
        "check_data_link",
        return_value={
            "links": ["synthetic_link"],
            "components": [{"kind": "DataIdConfig", "status": "Ok"}],
        },
    )
    finalize = mocker.patch.object(upgrade, "finalize_transfer")
    with pytest.raises(CommandError):
        invoke("finalize", "--data-ids", "1", "--check-status")
    finalize.assert_not_called()


def test_legacy_disable_does_not_check_nonexistent_v4_components(mocker):
    disable = mocker.patch.object(
        upgrade,
        "disable_legacy_components",
        return_value=prepared({"item": 1, "data_id": 1, "success": True, "skipped": "retired"}),
    )
    status = mocker.patch.object(command_module, "component_status")
    result = invoke("prepare", "legacy-component", "--data-ids", "1", "--check-status")
    assert result["success"] and result["status"]["skipped"]
    disable.assert_called_once_with(data_ids=[1], route_refresh="none")
    status.assert_not_called()


def test_sync_metrics_report_uses_target_data_ids(mocker, tmp_path):
    path = write_report(tmp_path, "migration.json", {**success(701), "target_data_ids": [702]})
    sync = mocker.patch.object(upgrade, "sync_metric_metadata", return_value={"success": True})
    assert invoke("sync-metrics", "--from-report", path)["success"]
    sync.assert_called_once_with([702], route_refresh="none", is_publish=True)


def test_check_unify_query_failure_is_nonzero(mocker, tmp_path):
    from core.drf_resource import api
    from metadata.service.upgrade_v4 import prerequisites

    mocker.patch.object(
        upgrade, "check_settings", return_value={"single_tenant": True, "v4_enabled": True, "data_bk_biz_id": 2}
    )
    mocker.patch.object(upgrade, "check_bkbase_api", return_value={"success": True})
    mocker.patch.object(upgrade, "check_unify_query_api", side_effect=prerequisites.check_unify_query_api)
    mocker.patch.object(api.unify_query, "query_data_by_promql", side_effect=TimeoutError("unify-query timeout"))
    path = tmp_path / "check.json"
    with pytest.raises(CommandError):
        invoke("check", "--output", str(path))
    report = json.loads(path.read_text())
    assert not report["success"] and not report["unify_query_api"]["success"]
    assert report["unify_query_api"]["probe"] == "vector(1)"
    assert report["unify_query_api"]["sample_query_verified"] is False
