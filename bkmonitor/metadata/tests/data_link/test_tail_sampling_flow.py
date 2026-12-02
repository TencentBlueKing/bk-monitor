from types import SimpleNamespace

import pytest

from apm.core.handlers.bk_data.tail_sampling import TailSamplingFlow
from kernel_api.rpc.functions.admin import datalink
from metadata import models
from metadata.health_check import DataIdStatus, get_datalink_status
from metadata.models.data_link.constants import DataLinkKind
from metadata.resources.bkdata_link import QueryDataLinkMetadataResource
from metadata.task.bkbase import _reconcile_data_link_components, _refresh_bkbase_result_table_statuses

pytestmark = pytest.mark.django_db(databases="__all__")


def test_registered_tail_flow_uses_its_own_namespace(mocker):
    table_id = "test.trace"
    common = {"bk_tenant_id": "system", "bk_data_id": 600001, "table_ids": [table_id]}
    tail = models.DataLink.objects.create(
        **common, data_link_name="tail", namespace="biz", data_link_strategy=models.DataLink.BK_APM_TAIL_SAMPLING
    )
    direct = models.DataLink.objects.create(
        **common, data_link_name="direct", namespace="bklog", data_link_strategy=models.DataLink.BK_LOG
    )
    component = {"bk_tenant_id": "system", "bk_biz_id": 2, "data_link_name": tail.pk, "status": "Ok"}
    models.DataBusConfig.objects.create(**component, namespace="biz", name="clean", bk_data_id=600001)
    models.ResultTableConfig.objects.create(**component, namespace="biz", name="input", data_type="log")
    flow = models.FlowConfig.objects.create(**component, namespace="project_a", name="sample")
    other = models.FlowConfig.objects.create(
        **{**component, "data_link_name": "another_link"}, namespace="project_b", name="sample"
    )
    record = models.BkBaseResultTable.objects.create(
        bk_tenant_id="system", data_link_name=tail.pk, monitor_table_id=table_id, status="Creating"
    )

    def remote(bk_tenant_id, namespace, kind, name):
        phase = "Failed" if namespace == "project_b" else "Ok"
        spec = {"nodes": [{"kind": "StreamSourceNode", "data": {"namespace": "biz", "name": "input"}}]}
        return {"metadata": {"name": name, "namespace": namespace}, "status": {"phase": phase}, "spec": spec}

    get = mocker.patch("metadata.models.data_link.service.api.bkdata.get_data_link", side_effect=remote)
    params = {"bk_tenant_id": "system", "data_link_name": tail.pk}
    detail = datalink.get_datalink_detail({**params, "include": ["component_config"]})["data"]["components"]
    assert detail["Databus"][0]["namespace"] == detail["ResultTable"][0]["namespace"] == "biz"
    assert [(item["name"], item["namespace"]) for item in detail["Flow"]] == [("sample", "project_a")]
    assert detail["Flow"][0]["component_config"]["spec"]["nodes"][0]["data"]["namespace"] == "biz"
    get.assert_any_call(bk_tenant_id="system", kind="flows", namespace="project_a", name="sample")
    models.DataSource.objects.create(
        bk_tenant_id="system",
        bk_data_id=600001,
        data_name="tail_source",
        is_custom_source=False,
        is_enable=False,
        created_from="bkgse",
        mq_cluster_id=1,
        mq_config_id=1,
    )
    mocker.patch("metadata.health_check.get_data_id_status", return_value=DataIdStatus(bk_data_id=600001))
    mocker.patch("metadata.health_check.get_query_router_status", return_value=[])
    health = get_datalink_status(bk_tenant_id="system", bk_biz_id=2, bk_data_ids=[600001], with_detail=True)
    assert health[0].bkdata_status.finished
    assert [(c.namespace, c.name) for c in health[0].bkdata_status.component_statuses if c.kind == "Flow"] == [
        ("project_a", "sample")
    ]
    assert (
        TailSamplingFlow._get_direct_trace_datalink(
            SimpleNamespace(bk_tenant_id="system"), SimpleNamespace(bk_data_id=600001, result_table_id=table_id)
        )
        == direct
    )

    query = QueryDataLinkMetadataResource()
    targets = query._resolve_by_component_name("system", "project_a/sample")
    assert [(row.bk_data_id, row.table_id) for row in targets] == [(600001, table_id)]
    ctx = query._prefetch_context("system", targets)
    source = ctx["data_sources"][600001]
    block = query._build_v4_databus_block(table_id, source, ctx)
    assert block["databus_name"] == "clean"
    assert [(c["name"], c["namespace"]) for c in block["bkbase_components"] if c["kind"] == "Flow"] == [
        ("sample", "project_a")
    ]
    assert (
        query._build_v4_databus_block(table_id, SimpleNamespace(created_from="bkgse", bk_data_id=600002), ctx)[
            "bkbase_components"
        ]
        is None
    )

    mocker.patch("metadata.task.bkbase.api.bk_login.list_tenant", return_value=[])

    def listed(bk_tenant_id, namespace, kind):
        if kind == "flows":
            return [remote(bk_tenant_id, namespace, kind, "sample")]
        if kind == "resulttables":
            return [{"metadata": {"name": "input"}, "status": {"phase": "Ok"}, "spec": {"dataType": "log", "bizId": 2}}]
        return []

    mocker.patch("metadata.task.bkbase.api.bkdata.list_data_link", side_effect=listed)
    mocker.patch(
        "metadata.task.bkbase.api.bkdata.list_databus_for_refresh",
        return_value=[
            {
                "metadata": {"name": "clean"},
                "status": {"phase": "Ok"},
                "spec": {"sources": [{"kind": "DataId", "name": "source"}], "sinks": []},
            }
        ],
    )
    statuses, untrusted, biz_ids, _ = _reconcile_data_link_components()
    assert statuses[("system", tail.pk)] == ["Ok"] * 3
    _refresh_bkbase_result_table_statuses(statuses, untrusted, biz_ids)
    record.refresh_from_db()
    other.refresh_from_db()
    flow.refresh_from_db()
    assert (record.status, flow.status, other.status) == ("Ok", "Ok", "Failed")
    assert DataLinkKind.get_choice_value(flow.kind) == "flows"


def test_flow_search_fields_follow_bkbase_declaration(mocker):
    component = {"name": "flow_v3_1", "namespace": "project", "bk_biz_id": 2, "status": "Ok"}
    flow = models.FlowConfig.objects.create(**component, bk_tenant_id="system")
    models.FlowConfig.objects.create(**component, bk_tenant_id="other_tenant")
    models.FlowConfig.objects.create(**{**component, "namespace": "other_project"}, bk_tenant_id="system")
    source = {"kind": "ResultTable", "tenant": "default", "namespace": "biz", "name": "input"}
    static_source = {**source, "namespace": "other_biz", "name": "lookup"}
    spec = {
        "alias": "application_sampling",
        "nodes": [
            {"kind": "StreamSourceNode", "data": source},
            {"kind": "StreamStaticSource", "data": static_source},
            {"kind": "FlinkCodeNode", "data": None, "output": "2_sampled"},
            {"kind": "SplitNode", "output": ["2_first", "2_second"]},
            {"kind": "EsStorageNode", "data": {**source, "name": "materialized_output"}},
        ],
    }

    def listed(bk_tenant_id, namespace, kind):
        declaration = (
            spec
            if namespace == "project"
            else {"nodes": [{"kind": "StreamSourceNode", "data": {**source, "namespace": "other_biz"}}]}
        )
        return [{"metadata": {"name": flow.name}, "spec": declaration, "status": {"phase": "Ok"}}]

    mocker.patch("metadata.task.bkbase.api.bk_login.list_tenant", return_value=[])
    mocker.patch("metadata.task.bkbase.api.bkdata.list_data_link", side_effect=listed)
    _reconcile_data_link_components()

    def search(keyword):
        return datalink.list_components({"bk_tenant_id": "system", "kind": "Flow", "search": keyword})["data"]["items"]

    for keyword in ("cation_samp", "biz/input", "lookup", "2_sampled", "2_second"):
        items = search(keyword)
        assert [(item["bk_tenant_id"], item["namespace"]) for item in items] == [("system", "project")]
        assert items[0]["alias"] == "application_sampling"
        assert items[0]["input_result_tables"] == [source, static_source]
        assert items[0]["output_table_ids"] == ["2_sampled", "2_first", "2_second"]
    assert {item["namespace"] for item in search("input")} == {"project", "other_project"}
    for keyword in ("biz/lookup", "materialized_output", "2_sampl"):
        assert search(keyword) == []

    spec.clear()
    spec["nodes"] = []
    _reconcile_data_link_components()
    flow.refresh_from_db()
    assert (flow.alias, flow.input_result_tables, flow.output_table_ids) == ("", [], [])
    assert search("2_sampled") == []
