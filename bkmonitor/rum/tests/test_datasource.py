from constants.rum import RUM_RESULT_TABLE_OPTION, RumDataSourceConfig
from metadata.models import ResultTable, ResultTableOption
from rum.models import RumDataSource


def _build_rum_datasource(*, result_table_id: str = "") -> RumDataSource:
    return RumDataSource(
        bk_biz_id=2,
        app_name="demo",
        bk_data_id=10001,
        result_table_id=result_table_id,
    )


def test_build_v4_datalink_option_contains_rum_clean_rules():
    option = RumDataSource._build_v4_datalink_option()

    assert option["es_storage_config"] == {
        "unique_field_list": RUM_RESULT_TABLE_OPTION["es_unique_field_list"],
        "json_field_list": [],
    }
    assert option["doris_storage_config"] is None

    rules = option["clean_rules"]
    assert [rule["operator"]["type"] for rule in rules[:4]] == ["json_de", "get", "iter", "assign"]
    field_rules = {rule["output_id"]: rule for rule in rules[4:]}
    assert set(field_rules) == {field["field_name"] for field in RumDataSourceConfig.RUM_FIELD_LIST}
    assert field_rules["attributes"]["operator"]["output_type"] == "dict"
    assert field_rules["events"]["operator"]["output_type"] == "nested"
    assert field_rules["kind"]["operator"]["output_type"] == "long"
    assert field_rules["span_id"]["operator"]["output_type"] == "string"


def test_build_result_table_option_enables_v4_only_when_requested():
    datasource = _build_rum_datasource()

    legacy_option = datasource._build_result_table_option(use_bkbase_v4_link=False)
    v4_option = datasource._build_result_table_option(use_bkbase_v4_link=True)

    assert legacy_option == RUM_RESULT_TABLE_OPTION
    assert ResultTableOption.OPTION_ENABLE_V4_LOG_DATA_LINK not in legacy_option
    assert v4_option[ResultTableOption.OPTION_ENABLE_V4_LOG_DATA_LINK] is True
    assert v4_option[ResultTableOption.OPTION_V4_LOG_DATA_LINK] == datasource._build_v4_datalink_option()


def test_should_enable_v4_for_new_rum_application(settings, mocker):
    settings.ENABLE_NEW_RUM_APP_BKDATA = True
    datasource = _build_rum_datasource()
    mocker.patch.object(datasource, "_has_v4_datalink_option", return_value=False)

    assert datasource._should_enable_bkdata_datalink(datasource.table_id, "system") is True


def test_should_not_implicitly_migrate_existing_rum_application(settings, mocker):
    settings.ENABLE_NEW_RUM_APP_BKDATA = True
    datasource = _build_rum_datasource(result_table_id="2_bkrum.rum_demo")
    mocker.patch.object(datasource, "_has_v4_datalink_option", return_value=False)

    assert datasource._should_enable_bkdata_datalink(datasource.table_id, "system") is False


def test_should_preserve_manually_migrated_rum_application(settings, mocker):
    settings.ENABLE_NEW_RUM_APP_BKDATA = False
    datasource = _build_rum_datasource(result_table_id="2_bkrum.rum_demo")
    mocker.patch.object(datasource, "_has_v4_datalink_option", return_value=True)

    assert datasource._should_enable_bkdata_datalink(datasource.table_id, "system") is True


def test_apply_datalink_delegates_to_metadata_for_v4(mocker):
    datasource = _build_rum_datasource(result_table_id="2_bkrum.rum_demo")
    mocker.patch("rum.models.datasource.bk_biz_id_to_bk_tenant_id", return_value="system")
    mocker.patch.object(datasource, "_has_v4_datalink_option", return_value=True)
    result_table = mocker.Mock()
    get_result_table = mocker.patch.object(ResultTable.objects, "get", return_value=result_table)

    datasource.apply_datalink()

    get_result_table.assert_called_once_with(bk_tenant_id="system", table_id="2_bkrum.rum_demo")
    result_table.apply_datalink.assert_called_once_with()


def test_apply_datalink_skips_legacy_rum_application(mocker):
    datasource = _build_rum_datasource(result_table_id="2_bkrum.rum_demo")
    mocker.patch.object(datasource, "_has_v4_datalink_option", return_value=False)
    get_result_table = mocker.patch.object(ResultTable.objects, "get")

    datasource.apply_datalink()

    get_result_table.assert_not_called()


def test_apply_datasource_applies_datalink_after_result_table(mocker):
    datasource = mocker.Mock()
    queryset = mocker.Mock()
    queryset.first.return_value = datasource
    mocker.patch.object(RumDataSource.objects, "filter", return_value=queryset)

    RumDataSource.apply_datasource.__wrapped__(RumDataSource, 2, "demo", option=True, es_storage_cluster=10)

    datasource.create_data_id.assert_called_once_with()
    datasource.create_or_update_result_table.assert_called_once_with(option=True, es_storage_cluster=10)
    datasource.apply_datalink.assert_called_once_with()


def test_create_new_result_table_declares_v4_datalink(settings, mocker):
    settings.ENABLE_NEW_RUM_APP_BKDATA = True
    datasource = _build_rum_datasource()
    mocker.patch.object(datasource, "_has_v4_datalink_option", return_value=False)
    mocker.patch.object(datasource, "update_or_create_index_set", return_value=(100, "rum-index-set"))
    mocker.patch.object(datasource, "save")
    mocker.patch("rum.models.datasource.bk_biz_id_to_bk_tenant_id", return_value="system")
    mocker.patch(
        "rum.models.datasource.api.metadata.query_cluster_info",
        return_value=[{"cluster_config": {"custom_option": "{}"}}],
    )
    create_result_table = mocker.patch("rum.models.datasource.resource.metadata.create_result_table")

    datasource.create_or_update_result_table(
        es_storage_cluster=10,
        es_retention=7,
        es_number_of_replicas=0,
        es_shards=3,
        es_slice_size=100,
    )

    params = create_result_table.call_args.args[0]
    assert params["is_sync_db"] is False
    assert params["option"][ResultTableOption.OPTION_ENABLE_V4_LOG_DATA_LINK] is True
    assert params["option"][ResultTableOption.OPTION_V4_LOG_DATA_LINK] == datasource._build_v4_datalink_option()
