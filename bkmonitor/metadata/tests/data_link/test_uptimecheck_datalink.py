import pytest

from metadata import models
from metadata.models.constants import DataIdCreatedFromSystem
from metadata.models.data_link.utils import compose_transfer_consumer_group
from metadata.models.space.constants import EtlConfigs

pytestmark = pytest.mark.django_db(databases="__all__")


@pytest.fixture
def legacy_uptimecheck(settings, mocker):
    settings.ENABLE_V2_VM_DATA_LINK = True
    settings.ENABLE_INFLUXDB_STORAGE = True
    settings.ENABLE_MULTI_TENANT_MODE = False
    settings.BKBASE_INNER_KAFKA_CHANNEL_MAP = {}
    kafka = models.ClusterInfo.objects.create(
        cluster_name="fixture-kafka",
        cluster_type=models.ClusterInfo.TYPE_KAFKA,
        domain_name="kafka.invalid",
        port=9092,
        is_default_cluster=False,
    )
    vm = models.ClusterInfo.objects.create(
        cluster_name="fixture-vm",
        cluster_type=models.ClusterInfo.TYPE_VM,
        domain_name="vm.invalid",
        port=80,
        is_default_cluster=False,
    )
    topic = models.KafkaTopicInfo.objects.create(bk_data_id=87654321, topic="fixture-uptimecheck", partition=1)
    datasource = models.DataSource.objects.create(
        bk_data_id=topic.bk_data_id,
        data_name="fixture-uptimecheck",
        mq_cluster_id=kafka.cluster_id,
        mq_config_id=topic.pk,
        etl_config=EtlConfigs.BK_UPTIMECHECK_HTTP.value,
        is_custom_source=False,
    )
    rt = models.ResultTable.objects.create(
        table_id="fixture.uptimecheck",
        table_name_zh="Fixture uptimecheck",
        creator="fixture",
        is_custom_table=False,
        default_storage=models.ClusterInfo.TYPE_INFLUXDB,
        bk_biz_id=4321,
    )
    models.DataSourceResultTable.objects.create(
        bk_data_id=datasource.bk_data_id, table_id=rt.table_id, creator="fixture"
    )
    models.AccessVMRecord.objects.create(
        result_table_id=rt.table_id,
        vm_result_table_id="4321_fixture_vm",
        vm_cluster_id=vm.cluster_id,
        bk_base_data_id=datasource.bk_data_id,
    )
    mocker.patch(
        "metadata.models.Space.objects.get_space_info_by_biz_id",
        return_value={"space_type": "bkcc", "space_id": str(rt.bk_biz_id)},
    )
    mocker.patch("metadata.models.SpaceVMInfo.objects.create_record")
    mocker.patch("metadata.task.tasks.push_and_publish_space_router")
    mocker.patch(
        "metadata.models.vm.utils.get_vm_cluster_id_name",
        return_value={"cluster_name": vm.cluster_name, "cluster_id": vm.cluster_id},
    )
    mocker.patch.object(models.DataSource, "delete_consul_config")
    mocker.patch.object(models.DataLink, "get_existing_component_config", return_value=None)
    mocker.patch(
        "metadata.models.data_link.uptimecheck.api.bkdata.list_data_link",
        return_value=[
            {"metadata": {"name": "fixture-inner"}, "spec": {"role": "inner"}, "status": {"phase": "Ok"}},
        ],
    )
    return datasource, rt


@pytest.mark.parametrize(
    ("etl", "metrics"),
    [
        (EtlConfigs.BK_UPTIMECHECK_HTTP.value, {"available", "task_duration", "content_length", "steps"}),
        (EtlConfigs.BK_UPTIMECHECK_TCP.value, {"available", "task_duration"}),
        (EtlConfigs.BK_UPTIMECHECK_UDP.value, {"available", "task_duration", "times"}),
    ],
)
def test_reapply_legacy_uptimecheck_as_v4(legacy_uptimecheck, mocker, etl, metrics):
    source, rt = legacy_uptimecheck
    rt.get_related_datasource()
    models.DataSource.objects.filter(pk=source.pk).update(
        created_from=DataIdCreatedFromSystem.BKDATA.value, etl_config=etl
    )
    if etl == EtlConfigs.BK_UPTIMECHECK_HTTP.value:
        models.ResultTableField.objects.create(
            table_id=rt.table_id,
            field_name="chartset",
            field_type="string",
            tag="dimension",
            creator="fixture",
            last_modify_user="fixture",
            is_config_by_user=True,
        )
    register = mocker.patch("metadata.models.data_source.api.bkdata.apply_data_link", return_value=0)
    apply = mocker.patch.object(models.DataLink, "apply_data_link_with_retry")

    rt.apply_datalink(delay=False)
    rt.apply_datalink(delay=False)

    assert register.call_count == apply.call_count == 2
    (data_id,) = register.call_args.kwargs["config"]
    assert data_id["spec"]["eventType"] == "log"
    assert data_id["spec"]["predefined"] == {
        "dataId": source.bk_data_id,
        "channel": {"kind": "KafkaChannel", "namespace": "bkmonitor", "name": "fixture-kafka"},
        "topic": "fixture-uptimecheck",
    }
    datalink = models.DataLink.objects.get(bk_data_id=source.bk_data_id)
    assert datalink.data_link_strategy == models.DataLink.UPTIMECHECK_TIME_SERIES
    first, second = (call.args[0] for call in apply.call_args_list)
    assert [(c["kind"], c["metadata"]["name"]) for c in first] == [(c["kind"], c["metadata"]["name"]) for c in second]
    rt_config, channel, vm, shipper, clean = second
    assert rt_config["spec"]["predefiendResultTableId"] == "4321_fixture_vm"
    assert channel["spec"]["channel"]["name"] == "fixture-inner"
    assert vm["spec"]["storage"]["name"] == "fixture-vm"
    assert clean["spec"]["consumerGroup"] == compose_transfer_consumer_group(source)
    assert clean["spec"]["sources"][0]["name"] == data_id["metadata"]["name"]
    assert shipper["spec"]["sources"][0]["name"] == rt_config["metadata"]["name"]
    (transform,) = shipper["spec"]["transforms"]
    assert set(transform["fields"]) == metrics
    assert transform["schemaless"] is False
    assert "bk_target_host_id" in transform["tags"]
    assert "bk_cmdb_level" not in transform["tags"]
    if etl == EtlConfigs.BK_UPTIMECHECK_HTTP.value:
        assert "chartset" in transform["tags"]
        assert "charset" not in transform["tags"]
    assert models.AccessVMRecord.objects.get(result_table_id=rt.table_id).vm_result_table_id == "4321_fixture_vm"
    assert (
        models.BkBaseResultTable.objects.get(monitor_table_id=rt.table_id).bkbase_data_name
        == data_id["metadata"]["name"]
    )


def test_reapply_bkgse_uptimecheck_does_not_select_v4(legacy_uptimecheck, mocker):
    _, rt = legacy_uptimecheck
    access = mocker.patch("metadata.task.tasks.access_bkdata_vm")
    refresh = mocker.patch.object(models.DataSource, "refresh_consul_config")

    rt.apply_datalink(delay=False)

    access.assert_not_called()
    refresh.assert_called_once()


def test_failed_uptimecheck_apply_preserves_transfer(legacy_uptimecheck, mocker):
    source, rt = legacy_uptimecheck
    source.created_from = DataIdCreatedFromSystem.BKDATA.value
    source.save(update_fields=["created_from"])
    mocker.patch("metadata.models.data_source.api.bkdata.apply_data_link", return_value=0)
    apply = mocker.patch.object(models.DataLink, "apply_data_link_with_retry", side_effect=RuntimeError("apply failed"))

    rt.apply_datalink(delay=False)

    apply.assert_called_once()
    models.DataSource.delete_consul_config.assert_not_called()
