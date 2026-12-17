"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import copy
import json

import pytest
from rest_framework.exceptions import ValidationError

from core.drf_resource.exceptions import CustomException
from core.errors.api import BKAPIError
from metadata import models
from metadata.models.data_link.data_link_configs import ClusterConfig
from metadata.resources.log_clustering import (
    GetLogClusteringStatusResource,
    OperateLogClusteringResource,
    SetLogClusteringConfigResource,
)
from metadata.tests.data_link.test_log_clustering_sink import (
    BINDING,
    ES_BINDING_REF,
    KAFKA_RESOURCE,
    LOG_DATA_LINK_NAME,
    LOG_TABLE_ID,
    PATTERN_RESOURCE,
    PATTERN_STORE,
    PATTERN_INDEX,
    RUNTIME_CLUSTER,
    RECOVERY_RESOURCE,
    create_log_datalink,
)

pytestmark = pytest.mark.django_db(databases="__all__")

PATTERN_CLUSTER_ID = 710103
PATTERN_TARGET = {"table_id": f"2_bklog.{BINDING['index_id']}_pattern", "cluster_id": PATTERN_CLUSTER_ID}
CLUSTERED_TARGET = {"table_id": f"2_bklog.{BINDING['index_id']}_clustered", "cluster_id": PATTERN_CLUSTER_ID}


@pytest.fixture(autouse=True)
def single_tenant(settings):
    settings.ENABLE_MULTI_TENANT_MODE = False


@pytest.fixture
def clustering_datalink(mocker):
    mocker.patch("bkmonitor.utils.tenant.get_tenant_default_biz_id", return_value=2)
    datalink, data_source = create_log_datalink()
    models.ResultTableConfig.objects.create(
        table_id=LOG_TABLE_ID,
        bk_tenant_id="system",
        namespace=datalink.namespace,
        data_link_name=datalink.data_link_name,
        name=datalink.data_link_name,
        data_type="log",
        bk_biz_id=2,
    )
    models.ClusterInfo.objects.create(
        cluster_name=PATTERN_RESOURCE["name"],
        cluster_type=models.ClusterInfo.TYPE_ES,
        domain_name="es.pattern",
        port=9200,
        description="",
        cluster_id=PATTERN_CLUSTER_ID,
        is_default_cluster=False,
        version="7.10",
        bk_tenant_id="system",
    )
    models.BkBaseResultTable.objects.create(
        bk_tenant_id="system",
        data_link_name=LOG_DATA_LINK_NAME,
        monitor_table_id=LOG_TABLE_ID,
        storage_type=models.ClusterInfo.TYPE_ES,
    )
    models.DataSourceResultTable.objects.create(
        bk_tenant_id="system", bk_data_id=data_source.bk_data_id, table_id=LOG_TABLE_ID
    )
    models.ClusterInfo.objects.create(
        bk_tenant_id="system",
        cluster_id=7310,
        cluster_name=KAFKA_RESOURCE["name"],
        cluster_type="kafka",
        domain_name="kafka.example",
        port=9092,
        registered_to_bkbase=True,
        is_default_cluster=False,
    )
    ClusterConfig.objects.create(bk_tenant_id="system", origin_config={"kind": "KafkaChannel"}, **KAFKA_RESOURCE)
    return datalink


@pytest.fixture
def bkbase(mocker):
    """remote_databus 为远端 Databus 当前配置；None 表示远端不存在"""
    state = {"remote_databus": None, "remote_sink": None}
    mocker.patch(
        "metadata.models.DataLink.get_existing_component_config",
        side_effect=lambda kind, name, namespace: copy.deepcopy(
            state["remote_databus"]
            if kind == "Databus"
            else state["remote_sink"]
            if kind == "LogClusteringSink"
            else state.get((kind, name))
        ),
    )

    def prepare(sink):
        sink.pattern_store = {**sink.pattern_store, **copy.deepcopy(PATTERN_STORE)}
        sink.save(update_fields=["pattern_store"])
        return []

    mocker.patch("metadata.models.data_link.log_clustering.prepare_clustering_stores", side_effect=prepare)
    state["get_databus_cluster"] = mocker.patch(
        "metadata.resources.log_clustering.api.bkdata.get_data_link",
        return_value={"spec": {"clusterType": "logclustering"}},
    )
    state["apply_log_datalink"] = mocker.patch(
        "metadata.task.datalink.apply_log_datalink", side_effect=lambda **kwargs: prepare(get_sink())
    )
    state["apply_data_link"] = mocker.patch("metadata.models.DataLink.apply_data_link_with_retry")
    return state


def build_params(**overrides) -> dict:
    params = {
        "bk_tenant_id": "system",
        "table_id": LOG_TABLE_ID,
        "binding": copy.deepcopy(BINDING),
        "kafka_cluster_id": 7310,
        "runtime_cluster": dict(RUNTIME_CLUSTER),
        "recovery_resource": dict(RECOVERY_RESOURCE),
        "pattern_store": dict(PATTERN_TARGET),
    }
    params.update(overrides)
    return params


def set_config(**overrides) -> dict:
    return SetLogClusteringConfigResource().request(build_params(**overrides))


def get_sink() -> models.LogClusteringSinkConfig:
    return models.LogClusteringSinkConfig.objects.get(data_link_name=LOG_DATA_LINK_NAME)


def create_es_binding(name: str = ES_BINDING_REF["name"]) -> models.ESStorageBindingConfig:
    return models.ESStorageBindingConfig.objects.create(
        name=name,
        namespace="bklog",
        bk_tenant_id="system",
        bk_biz_id=2,
        data_link_name=LOG_DATA_LINK_NAME,
        es_cluster_name="es_clustering_demo",
        table_id=LOG_TABLE_ID,
    )


def attach_remotely(state: dict) -> None:
    """模拟首次完整下发后的状态：已生成 ES 存储绑定，远端 Databus 已引用聚类 Sink"""
    create_es_binding()
    models.ResultTableConfig.objects.create(
        name="raw", namespace="bklog", bk_tenant_id="system", table_id=LOG_TABLE_ID, bk_biz_id=2
    )
    state[("ElasticSearchBinding", ES_BINDING_REF["name"])] = {
        "metadata": {},
        "status": {"phase": "Ok"},
        "spec": {
            "data": {"kind": "ResultTable", "namespace": "bklog", "name": "raw"},
            "storage": {"kind": "ElasticSearch", "namespace": "bklog", "name": "es_clustering_demo"},
            "write_alias": {"TimeBased": {"format": "write_%Y%m%d_actual_raw"}},
        },
    }
    state[("ElasticSearchBinding", PATTERN_STORE["es_binding"]["name"])] = {
        "metadata": {"annotations": {"physical_table_name": PATTERN_INDEX}},
        "status": {"phase": "Ok"},
        "spec": {"data": PATTERN_STORE["result_table"], "storage": PATTERN_RESOURCE},
    }
    models.ResultTableConfig.objects.create(
        bk_tenant_id="system",
        namespace="bklog",
        name=PATTERN_STORE["result_table"]["name"],
        table_id="bklog.pattern",
        data_type="log",
        bk_biz_id=2,
    )
    models.ESStorage.objects.create(
        bk_tenant_id="system",
        table_id="bklog.pattern",
        storage_cluster_id=PATTERN_CLUSTER_ID,
        index_set=PATTERN_INDEX,
        source_type="log",
        need_create_index=True,
    )
    state[("ResultTable", PATTERN_STORE["result_table"]["name"])] = {
        "metadata": {"tenant": "system"},
        "status": {"phase": "Ok"},
        "spec": {"dataType": "log", "bizId": 2},
    }
    state["remote_sink"] = get_sink().compose_config(raw_sink=ES_BINDING_REF)
    state["remote_sink"]["status"] = {
        "phase": "Ok",
        "message": json.dumps({"configuration_applied": True, "clustering_closed": False}),
    }
    state["remote_databus"] = {
        "kind": "Databus",
        "metadata": {},
        "spec": {"sinks": [get_sink().reference], "preferCluster": copy.deepcopy(RUNTIME_CLUSTER)},
    }


def test_old_resource_without_cluster_id_is_rejected():
    params = build_params(kafka_resource={"kind": "Kafka", "name": "legacy", "namespace": "bklog"})
    del params["kafka_cluster_id"]
    serializer = SetLogClusteringConfigResource.RequestSerializer(data=params)
    assert not serializer.is_valid()
    assert "kafka_cluster_id" in serializer.errors


def test_source_kafka_resolves_only_in_source_namespace(clustering_datalink, bkbase):
    cluster = models.ClusterInfo.objects.create(
        bk_tenant_id="system",
        cluster_name="source_kafka",
        cluster_type="kafka",
        domain_name="kafka.example",
        port=9092,
        is_default_cluster=False,
        registered_to_bkbase=True,
    )
    channel = {"kind": "KafkaChannel", "name": cluster.cluster_name}
    ClusterConfig.objects.create(
        bk_tenant_id="system", namespace="bkmonitor", origin_config={"kind": "KafkaChannel"}, **channel
    )
    params = build_params(kafka_cluster_id=cluster.cluster_id)
    with pytest.raises(ValidationError, match="not registered"):
        SetLogClusteringConfigResource().request(params)
    registration = ClusterConfig.objects.create(bk_tenant_id="system", namespace="bklog", **channel)
    with pytest.raises(ValidationError, match="not registered"):
        SetLogClusteringConfigResource().request(params)
    registration.origin_config = {"kind": "KafkaChannel"}
    registration.save()
    SetLogClusteringConfigResource().request(params)
    sink = get_sink()
    assert sink.compose_config(raw_sink=ES_BINDING_REF)["spec"]["clustering"]["kafka_resource"] == {
        **channel,
        "namespace": "bklog",
    }


def test_first_set_creates_sink_and_applies_whole_datalink(clustering_datalink, bkbase):
    result = set_config()

    sink = get_sink()
    assert sink.name.startswith("bkm_lcs_91101_")
    assert sink.attached is True
    assert sink.binding["log_filter"] == BINDING["log_filter"]
    assert sink.kafka_resource == KAFKA_RESOURCE
    bkbase["apply_log_datalink"].assert_called_once_with(
        bk_tenant_id="system", table_id=LOG_TABLE_ID, attach_clustering_cluster=RUNTIME_CLUSTER
    )
    bkbase["apply_data_link"].assert_not_called()
    assert result["applied_scope"] == "datalink"
    assert result["sink"] == {"tenant": "system", "namespace": "bklog", "name": sink.name}
    assert result["databus"] == {"tenant": "system", "namespace": "bklog", "name": LOG_DATA_LINK_NAME}


def test_first_set_without_runtime_cluster_leaves_placement_to_bkbase(clustering_datalink, bkbase):
    params = build_params()
    params.pop("runtime_cluster")

    result = SetLogClusteringConfigResource().request(params)

    sink = get_sink()
    assert not sink.runtime_cluster
    assert "runtime_cluster" not in sink.compose_config(raw_sink=ES_BINDING_REF)["spec"]["clustering"]
    assert result["applied_scope"] == "datalink"


@pytest.mark.parametrize("explicit_cluster", [True, False])
def test_set_without_runtime_cluster_preserves_existing_placement(clustering_datalink, bkbase, explicit_cluster):
    params = build_params()
    params.pop("runtime_cluster")
    SetLogClusteringConfigResource().request(build_params() if explicit_cluster else params)
    attach_remotely(bkbase)
    if explicit_cluster:
        # Old resources are kept until the BKBase migration tool has checked them.
        bkbase["remote_sink"]["spec"]["clustering"]["runtime_cluster"] = RUNTIME_CLUSTER
    else:
        bkbase["remote_databus"]["spec"].pop("preferCluster")
    bkbase["apply_log_datalink"].reset_mock()

    result = SetLogClusteringConfigResource().request(params)

    assert not get_sink().runtime_cluster
    assert result["applied_scope"] == "sink_only"
    bkbase["apply_log_datalink"].assert_not_called()
    bkbase["get_databus_cluster"].assert_not_called()
    (configs,), _ = bkbase["apply_data_link"].call_args
    assert configs[-1]["spec"]["clustering"].get("runtime_cluster") == (RUNTIME_CLUSTER if explicit_cluster else None)


def test_result_mode_is_kept_unless_requested(clustering_datalink, bkbase):
    set_config(result_mode="append", result_store=CLUSTERED_TARGET)
    assert get_sink().result == {"mode": "append", **CLUSTERED_TARGET, "cluster_id": 710101}
    # 日志平台只在首次开启时传入写入模式，重试和更新不传时沿用。
    set_config()
    assert get_sink().result == {"mode": "append", **CLUSTERED_TARGET, "cluster_id": 710101}


def test_store_tables_follow_source_even_on_legacy_retry(clustering_datalink, bkbase):
    set_config()
    sink = get_sink()
    assert sink.pattern_store == {**PATTERN_TARGET, **PATTERN_STORE, "cluster_id": 710101}
    assert sink.result == {"mode": "update_original"}
    models.ESStorage.objects.filter(table_id=LOG_TABLE_ID).update(storage_cluster_id=PATTERN_CLUSTER_ID)
    set_config(pattern_store={**PATTERN_TARGET, "cluster_id": 710101})
    assert get_sink().pattern_store == {**PATTERN_TARGET, **PATTERN_STORE}


@pytest.mark.parametrize(
    "overrides, field",
    [({"pattern_store": None}, "pattern_store"), ({"result_mode": "append"}, "result_store")],
    ids=["pattern", "append-result"],
)
def test_store_tables_are_required(clustering_datalink, bkbase, overrides, field):
    params = build_params(**overrides)
    params = {key: value for key, value in params.items() if value is not None}
    serializer = SetLogClusteringConfigResource.RequestSerializer(data=params)
    assert not serializer.is_valid()
    assert field in serializer.errors
    assert not models.LogClusteringSinkConfig.objects.exists()


def test_binding_is_forwarded_as_is(clustering_datalink, bkbase):
    binding = {**copy.deepcopy(BINDING), "future_field": {"keep": True}}
    set_config(binding=binding)
    assert get_sink().binding == binding


def test_binding_requires_index_id(clustering_datalink, bkbase):
    binding = copy.deepcopy(BINDING)
    binding.pop("index_id")
    with pytest.raises(CustomException):
        set_config(binding=binding)
    assert not models.LogClusteringSinkConfig.objects.exists()


def test_set_without_recovery_fields(clustering_datalink, bkbase):
    params = build_params()
    del params["recovery_resource"]
    params["binding"].pop("state_index", None)
    SetLogClusteringConfigResource().request(params)
    clustering = get_sink().compose_config(ES_BINDING_REF)["spec"]["clustering"]
    assert "recovery_resource" not in clustering
    assert "state_index" not in clustering["binding"]


def test_set_on_attached_sink_only_applies_sink(clustering_datalink, bkbase):
    set_config()
    attach_remotely(bkbase)
    binding = copy.deepcopy(BINDING)
    binding["log_filter"] = [{"key": "level", "method": "eq", "value": ["INFO"], "condition": ""}]

    binding["input_mapping"]["log"] = "message"
    result = set_config(binding=binding)

    assert result["applied_scope"] == "sink_only"
    assert bkbase["apply_log_datalink"].call_count == 1
    (configs,), _ = bkbase["apply_data_link"].call_args
    assert [config["kind"] for config in configs] == ["ResultTable", "LogClusteringSink"]
    assert configs[-1]["spec"]["clustering"]["binding"]["log_filter"] == binding["log_filter"]
    assert configs[-1]["spec"]["clustering"]["binding"]["input_mapping"] == binding["input_mapping"]
    assert configs[-1]["spec"]["raw_sink"] == ES_BINDING_REF


@pytest.mark.parametrize(
    "binding_names", [[], [ES_BINDING_REF["name"], "previous_es_binding"]], ids=["none", "multiple"]
)
def test_set_without_single_es_binding_applies_whole_datalink(binding_names, clustering_datalink, bkbase):
    set_config()
    bkbase["remote_databus"] = {
        "kind": "Databus",
        "metadata": {},
        "spec": {"sinks": [get_sink().reference], "preferCluster": copy.deepcopy(RUNTIME_CLUSTER)},
    }
    for name in binding_names:
        create_es_binding(name)

    result = set_config()

    assert result["applied_scope"] == "datalink"
    assert bkbase["apply_log_datalink"].call_count == 2
    bkbase["apply_data_link"].assert_not_called()


def test_filter_values_keep_surrounding_whitespace(clustering_datalink, bkbase):
    binding = copy.deepcopy(BINDING)
    binding["log_filter"] = [
        {"key": "level", "method": "eq", "value": [" ERROR ", " ", "\t"], "condition": ""},
    ]

    set_config(binding=binding)

    assert get_sink().binding["log_filter"][0]["value"] == [" ERROR ", " ", "\t"]


@pytest.mark.parametrize(
    "method",
    ["eq", "neq", "include", "exclude", "starts_with", "not_starts_with", "ends_with", "not_ends_with"],
)
def test_all_filter_methods_are_saved_and_forwarded(method, clustering_datalink, bkbase):
    set_config()
    attach_remotely(bkbase)
    binding = copy.deepcopy(BINDING)
    rule = {"key": "log", "method": method, "value": [" ERROR_%* ", "", "\t"], "condition": ""}
    binding["log_filter"] = [rule]

    set_config(binding=binding)

    assert get_sink().binding["log_filter"] == [rule]
    (configs,), _ = bkbase["apply_data_link"].call_args
    assert configs[-1]["spec"]["clustering"]["binding"]["log_filter"] == [rule]


def test_retry_after_failed_apply_reapplies_whole_datalink(clustering_datalink, bkbase):
    bkbase["apply_log_datalink"].side_effect = RuntimeError("bkbase apply failed")
    with pytest.raises(RuntimeError):
        set_config()

    bkbase["apply_log_datalink"].side_effect = None
    result = set_config()

    assert result["applied_scope"] == "datalink"
    assert result["sink"]["name"] == get_sink().name
    assert bkbase["apply_log_datalink"].call_count == 2


def test_retry_moves_databus_if_source_save_attached_sink_in_ordinary_cluster(clustering_datalink, bkbase):
    apply = bkbase["apply_log_datalink"]
    prepare = apply.side_effect
    apply.side_effect = RuntimeError("bkbase apply failed")
    with pytest.raises(RuntimeError, match="bkbase apply failed"):
        set_config()

    apply.side_effect = prepare
    attach_remotely(bkbase)
    remote = bkbase["remote_databus"]
    remote["spec"].pop("preferCluster")
    remote["metadata"]["annotations"] = {"Cluster": "DatabusCluster/bklog/ordinary-pool"}
    bkbase["get_databus_cluster"].return_value = {"spec": {"clusterType": "clean"}}
    apply.reset_mock()

    assert set_config()["applied_scope"] == "datalink"
    bkbase["get_databus_cluster"].assert_called_once_with(
        bk_tenant_id="system", kind="databusclusters", namespace="bklog", name="ordinary-pool"
    )
    apply.assert_called_once_with(
        bk_tenant_id="system", table_id=LOG_TABLE_ID, attach_clustering_cluster=RUNTIME_CLUSTER
    )
    bkbase["apply_data_link"].assert_not_called()


def test_historical_doris_storage_without_doris_option_is_accepted(clustering_datalink, bkbase):
    models.DorisStorage.objects.create(table_id=LOG_TABLE_ID, storage_cluster_id=710101, bk_tenant_id="system")

    assert set_config()["applied_scope"] == "datalink"


def test_es_storage_without_es_option_is_rejected(clustering_datalink, bkbase):
    models.DorisStorage.objects.create(table_id=LOG_TABLE_ID, storage_cluster_id=710101, bk_tenant_id="system")
    option = models.ResultTableOption.objects.get(
        table_id=LOG_TABLE_ID, name=models.ResultTableOption.OPTION_V4_LOG_DATA_LINK
    )
    option.value = json.dumps(
        {"clean_rules": json.loads(option.value)["clean_rules"], "doris_storage_config": {"storage_keys": ["log"]}}
    )
    option.save()

    with pytest.raises(ValidationError, match="elasticsearch storage"):
        set_config()


def test_invalid_v4_option_does_not_expose_rejected_value(clustering_datalink, bkbase):
    option = models.ResultTableOption.objects.get(
        table_id=LOG_TABLE_ID, bk_tenant_id="system", name=models.ResultTableOption.OPTION_V4_LOG_DATA_LINK
    )
    data = json.loads(option.value)
    data["es_storage_config"]["timezone"] = "private-invalid-value"
    option.value = json.dumps(data)
    option.save(update_fields=["value"])

    with pytest.raises(ValidationError, match="log v4 datalink option is invalid") as error:
        set_config()

    assert "private-invalid-value" not in str(error.value)
    assert error.value.__suppress_context__
    assert not models.LogClusteringSinkConfig.objects.exists()


def test_missing_datasource_is_rejected_before_creating_sink(clustering_datalink, bkbase):
    models.DataSourceResultTable.objects.filter(table_id=LOG_TABLE_ID).delete()

    with pytest.raises(ValidationError, match="related datasource not found"):
        set_config()
    assert not models.LogClusteringSinkConfig.objects.exists()


def operate(action: str) -> dict:
    return OperateLogClusteringResource().request(
        {"bk_tenant_id": "system", "table_id": LOG_TABLE_ID, "action": action}
    )


def get_status() -> dict:
    return GetLogClusteringStatusResource().request({"bk_tenant_id": "system", "table_id": LOG_TABLE_ID})


@pytest.mark.parametrize("action,enabled", [("disable", False), ("enable", True)])
@pytest.mark.parametrize("multi_tenant", [False, True])
def test_enable_switch_applies_only_remote_sink(action, enabled, multi_tenant, clustering_datalink, bkbase, settings):
    set_config()
    attach_remotely(bkbase)
    settings.ENABLE_MULTI_TENANT_MODE = multi_tenant
    remote = bkbase["remote_sink"]
    if multi_tenant:
        remote["metadata"]["tenant"] = "system"
    remote["metadata"]["annotations"] = {"keep": "annotation"}
    remote["spec"]["clustering"]["enabled"] = not enabled
    remote["spec"]["clustering"]["retryFailures"] = ["event-1"]
    before = copy.deepcopy(remote)
    binding = copy.deepcopy(get_sink().binding)

    result = operate(action)

    expected = {key: copy.deepcopy(before[key]) for key in ("kind", "metadata", "spec")}
    expected["spec"]["clustering"]["enabled"] = enabled
    bkbase["apply_data_link"].assert_called_once_with([expected])
    assert bkbase["remote_sink"] == before
    assert result == {"action": action, "attached": True}
    assert get_sink().binding == binding
    assert get_sink().attached is True
    assert bkbase["apply_log_datalink"].call_count == 1


def test_enable_switch_requires_existing_remote_resource(clustering_datalink, bkbase):
    set_config()
    with pytest.raises(ValidationError, match="does not exist in BKBase"):
        operate("disable")
    bkbase["apply_data_link"].assert_not_called()
    assert get_sink().attached is True


@pytest.mark.parametrize("action", ["drain", "finish", "resume"])
def test_removed_actions_are_rejected(action, clustering_datalink, bkbase):
    with pytest.raises(CustomException):
        operate(action)
    bkbase["apply_data_link"].assert_not_called()
    bkbase["apply_log_datalink"].assert_not_called()


def test_detach_and_attach_only_switch_databus_reference(clustering_datalink, bkbase):
    set_config()
    attach_remotely(bkbase)
    bkbase["remote_sink"]["spec"]["clustering"]["enabled"] = False

    detached = operate("detach")
    attached = operate("attach")

    assert detached == {"action": "detach", "attached": False}
    assert attached == {"action": "attach", "attached": True}
    assert bkbase["apply_log_datalink"].call_count == 3
    bkbase["apply_data_link"].assert_not_called()
    assert bkbase["remote_sink"]["spec"]["clustering"]["enabled"] is False
    assert get_sink().attached is True


def test_retry_resends_enable_switch_without_changing_binding(clustering_datalink, bkbase):
    set_config()
    attach_remotely(bkbase)
    bkbase["apply_data_link"].side_effect = RuntimeError("bkbase apply failed")
    with pytest.raises(RuntimeError):
        operate("disable")

    first_request = copy.deepcopy(bkbase["apply_data_link"].call_args.args)
    bkbase["apply_data_link"].side_effect = None
    result = operate("disable")

    assert result == {"action": "disable", "attached": True}
    assert bkbase["apply_data_link"].call_args.args == first_request
    assert bkbase["apply_data_link"].call_count == 2


def test_operate_without_config_is_rejected(clustering_datalink, bkbase):
    with pytest.raises(ValidationError, match="no log clustering config"):
        operate("disable")
    bkbase["apply_data_link"].assert_not_called()


def test_status_without_config_reports_not_configured(clustering_datalink, bkbase):
    assert get_status() == {"configured": False}


def test_filter_update_preserves_remote_disabled_state(clustering_datalink, bkbase):
    set_config()
    attach_remotely(bkbase)
    bkbase["remote_sink"]["spec"]["clustering"]["enabled"] = False
    binding = copy.deepcopy(BINDING)
    binding["log_filter"] = [{"key": "level", "method": "eq", "value": ["INFO"], "condition": ""}]

    set_config(binding=binding)

    (configs,), _ = bkbase["apply_data_link"].call_args
    assert configs[-1]["spec"]["clustering"]["enabled"] is False
    assert configs[-1]["spec"]["clustering"]["binding"]["log_filter"] == binding["log_filter"]
    assert bkbase["apply_log_datalink"].call_count == 1


def test_status_summarizes_link_state(clustering_datalink, bkbase):
    set_config()
    attach_remotely(bkbase)
    bkbase["remote_databus"]["status"] = {"phase": "Ok"}
    bkbase["remote_sink"]["spec"]["clustering"]["enabled"] = True

    result = get_status()

    sink = get_sink()
    assert result == {
        "configured": True,
        "attached": True,
        "sink": {"tenant": "system", "namespace": "bklog", "name": sink.name},
        "databus": {"tenant": "system", "namespace": "bklog", "name": LOG_DATA_LINK_NAME},
        "enabled": True,
        "sink_phase": "Ok",
        "ready": True,
        "detached": False,
        "clustering_status": {"configuration_applied": True, "clustering_closed": False},
        "errors": [],
    }

    bkbase["remote_databus"]["spec"]["sinks"] = [ES_BINDING_REF]
    result = get_status()
    assert (result["ready"], result["detached"]) == (False, True)


@pytest.mark.parametrize("sink_status", [None, {"phase": "Pending"}, {"phase": "Ok", "message": "running"}])
def test_status_waits_until_sink_ok(clustering_datalink, bkbase, sink_status):
    set_config()
    attach_remotely(bkbase)
    bkbase["remote_databus"]["status"] = {"phase": "Ok"}
    bkbase["remote_sink"]["status"] = sink_status

    result = get_status()

    assert result["ready"] is (sink_status is not None and sink_status["phase"] == "Ok")
    # 普通文本 message 不是停用收尾回执。
    assert result["clustering_status"] is None
    assert result["errors"] == []


def test_status_keeps_databus_when_sink_query_fails(clustering_datalink, bkbase, mocker, caplog):
    caplog.set_level("WARNING", logger="metadata")
    set_config()
    attach_remotely(bkbase)
    databus = {**bkbase["remote_databus"], "spec": {"sinks": [ES_BINDING_REF]}, "status": {"phase": "Ok"}}

    def fetch(kind, name, namespace):
        if kind == "LogClusteringSink":
            raise BKAPIError("bkdata", result={"message": "private-upstream-error"})
        return databus

    mocker.patch("metadata.models.DataLink.get_existing_component_config", side_effect=fetch)
    result = get_status()

    assert (result["ready"], result["detached"]) == (False, True)
    assert result["errors"] == [{"source": "sink_resource", "message": "failed to fetch BKBase resource"}]
    assert "private-upstream-error" not in caplog.text
    assert "sink_resource" in caplog.text
    assert "BKAPIError" in caplog.text


@pytest.mark.parametrize("field", ["runtime_cluster", "recovery_resource"])
def test_resource_refs_reject_other_tenant(clustering_datalink, bkbase, field):
    params = build_params()
    ref = params["pattern_store"][field] if field in PATTERN_STORE else params[field]
    ref["tenant"] = "other"
    serializer = SetLogClusteringConfigResource.RequestSerializer(data=params)
    assert not serializer.is_valid()
    assert "cross-tenant" in str(serializer.errors)
    assert not models.LogClusteringSinkConfig.objects.exists()


def test_replaying_first_request_does_not_undo_a_databus_move(clustering_datalink, bkbase):
    set_config()
    attach_remotely(bkbase)
    bkbase["remote_databus"]["spec"]["preferCluster"] = {**RUNTIME_CLUSTER, "name": "moved-runtime"}
    bkbase["apply_log_datalink"].reset_mock()

    assert set_config()["applied_scope"] == "sink_only"
    bkbase["get_databus_cluster"].assert_called_once_with(
        bk_tenant_id="system", kind="databusclusters", namespace=RUNTIME_CLUSTER["namespace"], name="moved-runtime"
    )
    bkbase["apply_log_datalink"].assert_not_called()
    configs = bkbase["apply_data_link"].call_args.args[0]
    assert all(config["kind"] != "Databus" for config in configs)
    assert "runtime_cluster" not in configs[-1]["spec"]["clustering"]


def test_runtime_cluster_default_tenant_does_not_reapply_databus(clustering_datalink, bkbase):
    set_config()
    attach_remotely(bkbase)
    bkbase["remote_databus"]["spec"]["preferCluster"]["tenant"] = "system"
    bkbase["apply_log_datalink"].reset_mock()
    assert set_config()["applied_scope"] == "sink_only"
    bkbase["apply_log_datalink"].assert_not_called()
    bkbase["apply_data_link"].assert_called_once()


def test_source_preparation_rejects_changed_snapshot(clustering_datalink, mocker):
    from metadata.resources.log_clustering import prepare_clustering_source

    mocker.patch(
        "metadata.resources.log_clustering.clustering_source",
        return_value={"consumer": "v4", "ready": True, "source_revision": "changed"},
    )
    apply = mocker.patch("metadata.task.datalink.apply_log_datalink")
    with pytest.raises(ValidationError, match="changed"):
        prepare_clustering_source("system", LOG_TABLE_ID, 123, "previous", {})
    apply.assert_not_called()


def test_source_preparation_preserves_unrelated_result_table_options(clustering_datalink, mocker):
    from metadata.resources.log_clustering import prepare_clustering_source

    store = {"unique_field_list": ["log"], "timezone": 0, "json_field_list": []}
    option = {
        "clean_rules": [{"input_id": "__raw_data", "output_id": "log", "operator": {"type": "assign"}}],
        "es_storage_config": store,
    }
    mocker.patch(
        "metadata.resources.log_clustering.clustering_source",
        return_value={"consumer": "v4", "ready": True, "source_revision": "current", "option": option},
    )
    apply = mocker.patch("metadata.task.datalink.apply_log_datalink")
    models.ResultTableOption.objects.filter(table_id=LOG_TABLE_ID, name="log_v4_data_link").delete()
    models.ResultTableOption.create_option(LOG_TABLE_ID, "retain_original_text", True, "test", "system")
    prepare_clustering_source("system", LOG_TABLE_ID, 123, "current", option)
    actual = models.ResultTableOption.batch_result_table_option([LOG_TABLE_ID], "system")[LOG_TABLE_ID]
    assert actual["log_v4_data_link"] == option
    assert actual["retain_original_text"] is True
    assert actual["enable_log_v4_data_link"] is True
    apply.assert_not_called()


def test_real_transfer_returns_current_table_for_resave(clustering_datalink, bkbase):
    models.BkBaseResultTable.objects.filter(monitor_table_id=LOG_TABLE_ID).delete()
    models.DataBusConfig.objects.filter(data_link_name=LOG_DATA_LINK_NAME).delete()
    source = models.DataSourceResultTable.objects.get(table_id=LOG_TABLE_ID)
    params = {"bk_tenant_id": "system", "table_id": LOG_TABLE_ID, "source_data_id": source.bk_data_id}
    assert GetLogClusteringStatusResource().request(params) == {"consumer": "transfer"}
    get = GetLogClusteringStatusResource()
    inspect = {**params, "inspect_rules": True}
    first = get.request(inspect)
    assert first["consumer"] == "transfer" and first["ready"] and not first["prepared"]
    assert first["result_table"]["table_id"] == LOG_TABLE_ID
    models.ResultTableOption.create_option(LOG_TABLE_ID, "separator_regexp", "updated", "test", "system")
    updated = get.request(inspect)
    assert updated["result_table"]["option"]["separator_regexp"] == "updated"
    assert updated["source_revision"] != first["source_revision"]
    other = models.DataSourceResultTable.objects.create(
        bk_data_id=source.bk_data_id, table_id="other.table", bk_tenant_id="system"
    )
    with pytest.raises(ValidationError, match="not dedicated"):
        get.request(inspect)
    other.delete()
    bkbase["remote_databus"] = {"kind": "Databus"}
    with pytest.raises(ValidationError, match="incomplete"):
        GetLogClusteringStatusResource().request(params)
    bkbase["apply_log_datalink"].assert_not_called()


def test_resave_rejects_a_concurrent_es_storage_change(clustering_datalink, bkbase, mocker):
    from metadata.resources.resources import ModifyResultTableResource

    models.BkBaseResultTable.objects.filter(monitor_table_id=LOG_TABLE_ID).delete()
    models.DataBusConfig.objects.filter(data_link_name=LOG_DATA_LINK_NAME).delete()
    source = models.DataSourceResultTable.objects.get(table_id=LOG_TABLE_ID)
    params = {
        "bk_tenant_id": "system",
        "table_id": LOG_TABLE_ID,
        "source_data_id": source.bk_data_id,
        "inspect_rules": True,
    }
    get = GetLogClusteringStatusResource()
    before = get.request(params)
    models.ESStorage.objects.filter(table_id=LOG_TABLE_ID).update(storage_cluster_id=PATTERN_CLUSTER_ID)
    after = get.request(params)
    assert before["source_revision"] != after["source_revision"]

    save = ModifyResultTableResource()
    request = {
        "bk_tenant_id": "system",
        "table_id": LOG_TABLE_ID,
        "operator": "test",
        "clustering_source": {"data_id": source.bk_data_id, "revision": before["source_revision"]},
    }
    modify = mocker.patch.object(models.ResultTable, "modify")
    with pytest.raises(ValidationError, match="storage changed"):
        save.request(request)
    modify.assert_not_called()

    mocker.patch(
        "metadata.resources.log_clustering.data_link_utils.compose_transfer_consumer_group", return_value="legacy-group"
    )
    mocker.patch.object(save, "_notify_bkdata_if_needed")
    mocker.patch.object(save, "_push_result_table_routes")
    request["clustering_source"]["revision"] = after["source_revision"]
    save.request(request)
    modify.assert_called_once()
    assert (
        models.ResultTableOption.objects.get(
            table_id=LOG_TABLE_ID, name=models.ResultTableOption.OPTION_TRANSFER_TAKEOVER_GROUP
        ).get_value()
        == "legacy-group"
    )


@pytest.mark.parametrize(
    "preferred,assigned,cluster_type,placement",
    [
        (None, None, None, "unassigned"),
        (None, "DatabusCluster/bklog/source_pool", "clean", "ordinary"),
        (None, "DatabusCluster/system/log_clustering/legacy_pool", None, "clustering"),
        (
            {"kind": "DatabusCluster", "namespace": "bkbase", "name": "source_pool"},
            "DatabusCluster/system/bklog/other_pool",
            "logclustering",
            "clustering",
        ),
    ],
)
def test_probe_resolves_databus_source_before_worker(
    clustering_datalink, bkbase, mocker, preferred, assigned, cluster_type, placement
):
    source = models.DataSourceResultTable.objects.get(table_id=LOG_TABLE_ID)
    clustering_datalink.bk_data_id = source.bk_data_id
    clustering_datalink.table_ids = [LOG_TABLE_ID]
    clustering_datalink.save()
    params = {"bk_tenant_id": "system", "table_id": LOG_TABLE_ID, "source_data_id": source.bk_data_id}
    ref = {"kind": "DataId", "name": "log_source", "namespace": "bklog"}
    bkbase["remote_databus"] = {
        "metadata": {"annotations": {"Cluster": assigned} if assigned else {}},
        "spec": {"sources": [ref], "preferCluster": preferred},
    }
    bkbase[("DataId", "log_source")] = {"spec": {"predefined": {"dataId": source.bk_data_id}}}
    get_cluster = mocker.patch(
        "metadata.resources.log_clustering.api.bkdata.get_data_link",
        return_value={"spec": {"clusterType": cluster_type}},
    )
    assert GetLogClusteringStatusResource().request(params) == {"consumer": "v4", "databus_placement": placement}
    if cluster_type:
        get_cluster.assert_called_once_with(
            bk_tenant_id="system",
            kind="databusclusters",
            namespace="bkbase" if preferred else "bklog",
            name="source_pool",
        )
    else:
        get_cluster.assert_not_called()
    bkbase[("DataId", "log_source")]["spec"]["predefined"]["dataId"] += 1
    with pytest.raises(ValidationError, match="different DataID"):
        GetLogClusteringStatusResource().request(params)


@pytest.mark.parametrize("parser", [{"type": "split_str", "delimiter": "|"}, {"type": "regex", "regex": "(.*)"}])
def test_adaptor_is_prepared_then_read_back_as_clean(clustering_datalink, bkbase, mocker, parser):
    ds = models.DataSourceResultTable.objects.get(table_id=LOG_TABLE_ID)
    models.DataSource.objects.filter(bk_data_id=ds.bk_data_id).update(created_from="bkdata")
    clustering_datalink.bk_data_id = ds.bk_data_id
    clustering_datalink.table_ids = [LOG_TABLE_ID]
    clustering_datalink.save()
    scope = {"bk_tenant_id": "system", "table_id": LOG_TABLE_ID}
    models.ResultTableField.objects.create(
        **scope, field_name="log", field_type="string", alias_name="data", is_config_by_user=False
    )
    models.ResultTableOption.objects.filter(**scope).delete()
    models.ResultTableOption.create_option(LOG_TABLE_ID, "es_unique_field_list", ["log"], "test", "system")
    binding = models.ESStorageBindingConfig.objects.create(
        **scope,
        bk_biz_id=2,
        namespace="bklog",
        data_link_name=LOG_DATA_LINK_NAME,
        name="source_es",
        es_cluster_name="es_clustering_demo",
    )
    fields = models.ResultTableField.batch_get_fields([LOG_TABLE_ID], True, "system")[LOG_TABLE_ID]
    transforms = [
        {
            "kind": "TransferAdaptor",
            "result_table_list": [
                {"result_table": LOG_TABLE_ID, "field_list": fields, "option": {"es_unique_field_list": ["log"]}}
            ],
        }
    ]
    bkbase["remote_databus"] = {
        "status": {"phase": "Ok"},
        "spec": {
            "sources": [{"kind": "DataId", "namespace": "bklog", "name": "source"}],
            "sinks": [binding.reference],
            "consumerGroup": "raw_consumer_group",
            "transforms": transforms,
        },
    }
    bkbase[("DataId", "source")] = {"spec": {"predefined": {"dataId": ds.bk_data_id}}}
    bkbase[("ElasticSearchBinding", "source_es")] = {
        "metadata": {"name": "source_es"},
        "status": {"phase": "Ok"},
        "spec": {
            "storage": {"name": "es_clustering_demo"},
            "unique_field_list": ["log"],
            "write_alias": {"TimeBased": {"format": "write_%Y%m%d_" + LOG_TABLE_ID.replace(".", "_"), "timezone": 0}},
        },
    }
    params = {**scope, "source_data_id": ds.bk_data_id}
    get = GetLogClusteringStatusResource()
    snapshot = get.request({**params, "inspect_rules": True})
    assert snapshot["ready"] and not snapshot["prepared"]
    assert snapshot["result_table"]["field_list"][0]["field_name"] == "log"
    rules = [
        {"input_id": "__raw_data", "output_id": "parsed", "operator": parser},
        {"input_id": "parsed", "output_id": "log", "operator": {"type": "assign"}},
        {
            "input_id": "__raw_data",
            "output_id": "utctime",
            "operator": {"type": "get", "key_index": [{"type": "key", "value": "utctime"}]},
        },
    ]

    request = {
        **params,
        "action": "prepare_source",
        "source_revision": snapshot["source_revision"],
        "source_option": {"clean_rules": rules, "es_storage_config": snapshot["es_storage_config"]},
    }
    # TransferAdaptor 由 BKLog 重存结果表转换；专用补登记入口只接受已生效的 Clean。
    with pytest.raises(ValidationError, match="Clean rules changed"):
        OperateLogClusteringResource().request(request)
    transforms[:] = [{"kind": "Clean", "rules": rules, "context_map": {"use_default_value": "__parse_failure"}}]
    clean = get.request({**params, "inspect_rules": True})
    request.update(source_revision=clean["source_revision"], source_option=clean["option"])
    OperateLogClusteringResource().request(request)
    assert get.request({**params, "inspect_rules": True})["prepared"]
    OperateLogClusteringResource().request(request)
    bkbase["apply_log_datalink"].assert_not_called()

    # 补登记也应接受已配置同等规则的 Clean，保留 metadata 原有的规则表示。
    adopted_rules = copy.deepcopy(rules)
    adopted_rules[0]["operator"]["error_strategy"] = "drop"
    adopted_rules[1]["operator"].update(time_fallback=None, desc=None)
    adopted_rules[2]["operator"].update(default=None, missing_strategy=None)
    transforms[0]["rules"] = adopted_rules
    models.ResultTableOption.objects.filter(**scope, name="enable_log_v4_data_link").delete()
    clean = get.request({**params, "inspect_rules": True})
    assert clean["ready"] and not clean["prepared"]
    request.update(source_revision=clean["source_revision"], source_option=clean["option"])
    OperateLogClusteringResource().request(request)
    assert get.request({**params, "inspect_rules": True})["prepared"]

    # Transfer 接管必须在 Databus、原文 Binding 和旧消费组都确认后才清理。
    marker = models.ResultTableOption.OPTION_TRANSFER_TAKEOVER_GROUP
    models.ResultTableOption.create_option(LOG_TABLE_ID, marker, "raw_consumer_group", "test", "system")
    delete = mocker.patch.object(models.DataSource, "delete_consul_config")
    remote = bkbase["remote_databus"]
    remote["status"]["phase"] = "Pending"
    assert get.request({**params, "inspect_rules": True}) == {"consumer": "v4", "ready": False}
    with pytest.raises(ValidationError, match="changed"):
        OperateLogClusteringResource().request(request)
    delete.assert_not_called()
    remote["status"]["phase"] = "Ok"
    remote["spec"]["consumerGroup"] = "other_group"
    with pytest.raises(ValidationError, match="consumer group differs"):
        OperateLogClusteringResource().request(request)
    delete.assert_not_called()
    remote["spec"]["consumerGroup"] = "raw_consumer_group"
    current = get.request({**params, "inspect_rules": True})
    assert current["prepared"] and current["transfer_cleanup_pending"]
    assert (
        models.ResultTableOption.objects.get(table_id=LOG_TABLE_ID, name="log_v4_data_link").get_value()["clean_rules"]
        == rules
    )
    request.update(source_revision=current["source_revision"], source_option=current["option"])
    for index, key, value in (
        (0, "error_strategy", "null"),
        (1, "time_fallback", {"field": "event_time"}),
        (1, "default_value", None),
        (2, "missing_strategy", "drop"),
        (2, "missing_strategy", "default"),
    ):
        operator = adopted_rules[index]["operator"]
        original = operator.copy()
        operator[key] = value
        with pytest.raises(ValidationError, match="Clean rules differ"):
            OperateLogClusteringResource().request(request)
        delete.assert_not_called()
        adopted_rules[index]["operator"] = original
    delete.side_effect = RuntimeError("Consul unavailable")
    with pytest.raises(RuntimeError, match="Consul unavailable"):
        OperateLogClusteringResource().request(request)
    assert get.request({**params, "inspect_rules": True})["transfer_cleanup_pending"]
    delete.side_effect = None
    delete.reset_mock()
    assert OperateLogClusteringResource().request(request) == {"prepared": True}
    assert OperateLogClusteringResource().request(request) == {"prepared": True}
    delete.assert_called_once()
    assert not models.ResultTableOption.objects.filter(table_id=LOG_TABLE_ID, name=marker).exists()


def test_old_filter_retry_cannot_overwrite_new_config(clustering_datalink, bkbase):
    set_config(operation_seq=1)
    attach_remotely(bkbase)
    bkbase["remote_sink"]["status"]["phase"] = "Updating"
    newer = {**BINDING, "config_revision": 2}
    for _ in range(2):
        set_config(operation_seq=2, binding=newer, pattern_store={"table_id": PATTERN_TARGET["table_id"]})
    for old in ({"operation_seq": 1}, {}):
        with pytest.raises(ValidationError, match="superseded"):
            set_config(**old)
    assert get_sink().binding == newer
    assert bkbase["apply_data_link"].call_count == 2


def test_detach_fences_delayed_disable_and_set(clustering_datalink, bkbase):
    set_config(operation_seq=1)
    attach_remotely(bkbase)
    params = {"bk_tenant_id": "system", "table_id": LOG_TABLE_ID, "operation_seq": 2}
    resource = OperateLogClusteringResource()
    resource.request({**params, "action": "disable"})
    resource.request({**params, "action": "detach"})
    with pytest.raises(ValidationError, match="superseded"):
        resource.request({**params, "action": "disable"})
    with pytest.raises(ValidationError, match="superseded"):
        set_config(operation_seq=1)
    assert not get_sink().attached
    resource.request({**params, "operation_seq": 3, "action": "enable"})
    set_config(operation_seq=3)
    assert get_sink().attached
    with pytest.raises(ValidationError, match="superseded"):
        resource.request({**params, "action": "detach"})
    assert get_sink().attached


def test_failed_new_apply_still_blocks_older_retry(clustering_datalink, bkbase):
    set_config(operation_seq=1)
    attach_remotely(bkbase)
    newer = {**BINDING, "config_revision": 2}
    bkbase["apply_data_link"].side_effect = [RuntimeError("timeout"), None]
    with pytest.raises(RuntimeError, match="timeout"):
        set_config(operation_seq=2, binding=newer)
    with pytest.raises(ValidationError, match="superseded"):
        set_config(operation_seq=1)
    assert get_sink().binding == newer
    set_config(operation_seq=2, binding=newer)
    assert bkbase["apply_data_link"].call_count == 2


def test_new_operation_between_save_and_apply_prevents_stale_dispatch(clustering_datalink, bkbase, mocker):
    from metadata.resources import log_clustering

    lock = log_clustering.lock_log_clustering_datalink
    newer = {**BINDING, "config_revision": 2}

    def acquire(datalink):
        lock(datalink)
        if wrapped.call_count == 2:
            set_config(operation_seq=2, binding=newer)

    wrapped = mocker.patch.object(log_clustering, "lock_log_clustering_datalink", side_effect=acquire)
    with pytest.raises(ValidationError, match="superseded"):
        set_config(operation_seq=1)
    bkbase["apply_log_datalink"].assert_called_once()
