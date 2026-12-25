import pytest

from apm.models import datasource as apm
from rum.models import datasource as rum


@pytest.mark.parametrize(
    ("model", "enabled", "tail_sampling", "use_bkdata"),
    [
        (apm.TraceDataSource, True, False, True),
        (apm.TraceDataSource, False, False, False),
        (apm.TraceDataSource, True, True, True),
        (rum.RumDataSource, True, False, True),
        (rum.RumDataSource, False, False, False),
        (apm.MetricDataSource, True, False, False),
        (rum.MetricDataSource, True, False, False),
    ],
)
def test_new_data_id_source(mocker, settings, model, enabled, tail_sampling, use_bkdata):
    settings.ENABLE_NEW_APM_APP_BKDATA_TRACING = enabled
    settings.ENABLE_NEW_RUM_APP_BKDATA = enabled
    source = model(bk_biz_id=7, app_name="demo", bk_data_id=-1)
    mocker.patch.object(source, "save")
    mocker.patch.object(apm.DataLink, "get_data_link", return_value=None)
    mocker.patch.object(apm.TraceDataSource, "_has_legacy_v4_tracing_datalink_option", return_value=False)
    flow = mocker.patch.object(apm.BkdataFlowConfig.objects, "filter")
    flow.return_value.exclude.return_value.exclude.return_value.exists.return_value = tail_sampling
    mocker.patch.object(rum.RumDataSource, "_has_v4_datalink_option", return_value=False)
    module = apm if isinstance(source, apm.ApmDataSourceConfigBase) else rum
    mocker.patch.object(module, "bk_biz_id_to_bk_tenant_id", return_value="tenant-a")
    mocker.patch.object(module, "get_global_user", return_value="operator")
    metadata = mocker.patch.object(module, "resource", mocker.Mock()).metadata
    metadata.query_data_source.side_effect = module.metadata_models.DataSource.DoesNotExist
    metadata.create_data_id.return_value = {"bk_data_id": 17}

    source.create_data_id()

    params = metadata.create_data_id.call_args.args[0]
    if tail_sampling:
        options = source._build_result_table_option(use_bkbase_v4_link=True)
        assert options[apm.metadata_models.ResultTableOption.OPTION_ENABLE_V4_LOG_DATA_LINK] is False
    if use_bkdata:
        assert params["created_from"] == "bkdata"
    else:
        assert "created_from" not in params


def test_shared_trace_uses_reserved_table_for_v4(mocker, settings):
    settings.BKAPP_ADMIN_BIZ_ID = 7
    settings.ENABLE_NEW_APM_APP_BKDATA_TRACING = False
    source = apm.TraceDataSource(bk_biz_id=8, app_name="demo", bk_data_id=-1)
    shared = mocker.Mock()
    reserved = shared.reserve.return_value
    reserved.data_name = "shared_trace"
    reserved.table_id = "shared.trace"
    reserved.to_shared_info.return_value = {}
    mocker.patch.object(source, "save")
    mocker.patch.object(source, "create_or_update_result_table")
    mocker.patch.object(source, "to_link_info", return_value={})
    mocker.patch.object(apm.DataLink, "get_data_link", return_value=None)
    legacy = mocker.patch.object(source, "_has_legacy_v4_tracing_datalink_option", return_value=True)
    mocker.patch.object(apm, "get_global_user", return_value="operator")
    metadata = mocker.patch.object(apm, "resource", mocker.Mock()).metadata
    metadata.query_data_source.side_effect = apm.metadata_models.DataSource.DoesNotExist
    metadata.create_data_id.return_value = {"bk_data_id": 17}

    source._create_shared_datasource(shared)

    legacy.assert_called_once_with(table_id=reserved.table_id, bk_tenant_id=apm.DEFAULT_TENANT_ID)
    params = metadata.create_data_id.call_args.args[0]
    assert params["created_from"] == "bkdata"
    assert params["data_name"] == reserved.data_name
    assert params["bk_tenant_id"] == apm.DEFAULT_TENANT_ID
