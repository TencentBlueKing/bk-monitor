import pytest

from constants.common import DEFAULT_TENANT_ID
from metadata import models
from metadata.models.constants import DataIdCreatedFromSystem
from metadata.models.space.constants import EtlConfigs
from metadata.task.tasks import create_single_tenant_heartbeat_datalink

pytestmark = pytest.mark.django_db(databases="__all__")

TABLE_ID = "beat_monitor.heartbeat_total"


def create_cluster(name, cluster_type, is_default):
    return models.ClusterInfo.objects.create(
        bk_tenant_id=DEFAULT_TENANT_ID,
        cluster_name=name,
        cluster_type=cluster_type,
        domain_name=f"{name}.test",
        port=80,
        is_default_cluster=is_default,
    )


@pytest.fixture
def heartbeat_records(settings, mocker):
    settings.ENABLE_MULTI_TENANT_MODE = False
    settings.DEFAULT_BKDATA_BIZ_ID = 2
    settings.BK_DATA_PROJECT_MAINTAINER = "admin"
    kafka_cluster = create_cluster("default_kafka", models.ClusterInfo.TYPE_KAFKA, True)
    vm_cluster = create_cluster("default_vm", models.ClusterInfo.TYPE_VM, True)
    topic = models.KafkaTopicInfo.objects.create(
        bk_data_id=settings.BEAT_HEARTBEAT_DATAID, topic="heartbeat_topic", partition=1
    )
    datasource = models.DataSource.objects.create(
        bk_data_id=settings.BEAT_HEARTBEAT_DATAID,
        bk_tenant_id=DEFAULT_TENANT_ID,
        data_name="beat_heartbeat",
        etl_config=EtlConfigs.BK_STANDARD.value,
        is_platform_data_id=True,
        is_custom_source=False,
        mq_cluster_id=kafka_cluster.cluster_id,
        mq_config_id=topic.pk,
        created_from=DataIdCreatedFromSystem.BKGSE.value,
    )
    models.ResultTable.objects.create(
        bk_tenant_id=DEFAULT_TENANT_ID,
        table_id=TABLE_ID,
        table_name_zh="采集器心跳",
        default_storage=models.ClusterInfo.TYPE_INFLUXDB,
        is_custom_table=False,
        schema_type="fixed",
        bk_biz_id=0,
        creator="system",
    )
    models.DataSourceResultTable.objects.create(
        bk_tenant_id=DEFAULT_TENANT_ID, bk_data_id=datasource.bk_data_id, table_id=TABLE_ID
    )
    apply_api = mocker.patch("metadata.task.tasks.api.bkdata.apply_data_link", return_value={})
    mocker.patch.object(models.DataLink, "get_existing_component_config", return_value=None)
    delete_consul = mocker.patch.object(models.DataSource, "delete_consul_config")
    push_router = mocker.patch("metadata.task.tasks.SpaceTableIDRedis.push_table_id_detail")
    return datasource, vm_cluster, apply_api, delete_consul, push_router


def test_heartbeat_is_written_to_default_vm(heartbeat_records):
    datasource, vm_cluster, apply_api, delete_consul, push_router = heartbeat_records

    create_single_tenant_heartbeat_datalink()

    (data_id,), configs = (call.kwargs["config"] for call in apply_api.call_args_list)
    assert data_id["metadata"]["namespace"] == "bkmonitor"
    assert data_id["spec"]["eventType"] == "metric"
    assert data_id["spec"]["predefined"] == {
        "dataId": datasource.bk_data_id,
        "channel": {"kind": "KafkaChannel", "namespace": "bkmonitor", "name": "default_kafka"},
        "topic": "heartbeat_topic",
    }
    components = {config["kind"]: config for config in configs}
    assert set(components) == {"ResultTable", "VmStorageBinding", "Databus"}
    assert components["VmStorageBinding"]["spec"]["storage"]["name"] == "default_vm"
    databus = components["Databus"]["spec"]
    assert databus["sources"][0]["name"] == data_id["metadata"]["name"]
    assert databus["sinks"][0]["name"] == components["VmStorageBinding"]["metadata"]["name"]
    assert databus["transforms"][0]["format"] == "bkmonitor_standard"

    record = models.AccessVMRecord.objects.get(result_table_id=TABLE_ID)
    assert record.vm_cluster_id == vm_cluster.cluster_id
    assert record.vm_result_table_id == f"2_{components['ResultTable']['metadata']['name']}"
    datasource.refresh_from_db()
    assert datasource.created_from == DataIdCreatedFromSystem.BKDATA.value
    delete_consul.assert_called_once_with()
    push_router.assert_called_once_with(bk_tenant_id=DEFAULT_TENANT_ID, table_id_list=[TABLE_ID], is_publish=True)


@pytest.mark.parametrize("created_from", [DataIdCreatedFromSystem.BKGSE.value, DataIdCreatedFromSystem.BKDATA.value])
def test_connected_heartbeat_is_left_unchanged(heartbeat_records, created_from):
    """重复执行时，已接入 VM 的环境不应变更链路和存储集群。"""
    datasource, _, apply_api, delete_consul, push_router = heartbeat_records
    models.DataSource.objects.filter(pk=datasource.pk).update(created_from=created_from)
    other_vm = create_cluster("other_vm", models.ClusterInfo.TYPE_VM, False)
    models.AccessVMRecord.objects.create(
        bk_tenant_id=DEFAULT_TENANT_ID,
        result_table_id=TABLE_ID,
        vm_cluster_id=other_vm.cluster_id,
        vm_result_table_id="2_existing_heartbeat",
        bk_base_data_id=datasource.bk_data_id,
    )

    create_single_tenant_heartbeat_datalink()

    apply_api.assert_not_called()
    delete_consul.assert_not_called()
    push_router.assert_not_called()
    record = models.AccessVMRecord.objects.get(result_table_id=TABLE_ID)
    assert (record.vm_cluster_id, record.vm_result_table_id) == (other_vm.cluster_id, "2_existing_heartbeat")
    datasource.refresh_from_db()
    assert datasource.created_from == created_from


def test_failed_apply_keeps_transfer_and_retry_reuses_components(heartbeat_records, mocker):
    datasource, _, _, delete_consul, push_router = heartbeat_records
    failed_step = mocker.patch.object(
        models.DataLink, "apply_data_link_with_retry", side_effect=RuntimeError("apply failed")
    )

    with pytest.raises(RuntimeError, match="apply failed"):
        create_single_tenant_heartbeat_datalink()

    # 来源保持 bkgse，周期任务不会提前清理旧 transfer 的 consul 配置
    datasource.refresh_from_db()
    assert datasource.created_from == DataIdCreatedFromSystem.BKGSE.value
    delete_consul.assert_not_called()
    push_router.assert_not_called()
    assert not models.AccessVMRecord.objects.filter(result_table_id=TABLE_ID).exists()
    mocker.stop(failed_step)

    create_single_tenant_heartbeat_datalink()

    delete_consul.assert_called_once_with()
    push_router.assert_called_once()
    for model in (
        models.DataLink,
        models.DataIdConfig,
        models.ResultTableConfig,
        models.VMStorageBindingConfig,
        models.DataBusConfig,
        models.AccessVMRecord,
    ):
        assert model.objects.count() == 1


def test_failed_consul_cleanup_does_not_block_router(heartbeat_records):
    datasource, _, _, delete_consul, push_router = heartbeat_records
    delete_consul.side_effect = RuntimeError("consul unavailable")

    create_single_tenant_heartbeat_datalink()

    delete_consul.assert_called_once_with()
    push_router.assert_called_once_with(bk_tenant_id=DEFAULT_TENANT_ID, table_id_list=[TABLE_ID], is_publish=True)
    assert models.AccessVMRecord.objects.filter(result_table_id=TABLE_ID).exists()
    # 来源已切换，残留的 consul 配置由周期任务清理
    datasource.refresh_from_db()
    assert datasource.created_from == DataIdCreatedFromSystem.BKDATA.value


def test_heartbeat_creation_skips_multi_tenant_mode(settings, mocker):
    settings.ENABLE_MULTI_TENANT_MODE = True
    get_source = mocker.patch.object(models.DataSource.objects, "get")

    create_single_tenant_heartbeat_datalink()

    get_source.assert_not_called()
