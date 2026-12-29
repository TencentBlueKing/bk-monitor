"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import abc
import copy
import json
import logging
import re
import traceback
from collections import defaultdict
from collections.abc import Mapping
from datetime import UTC, datetime
from functools import partial, reduce
from itertools import chain, permutations
from typing import Any

import arrow
import xxhash
from django.conf import settings
from django.db import router, transaction
from django.db.models import Model, QuerySet
from django.utils import timezone
from django.utils.translation import gettext as _
from rest_framework import serializers
from rest_framework.exceptions import ValidationError

from bk_dataview.api import get_grafana_panel_query
from bkm_space.utils import bk_biz_id_to_space_uid
from bkmonitor.action.serializers import (
    ConvergeConfigSlz,
    NoiseReduceConfigSlz,
    NotifyActionConfigSlz,
    UpgradeConfigSlz,
    UserGroupDetailSlz,
    UserGroupSlz,
)
from bkmonitor.commons.tools import is_ipv6_biz
from bkmonitor.data_source import load_data_source
from bkmonitor.data_source.promql_expression import compile_promql_expression
from bkmonitor.data_source.unify_query.functions import add_expression_functions
from bkmonitor.dataflow.constant import AccessStatus
from bkmonitor.db_routers import using_db
from bkmonitor.middlewares.source import get_source_app_code
from bkmonitor.models import Action as ActionModel
from bkmonitor.models import ActionConfig, ActionNoticeMapping, NoticeTemplate, UserGroup
from bkmonitor.models import StrategyActionConfigRelation as RelationModel
from bkmonitor.models.strategy import (
    AlgorithmChoiceConfig,
    AlgorithmModel,
    DetectModel,
    ItemModel,
    QueryConfigModel,
    StrategyHistoryModel,
    StrategyLabel,
    StrategyModel,
)
from bkmonitor.strategy.expression import parse_expression
from bkmonitor.strategy.serializers import (
    AbnormalClusterSerializer,
    AdvancedRingRatioSerializer,
    AdvancedYearRoundSerializer,
    AIServiceControlMixin,
    BkApmTimeSeriesSerializer,
    BkApmTraceSerializer,
    BkDataTimeSeriesSerializer,
    BkFtaAlertSerializer,
    BkFtaEventSerializer,
    BkLogSearchLogSerializer,
    BkLogSearchTimeSeriesSerializer,
    BkMonitorAlertSerializer,
    BkMonitorEventSerializer,
    BkMonitorLogSerializer,
    BkMonitorTimeSeriesSerializer,
    CustomEventSerializer,
    CustomTimeSeriesSerializer,
    GrafanaTimeSeriesSerializer,
    HostAnomalyDetectionSerializer,
    IntelligentDetectSerializer,
    MultivariateAnomalyDetectionSerializer,
    NewSeriesSerializer,
    PrometheusTimeSeriesSerializer,
    QueryConfigSerializer,
    RingRatioAmplitudeSerializer,
    SimpleRingRatioSerializer,
    SimpleYearRoundSerializer,
    ThresholdSerializer,
    TimeSeriesForecastingSerializer,
    YearRoundAmplitudeSerializer,
    YearRoundRangeSerializer,
)
from bkmonitor.strategy.strict_kpi import (
    BKFARA_RESOURCE,
    KPI_BKM,
    KPI_STRICT_LEGACY_ROUTE_KEY,
    KPI_STRICT_PLAN_ID,
    clear_stale_strict_model,
    is_strict_kpi,
    reset_bkm_preparation,
)
from bkmonitor.utils.time_tools import parse_time_compare_abbreviation, strftime_local
from bkmonitor.utils.user import get_global_user
from constants.action import ActionPluginType, ActionSignal, AssignMode, UserGroupType
from constants.aiops import SDKDetectStatus
from constants.data_source import DATA_SOURCE_LABEL_ALIAS, DataSourceLabel, DataTypeLabel
from constants.strategy import (
    AGG_METHOD_REAL_TIME,
    CUSTOM_PRIORITY_GROUP_PREFIX,
    DATALINK_SOURCE,
    HOST_SCENARIO,
    MAX_NEW_SERIES_LIMIT,
    SERVICE_SCENARIO,
    SYSTEM_EVENT_RT_TABLE_ID,
    SYSTEM_PROC_PORT_METRIC_ID,
    DataTarget,
    TargetFieldType,
)
from core.drf_resource import api
from core.errors.strategy import CreateStrategyError, StrategyNotExist

logger = logging.getLogger(__name__)


def get_metric_id(
    data_source_label,
    data_type_label,
    result_table_id="",
    index_set_id="",
    metric_field="",
    custom_event_name="",
    alert_name="",
    bkmonitor_strategy_id="",
    promql="",
    **kwargs,
):
    """
    生成metric_id
    """
    metric_id_map = {
        DataSourceLabel.BK_MONITOR_COLLECTOR: {
            DataTypeLabel.TIME_SERIES: f"{data_source_label}.{result_table_id}.{metric_field}",
            DataTypeLabel.EVENT: f"{data_source_label}.{metric_field}",
            DataTypeLabel.LOG: f"{data_source_label}.{data_type_label}.{result_table_id}",
            DataTypeLabel.ALERT: f"{data_source_label}.{data_type_label}.{bkmonitor_strategy_id or metric_field}",
        },
        DataSourceLabel.PROMETHEUS: {DataTypeLabel.TIME_SERIES: promql[:125] + "..." if len(promql) > 128 else promql},
        DataSourceLabel.CUSTOM: {
            DataTypeLabel.EVENT: "{}.{}.{}.{}".format(
                data_source_label, data_type_label, result_table_id, custom_event_name or "__INDEX__"
            ),
            DataTypeLabel.TIME_SERIES: f"{data_source_label}.{result_table_id}.{metric_field}",
        },
        DataSourceLabel.BK_LOG_SEARCH: {
            DataTypeLabel.LOG: f"{data_source_label}.index_set.{index_set_id}",
            DataTypeLabel.TIME_SERIES: f"{data_source_label}.index_set.{index_set_id}.{metric_field}",
        },
        DataSourceLabel.BK_DATA: {
            DataTypeLabel.TIME_SERIES: f"{data_source_label}.{result_table_id}.{metric_field}",
        },
        DataSourceLabel.BK_FTA: {
            DataTypeLabel.ALERT: f"{data_source_label}.{data_type_label}.{alert_name or metric_field}",
            DataTypeLabel.EVENT: f"{data_source_label}.{data_type_label}.{alert_name or metric_field}",
        },
        DataSourceLabel.BK_APM: {
            DataTypeLabel.LOG: f"{data_source_label}.{data_type_label}.{result_table_id}",
            DataTypeLabel.TIME_SERIES: f"{data_source_label}.{result_table_id}.{metric_field}",
        },
    }
    # 特殊事件: 进程端口
    if kwargs.get("metric_id") == SYSTEM_PROC_PORT_METRIC_ID:
        return SYSTEM_PROC_PORT_METRIC_ID
    return metric_id_map.get(data_source_label, {}).get(data_type_label, "")


def parse_metric_id(metric_id: str) -> dict:
    """
    解析指标ID
    """
    split_field_list = metric_id.split(".")
    data_source_label = split_field_list[0]
    info = {"data_source_label": data_source_label}

    if data_source_label == DataSourceLabel.BK_MONITOR_COLLECTOR:
        if split_field_list[1] == DataTypeLabel.LOG:
            info.update({"data_type_label": DataTypeLabel.LOG, "result_table_id": split_field_list[2]})
        elif len(split_field_list) == 2:
            # 系统事件指标
            info.update(
                {
                    "data_type_label": DataTypeLabel.EVENT,
                    "result_table_id": SYSTEM_EVENT_RT_TABLE_ID,
                    "metric_field": split_field_list[1],
                }
            )
        elif split_field_list[1] == DataTypeLabel.ALERT:
            # 告警类型指标
            info.update(
                {
                    "data_type_label": DataTypeLabel.ALERT,
                    "metric_field": split_field_list[2],
                }
            )
        elif len(split_field_list) in [3, 4]:
            # 系统时序型指标 & 插件采集指标
            info.update(
                {
                    "data_type_label": DataTypeLabel.TIME_SERIES,
                    "result_table_id": ".".join(split_field_list[1:-1]),
                    "metric_field": split_field_list[-1],
                }
            )
        else:
            return {}
    elif data_source_label == DataSourceLabel.CUSTOM:
        # 自定义事件指标
        if split_field_list[1] == DataTypeLabel.EVENT:
            info.update(
                {
                    "data_type_label": DataTypeLabel.EVENT,
                    "result_table_id": split_field_list[2],
                    "metric_field": split_field_list[3],
                }
            )
        # 自定义时序型指标
        else:
            info.update(
                {
                    "data_type_label": DataTypeLabel.TIME_SERIES,
                    "result_table_id": ".".join(split_field_list[1:-1]),
                    "metric_field": split_field_list[-1],
                }
            )
    elif data_source_label == DataSourceLabel.BK_LOG_SEARCH:
        if len(split_field_list) == 3:
            info.update({"data_type_label": DataTypeLabel.LOG, "index_set_id": split_field_list[2]})
        else:
            info.update(
                {
                    "data_type_label": DataTypeLabel.TIME_SERIES,
                    "index_set_id": split_field_list[2],
                    "metric_field": ".".join(split_field_list[3:]),
                }
            )
    elif data_source_label == DataSourceLabel.BK_DATA:
        info.update(
            {
                "data_type_label": DataTypeLabel.TIME_SERIES,
                "result_table_id": split_field_list[1],
                "metric_field": split_field_list[2],
            }
        )
    elif data_source_label == DataSourceLabel.BK_FTA:
        info.update(
            {
                "data_type_label": split_field_list[1],
                "metric_field": ".".join(split_field_list[2:]),
            }
        )
    elif data_source_label == DataSourceLabel.BK_APM:
        if split_field_list[1] == DataTypeLabel.LOG:
            info.update(
                {
                    "data_type_label": DataTypeLabel.LOG,
                    "result_table_id": split_field_list[2],
                }
            )
        else:
            info.update(
                {
                    "data_type_label": DataTypeLabel.TIME_SERIES,
                    "result_table_id": split_field_list[1],
                    "metric_field": split_field_list[2],
                }
            )

    else:
        return {}

    return info


def has_instance_attr(obj, attr):
    """检查是否有指定的实例变量，并排除方法和@property"""
    if attr in obj.__dict__:
        return True

    if hasattr(obj.__class__, attr):
        attr_value = getattr(obj.__class__, attr)
        if isinstance(attr_value, property):
            return False
        if callable(attr_value):
            return False
    return False


class AbstractConfig(metaclass=abc.ABCMeta):
    @abc.abstractmethod
    def to_dict(self, *args, **kwargs) -> dict:
        raise NotImplementedError

    @classmethod
    def delete_useless(cls, *args, **kwargs):
        return

    @classmethod
    def reuse_exists_records(
        cls, model: type[Model], objs: list[Model], configs: list["AbstractConfig"], config_cls: type["AbstractConfig"]
    ):
        """
        重用存量的数据库记录，删除多余的记录
        :param model: 模型
        :param objs: 数据库记录
        :param configs: 配置对象
        :param config_cls: 配置处理类
        """
        # Keep explicitly identified records even when the read and save order differ.
        # Legacy callers without IDs still reuse the remaining records by position.
        obj_ids = [obj.id for obj in objs]
        reserved_ids = {config.id for config in configs} & set(obj_ids)
        available_ids = iter(obj_id for obj_id in obj_ids if obj_id not in reserved_ids)
        used_ids = set()
        for config in configs:
            if config.id not in reserved_ids or config.id in used_ids:
                config.id = next(available_ids, 0)
            used_ids.add(config.id)
        obj_ids = [obj_id for obj_id in obj_ids if obj_id not in used_ids]
        if obj_ids:
            model.objects.filter(id__in=obj_ids).delete()
            config_cls.delete_useless(obj_ids)

    @staticmethod
    def _get_username():
        try:
            from bkmonitor.utils.request import get_request

            # 这里不能直接用 blueapps 的 get_request，没有适配多线程调用场景。
            username = get_request().user.username
        except Exception:  # pylint: disable=broad-except
            # 后台任务场景，取不到 request，则使用 system 用户。
            username = "system"
        return username

    @abc.abstractmethod
    def save(self):
        raise NotImplementedError

    def __setattr__(self, key, value):
        super().__setattr__(key, value)
        if getattr(self, "instance", None):
            if has_instance_attr(self.instance, key):
                setattr(self.instance, key, value)


class Action(AbstractConfig):
    """
    动作配置
    """

    class Serializer(serializers.Serializer):
        id = serializers.IntegerField(required=False)
        type = serializers.CharField()
        config = serializers.DictField()
        notice_group_ids = serializers.ListField(child=serializers.IntegerField(), allow_empty=True)
        notice_template = serializers.DictField(required=False, allow_null=True)

    def __init__(
        self,
        strategy_id: int,
        type: str,
        config: dict = None,
        notice_group_ids: list[int] = None,
        notice_template: dict = None,
        id: int = 0,
        instance: ActionModel = None,
        **kwargs,
    ):
        self.id = id
        self.strategy_id = strategy_id
        self.type = type
        self.config: dict = config
        self.notice_group_ids: list[int] = notice_group_ids or []
        self.notice_template = notice_template or {"anomaly_template": "", "recovery_template": ""}
        self.instance = instance

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "type": self.type,
            "config": self.config,
            "notice_group_ids": self.notice_group_ids,
            "notice_template": self.notice_template,
        }

    @classmethod
    def delete_useless(cls, useless_action_ids: list[int]):
        """
        删除策略下多余的Action记录
        """
        ActionNoticeMapping.objects.filter(action_id__in=useless_action_ids).delete()
        NoticeTemplate.objects.filter(action_id__in=useless_action_ids).delete()

    def _create(self):
        """
        新建Action记录
        """
        action = ActionModel.objects.create(action_type=self.type, config=self.config, strategy_id=self.strategy_id)
        self.id = action.id

        action_notices = []
        for notice_group_id in self.notice_group_ids:
            action_notices.append(ActionNoticeMapping(action_id=self.id, notice_group_id=notice_group_id))
        ActionNoticeMapping.objects.bulk_create(action_notices)

        NoticeTemplate.objects.create(
            action_id=self.id,
            anomaly_template=self.notice_template.get("anomaly_template", ""),
            recovery_template=self.notice_template.get("recovery_template", ""),
        )

    def save(self):
        """
        根据配置新建或更新Action记录
        """
        try:
            if self.id > 0:
                action = ActionModel.objects.get(id=self.id, strategy_id=self.strategy_id)
            else:
                self._create()
                return
        except ActionModel.DoesNotExist:
            self._create()
            return
        else:
            action.action_type = self.type
            action.config = self.config
            action.save()

        action_notices = ActionNoticeMapping.objects.filter(action_id=self.id)
        exists_notice_group_ids = {notice_group.notice_group_id for notice_group in action_notices}
        current_notice_group_ids = set(self.notice_group_ids)

        # 删除多余的关联记录
        delete_notice_group_ids = exists_notice_group_ids - current_notice_group_ids
        if delete_notice_group_ids:
            ActionNoticeMapping.objects.filter(action_id=self.id, notice_group_id__in=delete_notice_group_ids).delete()

        # 新增关联记录
        new_notice_group_ids = current_notice_group_ids - exists_notice_group_ids
        if new_notice_group_ids:
            ActionNoticeMapping.objects.bulk_create(
                [
                    ActionNoticeMapping(action_id=self.id, notice_group_id=notice_group_id)
                    for notice_group_id in new_notice_group_ids
                ]
            )

        # 更新通知模板
        NoticeTemplate.objects.filter(action_id=self.id).update(
            anomaly_template=self.notice_template.get("anomaly_template", ""),
            recovery_template=self.notice_template.get("recovery_template", ""),
        )

    @classmethod
    def from_models(
        cls,
        actions: list["ActionModel"],
        notice_templates: dict[int, NoticeTemplate],
        notice_group_ids: dict[int, list[int]],
    ) -> list["Action"]:
        """
        数据模型转换为监控项对象
        """

        return [
            Action(
                strategy_id=action.strategy_id,
                id=action.id,
                type=action.action_type,
                config=action.config,
                notice_group_ids=notice_group_ids[action.id],
                notice_template={
                    "anomaly_template": notice_templates[action.id].anomaly_template,
                    "recovery_template": notice_templates[action.id].recovery_template,
                },
                instance=action,
            )
            for action in actions
        ]


class BaseActionRelation(AbstractConfig):
    """
    动作关联关系的基类
    """

    # 关联类型，目前支持 通知 和 处理动作
    RELATE_TYPE = ""

    class Serializer(serializers.Serializer):
        class OptionsSerializer(serializers.Serializer):
            converge_config = ConvergeConfigSlz()
            noise_reduce_config = NoiseReduceConfigSlz(label="降噪配置", default={})
            assign_mode = serializers.ListField(
                label="分派模式",
                required=False,
                child=serializers.ChoiceField(allow_null=False, choices=AssignMode.ASSIGN_MODE_CHOICE),
            )
            upgrade_config = UpgradeConfigSlz(label="升级配置", default={})
            exclude_notice_ways = serializers.JSONField(label="排除的通知方式", default={})
            start_time = serializers.CharField(label="生效开始时间", default="00:00:00")
            end_time = serializers.CharField(label="生效结束时间", default="23:59:59")
            chart_image_enabled = serializers.BooleanField(label="是否附带图片", default=True)

        id = serializers.IntegerField(required=False, allow_null=True)
        config_id = serializers.IntegerField(required=False, label="套餐ID")
        user_type = serializers.ChoiceField(required=False, choices=UserGroupType.CHOICE)
        user_groups = serializers.ListField(required=False, child=serializers.IntegerField(), label="通知组ID列表")
        signal = serializers.MultipleChoiceField(
            required=True,
            allow_empty=True,
            choices=[
                ActionSignal.ABNORMAL,
                ActionSignal.RECOVERED,
                ActionSignal.CLOSED,
                ActionSignal.ACK,
                ActionSignal.NO_DATA,
                ActionSignal.EXECUTE,
                ActionSignal.EXECUTE_SUCCESS,
                ActionSignal.EXECUTE_FAILED,
                ActionSignal.INCIDENT,
            ],
        )
        options = OptionsSerializer()

    def __init__(
        self,
        strategy_id: int,
        config_id: int = 0,
        user_groups: list[int] = None,
        signal: list[str] = None,
        id: int = None,
        options: dict = None,
        config: dict = None,
        instance: RelationModel = None,
        **kwargs,
    ):
        self.id = id
        self.strategy_id = strategy_id
        self.config_id: int = config_id
        self.user_groups: list[int] = user_groups or []
        self.user_type = kwargs.get("user_type", UserGroupType.MAIN)
        self.signal = list(signal or [])
        self.options: dict = options or {}
        self.config: dict = config or {}
        self.instance = instance

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "config_id": self.config_id,
            "user_groups": self.user_groups,
            "user_type": self.user_type,
            "signal": self.signal,
            "options": self.options,
            "relate_type": self.RELATE_TYPE,
            "config": self.config,
        }

    @classmethod
    def convert_v1_to_v2(cls, config: dict) -> dict:
        """
        将v1版本的配置转换为v2版本的配置
        """
        return {
            "id": config["id"],
            "name": config["name"],
            "desc": config.get("message", ""),
            "duty_arranges": [
                {
                    "user_group_id": config["id"],
                    "need_rotation": False,
                    "duty_time": [],
                    "effective_time": None,
                    "handoff_time": {},
                    "users": config["notice_receiver"],
                    "duty_users": [],
                    "backups": [],
                    "order": 0,
                }
            ],
            # 老版本导出通知配置会丢失企业微信机器人配置
            "alert_notice": [
                {
                    "time_range": "00:00:00--23:59:59",
                    "notify_config": [
                        {"type": notice_way, "level": int(level)} for level, notice_way in config["notice_way"].items()
                    ],
                }
            ],
            "action_notice": [
                {
                    "time_range": "00:00:00--23:59:59",
                    "notify_config": [
                        {"type": ["mail"], "phase": 3},
                        {"type": ["mail"], "phase": 2},
                        {"type": ["mail"], "phase": 1},
                    ],
                }
            ],
            "need_duty": False,
        }

    @classmethod
    def delete_useless(cls, relation_ids: list[int]):
        """
        删除策略下多余的Action关联记录
        """
        RelationModel.objects.filter(id__in=relation_ids).delete()

    def _create(self):
        """
        新建Action记录
        """
        new_relation = RelationModel.objects.create(
            strategy_id=self.strategy_id,
            config_id=self.config_id,
            relate_type=self.RELATE_TYPE,
            signal=self.signal,
            user_groups=self.user_groups,
            options=self.options,
        )
        self.id = new_relation.id

    def save(self):
        """
        根据配置新建或更新关联记录
        """
        try:
            action_relation = RelationModel.objects.get(id=self.id, strategy_id=self.strategy_id)
        except RelationModel.DoesNotExist:
            self._create()
            return
        save_fields = self.to_dict()
        for key, value in save_fields.items():
            setattr(action_relation, key, value)
        action_relation.save()

    def bulk_save(self, relations: dict[int, list[RelationModel]], action_configs: dict[int, ActionConfig] = None):
        """
        根据配置新建或更新关联记录,循环结束后批量创建或更新
        """
        action_relations = relations.get(self.strategy_id, [])
        username = get_global_user() or "unknown"
        for action_relation in action_relations:
            if self.id == action_relation.id:
                action_relation.config_id = self.config_id
                action_relation.user_groups = self.user_groups
                action_relation.user_type = self.user_type
                action_relation.signal = self.signal
                action_relation.options = self.options
                action_relation.relate_type = self.RELATE_TYPE
                action_relation.update_user = username
                action_relation.update_time = timezone.now()

                return {
                    "update_data": [
                        {
                            "cls": RelationModel,
                            "keys": [
                                "config_id",
                                "user_groups",
                                "user_type",
                                "signal",
                                "options",
                                "relate_type",
                                "update_user",
                                "update_time",
                            ],
                            "objs": [action_relation],
                        }
                    ]
                }
        else:
            new_relation = RelationModel(
                strategy_id=self.strategy_id,
                config_id=self.config_id,
                relate_type=self.RELATE_TYPE,
                signal=self.signal,
                user_groups=self.user_groups,
                options=self.options,
                create_user=username,
                create_time=timezone.now(),
            )

            return {"create_data": [{"cls": RelationModel, "objs": [new_relation]}]}

    @classmethod
    def from_models(cls, relations: list["RelationModel"], action_configs: dict[int, "ActionConfig"]):
        """
        数据模型转换为监控项对象
        """

        results = []
        for relation in relations:
            if relation.config_id not in action_configs:
                config = {}
            else:
                config_obj = action_configs[relation.config_id]
                config = {
                    "id": config_obj.id,
                    "name": config_obj.name,
                    "desc": config_obj.desc,
                    "bk_biz_id": config_obj.bk_biz_id,
                    "plugin_id": config_obj.plugin_id,
                    "execute_config": config_obj.execute_config,
                }
            results.append(
                cls(
                    strategy_id=relation.strategy_id,
                    id=relation.id,
                    user_groups=relation.validated_user_groups,
                    user_type=relation.user_type,
                    signal=relation.signal,
                    config_id=relation.config_id,
                    config=config,
                    options=relation.options,
                    instance=relation,
                )
            )

        return results


class NoticeRelation(BaseActionRelation):
    """
    通知套餐关联关系
    """

    RELATE_TYPE = RelationModel.RelateType.NOTICE

    class Serializer(BaseActionRelation.Serializer):
        config = NotifyActionConfigSlz()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        if ActionSignal.ABNORMAL in self.signal and ActionSignal.NO_DATA not in self.signal:
            # 如果用户配置了异常通知，那么无数据通知也会默认打开
            self.signal.append(ActionSignal.NO_DATA)
        elif ActionSignal.ABNORMAL not in self.signal and ActionSignal.NO_DATA in self.signal:
            self.signal.remove(ActionSignal.NO_DATA)

        self.options.setdefault("assign_mode", [AssignMode.ONLY_NOTICE, AssignMode.BY_RULE])

        # 降噪配置
        self.options.setdefault("noise_reduce_config", {})
        noise_reduce_config = self.options["noise_reduce_config"]
        if noise_reduce_config.get("is_enabled", False):
            # 默认后台设置降噪的时间窗口
            noise_reduce_config["timedelta"] = settings.NOISE_REDUCE_TIMEDELTA
        # 通知是否携带图片
        self.options.setdefault("chart_image_enabled", True)
        self.options.setdefault("converge_config", {})
        converge_config = self.options["converge_config"]
        converge_config["is_enabled"] = True
        converge_config["timedelta"] = 60
        converge_config["count"] = 1
        # 通知默认防御维度
        converge_config["condition"] = [
            {"dimension": "strategy_id", "value": ["self"]},
            {"dimension": "dimensions", "value": ["self"]},
            {"dimension": "alert_level", "value": ["self"]},
            {"dimension": "signal", "value": ["self"]},
            {"dimension": "bk_biz_id", "value": ["self"]},
            {"dimension": "notice_receiver", "value": ["self"]},
            {"dimension": "notice_way", "value": ["self"]},
        ]
        # 防御方式：超出后汇总
        converge_config["converge_func"] = "collect"

        # 二级收敛配置
        if not converge_config.get("need_biz_converge", True):
            converge_config.pop("sub_converge_config", None)
        else:
            converge_config["sub_converge_config"] = {
                "timedelta": 60,
                "count": 2,
                "condition": [
                    {"dimension": "bk_biz_id", "value": ["self"]},
                    {"dimension": "notice_receiver", "value": ["self"]},
                    {"dimension": "notice_way", "value": ["self"]},
                    {"dimension": "alert_level", "value": ["self"]},
                    {"dimension": "signal", "value": ["self"]},
                ],
                "converge_func": "collect_alarm",
            }

    def to_dict(self) -> dict:
        data = super().to_dict()
        data["config"] = self.config
        return data

    @classmethod
    def delete_useless(cls, relation_ids: list[int]):
        """
        删除策略下多余的Action关联记录
        """
        relations = RelationModel.objects.filter(id__in=relation_ids)
        config_ids = relations.values_list("config_id", flat=True)
        relations.delete()
        ActionConfig.objects.filter(id__in=list(config_ids)).delete()

    def save(self):
        """
        根据配置新建或更新关联记录
        """
        action_config = ActionConfig()

        try:
            action_relation = RelationModel.objects.get(id=self.id, strategy_id=self.strategy_id)
        except RelationModel.DoesNotExist:
            pass
        else:
            action_config = ActionConfig.objects.filter(id=action_relation.config_id).first()

        action_config.name = _("告警通知")
        action_config.desc = _("通知套餐，策略ID: {}").format(self.strategy_id)
        action_config.bk_biz_id = 0
        action_config.plugin_id = ActionConfig.NOTICE_PLUGIN_ID
        action_config.execute_config = {"template_detail": self.config}
        action_config.save()

        self.config_id = action_config.id

        return super().save()

    def bulk_save(self, relations: dict[int, list[RelationModel]], action_configs: dict[int, ActionConfig]):
        """
        根据配置新建或更新关联记录,循环结束后批量创建或更新
        """
        action_relations = relations.get(self.strategy_id, [])
        create_or_update_datas = {"create_data": [], "update_data": []}
        username = get_global_user() or "unknown"
        for action_relation in action_relations:
            if self.id == action_relation.id:
                config_id = action_relation.config_id
                action_config = action_configs.get(config_id)
                if action_config:
                    action_config.name = _("告警通知")
                    action_config.desc = _("通知套餐，策略ID: {}").format(self.strategy_id)
                    action_config.bk_biz_id = 0
                    action_config.plugin_id = ActionConfig.NOTICE_PLUGIN_ID
                    action_config.execute_config = {"template_detail": self.config}
                    action_config.update_user = username
                    action_config.update_time = timezone.now()
                    create_or_update_datas["update_data"].append(
                        {
                            "cls": ActionConfig,
                            "keys": [
                                "name",
                                "desc",
                                "bk_biz_id",
                                "plugin_id",
                                "execute_config",
                                "update_user",
                                "update_time",
                            ],
                            "objs": [action_config],
                        }
                    )
                    break
        else:
            action_config = ActionConfig(
                name=_("告警通知"),
                desc=_("通知套餐，策略ID: {}").format(self.strategy_id),
                bk_biz_id=0,
                plugin_id=ActionConfig.NOTICE_PLUGIN_ID,
                execute_config={"template_detail": self.config},
                create_user=username,
                create_time=timezone.now(),
            )
            create_or_update_datas["create_data"].append({"cls": ActionConfig, "objs": [action_config]})

        parent_data = super().bulk_save(relations)
        create_or_update_datas["create_data"].extend(parent_data.get("create_data", []))
        create_or_update_datas["update_data"].extend(parent_data.get("update_data", []))

        return create_or_update_datas

    @classmethod
    def from_models(cls, relations: list["RelationModel"], action_configs: dict[int, "ActionConfig"]):
        """
        数据模型转换为监控项对象
        """

        results = []
        for relation in relations:
            if relation.config_id not in action_configs:
                config = {}
            else:
                config_obj = action_configs[relation.config_id]
                config = config_obj.execute_config["template_detail"]

            results.append(
                cls(
                    strategy_id=relation.strategy_id,
                    id=relation.id,
                    user_type=relation.user_type,
                    user_groups=relation.validated_user_groups,
                    signal=relation.signal,
                    config_id=relation.config_id,
                    config=config,
                    options=relation.options,
                    instance=relation,
                )
            )

        return results


class ActionRelation(BaseActionRelation):
    """
    处理套餐关联关系
    """

    RELATE_TYPE = RelationModel.RelateType.ACTION

    class Serializer(BaseActionRelation.Serializer):
        class OptionsSerializer(serializers.Serializer):
            converge_config = ConvergeConfigSlz()
            skip_delay = serializers.IntegerField(required=False, default=0)

            def validate_converge_config(self, data):
                # 默认防御维度
                data["condition"] = [
                    {"dimension": "action_info", "value": ["self"]},
                ]
                return data

        options = OptionsSerializer()


class Algorithm(AbstractConfig):
    """
    检测算法
    """

    class Serializer(serializers.Serializer):
        AlgorithmSerializers = {
            "Threshold": partial(ThresholdSerializer, allow_empty=True),
            "NewSeries": NewSeriesSerializer,
            "SimpleRingRatio": SimpleRingRatioSerializer,
            "AdvancedRingRatio": AdvancedRingRatioSerializer,
            "SimpleYearRound": SimpleYearRoundSerializer,
            "AdvancedYearRound": AdvancedYearRoundSerializer,
            "OsRestart": None,
            "ProcPort": None,
            "PingUnreachable": None,
            "YearRoundAmplitude": YearRoundAmplitudeSerializer,
            "YearRoundRange": YearRoundRangeSerializer,
            "RingRatioAmplitude": RingRatioAmplitudeSerializer,
            "IntelligentDetect": IntelligentDetectSerializer,
            "TimeSeriesForecasting": TimeSeriesForecastingSerializer,
            "AbnormalCluster": AbnormalClusterSerializer,
            "MultivariateAnomalyDetection": MultivariateAnomalyDetectionSerializer,
            "HostAnomalyDetection": HostAnomalyDetectionSerializer,
            "PartialNodes": None,
            "": None,
        }

        id = serializers.IntegerField(required=False)
        type = serializers.ChoiceField(allow_blank=True, choices=AlgorithmModel.ALGORITHM_CHOICES)
        level = serializers.IntegerField()
        unit_prefix = serializers.CharField(allow_blank=True, default="")
        config = serializers.JSONField()

        def validate(self, attrs):
            """
            校验算法配置详情
            """
            if attrs["type"] not in self.AlgorithmSerializers:
                raise ValidationError(_("不存在的检测算法{}").format(attrs["type"]))

            serializer_class = self.AlgorithmSerializers[attrs["type"]]
            if not serializer_class:
                return attrs

            serializer = serializer_class(data=attrs["config"])
            serializer.is_valid(raise_exception=True)
            attrs["config"] = serializer.validated_data
            return attrs

    def __init__(
        self,
        strategy_id: int,
        item_id: int,
        type: str,
        config: dict | list[list[dict]],
        level: int,
        unit_prefix: str = "",
        id: int = 0,
        instance: AlgorithmModel = None,
        **kwargs,
    ):
        self.id = id
        self.type = type
        self.config = config
        self.persist_route_service_name = False
        self.level = level
        self.unit_prefix = unit_prefix
        self.strategy_id = strategy_id
        self.item_id = item_id
        self.instance = instance

    def to_dict(self):
        return {
            "id": self.id,
            "type": self.type,
            "level": self.level,
            "config": self.config,
            "unit_prefix": self.unit_prefix,
        }

    def _create(self):
        clear_stale_strict_model(self.type, self.config)
        algorithm = AlgorithmModel.objects.create(
            type=self.type,
            config=self.config,
            unit_prefix=self.unit_prefix,
            strategy_id=self.strategy_id,
            item_id=self.item_id,
            level=self.level,
        )
        self.id = algorithm.id

    @staticmethod
    def _get_serializer_field_default(serializer_class, field_name: str):
        """
        获取算法配置 serializer 字段默认值。
        """
        if not serializer_class:
            return serializers.empty

        serializer = serializer_class()
        if not hasattr(serializer, "fields"):
            return serializers.empty

        field = serializer.fields.get(field_name)
        if not field or field.default is serializers.empty:
            return serializers.empty

        if callable(field.default):
            return field.default()
        return copy.deepcopy(field.default)

    @staticmethod
    def _get_ai_service_control_field_names(serializer_class) -> set:
        """
        获取当前算法 serializer 中由 AIServiceControlMixin 提供的控制字段。
        """
        if not serializer_class:
            return set()

        if isinstance(serializer_class, partial):
            serializer_class = serializer_class.func

        if not isinstance(serializer_class, type) or not issubclass(serializer_class, AIServiceControlMixin):
            return set()

        return set(AIServiceControlMixin().fields.keys())

    @classmethod
    def _merge_config_dict(cls, base_config: Mapping, request_config: Mapping, serializer_class=None) -> dict:
        """
        以数据库配置为基准合并请求配置，避免页面默认值覆盖后台调优参数。
        """
        merged_config = copy.deepcopy(base_config)

        for key, value in request_config.items():
            field_default = cls._get_serializer_field_default(serializer_class, key)
            if key in merged_config and field_default is not serializers.empty and value == field_default:
                continue

            if isinstance(merged_config.get(key), Mapping) and isinstance(value, Mapping):
                merged_config[key] = cls._merge_config_dict(merged_config[key], value)
            else:
                merged_config[key] = copy.deepcopy(value)

        return merged_config

    def _merge_with_db_config(self, algorithm: AlgorithmModel):
        """
        基于已有算法配置合并本次保存的配置。
        """
        if (
            algorithm.type != self.type
            or not isinstance(algorithm.config, Mapping)
            or not isinstance(self.config, Mapping)
        ):
            clear_stale_strict_model(self.type, self.config)
            return self.config

        serializer_class = self.Serializer.AlgorithmSerializers.get(self.type)
        merged_config = copy.deepcopy(self.config)

        if self.type == AlgorithmModel.AlgorithmChoices.IntelligentDetect and "alert_level_mode" not in self.config:
            for field_name in ("alert_level_mode", "alert_levels"):
                if field_name in algorithm.config:
                    merged_config[field_name] = copy.deepcopy(algorithm.config[field_name])

        if isinstance(algorithm.config.get("args"), Mapping) and isinstance(self.config.get("args"), Mapping):
            merged_config["args"] = {**copy.deepcopy(algorithm.config["args"]), **copy.deepcopy(self.config["args"])}

        ai_service_control_field_names = self._get_ai_service_control_field_names(serializer_class)
        if not ai_service_control_field_names:
            return merged_config

        base_ai_service_control_config = {
            key: value for key, value in algorithm.config.items() if key in ai_service_control_field_names
        }
        if is_strict_kpi(algorithm.type, algorithm.config) and not is_strict_kpi(self.type, self.config):
            # 切出严格方案时不继承其专用部署。同方案修正旧模型名时保留灰度开关。
            base_ai_service_control_config.pop("service_name", None)
            base_ai_service_control_config.pop("grey_to_bkfara", None)
        request_ai_service_control_config = {
            key: value for key, value in self.config.items() if key in ai_service_control_field_names
        }
        merged_ai_service_control_config = self._merge_config_dict(
            base_ai_service_control_config, request_ai_service_control_config, AIServiceControlMixin
        )

        merged_config.update(merged_ai_service_control_config)
        clear_stale_strict_model(self.type, merged_config)
        if self.persist_route_service_name:
            # On route rollback "default" is the saved model, not a serializer default to ignore.
            merged_config["service_name"] = self.config["service_name"]
        return merged_config

    def save(self):
        try:
            if self.id > 0:
                algorithm: AlgorithmModel = AlgorithmModel.objects.get(
                    id=self.id, strategy_id=self.strategy_id, item_id=self.item_id
                )
            else:
                self._create()
                return
        except AlgorithmModel.DoesNotExist:
            self._create()
        else:
            merged_config = self._merge_with_db_config(algorithm)
            algorithm.type = self.type
            algorithm.config = merged_config
            algorithm.unit_prefix = self.unit_prefix
            algorithm.level = self.level
            algorithm.save()

    @classmethod
    def from_models(cls, algorithms: list[AlgorithmModel]) -> list["Algorithm"]:
        """
        根据数据模型生成算法配置对象
        """
        return [
            Algorithm(
                id=algorithm.id,
                strategy_id=algorithm.strategy_id,
                item_id=algorithm.item_id,
                type=algorithm.type,
                config=algorithm.config,
                level=algorithm.level,
                unit_prefix=algorithm.unit_prefix,
                instance=algorithm,
            )
            for algorithm in algorithms
        ]


class Detect(AbstractConfig):
    """
    检测配置
    """

    class Serializer(serializers.Serializer):
        class TriggerConfig(serializers.Serializer):
            class Uptime(serializers.Serializer):
                class TimeRange(serializers.Serializer):
                    start = serializers.CharField(label="开始时间")
                    end = serializers.CharField(label="结束时间")

                time_ranges = TimeRange(label="生效时间范围", default=[], many=True, allow_empty=True)
                calendars = serializers.ListField(
                    label="不生效日历列表", allow_empty=True, default=[], child=serializers.IntegerField()
                )
                active_calendars = serializers.ListField(
                    label="生效日历列表", allow_empty=True, default=[], child=serializers.IntegerField()
                )

            count = serializers.IntegerField()
            check_window = serializers.IntegerField()
            uptime = Uptime(required=False)

        class RecoveryConfig(serializers.Serializer):
            check_window = serializers.IntegerField()
            status_setter = serializers.ChoiceField(
                required=False,
                choices=["recovery", "close", "recovery-nodata"],
                label="告警恢复目标状态",
                default="recovery",
            )

        id = serializers.IntegerField(required=False)
        level = serializers.IntegerField()
        expression = serializers.CharField(allow_blank=True, default="")
        trigger_config = TriggerConfig()
        recovery_config = RecoveryConfig()
        connector = serializers.CharField(allow_blank=True, default="")

        def validate_expression(self, value):
            if not value:
                return value
            try:
                parse_expression(value)
            except Exception as e:
                raise ValidationError(e)
            return value

    def __init__(
        self,
        strategy_id: int,
        level: int | str,
        trigger_config: dict,
        recovery_config: dict,
        expression: str = "",
        connector: str = "and",
        id: int = 0,
        instance: DetectModel = None,
        **kwargs,
    ):
        self.id = id
        self.level = int(level)
        self.expression = expression
        self.strategy_id = strategy_id
        self.trigger_config = trigger_config
        self.recovery_config = recovery_config
        self.connector = connector or "and"
        self.instance = instance

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "level": self.level,
            "expression": self.expression,
            "trigger_config": self.trigger_config,
            "recovery_config": self.recovery_config,
            "connector": self.connector,
        }

    def _create(self):
        detect = DetectModel.objects.create(
            strategy_id=self.strategy_id,
            level=self.level,
            expression=self.expression,
            trigger_config=self.trigger_config,
            recovery_config=self.recovery_config,
            connector=self.connector,
        )
        self.id = detect.id

    def save(self):
        try:
            if self.id > 0:
                detect: DetectModel = DetectModel.objects.get(id=self.id, strategy_id=self.strategy_id)
            else:
                self._create()
                return
        except DetectModel.DoesNotExist:
            self._create()
        else:
            detect.level = self.level
            detect.trigger_config = self.trigger_config
            detect.recovery_config = self.recovery_config
            detect.expression = self.expression
            detect.connector = self.connector
            detect.save()

    @classmethod
    def from_models(cls, detects: list["DetectModel"]) -> list["Detect"]:
        """
        数据模型转换为监控项对象
        """
        return [
            Detect(
                id=detect.id,
                strategy_id=detect.strategy_id,
                level=detect.level,
                expression=detect.expression,
                trigger_config=detect.trigger_config,
                recovery_config=detect.recovery_config,
                connector=detect.connector,
                instance=detect,
            )
            for detect in detects
        ]


class QueryConfig(AbstractConfig):
    """
    查询配置
    """

    index_set_id: int
    result_table_id: str
    data_label: str
    promql: str
    agg_method: str
    agg_interval: int
    agg_dimension: list[str]
    agg_condition: list[dict]
    metric_field: str
    unit: str
    time_field: str
    custom_event_name: str
    origin_config: dict
    intelligent_detect: dict
    values: list[str]

    # grafana图表来源
    dashboard_uid: str
    panel_id: int
    ref_id: str
    variables: dict[str, list[str]]
    snapshot_config: dict[str, Any]

    QueryConfigSerializerMapping = {
        (DataSourceLabel.BK_MONITOR_COLLECTOR, DataTypeLabel.TIME_SERIES): BkMonitorTimeSeriesSerializer,
        (DataSourceLabel.BK_MONITOR_COLLECTOR, DataTypeLabel.LOG): BkMonitorLogSerializer,
        (DataSourceLabel.BK_MONITOR_COLLECTOR, DataTypeLabel.EVENT): BkMonitorEventSerializer,
        (DataSourceLabel.BK_LOG_SEARCH, DataTypeLabel.TIME_SERIES): BkLogSearchTimeSeriesSerializer,
        (DataSourceLabel.BK_LOG_SEARCH, DataTypeLabel.LOG): BkLogSearchLogSerializer,
        (DataSourceLabel.CUSTOM, DataTypeLabel.TIME_SERIES): CustomTimeSeriesSerializer,
        (DataSourceLabel.CUSTOM, DataTypeLabel.EVENT): CustomEventSerializer,
        (DataSourceLabel.BK_DATA, DataTypeLabel.TIME_SERIES): BkDataTimeSeriesSerializer,
        (DataSourceLabel.BK_FTA, DataTypeLabel.EVENT): BkFtaEventSerializer,
        (DataSourceLabel.BK_FTA, DataTypeLabel.ALERT): BkFtaAlertSerializer,
        (DataSourceLabel.BK_MONITOR_COLLECTOR, DataTypeLabel.ALERT): BkMonitorAlertSerializer,
        (DataSourceLabel.BK_APM, DataTypeLabel.TIME_SERIES): BkApmTimeSeriesSerializer,
        (DataSourceLabel.BK_APM, DataTypeLabel.LOG): BkApmTraceSerializer,
        (DataSourceLabel.PROMETHEUS, DataTypeLabel.TIME_SERIES): PrometheusTimeSeriesSerializer,
        (DataSourceLabel.DASHBOARD, DataTypeLabel.TIME_SERIES): GrafanaTimeSeriesSerializer,
    }

    def __init__(
        self,
        strategy_id: int,
        item_id: int,
        data_source_label: str,
        data_type_label: str,
        alias: str,
        id: int = 0,
        metric_id: str = "",
        instance: QueryConfigModel = None,
        **kwargs,
    ):
        self.strategy_id = strategy_id
        self.item_id = item_id
        self.data_source_label = data_source_label
        self.data_type_label = data_type_label
        self.alias = alias
        self.id = id
        self.metric_id = metric_id or ""
        self.instance = instance
        self.intelligent_detect_in_request = "intelligent_detect" in kwargs
        # 存量脏数据自愈 + 写入兜底：custom/event 未显式提供 custom_event_name 时，按 metric_id 补齐。
        # metric_id 格式为 custom.event.<结果表>.<事件名|__INDEX__>，事件名本身可能包含点，
        # 因此必须用 result_table_id 精确剥离前缀而不能按点切分；前缀不匹配时不猜测（保持缺省）。
        # 显式传空串表示"整个事件源"，不做覆盖。
        if (
            data_source_label == DataSourceLabel.CUSTOM
            and data_type_label == DataTypeLabel.EVENT
            and "custom_event_name" not in kwargs
        ):
            prefix = f"{DataSourceLabel.CUSTOM}.{DataTypeLabel.EVENT}.{kwargs.get('result_table_id') or ''}."
            metric_suffix = self.metric_id[len(prefix) :] if self.metric_id.startswith(prefix) else ""
            if metric_suffix:
                kwargs["custom_event_name"] = "" if metric_suffix == "__INDEX__" else metric_suffix
        serializer_class = self.get_serializer_class(data_source_label, data_type_label)
        serializer = serializer_class(data=kwargs)
        serializer.is_valid(raise_exception=True)

        for field, value in serializer.validated_data.items():
            setattr(self, field, value)

    @classmethod
    def get_serializer_class(cls, data_source_label: str, data_type_label: str) -> type[QueryConfigSerializer]:
        return cls.QueryConfigSerializerMapping[(data_source_label, data_type_label)]

    def get_metric_id(self):
        return get_metric_id(
            data_source_label=self.data_source_label,
            data_type_label=self.data_type_label,
            result_table_id=getattr(self, "result_table_id", ""),
            index_set_id=getattr(self, "index_set_id", ""),
            metric_field=getattr(self, "metric_field", ""),
            custom_event_name=getattr(self, "custom_event_name", ""),
            alert_name=getattr(self, "alert_name", ""),
            bkmonitor_strategy_id=getattr(self, "bkmonitor_strategy_id", ""),
            promql=getattr(self, "promql", ""),
        )

    def to_dict(self):
        # 自动生成metric_id
        if not self.metric_id:
            self.metric_id = self.get_metric_id()

        result = {
            "data_source_label": self.data_source_label,
            "data_type_label": self.data_type_label,
            "alias": self.alias,
            "metric_id": self.metric_id,
            "id": self.id,
        }

        for field in self.get_serializer_class(self.data_source_label, self.data_type_label)().get_config_field_names():
            if not hasattr(self, field):
                continue

            value = getattr(self, field)

            # 监控条件的值默认转换为字符串
            if field == "agg_condition":
                for condition in value:
                    if not isinstance(condition["value"], list):
                        condition["value"] = [condition["value"]]

            result[field] = value
        return result

    def _create(self):
        serializer = self.get_serializer_class(self.data_source_label, self.data_type_label)(data=self.to_dict())
        serializer.is_valid(raise_exception=True)
        obj = QueryConfigModel.objects.create(
            strategy_id=self.strategy_id,
            item_id=self.item_id,
            data_source_label=self.data_source_label,
            data_type_label=self.data_type_label,
            metric_id=self.metric_id,
            alias=self.alias,
            config=serializer.validated_data,
        )
        self.id = obj.id

    def save(self, instance=None):
        self._clean_empty_dimension()
        self.supplement_adv_condition_dimension(instance)

        try:
            if self.id > 0:
                query_config: QueryConfigModel = QueryConfigModel.objects.get(
                    id=self.id, item_id=self.item_id, strategy_id=self.strategy_id
                )
            else:
                self._create()
                return
        except QueryConfigModel.DoesNotExist:
            self._create()
            return

        serializer = self.get_serializer_class(self.data_source_label, self.data_type_label)(data=self.to_dict())
        serializer.is_valid(raise_exception=True)
        data = {
            "alias": self.alias,
            "data_source_label": self.data_source_label,
            "data_type_label": self.data_type_label,
            "metric_id": self.metric_id,
            "config": serializer.validated_data,
        }
        for field, value in data.items():
            setattr(query_config, field, value)
        query_config.save()

    @classmethod
    def from_models(cls, query_configs: list[QueryConfigModel]) -> list["QueryConfig"]:
        """
        根据数据模型获取查询配置对象
        """
        records = []
        for query_config in query_configs:
            record = QueryConfig(
                id=query_config.id,
                strategy_id=query_config.strategy_id,
                item_id=query_config.item_id,
                alias=query_config.alias,
                data_source_label=query_config.data_source_label,
                data_type_label=query_config.data_type_label,
                metric_id=query_config.metric_id,
                instance=query_config,
                **query_config.config,
            )

            records.append(record)
        return records

    def supplement_adv_condition_dimension(self, instance=None, *, bk_biz_id: int | None = None):
        """
        高级条件补全维度
        """
        if not hasattr(self, "agg_dimension"):
            return
        if instance is not None:
            # 多指标时，不进行维度补充
            if len(instance.query_configs) > 1:
                return
        data_source = load_data_source(self.data_source_label, self.data_type_label)
        has_advance_method = False
        dimensions = set()
        for condition in self.agg_condition:
            if condition["method"] in data_source.ADVANCE_CONDITION_METHOD:
                has_advance_method = True
            # 数值型字段，不需要进行聚合分组
            if condition["method"] in ["gt", "gte", "lt", "lte", "eq", "neq"]:
                continue
            dimensions.add(condition["key"])

        if not has_advance_method:
            return
        # 日志只有黑名单业务按条件字段分组后过滤，其余走 UnifyQuery 直接下推条件，补维度只会按日志正文等字段产生高基数分组。
        # 黑名单业务的聚类查询同样走 UnifyQuery，仍按黑名单补维度；查不到业务时保持补维度。
        if self.data_source_label == DataSourceLabel.BK_LOG_SEARCH:
            if bk_biz_id is None:
                bk_biz_id = (
                    StrategyModel.objects.filter(id=self.strategy_id).values_list("bk_biz_id", flat=True).first()
                )
            if bk_biz_id is not None and not data_source.is_unify_query_black_biz(bk_biz_id):
                # 只有查询会丢掉的字段才留在维度里。顶层 bk_collect_config_id 会下推，不能补成维度。
                dimensions = {key for key in dimensions if data_source.drops_where_key(key)}
                if not dimensions:
                    return
        self.agg_dimension = list(set(self.agg_dimension) | dimensions)

    def _clean_empty_dimension(self):
        """
        清理空维度
        """
        if not hasattr(self, "agg_dimension"):
            return

        self.agg_dimension = [dimension for dimension in self.agg_dimension if dimension]


QUERY_OUTPUT_CONFIG_EMPTY = object()


class Item(AbstractConfig):
    """
    监控项配置
    """

    # 这些数据源的 access 数据维度由查询分组和高级条件补维决定。
    NO_DATA_STRUCTURED_SOURCES = frozenset(
        {
            (DataSourceLabel.BK_MONITOR_COLLECTOR, DataTypeLabel.TIME_SERIES),
            (DataSourceLabel.BK_MONITOR_COLLECTOR, DataTypeLabel.LOG),
            (DataSourceLabel.BK_LOG_SEARCH, DataTypeLabel.TIME_SERIES),
            (DataSourceLabel.BK_LOG_SEARCH, DataTypeLabel.LOG),
            (DataSourceLabel.BK_DATA, DataTypeLabel.TIME_SERIES),
            (DataSourceLabel.CUSTOM, DataTypeLabel.TIME_SERIES),
            (DataSourceLabel.BK_APM, DataTypeLabel.TIME_SERIES),
            (DataSourceLabel.BK_APM, DataTypeLabel.LOG),
        }
    )
    # access 的 TopoNodeFuller 可在查询后补充这些字段。
    NO_DATA_ACCESS_DIMENSIONS = frozenset(
        {"bk_host_id", "bk_target_ip", "bk_target_cloud_id", "bk_topo_node", "bk_target_service_instance_id"}
    )

    class Serializer(serializers.Serializer):
        class TargetSerializer(serializers.Serializer):
            field = serializers.CharField()
            value = serializers.ListField(child=serializers.DictField(), allow_empty=False)
            method = serializers.CharField()

            def validate(self, attrs: dict):
                attrs["value"] = [v for v in attrs["value"] if v]
                return attrs

        class FunctionSerializer(serializers.Serializer):
            class FunctionParamsSerializer(serializers.Serializer):
                id = serializers.CharField()
                value = serializers.CharField()

            id = serializers.CharField()
            params = serializers.ListField(child=serializers.DictField(), allow_empty=True)

        id = serializers.IntegerField(default=0)
        name = serializers.CharField()
        expression = serializers.CharField(allow_blank=True, default="")
        functions = serializers.ListField(allow_empty=True, default=[], child=FunctionSerializer())
        origin_sql = serializers.CharField(allow_blank=True, default="")
        target = serializers.ListField(
            allow_empty=True, child=serializers.ListField(child=TargetSerializer(), allow_empty=True)
        )
        no_data_config = serializers.DictField()

        query_configs = serializers.ListField(allow_empty=False)
        algorithms = Algorithm.Serializer(many=True)
        metric_type = serializers.CharField(allow_blank=True, default="")
        query_output_config = serializers.DictField(required=False, allow_null=True)
        # time_delay 和 access_lookback_periods 只允许后台修改，不接受接口入参。
        # time_delay = serializers.IntegerField(default=0)

        def validate(self, attrs):
            query_configs = attrs["query_configs"]
            modes = [config.get("expression_mode") for config in query_configs]
            if any(modes):
                if len(query_configs) < 2 or not all(
                    (config.get("data_source_label"), config.get("data_type_label"), config.get("expression_mode"))
                    == ("prometheus", "time_series", "promql")
                    for config in query_configs
                ):
                    raise ValidationError(detail="PromQL expression mode requires all queries to be Prometheus")
                try:
                    compile_promql_expression(query_configs, attrs["expression"])
                except ValueError as exc:
                    raise ValidationError(detail=str(exc)) from exc
            return attrs

    def __init__(
        self,
        strategy_id: int,
        name: str,
        no_data_config: dict,
        target: list = None,
        expression: str = "",
        functions: list = None,
        origin_sql: str = "",
        id: int = 0,
        query_configs: list[dict] = None,
        algorithms: list[dict] = None,
        metric_type: str = "",
        instance: ItemModel = None,
        time_delay: int = None,
        query_output_config=QUERY_OUTPUT_CONFIG_EMPTY,
        access_lookback_periods=serializers.empty,
        **kwargs,
    ):
        self.functions = functions or []
        self.name = name
        self.no_data_config = no_data_config
        self.target: list[list[dict]] = target or [[]]
        self.expression = expression
        self.origin_sql = origin_sql
        self.query_configs: list[QueryConfig] = [QueryConfig(strategy_id, id, **c) for c in query_configs or []]
        self.algorithms: list[Algorithm] = [Algorithm(strategy_id, id, **c) for c in algorithms or []]
        self.strategy_id = strategy_id
        self.id = id
        self.instance = instance
        self.time_delay = time_delay or 0
        self.access_lookback_periods = access_lookback_periods
        if access_lookback_periods is not serializers.empty:
            self.access_lookback_periods = serializers.IntegerField(allow_null=True, min_value=1).run_validation(
                access_lookback_periods
            )
        self.query_output_config = (
            query_output_config
            if query_output_config is QUERY_OUTPUT_CONFIG_EMPTY or query_output_config is None
            else self.normalize_query_output_config(query_output_config)
        )
        if isinstance(self.query_output_config, dict):
            self.validate_query_output_compatibility(self.query_output_config)
        self.persist_route_time_delay = False

        if metric_type:
            self.metric_type = metric_type
        else:
            self.metric_type = self.query_configs[0].data_type_label if self.query_configs else ""

    @property
    def id(self):
        return self._id

    @id.setter
    def id(self, value):
        self._id = value
        for obj in chain(self.query_configs, self.algorithms):
            obj.item_id = value

    @property
    def strategy_id(self):
        return self._strategy_id

    @strategy_id.setter
    def strategy_id(self, value):
        self._strategy_id = value
        for obj in chain(self.query_configs, self.algorithms):
            obj.strategy_id = value

    @property
    def public_dimensions(self):
        # 公共维度
        return list(
            reduce(
                lambda x, y: x & y,
                [set(getattr(query_config, "agg_dimension", [])) for query_config in self.query_configs],
            )
        )

    def normalize_query_dimensions(self, bk_biz_id: int | None) -> None:
        """基于最终查询集合补齐保存时需要的维度。"""
        for query_config in self.query_configs:
            query_config._clean_empty_dimension()
            query_config.supplement_adv_condition_dimension(self, bk_biz_id=bk_biz_id)

    def align_no_data_dimensions(self, bk_biz_id: int | None) -> None:
        """移除确定不会出现在无数据检测输入中的维度。"""
        if not isinstance(self.no_data_config, dict):
            return
        dimensions = self.no_data_config.get("agg_dimension")
        if not isinstance(dimensions, list) or not dimensions or not self.query_configs:
            return
        if any(
            (query.data_source_label, query.data_type_label) not in self.NO_DATA_STRUCTURED_SOURCES
            or not hasattr(query, "agg_dimension")
            or getattr(query, "agg_method", "").upper() == AGG_METHOD_REAL_TIME
            for query in self.query_configs
        ):
            # PromQL、Grafana 和实时查询的输出维度无法从配置静态确定。
            return

        available_dimensions = set(self.NO_DATA_ACCESS_DIMENSIONS)
        for query in self.query_configs:
            available_dimensions.update(query.agg_dimension)
            if (query.data_source_label, query.data_type_label) == (
                DataSourceLabel.BK_MONITOR_COLLECTOR,
                DataTypeLabel.LOG,
            ):
                # 日志关键字查询可按目标拓扑聚合，在运行时生成节点维度。
                available_dimensions.update({"bk_obj_id", "bk_inst_id"})
            data_source = load_data_source(query.data_source_label, query.data_type_label)
            if (
                query.data_source_label == DataSourceLabel.BK_LOG_SEARCH
                and bk_biz_id is not None
                and not data_source.is_unify_query_black_biz(bk_biz_id)
            ):
                # 日志查询已下推条件，条件字段不会因此成为输出维度。
                continue
            if any(
                condition.get("_origin_method", condition["method"]) in data_source.ADVANCE_CONDITION_METHOD
                for condition in query.agg_condition
            ):
                # 查询后过滤可能将所有条件字段加到运行时分组中。
                available_dimensions.update(condition["key"] for condition in query.agg_condition)

        kept_dimensions = [dimension for dimension in dimensions if dimension in available_dimensions]
        if kept_dimensions != dimensions:
            self.no_data_config = {**self.no_data_config, "agg_dimension": kept_dimensions}

    def to_dict(self):
        if self.metric_type:
            metric_type = self.metric_type
        else:
            metric_type = self.query_configs[0].data_type_label
        data = {
            "id": self.id,
            "name": self.name,
            "no_data_config": self.no_data_config,
            "target": self.target,
            "expression": self.expression,
            "functions": self.functions,
            "origin_sql": self.origin_sql,
            "query_configs": [query_config.to_dict() for query_config in self.query_configs],
            "algorithms": [algorithm.to_dict() for algorithm in self.algorithms],
            "metric_type": metric_type,
            "time_delay": self.time_delay,
        }
        if self.query_output_config is not QUERY_OUTPUT_CONFIG_EMPTY:
            data["query_output_config"] = self.query_output_config
        if self.access_lookback_periods is not serializers.empty and self.access_lookback_periods is not None:
            data["access_lookback_periods"] = self.access_lookback_periods
        return data

    @staticmethod
    def normalize_query_output_config(config: dict) -> dict:
        if not isinstance(config, dict):
            raise ValidationError(detail="query_output_config 必须为对象")

        response_contract = config.get("response_contract", "")
        legacy_output_ref = config.get("legacy_output_ref", "")
        if not isinstance(response_contract, str):
            raise ValidationError(detail="query_output_config.response_contract 必须为字符串")
        if not isinstance(legacy_output_ref, str):
            raise ValidationError(detail="query_output_config.legacy_output_ref 必须为字符串")
        response_contract = response_contract.strip()
        legacy_output_ref = legacy_output_ref.strip()
        if legacy_output_ref and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", legacy_output_ref):
            raise ValidationError(detail=f"命名输出引用不是合法标识符: {legacy_output_ref}")

        raw_output_list = config.get("output_list")
        if not isinstance(raw_output_list, list):
            raise ValidationError(detail="query_output_config.output_list 必须为数组")
        max_outputs = int(getattr(settings, "NAMED_OUTPUT_MAX_COUNT", 4))
        if len(raw_output_list) > max_outputs:
            raise ValidationError(
                detail=(
                    f"命名输出最多支持 {max_outputs} 个，当前配置了 {len(raw_output_list)} 个。"
                    "如需支持更多输出，请同步调整两侧配置："
                    "1) 平台侧：配置环境变量 BKAPP_SETTINGS_NAMED_OUTPUT_MAX_COUNT（对应 settings.NAMED_OUTPUT_MAX_COUNT）；"
                    "2) UQ 侧：调大 defaultNamedOutputSettings 的 MaxOutputs（默认 4），并保证两侧取值一致。"
                )
            )
        output_list = []
        references = set()
        for output in raw_output_list:
            if not isinstance(output, dict):
                raise ValidationError(detail="query_output_config.output_list 条目必须为对象")
            reference_name = output.get("reference_name", "")
            expression = output.get("expression", "")
            if not isinstance(reference_name, str) or not isinstance(expression, str):
                raise ValidationError(detail="命名输出引用和表达式必须为字符串")
            reference_name = reference_name.strip()
            expression = expression.strip()
            if not reference_name or not expression:
                raise ValidationError(detail="命名输出引用和表达式不能为空")
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", reference_name):
                raise ValidationError(detail=f"命名输出引用不是合法标识符: {reference_name}")
            if reference_name in references:
                raise ValidationError(detail=f"命名输出引用重复: {reference_name}")
            references.add(reference_name)
            output_list.append({"reference_name": reference_name, "expression": expression})

        if response_contract != "named_outputs/v1":
            raise ValidationError(detail=f"不支持的命名输出契约: {response_contract}")
        if not legacy_output_ref or legacy_output_ref not in references:
            raise ValidationError(detail=f"legacy_output_ref 不存在: {legacy_output_ref}")

        return {
            "response_contract": response_contract,
            "legacy_output_ref": legacy_output_ref,
            "output_list": output_list,
        }

    @staticmethod
    def normalize_output_expression(expression: str) -> str:
        return re.sub(r"\s+", "", expression)

    def validate_query_output_compatibility(self, config: dict):
        aliases = {
            self.normalize_output_expression(query_config.alias)
            for query_config in self.query_configs
            if query_config.alias
        }
        legacy_output_ref = config["legacy_output_ref"]
        effective_metric_merge = self.normalize_output_expression(
            add_expression_functions(self.expression, self.functions)
        )

        for output in config["output_list"]:
            expression = self.normalize_output_expression(output["expression"])
            if output["reference_name"] == legacy_output_ref:
                if expression != effective_metric_merge:
                    raise ValidationError(detail="query_output_config 的 legacy 输出表达式必须匹配当前查询表达式和函数")
            elif expression not in aliases:
                raise ValidationError(
                    detail="query_output_config 的非 legacy 输出表达式必须是当前 query alias 的 identity 表达式"
                )

    @staticmethod
    def update_query_output_meta(meta, query_output_config) -> dict:
        if meta is None or (isinstance(meta, list) and not meta):
            meta = {}
        if not isinstance(meta, dict):
            raise ValidationError(detail="ItemModel.meta 历史值不是对象，禁止覆盖")

        updated_meta = copy.deepcopy(meta)
        if query_output_config is None:
            updated_meta.pop("query_output_config", None)
        else:
            updated_meta["query_output_config"] = copy.deepcopy(query_output_config)
        return updated_meta

    def to_unify_query_config(self):
        """
        生成统一查询配置
        """
        # 查询配置生成
        query_list = []
        for query_config in self.query_configs:
            # 查询条件格式转换
            conditions = {"field_list": [], "condition_list": []}
            for condition in query_config.agg_condition:
                if conditions["field_list"]:
                    conditions["condition_list"].append(condition.get("condition", "and"))

                value = condition["value"] if isinstance(condition["value"], list) else [condition["value"]]
                conditions["field_list"].append(
                    {"field_name": condition["key"], "value": value, "op": condition["method"]}
                )
            query = {
                "table_id": query_config.result_table_id,
                "field_name": query_config.metric_field,
                "aggregate_method_list": [{"method": query_config.agg_method, "args_list": []}],
                "reference_name": query_config.alias,
                "dimensions": query_config.agg_dimension,
                "driver": "influxdb",
                "time_field": getattr(query_config, "time_field", "time"),
                "conditions": conditions,
            }

            query["keep_columns"] = ["_time", query["reference_name"], *query_config.agg_dimension]
            if query_config.agg_interval:
                query["interval"] = f"{query_config.agg_interval}s"
            query_list.append(query)

        config = {
            "query_list": query_list,
            "metric_merge": add_expression_functions(self.expression, self.functions),
            "join_on": self.public_dimensions,
            "order_by": ["-time"],
            "keep_columns": ["_result", "_time", *[query["reference_name"] for query in query_list]],
        }
        if isinstance(self.query_output_config, dict):
            config.update(self.query_output_config)
        return config

    @classmethod
    def delete_useless(cls, useless_item_ids: list[int]):
        """
        删除策略下多余的Item记录
        """
        AlgorithmModel.objects.filter(item_id__in=useless_item_ids).delete()
        QueryConfigModel.objects.filter(item_id__in=useless_item_ids).delete()

    @staticmethod
    def truncate_name(name: str) -> str:
        """截断到 ItemModel.name 字段长度。

        编辑页会按表达式展开监控项名，多指标 PromQL 公式经常超过 varchar(256)。
        创建路径原本就会截断，更新路径必须对齐，否则 MySQL 1406 会把整次保存打成 DataError。
        """
        max_length = ItemModel._meta.get_field("name").max_length
        return (name or "")[:max_length]

    def _create(self):
        data = self.to_dict()
        data.pop("id", None)
        data.pop("query_configs", None)
        data.pop("algorithms", None)
        query_output_config = data.pop("query_output_config", QUERY_OUTPUT_CONFIG_EMPTY)
        if query_output_config is not QUERY_OUTPUT_CONFIG_EMPTY:
            data["meta"] = self.update_query_output_meta(None, query_output_config)
        data["name"] = self.truncate_name(data.get("name", ""))
        self.name = data["name"]
        item = ItemModel.objects.create(strategy_id=self.strategy_id, **data)
        self.id = item.id
        return item

    def save_algorithms(self, *, preserve_ids: bool = False) -> None:
        """保存算法集合；局部更新保留已匹配的 ID，完整保存沿用按位置复用的行为。"""
        if preserve_ids:
            # patch 已在锁内按身份匹配；只删除未匹配记录，不能再次按位置分配 ID。
            algorithm_ids: set[int] = {algorithm.id for algorithm in self.algorithms if algorithm.id > 0}
            AlgorithmModel.objects.filter(strategy_id=self.strategy_id, item_id=self.id).exclude(
                id__in=algorithm_ids
            ).delete()
        else:
            self.reuse_exists_records(
                AlgorithmModel,
                AlgorithmModel.objects.filter(strategy_id=self.strategy_id, item_id=self.id).only("id").order_by("id"),
                self.algorithms,
                Algorithm,
            )

        for algo in self.algorithms:
            algo.save()

    def save_query_configs(self) -> None:
        self.reuse_exists_records(
            QueryConfigModel,
            QueryConfigModel.objects.filter(strategy_id=self.strategy_id, item_id=self.id).only("id").order_by("id"),
            self.query_configs,
            QueryConfig,
        )

        for query_config in self.query_configs:
            query_config.save(self)

    def save(self):
        self.name = self.truncate_name(self.name)
        try:
            if self.id > 0:
                item: ItemModel = ItemModel.objects.get(id=self.id, strategy_id=self.strategy_id)
                if self.query_output_config is QUERY_OUTPUT_CONFIG_EMPTY and isinstance(item.meta, dict):
                    current_query_output_config = item.meta.get("query_output_config")
                    if current_query_output_config is not None:
                        try:
                            current_query_output_config = self.normalize_query_output_config(
                                current_query_output_config
                            )
                            self.validate_query_output_compatibility(current_query_output_config)
                        except ValidationError as error:
                            raise ValidationError(
                                detail=(
                                    "当前查询与已保存的 query_output_config 不兼容；"
                                    "请通过完整 API 同步更新 query_output_config，或显式传 null 删除"
                                )
                            ) from error
                item.name = self.name
                item.no_data_config = self.no_data_config
                item.target = self.target
                item.expression = self.expression
                item.functions = self.functions
                item.origin_sql = self.origin_sql
                item.metric_type = self.metric_type
                if self.time_delay or self.persist_route_time_delay:
                    item.time_delay = self.time_delay
                if self.query_output_config is not QUERY_OUTPUT_CONFIG_EMPTY:
                    item.meta = self.update_query_output_meta(item.meta, self.query_output_config)
                if self.access_lookback_periods is not serializers.empty:
                    item.access_lookback_periods = self.access_lookback_periods
                item.save()
            else:
                item = self._create()
        except ItemModel.DoesNotExist:
            item = self._create()

        # 复用旧的记录
        self.save_algorithms()
        self.save_query_configs()

        item.save()

    @classmethod
    def from_models(
        cls,
        items: list["ItemModel"],
        algorithms: dict[int, list[AlgorithmModel]],
        query_configs: dict[int, list[QueryConfigModel]],
    ) -> list["Item"]:
        """
        数据模型转换为监控项对象
        """
        records = []
        for item in items:
            record = Item(
                id=item.id,
                strategy_id=item.strategy_id,
                name=item.name,
                expression=item.expression,
                functions=item.functions,
                origin_sql=item.origin_sql,
                no_data_config=item.no_data_config,
                target=item.target,
                metric_type=item.metric_type,
                instance=item,
                time_delay=item.time_delay,
                access_lookback_periods=item.access_lookback_periods,
            )
            record.algorithms = Algorithm.from_models(algorithms[item.id])
            record.query_configs = QueryConfig.from_models(query_configs[item.id])
            if isinstance(item.meta, dict) and "query_output_config" in item.meta:
                record.query_output_config = record.normalize_query_output_config(item.meta["query_output_config"])
                record.validate_query_output_compatibility(record.query_output_config)
            records.append(record)

        return records


class _Empty:
    """用于区分"字段未传"与"显式传 None"的 sentinel 对象。"""


ISSUE_CONFIG_EMPTY = _Empty()


class IssueConfig:
    """Issues 聚合配置，挂在 Strategy 对象上，与 ActionRelation 并列。

    生命周期完全由 Strategy.save() / Strategy.delete() 驱动，
    不应通过 StrategyIssueConfigService.save() 对外操作。

    校验逻辑（跨模型约束 + 字段级合法性）内聚在 validate() 方法中，
    由 Strategy.save_issue_config() 在保存前统一调用，
    可平替 SaveStrategyV2Resource.validate_issue_config。
    """

    VALID_CONDITION_METHODS = {"eq", "neq", "include", "exclude", "reg", "nreg"}

    class Serializer(serializers.Serializer):
        is_enabled = serializers.BooleanField(default=True)
        aggregate_dimensions = serializers.ListField(child=serializers.CharField(), default=list)
        conditions = serializers.ListField(default=list)
        alert_levels = serializers.ListField(child=serializers.IntegerField(), default=list)

    def __init__(self, strategy_id: int = 0, bk_biz_id: int = 0, **kwargs):
        self.strategy_id = strategy_id
        self.bk_biz_id = bk_biz_id
        self.is_enabled = kwargs.get("is_enabled", True)
        self.aggregate_dimensions = kwargs.get("aggregate_dimensions", [])
        self.conditions = kwargs.get("conditions", [])
        self.alert_levels = kwargs.get("alert_levels", [])

    @classmethod
    def from_model(cls, config_model) -> "IssueConfig":
        return cls(
            strategy_id=config_model.strategy_id,
            bk_biz_id=config_model.bk_biz_id,
            is_enabled=config_model.is_enabled,
            aggregate_dimensions=config_model.aggregate_dimensions,
            conditions=config_model.conditions,
            alert_levels=config_model.alert_levels,
        )

    def to_dict(self) -> dict:
        return {
            "is_enabled": self.is_enabled,
            "aggregate_dimensions": self.aggregate_dimensions,
            "conditions": self.conditions,
            "alert_levels": self.alert_levels,
        }

    def validate(self, strategy: "Strategy") -> None:
        """校验 issue_config 的跨模型约束 + 字段级合法性。

        - alert_levels 必须为 [1,2,3] 的非空子集
        - aggregate_dimensions 必须是策略 public_dimensions 的子集
        - conditions.key 必须属于生效维度集合；method 必须合法；必填字段完整

        直接从 strategy.public_dimensions 计算，不依赖 strategy.id 或缓存，
        新建策略（id=0）也能正确校验。
        """
        if not self.alert_levels or not set(self.alert_levels).issubset({1, 2, 3}):
            raise ValidationError(detail=_("alert_levels 必须为 [1,2,3] 的非空子集"))

        public_dims = set(strategy.public_dimensions)

        if self.aggregate_dimensions:
            invalid = set(self.aggregate_dimensions) - public_dims
            if invalid:
                raise ValidationError(
                    detail=_(
                        "aggregate_dimensions 包含策略公共维度之外的字段: {invalid}，"
                        "当前策略 public_dimensions 为: {public_dims}"
                    ).format(invalid=invalid, public_dims=public_dims)
                )

        effective_dims = set(self.aggregate_dimensions) if self.aggregate_dimensions else public_dims
        for cond in self.conditions:
            self._validate_condition_item(cond, effective_dims)

    @classmethod
    def _validate_condition_item(cls, cond, effective_dimensions: set) -> None:
        """校验单条 condition 的结构与字段合法性。"""
        if not isinstance(cond, dict):
            raise ValidationError(detail=f"conditions 条目必须为 dict，当前为 {type(cond)}")

        required_keys = {"key", "method", "value"}
        missing = required_keys - set(cond.keys())
        if missing:
            raise ValidationError(detail=f"conditions 条目缺少字段: {sorted(missing)}")

        key = cond.get("key")
        method = cond.get("method")
        value = cond.get("value")

        if not isinstance(key, str) or not key:
            raise ValidationError(detail="conditions.key 必须为非空字符串")
        if method not in cls.VALID_CONDITION_METHODS:
            raise ValidationError(detail=f"不支持的 method: {method}")
        if value is None:
            raise ValidationError(detail="conditions.value 不能为空")
        if key not in effective_dimensions:
            raise ValidationError(detail=f"conditions.key={key} 不在可用维度集合中")

    def save(self, strategy_id: int, bk_biz_id: int):
        """创建或更新 StrategyIssueConfig，由 Strategy.save_issue_config() 调用。

        issue_config 没有启停交互，is_enabled=False 按关闭处理，直接删除已有记录。
        """
        if not self.is_enabled:
            self.delete(strategy_id)
            return
        from bkmonitor.models.issue import StrategyIssueConfig

        defaults = {
            "bk_biz_id": bk_biz_id,
            "is_enabled": self.is_enabled,
            "is_deleted": False,
            "aggregate_dimensions": self.aggregate_dimensions,
            "conditions": self.conditions,
            "alert_levels": self.alert_levels,
        }
        # full_clean(validate_unique=False) 触发 StrategyIssueConfig.clean()，
        # 兜底校验 alert_levels 等字段级约束，防 clean() 将来新增规则时再次漏掉。
        temp = StrategyIssueConfig(strategy_id=strategy_id, **defaults)
        temp.full_clean(validate_unique=False)

        # 用 origin_objects 看到软删除行（base 路径删除会保留 is_deleted=True），
        # 否则 update_or_create 找不到行、插入会撞 strategy_id 唯一约束。
        StrategyIssueConfig.origin_objects.update_or_create(
            strategy_id=strategy_id,
            defaults=defaults,
        )

    @staticmethod
    def delete(strategy_id: int):
        from bkmonitor.models.issue import StrategyIssueConfig

        StrategyIssueConfig.objects.filter(strategy_id=strategy_id).delete()


class Strategy(AbstractConfig):
    """
    策略 数据结构
    """

    version = "v2"

    ExtendFields = [
        "index_set_id",
        "time_field",
        "values",
        "custom_event_name",
        "origin_config",
        "intelligent_detect",
    ]

    class Serializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField()
        id = serializers.IntegerField(required=False)
        name = serializers.CharField()
        type = serializers.CharField(default=StrategyModel.StrategyType.Monitor)
        source = serializers.CharField(default=get_source_app_code)
        scenario = serializers.CharField()
        is_enabled = serializers.BooleanField(default=True)
        is_invalid = serializers.BooleanField(default=False)
        invalid_type = serializers.CharField(default=StrategyModel.InvalidType.NONE, allow_blank=True)

        items = serializers.ListField(child=Item.Serializer(), allow_empty=False)
        detects = serializers.ListField(child=Detect.Serializer(), allow_empty=False)
        actions = serializers.ListField(child=ActionRelation.Serializer(), allow_empty=True)
        notice = NoticeRelation.Serializer()
        labels = serializers.ListField(allow_empty=True, default=[], child=serializers.CharField())
        app = serializers.CharField(allow_blank=True, default="")
        path = serializers.CharField(allow_blank=True, default="")
        priority = serializers.IntegerField(min_value=0, required=False, default=None, max_value=10000, allow_null=True)
        priority_group_key = serializers.CharField(allow_blank=True, default="", max_length=60)
        metric_type = serializers.CharField(allow_blank=True, default="")
        # required=False + 无 default：字段缺失时不写入 validated_data，与显式 null 天然区分
        issue_config = IssueConfig.Serializer(required=False, allow_null=True)

        def validate_priority_group_key(self, value):
            if value.startswith(CUSTOM_PRIORITY_GROUP_PREFIX):
                return value
            return ""

        def validate(self, attrs):
            name = attrs.get("name")
            is_builtin_name = name.startswith("集成内置") or name.startswith("Datalink BuiltIn")
            if attrs.get("source") != DATALINK_SOURCE and is_builtin_name:
                raise ValidationError(detail="Name starts with 'Datalink BuiltIn' and '集成内置' is forbidden")
            self.validate_new_series(attrs)
            self.validate_dynamic_alert_level(attrs)
            self.validate_item_sdk_routes(attrs)
            self.validate_legacy_flow_query_conflicts(attrs, explicit_only=True)
            return attrs

        @staticmethod
        def validate_item_sdk_routes(attrs):
            """一个监控项只能使用一种检测路由，避免按首查询路由时漏掉 SDK 查询。"""
            for item in attrs.get("items") or []:
                sdk_routes = {
                    bool((query.get("intelligent_detect") or {}).get("use_sdk"))
                    for query in item.get("query_configs") or []
                }
                if len(sdk_routes) > 1:
                    raise ValidationError(detail=_("同一监控项的查询不能混用 SDK 与旧 Flow 检测模式"))

        @staticmethod
        def validate_legacy_flow_query_conflicts(attrs, *, explicit_only=False):
            """旧 Flow 名称由策略和输入表组成，同策略同表只能接入一个查询。"""
            table_queries = {}
            for item in attrs.get("items") or []:
                if not any(
                    algorithm.get("type") == AlgorithmModel.AlgorithmChoices.IntelligentDetect
                    for algorithm in item.get("algorithms") or []
                ):
                    continue
                for query in item.get("query_configs") or []:
                    route = query.get("intelligent_detect") or {}
                    if (
                        query.get("data_type_label") != DataTypeLabel.TIME_SERIES
                        or query.get("data_source_label")
                        not in (DataSourceLabel.BK_MONITOR_COLLECTOR, DataSourceLabel.BK_DATA)
                        or route.get("use_sdk") is True
                        or route.get(BKFARA_RESOURCE) == KPI_BKM
                        or (
                            explicit_only
                            and route.get("use_sdk") is not False
                            and not route.get("data_flow_id")
                        )
                        or not query.get("result_table_id")
                    ):
                        continue
                    table_key = (query["data_source_label"], query["result_table_id"])
                    if table_key in table_queries:
                        raise ValidationError(
                            detail=_("同一策略的多个旧 Flow 查询不能使用同一结果表，请调整查询或改用 SDK 检测")
                        )
                    table_queries[table_key] = query

        @staticmethod
        def validate_dynamic_alert_level(attrs):
            """校验单指标智能异常检测的自动告警等级组合。"""
            items = attrs.get("items") or []
            auto_algorithms = []
            for item in items:
                for algorithm in item.get("algorithms") or []:
                    config = algorithm.get("config")
                    if not isinstance(config, Mapping):
                        continue
                    if config.get("alert_level_mode") == "auto":
                        alert_levels = config.get("alert_levels")
                        if not (
                            isinstance(alert_levels, list)
                            and alert_levels
                            and all(
                                type(alert_level) is int and alert_level in {1, 2, 3} for alert_level in alert_levels
                            )
                            and len(alert_levels) == len(set(alert_levels))
                        ):
                            raise ValidationError(detail=_("自动告警等级必须配置不重复的输出级别范围"))
                        auto_algorithms.append(algorithm)
                    elif (
                        algorithm.get("type") == AlgorithmModel.AlgorithmChoices.IntelligentDetect
                        and "alert_levels" in config
                    ):
                        raise ValidationError(detail=_("仅自动告警等级支持配置输出级别范围"))
            if not auto_algorithms:
                return

            if len(items) != 1:
                raise ValidationError(detail=_("自动告警等级仅支持单个监控项"))

            item = items[0]
            query_configs = item.get("query_configs") or []
            algorithms = item.get("algorithms") or []
            detects = attrs.get("detects") or []
            if len(query_configs) != 1:
                raise ValidationError(detail=_("自动告警等级仅支持单个查询配置"))
            if len(algorithms) != 1 or len(auto_algorithms) != 1:
                raise ValidationError(detail=_("自动告警等级仅支持单个智能异常检测算法"))

            algorithm = algorithms[0]
            if algorithm.get("type") != AlgorithmModel.AlgorithmChoices.IntelligentDetect:
                raise ValidationError(detail=_("自动告警等级仅支持智能异常检测算法"))
            intelligent_detect_config = query_configs[0].get("intelligent_detect") or {}
            if (
                not isinstance(intelligent_detect_config, Mapping)
                or intelligent_detect_config.get("use_sdk") is not True
            ):
                raise ValidationError(detail=_("自动告警等级仅支持 SDK 检测模式"))
            if algorithm.get("level") != 2:
                raise ValidationError(detail=_("自动告警等级的技术级别必须为预警"))
            if len(detects) != 1 or detects[0].get("level") != 2:
                raise ValidationError(detail=_("自动告警等级仅支持唯一的预警触发配置"))

        @staticmethod
        def validate_new_series(attrs):
            """
            新维度值检测(NewSeries)保存层硬校验：
            - NewSeries 每个维度生命周期只产生首次异常点，独占告警级别(策略维度内该 level 不能再有其它算法)；
            - 仅支持单 query_config；数据源限定为「时序」或「日志平台-日志关键字(BK_LOG_SEARCH/LOG)」；
            - 检测周期(detect_range)不能小于数据聚合周期(agg_interval)。
            """
            new_series_type = AlgorithmModel.AlgorithmChoices.NewSeries
            items = attrs.get("items") or []

            # 独占 level 必须按 strategy 维判定：触发配置(trigger_count/check_window)按 level 在全策略共享
            # (get_trigger_configs 对含 NewSeries 的 level 强制 count=1)，跨 item 同 level 冲突会让该强制
            # 波及其它 item 的同级算法，静默改写其触发语义。故先收集全策略 NewSeries 占用的 level。
            ns_levels = {
                algorithm.get("level")
                for item in items
                for algorithm in item.get("algorithms") or []
                if algorithm.get("type") == new_series_type
            }
            if not ns_levels:
                return

            # 策略内任何 item 的非 NewSeries 算法都不得落在 NewSeries 占用的 level。
            for item in items:
                for algorithm in item.get("algorithms") or []:
                    if algorithm.get("type") != new_series_type and algorithm.get("level") in ns_levels:
                        raise ValidationError(detail=_("新维度值检测算法不能与其它算法配置在同一告警级别"))

            # 以下为含 NewSeries 的 item 的逐项校验(单 qc / 仅时序 / 配置下界)。
            for item in items:
                algorithms = item.get("algorithms") or []
                ns_algorithms = [algorithm for algorithm in algorithms if algorithm.get("type") == new_series_type]
                if not ns_algorithms:
                    continue

                query_configs = item.get("query_configs") or []
                if len(query_configs) != 1:
                    raise ValidationError(detail=_("新维度值检测算法仅支持单个查询配置"))

                query_config = query_configs[0]
                # 数据源白名单：时序(任意 data_source) + 日志平台-日志关键字(BK_LOG_SEARCH/LOG)。
                # 二者均走 access.data 链路、record_id=md5(group_by维度).time，与 detect 指纹机制同构。
                # 显式排除事件链路(BK_MONITOR_COLLECTOR/LOG、EVENT)：其指纹维度按 record 类型写死、
                # 不取 agg_dimension，与 NewSeries 的维度签名口径(_dimension_signature)错位。
                ds_label = query_config.get("data_source_label")
                dt_label = query_config.get("data_type_label")
                is_supported = dt_label == DataTypeLabel.TIME_SERIES or (
                    ds_label,
                    dt_label,
                ) == (DataSourceLabel.BK_LOG_SEARCH, DataTypeLabel.LOG)
                if not is_supported:
                    raise ValidationError(detail=_("新维度值检测算法仅支持时序数据与日志关键字"))

                agg_interval = query_config.get("agg_interval")
                for algorithm in ns_algorithms:
                    config = algorithm.get("config") or {}
                    try:
                        serializers.IntegerField().run_validation(config.get("threshold", 0))
                    except ValidationError:
                        raise ValidationError(detail=_("新维度值检测的告警阈值必须为整数"))
                    detect_range = config.get("detect_range")
                    # 下界硬校验：拦截 degenerate 值(否则运行期会永久漏报/冷启动失效误报风暴)
                    if detect_range is None or int(detect_range) < 1:
                        raise ValidationError(detail=_("新维度值检测的检测周期必须大于 0"))
                    # detect_range >= agg_interval
                    if agg_interval and int(detect_range) < int(agg_interval):
                        raise ValidationError(detail=_("新维度值检测的检测周期不能小于数据聚合周期"))
                    max_series = int(config.get("max_series", 100000))
                    if max_series < 1 or max_series > MAX_NEW_SERIES_LIMIT:
                        raise ValidationError(
                            detail=_("新维度值检测的最大序列数必须在 1 到 {} 之间").format(MAX_NEW_SERIES_LIMIT)
                        )
                    if int(config.get("effective_delay", 86400)) < 1:
                        raise ValidationError(detail=_("新维度值检测的生效延迟必须大于 0"))

    def __init__(
        self,
        bk_biz_id: int,
        name: str,
        scenario: str,
        source: str = settings.APP_CODE,
        type: str = StrategyModel.StrategyType.Monitor,
        id: int = 0,
        items: list[dict] = None,
        actions: list[dict] = None,
        notice: dict = None,
        detects: list[dict] = None,
        is_enabled: bool = True,
        is_invalid: bool = False,
        invalid_type: str = StrategyModel.InvalidType.NONE,
        update_user: str = "",
        update_time: datetime = None,
        create_user: str = "",
        create_time: datetime = None,
        labels: list[str] = None,
        app: str = "",
        path: str = "",
        priority: int = None,
        priority_group_key: str = None,
        metric_type: str = "",
        instance: StrategyModel = None,
        issue_config: dict | None | _Empty = ISSUE_CONFIG_EMPTY,
        **kwargs,
    ):
        """
        :param id: 策略ID
        :param name: 策略名称
        :param source: 来源应用
        :param scenario: 监控对象类型
        """
        self.bk_biz_id = bk_biz_id
        self.name = name
        self.source = source
        self.scenario = scenario
        self.type = type
        self.items: list[Item] = [Item(id, **item) for item in items or []]
        self.detects: list[Detect] = [Detect(id, **detect) for detect in detects or []]
        self.actions: list[ActionRelation] = [ActionRelation(id, **action) for action in actions or []]
        self.notice: NoticeRelation = NoticeRelation(id, **(notice or {}))
        self.is_enabled = is_enabled
        self.is_invalid = is_invalid
        self.invalid_type = invalid_type
        self.id = id
        self.update_user = update_user
        self.update_time = update_time or arrow.utcnow().datetime
        self.create_user = create_user
        self.create_time = create_time or arrow.utcnow().datetime
        self.labels = labels or []
        self.app = app or ""
        self.path = path or ""
        self.priority = priority
        self.priority_group_key = priority_group_key or ""
        self.instance = instance
        # ISSUE_CONFIG_EMPTY（sentinel）= 字段未传，不操作已有配置
        # None = 显式传 null，删除已有配置
        # dict = 显式传值，upsert 配置；is_enabled=False 与删除等价，归一化为 None
        self._issue_config_in_request: bool = not isinstance(issue_config, _Empty)
        if isinstance(issue_config, dict) and issue_config.get("is_enabled", True) is False:
            self.issue_config = None
        else:
            self.issue_config: IssueConfig | None = (
                IssueConfig(**issue_config) if isinstance(issue_config, dict) else None
            )

        if isinstance(self.update_time, int | str):
            self.update_time = arrow.get(update_time).datetime

        if isinstance(self.create_time, int | str):
            self.create_time = arrow.get(create_time).datetime

        for item in self.items:
            item.metric_type = metric_type

    @property
    def id(self):
        return self._id

    @id.setter
    def id(self, value):
        self._id = value
        for obj in chain(self.actions, self.items, self.detects, [self.notice]):
            obj.strategy_id = value

    def _get_dashboard_panel_query_config(self, query_config: QueryConfig) -> dict:
        """
        获取Grafana图表查询配置
        """
        panel_query = get_grafana_panel_query(
            self.bk_biz_id, query_config.dashboard_uid, query_config.panel_id, query_config.ref_id
        )
        if not panel_query:
            raise ValidationError(_("无法获取到Grafana图表查询配置"))

        try:
            converted_config = grafana_panel_to_config(panel_query, query_config.variables)
        except (ValidationError, ValueError):
            raise ValidationError(_("Grafana图表查询配置转换失败"))

        return converted_config

    def to_dict(self, convert_dashboard: bool = True, *, generate_priority_group_key: bool = True) -> dict:
        """
        转换为JSON字典
        """
        if self.priority is None:
            priority_group_key = ""
        else:
            if self.priority_group_key or not generate_priority_group_key:
                priority_group_key = self.priority_group_key or ""
            else:
                # 自动生成优先级分组key
                priority_group_key = self.get_priority_group_key(self.bk_biz_id, self.items)

        is_bcs_managed = bool(self.id and self.instance and self.instance.bcs_rule_key)
        config = {
            "id": self.id,
            "version": self.version,
            "bk_biz_id": self.bk_biz_id,
            "name": self.name,
            "source": self.source,
            "scenario": self.scenario,
            "type": self.type,
            "items": [item.to_dict() for item in self.items],
            "detects": [detect.to_dict() for detect in self.detects],
            "actions": [action.to_dict() for action in self.actions],
            "notice": self.notice.to_dict(),
            "is_enabled": self.is_enabled,
            "is_invalid": self.is_invalid,
            "invalid_type": self.invalid_type,
            "update_time": strftime_local(self.update_time),
            "update_user": self.update_user,
            "create_time": strftime_local(self.create_time),
            "create_user": self.create_user,
            "labels": self.labels,
            "app": self.app,
            "path": self.path,
            "priority": self.priority,
            "priority_group_key": priority_group_key,
            "is_bcs_managed": is_bcs_managed,
            "edit_allowed": self.source != DATALINK_SOURCE and not is_bcs_managed,
        }

        config["metric_type"] = config["items"][0]["metric_type"] if config["items"] else ""
        config["issue_config"] = self.issue_config.to_dict() if self.issue_config else None

        for item in config["items"]:
            if item["expression"]:
                continue
            item["expression"] = " + ".join([query_config["alias"] for query_config in item["query_configs"]])

        # grafana来源策略适配
        query_config = self.items[0].query_configs[0]
        if query_config.data_source_label == DataSourceLabel.DASHBOARD and convert_dashboard:
            config["from_dashboard"] = {
                "dashboard_uid": query_config.dashboard_uid,
                "panel_id": query_config.panel_id,
                "ref_id": query_config.ref_id,
                "valid": True,
                "message": "",
            }

            try:
                converted_config = self._get_dashboard_panel_query_config(query_config)
            except ValidationError as e:
                config["is_invalid"] = True
                config["invalid_type"] = StrategyModel.InvalidType.INVALID_DASHBOARD_PANEL
                config["from_dashboard"]["valid"] = False
                config["from_dashboard"]["message"] = str(e.detail[0])

                # 使用快照配置
                converted_config = query_config.snapshot_config

            item = config["items"][0]
            item["query_configs"] = converted_config["query_configs"]
            item["expression"] = converted_config["expression"]
            item["functions"] = converted_config["functions"]
            item["target"] = converted_config["target"]

            # 重新生成 metric_id 字段
            for query_config in item["query_configs"]:
                qc = QueryConfig(strategy_id=self.id, item_id=item["id"], **query_config)
                query_config["metric_id"] = qc.get_metric_id()

        return config

    @classmethod
    def fill_user_groups(cls, configs: list[dict], with_detail=False):
        """
        显示告警组信息
        """
        strategy_ids = [config["id"] for config in configs]
        action_relations = RelationModel.objects.filter(strategy_id__in=strategy_ids)
        user_group_ids = []
        for action_relation in action_relations:
            user_group_ids.extend(action_relation.validated_user_groups)
        if with_detail:
            user_groups_slz = UserGroupDetailSlz(UserGroup.objects.filter(id__in=user_group_ids), many=True).data
        else:
            user_groups_slz = UserGroupSlz(UserGroup.objects.filter(id__in=user_group_ids), many=True).data
        user_groups = {group["id"]: dict(group) for group in user_groups_slz}

        for config in configs:
            for action in config["actions"] + [config["notice"]]:
                user_group_list = []
                for user_group_id in action["user_groups"]:
                    if user_group_id and user_group_id in user_groups:
                        user_group_list.append(user_groups[user_group_id])
                action["user_group_list"] = user_group_list

    def to_dict_v1(self, config_type: str = "frontend") -> dict:
        """
        TODO 转换为旧版策略JSON字典
        """
        item_list = []
        for item in self.items:
            query_config = item.query_configs[0].to_dict()

            if (
                item.query_configs[0].data_source_label == DataSourceLabel.BK_LOG_SEARCH
                and item.query_configs[0].data_type_label == DataTypeLabel.LOG
            ):
                query_config["keywords_query_string"] = query_config["query_string"]
                del query_config["query_string"]
                query_config["agg_method"] = "COUNT"

            item_config = {
                "id": item.id,
                "item_id": item.id,
                "name": item.name,
                "item_name": item.name,
                "strategy_id": self.id,
                "update_time": self.update_time,
                "create_time": self.create_time,
                "metric_id": item.query_configs[0].metric_id,
                "no_data_config": item.no_data_config,
                "target": item.target,
                "rt_query_config_id": query_config["id"],
                "data_source_label": query_config.pop("data_source_label"),
                "data_type_label": query_config.pop("data_type_label"),
                "algorithm_list": [
                    {
                        "id": algorithm.id,
                        "algorithm_id": algorithm.id,
                        "algorithm_type": algorithm.type,
                        "algorithm_unit": algorithm.unit_prefix,
                        "algorithm_config": algorithm.config,
                        "trigger_config": self.detects[0].trigger_config,
                        "recovery_config": self.detects[0].recovery_config,
                        "level": algorithm.level,
                    }
                    for algorithm in item.algorithms
                ],
                "labels": self.labels,
            }

            # 查询配置
            rt_query_config = {
                "unit_conversion": 1,
                "extend_fields": {},
            }
            for field, value in query_config.items():
                if field in self.ExtendFields:
                    rt_query_config["extend_fields"][field] = value
                else:
                    rt_query_config[field] = value

            # frontend和backend两种格式
            if config_type == "frontend":
                rt_query_config.pop("id", None)
                item_config.update(rt_query_config)
            else:
                rt_query_config["rt_query_config_id"] = query_config["id"]
                item_config["rt_query_config"] = rt_query_config

            item_list.append(item_config)

        # 处理动作适配逻辑 - 开始
        notice = self.notice

        anomaly_template = None
        recovery_template = None
        for template in notice.config.get("template", []):
            if template["signal"] == ActionSignal.ABNORMAL:
                anomaly_template = template
            elif template["signal"] == ActionSignal.RECOVERED:
                recovery_template = template

        action = {
            "id": notice.id,
            "action_id": notice.id,
            "config": {
                "alarm_start_time": notice.options.get("start_time", "00:00:00"),
                "alarm_end_time": notice.options.get("end_time", "23:59:59"),
                "alarm_interval": notice.config.get("notify_interval", 7200) // 60,
                "send_recovery_alarm": ActionSignal.RECOVERED in notice.signal,
            },
            "action_type": ActionPluginType.NOTICE,
            "notice_template": {
                "anomaly_template": anomaly_template["message_tmpl"] if anomaly_template else "",
                "recovery_template": recovery_template["message_tmpl"] if recovery_template else "",
            },
            "notice_group_list": notice.user_groups,
        }
        # 处理动作适配逻辑 - 结束

        result = {
            "id": self.id,
            "strategy_id": self.id,
            "name": self.name,
            "strategy_name": self.name,
            "bk_biz_id": self.bk_biz_id,
            "scenario": self.scenario,
            "is_enabled": self.is_enabled,
            "is_invalid": self.is_invalid,
            "invalid_type": self.invalid_type,
            "update_time": self.update_time,
            "update_user": self.update_user,
            "create_time": self.create_time,
            "create_user": self.create_user,
            "action_list": [action],
            "item_list": item_list,
            "labels": self.labels,
        }

        for item in result["item_list"]:
            item.pop("alias", None)
        return result

    def convert(self):
        """
        特殊逻辑转换
        """
        from bkmonitor.strategy.convert import Convertors

        for convertor in Convertors:
            convertor.convert(self)

    def restore(self):
        """
        特殊逻辑重置
        """
        from bkmonitor.strategy.convert import Convertors

        for convertor in Convertors:
            convertor.restore(self)

    @classmethod
    def from_dict_v1(cls, config: dict, config_type="frontend") -> "Strategy":
        """
        由旧策略配置JSON字典生成对象
        """
        config = copy.deepcopy(config)
        item_list = config.pop("item_list")
        action_list = config.pop("action_list")
        strategy_id = config.pop("id", 0)
        algorithm_list = item_list[0].pop("algorithm_list")

        item: dict = item_list[0]
        item.pop("strategy_id", None)
        item.pop("item_id", None)

        # 展开rt_query_config
        if "rt_query_config" in item:
            item["rt_query_config"].pop("id", None)
            item.update(item.pop("rt_query_config"))

        # 系统事件指标提取
        if (
            item["data_source_label"] == DataSourceLabel.BK_MONITOR_COLLECTOR
            and item["data_type_label"] == DataTypeLabel.EVENT
        ):
            item["result_table_id"] = SYSTEM_EVENT_RT_TABLE_ID
            item["metric_field"] = item["metric_id"].split(".")[-1]
            item["agg_condition"] = []
        item.pop("metric_id", None)

        # 补充缺失字段
        if "agg_condition" not in item:
            item["agg_condition"] = []

        # 算法字段名转换
        algorithm_field_mapping = {
            "algorithm_unit": "unit_prefix",
            "algorithm_type": "type",
            "algorithm_config": "config",
        }
        detect_configs = {}
        for algorithm in algorithm_list:
            algorithm.pop("strategy_id", None)
            algorithm.pop("item_id", None)
            for field in algorithm_field_mapping:
                algorithm[algorithm_field_mapping[field]] = algorithm.get(field, "")
            detect_configs[int(algorithm["level"])] = {
                "expression": "",
                "connector": "and",
                "level": int(algorithm["level"]),
                "trigger_config": algorithm["trigger_config"],
                "recovery_config": algorithm["recovery_config"],
            }

        # 动作配置字段转换
        if action_list:
            old_action = action_list[0]
        else:
            old_action = None

        # 日志平台查询参数转换
        if "keywords_query_string" in item:
            item["query_string"] = item["keywords_query_string"]

        # 时间格式转换
        update_time = config.get("update_time")
        create_time = config.get("create_time")
        if isinstance(update_time, int):
            config["update_time"] = datetime.fromtimestamp(update_time, UTC)
        if isinstance(create_time, int):
            config["create_time"] = datetime.fromtimestamp(create_time, UTC)

        # 适配extend_fields为字符串的情况
        if isinstance(item.get("extend_fields"), str):
            item["extend_fields"] = {}

        # 适配extend_fields中的data_source_label为空的情况
        if item.get("extend_fields", {}).get("data_source_label") == "":
            item["extend_fields"]["data_source_label"] = item["data_source_label"]

        old_notice_config = old_action.get("config", {})

        signal = [ActionSignal.ABNORMAL, ActionSignal.NO_DATA]

        if old_notice_config.get("send_recovery_alarm"):
            signal.append(ActionSignal.RECOVERED)

        webhook_actions = []
        if not old_action:
            notice = {}
        else:
            # 兼容导入导出格式
            if old_action["notice_group_list"] and isinstance(old_action["notice_group_list"][0], dict):
                notice_group_ids = [group["id"] for group in old_action["notice_group_list"]]
            else:
                notice_group_ids = old_action["notice_group_list"]
                for group in UserGroup.objects.filter(id__in=notice_group_ids):
                    if not group.webhook_action_id:
                        continue
                    webhook_actions.append(
                        {
                            "config_id": group.webhook_action_id,
                            "signal": [
                                ActionSignal.ABNORMAL,
                                ActionSignal.NO_DATA,
                                ActionSignal.RECOVERED,
                                ActionSignal.CLOSED,
                            ],
                            "user_groups": notice_group_ids,
                            "options": {
                                "converge_config": {
                                    "is_enabled": False,
                                }
                            },
                        }
                    )

            notice = {
                "user_groups": notice_group_ids,
                "signal": signal,
                "options": {
                    "converge_config": {
                        "need_biz_converge": True,
                    },
                },
                "config": {
                    "notify_interval": int(old_notice_config.get("alarm_interval", 120)) * 60,
                    "interval_notify_mode": "standard",
                    "template": [
                        {
                            "signal": ActionSignal.ABNORMAL,
                            "message_tmpl": old_action["notice_template"].get("anomaly_template", ""),
                            "title_tmpl": "{{business.bk_biz_name}} - {{alarm.name}}{{alarm.display_type}}",
                        },
                        {
                            "signal": ActionSignal.RECOVERED,
                            "message_tmpl": old_action["notice_template"].get("recovery_template", ""),
                            "title_tmpl": "{{business.bk_biz_name}} - {{alarm.name}}{{alarm.display_type}}",
                        },
                        {
                            "signal": ActionSignal.CLOSED,
                            "message_tmpl": old_action["notice_template"].get("anomaly_template", ""),
                            "title_tmpl": "{{business.bk_biz_name}} - {{alarm.name}}{{alarm.display_type}}",
                        },
                    ],
                },
            }

        for detect_config in detect_configs.values():
            detect_config["trigger_config"].update(
                {
                    "uptime": {
                        "time_ranges": [
                            {
                                "start": old_notice_config.get("alarm_start_time", "00:00")[:5],
                                "end": old_notice_config.get("alarm_end_time", "23:59")[:5],
                            }
                        ],
                        "calendars": [],
                        "active_calendars": [],
                    }
                }
            )

        return Strategy(
            **{
                "id": strategy_id,
                "type": "monitor",
                **config,
                "detects": list(detect_configs.values()),
                "items": [
                    {
                        "algorithms": algorithm_list,
                        "query_configs": [{"alias": "a", **item, **item.get("extend_fields", {})}],
                        **item,
                    }
                ],
                "notice": notice,
                "actions": webhook_actions,
            }
        )

    @classmethod
    def convert_v1_to_v2(cls, strategy_config: dict) -> dict:
        """
        旧版策略配置转新版策略
        """
        if not strategy_config or strategy_config.get("version") == "v2":
            return strategy_config

        # query_md5转换
        item_query_md5 = {}
        for item in strategy_config["item_list"]:
            if "query_md5" in item:
                item_query_md5[item["id"]] = item["query_md5"]

        strategy_obj = Strategy.from_dict_v1(strategy_config)
        new_strategy_config = strategy_obj.to_dict()

        # 旧版通知组转换
        if strategy_config.get("action_list"):
            old_action = strategy_config["action_list"][0]
            if old_action["notice_group_list"] and isinstance(old_action["notice_group_list"][0], dict):
                user_group_list = [
                    NoticeRelation.convert_v1_to_v2(notice_group) for notice_group in old_action["notice_group_list"]
                ]
                new_strategy_config["notice"]["user_group_list"] = user_group_list

        # query_md5适配
        for item in new_strategy_config["items"]:
            if item["id"] in item_query_md5:
                item["query_md5"] = item_query_md5[item["id"]]

        return new_strategy_config

    @classmethod
    def convert_v2_to_v1(cls, strategy_config: dict) -> dict:
        """
        新版策略配置转旧版策略
        """
        if not strategy_config or strategy_config.get("version") != "v2":
            return strategy_config

        strategy = Strategy(**strategy_config)
        return strategy.to_dict_v1()

    def _create(self, *, audit_operator=None):
        username = audit_operator or self._get_username()
        strategy = StrategyModel.objects.create(
            name=self.name,
            scenario=self.scenario,
            source=self.source,
            bk_biz_id=self.bk_biz_id,
            type=self.type,
            is_enabled=self.is_enabled,
            is_invalid=self.is_invalid,
            invalid_type=self.invalid_type,
            create_user=username,
            update_user=username,
            priority=self.priority,
            priority_group_key=self.get_priority_group_key(self.bk_biz_id, self.items, self.priority_group_key)
            if self.priority is not None
            else "",
        )
        self.id = strategy.id

    @staticmethod
    def normalize_labels(labels: list[str]) -> list[str]:
        """规范化标签并过滤冗余父标签，保留输入顺序及重复项。"""
        normalized_labels: list[str] = [f"/{label.strip('/')}/" for label in labels]
        max_length: int = StrategyLabel._meta.get_field("label_name").max_length

        # 校验标签长度
        for label in normalized_labels:
            if len(label) > max_length:
                raise ValidationError(_("标签长度超长，请调整后重试"))

        # 如果某个标签是另一个标签的父标签，则抛弃该标签
        redundant_labels: set[str] = set()
        for label1, label2 in permutations(normalized_labels, 2):
            if label1 == label2:
                continue

            if label1.startswith(label2):
                redundant_labels.add(label2)
            elif label2.startswith(label1):
                redundant_labels.add(label1)
        return [label for label in normalized_labels if label not in redundant_labels]

    def save_labels(self) -> None:
        """保存策略标签。"""
        self.labels = self.normalize_labels(self.labels)

        # 清理旧标签
        StrategyLabel.objects.filter(bk_biz_id=self.bk_biz_id, strategy_id=self.id).delete()

        # 批量创建新标签
        StrategyLabel.objects.bulk_create(
            StrategyLabel(label_name=label, strategy_id=self.id, bk_biz_id=self.bk_biz_id) for label in self.labels
        )

    def save_issue_config(self):
        """持久化 issue_config。仅当 _issue_config_in_request=True 时调用。

        - issue_config 非 None 且 is_enabled=True：validate + upsert StrategyIssueConfig
        - issue_config 为 None / is_enabled=False（显式传 null 或关闭）：删除已有 StrategyIssueConfig
        """
        if self.issue_config is not None and self.issue_config.is_enabled:
            self.issue_config.validate(self)
            self.issue_config.save(self.id, self.bk_biz_id)
        else:
            IssueConfig.delete(self.id)

    def inherit_dynamic_alert_level_mode(self):
        """局部更新省略动态等级字段时，继承已有自动级别配置。"""
        if self.id <= 0:
            return

        algorithms = list(chain(*(item.algorithms for item in self.items)))
        existing_auto_algorithms = list(
            AlgorithmModel.objects.filter(
                strategy_id=self.id,
                type=AlgorithmModel.AlgorithmChoices.IntelligentDetect,
            )
        )
        existing_auto_algorithms = [
            algorithm
            for algorithm in existing_auto_algorithms
            if isinstance(algorithm.config, Mapping) and algorithm.config.get("alert_level_mode") == "auto"
        ]
        if not existing_auto_algorithms:
            return
        if len(existing_auto_algorithms) != 1:
            raise ValidationError(detail=_("已有自动告警等级配置异常，请先修复策略配置"))

        existing_algorithm = existing_auto_algorithms[0]
        matched_algorithms = [algorithm for algorithm in algorithms if algorithm.id == existing_algorithm.id]
        if not matched_algorithms and len(algorithms) == 1:
            # 批量局部更新不携带算法 ID，唯一算法可安全对应到已有自动级别算法
            matched_algorithms = algorithms
        if len(matched_algorithms) != 1:
            raise ValidationError(detail=_("已有自动告警等级仅可通过显式选择手动级别退出"))

        algorithm = matched_algorithms[0]
        if algorithm.type != AlgorithmModel.AlgorithmChoices.IntelligentDetect or not isinstance(
            algorithm.config, Mapping
        ):
            raise ValidationError(detail=_("已有自动告警等级仅可通过显式选择手动级别退出"))
        if "alert_level_mode" not in algorithm.config:
            algorithm.config["alert_level_mode"] = "auto"
            if "alert_levels" not in existing_algorithm.config:
                raise ValidationError(detail=_("已有自动告警等级配置异常，请先修复策略配置"))
            algorithm.config["alert_levels"] = copy.deepcopy(existing_algorithm.config["alert_levels"])

    def save_detects(self) -> None:
        """整体保存检测配置，完整保存与局部更新共用记录复用和增删逻辑。"""
        self.reuse_exists_records(
            DetectModel,
            DetectModel.objects.filter(strategy_id=self.id).only("id").order_by("id"),
            self.detects,
            Detect,
        )
        for detect in self.detects:
            detect.save()

    @transaction.atomic
    def save_actions(self):
        """保存actions配置."""
        self.reuse_exists_records(
            RelationModel,
            RelationModel.objects.filter(strategy_id=self.id, relate_type=RelationModel.RelateType.ACTION).only("id"),
            self.actions,
            ActionRelation,
        )

        # 保存子配置
        for action in self.actions:
            action.save()

    def validate_notice_ref_values(self):
        from bkmonitor.utils.template_ref_values import (
            RefValueTemplateError,
            output_references,
            validate_ref_value_template,
        )

        templates = self.notice.config.get("template", [])
        contents = [template.get(field, "") for template in templates for field in ("title_tmpl", "message_tmpl")]
        if not any("ref_values" in content for content in contents):
            return
        names_by_item = [
            output_references(item.get("query_output_config")) for item in self.get_history_content()["items"]
        ]
        for names in names_by_item or [[]]:
            for content in contents:
                try:
                    validate_ref_value_template(content, names)
                except RefValueTemplateError as error:
                    raise ValidationError(detail=str(error)) from error

    @transaction.atomic
    def save_notice(self, rollback=False):
        """保存actions配置."""
        self.validate_notice_ref_values()
        self.reuse_exists_records(
            RelationModel,
            RelationModel.objects.filter(strategy_id=self.id, relate_type=RelationModel.RelateType.NOTICE).only("id"),
            [self.notice],
            NoticeRelation,
        )

        # 保存子配置
        self.notice.save()

    @transaction.atomic
    def bulk_save_notice(self, relations, action_configs):
        """保存actions配置,循环结束后批量创建或更新."""
        self.validate_notice_ref_values()
        self.reuse_exists_records(
            RelationModel,
            relations.get(self.id),
            [self.notice],
            NoticeRelation,
        )

        # 保存子配置
        create_or_update_datas = self.notice.bulk_save(relations, action_configs)

        return create_or_update_datas

    def get_history_content(self, *, generate_priority_group_key: bool = True) -> dict:
        """生成包含省略字段有效值的完整历史快照。"""
        content = self.to_dict(generate_priority_group_key=generate_priority_group_key)
        if self.id <= 0:
            return content

        current_items = list(
            ItemModel.objects.filter(strategy_id=self.id).only("id", "meta", "access_lookback_periods")
        )
        current_items_by_id = {item.id: item for item in current_items}
        for index, (item, item_content) in enumerate(zip(self.items, content["items"])):
            current_item = current_items_by_id.get(item.id)
            if current_item is None and index < len(current_items):
                current_item = current_items[index]
            if isinstance(getattr(current_item, "meta", None), dict):
                if item.query_output_config is QUERY_OUTPUT_CONFIG_EMPTY and "query_output_config" in current_item.meta:
                    item_content["query_output_config"] = copy.deepcopy(current_item.meta["query_output_config"])
            if item.access_lookback_periods is serializers.empty and current_item is not None:
                if current_item.access_lookback_periods is not None:
                    item_content["access_lookback_periods"] = current_item.access_lookback_periods

        return content

    def save(
        self,
        rollback=False,
        *,
        audit_operator=None,
        save_algorithm=True,
        bcs_rule_key: str | None = None,
        check_current=None,
    ):
        """
        保存策略配置

        audit_operator 仅供内部传入已校验的审计名称，不替换请求的认证用户。
        策略本体写入放在独立 atomic 中。history 的创建/失败记录必须在事务外，
        否则 MySQL DataError 会把连接标脏，except 里再 history.save() 会变成
        TransactionManagementError，把原始异常盖掉。
        """
        self.inherit_dynamic_alert_level_mode()

        # grafana策略标记
        if self.items[0].query_configs[0].data_source_label == DataSourceLabel.DASHBOARD:
            self.type = StrategyModel.StrategyType.Dashboard

            # 补充快照信息
            if not self.items[0].query_configs[0].snapshot_config:
                converted_config = self._get_dashboard_panel_query_config(self.items[0].query_configs[0])
                self.items[0].query_configs[0].snapshot_config = converted_config

        self.supplement_inst_target_dimension()
        for item in self.items:
            item.normalize_query_dimensions(self.bk_biz_id)
            item.align_no_data_dimensions(self.bk_biz_id)
        if self.id > 0:
            persisted_item_ids = list(
                ItemModel.objects.filter(strategy_id=self.id).order_by("id").values_list("id", flat=True)
            )
            item_matches = self._match_reused_ids([item.id for item in self.items], persisted_item_ids)
            for item, persisted_item_id in zip(self.items, item_matches):
                if persisted_item_id:
                    self._inherit_legacy_kpi_routes(item, persisted_item_id)
        new_kpi_queries = set()
        strict_route_save = (
            self.id > 0
            and any(
                algorithm.type == AlgorithmModel.AlgorithmChoices.IntelligentDetect
                for item in self.items
                for algorithm in item.algorithms
            )
        )
        if not strict_route_save:
            if save_algorithm and not rollback:
                new_kpi_queries = self._mark_new_kpi_routes()
            need_access_aiops, algorithm_name = self.check_aiops_access(
                save_algorithm=save_algorithm and not rollback, new_kpi_queries=new_kpi_queries
            )
            self.Serializer.validate_legacy_flow_query_conflicts(self.to_dict(), explicit_only=False)
        self.Serializer.validate_dynamic_alert_level(self.to_dict())

        if not rollback:
            history = StrategyHistoryModel.objects.create(
                create_user=audit_operator or self._get_username(),
                strategy_id=self.id,
                operate="create" if self.id == 0 else "update",
                content=self.get_history_content(),
            )

            # 重名检测
            if StrategyModel.objects.filter(bk_biz_id=self.bk_biz_id, name=self.name).exclude(id=self.id).exists():
                history.message = _("策略名称({})不能重复").format(self.name)
                history.save(update_fields=["message"])
                raise CreateStrategyError(history.message)
        else:
            history = None

        try:
            # select_for_update uses the write router, which need not select the default connection.
            write_db = router.db_for_write(StrategyModel)
            with transaction.atomic(using=write_db):
                if self.id > 0:
                    strategy = StrategyModel.objects.select_for_update().get(id=self.id, bk_biz_id=self.bk_biz_id)
                    if strategy.bcs_rule_key and strategy.bcs_rule_key != bcs_rule_key:
                        raise ValidationError(_("BCS 内置策略仅支持启停和克隆"))
                    if bcs_rule_key:
                        # 以加锁时的开关为准，避免导入覆盖用户刚刚做的启停。
                        self.is_enabled = strategy.is_enabled
                    if check_current is not None:
                        # 锁定主记录后从同一写库重读子配置，校验通过前不能改动主表或子表。
                        with using_db(write_db):
                            check_current(strategy)
                    if strict_route_save:
                        # A full save can omit the backend-owned route and delay.
                        previous = Strategy.from_models([strategy])[0]
                        if save_algorithm and not rollback:
                            new_kpi_queries = self._mark_new_kpi_routes(previous)
                        need_access_aiops, algorithm_name = self.check_aiops_access(
                            previous, save_algorithm=save_algorithm and not rollback, new_kpi_queries=new_kpi_queries
                        )
                        self.Serializer.validate_legacy_flow_query_conflicts(self.to_dict(), explicit_only=False)
                        if history:
                            history.content = self.get_history_content()

                    strategy.name = self.name
                    strategy.scenario = self.scenario
                    strategy.source = self.source
                    strategy.type = self.type
                    strategy.is_enabled = self.is_enabled
                    strategy.is_invalid = self.is_invalid
                    strategy.invalid_type = self.invalid_type
                    strategy.update_user = audit_operator or self._get_username()
                    strategy.priority = self.priority
                    strategy.priority_group_key = (
                        self.get_priority_group_key(self.bk_biz_id, self.items, self.priority_group_key)
                        if self.priority is not None
                        else ""
                    )
                    strategy.save()
                else:
                    self._create(audit_operator=audit_operator)

                # 复用当前存在的记录
                self.reuse_exists_records(
                    ItemModel, ItemModel.objects.filter(strategy_id=self.id).only("id"), self.items, Item
                )

                # 保存子配置
                for obj in self.items:
                    obj.save()
                self.save_detects()

                # 复用旧ID地保存actions和notice
                self.save_actions()
                self.save_notice()

                # 保存策略标签
                self.save_labels()

                # 保存 issue_config（仅当请求体中携带该字段时执行）
                if self._issue_config_in_request:
                    self.save_issue_config()

                if history:
                    # strategy_id / 成功状态与配置同提交；失败回滚后 history 仍保持创建时的 strategy_id=0
                    if history.strategy_id == 0:
                        history.strategy_id = self.id
                    history.status = True
                    fields = ["strategy_id", "status"]
                    if strict_route_save:
                        fields.append("content")
                    history.save(update_fields=fields)

                if need_access_aiops:
                    self.access_aiops(algorithm_name)
        except StrategyModel.DoesNotExist:
            if history:
                history.message = _("策略({})不存在").format(self.id)
                history.save(update_fields=["message"])
            raise StrategyNotExist()
        except Exception:
            if rollback:
                raise
            if history:
                # 事务已结束，只回写错误信息，避免把内存里已赋值、库里已回滚的 strategy_id 提交出去
                history.message = traceback.format_exc()
                history.save(update_fields=["message"])
            raise

    @staticmethod
    def _match_reused_ids(current_ids, stored_ids, *, reuse_positionally=True):
        reserved = set(current_ids) & set(stored_ids)
        remaining = iter(record_id for record_id in stored_ids if record_id not in reserved)
        used = set()
        matches = []
        for record_id in current_ids:
            if record_id in reserved and record_id not in used:
                matched = record_id
            else:
                matched = next(remaining, None) if reuse_positionally else None
            used.add(matched)
            matches.append(matched)
        return matches

    def _inherit_legacy_kpi_routes(self, item, item_id):
        stored_algorithms = list(
            AlgorithmModel.objects.filter(item_id=item_id)
            .order_by("id")
            .values_list("id", "type", "config")
        )
        algorithms_by_id = {record_id: (type_, config or {}) for record_id, type_, config in stored_algorithms}
        algorithm_matches = self._match_reused_ids(
            [algorithm.id for algorithm in item.algorithms], list(algorithms_by_id)
        )
        retained_algorithms = {
            match
            for algorithm, match in zip(item.algorithms, algorithm_matches)
            if match is not None
            and algorithm.type in AlgorithmModel.AIOPS_ALGORITHMS
            and algorithm.type == algorithms_by_id[match][0]
            and (algorithm.config or {}).get("plan_id") == algorithms_by_id[match][1].get("plan_id")
        }
        previous_aiops = {
            record_id for record_id, (type_, _) in algorithms_by_id.items() if type_ in AlgorithmModel.AIOPS_ALGORITHMS
        }
        stored_routes = list(
            QueryConfigModel.objects.filter(item_id=item_id)
            .order_by("id")
            .values_list("id", "data_source_label", "data_type_label", "config")
        )
        routes_by_id = {
            record_id: (source, type_, config or {}) for record_id, source, type_, config in stored_routes
        }
        matches = self._match_reused_ids([q.id for q in item.query_configs], list(routes_by_id))
        for query, match in zip(item.query_configs, matches):
            if match is None:
                continue
            source, type_, saved_config = routes_by_id[match]
            saved_route = saved_config.get("intelligent_detect") or {}
            route_plan = saved_route.get("plan_id")
            owners = (
                {
                    record_id
                    for record_id in previous_aiops
                    if algorithms_by_id[record_id][1].get("plan_id") == route_plan
                }
                if route_plan is not None and len(previous_aiops) > 1
                else previous_aiops
            )
            retained_algorithm = bool(owners) and owners.issubset(retained_algorithms)
            same_metric = (
                query.data_source_label == source
                and query.data_type_label == type_
                and getattr(query, "result_table_id", None) == saved_config.get("result_table_id")
                and getattr(query, "metric_field", None) == saved_config.get("metric_field")
            )
            if not retained_algorithm or not same_metric:
                current_route = getattr(query, "intelligent_detect", {}) or {}
                copied_route = saved_route and current_route == saved_route
                omitted_route = not current_route and not getattr(query, "intelligent_detect_in_request", False)
                if retained_algorithm and saved_route.get("use_sdk") is True and (copied_route or omitted_route):
                    query.intelligent_detect = {"use_sdk": True, "status": SDKDetectStatus.PREPARING}
                elif copied_route:
                    query.intelligent_detect = {}
                continue
            current_route = getattr(query, "intelligent_detect", {}) or {}
            if saved_route.get("data_flow_id") and current_route.get("data_flow_id"):
                current_route.setdefault("use_sdk", False)
            if getattr(query, "intelligent_detect_in_request", False):
                continue
            if saved_route and not current_route:
                query.intelligent_detect = copy.deepcopy(saved_route)
                if query.intelligent_detect.get("data_flow_id"):
                    query.intelligent_detect.setdefault("use_sdk", False)

    def _mark_new_kpi_routes(self, previous_strategy=None, *, reuse_positionally=True):
        kpi_type = AlgorithmModel.AlgorithmChoices.IntelligentDetect
        if previous_strategy is not None:
            persisted_items = [item.id for item in previous_strategy.items]
            persisted_algorithms = [
                (item.id, algorithm.id, algorithm.type)
                for item in previous_strategy.items
                for algorithm in item.algorithms
            ]
        elif self.id <= 0:
            persisted_items = []
            persisted_algorithms = []
        else:
            persisted_items = list(
                ItemModel.objects.filter(strategy_id=self.id).order_by("id").values_list("id", flat=True)
            )
            persisted_algorithms = list(
                AlgorithmModel.objects.filter(strategy_id=self.id)
                .order_by("id")
                .values_list("item_id", "id", "type")
            )

        algorithms_by_item: dict[int, list[tuple[int, str]]] = defaultdict(list)
        for item_id, algorithm_id, algorithm_type in persisted_algorithms:
            algorithms_by_item[item_id].append((algorithm_id, algorithm_type))

        new_queries = set()
        item_matches = self._match_reused_ids([item.id for item in self.items], persisted_items)
        for item, stored_item_id in zip(self.items, item_matches):
            available = dict(algorithms_by_item.get(stored_item_id, []))
            algorithm_matches = self._match_reused_ids(
                [algorithm.id for algorithm in item.algorithms], list(available), reuse_positionally=reuse_positionally
            )
            matches = [
                (record_id, available[record_id]) if record_id is not None else None for record_id in algorithm_matches
            ]

            has_existing_kpi = any(
                algorithm.type == kpi_type and matched is not None and matched[1] == kpi_type
                for algorithm, matched in zip(item.algorithms, matches)
            )
            has_other_aiops_algorithm = any(
                algorithm.type in AlgorithmModel.AIOPS_ALGORITHMS and algorithm.type != kpi_type
                for algorithm in item.algorithms
            )
            for algorithm, matched in zip(item.algorithms, matches):
                if algorithm.type != kpi_type or (matched is not None and matched[1] == kpi_type):
                    continue

                config = dict(algorithm.config or {})
                config["grey_to_bkfara"] = True
                algorithm.config = config
                shared_legacy_flow = len(item.algorithms) > 1 and any(
                    query.data_type_label == DataTypeLabel.TIME_SERIES
                    and (getattr(query, "intelligent_detect", {}) or {}).get("use_sdk") is not True
                    and (
                        (getattr(query, "intelligent_detect", {}) or {}).get("data_flow_id")
                        or has_existing_kpi
                        or has_other_aiops_algorithm
                    )
                    for query in item.query_configs
                )
                if shared_legacy_flow:
                    config["grey_to_bkfara"] = False
                    algorithm.config = config
                    raise ValidationError(_("[R02] 新 KPI 与旧 Flow 共用查询，尚不支持独立路由"))
                for query in item.query_configs:
                    if query.data_type_label in (DataTypeLabel.TIME_SERIES, DataTypeLabel.LOG, DataTypeLabel.EVENT):
                        query.intelligent_detect = {"use_sdk": True, "status": SDKDetectStatus.PREPARING}
                        new_queries.add(query)
                        item.time_delay = 60
        return new_queries

    def check_aiops_access(self, previous_strategy=None, *, save_algorithm=False, new_kpi_queries=None):
        """
        检查智能监控接入配置
        (目前仅支持监控时序、计算平台时序数据)
        """
        from bkmonitor.models import AlgorithmModel

        # 1. 获取配置的智能检测算法(AIOPS)
        intelligent_algorithm = None
        algorithm_plan_id = None
        for algorithm in chain(*(item.algorithms for item in self.items)):
            if algorithm.type in AlgorithmModel.AIOPS_ALGORITHMS:
                intelligent_algorithm = algorithm.type
                algorithm_plan_id = algorithm.config.get("plan_id", 0)
                break

        if save_algorithm:
            self.validate_strict_kpi_routes()
            has_strict_kpi = any(
                is_strict_kpi(algorithm.type, algorithm.config)
                for item in self.items
                for algorithm in item.algorithms
                if algorithm.type in AlgorithmModel.AIOPS_ALGORITHMS
            )
            has_kpi_bkm_route = any(
                (getattr(query, "intelligent_detect", {}) or {}).get(BKFARA_RESOURCE) == KPI_BKM
                for item in self.items
                for query in item.query_configs
            )
            if (has_strict_kpi or has_kpi_bkm_route) and self.configure_saved_kpi_route(previous_strategy):
                return False, intelligent_algorithm


        if not settings.IS_ACCESS_BK_DATA:
            return False, ""

        # 2. 未找到配置的智能检测算法(AIOPS)，则直接返回
        if not intelligent_algorithm:
            return False, ""

        if not save_algorithm and previous_strategy and str(self.id) not in settings.AIOPS_KPI_STRICT_SDK_ROLLBACK_IDS:
            # V1 metadata edits and history replay are not a new algorithm selection.
            if len(self.items) == 1 and len(self.items[0].query_configs) == 1 and (
                getattr(self.items[0].query_configs[0], "intelligent_detect", {}) or {}
            ).get(BKFARA_RESOURCE) == KPI_BKM:
                return False, intelligent_algorithm
            if any(
                (getattr(q, "intelligent_detect", {}) or {}).get(BKFARA_RESOURCE) == KPI_BKM
                for item in previous_strategy.items
                for q in item.query_configs
            ):
                previous_strategy = None

        if (
            intelligent_algorithm == AlgorithmModel.AlgorithmChoices.IntelligentDetect
            and algorithm_plan_id == KPI_STRICT_PLAN_ID
            and len(self.items) == 1
        ):
            if self._configure_strict_kpi_route(previous_strategy):
                return False, intelligent_algorithm
            # A pre-edited API payload must not fall through to generic SDK routing
            # when this canary has no isolated query or valid previous route.
            if str(self.id) in settings.AIOPS_KPI_STRICT_SDK_STRATEGY_IDS and any(
                (getattr(q, "intelligent_detect", {}) or {}).get("use_sdk")
                for item in self.items
                for q in item.query_configs
            ):
                raise ValidationError(_("严格模式切换缺少可独立切换的查询或有效原路由"))

        # 4. 遍历每个监控项的查询配置，以判断数据来源并执行相应处理逻辑
        need_access = False
        for item in self.items:
            item_algorithm = next(
                (algorithm for algorithm in item.algorithms if algorithm.type in AlgorithmModel.AIOPS_ALGORITHMS), None
            )
            if not item_algorithm:
                continue
            item_algorithm_name = item_algorithm.type
            item_algorithm_plan_id = item_algorithm.config.get("plan_id", 0)
            for query_config in item.query_configs:
                if (getattr(query_config, "intelligent_detect", {}) or {}).get(BKFARA_RESOURCE) == KPI_BKM:
                    continue
                query_needs_access = self.check_aiops_query_config(
                    query_config,
                    item_algorithm_name,
                    item_algorithm_plan_id,
                    force_preparing=bool(new_kpi_queries and query_config in new_kpi_queries),
                )
                need_access = need_access or query_needs_access
                if getattr(query_config, "intelligent_detect", {}).get("use_sdk", False):
                    item.time_delay = 60

        return need_access, intelligent_algorithm

    def _isolated_kpi_components(self, item=None):
        # SDK init and predict consume the first query. Never switch a query shared by two SDK algorithms.
        if item is None:
            if len(self.items) != 1:
                return None
            item = self.items[0]
        algorithms = [a for a in item.algorithms if a.type in AlgorithmModel.AIOPS_ALGORITHMS]
        if len(algorithms) != 1 or len(item.query_configs) != 1:
            return None
        algorithm, query = algorithms[0], item.query_configs[0]
        if (
            algorithm.type != AlgorithmModel.AlgorithmChoices.IntelligentDetect
            or query.data_type_label != DataTypeLabel.TIME_SERIES
            or query.data_source_label not in (DataSourceLabel.BK_MONITOR_COLLECTOR, DataSourceLabel.BK_DATA)
            or not getattr(query, "result_table_id", None)
        ):
            return None
        return item, algorithm, query

    def validate_strict_kpi_routes(self, *, item_ids=None):
        if str(self.id) in settings.AIOPS_KPI_STRICT_SDK_ROLLBACK_IDS:
            return
        for item in self.items:
            if item_ids is not None and item.id not in item_ids:
                continue
            if any(
                is_strict_kpi(a.type, a.config)
                for a in item.algorithms
                if a.type in AlgorithmModel.AIOPS_ALGORITHMS
            ) and not self._isolated_kpi_components(item):
                raise ValidationError(_("严格模式需要独立的时序查询和受支持的数据源"))

    def configure_saved_kpi_route(self, previous_strategy, *, keep_deployment=False, item_ids=None):
        """Only explicit algorithm saves opt in; loading a strategy never selects a new deployment."""
        if str(self.id) in settings.AIOPS_KPI_STRICT_SDK_ROLLBACK_IDS:
            return False
        if len(self.items) == 1 and item_ids is not None and self.items[0].id not in item_ids:
            return False
        if len(self.items) > 1:
            old_items = previous_strategy.items if previous_strategy else []
            old_by_id = {item.id: item for item in old_items}
            matches = self._match_reused_ids([getattr(item, "id", 0) for item in self.items], list(old_by_id))
            for item, match in zip(self.items, matches):
                if item_ids is not None and item.id not in item_ids:
                    continue
                if match is not None and item_ids is None:
                    old_item = old_by_id[match]
                    if not self._strict_kpi_item_config_changed(item, old_item):
                        continue
                # Apply the same route rules independently to each item.
                scoped = copy.copy(self)
                scoped.items = [item]
                previous = None
                if match is not None:
                    previous = copy.copy(previous_strategy)
                    previous.items = [old_by_id[match]]
                scoped.configure_saved_kpi_route(previous, keep_deployment=keep_deployment)
            return False
        components = self._isolated_kpi_components()
        if not components:
            # A strategy can contain independently routed items. Preserve a previously
            # selected deployment only for the same persisted item and query.
            def match_records(current, previous):
                by_id = {getattr(record, "id", None): record for record in previous}
                reserved = {getattr(record, "id", None) for record in current if getattr(record, "id", None) in by_id}
                remaining = iter(record for record in previous if getattr(record, "id", None) not in reserved)
                return [(record, by_id.get(getattr(record, "id", None)) or next(remaining, None)) for record in current]

            old_items = previous_strategy.items if previous_strategy else []
            for item, old_item in match_records(self.items, old_items):
                algorithms = [a for a in item.algorithms if a.type in AlgorithmModel.AIOPS_ALGORITHMS]
                old_algorithms = (
                    [a for a in old_item.algorithms if a.type in AlgorithmModel.AIOPS_ALGORITHMS] if old_item else []
                )
                old_queries = old_item.query_configs if old_item else []
                for query, old_query in match_records(item.query_configs, old_queries):
                    route = getattr(query, "intelligent_detect", {}) or {}
                    old_route = getattr(old_query, "intelligent_detect", {}) or {}
                    if (
                        old_route.get(BKFARA_RESOURCE) == KPI_BKM
                        and len(algorithms) == 1
                        and len(old_algorithms) == 1
                        and is_strict_kpi(algorithms[0].type, algorithms[0].config)
                    ):
                        route = copy.deepcopy(old_route)
                        if (
                            old_item.target != item.target
                            or old_item.functions != item.functions
                            or old_item.expression != item.expression
                            or self._kpi_history_query(old_query) != self._kpi_history_query(query)
                            or not keep_deployment
                            and old_algorithms[0].config.get("enable_week_compare", False)
                            != algorithms[0].config.get("enable_week_compare", False)
                        ):
                            reset_bkm_preparation(route)
                        query.intelligent_detect = route
                        if not keep_deployment:
                            algorithms[0].config.update(grey_to_bkfara=True, service_name="strict")
                        item.time_delay = old_item.time_delay if len(item.algorithms) > 1 else 60
                        item.persist_route_time_delay = True
                    elif route.get(BKFARA_RESOURCE) == KPI_BKM:
                        query.intelligent_detect = {}
            return False
        item, algorithm, query = components
        old_item = previous_strategy.items[0] if previous_strategy and len(previous_strategy.items) == 1 else None
        old_query = old_item.query_configs[0] if old_item and len(old_item.query_configs) == 1 else None
        old_algorithms = [a for a in old_item.algorithms if a.type == algorithm.type] if old_item else []
        old_algorithm = old_algorithms[0] if len(old_algorithms) == 1 else None
        old_config = old_algorithm.config if old_algorithm else {}
        old_route = getattr(old_query, "intelligent_detect", {}) or {}
        if keep_deployment and old_route.get(BKFARA_RESOURCE) != KPI_BKM:
            # A query patch (including a copied route) is not an algorithm save.
            if (getattr(query, "intelligent_detect", {}) or {}).get(BKFARA_RESOURCE) == KPI_BKM:
                query.intelligent_detect = old_route.copy()
            return False
        if (
            old_algorithm
            and old_algorithm.instance is not None
            and (is_strict_kpi(algorithm.type, algorithm.config) or is_strict_kpi(algorithm.type, old_config))
        ):
            algorithm.config = algorithm._merge_with_db_config(old_algorithm.instance)
        if not is_strict_kpi(algorithm.type, algorithm.config):
            requested_route = getattr(query, "intelligent_detect", {}) or {}
            clear_stale_strict_model(algorithm.type, algorithm.config)
            if requested_route.get(BKFARA_RESOURCE) == KPI_BKM or (
                requested_route.get("use_sdk")
                and (
                    is_strict_kpi(algorithm.type, old_config)
                    or requested_route.get("strict_mode")
                    or requested_route.get(KPI_STRICT_LEGACY_ROUTE_KEY)
                )
            ):
                # Drop the old strict target without forcing SDK on a replacement Flow plan.
                query.intelligent_detect = (
                    {"use_sdk": True, "status": SDKDetectStatus.PREPARING} if requested_route.get("use_sdk") else {}
                )
            return False

        same_metric = old_query and all(
            getattr(query, field, None) == getattr(old_query, field, None)
            for field in ("data_source_label", "result_table_id", "metric_field")
        )
        snapshot = None
        if same_metric and is_strict_kpi(algorithm.type, old_config):
            snapshot = old_route.get(KPI_STRICT_LEGACY_ROUTE_KEY)
            if not old_route.get("use_sdk") and old_route.get("data_flow_id"):
                snapshot = {
                    "intelligent_detect": old_route.copy(),
                    "time_delay": old_item.time_delay,
                    "service_name": old_config.get("service_name", "default"),
                }
        route = {"use_sdk": True, "strict_mode": True, BKFARA_RESOURCE: KPI_BKM, "status": SDKDetectStatus.PREPARING}
        if snapshot:
            route[KPI_STRICT_LEGACY_ROUTE_KEY] = snapshot
        if (
            same_metric
            and is_strict_kpi(algorithm.type, old_config)
            and old_route.get(BKFARA_RESOURCE) == KPI_BKM
            and (keep_deployment or old_config.get("grey_to_bkfara") is True)
            and old_item.target == item.target
            and old_item.functions == item.functions
            and old_item.expression == item.expression
            and old_config.get("enable_week_compare", False) == algorithm.config.get("enable_week_compare", False)
            and self._kpi_history_query(old_query) == self._kpi_history_query(query)
        ):
            route = {**route, **old_route}
        else:
            reset_bkm_preparation(route)
        query.intelligent_detect = route
        if not keep_deployment:
            algorithm.config.update(grey_to_bkfara=True, service_name="strict")
        item.time_delay = (old_item.time_delay if old_item else item.time_delay) if len(item.algorithms) > 1 else 60
        item.persist_route_time_delay = True
        return True

    def _strict_kpi_item_config_changed(self, item, old_item):
        if (
            item.target != old_item.target
            or item.functions != old_item.functions
            or item.expression != old_item.expression
            or item.time_delay != old_item.time_delay
        ):
            return True

        if [
            (algorithm.type, algorithm.level, algorithm.config or {}) for algorithm in item.algorithms
        ] != [
            (algorithm.type, algorithm.level, algorithm.config or {}) for algorithm in old_item.algorithms
        ]:
            return True
        if len(item.query_configs) != len(old_item.query_configs):
            return True
        return any(
            self._kpi_history_query(query) != self._kpi_history_query(old_query)
            for query, old_query in zip(item.query_configs, old_item.query_configs)
        )

    @staticmethod
    def _kpi_history_query(query):
        # Compare as persisted: the form may omit defaults and target expansion uses an unordered set of dimensions.
        serializer = query.get_serializer_class(query.data_source_label, query.data_type_label)(data=query.to_dict())
        serializer.is_valid(raise_exception=True)
        config = {k: v for k, v in serializer.validated_data.items() if k not in ("id", "intelligent_detect")}
        config["agg_dimension"] = sorted(config.get("agg_dimension") or [])
        return config

    def _configure_strict_kpi_route(self, previous_strategy):
        components = self._isolated_kpi_components()
        if not components:
            return False
        item, algorithm, query = components

        previous_item = item
        if previous_strategy:
            if len(previous_strategy.items) != 1:
                return False
            previous_item = previous_strategy.items[0]
            if len(previous_item.query_configs) != 1:
                return False
        previous_algorithm = next(
            (
                a
                for a in previous_item.algorithms
                if a.type == algorithm.type and a.config.get("plan_id") == KPI_STRICT_PLAN_ID
            ),
            None,
        )
        previous_query = previous_item.query_configs[0]
        if previous_algorithm is None or (
            getattr(previous_query, "result_table_id", None) != query.result_table_id
            or getattr(previous_query, "metric_field", None) != getattr(query, "metric_field", None)
        ):
            return False
        previous_route = getattr(previous_query, "intelligent_detect", {}) or {}
        snapshot = previous_route.get(KPI_STRICT_LEGACY_ROUTE_KEY)
        strategy_id = str(self.id)
        if strategy_id in settings.AIOPS_KPI_STRICT_SDK_ROLLBACK_IDS:
            if previous_route.get("use_sdk"):
                if (
                    not snapshot
                    or not snapshot.get("intelligent_detect", {}).get("data_flow_id")
                    or "time_delay" not in snapshot
                ):
                    raise ValidationError(_("严格模式试点缺少旧 Flow 配置，无法回退"))
                query.intelligent_detect = {**snapshot["intelligent_detect"], "use_sdk": False}
                item.time_delay = snapshot["time_delay"]
                algorithm.config["service_name"] = snapshot.get("service_name", "default")
            elif previous_route.get("data_flow_id"):
                # A retried rollback must not initiate a second BKBase access.
                query.intelligent_detect = previous_route.copy()
                item.time_delay = previous_item.time_delay
                algorithm.config["service_name"] = previous_algorithm.config.get("service_name", "default")
            else:
                return False
            algorithm.persist_route_service_name = True
            item.persist_route_time_delay = True
            return True

        migrated = (
            previous_strategy
            and previous_route.get("use_sdk")
            and (snapshot or previous_route.get("strict_mode") is True)
        )
        if not migrated and strategy_id not in settings.AIOPS_KPI_STRICT_SDK_STRATEGY_IDS:
            return False
        if not previous_route.get("use_sdk") and previous_route.get("data_flow_id"):
            snapshot = {
                "intelligent_detect": previous_route.copy(),
                "time_delay": previous_item.time_delay,
                "service_name": previous_algorithm.config.get("service_name", "default"),
            }
        if not snapshot and not previous_route.get("use_sdk"):
            return False

        if migrated:
            # An ordinary save may omit fields written by SDK preparation.
            query.intelligent_detect = {"status": SDKDetectStatus.PREPARING, **previous_route, "strict_mode": True}
        else:
            query.intelligent_detect = {"use_sdk": True, "status": SDKDetectStatus.PREPARING, "strict_mode": True}
            if snapshot:
                query.intelligent_detect[KPI_STRICT_LEGACY_ROUTE_KEY] = snapshot
        if len(item.algorithms) > 1:
            item.time_delay = snapshot["time_delay"] if snapshot else previous_item.time_delay
        else:
            item.time_delay = 60
        item.persist_route_time_delay = True
        # The strict model is selected per call. Keep the stored service even for pre-edited requests.
        if "service_name" in previous_algorithm.config:
            algorithm.config["service_name"] = previous_algorithm.config["service_name"]
        else:
            algorithm.config.pop("service_name", None)
        return True

    def check_aiops_query_config(
        self,
        query_config: QueryConfig,
        algorithm_name: str = None,
        algorithm_plan_id: int = None,
        *,
        force_preparing: bool = False,
    ):
        # 4.1 如果数据类型不是时序数据，则跳过不处理
        if query_config.data_type_label not in (DataTypeLabel.TIME_SERIES, DataTypeLabel.LOG, DataTypeLabel.EVENT):
            return False

        # 4.2 标记是否需要接入智能检测算法，默认False表示不接入
        need_access = False
        # 4.3.1 目前result_table_id为空的指标，不在计算平台或者无法接入计算平台
        if getattr(query_config, "result_table_id", None):
            # 4.3.2 如果数据来源是监控采集器或者计算平台的结果表，则不支持一些特殊过滤条件
            if query_config.data_source_label not in (DataSourceLabel.BK_MONITOR_COLLECTOR, DataSourceLabel.BK_DATA):
                data_source_label_name = DATA_SOURCE_LABEL_ALIAS.get(
                    query_config.data_source_label, query_config.data_source_label
                )

                plan = AlgorithmChoiceConfig.objects.filter(id=algorithm_plan_id).first()
                if not plan:
                    raise ValidationError(_("未找到当前智能算法的方案配置，请联系系统管理员"))

                unsupported_algorithms = [
                    "log_patterns_anomaly_detection_with_dimensions",
                    "general_anomaly_detection_for_crash_failure_metric",
                ]
                if plan.name in unsupported_algorithms:
                    raise ValidationError(_(f"{plan.alias}算法不支持数据来源: {data_source_label_name}"))

            if query_config.data_source_label in (DataSourceLabel.BK_MONITOR_COLLECTOR, DataSourceLabel.BK_DATA):
                need_access = True

        # 4.4 如果不需要走bkbase接入流程或者配置使用SDK进行检测，则更新query_config中关于使用sdk的配置
        intelligent_detect = getattr(query_config, "intelligent_detect", {})
        if force_preparing:
            query_config.intelligent_detect = {"use_sdk": True, "status": SDKDetectStatus.PREPARING}
            return False
        default_switch = (
            True
            if (
                algorithm_plan_id == settings.BK_DATA_PLAN_ID_INTELLIGENT_DETECTION
                or algorithm_name
                in (
                    AlgorithmModel.AlgorithmChoices.AbnormalCluster,
                    AlgorithmModel.AlgorithmChoices.TimeSeriesForecasting,
                )
            )
            else False
        )
        # 如果已经配置了使用SDK，则不再走bkbase接入的方式，默认使用SDK的方式进行检测
        if (
            intelligent_detect.get("use_sdk", default_switch)
            and algorithm_name != AlgorithmModel.AlgorithmChoices.HostAnomalyDetection
        ):
            # 不保留原来的配置（主要是为了清理dataflow的配置，后续dataflow的任务会统一清理）
            intelligent_detect = {"use_sdk": True}
            if algorithm_name == AlgorithmModel.AlgorithmChoices.AbnormalCluster:
                # 离群检测不需要历史依赖，因此如果使用SDK，默认可以直接进行检测
                intelligent_detect["status"] = SDKDetectStatus.READY
            else:
                intelligent_detect["status"] = SDKDetectStatus.PREPARING
            need_access = False

        query_config.intelligent_detect = intelligent_detect

        return need_access

    def access_aiops(self, algorithm_name: str = None):
        """执行实际AIOPS接入逻辑

        :param algorithm_name: 算法名称

        - 监控时序数据(以监控管理员身份配置)
            1. 走kafka接入，配置好清洗规则，接入到计算平台
            2. 走dataflow，进行downsample操作，得到一张结果表，保存到metadata的bkdatastorage表中
            3. 走dataflow，根据策略配置的查询sql，创建好实时计算节点，在节点后配置好智能检测节点
        - 计算平台数据(根据用户身份配置)
            1. 直接走dataflow，根据策略配置的查询sql，创建好实时计算节点，在节点后配置好智能检测节点
        """
        for item in self.items:
            item_algorithm = next(
                (algorithm for algorithm in item.algorithms if algorithm.type in AlgorithmModel.AIOPS_ALGORITHMS), None
            )
            if not item_algorithm:
                continue
            effective_algorithm = item_algorithm
            for query_config in item.query_configs:
                if (getattr(query_config, "intelligent_detect", {}) or {}).get("use_sdk") is True:
                    continue
                if effective_algorithm:
                    self.access_algorithm_by_query_config(query_config, effective_algorithm)

    def access_algorithm_by_query_config(self, query_config: QueryConfig, algorithm_name: str, *, item_id=None):
        """根据查询配置把算法对应的后台任务接入到bkbase中.

        :param query_config: 查询配置
        :param algorithm_name: 算法名称
        """
        from monitor_web.tasks import get_aiops_access_func

        if not isinstance(algorithm_name, str):
            algorithm_name = algorithm_name.type
        if item_id is None:
            item_id = next(
                (item.id for item in self.items if query_config in item.query_configs),
                getattr(query_config, "item_id", None),
            )

        if query_config.data_type_label != DataTypeLabel.TIME_SERIES:
            return

        # 如果数据来源是计算平台，则需要先进行授权给监控项目，再标记需要接入智能检测算法
        if query_config.data_source_label == DataSourceLabel.BK_DATA:
            # 授权给监控项目(以创建或更新策略的用户来请求一次授权)
            if algorithm_name in (
                set(AlgorithmModel.AIOPS_ALGORITHMS) - set(AlgorithmModel.AUTHORIZED_SOURCE_ALGORITHMS)
            ):
                # 主机异常检测使用业务主机观测场景的flow，因此不需要授权
                from bkmonitor.dataflow import auth

                auth.ensure_has_permission_with_rt_id(
                    bk_username=get_global_user() or settings.BK_DATA_PROJECT_MAINTAINER,
                    rt_id=query_config.result_table_id,
                    project_id=settings.BK_DATA_PROJECT_ID,
                )

        # 接入智能检测算法
        intelligent_detect = getattr(query_config, "intelligent_detect", {})
        # 如果已经配置了使用SDK，则不再走bkbase接入的方式
        if not intelligent_detect.get("use_sdk", False):
            # 4.3.1 标记当前查询配置需要接入智能检测算法，并保存算法接入状态为等待中，及重试接入次数为0
            intelligent_detect["status"] = AccessStatus.PENDING
            intelligent_detect["retries"] = 0
            intelligent_detect["message"] = ""
            intelligent_detect["task_id"] = None

            # 4.3.2 仅在web运行模式下，异步接入智能检测算法
            if settings.ROLE == "web":
                access_func = get_aiops_access_func(algorithm_name)
                if algorithm_name == AlgorithmModel.AlgorithmChoices.IntelligentDetect:
                    task = access_func.delay(self.id, item_id, query_config.id)
                else:
                    task = access_func.delay(self.id)
                intelligent_detect["task_id"] = task.id
                if algorithm_name == AlgorithmModel.AlgorithmChoices.IntelligentDetect:
                    scheduled_routes = getattr(self, "_scheduled_aiops_legacy_routes", set())
                    scheduled_routes.add((item_id, query_config.id))
                    self._scheduled_aiops_legacy_routes = scheduled_routes

        query_config.intelligent_detect = intelligent_detect
        query_config.save()

    @classmethod
    def get_priority_group_key(cls, bk_biz_id: int, items: list[Item], priority_group_key: str = ""):
        """
        获取优先级分组key
        """
        if priority_group_key:
            # 指定优先级分组key的场景，需要判定是自动算的还是用户指定的
            # 自动算的是16位uuid，用户指定带固定前缀 PGK:
            if priority_group_key.startswith(CUSTOM_PRIORITY_GROUP_PREFIX):
                return priority_group_key

        query_config_fields = [
            "functions",
            "metric_field",
            "agg_dimension",
            "agg_interval",
            "agg_method",
            "bkmonitor_strategy_id",
            "custom_event_name",
            "result_table_id",
            "index_set_id",
            "alert_name",
            "keywords_query_string",
        ]

        query = []
        for item in items:
            query_config = item.query_configs[0]

            item_query = {
                "bk_biz_id": bk_biz_id,
                "data_source_label": query_config.data_source_label,
                "data_type_label": query_config.data_type_label,
                "expression": item.expression,
                "functions": item.functions,
                "query_configs": [],
            }

            for query_config in item.query_configs:
                new_query_config = {}

                for field in query_config_fields:
                    new_query_config[field] = getattr(query_config, field, None)

                # 聚合维度排序
                if new_query_config["agg_dimension"]:
                    new_query_config["agg_dimension"] = sorted(new_query_config["agg_dimension"])

                # promql需要去除条件
                if getattr(query_config, "promql", None):
                    try:
                        origin_config = api.unify_query.promql_to_struct(promql=query_config.promql)["data"]
                        for _query in origin_config["query_list"]:
                            _query["conditions"] = {"field_list": [], "condition_list": []}
                        origin_config["space_uid"] = bk_biz_id_to_space_uid(bk_biz_id)
                        promql = api.unify_query.struct_to_promql(origin_config)["promql"]
                        new_query_config["promql"] = promql
                    except Exception as e:
                        logger.error(f"promql转换失败：{query_config.promql}, {e}")
                        new_query_config["promql"] = query_config.promql

                item_query["query_configs"].append(new_query_config)
            query.append(item_query)

        content = json.dumps(query, sort_keys=True)
        return xxhash.xxh64(content).hexdigest()

    def supplement_inst_target_dimension(self, items: list[Item] | None = None) -> None:
        """
        静态目标补全静态维度
        """
        is_ipv6 = is_ipv6_biz(self.bk_biz_id)
        if is_ipv6:
            host_dimensions = {"bk_host_id"}
        else:
            host_dimensions = {"bk_target_ip"}

        for item in self.items if items is None else items:
            if not item.target or not item.target[0]:
                return

            target = item.target[0][0]
            if target["field"] not in [TargetFieldType.host_target_ip, TargetFieldType.host_ip]:
                return

            for query_config in item.query_configs:
                if (
                    query_config.data_source_label != DataSourceLabel.BK_MONITOR_COLLECTOR
                    or query_config.data_type_label != DataTypeLabel.TIME_SERIES
                ):
                    continue
                agg_dimension = set(query_config.agg_dimension)
                target_dimensions = set(host_dimensions)
                if not is_ipv6:
                    if "bk_cloud_id" in agg_dimension and "bk_target_cloud_id" not in agg_dimension:
                        host_cloud_dimension = "bk_cloud_id"
                    else:
                        host_cloud_dimension = "bk_target_cloud_id"
                    target_dimensions.add(host_cloud_dimension)
                query_config.agg_dimension = list(agg_dimension | target_dimensions)

    def delete(self):
        if self.id == 0:
            return

        StrategyModel.ensure_editable([self.id])
        StrategyModel.objects.filter(id=self.id).delete()
        RelationModel.objects.filter(strategy_id=self.id).delete()
        DetectModel.objects.filter(strategy_id=self.id).delete()
        ItemModel.objects.filter(strategy_id=self.id).delete()
        AlgorithmModel.objects.filter(strategy_id=self.id).delete()
        QueryConfigModel.objects.filter(strategy_id=self.id).delete()
        StrategyLabel.objects.filter(strategy_id=self.id).delete()
        IssueConfig.delete(self.id)

    @classmethod
    def delete_by_strategy_ids(cls, strategy_ids: list[int], *, bcs_cleanup: bool = False):
        """
        批量删除策略
        """
        from bkmonitor.models.issue import StrategyIssueConfig

        if not bcs_cleanup:
            StrategyModel.ensure_editable(strategy_ids)
        histories = []
        for strategy_id in strategy_ids:
            histories.append(
                StrategyHistoryModel(
                    create_user=cls._get_username(),
                    strategy_id=strategy_id,
                    operate="delete",
                )
            )
        StrategyHistoryModel.objects.bulk_create(histories, batch_size=100)

        StrategyModel.objects.filter(id__in=strategy_ids).delete()
        RelationModel.objects.filter(strategy_id__in=strategy_ids).delete()
        DetectModel.objects.filter(strategy_id__in=strategy_ids).delete()
        ItemModel.objects.filter(strategy_id__in=strategy_ids).delete()
        AlgorithmModel.objects.filter(strategy_id__in=strategy_ids).delete()
        QueryConfigModel.objects.filter(strategy_id__in=strategy_ids).delete()
        StrategyLabel.objects.filter(strategy_id__in=strategy_ids).delete()
        StrategyIssueConfig.objects.filter(strategy_id__in=strategy_ids).delete()

    @classmethod
    def from_models(cls, strategies: list[StrategyModel] | QuerySet) -> list["Strategy"]:
        """
        数据模型转换为策略对象

        :param strategies: 策略模型列表或QuerySet，包含要转换为策略对象的数据模型。
        :return: List["Strategy"]策略对象列表
        """
        # 提取所有策略的ID
        strategy_ids = [s.id for s in strategies]

        # 当接收到大量策略模型时，为了避免查询数据库时带来的巨大开销，采用全量查询的方式。
        if len(strategy_ids) > 500:
            item_query = ItemModel.objects.all()
            detect_query = DetectModel.objects.all()
            algorithm_query = AlgorithmModel.objects.all()
            query_config_query = QueryConfigModel.objects.all()
            label_query = StrategyLabel.objects.all()
            related_query = RelationModel.objects.all()
        else:
            item_query = ItemModel.objects.filter(strategy_id__in=strategy_ids)
            detect_query = DetectModel.objects.filter(strategy_id__in=strategy_ids)
            algorithm_query = AlgorithmModel.objects.filter(strategy_id__in=strategy_ids)
            query_config_query = QueryConfigModel.objects.filter(strategy_id__in=strategy_ids)
            label_query = StrategyLabel.objects.filter(strategy_id__in=strategy_ids)
            related_query = RelationModel.objects.filter(strategy_id__in=strategy_ids)

        # 将查询结果整理为字典，便于后续根据策略ID快速查找
        # {strategy_id: [strategy_model]}
        items: dict[int, list[ItemModel]] = defaultdict(list)
        for item in item_query:
            items[item.strategy_id].append(item)

        detects: dict[int, list[DetectModel]] = defaultdict(list)
        for detect in detect_query:
            detects[detect.strategy_id].append(detect)

        algorithms: dict[int, list[AlgorithmModel]] = defaultdict(list)
        for algorithm in algorithm_query:
            algorithms[algorithm.item_id].append(algorithm)

        query_configs: dict[int, list[QueryConfigModel]] = defaultdict(list)
        for query_config in query_config_query:
            query_configs[query_config.item_id].append(query_config)

        labels: dict[int, list[str]] = defaultdict(list)
        for label in label_query:
            labels[label.strategy_id].append(label.label_name.strip("/"))

        # 策略关联的自愈套餐及告警组配置
        action_config_ids = set()
        actions: dict[int, list[RelationModel]] = defaultdict(list)
        notices: dict[int, list[RelationModel]] = defaultdict(list)
        for action in related_query:
            if action.relate_type == RelationModel.RelateType.NOTICE:
                notices[action.strategy_id].append(action)
            else:
                actions[action.strategy_id].append(action)
            action_config_ids.add(action.config_id)

        # 查询关联自愈套餐
        action_config_ids = list(action_config_ids)
        if len(action_config_ids) > 500:
            action_query = ActionConfig.objects.all()
        else:
            action_query = ActionConfig.objects.filter(id__in=action_config_ids)
        action_configs: dict[int, ActionConfig] = {}
        for action_config in action_query:
            action_configs[action_config.id] = action_config

        # 根据查询和处理结果，创建策略对象
        records = []
        for strategy in strategies:
            record = Strategy(
                bk_biz_id=strategy.bk_biz_id,
                id=strategy.id,
                name=strategy.name,
                scenario=strategy.scenario,
                is_enabled=strategy.is_enabled,
                is_invalid=strategy.is_invalid,
                invalid_type=strategy.invalid_type,
                source=strategy.source,
                type=strategy.type,
                update_time=strategy.update_time,
                update_user=strategy.update_user,
                create_user=strategy.create_user,
                create_time=strategy.create_time,
                labels=labels.get(strategy.id, []),
                app=strategy.app,
                path=strategy.path,
                priority=strategy.priority,
                priority_group_key=strategy.priority_group_key,
                instance=strategy,
            )

            # 为策略对象的items、actions、detects和notice属性赋值
            record.items = Item.from_models(items[strategy.id], algorithms, query_configs)
            record.actions = ActionRelation.from_models(actions[strategy.id], action_configs)
            record.detects = Detect.from_models(detects[strategy.id])

            record_notices = NoticeRelation.from_models(notices[strategy.id], action_configs)
            if record_notices:
                record.notice = record_notices[0]
            else:
                record.notice = NoticeRelation(strategy_id=strategy.id)

            records.append(record)

        # 批量加载 StrategyIssueConfig（避免 N+1）
        from bkmonitor.models.issue import StrategyIssueConfig

        # is_enabled=False 是历史遗留的关闭记录，与删除等价，不返回给调用方
        if len(strategy_ids) > 500:
            issue_config_query = StrategyIssueConfig.objects.filter(is_enabled=True)
        else:
            issue_config_query = StrategyIssueConfig.objects.filter(strategy_id__in=strategy_ids, is_enabled=True)
        issue_configs: dict[int, IssueConfig] = {c.strategy_id: IssueConfig.from_model(c) for c in issue_config_query}
        for record in records:
            record.issue_config = issue_configs.get(record.id)

        return records

    @property
    def target_type(self):
        """
        监控目标类型
        """
        if not self.items or not self.items[0].query_configs:
            return DataTarget.NONE_TARGET

        query_config = self.items[0].query_configs[0]
        if self.scenario in HOST_SCENARIO and query_config.data_source_label == DataSourceLabel.BK_MONITOR_COLLECTOR:
            return DataTarget.HOST_TARGET
        elif (
            self.scenario in SERVICE_SCENARIO and query_config.data_source_label == DataSourceLabel.BK_MONITOR_COLLECTOR
        ):
            return DataTarget.SERVICE_TARGET

        return DataTarget.NONE_TARGET

    @property
    def public_dimensions(self):
        # 公共维度
        return list(reduce(lambda x, y: x & y, [set(item.public_dimensions) for item in self.items]))

    def is_composite(self) -> bool:
        """
        当前策略是否为关联告警策略
        :return: bool
        """
        for item in self.items:
            for query_config in item.query_configs:
                if query_config.data_type_label == DataTypeLabel.ALERT:
                    return True
        return False


def _render_grafana_variable_str(variables: dict[str, list[str]], value: str, mode: str = "") -> str | list:
    """
    字符串渲染grafana变量
    mode: promql, list
    """
    for variable_key, variable in variables.items():
        # 变量预处理
        if mode == "promql":
            variable_value = "|".join(variable)
        else:
            variable_value = ",".join(variable)

        # 如果值和变量相等，直接返回变量
        if value.strip() == variable_key and mode == "list":
            return variable

        value = value.replace(variable_key, variable_value)
    return value


def _render_grafana_variable(
    variables: dict[str, list[str]], value: str | list | dict, mode: str = ""
) -> str | list | dict:
    """
    递归渲染grafana变量
    $x, ${x}, {{x}}, ${x:y}
    mode: regex
    """
    if not value:
        return value

    if isinstance(value, list):
        new_values = []
        for v in value:
            if isinstance(v, dict):
                new_values.append(_render_grafana_variable(variables, v, mode))
            elif isinstance(v, str):
                new_value = _render_grafana_variable_str(variables, v, mode or "promql")

                # 如果是list模式，且变量值是list，则展开
                if isinstance(new_value, list):
                    new_values.extend(new_value)
                else:
                    new_values.append(new_value)
            else:
                new_values.append(v)
        value = new_values
    elif isinstance(value, dict):
        new_value = {}
        for k, v in value.items():
            new_value[k] = _render_grafana_variable(variables, v, mode)
        value = new_value
    elif isinstance(value, str):
        value = _render_grafana_variable_str(variables, value, mode)

    return value


def grafana_panel_to_config(panel_query: dict, variables: dict[str, list[str]]) -> dict[str, Any]:
    """
    将grafana的panel信息转换为监控策略配置格式
    variables: {"xxx": {"text": "xxx", "value": "xxx"}, "yyy": [{"text": "yyy", "value": "yyy"}]}
    """
    # 数据源检查，目前仅支持bkmonitor-timeseries-datasource
    if panel_query.get("datasource") and panel_query["datasource"]["type"] not in ["bkmonitor-timeseries-datasource"]:
        raise ValueError(f"not support datasource {panel_query['datasource']}")

    # todo: 配置预处理
    expression = "a"
    functions = []
    if panel_query.get("mode") == "code":
        promql = panel_query.get("source")
        step = panel_query.get("step")

        # 判断 promql 不能为空
        if not promql:
            raise ValidationError("promql cannot be empty")

        # 周期解析
        if step:
            interval = abs(parse_time_compare_abbreviation(step))
        else:
            interval = 60

        target = [[]]
        raw_query_configs = [
            {
                "data_source_label": DataSourceLabel.PROMETHEUS,
                "data_type_label": DataTypeLabel.TIME_SERIES,
                "agg_interval": interval,
                "promql": promql,
                "refId": "a",
            }
        ]
    else:
        # 字段映射
        raw_query_configs = []
        for query_config in panel_query.get("query_configs", []):
            # 周期解析
            interval = query_config.get("interval", 60)
            if not interval or interval == "auto":
                interval = 60
            elif query_config.get("interval_unit") == "m":
                interval *= 60

            raw_query_configs.append(
                {
                    "data_source_label": query_config["data_source_label"],
                    "data_type_label": query_config["data_type_label"],
                    "functions": query_config.get("functions", []),
                    "agg_dimension": query_config.get("group_by", []),
                    "agg_interval": interval,
                    "agg_method": query_config.get("method", "avg"),
                    "agg_condition": query_config.get("where", []),
                    "metric_field": query_config.get("metric_field", ""),
                    "result_table_id": query_config.get("result_table_id", ""),
                    "index_set_id": query_config.get("index_set_id", ""),
                    "data_label": query_config.get("data_label", ""),
                    "time_field": query_config.get("time_field", ""),
                    "refId": query_config["refId"],
                }
            )

        # 监控目标解析
        target = None
        if panel_query.get("host"):
            hosts = []
            for host in panel_query["host"]:
                ip, bk_cloud_id = host.split("|")
                hosts.append({"ip": ip, "bk_cloud_id": bk_cloud_id})
            target = {"field": TargetFieldType.host_ip, "method": "eq", "value": hosts}
        elif panel_query.get("module"):
            modules = [{"bk_obj_id": "module", "bk_inst_id": module["value"]} for module in panel_query["module"]]
            target = {"field": TargetFieldType.host_topo, "method": "eq", "value": modules}
        elif panel_query.get("cluster"):
            sets = [{"bk_obj_id": "set", "bk_inst_id": cluster["value"]} for cluster in panel_query["cluster"]]
            target = {"field": TargetFieldType.host_topo, "method": "eq", "value": sets}

        if target:
            target = [[target]]
        else:
            target = [[]]

        # 当存在表达式时，使用第一个表达式，否则生成一个or表达式
        expressions = panel_query.get("expressionList", [])
        if expressions and expressions[0].get("expression"):
            expression = expressions[0].get("expression", "")
            functions = expressions[0].get("functions", [])
        elif raw_query_configs:
            expression = " or ".join(q["refId"] for q in raw_query_configs)
            functions = []
        else:
            return

    # 配置格式化及参数渲染
    query_configs = []
    for raw_query_config in raw_query_configs:
        alias = raw_query_config["refId"]
        data_source_label = raw_query_config["data_source_label"]
        data_type_label = raw_query_config["data_type_label"]
        serializer_class = QueryConfig.get_serializer_class(data_source_label, data_type_label)
        serializer = serializer_class(data=raw_query_config)
        if not serializer.is_valid():
            raise ValidationError(serializer.errors)

        query_config = {
            "alias": alias,
            "data_source_label": data_source_label,
            "data_type_label": data_type_label,
            **serializer.validated_data,
        }

        # 渲染变量，只有特定字段支持变量渲染,维度，条件，周期，函数，promql
        fields = ["agg_dimension", "agg_condition", "promql", "functions"]
        for field in fields:
            if field not in query_config:
                continue

            # 根据字段，设置渲染模式
            mode = ""
            if field == "agg_condition":
                mode = "list"
            elif field == "promql":
                mode = "promql"

            query_config[field] = _render_grafana_variable(variables, query_config[field], mode)

        query_configs.append(query_config)

    return {
        "expression": expression,
        "functions": functions,
        "query_configs": query_configs,
        "target": target,
    }
