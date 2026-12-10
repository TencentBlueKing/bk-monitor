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
import os
import time
from json import JSONDecodeError

from django.conf import settings
from django.utils import timezone

from apm.core.handlers.bk_data.constants import FlowStatus
from apm.core.handlers.bk_data.flow import ApmFlow
from apm.models import BkdataFlowConfig, TraceDataSource
from bkmonitor.dataflow.task.apm_tail_sampling import APMTailSamplingTask, TailSamplingFlinkNode
from constants.apm import TRACE_RESULT_TABLE_OPTION, FlowType, normalize_app_name
from core.drf_resource import api
from metadata.models import ClusterInfo, DataIdConfig, ESStorage, ResultTableOption
from metadata.models.data_link.constants import BKBASE_NAMESPACE_BK_LOG, DataLinkKind, DataLinkResourceStatus
from metadata.models.data_link.data_link import DataLink
from metadata.models.data_link.data_link_configs import ESStorageBindingConfig


class TailSamplingFlow(ApmFlow):
    """APM Trace 尾部采样 Flow。"""

    _NAME = "apmTailSamplingFlow"
    _FLOW = APMTailSamplingTask
    _FLOW_TYPE = FlowType.TAIL_SAMPLING.value
    # Flow入库的ES存储资源命名格式
    _BKDATA_ES_CLUSTER_NAME_FORMAT = "apm_storage_{cluster_name}"
    _BKDATA_ES_CLUSTER_ID_FORMAT = "apm_storage_id_{cluster_id}"
    _FLINK_CODE_FILENAME = os.path.join(settings.BASE_DIR, "apm/core/handlers/bk_data/tail_sampling_flink.java")
    # bkbase dataId直连方式接入用到的场景ID 为协商的固定值
    _BKDATA_CUSTOM_SCENARIO_ID = 47
    _STORAGE_REGISTRY_AREA_CODE = settings.APM_APP_BKDATA_STORAGE_REGISTRY_AREA_CODE
    # Flow 的命名空间对应 BKBase 项目名。
    _FLOW_NAMESPACE_FORMAT = "project_v3_{project_id}"
    # V4 尾部采样资源状态轮询参数。
    _V4_RESOURCE_WAIT_SECONDS = 500
    _V4_POLL_INTERVAL_SECONDS = 10
    # V4 Flow 通过该 annotation 启停："true" 期望停止，"false" 期望运行。
    _TASK_STOPPED_ANNOTATION = "task_stopped"

    def __init__(self, trace_datasource, config):
        super().__init__(trace_datasource.bk_biz_id, trace_datasource.app_name, trace_datasource.bk_data_id, config)

    @property
    def bkbase_project_id(self):
        return settings.APM_APP_BKDATA_TAIL_SAMPLING_PROJECT_ID

    @property
    def deploy_description(self):
        return f"APM应用: {self.app_name} 业务ID: {self.bk_biz_id}Trace数据源"

    @property
    def deploy_name(self):
        return f"bkapm_trace_{self.bk_biz_id}_{normalize_app_name(self.app_name)}"

    @property
    def cleans_description(self):
        return f"APM应用: {self.app_name} 业务ID: {self.bk_biz_id}尾部采样Trace清洗配置"

    @property
    def cleans_names(self):
        return "bkapm_tail"

    @property
    def cleans_fields(self):
        return [
            {
                "field_name": "span_id",
                "field_type": "string",
                "field_alias": "span id",
                "is_dimension": False,
                "field_index": 1,
            },
            {
                "field_name": "trace_id",
                "field_type": "string",
                "field_alias": "trace id",
                "is_dimension": False,
                "field_index": 2,
            },
            {
                "field_name": "span_info",
                "field_type": "text",
                "field_alias": "span info",
                "is_dimension": False,
                "field_index": 3,
            },
            {
                "field_name": "datetime",
                "field_type": "string",
                "field_alias": "datetime",
                "is_dimension": False,
                "field_index": 4,
            },
        ]

    @property
    def cleans_config(self):
        return {
            "extract": {
                "type": "fun",
                "method": "from_json",
                "result": "mid1",
                "label": "labele63a9a",
                "args": [],
                "next": {
                    "type": "branch",
                    "name": "",
                    "label": None,
                    "next": [
                        {
                            "type": "access",
                            "subtype": "access_obj",
                            "label": "label0732ee",
                            "key": "items",
                            "result": "items",
                            "default_type": "null",
                            "default_value": "",
                            "next": {
                                "type": "fun",
                                "label": "labelf7840e",
                                "result": "mid",
                                "args": [],
                                "method": "iterate",
                                "next": {
                                    "type": "branch",
                                    "name": "",
                                    "label": None,
                                    "next": [
                                        {
                                            "type": "assign",
                                            "subtype": "assign_obj",
                                            "label": "label817fa7",
                                            "assign": [
                                                {"type": "string", "assign_to": "span_id", "key": "span_id"},
                                                {"type": "string", "assign_to": "trace_id", "key": "trace_id"},
                                            ],
                                            "next": None,
                                        },
                                        {
                                            "type": "assign",
                                            "subtype": "assign_json",
                                            "label": "labela80eb4",
                                            "assign": [
                                                {"type": "text", "assign_to": "span_info", "key": "__all_keys__"}
                                            ],
                                            "next": None,
                                        },
                                    ],
                                },
                            },
                        },
                        {
                            "type": "assign",
                            "subtype": "assign_obj",
                            "label": "labelcfb6b8",
                            "assign": [{"type": "string", "assign_to": "datetime", "key": "datetime"}],
                            "next": None,
                        },
                    ],
                },
            },
            "conf": {
                "time_format": "yyyy-MM-dd HH:mm:ss",
                "timezone": 8,
                "time_field_name": "datetime",
                "output_field_name": "timestamp",
                "timestamp_len": 0,
                "encoding": "UTF-8",
            },
        }

    @property
    def cleans_table_id(self):
        return f"{self.cleans_names}_{normalize_app_name(self.app_name)}"[:50]

    @classmethod
    def get_deploy_params(cls, bk_biz_id, data_id, operator, name, deploy_description=None, extra_maintainers=None):
        """使用dataId互认方式接入数据源"""
        maintainers = ",".join(list(set([operator] + cls.bkbase_maintainer() + extra_maintainers or [])))

        return {
            "operator": operator,
            "bk_username": operator,
            "data_scenario": "custom",
            "data_scenario_id": cls._BKDATA_CUSTOM_SCENARIO_ID,
            "permission": "permission",
            "bk_biz_id": bk_biz_id,
            "description": deploy_description or name,
            "access_raw_data": {
                "tags": [],
                "raw_data_name": name,
                "maintainer": maintainers,
                "raw_data_alias": name,
                "data_source_tags": ["server"],
                "data_region": "inland",
                "data_source": "data_source",
                "data_encoding": "UTF-8",
                "sensitivity": "private",
                "description": deploy_description or name,
                "preassigned_data_id": data_id,
            },
        }

    def flow_instance(self):
        """
        获取尾部采样的ES存储信息 Flow中入库存储需要和应用绑定的APM存储一致
        """
        es_extra_data = {}
        instance = TraceDataSource.objects.get(bk_biz_id=self.bk_biz_id, app_name=self.app_name)

        # Step1: 获取应用的ES配置并对接入Bkbase
        # Res1: 获取Trace数据表名称
        es_extra_data["table_name"] = instance.result_table_id.replace(".", "_")
        self.logger.info(f"es_extra_data collect, table_name: {es_extra_data['table_name']}")

        storage = instance.storage
        if not storage:
            raise ValueError(f"trace datasource {self.bk_biz_id} {self.app_name} not found storage")

        # Res2: 获取过期时间
        es_extra_data["retention"] = storage.retention
        self.logger.info(f"es_extra_data collect, retention: {es_extra_data['retention']}")

        # Res3: 获取bkdata集群
        all_resources = api.bkdata.query_resource_list()
        cluster_info = ClusterInfo.objects.get(bk_tenant_id=self.bk_tenant_id, cluster_id=storage.storage_cluster_id)
        bkdata_cluster_name = self._BKDATA_ES_CLUSTER_NAME_FORMAT.format(cluster_name=cluster_info.cluster_name)
        bkdata_cluster_id = self._BKDATA_ES_CLUSTER_ID_FORMAT.format(cluster_id=cluster_info.cluster_id)

        if bkdata_cluster_id not in [i.get("resource_group_id") for i in all_resources]:
            self.logger.info(f"resource_set_id: {bkdata_cluster_id} not in resource list, start check if registry")

            # 获取集群冷热配置
            try:
                custom_options = json.loads(
                    cluster_info.consul_config.get("cluster_config", {}).get("custom_option", ""),
                )
                support_warm = custom_options.get("hot_warm_config", {}).get("is_enabled", False)
            except (JSONDecodeError, AttributeError) as e:
                self.logger.info(f"retrieve hot-warm config failed: {e} consul config: {cluster_info.consul_config}")
                support_warm = False

            params = {
                "bk_username": settings.APM_APP_BKDATA_OPERATOR,
                "bk_biz_id": self.bkdata_bk_biz_id,
                "resource_set_id": bkdata_cluster_id,
                "resource_set_name": bkdata_cluster_name,
                "geog_area_code": self._STORAGE_REGISTRY_AREA_CODE,
                "category": "es",
                "provider": "user",
                "purpose": "此集群由APM创建",
                "share": False,
                "admin": [settings.APM_APP_BKDATA_OPERATOR],
                "tag": [],
                "connection_info": {
                    "enable_auth": True,
                    "support_node_tag": support_warm,
                    "has_cold_nodes": False,
                    "host": cluster_info.domain_name,
                    "hot_node_num": 1,
                    "hot_save_days": 7,
                    "password": cluster_info.password,
                    "port": cluster_info.port,
                    "save_days": 30,
                    "transport": cluster_info.port,
                    "user": cluster_info.username,
                    "username": cluster_info.username,
                },
                "version": "1",
            }

            resource_info = api.bkdata.get_or_create_resource_set(params)
            if resource_info.get("resource_set_id"):
                if resource_info["resource_set_id"] != bkdata_cluster_id:
                    self.logger.info(
                        f"detected ES(host: {cluster_info.domain_name}) has been registered, "
                        f"will use the resource whose resource_set_id is {resource_info['resource_set_id']}"
                    )
                    bkdata_cluster_id = resource_info["resource_set_id"]
                    bkdata_cluster_name = resource_info["resource_set_name"]
                else:
                    self.logger.info(
                        f"register bkdata resource: {bkdata_cluster_id}({bkdata_cluster_name}) successfully"
                    )
            else:
                raise ValueError(f"[get_or_create_resource_set] response abnormal, response: {resource_info}")

        # 查看此资源是否已授权项目
        resource_info = api.bkdata.get_resource_set(resource_set_id=bkdata_cluster_id)
        auth_proj = [i.get("id") for i in resource_info.get("authorized_projects", [])]
        self.logger.info(f"bkdata resource: {bkdata_cluster_id}({bkdata_cluster_name}) auth proj: {auth_proj}")
        if self.bkbase_project_id not in auth_proj:
            self.logger.info(
                f"{self.bkbase_project_id} not in"
                f" resource: {bkdata_cluster_id}({bkdata_cluster_name}) auth proj, start to auth"
            )
            auth_proj_params = {
                "bk_username": settings.APM_APP_BKDATA_OPERATOR,
                "authorized_projects": auth_proj + [self.bkbase_project_id],
            }
            api.bkdata.update_resource_set({"resource_set_id": bkdata_cluster_id, **auth_proj_params})
            self.logger.info(f"{self.bkbase_project_id} <-------> {bkdata_cluster_id} auth successfully")

        es_extra_data["cluster_name"] = bkdata_cluster_id
        self.logger.info(f"es_extra_data collect, cluster_name: {es_extra_data['cluster_name']}")

        # Step2: 获取计算节点代码
        with open(self._FLINK_CODE_FILENAME, encoding="utf-8") as f:
            content = f.read()

        return super().flow_instance(es_extra_data=es_extra_data, flink_code=content)

    @property
    def flow_namespace(self) -> str:
        """返回 V4 Flow 所在的 BKBase 项目 namespace。"""
        if not self.bkbase_project_id:
            raise ValueError("APM_APP_BKDATA_TAIL_SAMPLING_PROJECT_ID is empty")
        return self._FLOW_NAMESPACE_FORMAT.format(project_id=self.bkbase_project_id)

    @property
    def bkbase_resource_tenant(self) -> str:
        """单租户使用 BKBase 默认租户，多租户使用应用所属租户。"""
        return self.bk_tenant_id if settings.ENABLE_MULTI_TENANT_MODE else "default"

    def start(self):
        """全局开关关闭时保留 V3，开启后统一使用 V4。"""
        if not settings.ENABLE_APM_TRACE_TAIL_SAMPLING_V4:
            return super().start()
        return self._start_v4()

    def _start_v4(self) -> None:
        """已有尾采只更新 Flow；首次开启才创建前置资源并切断直写链路。"""
        trace_datasource, direct_link = None, None
        if not self.flow.databus_clean_result_table_id:
            trace_datasource = TraceDataSource.objects.get(bk_biz_id=self.bk_biz_id, app_name=self.app_name)
            # 共享数据源多个应用共用 DataId，切断直写会影响共享池内所有应用。
            if trace_datasource.is_shared:
                self._raise_exc(
                    "shared trace datasource does not support tail sampling", FlowStatus.CONFIG_FLOW_FAILED.value
                )
            try:
                direct_link = self._get_direct_trace_datalink(trace_datasource)
            except ValueError as error:
                self._raise_exc(str(error), FlowStatus.CONFIG_FLOW_FAILED.value)
            # 没有 V4 直写链路（transfer 入库）时，走 V4 无链路可停、会与 transfer 双写，首次创建沿用 V3。
            if direct_link is None:
                self.logger.info("trace datasource has no bkbase v4 direct datalink, fallback to V3 tail sampling")
                return super().start()

        try:
            if trace_datasource is None:
                self._update_existing_v4_flow()
            else:
                self._create_v4_flow(trace_datasource, direct_link)
        except Exception as error:
            self._raise_exc(f"apply tail sampling V4 resources failed: {error}", FlowStatus.CONFIG_FLOW_FAILED.value)

        self._update_field(
            {
                "is_finished": True,
                "finished_time": timezone.now(),
                "last_process_time": timezone.now(),
                "status": FlowStatus.SUCCESS.value,
            }
        )

    def _update_existing_v4_flow(self) -> None:
        """从 BKBase 读取既有 Flow，更新采样参数后停启一次，让 Flink 作业按新参数重新提交。"""
        flow_namespace, flow_name, metadata, spec = self._get_existing_v4_flow()
        is_stopped = self._is_v4_flow_stopped(metadata)
        flink_node = next(node for node in spec["nodes"] if node["kind"] == "FlinkCodeNode")
        old_args = json.loads(flink_node["programming_args"])
        new_args = {**old_args, **self._v4_programming_args(old_args["input_table_id"], flink_node["output"])}
        # 内容不变时不提交：重复 apply 只会白白重启作业。
        if new_args == old_args and not is_stopped:
            self.logger.info(f"Flow({flow_namespace}/{flow_name}) sampling args unchanged, skip apply")
            return

        flink_node["programming_args"] = json.dumps(new_args, ensure_ascii=False, separators=(",", ":"))
        self._prepare_v4_flow_spec(spec, flow_name)

        # Flink 只在作业提交时读取 programming_args：运行中的 Flow 先带新参数停止，再启动以重新提交作业。
        if not is_stopped:
            self._apply_v4_resources([self._compose_flow_with_task_stopped(metadata, spec, stopped=True)])
        self._apply_v4_resources([self._compose_flow_with_task_stopped(metadata, spec, stopped=False)])

    @classmethod
    def should_sync_v4_es_storage(cls, bk_biz_id: int, app_name: str) -> bool:
        """V4 下已开启尾部采样（已记录 Flow 与清洗结果表）的应用，存储配置变更后需要对齐 Flow 的 ES 写入目标。"""
        if not settings.ENABLE_APM_TRACE_TAIL_SAMPLING_V4:
            return False
        return (
            BkdataFlowConfig.objects.filter(bk_biz_id=bk_biz_id, app_name=app_name, flow_type=cls._FLOW_TYPE)
            .exclude(flow_id__isnull=True)
            .exclude(flow_id="")
            .exclude(databus_clean_result_table_id__isnull=True)
            .exclude(databus_clean_result_table_id="")
            .exists()
        )

    def sync_v4_es_storage(self) -> tuple[str, str] | None:
        """将 Flow 的 ES 写入目标对齐到 Trace 结果表当前的存储集群，返回切换前、后的集群描述，无需切换时返回 None。

        metadata 切换存储集群时只切换结果表、索引与查询路由，Flow 的 ES 节点仍指向创建时的集群，需由 APM 同步。
        目标 ES 资源沿用 metadata 下发日志直写链路的规则：bklog 命名空间下与当前存储集群同名的资源。
        """
        # 存储页面改分片、副本等任一字段都会触发对齐：先比对集群，确需切换时才要求 Flow 可更新，避免误报失败。
        flow_namespace, flow_name, phase, metadata, spec = self._read_existing_v4_flow()
        es_node = next(node for node in spec["nodes"] if node["kind"] == "EsStorageNode")
        current_storage = es_node.get("storage") or {}
        es_storage, cluster = self._get_trace_es_storage()
        if self._is_v4_storage_on_cluster(current_storage, cluster):
            self.logger.info(
                f"Flow({flow_namespace}/{flow_name}) es storage {current_storage.get('name')} "
                f"already on cluster {cluster.cluster_id}, skip"
            )
            return None
        self._ensure_v4_flow_updatable(flow_namespace, flow_name, phase)

        target_storage = {
            "kind": DataLinkKind.ELASTICSEARCH.value,
            "tenant": self.bkbase_resource_tenant,
            "namespace": BKBASE_NAMESPACE_BK_LOG,
            "name": cluster.cluster_name,
        }
        # 目标资源不存在时 apply 会让 Flow 进入失败状态，先确认 BKBase 已注册该集群。
        target_spec = self._get_v4_es_resource_spec(target_storage)
        if not target_spec:
            raise ValueError(f"BKBase ES 资源({BKBASE_NAMESPACE_BK_LOG}/{cluster.cluster_name}) 不存在")

        es_node["storage"] = target_storage
        # 与 metadata 在新集群上创建的写别名一致。
        index_name = es_storage.table_id.replace(".", "_")
        es_node["write_alias"] = {
            "TimeBased": {"format": f"write_%Y%m%d_{index_name}", "timezone": es_storage.time_zone}
        }
        self._prepare_v4_flow_spec(spec, flow_name)
        # 下发前确定切换前后的集群描述，避免下发成功后查询异常被当作切换失败上报。
        before, after = self._describe_v4_es_storage(current_storage), self._describe_es_cluster(cluster)
        self.logger.info(
            f"Flow({flow_namespace}/{flow_name}) switch es storage "
            f"{current_storage.get('namespace')}/{current_storage.get('name')}({before}) -> "
            f"{BKBASE_NAMESPACE_BK_LOG}/{cluster.cluster_name}({after}, host: {target_spec.get('host')})"
        )

        # ES 节点只在作业提交时生效：运行中的 Flow 带新节点停启一次；已停止的 Flow 只更新配置，保持停止。
        self._apply_v4_resources([self._compose_flow_with_task_stopped(metadata, spec, stopped=True)])
        if not self._is_v4_flow_stopped(metadata):
            self._apply_v4_resources([self._compose_flow_with_task_stopped(metadata, spec, stopped=False)])
        return before, after

    @staticmethod
    def _describe_es_cluster(cluster: ClusterInfo) -> str:
        """集群描述：优先用页面展示的集群名称，附集群 ID 便于定位。"""
        return f"{cluster.display_name or cluster.cluster_name}({cluster.cluster_id})"

    def _describe_v4_es_storage(self, storage: dict) -> str:
        """将 Flow 的 ES 资源还原为监控侧集群描述，对应不上时返回 BKBase 资源名。"""
        name = storage.get("name") or ""
        clusters = ClusterInfo.objects.filter(cluster_type=ClusterInfo.TYPE_ES)
        cluster_id_prefix = self._BKDATA_ES_CLUSTER_ID_FORMAT.format(cluster_id="")
        cluster_id = name[len(cluster_id_prefix) :] if name.startswith(cluster_id_prefix) else ""
        if cluster_id.isdigit():
            # V3 迁移的 Flow 使用 APM 注册的 apm_storage_id_{集群 ID}
            cluster = clusters.filter(cluster_id=int(cluster_id)).first()
        else:
            # metadata 注册的资源与集群同名
            cluster = clusters.filter(bk_tenant_id=self.bk_tenant_id, cluster_name=name).first()
        if cluster:
            return self._describe_es_cluster(cluster)
        return f"{storage.get('namespace')}/{name}"

    def _get_existing_v4_flow(self) -> tuple[str, str, dict, dict]:
        """读取已有 V4 Flow，返回命名空间、名称及可重新下发的 metadata 与 spec 副本；Flow 非 Ok 时不允许更新。"""
        flow_namespace, flow_name, phase, metadata, spec = self._read_existing_v4_flow()
        self._ensure_v4_flow_updatable(flow_namespace, flow_name, phase)
        return flow_namespace, flow_name, metadata, spec

    def _read_existing_v4_flow(self) -> tuple[str, str, str | None, dict, dict]:
        """读取已有 V4 Flow，返回命名空间、名称、状态及可重新下发的 metadata 与 spec 副本，不校验状态。"""
        flow_name = self._v4_flow_name()
        flow_namespace = self._FLOW_NAMESPACE_FORMAT.format(project_id=self.flow.project_id)
        remote = api.bkdata.get_data_link(
            bk_tenant_id=self.bk_tenant_id,
            kind="flows",
            namespace=flow_namespace,
            name=flow_name,
        )
        phase = (remote.get("status") or {}).get("phase")
        metadata = {
            key: copy.deepcopy(remote["metadata"][key])
            for key in ("tenant", "namespace", "name", "labels", "annotations")
            if key in remote["metadata"]
        }
        return flow_namespace, flow_name, phase, metadata, copy.deepcopy(remote["spec"])

    @staticmethod
    def _ensure_v4_flow_updatable(flow_namespace: str, flow_name: str, phase: str | None) -> None:
        """Flow 调和中或失败时不重新下发，只在 Ok 状态下更新。"""
        if phase != DataLinkResourceStatus.OK.value:
            raise ValueError(f"已有 Flow({flow_namespace}/{flow_name}) 状态为 {phase}，暂不更新")

    def _is_v4_flow_stopped(self, metadata: dict) -> bool:
        return (metadata.get("annotations") or {}).get(self._TASK_STOPPED_ANNOTATION) == "true"

    @staticmethod
    def _prepare_v4_flow_spec(spec: dict, flow_name: str) -> None:
        """补齐重新下发 Flow 所需的 spec 字段。"""
        # BKBase 不保存 desired_status，启停只认 annotations.task_stopped。
        spec.pop("desired_status", None)
        # BKBase 当前版本 Flow alias 为空时，更新不会下发，需显式补非空 alias。
        if not spec.get("alias"):
            spec["alias"] = flow_name

    def _get_trace_es_storage(self) -> tuple[ESStorage, ClusterInfo]:
        """返回 Trace 结果表在 metadata 中的 ES 存储及其当前集群。"""
        trace_datasource = TraceDataSource.objects.get(bk_biz_id=self.bk_biz_id, app_name=self.app_name)
        es_storage = ESStorage.objects.get(bk_tenant_id=self.bk_tenant_id, table_id=trace_datasource.result_table_id)
        return es_storage, es_storage.storage_cluster

    def _is_v4_storage_on_cluster(self, storage: dict, cluster: ClusterInfo) -> bool:
        """判断 Flow 当前 ES 资源是否已指向该集群。

        先按命名判断：metadata 注册的资源与集群同名，V3 迁移的 Flow 使用 APM 注册的 apm_storage_id_{集群 ID}；
        平台迁移的直写资源命名可能不同，再比对 BKBase 资源地址，避免集群未变时误停启。
        读不到当前资源时无法确认是否同集群，直接报错，不贸然停启。
        """
        if storage.get("name") in (
            cluster.cluster_name,
            self._BKDATA_ES_CLUSTER_ID_FORMAT.format(cluster_id=cluster.cluster_id),
        ):
            return True

        storage_spec = self._get_v4_es_resource_spec(storage)
        if not storage_spec:
            raise ValueError(
                f"BKBase ES 资源({storage.get('namespace')}/{storage.get('name')}) 读取失败，"
                f"无法确认是否已在集群 {cluster.cluster_id}"
            )
        # BKBase 资源与 metadata 的端口类型可能不一致（字符串/整数），统一按字符串比对。
        return (storage_spec.get("host"), str(storage_spec.get("port"))) == (cluster.domain_name, str(cluster.port))

    def _get_v4_es_resource_spec(self, storage: dict) -> dict:
        """读取 BKBase ES 资源 spec，资源不存在或读取失败时返回空字典。"""
        if not storage.get("namespace") or not storage.get("name"):
            return {}
        try:
            remote = api.bkdata.get_data_link(
                bk_tenant_id=self.bk_tenant_id,
                kind=DataLinkKind.get_choice_value(DataLinkKind.ELASTICSEARCH.value),
                namespace=storage["namespace"],
                name=storage["name"],
            )
        except Exception as error:  # noqa
            self.logger.warning(f"get BKBase es resource {storage['namespace']}/{storage['name']} failed: {error}")
            return {}
        return (remote or {}).get("spec") or {}

    def _compose_flow_with_task_stopped(self, metadata: dict, spec: dict, stopped: bool) -> dict:
        """组装带启停 annotation 的 Flow 声明，不修改入参。"""
        flow_metadata = copy.deepcopy(metadata)
        flow_metadata["annotations"] = {
            **(flow_metadata.get("annotations") or {}),
            self._TASK_STOPPED_ANNOTATION: "true" if stopped else "false",
        }
        return {"kind": "Flow", "metadata": flow_metadata, "spec": copy.deepcopy(spec), "status": None}

    def _create_v4_flow(self, trace_datasource: TraceDataSource, direct_link: DataLink) -> None:
        """首次开启时声明五字段资源与 Flow，成功后停用原直写链路。"""
        source, source_configs = self._compose_v4_tail_source(trace_datasource)
        storage = self._resolve_v4_es_storage(trace_datasource, direct_link)
        flow_config = self.compose_v4_flow_config(source=source, storage=storage)
        self._apply_v4_resources([*source_configs, flow_config])

        # 切断直写成功后才记录新 Flow；若失败，下次仍重走可幂等的创建路径。
        self._disable_direct_trace_datalink(trace_datasource, direct_link)
        self._update_field(
            {
                "project_id": str(self.bkbase_project_id),
                "flow_id": flow_config["metadata"]["name"],
                "deploy_data_id": str(trace_datasource.bk_data_id),
                "databus_clean_id": source["name"],
                "databus_clean_result_table_id": source["result_table_id"],
                "databus_clean_config": source_configs[-1],
            }
        )

    def _compose_v4_tail_source(self, trace_datasource: TraceDataSource) -> tuple[dict, list[dict]]:
        """组装 V4 直写应用所需的五字段前置清洗资源。"""
        data_id_config = (
            DataIdConfig.objects.filter(
                bk_tenant_id=self.bk_tenant_id,
                namespace=BKBASE_NAMESPACE_BK_LOG,
                bk_data_id=trace_datasource.bk_data_id,
            )
            .exclude(name="")
            .order_by("-last_modify_time", "-id")
            .first()
        )
        if data_id_config is None:
            raise ValueError(f"Trace DataId({trace_datasource.bk_data_id}) 尚未注册到 {BKBASE_NAMESPACE_BK_LOG}")

        source_bk_biz_id = self.bk_biz_id
        name = f"bkapm_tail_{trace_datasource.bk_data_id}_tail_v4"
        result_table_id = f"{source_bk_biz_id}_{name}"
        maintainers = [self.application.create_user]
        labels = {"bk_biz_id": str(source_bk_biz_id)}

        # 资源元数据组装
        data_id_ref = {
            "kind": "DataId",
            "tenant": self.bkbase_resource_tenant,
            "namespace": data_id_config.namespace,
            "name": data_id_config.name,
        }
        kafka_ref = self._parse_resource_setting(self._v4_resource_setting("kafka_channel"), kind="KafkaChannel")
        result_table_ref = {
            "kind": "ResultTable",
            "tenant": data_id_ref["tenant"],
            "namespace": data_id_ref["namespace"],
            "name": name,
        }
        channel_binding_ref = {**result_table_ref, "kind": "ChannelBinding"}

        # 下发资源配置组装
        result_table_config = {
            "kind": "ResultTable",
            "metadata": {
                "tenant": result_table_ref["tenant"],
                "namespace": result_table_ref["namespace"],
                "name": result_table_ref["name"],
                "labels": labels,
                "annotations": {},
            },
            "spec": {
                "description": f"APM tail sampling input for data id {trace_datasource.bk_data_id}",
                "bizId": source_bk_biz_id,
                "alias": name,
                "region": None,
                "maintainers": maintainers,
                "dataType": "log",
                "predefinedResultTableId": None,
                "fields": self._tail_result_table_fields(),
                "sensitivity": "private",
            },
            "status": None,
        }
        channel_binding_config = {
            "kind": "ChannelBinding",
            "metadata": {
                "tenant": channel_binding_ref["tenant"],
                "namespace": channel_binding_ref["namespace"],
                "name": channel_binding_ref["name"],
                "labels": labels,
                "annotations": {},
            },
            "spec": {"data": result_table_ref, "channel": kafka_ref},
            "status": None,
        }
        databus_config = {
            "kind": "Databus",
            "metadata": {
                "tenant": data_id_ref["tenant"],
                "namespace": data_id_ref["namespace"],
                "name": name,
                "labels": labels,
                "annotations": {},
            },
            "spec": {
                "sources": [data_id_ref],
                "sinks": [channel_binding_ref],
                "transforms": [
                    {
                        "kind": "Clean",
                        "rules": self._tail_clean_rules(),
                        "filter_rules": "True",
                        "context_map": None,
                        "error_strategy": "drop",
                        "join": None,
                    }
                ],
                "subTaskNum": 1,
                "preferCluster": None,
                "maintainers": maintainers,
                "autoOffsetReset": "latest",
                "consumerGroup": f"bkmonitor_{name}_clean",
                "batch": None,
            },
            "status": None,
        }
        source = {**result_table_ref, "result_table_id": result_table_id}
        return source, [result_table_config, channel_binding_config, databus_config]

    @staticmethod
    def _v4_resource_setting(key: str) -> str:
        """读取全局配置 APM_TRACE_TAIL_SAMPLING_V4_RESOURCES 中的单项，缺失时返回空串。"""
        resources = settings.APM_TRACE_TAIL_SAMPLING_V4_RESOURCES or {}
        return str(resources.get(key) or "").strip()

    @staticmethod
    def _parse_resource_setting(value: str, kind: str) -> dict[str, str]:
        """解析全局配置中的 tenant/namespace/name BKBase 资源引用。"""
        parts = [part.strip() for part in value.split("/")]
        if len(parts) != 3 or not all(parts):
            raise ValueError(
                f"APM_TRACE_TAIL_SAMPLING_V4_RESOURCES 中 {kind} 必须配置为 tenant/namespace/name，实际为 {value!r}"
            )
        return {"kind": kind, "tenant": parts[0], "namespace": parts[1], "name": parts[2]}

    @staticmethod
    def _tail_result_table_fields() -> list[dict]:
        """返回尾部采样 Flink 输入 RT 的五字段定义。"""
        fields = [
            ("timestamp", "timestamp", "event timestamp", "timestamp"),
            ("span_id", "span id", "span id", "string"),
            ("trace_id", "trace id", "trace id", "string"),
            ("span_info", "span info", "original span json", "string"),
            ("datetime", "datetime", "original datetime", "string"),
        ]
        return [
            {
                "field_name": name,
                "field_alias": alias,
                "description": description,
                "field_type": field_type,
                "is_dimension": False,
                "field_index": index,
            }
            for index, (name, alias, description, field_type) in enumerate(fields)
        ]

    @staticmethod
    def _tail_clean_rules() -> list[dict]:
        """返回将 Trace 原始数据转换为五字段 RT 的清洗规则。"""
        return [
            {
                "input_id": "__raw_data",
                "output_id": "mid1",
                "operator": {"type": "json_de", "error_strategy": "drop"},
            },
            {
                "input_id": "mid1",
                "output_id": "items",
                "operator": {
                    "type": "get",
                    "key_index": [{"type": "key", "value": "items"}],
                    "missing_strategy": None,
                },
            },
            {"input_id": "items", "output_id": "mid", "operator": {"type": "iter"}},
            *[
                {
                    "input_id": "mid",
                    "output_id": field_name,
                    "operator": {
                        "type": "assign",
                        "key_index": key_index,
                        "input_type": input_type,
                        "output_type": "string",
                        "alias": alias,
                        "is_dimension": False,
                        "is_time_field": False,
                    },
                }
                for field_name, key_index, input_type, alias in (
                    ("span_id", "span_id", "string", "span id"),
                    ("trace_id", "trace_id", "string", "trace id"),
                    ("span_info", None, "text", "span info"),
                )
            ],
            {
                "input_id": "mid1",
                "output_id": "datetime",
                "operator": {
                    "type": "assign",
                    "key_index": "datetime",
                    "input_type": "string",
                    "output_type": "string",
                    "alias": "datetime",
                    "is_dimension": False,
                    "is_time_field": True,
                    "time_format": {"format": "%Y-%m-%d %H:%M:%S", "zone": 8},
                },
            },
        ]

    def _resolve_v4_es_storage(self, trace_datasource: TraceDataSource, direct_link: DataLink) -> dict:
        """以直写链路的 ES 绑定为准，确定 Flow 写入的 ES 资源、写别名与文档 ID 字段。

        平台迁移的链路在 BKBase 中注册的 ES 资源名可能与监控 ClusterInfo.cluster_name 不同，
        不能按监控侧配置推算，否则 Flow 会写到错误的 ES 资源。
        写入的索引由监控 metadata 按 ESStorage.index_settings 创建，保留天数和副本数取监控侧配置。
        """
        storage = trace_datasource.storage
        if storage is None:
            raise ValueError(f"trace datasource {self.bk_biz_id} {self.app_name} not found storage")

        binding = ESStorageBindingConfig.objects.filter(
            bk_tenant_id=self.bk_tenant_id,
            namespace=direct_link.namespace,
            data_link_name=direct_link.data_link_name,
        ).first()
        if binding is None:
            raise ValueError(f"直写链路({direct_link.data_link_name}) 未找到 ES 存储绑定")

        remote_binding = api.bkdata.get_data_link(
            bk_tenant_id=self.bk_tenant_id,
            kind=DataLinkKind.get_choice_value(binding.kind),
            namespace=binding.namespace,
            name=binding.name,
        )
        binding_spec = remote_binding.get("spec") or {}
        es_storage_ref = binding_spec.get("storage") or {}
        write_alias = binding_spec.get("write_alias")
        if not es_storage_ref.get("name") or not write_alias:
            raise ValueError(f"直写 ES 绑定({binding.namespace}/{binding.name}) 缺少 storage 或 write_alias")

        return {
            "storage": {key: es_storage_ref[key] for key in ("kind", "tenant", "namespace", "name")},
            "write_alias": write_alias,
            # 文档 ID 字段与直写一致，切换重叠期两条链路写同一 span 时按同一 _id 覆盖而不是重复。
            "unique_field_list": list(
                binding_spec.get("unique_field_list")
                or TRACE_RESULT_TABLE_OPTION[ResultTableOption.OPTION_ES_DOCUMENT_ID]
            ),
            "retention": storage.retention,
            # 与应用配置页的副本数一致（落在 ESStorage.index_settings）。
            "replicas": int(
                json.loads(storage.index_settings or "{}").get(
                    "number_of_replicas", settings.APM_APP_DEFAULT_ES_REPLICAS
                )
            ),
        }

    def _v4_programming_args(self, input_table_id: str, output_table_id: str) -> dict:
        """生成新建和更新 Flow 共用的尾采参数。"""
        return {
            "input_table_id": input_table_id,
            "output_table_id": output_table_id,
            "trace_session_gap_min": self.config.get(
                "tail_trace_session_gap_min", TailSamplingFlinkNode._TRACE_GAP_MIN
            ),
            "trace_mark_timeout_min": self.config.get(
                "tail_trace_mark_timeout", TailSamplingFlinkNode._TRACE_TIMEOUT_MIN
            ),
            "sampling_conditions": self.config.get("tail_conditions") or [],
            "max_span_count": TailSamplingFlinkNode._MAX_SPAN_COUNT,
            "random_sampling_ratio": self.config.get("tail_percentage", TailSamplingFlinkNode._SAMPLING_RATIO),
        }

    def compose_v4_flow_config(self, source: dict, storage: dict) -> dict:
        """组装尾部采样 V4 Flow 的声明配置。"""
        # 为空时传 None，由 BKBase 选择默认计算集群。
        stream_cluster = self._v4_resource_setting("stream_cluster") or None
        input_table_id = source["result_table_id"]
        output_table_id = f"{input_table_id}_output"
        source_node_name = f"stream_source_{self.data_id}_tail_v4"
        flink_node_name = "tail_sampling"
        with open(self._FLINK_CODE_FILENAME, encoding="utf-8") as flink_file:
            flink_code = flink_file.read().strip()

        programming_args = self._v4_programming_args(input_table_id, output_table_id)
        flow_name = self._v4_flow_name()
        flink_instance = TailSamplingFlinkNode(
            source_rt_id=input_table_id,
            flink_code=flink_code,
            name=flink_node_name,
        )
        output_fields = [
            {
                "field_name": field.field_name,
                "field_alias": field.field_alias,
                "description": "",
                "field_type": field.field_type,
                "is_dimension": False,
                "field_index": index,
            }
            for index, field in enumerate(flink_instance.output_fields)
        ]
        return {
            "kind": "Flow",
            "metadata": {
                "tenant": source["tenant"],
                "namespace": self.flow_namespace,
                "name": flow_name,
                "labels": {},
                "annotations": {self._TASK_STOPPED_ANNOTATION: "false"},
            },
            "spec": {
                "nodes": [
                    {
                        "kind": "StreamSourceNode",
                        "name": source_node_name,
                        "data": {
                            "kind": "ResultTable",
                            "tenant": source["tenant"],
                            "namespace": source["namespace"],
                            "name": source["name"],
                        },
                    },
                    {
                        "kind": "FlinkCodeNode",
                        "name": flink_node_name,
                        "inputs": [source_node_name],
                        "programming_args": json.dumps(programming_args, ensure_ascii=False, separators=(",", ":")),
                        "code": flink_code,
                        "dt_event_time_field": "",
                        "output": output_table_id,
                        "output_fields": output_fields,
                        "data": None,
                    },
                    {
                        "kind": "EsStorageNode",
                        "name": f"elastic_storage_{self.data_id}_tail_v4",
                        "input": flink_node_name,
                        "storage": copy.deepcopy(storage["storage"]),
                        "write_alias": copy.deepcopy(storage["write_alias"]),
                        "expires": f"{storage['retention']}d",
                        "replicas": storage["replicas"],
                        "unique_field_list": list(storage["unique_field_list"]),
                        "analyzed_fields": [],
                        "doc_value_fields": ["dtEventTimeStamp", "timestamp"],
                        "json_field_list": ["status", "events", "links", "attributes", "resource"],
                        "flattened_fields": [],
                        "tokenizers": None,
                        "data": None,
                    },
                ],
                "operation_config": {
                    "start_position": "continue",
                    "stream_sql_deploy_config": {
                        "cluster": stream_cluster,
                        "deploy_mode": None,
                        "deploy_config": None,
                    },
                    "batch_sql_deploy_config": None,
                },
                "maintainers": [self.application.create_user],
                # BKBase 当前版本 alias 为空的 Flow 后续更新不会下发，创建时即指定非空 alias。
                "alias": flow_name,
            },
            "status": None,
        }

    def _v4_flow_name(self) -> str:
        """复用迁移 Flow 名称，或按 Data ID 生成新 Flow 名称。"""
        if self.flow.flow_id:
            flow_id = str(self.flow.flow_id)
            return f"flow_v3_{flow_id}" if flow_id.isdigit() else flow_id
        return f"bkapm_tail_sampling_{self.data_id}_tail_v4"

    def _apply_v4_resources(self, configs: list[dict]) -> None:
        """一次声明全部资源，并等待本次声明的资源全部 Ok。"""
        api.bkdata.apply_data_link(bk_tenant_id=self.bk_tenant_id, config=configs)
        for config in configs:
            self._wait_resource_ok(DataLinkKind.get_choice_value(config["kind"]), config["metadata"])

    def _wait_resource_ok(self, kind: str, resource: dict) -> None:
        """轮询本次声明的 BKBase 资源，直到 Ok、失败或超时。"""
        deadline = time.monotonic() + self._V4_RESOURCE_WAIT_SECONDS
        while True:
            remote = api.bkdata.get_data_link(
                bk_tenant_id=self.bk_tenant_id,
                kind=kind,
                namespace=resource["namespace"],
                name=resource["name"],
            )
            status = remote.get("status") or {}
            phase = status.get("phase")
            message = status.get("message") or ""
            if phase == DataLinkResourceStatus.OK.value:
                return
            if phase in {DataLinkResourceStatus.FAILED.value, DataLinkResourceStatus.TERMINATED.value}:
                raise ValueError(
                    f"BKBase {kind}/{resource['namespace']}/{resource['name']} phase={phase}, message={message}"
                )
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"wait BKBase {kind}/{resource['namespace']}/{resource['name']} timeout, "
                    f"phase={phase}, message={message}"
                )
            time.sleep(self._V4_POLL_INTERVAL_SECONDS)

    def _get_direct_trace_datalink(self, trace_datasource: TraceDataSource) -> DataLink | None:
        """以 metadata 为准，返回正在直写该 Trace RT 的 BK_LOG DataLink。

        平台批量迁移到 V4 的应用，APM 侧 bkdata_datalink_config 与 RT option 可能未同步，
        因此不依赖这些标记，只看 metadata 中实际存在的直写链路。
        """
        direct_links = [
            data_link
            for data_link in DataLink.objects.filter(
                bk_tenant_id=self.bk_tenant_id,
                data_link_strategy=DataLink.BK_LOG,
                bk_data_id=trace_datasource.bk_data_id,
            )
            if trace_datasource.result_table_id in (data_link.table_ids or [])
        ]
        if len(direct_links) > 1:
            raise ValueError(
                f"Trace DataId({trace_datasource.bk_data_id}) 匹配到多个直写 DataLink: "
                f"{[data_link.data_link_name for data_link in direct_links]}"
            )
        return direct_links[0] if direct_links else None

    def _disable_direct_trace_datalink(self, trace_datasource: TraceDataSource, direct_link: DataLink) -> None:
        """新资源全部 Ok 后停用直写 ES DataLink，并标记 RT 不再走日志 V4 直写。"""
        value, value_type = ResultTableOption._parse_value(False)
        ResultTableOption.objects.update_or_create(
            bk_tenant_id=self.bk_tenant_id,
            table_id=trace_datasource.result_table_id,
            name=ResultTableOption.OPTION_ENABLE_V4_LOG_DATA_LINK,
            defaults={
                "value": value,
                "value_type": value_type,
                "creator": self.application.create_user if self.application else self.bkbase_operator,
            },
        )
        direct_link.delete_data_link()
