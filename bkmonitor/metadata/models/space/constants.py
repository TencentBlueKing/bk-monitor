"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import os
from enum import Enum

from django.conf import settings

# 默认 page 及 page_size 的值
DEFAULT_PAGE = 1
DEFAULT_PAGE_SIZE = 1000


class SpaceTypes(Enum):
    """空间类型"""

    BKCC = "bkcc"
    BCS = "bcs"
    BKCI = "bkci"
    BKSAAS = "bksaas"
    DEFAULT = "default"
    ALL = "all"

    _choices_labels = (
        (BKCC, "bkcc"),
        (BCS, "bcs"),
        (BKCI, "bkci"),
        (BKSAAS, "bksaas"),
        (DEFAULT, "default"),
        (ALL, "all"),
    )


class SpaceStatus(Enum):
    """空间状态"""

    NORMAL = "normal"
    DISABLED = "disabled"


class MeasurementType(Enum):
    """表类型"""

    BK_TRADITIONAL = "bk_traditional_measurement"
    BK_SPLIT = "bk_split_measurement"
    BK_EXPORTER = "bk_exporter"
    BK_STANDARD_V2_TIME_SERIES = "bk_standard_v2_time_series"


# 系统资源创建者，默认为 system
SYSTEM_USERNAME = getattr(settings, "COMMON_USERNAME", "system")

# 空间相关配置
# redis 中空间的 key
SPACE_REDIS_KEY = os.environ.get("SPACE_REDIS_KEY", "bkmonitorv3:spaces")
# redis 中空间详情的前缀 key
SPACE_DETAIL_REDIS_KEY_PREFIX = os.environ.get("SPACE_DETAIL_REDIS_KEY_PREFIX", "bkmonitorv3:spaces")
# 空间变动的发布频道, unify-query 监听到有变化后，会重新通过redis获取对应的数据
SPACE_CHANNEL = os.environ.get("SPACE_CHANNEL", "bkmonitorv3:spaces")

# 空间唯一标识连接符
SPACE_UID_HYPHEN = "__"

# 优化后的空间路由配置
SPACE_REDIS_PREFIX_KEY = "bkmonitorv3:spaces"
# 空间关联的结果表
SPACE_TO_RESULT_TABLE_KEY = os.environ.get(
    "SPACE_TO_RESULT_TABLE_KEY", f"{SPACE_REDIS_PREFIX_KEY}:space_to_result_table"
)
SPACE_TO_RESULT_TABLE_CHANNEL = os.environ.get(
    "SPACE_TO_RESULT_TABLE_CHANNEL", f"{SPACE_REDIS_PREFIX_KEY}:space_to_result_table:channel"
)
# 数据标签关联的结果表
DATA_LABEL_TO_RESULT_TABLE_KEY = os.environ.get(
    "DATA_LABEL_TO_RESULT_TABLE_KEY", f"{SPACE_REDIS_PREFIX_KEY}:data_label_to_result_table"
)
DATA_LABEL_TO_RESULT_TABLE_CHANNEL = os.environ.get(
    "DATA_LABEL_TO_RESULT_TABLE_CHANNEL", f"{SPACE_REDIS_PREFIX_KEY}:data_label_to_result_table:channel"
)
# 结果表详情
RESULT_TABLE_DETAIL_KEY = os.environ.get("RESULT_TABLE_DETAIL_KEY", f"{SPACE_REDIS_PREFIX_KEY}:result_table_detail")
RESULT_TABLE_DETAIL_CHANNEL = os.environ.get(
    "RESULT_TABLE_DETAIL_CHANNEL", f"{SPACE_REDIS_PREFIX_KEY}:result_table_detail:channel"
)
RESULT_TABLE_DETAIL_DELETE_CHANNEL = os.environ.get(
    "RESULT_TABLE_DETAIL_DELETE_CHANNEL", f"{RESULT_TABLE_DETAIL_CHANNEL}:delete"
)


class EtlConfigs(Enum):
    # 多指标单表(system)
    BK_SYSTEM_BASEREPORT = "bk_system_basereport"
    BK_UPTIMECHECK_HEARTBEAT = "bk_uptimecheck_heartbeat"
    BK_UPTIMECHECK_HTTP = "bk_uptimecheck_http"
    BK_UPTIMECHECK_TCP = "bk_uptimecheck_tcp"
    BK_UPTIMECHECK_UDP = "bk_uptimecheck_udp"
    BK_SYSTEM_PROC_PORT = "bk_system_proc_port"
    BK_SYSTEM_PROC = "bk_system_proc"
    BK_GSE_SYSTEM_EVENT = "bk_gse_system_event"
    # 自定义多指标单表
    BK_STANDARD_V2_TIME_SERIES = "bk_standard_v2_time_series"
    BK_STANDARD_V2_EVENT = "bk_standard_v2_event"

    # 多租户下的主机基础数据采集
    BK_MULTI_TENANCY_BASEREPORT_ETL_CONFIG = "bk_multi_tenancy_basereport"

    # 多租户基础Agent事件
    BK_MULTI_TENANCY_AGENT_EVENT_ETL_CONFIG = "bk_multi_tenancy_agent_event"

    # 多租户下的系统进程数据采集
    BK_MULTI_TENANCY_SYSTEM_PROC_PERF_ETL_CONFIG = "bk_multi_tenancy_system_proc_perf"
    BK_MULTI_TENANCY_SYSTEM_PROC_PORT_ETL_CONFIG = "bk_multi_tenancy_system_proc_port"

    # 固定指标单表(metric_name)
    BK_EXPORTER = "bk_exporter"
    BK_STANDARD = "bk_standard"

    # 日志清洗类型
    BK_FLAT_BATCH = "bk_flat_batch"
    # 原始格式由 ResultTable 上的 Clean 规则定义
    BK_CUSTOM_FORMAT = "bk_custom_format"

    _choices_labels = (
        (BK_SYSTEM_BASEREPORT, "bk_system_basereport"),
        (BK_UPTIMECHECK_HEARTBEAT, "bk_uptimecheck_heartbeat"),
        (BK_UPTIMECHECK_HTTP, "bk_uptimecheck_http"),
        (BK_UPTIMECHECK_TCP, "bk_uptimecheck_tcp"),
        (BK_UPTIMECHECK_UDP, "bk_uptimecheck_udp"),
        (BK_SYSTEM_PROC_PORT, "bk_system_proc_port"),
        (BK_SYSTEM_PROC, "bk_system_proc"),
        (BK_GSE_SYSTEM_EVENT, "bk_gse_system_event"),
        (BK_STANDARD_V2_TIME_SERIES, "bk_standard_v2_time_series"),
        (BK_EXPORTER, "bk_exporter"),
        (BK_STANDARD, "bk_standard"),
        (BK_FLAT_BATCH, "bk_flat_batch"),
        (BK_CUSTOM_FORMAT, "bk_custom_format"),
        (BK_MULTI_TENANCY_AGENT_EVENT_ETL_CONFIG, "bk_multi_tenancy_agent_event"),
        (BK_MULTI_TENANCY_BASEREPORT_ETL_CONFIG, "bk_multi_tenancy_basereport"),
        (BK_MULTI_TENANCY_SYSTEM_PROC_PERF_ETL_CONFIG, "bk_multi_tenancy_system_proc_perf"),
        (BK_MULTI_TENANCY_SYSTEM_PROC_PORT_ETL_CONFIG, "bk_multi_tenancy_system_proc_port"),
        (BK_STANDARD_V2_EVENT, "bk_standard_v2_event"),
    )


# 数据源 ETL 配置
SPACE_DATASOURCE_ETL_LIST = [item[0] for item in EtlConfigs._choices_labels.value]

UPTIMECHECK_V4_ETL_CONFIGS = {
    EtlConfigs.BK_UPTIMECHECK_HTTP.value,
    EtlConfigs.BK_UPTIMECHECK_TCP.value,
    EtlConfigs.BK_UPTIMECHECK_UDP.value,
}

# 现阶段默认使用V4方式申请Dataid的清洗类型
ENABLE_V4_DATALINK_ETL_CONFIGS = [
    EtlConfigs.BK_STANDARD_V2_TIME_SERIES.value,
    EtlConfigs.BK_MULTI_TENANCY_AGENT_EVENT_ETL_CONFIG.value,
    EtlConfigs.BK_MULTI_TENANCY_BASEREPORT_ETL_CONFIG.value,
    EtlConfigs.BK_MULTI_TENANCY_SYSTEM_PROC_PERF_ETL_CONFIG.value,
    EtlConfigs.BK_MULTI_TENANCY_SYSTEM_PROC_PORT_ETL_CONFIG.value,
    EtlConfigs.BK_STANDARD_V2_EVENT.value,
    EtlConfigs.BK_CUSTOM_FORMAT.value,
]

# 若启用插件接入V4数据链路，则将BK_EXPORTER和BK_STANDARD也加入到V4数据链路
if settings.ENABLE_PLUGIN_ACCESS_V4_DATA_LINK:
    ENABLE_V4_DATALINK_ETL_CONFIGS.extend([EtlConfigs.BK_EXPORTER.value, EtlConfigs.BK_STANDARD.value])

# 系统内置数据-清洗类型列表
SYSTEM_BASE_DATA_ETL_CONFIGS = [
    EtlConfigs.BK_SYSTEM_BASEREPORT.value,
    EtlConfigs.BK_MULTI_TENANCY_BASEREPORT_ETL_CONFIG.value,
    EtlConfigs.BK_MULTI_TENANCY_AGENT_EVENT_ETL_CONFIG.value,
    EtlConfigs.BK_MULTI_TENANCY_SYSTEM_PROC_PERF_ETL_CONFIG.value,
    EtlConfigs.BK_MULTI_TENANCY_SYSTEM_PROC_PORT_ETL_CONFIG.value,
]

# 日志/事件 类清洗类型
LOG_EVENT_ETL_CONFIGS = [
    EtlConfigs.BK_GSE_SYSTEM_EVENT.value,
    EtlConfigs.BK_MULTI_TENANCY_AGENT_EVENT_ETL_CONFIG.value,
    EtlConfigs.BK_FLAT_BATCH.value,
    EtlConfigs.BK_STANDARD_V2_EVENT.value,
    EtlConfigs.BK_CUSTOM_FORMAT.value,
]

# bkcc 存在全业务的空间，空间 ID 为 "0"
EXCLUDED_SPACE_TYPE_ID = SpaceTypes.BKCC.value
EXCLUDED_SPACE_ID = "0"

# 枚举 0 业务，但不是 bkcc 类型的数据源ID
SKIP_DATA_ID_LIST_FOR_BKCC = [1110000]


class BCSClusterTypes(Enum):
    """bcs 集群类型"""

    SINGLE = "single"
    SHARED = "shared"


# 授权蓝盾使用的数据源 ID
BKCI_AUTHORIZED_DATA_ID_LIST = [1001]

# 1001 跨空间类型允许 bkci 访问的结果表前缀
BKCI_1001_TABLE_ID_PREFIX = "devx_system."
# 1001 下p4对应主机结果表允许 bkci 访问的前缀
P4_1001_TABLE_ID_PREFIX = "perforce_system."

# custom_report_aggate.base 和 bkm_statistics.base 允许全空间类型访问的结果表
ALL_SPACE_TYPE_TABLE_ID_LIST = ["custom_report_aggate.base", "bkm_statistics.base"]

# 1001 仅允许访问 dbm 相关结果表的前缀
DBM_1001_TABLE_ID_PREFIX = "dbm_system."

# BKCI 类型可以访问的主机类型结果表前缀
BKCI_SYSTEM_TABLE_ID_PREFIX = "system."
