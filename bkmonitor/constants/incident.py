"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from django.utils.translation import gettext_lazy as _lazy

from api.bkdata.default import UpdateIncidentDetail
from constants.common import CustomEnum

# Incident synchronization wire values; keep these stable across producer/consumer releases.
NOTICE_SOURCE_KEY = "notice_source"
BKFARA_NOTICE_SOURCE = "bkfara"
ASSIGNEE_SOURCE_KEY = "assignee_source"
CMDB_HOST_ASSIGNEE_SOURCE = "cmdb_host"
HOST_OWNER_DIRECT_NOTICE_KEY = "host_owner_direct_notice"
HOST_OWNERSHIP_EVENT_ID_KEY = "host_ownership_event_id"
HOST_OWNERSHIP_REVISION_KEY = "host_ownership_revision"


INCIDENT_ATTRIBUTE_ALIAS_MAPPINGS = {
    field_name: field.label for field_name, field in UpdateIncidentDetail.RequestSerializer().get_fields().items()
}


class IncidentStatus(CustomEnum):
    """故障状态枚举"""

    ABNORMAL = "abnormal"
    RECOVERING = "recovering"
    RECOVERED = "recovered"
    CLOSED = "closed"
    MERGED = "merged"

    @property
    def alias(self) -> str:
        incident_status_map = {
            "abnormal": _lazy("未恢复"),
            "recovered": _lazy("已恢复"),
            "recovering": _lazy("观察中"),
            "closed": _lazy("已解决"),
            "merged": _lazy("已合并"),
        }
        return incident_status_map[self.value]

    @property
    def order(self) -> str:
        incident_status_order_map = {
            "abnormal": 0,
            "recovered": 2,
            "recovering": 1,
            "closed": 3,
            "merged": 4,
        }
        return incident_status_order_map[self.value]


class IncidentLevel(CustomEnum):
    """故障级别枚举"""

    ERROR = "ERROR"
    WARN = "WARN"
    INFO = "INFO"

    @property
    def alias(self) -> str:
        incident_level_map = {
            "ERROR": _lazy("致命"),
            "WARN": _lazy("预警"),
            "INFO": _lazy("提醒"),
        }
        return incident_level_map[self.value]


incident_status_map = {status.value: status.alias for status in list(IncidentStatus)}
INCIDENT_ATTRIBUTE_VALUE_ENUMS = {
    "status": IncidentStatus,
    "level": IncidentLevel,
}


class IncidentOperationClass(CustomEnum):
    """故障操作类别"""

    SYSTEM = "system"
    USER = "user"

    @property
    def alias(self) -> str:
        incident_operation_class_map = {
            "system": _lazy("系统事件"),
            "user": _lazy("人工操作"),
        }
        return incident_operation_class_map[self.value]


# 内部操作类型列表，查询时不展示
_INTERNAL_OPERATION_TYPES = ["send_message"]


class IncidentOperationType(CustomEnum):
    """故障操作类型"""

    CREATE = "incident_create"
    OBSERVE = "incident_observe"
    RECOVER = "incident_recover"
    REOPEN = "incident_reopen"
    NOTICE = "incident_notice"
    UPDATE = "incident_update"
    MERGE = "incident_merge"
    MERGE_TO = "incident_merge_to"
    ALERT_TRIGGER = "alert_trigger"
    ALERT_RECOVER = "alert_recover"
    ALERT_INVALID = "alert_invalid"
    ALERT_NOTICE = "alert_notice"
    ALERT_CONVERGENCE = "alert_convergence"
    MANUAL_UPDATE = "manual_update"
    FEEDBACK = "feedback"
    CLOSE = "incident_close"
    GROUP_GATHER = "group_gather"
    ALERT_CONFIRM = "alert_confirm"
    ALERT_SHIELD = "alert_shield"
    ALERT_HANDLE = "alert_handle"
    ALERT_CLOSE = "alert_close"
    ALERT_DISPATCH = "alert_dispatch"
    # 内部操作类型，用于记录通知发送流水，不在故障流转记录查询中展示
    SEND_MESSAGE = "send_message"

    @property
    def alias(self):
        incident_operation_type_map = {
            "incident_create": _lazy("故障生成"),
            "incident_observe": _lazy("故障观察中"),
            "incident_recover": _lazy("故障恢复"),
            "incident_reopen": _lazy("故障重新打开"),
            "incident_notice": _lazy("故障通知"),
            "incident_update": _lazy("修改故障属性"),
            "incident_merge": _lazy("故障合并"),
            "incident_merge_to": _lazy("故障合并到"),
            "alert_trigger": _lazy("触发告警"),
            "alert_recover": _lazy("告警恢复"),
            "alert_invalid": _lazy("告警失效"),
            "alert_notice": _lazy("告警通知"),
            "alert_convergence": _lazy("告警收敛"),
            "manual_update": _lazy("修改故障属性"),
            "feedback": _lazy("反馈/取消反馈根因"),
            "incident_close": _lazy("故障关闭"),
            "group_gather": _lazy("一键拉群"),
            "alert_confirm": _lazy("告警确认"),
            "alert_shield": _lazy("告警屏蔽"),
            "alert_handle": _lazy("告警处理"),
            "alert_close": _lazy("告警关闭"),
            "alert_dispatch": _lazy("告警分派"),
            "send_message": _lazy("发送通知"),
        }
        return incident_operation_type_map[self.value]

    @property
    def operation_class(self) -> IncidentOperationClass:
        if self.value in [
            "incident_create",
            "incident_observe",
            "incident_recover",
            "incident_reopen",
            "incident_notice",
            "incident_update",
            "incident_merge",
            "incident_merge_to",
            "alert_trigger",
            "alert_recover",
            "alert_invalid",
            "alert_notice",
            "alert_convergence",
            "send_message",
        ]:
            return IncidentOperationClass.SYSTEM
        else:
            return IncidentOperationClass.USER

    @property
    def is_internal(self) -> bool:
        """是否为内部操作类型，内部操作类型不在故障流转记录查询中展示"""
        return self.value in _INTERNAL_OPERATION_TYPES


class IncidentSyncType(CustomEnum):
    """故障同步类型."""

    CREATE = "create"
    UPDATE = "update"


class IncidentGraphEdgeType(CustomEnum):
    """故障图谱边类型."""

    DEPENDENCY = "dependency"
    SPREAD = "spread"
    EBPF_CALL = "ebpf_call"


class IncidentGraphEdgeEventType(CustomEnum):
    """故障图谱边事件类型."""

    ANOMALY = "anomaly"
    NORMAL = "normal"


class IncidentGraphEdgeEventDirection(CustomEnum):
    """故障图谱边事件传播方向."""

    FORWARD = "forward"
    REVERSE = "reverse"


class IncidentAlertAggregateDimension(CustomEnum):
    """故障告警聚合维度."""

    STATUS = "status"
    NODE_LEVEL = "node_level"
    NODE_TYPE = "node_type"
    ALERT_NAME = "alert_name"
    NODE_NAME = "node_name"
    METRIC_NAME = "metric_name"

    @property
    def alias(self) -> str:
        aggregate_dimension_map = {
            "status": _lazy("节点状态"),
            "node_level": _lazy("节点层级"),
            "node_type": _lazy("节点类型"),
            "alert_name": _lazy("告警名称"),
            "node_name": _lazy("节点名称"),
            "metric_name": _lazy("指标名称"),
        }
        return aggregate_dimension_map[self.value]

    @property
    def chain_key(self) -> str:
        aggregate_dimension_map = {
            "status": "status",
            "node_level": "entity.rank.rank_category.category_name",
            "node_type": "entity.rank.rank_name",
            "alert_name": "alert_name",
            "node_name": "entity.entity_name",
            "metric_name": "metric_display",
        }
        return aggregate_dimension_map[self.value]


class IncidentGraphComponentType(CustomEnum):
    """故障图谱组件类型."""

    PRIMARY = "primary"
    BASE_MAP = "base_map"
    TOPO = "topo"
    ONE_HOP = "one_hop"
