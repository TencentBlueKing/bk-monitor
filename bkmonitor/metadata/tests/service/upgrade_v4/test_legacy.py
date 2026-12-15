"""合成来源验证废弃组件名单、清理中断重入与新版插件隔离。"""

from types import SimpleNamespace

import pytest

from metadata.service.upgrade_v4 import legacy, migration
from metadata.service.upgrade_v4.inventory import source_scene


@pytest.mark.parametrize("etl", list(legacy.LEGACY_COMPONENT_ETLS))
def test_exact_legacy_etl_disables_without_removing_tables(mocker, settings, etl):
    settings.ENABLE_MULTI_TENANT_MODE = False
    source = mocker.Mock(etl_config=etl, is_enable=True)
    mocker.patch.object(legacy.models.DataSource.objects, "get", return_value=source)
    result = legacy.disable_legacy_component(1)
    assert not source.is_enable and result["action"] == "disabled_legacy_component"
    source.save.assert_called_once_with(update_fields=["is_enable"])
    source.delete_consul_config.assert_called_once_with()
    source.delete.assert_not_called()
    assert result["table_ids"] == result["spaces"] == []
    assert source_scene(SimpleNamespace(etl_config=etl)) == "legacy-component"


@pytest.mark.parametrize("etl", ["bk_standard", "bk_exporter", "bk_standard_v2_time_series", "bk_gse_custom_string"])
def test_nonlegacy_sources_cannot_be_disabled_here(mocker, settings, etl):
    settings.ENABLE_MULTI_TENANT_MODE = False
    source = mocker.Mock(etl_config=etl, data_name="mysql", is_enable=True)
    mocker.patch.object(legacy.models.DataSource.objects, "get", return_value=source)
    with pytest.raises(ValueError, match="五类"):
        legacy.disable_legacy_component(1)
    source.save.assert_not_called()
    source.delete_consul_config.assert_not_called()


def test_cleanup_failure_can_resume_after_flag_already_disabled(mocker, settings):
    settings.ENABLE_MULTI_TENANT_MODE = False
    source = mocker.Mock(etl_config="bk_component_mysql", is_enable=True)
    source.delete_consul_config.side_effect = [RuntimeError("synthetic interrupted cleanup"), None]
    mocker.patch.object(legacy.models.DataSource.objects, "get", return_value=source)
    with pytest.raises(RuntimeError):
        legacy.disable_legacy_component(1)
    assert not source.is_enable
    result = legacy.disable_legacy_component(1)
    assert not result["was_enabled"]
    assert source.delete_consul_config.call_count == 2
    source.save.assert_called_once()


def test_migrate_retries_retired_cleanup_even_for_disabled_snapshot(mocker):
    disable = mocker.patch.object(migration, "disable_legacy_component", return_value={"action": "disabled"})
    metric = mocker.patch.object(migration.metrics, "migrate_metric")
    result = migration.migrate_item(
        {"data_id": 1, "etl_config": "bk_component_redis", "scenes": ["legacy-component"], "state": "retired"},
        "synthetic_vm",
        include_legacy=True,
    )
    assert result["action"] == "disabled"
    disable.assert_called_once_with(1)
    metric.assert_not_called()
