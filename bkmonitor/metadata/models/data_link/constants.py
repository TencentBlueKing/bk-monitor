"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from enum import Enum


class DataLinkNameScene(Enum):
    """BKBase 资源命名场景；短码用于资源名，调用方使用有业务含义的枚举成员。"""

    # bkm_ + 场景 + _ + 最长 19 位来源 ID + _ + 12 位随机串，总长不超过 40。
    METRIC_DORIS_RAW = "mdr"
    METRIC_DORIS_AGGREGATE = "mda"
    DATA_ID = "did"  # 已有 DataId 注册
    STANDARD_V2_TIME_SERIES = "ts"  # 标准 V2 时序
    UPTIMECHECK = "up"  # 共享拨测
    STANDARD_PLUGIN = "std"  # 标准插件
    EXPORTER_PLUGIN = "exp"  # Exporter 插件
    GRAPH = "gr"  # 图谱 DataLink
    GRAPH_VM = "gvm"  # 图谱 VM 输出
    GRAPH_SURREALDB = "gdb"  # 图谱 SurrealDB 输出
    RECORD_RULE = "rr"  # 预计算输出
    FEDERAL_PROXY = "fp"  # 联邦父集群
    FEDERAL_SUBSET = "fs"  # 联邦子集群
    LOG_CLUSTERING_SINK = "lcs"  # 日志聚类包装 Sink


class DataLinkKind(Enum):
    """数据链路资源类型"""

    DATAID = "DataId"
    RESULTTABLE = "ResultTable"
    CHANNELBINDING = "ChannelBinding"
    VMSTORAGEBINDING = "VmStorageBinding"
    GRAPHRELATIONBINDING = "GraphRelationBinding"
    ESSTORAGEBINDING = "ElasticSearchBinding"
    DORISBINDING = "DorisBinding"
    FLOW = "Flow"
    DATABUS = "Databus"
    KAFKACHANNEL = "KafkaChannel"
    CONDITIONALSINK = "ConditionalSink"
    BASEREPORTSINK = "BasereportSink"
    SINK = "Sink"
    VMSTORAGE = "VmStorage"
    VMQUERYCLUSTER = "VmQueryCluster"
    ELASTICSEARCH = "ElasticSearch"
    DORIS = "Doris"
    SURREALDB = "SurrealDB"
    SURREALDBBINDING = "SurrealDBBinding"
    LOGCLUSTERINGSINK = "LogClusteringSink"

    choices_labels = (
        (DATAID, "dataids"),
        (RESULTTABLE, "resulttables"),
        (CHANNELBINDING, "channelbindings"),
        (VMSTORAGEBINDING, "vmstoragebindings"),
        (ESSTORAGEBINDING, "elasticsearchbindings"),
        (DORISBINDING, "dorisbindings"),
        (DATABUS, "databuses"),
        (FLOW, "flows"),
        (CONDITIONALSINK, "conditionalsinks"),
        (BASEREPORTSINK, "basereportsinks"),
        (SINK, "sinks"),
        (VMSTORAGE, "vmstorages"),
        (VMQUERYCLUSTER, "vmqueryclusters"),
        (ELASTICSEARCH, "elasticsearchs"),
        (DORIS, "dorises"),
        (KAFKACHANNEL, "kafkachannels"),
        (SURREALDB, "surrealdbs"),
        (SURREALDBBINDING, "surrealdbbindings"),
        (LOGCLUSTERINGSINK, "logclusteringsinks"),
    )

    @classmethod
    def get_choice_value(cls, key: str) -> str:
        for item in DataLinkKind.choices_labels.value:
            if key == item[0]:
                return item[1]

        return ""


class DataLinkResourceStatus(Enum):
    """数据链路资源状态
    INITIALIZING: The resource is being initialized 自定义状态
    CREATING: The resource is being created 自定义状态
    Pending: The resource has been created but has not been scheduled yet 计算平台状态
    Reconciling: The resource is in a reconciliation loop   计算平台状态
    Terminating: The resource is terminating    计算平台状态
    Failed: The resource has failed 计算平台状态
    Ok: The resource has been scheduled and is ready for use 计算平台状态
    Terminated: The resource no longer exists in BKBase 监控侧批量刷新状态
    """

    # INITIALIZING -> CREATING -> PENDING -> OK；资源不存在时记录为 TERMINATED
    INITIALIZING = "Initializing"
    CREATING = "Creating"
    PENDING = "Pending"
    FAILED = "Failed"
    OK = "Ok"
    TERMINATING = "Terminating"
    TERMINATED = "Terminated"

    RECONCILING = "Reconciling"

    choices_labels = (
        (INITIALIZING, 0),
        (CREATING, 2),
        (PENDING, 3),
        (FAILED, 4),
        (OK, 1),
        (RECONCILING, 5),
        (TERMINATING, 6),
        (TERMINATED, 7),
    )

    @classmethod
    def get_choice_value(cls, key: str) -> int:
        for item in DataLinkResourceStatus.choices_labels.value:
            if key == item[0]:
                return item[1]

        return -1


class DataLinkImmutableField(Enum):
    """已下发组件中不允许被后续 apply 修改的字段。"""

    RESULT_TABLE_SPEC_BIZ_ID = (DataLinkKind.RESULTTABLE.value, ("spec", "bizId"))

    def __init__(self, kind: str, field_path: tuple[str, ...]):
        self.kind = kind
        self.field_path = field_path

    @property
    def display_path(self) -> str:
        return ".".join(self.field_path)

    @classmethod
    def fields_for_kind(cls, kind: str) -> list["DataLinkImmutableField"]:
        return [field for field in cls if field.kind == kind]


# 基础采集链路用途
BASEREPORT_USAGES = [
    "cpu_summary",
    "cpu_detail",
    "disk",
    "env",
    "inode",
    "io",
    "load",
    "mem",
    "net",
    "netstat",
    "swap",
]

BASEREPORT_DATABUS_FORMAT = "bkmonitor_basereport_v1"
SYSTEM_PROC_PERF_DATABUS_FORMAT = "bkmonitor_proc_perf"
SYSTEM_PROC_PORT_DATABUS_FORMAT = "bkmonitor_proc_port"
SYSTEM_PROC_PERF_BASEREPORT_METRIC_TYPE = "proc"
SYSTEM_PROC_PORT_BASEREPORT_METRIC_TYPE = "proc_port"


# 基础采集数据链路来源 -- 主机系统、DBM、DEVX、Perforce
BASEREPORT_SOURCE_SYSTEM = "sys"
BASEREPORT_SOURCE_DBM = "dbm"
BASEREPORT_SOURCE_DEVX = "devx"
BASEREPORT_SOURCE_PERFORCE = "perforce"

# 默认转换器及对应的处理格式
DEFAULT_METRIC_TRANSFORMER_KIND = "PreDefinedLogic"
DEFAULT_METRIC_TRANSFORMER = "log_to_metric"
DEFAULT_METRIC_TRANSFORMER_FORMAT = "bkmonitor_standard_v2"

# 采集插件对应的 TRANSFORM FORMAT
BK_STANDARD_TRANSFORMER_FORMAT = "bkmonitor_standard"
BK_EXPORTER_TRANSFORMER_FORMAT = "bkmonitor_exporter_v1"

# 针对数据源名称需要替换的正则
MATCH_DATA_NAME_PATTERN = r"[\u4e00-\u9fa5\.\!\:\*\+\?\^\$\{\}\[\]\(\)\|\\]"


BKBASE_NAMESPACE_BK_MONITOR = "bkmonitor"
BKBASE_NAMESPACE_BK_LOG = "bklog"
BKBASE_NAMESPACE_BK_APM = "bkapm"
