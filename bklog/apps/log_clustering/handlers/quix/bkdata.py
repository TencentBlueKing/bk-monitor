"""
Tencent is pleased to support the open source community by making BK-LOG 蓝鲸日志平台 available.
Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
BK-LOG 蓝鲸日志平台 is licensed under the MIT License.
License for BK-LOG 蓝鲸日志平台:
--------------------------------------------------------------------
Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
documentation files (the "Software"), to deal in the Software without restriction, including without limitation
the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software,
and to permit persons to whom the Software is furnished to do so, subject to the following conditions:
The above copyright notice and this permission notice shall be included in all copies or substantial
portions of the Software.
THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT
LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN
NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY,
WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE
SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
We undertake not to change the open source license (MIT license) applicable to the current version of
the project delivered to anyone in the future.
"""

import json
import re
from copy import deepcopy

from django.conf import settings
from django.utils.translation import gettext as _

from apps.api import BkDataAccessApi, BkDataDatabusApi, BkDataMetaApi, BkFaraApi
from apps.log_clustering.exceptions import QuixClusteringParamsInvalidException
from apps.log_clustering.handlers.aiops.config import get_online_clustering_config
from apps.log_clustering.handlers.quix.adapter import build_binding
from apps.log_search.models import LogIndexSet, Scenario, Space


def require(condition, detail):
    if not condition:
        raise QuixClusteringParamsInvalidException(QuixClusteringParamsInvalidException.MESSAGE.format(detail=detail))


def check_source(index, runtime):
    # 索引集可以包含多张已授权表，任务始终绑定接管时指定的那一张，不依赖索引顺序。
    tables = [item["result_table_id"] for item in index.get_indexes(has_applied=True)]
    require(
        index.scenario_id == Scenario.BKDATA
        and not index.is_group
        and not index.is_platform_index
        and runtime.table_id
        and tables.count(runtime.table_id) == 1
        and index.space_uid == runtime.sink["space_uid"]
        and Space.get_tenant_id(space_uid=index.space_uid, is_need_default=False) == runtime.bk_tenant_id,
        _("源索引集、结果表或所属租户与接管信息不一致"),
    )


def check_input_fields(runtime, input_config):
    # 索引集快照合并了各表字段，移除其他表后也可能尚未刷新。只认当前 Sink 绑定的源表。
    fields = BkDataMetaApi.result_tables.fields(
        _source_table_params(runtime), bk_tenant_id=runtime.bk_tenant_id, request_cookies=False
    )
    require(fields, _("未获取到绑定源结果表的字段"))
    required = {input_config["input_mapping"]["log"], *(rule["key"] for rule in input_config["log_filter"])}
    require(required <= {field["field_name"] for field in fields}, _("聚类字段或过滤字段不在绑定源结果表中"))


def _same_tenant(runtime, tenant):
    return tenant == runtime.bk_tenant_id or (not settings.ENABLE_MULTI_TENANT_MODE and tenant == "default")


def _matches(runtime, ref, kind, name, namespace=None):
    expected_namespace = runtime.sink["namespace"] if namespace is None else namespace
    return (
        ref.get("kind") == kind
        and ref.get("name") == name
        and ref.get("namespace", runtime.sink["namespace"]) == expected_namespace
        and _same_tenant(runtime, ref.get("tenant", runtime.bk_tenant_id))
    )


def _resource(runtime, kind, name, namespace=None):
    if namespace is None:
        namespace = runtime.sink["namespace"]
    kinds = {
        "Databus": "databuses",
        "LogClusteringSink": "logclusteringsinks",
        "DataId": "dataids",
        "ResultTable": "resulttables",
        "ElasticSearchBinding": "elasticsearchbindings",
    }
    require(all(part and re.fullmatch(r"[\w-][\w.-]*", part) for part in (namespace, name)), _("资源名称无效"))
    resource = BkDataAccessApi.get_datalink_resource(
        {
            "tenant": runtime.bk_tenant_id,
            "namespace": namespace,
            "kind": kinds[kind],
            "name": name,
            "no_request": True,
        },
        bk_tenant_id=runtime.bk_tenant_id,
    )
    meta = resource["metadata"]
    require(
        resource["kind"] == kind
        and meta["name"] == name
        and meta["namespace"] == namespace
        and (
            meta.get("tenant") == runtime.bk_tenant_id
            if settings.ENABLE_MULTI_TENANT_MODE
            else meta.get("tenant") in (None, "", "default", runtime.bk_tenant_id)
        ),
        _("数据平台资源身份不匹配"),
    )
    return resource


def _result_table_ids(table):
    # BKBase annotation 的大小写和下划线存在差异。保留所有显式值，让调用方拒绝冲突。
    annotations = table["metadata"].get("annotations") or {}
    ids = {value for key, value in annotations.items() if key.replace("_", "").lower() == "resulttableid" and value}
    for key in ("predefiendResultTableId", "predefinedResultTableId"):  # 兼容旧版协议拼写
        if value := table["spec"].get(key):
            ids.add(value)
    return ids


def _source_biz(runtime, ref):
    """核对源表与 Databus 实际引用。数据业务与索引集所在业务可能不同。"""
    require(_same_tenant(runtime, ref.get("tenant", runtime.bk_tenant_id)), _("独立清洗链路的数据源不匹配"))
    expected = runtime.sink.get("source_data_id")
    if ref["kind"] == "ResultTable":
        table = _resource(runtime, "ResultTable", ref.get("name"), ref.get("namespace"))
        biz = table["spec"].get("bizId")
        # 源表可能是派生表，没有 DataId。未指定正式表 ID 时沿用数据平台的业务前缀命名。
        ids = _result_table_ids(table) or {f"{biz}_{ref['name']}"}
        require(biz and ids == {runtime.table_id}, _("独立聚类链路的源结果表不一致"))
        # 已接管任务可能同时保存了上游 DataId，仍需核对该绑定。
        if expected is not None:
            require(str(_source_data_biz(runtime, expected)) == str(biz), _("源结果表的数据业务不一致"))
        return biz

    require(ref.get("namespace") and expected, _("独立清洗链路缺少源 DataId"))
    data = _resource(runtime, "DataId", ref.get("name"), ref["namespace"])
    spec = data["spec"]
    data_ids = (
        (data["metadata"].get("annotations") or {}).get("dataId"),
        (spec.get("predefined") or {}).get("dataId"),
        spec.get("dataId"),
    )
    require({str(value) for value in data_ids if value is not None} == {str(expected)}, _("源 DataId 不一致"))
    return _source_data_biz(runtime, expected)


def _source_table_params(runtime):
    username = get_online_clustering_config(runtime.bk_biz_id).get("bk_username")
    require(username, _("未配置数据平台聚类账号"))
    return {
        "result_table_id": runtime.table_id,
        "bk_biz_id": runtime.bk_biz_id,
        "bk_username": username,
        "operator": username,
        "no_request": True,
    }


def _source_data_biz(runtime, expected):
    source = (
        BkDataDatabusApi.get_result_table(
            _source_table_params(runtime), bk_tenant_id=runtime.bk_tenant_id, request_cookies=False
        )
        or {}
    )
    require(
        source.get("rt.id") == runtime.table_id
        and source.get("bk_biz_id")
        and str(source.get("data.id")) == str(expected),
        _("独立清洗链路的 DataId 与源表不一致"),
    )
    return source["bk_biz_id"]


def _check_clean_link(runtime, bus, sink):
    base = f"bklog_index_set_{runtime.index_set_id}"
    name = f"{base}_clustering"
    spec = bus["spec"]
    transforms = spec.get("transforms") or []
    source_ref = spec["sources"][0]
    require(
        runtime.sink["name"] == runtime.sink["databus"] == name
        and spec.get("consumerGroup") == f"{name}_source"
        and len(spec["sinks"]) == 1
        and len(transforms) == 1
        and (source_ref.get("kind"), transforms[0].get("kind"))
        in (
            ("DataId", "Clean"),
            ("DataId", "TransferAdaptor"),
            ("ResultTable", "PreDefinedLogic"),
        )
        and "raw_sink" not in sink["spec"],
        _("需使用独立的聚类清洗链路"),
    )
    owner = (bus["metadata"].get("labels") or {}).get("clustering_migration")

    def owned(resource):
        labels = resource["metadata"].get("labels") or {}
        return (
            owner
            and labels.get("clustering_migration") == owner
            and str(labels.get("clustering_index_id")) == str(runtime.index_set_id)
        )

    require(owned(bus) and owned(sink), _("聚类迁移链路归属不匹配"))
    biz = _source_biz(runtime, source_ref)
    clustering = sink["spec"]["clustering"]
    output_namespace = (clustering["result"].get("result_table") or {}).get("namespace", runtime.sink["namespace"])
    require(
        isinstance(output_namespace, str) and bool(output_namespace),
        _("聚类结果或模板资源引用与接管目标不一致"),
    )
    for role, output in (("clustered", clustering["result"]), ("pattern", clustering["pattern_store"])):
        # 引用使用资源名，路由和固定写别名使用带数据业务前缀的正式表 ID。
        # Databus/Sink/DataId 位于公共命名空间时，输出资源可能仍在业务命名空间，须保持两类输出同命名空间且归属一致。
        resource_name = f"{base}_{role}"
        rt = runtime.active_config[f"{role}_rt"]
        require(
            rt == f"{biz}_{resource_name}"
            and _matches(runtime, output.get("result_table") or {}, "ResultTable", resource_name, output_namespace)
            and _matches(
                runtime, output.get("es_binding") or {}, "ElasticSearchBinding", resource_name, output_namespace
            ),
            _("聚类结果或模板资源引用与接管目标不一致"),
        )
        table = _resource(runtime, "ResultTable", resource_name, output_namespace)
        es = _resource(runtime, "ElasticSearchBinding", resource_name, output_namespace)
        require(owned(table) and owned(es), _("聚类迁移输出归属不匹配"))
        require(
            all((item.get("status") or {}).get("phase") == "Ok" for item in (table, es)),
            _("聚类结果表或存储绑定未就绪"),
        )
        require(
            _result_table_ids(table) == {rt}
            and str(table["spec"].get("bizId")) == str(biz)
            and _matches(runtime, es["spec"].get("data") or {}, "ResultTable", resource_name, output_namespace)
            and es["spec"].get("write_alias") == {"Fixed": rt},
            _("聚类结果或模板的表 ID、存储绑定或写别名不一致"),
        )


def read_sink(runtime):
    """只读现有独立 Databus 和 Sink。禁止将自采链路或其他任务的 Sink 作为更新目标。"""
    bus = _resource(runtime, "Databus", runtime.sink["databus"])
    sources = bus["spec"]["sources"]
    require(
        len(sources) == 1
        and any(_matches(runtime, ref, "LogClusteringSink", runtime.sink["name"]) for ref in bus["spec"]["sinks"]),
        _("独立链路未绑定指定的源表和聚类 Sink"),
    )
    resource = _resource(runtime, "LogClusteringSink", runtime.sink["name"])
    spec = resource["spec"]["clustering"]
    config = runtime.active_config
    mode = spec["result"]["mode"]
    require(spec.get("enabled", True) is True and mode == config["result_mode"], _("聚类未启用或输出模式已变化"))
    if mode == "append_clustered_only":
        _check_clean_link(runtime, bus, resource)
    else:
        require(
            mode == "append"
            and _matches(runtime, sources[0], "ResultTable", runtime.table_id)
            and _matches(runtime, spec["result"]["result_table"], "ResultTable", config["clustered_rt"])
            and _matches(runtime, spec["pattern_store"]["result_table"], "ResultTable", config["pattern_rt"]),
            _("源表、聚类结果或模板输出与接管目标不一致"),
        )
    binding = spec["binding"]
    expected = build_binding(runtime, config)
    require(
        all(binding.get(k) == v for k, v in expected.items() if k not in ("input_mapping", "log_filter")),
        _("聚类任务身份、版本或 Kafka 绑定已变化"),
    )
    ready = all((item.get("status") or {}).get("phase") == "Ok" for item in (bus, resource))
    # 旧版本还会在 message 中显式报告尚未采用，不能提前提升待生效配置。
    message = (resource.get("status") or {}).get("message")
    if message:
        try:
            progress = json.loads(message)
        except (TypeError, ValueError):
            progress = None
        if isinstance(progress, dict):
            ready = (
                ready and progress.get("configuration_applied", True) is True and not progress.get("clustering_closed")
            )
    return resource, ready


def check_task(runtime, *, adopting=False, replaying_model=False) -> bool:
    params = {"task_id": runtime.bkfara_task_id}
    task = BkFaraApi.get_task(params.copy(), bk_tenant_id=runtime.bk_tenant_id)
    clustering = BkFaraApi.get_clustering(params.copy(), bk_tenant_id=runtime.bk_tenant_id)
    status = clustering.get("runtime_status")
    if not isinstance(status, dict) or status.get("ready") is not True:
        return False
    if runtime.active_config["result_mode"] == "append_clustered_only":
        key = task.get("runtime_key") or {}
        require(
            key.get("domain") == "log-clustering"
            and str(key.get("business_key")) == str(runtime.index_set_id)
            and _same_tenant(runtime, task.get("tenant_id")),
            _("聚类任务所属索引集或租户不一致"),
        )
    require(
        all(
            item.get("task_id", runtime.bkfara_task_id) == runtime.bkfara_task_id
            and all(
                str(item.get(field, runtime.index_set_id)) == str(runtime.index_set_id)
                for field in ("index_id", "index_set_id")
            )
            for item in (task, clustering)
        )
        and clustering["kafka"],
        _("聚类任务未就绪或身份不匹配"),
    )
    versions = dict(
        generation=task["current_generation"],
        control_version=task["control_version"],
        input_revision=clustering["input_revision"],
        kafka_binding=clustering["kafka"],
    )
    for key, value in versions.items():
        # 模型写超时后控制版本可能已前进。只允许带原 expected_control_version 和幂等键的同请求重试。
        replay = replaying_model and key == "control_version"
        require(
            value is not None and (adopting or replay or getattr(runtime, key) == value), _("聚类任务版本或绑定已变化")
        )
        if adopting:
            setattr(runtime, key, value)
    return True


def input_matches(resource, config):
    binding = resource["spec"]["clustering"]["binding"]
    return all(binding[key] == config[key] for key in ("input_mapping", "log_filter"))


def update_inputs(runtime, *, confirm=False):
    """重试先回读。只改当前 Sink 的输入映射和过滤条件，禁止重放整条链路。"""
    check_source(LogIndexSet.objects.get(index_set_id=runtime.index_set_id), runtime)
    if not check_task(runtime):
        return False
    resource, ready = read_sink(runtime)
    if input_matches(resource, runtime.pending_config):
        return ready
    if confirm:
        return False
    require(input_matches(resource, runtime.active_config), _("聚类输入已在数据平台变更，请核对后重试"))
    if not ready:
        return False
    check_input_fields(runtime, runtime.pending_config)
    spec = deepcopy(resource["spec"])
    for key in ("log_filter", "input_mapping"):
        spec["clustering"]["binding"][key] = runtime.pending_config[key]
    meta = {
        k: v for k, v in resource["metadata"].items() if k in ("namespace", "name", "tenant", "labels", "annotations")
    }
    BkDataAccessApi.apply_datalink(
        {"config": [{"kind": "LogClusteringSink", "metadata": meta, "spec": spec}], "no_request": True},
        bk_tenant_id=runtime.bk_tenant_id,
    )
    return True
