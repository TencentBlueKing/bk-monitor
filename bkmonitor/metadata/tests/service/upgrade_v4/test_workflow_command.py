import importlib
import json
from io import StringIO

import pytest
from django.core.management.base import CommandError

command_module = importlib.import_module("metadata.management.commands.upgrade_v4")


def baseline(tmp_path):
    row = {
        "data_id": 1,
        "scenes": ["custom-metric"],
        "state": "pending",
        "tables": [{"table_id": "synthetic.table", "biz_id": 1, "enabled": True}],
        "consumers": [],
        "reasons": [],
        "etl_config": "bk_standard_v2_time_series",
    }
    path = tmp_path / "inventory.json"
    path.write_text(json.dumps({"step": "inventory", "items": [row]}))
    return path, row


def invoke(*args):
    command = command_module.Command(stdout=StringIO(), stderr=StringIO())
    command.handle(**vars(command.create_parser("manage.py", "upgrade_v4").parse_args(args)))
    return json.loads(command.stdout.getvalue())


def test_migrate_default_only_applies_selected_configuration(mocker, tmp_path):
    path, row = baseline(tmp_path)
    mocker.patch.object(command_module.upgrade, "inventory", return_value={"items": [row]})
    migrate = mocker.patch.object(
        command_module,
        "migrate_items",
        return_value={
            "success": True,
            "results": [{"data_id": 1, "success": True, "table_ids": ["synthetic.table"], "spaces": []}],
        },
    )
    inspect = mocker.patch.object(command_module, "inspect_items")
    route = mocker.patch.object(command_module.upgrade, "refresh_routes")
    result = invoke("migrate", "--all", "--from-inventory", str(path), "--output", str(tmp_path / "migration.json"))
    assert result["success"]
    migrate.assert_called_once_with([row], vm_cluster_name=None, include_legacy=False)
    inspect.assert_not_called()
    route.assert_not_called()


def test_migrate_requires_result_path_before_writing_configuration(mocker, tmp_path):
    path, row = baseline(tmp_path)
    mocker.patch.object(command_module.upgrade, "inventory", return_value={"items": [row]})
    migrate = mocker.patch.object(command_module, "migrate_items")
    with pytest.raises(CommandError):
        invoke("migrate", "--all", "--from-inventory", str(path))
    migrate.assert_not_called()


def test_inventory_baseline_requires_output(mocker):
    inventory = mocker.patch.object(command_module.upgrade, "inventory")
    with pytest.raises(CommandError):
        invoke("inventory", "--capture-baseline")
    inventory.assert_not_called()


def test_explicit_vm_and_dataid_selection(mocker, tmp_path):
    path, row = baseline(tmp_path)
    mocker.patch.object(command_module.upgrade, "inventory", return_value={"items": [row]})
    migrate = mocker.patch.object(command_module, "migrate_items", return_value={"success": True, "results": []})
    invoke(
        "migrate",
        "--from-inventory",
        str(path),
        "--data-ids",
        "1",
        "--vm-cluster-name",
        "other",
        "--output",
        str(tmp_path / "migration.json"),
    )
    migrate.assert_called_once_with([row], vm_cluster_name="other", include_legacy=False)


def test_verify_is_read_only_and_preserves_unknown_baseline(mocker, tmp_path):
    path, row = baseline(tmp_path)
    mocker.patch.object(command_module.upgrade, "inventory", return_value={"items": [row]})
    migrate = mocker.patch.object(command_module, "migrate_items")
    mocker.patch.object(
        command_module,
        "inspect_items",
        return_value={
            "results": [
                {"data_id": 1, "components": {"ready": True}, "outputs": [{"state": "no_data", "has_data": False}]}
            ]
        },
    )
    with pytest.raises(CommandError):
        invoke("verify", "--from-inventory", str(path))
    migrate.assert_not_called()


def test_report_cannot_overwrite_baseline(mocker, tmp_path):
    path, row = baseline(tmp_path)
    before = path.read_text()
    migrate = mocker.patch.object(command_module, "migrate_items")
    with pytest.raises(CommandError):
        invoke("migrate", "--all", "--from-inventory", str(path), "--output", str(path))
    assert path.read_text() == before
    migrate.assert_not_called()


@pytest.fixture(autouse=True)
def runtime_is_deployed(mocker):
    mocker.patch.object(command_module.upgrade, "check_runtime", return_value={"success": True, "results": []})


def test_partial_failure_report_retries_only_failed_sources(tmp_path):
    from metadata.service.upgrade_v4.report import render

    report = {
        "step": "migrate",
        "parameters": {"directory": str(tmp_path)},
        "vm_by_data_id": {1: "first", 2: "second"},
        "success": False,
        "results": [
            {"data_id": 1, "success": True},
            {"data_id": 2, "success": False, "error": "failed", "results": [{"error": "bad | config"}]},
        ],
    }
    inventory = {"items": [{"data_id": 1, "data_name": "test | metric"}]}
    text = render(report, inventory, report)
    assert "bad &#124; config" in text and "test &#124; metric" in text
    assert 'apply "$R" --data-ids 2 --vm-for-data-id 2 second' in text and "--all" not in text


def test_preview_after_json_round_trip_keeps_vm():
    from metadata.service.upgrade_v4.report import source_rows

    plan = {"step": "preview", "planned": [1, 2], "vm_by_data_id": {1: "synthetic_vm"}}
    for preview in (plan, json.loads(json.dumps(plan))):
        rows = source_rows(preview, {}, preview)
        assert "synthetic_vm" in rows[0] and "沿用 ES" in rows[1]


def test_verify_error_before_inspection_retries_results(tmp_path):
    from metadata.service.upgrade_v4.report import write_report

    path = tmp_path / "verify.md"
    write_report(
        path, {"step": "verify", "success": False, "parameters": {"directory": str(tmp_path)}, "error": "failed"}
    )
    text = path.read_text()
    assert 'upgrade_v4 results "$D"' in text
    assert "upgrade_v4 apply" not in text
