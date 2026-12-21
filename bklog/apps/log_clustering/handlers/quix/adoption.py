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
from apps.log_clustering.handlers.dataflow.dataflow_handler import DataFlowHandler
from apps.log_clustering.handlers.quix.adapter import bkdata_label, build_clustering_config
from apps.log_clustering.handlers.quix.bkdata import check_source, check_task, input_matches, read_sink, require
from apps.log_clustering.handlers.quix.query import PATTERN_LOOKUP_GRACE
from apps.log_clustering.models import ClusteringConfig, LogClusteringOperation, LogClusteringRuntime
from apps.log_search.models import LogIndexSet, Scenario
from apps.utils.function import get_field_value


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
    # 仅独立清洗链路传入源表的 DataId，不占用自采的 bk_data_id。
    source_data_id: int | None = None

    def _local(self, *, lock=False):
        indexes = LogIndexSet.objects
        configs = ClusteringConfig.objects
        if lock:
            indexes = indexes.select_for_update()
            configs = configs.select_for_update()
        index = indexes.get(index_set_id=self.index_set_id)
        config = configs.get(index_set_id=self.index_set_id)
        require(
            config.access_finished
            and config.signature_enable
            and config.storage_type == StorageTypeEnum.ELASTICSEARCH.value
            and config.max_dist_list == "0.5"
            and not config.collector_config_id
            and config.clustered_rt
            and config.signature_pattern_rt
            and self.tenant
            and re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,63}", self.task_id)
            and all(
                re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*", rt)
                for rt in (self.source_rt, self.clustered_rt, self.pattern_rt)
            )
            and self.clustered_cluster_id > 0
            and self.pattern_cluster_id > 0
            and len(
                {self.source_rt, self.clustered_rt, self.pattern_rt, config.clustered_rt, config.signature_pattern_rt}
            )
            == 5,
            _("需提供独立且可回退的聚类表及有效的任务和集群"),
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
                "result_mode": "append",
                "clustered_rt": self.clustered_rt,
                "pattern_rt": self.pattern_rt,
            },
        )
        if self.source_data_id is not None:
            require(type(self.source_data_id) is int and self.source_data_id > 0, _("源 DataId 无效"))
            runtime.sink["source_data_id"] = self.source_data_id
            runtime.active_config["result_mode"] = "append_clustered_only"
        check_source(index, runtime)
        require(
            not LogClusteringOperation.objects.filter(
                index_set_id=self.index_set_id, status__in=ClusteringOperationStatusEnum.unfinished_statuses()
            ).exists(),
            _("存在未结束的聚类操作"),
        )
        return index, config, runtime

    def _routes(self, index, config):
        base = DataFlowHandler._build_clustered_route_base_params(index, config)
        routes = []
        for suffix, rt, cluster in (
            ("clustered", self.clustered_rt, self.clustered_cluster_id),
            ("pattern", self.pattern_rt, self.pattern_cluster_id),
        ):
            label = bkdata_label(self.index_set_id, suffix)
            route = {
                **base,
                "data_label": label,
                "table_id": f"{label}.__default__",
                "index_set": rt,
                "cluster_id": cluster,
                "storage_type": "elasticsearch",
            }
            if suffix == "clustered":
                route["query_alias_settings"] = [
                    {"field_name": QUIX_SIGNATURE_FIELD, "query_alias": alias} for alias in ("signature", "__dist_05")
                ]
            routes.append(route)
        return routes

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
        routes = self._routes(index, config)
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
        return runtime, {"revision": revision, "routes": routes}

    def preview(self):
        return self._check()[1]

    def stage(self, revision):
        """只注册隔离的两条路由，发布一半时仍由原链路查询。"""
        plan = self.preview()
        require(plan["revision"] == revision, _("接管信息已变化，请重新预检"))
        for route in plan["routes"]:
            TransferApi.create_or_update_log_router({**route, "no_request": True}, bk_tenant_id=self.tenant)

    def _verify_routes(self, runtime, routes):
        targets = {route["table_id"]: route for route in routes}
        items = TransferApi.get_result_table_storage_status(
            {"table_ids": list(targets), "no_request": True}, bk_tenant_id=self.tenant
        )["items"]
        require(len(items) == 2 and {item["table_id"] for item in items} == targets.keys(), _("聚类路由不完整"))
        for item in items:
            route = targets[item["table_id"]]
            require(not item.get("error") and item.get("data"), _("无法读取聚类路由"))
            table = item["data"]["result_table"]
            es = item["data"]["storage_configs"]["elasticsearch"]
            require(
                table["is_enable"]
                and not table["is_deleted"]
                and table["data_label"] == route["data_label"]
                and table["bk_tenant_id"] == self.tenant
                and int(table["bk_biz_id"]) == runtime.bk_biz_id
                and es["source_type"] == Scenario.BKDATA
                and es["index_set"] == route["index_set"]
                and int(es["storage_cluster_id"]) == route["cluster_id"]
                and not es.get("origin_table_id"),
                _("路由所属空间、目标表或集群不一致"),
            )

        self._verify_samples(runtime, routes[0]["data_label"], routes[1]["data_label"])

    def _verify_samples(self, runtime, clustered, patterns):
        start = int(time.time() * 1000) - 7 * 86400000

        def sample(label, columns, filters, limit, *, template=False):
            end = int(time.time() * 1000)
            if template:
                # 模板按签名覆盖，刷新时间可能晚于结果取样时刻。与页面保持同一查询上界。
                end += int(PATTERN_LOOKUP_GRACE.total_seconds() * 1000)
            fields = [{"field_name": key, "op": "eq", "value": values} for key, values in filters.items()]
            result = UnifyQueryApi.query_ts_raw(
                {
                    "bk_biz_id": runtime.bk_biz_id,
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
            signature = row.get(QUIX_SIGNATURE_FIELD) or row.get("signature")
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
                # 另用页面签名别名下钻，确认同一结果能被检索。
                match = sample(clustered, [QUIX_SIGNATURE_FIELD], {"signature": [signature]}, 1)[0]
                require((match.get(QUIX_SIGNATURE_FIELD) or match.get("signature")) == signature, _("签名下钻校验失败"))
                return
        require(False, _("聚类样例与模板的任务、签名或发布版本不匹配"))

    def activate(self, revision):
        runtime, plan = self._check()
        require(plan["revision"] == revision, _("接管信息已变化，请重新预检"))
        self._verify_routes(runtime, plan["routes"])
        with transaction.atomic():
            index, config, current = self._local(lock=True)
            require(
                current.sink == runtime.sink
                and current.bk_biz_id == runtime.bk_biz_id
                and self._routes(index, config) == plan["routes"],
                _("预检后索引集配置发生变化"),
            )
            runtime.save(force_insert=True)

    @transaction.atomic
    def rollback(self):
        """仅撤销查询接管，不停止任务，不用 V3 旧配置覆盖接管后的编辑。"""
        runtime = LogClusteringRuntime.objects.select_for_update().get(index_set_id=self.index_set_id)
        current = self._local(lock=True)[2]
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
        runtime.delete()
