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

from apps.api import BkDataAccessApi, BkFaraApi
from apps.log_clustering.exceptions import QuixClusteringParamsInvalidException
from apps.log_clustering.handlers.quix.adapter import build_binding
from apps.log_search.models import LogIndexSet, Scenario, Space


def require(condition, detail):
    if not condition:
        raise QuixClusteringParamsInvalidException(QuixClusteringParamsInvalidException.MESSAGE.format(detail=detail))


def check_source(index, runtime):
    indexes = index.get_indexes(has_applied=True)
    require(
        index.scenario_id == Scenario.BKDATA
        and not index.is_group
        and not index.is_platform_index
        and len(indexes) == 1
        and indexes[0]["result_table_id"] == runtime.table_id
        and index.space_uid == runtime.sink["space_uid"]
        and Space.get_tenant_id(space_uid=index.space_uid, is_need_default=False) == runtime.bk_tenant_id,
        _("源索引集、结果表或所属租户与接管信息不一致"),
    )


def _resource(runtime, kind, name):
    namespace = runtime.sink["namespace"]
    require(all(re.fullmatch(r"[\w-][\w.-]*", part) for part in (namespace, name)), _("资源名称无效"))
    resource = BkDataAccessApi.get_datalink_resource(
        {
            "tenant": runtime.bk_tenant_id,
            "namespace": namespace,
            "kind": {"Databus": "databuses", "LogClusteringSink": "logclusteringsinks"}[kind],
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


def read_sink(runtime):
    """只读现有独立 Databus 和 Sink。禁止将自采链路或其他任务的 Sink 作为更新目标。"""

    def matches(ref, kind, name):
        return (
            ref.get("kind") == kind
            and ref.get("name") == name
            and ref.get("namespace", runtime.sink["namespace"]) == runtime.sink["namespace"]
            and ref.get("tenant", runtime.bk_tenant_id) == runtime.bk_tenant_id
        )

    bus = _resource(runtime, "Databus", runtime.sink["databus"])
    sources = bus["spec"]["sources"]
    require(
        len(sources) == 1
        and matches(sources[0], "ResultTable", runtime.table_id)
        and any(matches(ref, "LogClusteringSink", runtime.sink["name"]) for ref in bus["spec"]["sinks"]),
        _("独立链路未绑定指定的源表和聚类 Sink"),
    )
    resource = _resource(runtime, "LogClusteringSink", runtime.sink["name"])
    spec = resource["spec"]["clustering"]
    config = runtime.active_config
    require(
        spec["result"]["mode"] == "append"
        and matches(spec["result"]["result_table"], "ResultTable", config["clustered_rt"])
        and matches(spec["pattern_store"]["result_table"], "ResultTable", config["pattern_rt"]),
        _("聚类结果或模板输出与接管目标不一致"),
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


def check_task(runtime, *, adopting=False):
    params = {"task_id": runtime.bkfara_task_id}
    task = BkFaraApi.get_task(params.copy(), bk_tenant_id=runtime.bk_tenant_id)
    clustering = BkFaraApi.get_clustering(params.copy(), bk_tenant_id=runtime.bk_tenant_id)
    require(
        all(
            item.get("task_id", runtime.bkfara_task_id) == runtime.bkfara_task_id
            and all(
                str(item.get(field, runtime.index_set_id)) == str(runtime.index_set_id)
                for field in ("index_id", "index_set_id")
            )
            for item in (task, clustering)
        )
        and clustering["runtime_status"]["ready"] is True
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
        require(value is not None and (adopting or getattr(runtime, key) == value), _("聚类任务版本或绑定已变化"))
        if adopting:
            setattr(runtime, key, value)


def input_matches(resource, config):
    binding = resource["spec"]["clustering"]["binding"]
    return all(binding[key] == config[key] for key in ("input_mapping", "log_filter"))


def update_inputs(runtime, *, confirm=False):
    """重试先回读。只改当前 Sink 的输入映射和过滤条件，禁止重放整条链路。"""
    check_source(LogIndexSet.objects.get(index_set_id=runtime.index_set_id), runtime)
    check_task(runtime)
    resource, ready = read_sink(runtime)
    if input_matches(resource, runtime.pending_config):
        return ready
    if confirm:
        return False
    require(input_matches(resource, runtime.active_config), _("聚类输入已在数据平台变更，请核对后重试"))
    if not ready:
        return False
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
