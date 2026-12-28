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

import hashlib
import json
import re
import time
from dataclasses import dataclass

from django.conf import settings
from django.db import transaction
from django.utils.translation import gettext as _

from apps.api import BkFaraApi, TransferApi, UnifyQueryApi
from apps.log_clustering.constants import (
    QUIX_SIGNATURE_FIELD,
    ClusteringOperationStatusEnum,
    ClusteringRuntimePhaseEnum,
    StorageTypeEnum,
)
from apps.log_clustering.exceptions import QuixClusteringParamsInvalidException
from apps.log_clustering.handlers.dataflow.dataflow_handler import DataFlowHandler
from apps.log_clustering.handlers.quix.adapter import bkdata_pattern_label, build_clustering_config
from apps.log_clustering.handlers.quix.bkdata import check_source, check_task, input_matches, read_sink, require
from apps.log_clustering.handlers.quix.query import PATTERN_LOOKUP_GRACE
from apps.log_clustering.models import ClusteringConfig, LogClusteringOperation, LogClusteringRuntime
from apps.log_search.handlers.index_set import BaseIndexSetHandler
from apps.log_search.models import LogIndexSet, Scenario
from apps.utils.function import get_field_value
from bkm_space.utils import space_uid_to_bk_biz_id


# 路由先写入 Metadata，再传播至 UQ。只重试只读核验，不重复发布。
SAMPLE_RETRY_DELAYS = (1, 2, 4)


def _fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _business_state(config):
    return _fingerprint(
        [
            config.pk,
            config.bk_biz_id,
            config.group_fields,
            config.regex_template_id,
            config.regex_rule_type,
            config.predict_flow_id,
            config.log_count_aggregation_flow_id,
            config.clustered_rt,
            config.signature_pattern_rt,
            config.clustering_fields,
            config.filter_rules,
            DataFlowHandler.get_clustering_training_params(config),
        ]
    )


def _target(route):
    return {"index_set": route["index_set"], "cluster_id": route["cluster_id"]}


def route_biz_id(space_uid: str) -> int:
    # Metadata 路由与 UnifyQuery 按源索引集空间解析业务 ID（非 BKCC 空间为负数，跨业务引用空间为空间业务 ID）。
    biz_id = space_uid_to_bk_biz_id(space_uid)
    require(biz_id != 0, _("无法解析索引集所属空间业务"))
    return biz_id


def adoption_routes(index, config, runtime):
    """重新同步和接管共用结果表身份、字段别名及模板目标。"""
    require(
        config.clustered_rt == runtime.sink["legacy_route"]["index_set"]
        and index.space_uid == runtime.sink["space_uid"],
        _("接管后的原聚类表或所属空间发生变化"),
    )
    result = DataFlowHandler._build_clustered_es_route_params(index, config, runtime)
    label = bkdata_pattern_label(index.index_set_id)
    pattern = {
        **DataFlowHandler._build_clustered_route_base_params(index, config),
        "data_label": label,
        "table_id": f"{label}.__default__",
        "index_set": runtime.active_config["pattern_rt"],
        "cluster_id": runtime.sink["pattern_cluster_id"],
        "storage_type": "elasticsearch",
    }
    return [result, pattern]


def _read_target(route, tenant, biz_id):
    items = TransferApi.get_result_table_storage_status(
        {"table_ids": [route["table_id"]], "no_request": True}, bk_tenant_id=tenant
    )["items"]
    require(
        len(items) == 1
        and items[0]["table_id"] == route["table_id"]
        and not items[0].get("error")
        and items[0].get("data"),
        _("无法读取聚类路由"),
    )
    data = items[0]["data"]
    table = data["result_table"]
    es = data["storage_configs"]["elasticsearch"]
    require(
        table["is_enable"]
        and not table["is_deleted"]
        and table["data_label"] == route["data_label"]
        and table["bk_tenant_id"] == tenant
        and int(table["bk_biz_id"]) == biz_id
        and es["source_type"] == Scenario.BKDATA
        and int(es["storage_cluster_id"]) > 0
        and not es.get("origin_table_id"),
        _("路由归属、状态或存储配置不一致"),
    )
    return {"index_set": es["index_set"], "cluster_id": int(es["storage_cluster_id"])}


def publish_route(route, tenant, biz_id):
    params = DataFlowHandler._bulk_route_params(route)
    TransferApi.bulk_create_or_update_log_router({**params, "no_request": True}, bk_tenant_id=tenant)
    require(_read_target(route, tenant, biz_id) == _target(route), _("聚类路由目标表或集群不一致"))


@dataclass(frozen=True)
class BKDataAdoption:
    """仅供后台运维使用。先 preview，确认后 stage，路由传播后 activate。全程保留原 V3 配置。"""

    index_set_id: int
    tenant: str
    source_rt: str
    task_id: str
    namespace: str
    databus: str
    sink: str
    clustered_rt: str
    pattern_rt: str
    clustered_cluster_id: int
    pattern_cluster_id: int
    # 旧调用按 DataId 推断模式。以 ResultTable 为源的独立链路可显式指定 append_clustered_only。
    source_data_id: int | None = None
    result_mode: str | None = None

    def _local(self, *, lock=False):
        indexes = LogIndexSet.objects
        configs = ClusteringConfig.objects
        if lock:
            indexes = indexes.select_for_update()
            configs = configs.select_for_update()
        index = indexes.get(index_set_id=self.index_set_id)
        config = configs.get(index_set_id=self.index_set_id)
        tables = [self.source_rt, self.clustered_rt, self.pattern_rt, config.clustered_rt]
        if config.signature_pattern_rt:
            tables.append(config.signature_pattern_rt)
        require(
            config.access_finished
            and config.signature_enable
            and config.storage_type == StorageTypeEnum.ELASTICSEARCH.value
            and config.max_dist_list == "0.5"
            and not config.collector_config_id
            and config.clustered_rt
            and self.tenant
            and re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,63}", self.task_id)
            and all(
                re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*", rt)
                for rt in (self.source_rt, self.clustered_rt, self.pattern_rt)
            )
            and self.clustered_cluster_id > 0
            and self.pattern_cluster_id > 0
            and len(set(tables)) == len(tables),
            _("需提供独立且可回退的聚类表及有效的任务和集群"),
        )
        mode = self.result_mode
        if mode is None:
            mode = "append_clustered_only" if self.source_data_id is not None else "append"
        require(
            mode == "append_clustered_only" or (mode == "append" and self.source_data_id is None),
            _("聚类输出模式与源 DataId 不匹配"),
        )
        runtime = LogClusteringRuntime(
            index_set_id=self.index_set_id,
            bk_biz_id=config.bk_biz_id,
            bk_tenant_id=self.tenant,
            source_type=Scenario.BKDATA,
            table_id=self.source_rt,
            bkfara_task_id=self.task_id,
            phase=ClusteringRuntimePhaseEnum.RUNNING.value,
            sink={
                "namespace": self.namespace,
                "name": self.sink,
                "databus": self.databus,
                "space_uid": index.space_uid,
                "clustered_cluster_id": self.clustered_cluster_id,
                "pattern_cluster_id": self.pattern_cluster_id,
                "original": _business_state(config),
            },
            active_config={
                **build_clustering_config(config.clustering_fields, config.filter_rules or []),
                "result_mode": mode,
                "clustered_rt": self.clustered_rt,
                "pattern_rt": self.pattern_rt,
            },
        )
        if self.source_data_id is not None:
            require(type(self.source_data_id) is int and self.source_data_id > 0, _("源 DataId 无效"))
            runtime.sink["source_data_id"] = self.source_data_id
        check_source(index, runtime)
        require(
            not LogClusteringOperation.objects.filter(
                index_set_id=self.index_set_id, status__in=ClusteringOperationStatusEnum.unfinished_statuses()
            ).exists(),
            _("存在未结束的聚类操作"),
        )
        return index, config, runtime

    def _check(self):
        index, config, runtime = self._local()
        require(
            not LogClusteringRuntime.objects.filter(index_set_id=self.index_set_id).exists(), _("索引集已有运行绑定")
        )
        require(check_task(runtime, adopting=True), _("无法确认聚类任务已就绪，请稍后重试"))
        resource, ready = read_sink(runtime)
        require(ready and input_matches(resource, runtime.active_config), _("聚类链路未就绪或输入与页面不一致"))
        params = BkFaraApi.get_task_parameters({"task_id": self.task_id})
        actual = params["training"]["parameters"]
        require(
            params["control_version"] == runtime.control_version
            and all(actual.get(k) == v for k, v in DataFlowHandler.get_clustering_training_params(config).items()),
            _("模型配置或控制版本与现有任务不一致"),
        )
        biz_id = route_biz_id(index.space_uid)
        legacy = {
            **DataFlowHandler._build_clustered_route_base_params(index, config),
            "table_id": BaseIndexSetHandler.get_rt_id(index.index_set_id, config.clustered_rt),
        }
        original = _read_target(legacy, self.tenant, biz_id)
        require(original["index_set"] == config.clustered_rt, _("当前聚类路由未指向原结果表"))
        require(config.options is None or isinstance(config.options, dict), _("原聚类配置无法保存回退信息"))
        runtime.sink["legacy_route"] = original
        routes = adoption_routes(index, config, runtime)
        revision = _fingerprint(
            [
                runtime.sink,
                runtime.active_config,
                runtime.generation,
                runtime.input_revision,
                runtime.control_version,
                runtime.kafka_binding,
                self.task_id,
                self.tenant,
                self.source_rt,
                routes,
            ]
        )
        return runtime, {"revision": revision, "routes": routes, "legacy_route": original}

    def preview(self):
        return self._check()[1]

    def _locked_config(self, runtime, plan):
        index, config, current = self._local(lock=True)
        current.sink["legacy_route"] = plan["legacy_route"]
        require(
            not LogClusteringRuntime.objects.select_for_update().filter(index_set_id=self.index_set_id).exists()
            and current.sink == runtime.sink
            and current.bk_biz_id == runtime.bk_biz_id
            and adoption_routes(index, config, current) == plan["routes"],
            _("预检后索引集配置或绑定发生变化"),
        )
        biz_id = route_biz_id(index.space_uid)
        require(
            _read_target(plan["routes"][0], self.tenant, biz_id) == plan["legacy_route"],
            _("原聚类路由已变化，请重新预检"),
        )
        return index, config

    def stage(self, revision):
        """只发布隔离模板路由。提前保存原集群，进程中断后可按已提交的绑定重新同步。"""
        runtime, plan = self._check()
        require(plan["revision"] == revision, _("接管信息已变化，请重新预检"))
        with transaction.atomic(durable=True):
            index, config = self._locked_config(runtime, plan)
            config.options = {**(config.options or {}), "bkdata_legacy_route": plan["legacy_route"]}
            config.save(update_fields=["options"])
            publish_route(plan["routes"][1], self.tenant, route_biz_id(index.space_uid))

    def _wait_for_samples(self, runtime, biz_id, clustered, patterns):
        for delay in SAMPLE_RETRY_DELAYS:
            try:
                return self._verify_samples(runtime, biz_id, clustered, patterns)
            except QuixClusteringParamsInvalidException:
                time.sleep(delay)
        self._verify_samples(runtime, biz_id, clustered, patterns)

    def _verify_samples(self, runtime, biz_id, clustered, patterns):
        start = int(time.time() * 1000) - 7 * 86400000

        def sample(label, columns, filters, limit, *, template=False):
            end = int(time.time() * 1000)
            if template:
                # 模板按签名覆盖，刷新时间可能晚于结果取样时刻。与页面保持同一查询上界。
                end += int(PATTERN_LOOKUP_GRACE.total_seconds() * 1000)
            fields = [{"field_name": key, "op": "eq", "value": values} for key, values in filters.items()]
            result = UnifyQueryApi.query_ts_raw(
                {
                    "bk_biz_id": biz_id,
                    "start_time": str(start),
                    "end_time": str(end),
                    "limit": limit,
                    "order_by": ["-dtEventTimeStamp"],
                    "allow_partial_es_results": False,
                    "query_list": [
                        {
                            "reference_name": "a",
                            "data_source": settings.UNIFY_QUERY_DATA_SOURCE,
                            "table_id": label,
                            "field_name": "*",
                            "keep_columns": columns,
                            **({"collapse": {"field": "signature"}} if template else {}),
                            "conditions": {"field_list": fields, "condition_list": ["and"] * max(0, len(fields) - 1)},
                        }
                    ],
                },
                bk_tenant_id=self.tenant,
            )
            require(
                not (result.get("status") or {}).get("code") and not result.get("is_partial") and result.get("list"),
                _("聚类路由尚未返回可核对的样本"),
            )
            return result["list"]

        log_field = runtime.active_config["input_mapping"]["log"]
        revision_field = "__log_cluster_publish_revision"
        rows = sample(clustered, [QUIX_SIGNATURE_FIELD, revision_field, log_field], {}, 64)
        # 旧 append 链路的结果可能没有发布版本，此时仍要求模板提供匹配的 generation。
        legacy = runtime.active_config["result_mode"] == "append" and all(revision_field not in row for row in rows)
        revisions = {}
        for row in rows:
            # 旧路由也可能返回 signature，不能把 V3 的读别名当作 V4 已传播。
            signature = row.get(QUIX_SIGNATURE_FIELD)
            revision = str(row.get(revision_field))
            if (
                isinstance(signature, str)
                and signature.strip()
                and signature != "UNFORMATED"
                and get_field_value(row, log_field)
                and (legacy or re.fullmatch(r"[1-9][0-9]*", revision))
            ):
                revisions.setdefault(signature, set()).add(revision)
        require(revisions, _("聚类结果缺少可核对的签名、日志或发布版本"))
        # generation 由任务与 Sink 的绑定校验。ES 模板使用 publish_revision 标记模型版本。
        columns = ["pattern", "task_id", "publish_revision", "signature", "index_set_id"]
        if legacy:
            columns.append("generation")
        docs = sample(
            patterns,
            columns,
            {"index_set_id": [str(self.index_set_id)], "signature": list(revisions)},
            len(revisions),
            template=True,
        )
        for doc in docs:
            signature = doc.get("signature")
            if signature not in revisions:
                continue
            if legacy:
                version_matches = "publish_revision" not in doc and str(doc.get("generation")) == str(
                    runtime.generation
                )
            else:
                version_matches = str(doc.get("publish_revision")) in revisions[signature]
            if (
                str(doc.get("index_set_id")) == str(self.index_set_id)
                and doc.get("task_id") == self.task_id
                and isinstance(doc.get("pattern"), str)
                and doc["pattern"].strip()
                and version_matches
            ):
                # 页面与旧告警分别使用这两个别名，两种过滤都必须命中同一物理签名。
                for alias in ("signature", "__dist_05"):
                    match = sample(clustered, [QUIX_SIGNATURE_FIELD], {alias: [signature]}, 1)[0]
                    require(
                        (match.get(QUIX_SIGNATURE_FIELD) or match.get("signature")) == signature, _("签名下钻校验失败")
                    )
                return
        require(False, _("聚类样例与模板的任务、签名或发布版本不匹配"))

    def _switch(self, runtime, biz_id, target, previous, *, patterns=None):
        # Metadata 和本地库没有共同事务。写超时也可能已生效，必须补偿并回读。
        try:
            publish_route(target, self.tenant, biz_id)
            if patterns:
                self._wait_for_samples(runtime, biz_id, target["data_label"], patterns["data_label"])
        except Exception:
            try:
                publish_route(previous, self.tenant, biz_id)
            except Exception as error:
                raise RuntimeError(_("聚类路由补偿未确认，请按当前运行绑定重新同步路由")) from error
            raise

    def activate(self, revision):
        runtime, plan = self._check()
        require(plan["revision"] == revision, _("接管信息已变化，请重新预检"))
        result, pattern = plan["routes"]
        with transaction.atomic(durable=True):
            index, config = self._locked_config(runtime, plan)
            biz_id = route_biz_id(index.space_uid)
            require((config.options or {}).get("bkdata_legacy_route") == plan["legacy_route"], _("请重新准备接管"))
            require(_read_target(pattern, self.tenant, biz_id) == _target(pattern), _("模板路由目标已变化"))
            legacy = DataFlowHandler._build_clustered_es_route_params(index, config)
            runtime.save(force_insert=True)
            self._switch(runtime, biz_id, result, legacy, patterns=pattern)

    @transaction.atomic(durable=True)
    def rollback(self):
        """恢复原结果路由，不停止任务，不用 V3 旧配置覆盖接管后的编辑。"""
        index, config, current = self._local(lock=True)
        runtime = LogClusteringRuntime.objects.select_for_update().get(index_set_id=self.index_set_id)
        current.sink["legacy_route"] = (config.options or {}).get("bkdata_legacy_route")
        require(
            runtime.is_bkdata
            and runtime.bk_tenant_id == self.tenant
            and runtime.table_id == self.source_rt
            and runtime.bkfara_task_id == self.task_id
            and runtime.sink == current.sink
            and runtime.phase == ClusteringRuntimePhaseEnum.RUNNING.value
            and not runtime.pending_config
            and runtime.active_config == current.active_config,
            _("运行绑定或配置已变化，请核对后再回退"),
        )
        biz_id = route_biz_id(index.space_uid)
        result, _pattern = adoption_routes(index, config, runtime)
        legacy = DataFlowHandler._build_clustered_es_route_params(index, config)
        require(
            _read_target(result, self.tenant, biz_id) in (_target(result), _target(legacy)),
            _("聚类路由已被其他配置修改"),
        )
        runtime.delete()
        self._switch(runtime, biz_id, legacy, result)
