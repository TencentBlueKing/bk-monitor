"""DataSource 模型的聚焦回归用例。"""

import pytest
from django.conf import settings

from constants.common import DEFAULT_TENANT_ID
from metadata import models
from metadata.models.constants import DataIdCreatedFromSystem
from metadata.models.data_link import DataIdConfig

pytestmark = pytest.mark.django_db(databases="__all__")


@pytest.fixture
def v4_data_source_records():
    """创建 v4 数据源所需的最小标签与 Kafka 集群。"""
    models.Label.objects.update_or_create(
        label_id="test_v4_source",
        defaults={"label_name": "V4 test source", "label_type": models.Label.LABEL_TYPE_SOURCE},
    )
    models.Label.objects.update_or_create(
        label_id="test_v4_type",
        defaults={"label_name": "V4 test type", "label_type": models.Label.LABEL_TYPE_TYPE},
    )
    models.ClusterInfo.objects.filter(
        bk_tenant_id=DEFAULT_TENANT_ID,
        cluster_type=models.ClusterInfo.TYPE_KAFKA,
        is_default_cluster=True,
    ).update(is_default_cluster=False)
    models.ClusterInfo.objects.update_or_create(
        cluster_id=990123,
        defaults={
            "bk_tenant_id": DEFAULT_TENANT_ID,
            "cluster_name": "test_v4_kafka_cluster",
            "cluster_type": models.ClusterInfo.TYPE_KAFKA,
            "domain_name": "test-v4-kafka.service",
            "port": 9092,
            "is_default_cluster": True,
            "registered_to_bkbase": True,
        },
    )


@pytest.mark.parametrize(
    ("etl_config", "data_name", "expected_namespace", "expected_event_type", "expected_bkbase_data_name"),
    [
        (
            "bk_standard_v2_time_series",
            "v4_metric_data_source",
            "bkmonitor",
            "metric",
            None,
        ),
        ("bk_standard", "standard_source", "bkmonitor", "metric", None),
        ("bk_exporter", "exporter_source", "bkmonitor", "metric", None),
        ("bk_fta_event", "fta_source", "bklog", "log", None),
        ("bk_standard_v2_event", "v4_log_data_source", "bklog", "log", None),
        (
            "bk_multi_tenancy_basereport",
            "v4_base_data_source",
            "bkmonitor",
            "metric",
            "v4_base_data_source",
        ),
    ],
)
def test_create_v4_data_source_applies_from_gse_then_registers_to_bkbase(
    mocker,
    v4_data_source_records,
    etl_config,
    data_name,
    expected_namespace,
    expected_event_type,
    expected_bkbase_data_name,
):
    """V4 数据源应先由 GSE 分配 Data ID，注册到 BKBase 后再刷新 GSE 路由。"""
    mocker.patch.object(settings, "IS_ASSIGN_DATAID_BY_GSE", True)
    mocker.patch.object(settings, "ENABLE_V2_VM_DATA_LINK", True)

    operations = []
    bk_data_id = 1900999
    apply_from_gse = mocker.patch.object(
        models.DataSource,
        "apply_for_data_id_from_gse",
        side_effect=lambda *args, **kwargs: operations.append("gse") or bk_data_id,
    )
    apply_from_bkdata = mocker.patch.object(models.DataSource, "apply_for_data_id_from_bkdata")
    bkbase_biz = mocker.Mock(label_biz_id=0, data_biz_id=0)
    mocker.patch("metadata.models.data_source.get_tenant_datalink_biz_id", return_value=bkbase_biz)
    mocker.patch("metadata.models.data_link.data_link_configs.get_tenant_datalink_biz_id", return_value=bkbase_biz)

    def apply_link(**kwargs):
        # 注册前首次落库就应属于 BKData。
        assert models.DataSource.objects.get(bk_data_id=bk_data_id).created_from == "bkdata"
        operations.append("bkbase")

    apply_data_link = mocker.patch(
        "metadata.models.data_source.api.bkdata.apply_data_link",
        side_effect=apply_link,
    )
    refresh_gse_config = mocker.patch.object(
        models.DataSource,
        "refresh_gse_config_to_gse",
        side_effect=lambda *args, **kwargs: operations.append("gse_refresh"),
    )

    data_source = models.DataSource.create_data_source(
        data_name=data_name,
        etl_config=etl_config,
        operator="operator",
        type_label="test_v4_type",
        source_label="test_v4_source",
        is_refresh_config=False,
    )

    assert operations == ["gse", "bkbase", "gse_refresh"]
    apply_from_gse.assert_called_once_with(DEFAULT_TENANT_ID, "operator")
    apply_from_bkdata.assert_not_called()
    apply_data_link.assert_called_once()
    refresh_gse_config.assert_called_once_with()
    apply_config = apply_data_link.call_args.kwargs["config"][0]
    registered = DataIdConfig.objects.get(
        bk_tenant_id=DEFAULT_TENANT_ID, namespace=expected_namespace, bk_data_id=bk_data_id
    )
    assert apply_config["metadata"]["name"] == registered.name
    if expected_bkbase_data_name:
        assert registered.name == expected_bkbase_data_name
    else:
        assert registered.name.startswith(f"bkm_did_{bk_data_id}_")
    assert apply_config["metadata"]["namespace"] == expected_namespace
    assert apply_config["spec"]["predefined"]["dataId"] == bk_data_id
    assert apply_config["spec"]["eventType"] == expected_event_type
    assert data_source.bk_data_id == bk_data_id
    assert data_source.created_from == DataIdCreatedFromSystem.BKDATA.value


@pytest.mark.parametrize(("by_gse", "minimum"), [(True, 1), (False, 1), (False, 1500000)])
def test_space_datasource_uses_persisted_data_id(v4_data_source_records, mocker, settings, by_gse, minimum):
    """覆盖 GSE 分配、数据库自增及低于下限时改写 DataID。"""
    settings.IS_ASSIGN_DATAID_BY_GSE = by_gse
    settings.ENABLE_V2_VM_DATA_LINK = False
    mocker.patch("metadata.config.MIN_DATA_ID", minimum)
    assign = mocker.patch.object(models.DataSource, "apply_for_data_id_from_gse", return_value=1800001)
    mocker.patch.object(models.DataSource, "refresh_gse_config_to_gse")

    ds = models.DataSource.create_data_source(
        data_name="space_owner_test",
        etl_config="bk_standard_v2_time_series",
        operator="system",
        type_label="test_v4_type",
        source_label="test_v4_source",
        space_uid="bkcc__42",
        is_refresh_config=False,
    )
    assert ds.created_from == "bkgse"
    if by_gse:
        assign.assert_called_once()
        assert ds.pk == 1800001
    else:
        assign.assert_not_called()
        assert ds.pk >= minimum
    relation = models.SpaceDataSource.objects.get(
        bk_tenant_id=DEFAULT_TENANT_ID,
        space_type_id="bkcc",
        space_id="42",
        from_authorization=False,
    )
    assert relation.bk_data_id == ds.bk_data_id


@pytest.mark.parametrize(
    ("etl_config", "params"),
    [
        ("bk_flat_batch", {}),
        ("bk_exporter", {"created_from": "bkgse"}),
        ("bk_standard_v2_time_series", {"bk_data_id": 1800002}),
    ],
)
def test_create_legacy_data_source(v4_data_source_records, mocker, settings, etl_config, params):
    """保留原日志链路、显式指定的来源和已有 DataID 的归属。"""
    settings.IS_ASSIGN_DATAID_BY_GSE = True
    settings.ENABLE_V2_VM_DATA_LINK = True
    assign = mocker.patch.object(models.DataSource, "apply_for_data_id_from_gse", return_value=1800001)
    register = mocker.patch.object(models.DataSource, "register_to_bkbase")
    mocker.patch.object(models.DataSource, "refresh_gse_config_to_gse")

    ds = models.DataSource.create_data_source(
        data_name="legacy_source",
        etl_config=etl_config,
        operator="operator",
        type_label="test_v4_type",
        source_label="test_v4_source",
        is_refresh_config=False,
        **params,
    )

    assert ds.created_from == "bkgse"
    assert ds.bk_data_id == params.get("bk_data_id", 1800001)
    assert assign.called == ("bk_data_id" not in params)
    register.assert_not_called()


@pytest.mark.parametrize("source", [None, "bkgse", "bkdata"])
def test_create_data_id_preserves_source_choice(source):
    """两层接口均保留调用方的选择，未指定时由模型决定。"""
    from api.metadata.default import CreateDataIdResource
    from metadata.resources.resources import CreateDataIDResource

    params = {
        "data_name": "event_source",
        "etl_config": "bk_fta_event",
        "operator": "operator",
        "source_label": "test_source",
        "type_label": "event",
    }
    if source is not None:
        params["created_from"] = source
    client = CreateDataIdResource.RequestSerializer(data=params)
    client.is_valid(raise_exception=True)
    request = CreateDataIDResource.RequestSerializer(data={**client.validated_data, "bk_tenant_id": DEFAULT_TENANT_ID})
    request.is_valid(raise_exception=True)
    if source is None:
        assert "created_from" not in request.validated_data
    else:
        assert request.validated_data["created_from"] == source
