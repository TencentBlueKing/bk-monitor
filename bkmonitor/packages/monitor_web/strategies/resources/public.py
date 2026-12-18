"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import json
import logging
from collections import defaultdict
from typing import Any, Optional

import six
from django.core.cache import cache
from django.utils.translation import gettext as _
from elasticsearch_dsl import Q
from rest_framework import serializers
from rest_framework.exceptions import ValidationError

from bk_dataview.api import get_grafana_panel_query
from bkmonitor.documents import AlertDocument
from bkmonitor.models import QueryConfigModel, StrategyLabel, StrategyModel
from bkmonitor.strategy.new_strategy import grafana_panel_to_config
from bkmonitor.utils.common_utils import count_md5
from bkmonitor.utils.request import get_request_tenant_id
from bkmonitor.views.serializers import BusinessOnlySerializer
from constants.aiops import SCENE_METRIC_MAP, SCENE_NAME_MAPPING
from constants.alert import EventStatus
from core.drf_resource import Resource, resource
from core.unit import UNITS, load_unit
from monitor_web.strategies.constant import ValueableList
from monitor_web.tasks import parse_scene_metrics

logger = logging.getLogger(__name__)


class NoticeVariableListResource(Resource):
    """
    获取告警模板变量列表
    """

    RequestSerializer = BusinessOnlySerializer

    def perform_request(self, validated_request_data):
        return ValueableList.VALUEABLELIST


class StrategyLabelResource(Resource):
    """
    创建/修改策略标签
    """

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(required=False, default=0, label="业务ID")
        strategy_id = serializers.IntegerField(required=False, default=0, label="策略ID")
        id = serializers.CharField(required=False, label="标签ID", default=None)
        label_name = serializers.CharField(required=True, label="标签名")

        def validate_label_name(self, value):
            label_name = StrategyLabelResource.gen_label_name(value)
            return label_name

        def validate(self, attrs):
            label_name = attrs["label_name"]
            if StrategyLabel.objects.filter(
                label_name=label_name, strategy_id=attrs["strategy_id"], bk_biz_id=attrs["bk_biz_id"]
            ).exists():
                raise ValidationError(_("标签{}已存在").format(label_name))
            return attrs

    def edit_label(self, label_name, label_id=None, strategy_id=0, bk_biz_id=0):
        if strategy_id:
            StrategyModel.ensure_editable([strategy_id])
        # create/update label
        # 将父节点全部删除，再新建当前全路径节点。
        # 输入：label_name-> /a/b/c/
        # 如果有 /a/b/c/.*/，则表示创建的是上层目录，啥都不做即可。
        # 删除/a/, /a/b/
        # 新增/a/b/c/
        parent_label = self.get_parent_labels(label_name)
        StrategyLabel.objects.filter(label_name__in=parent_label, bk_biz_id=bk_biz_id, strategy_id=strategy_id).delete()
        if StrategyLabel.objects.filter(
            label_name__startswith=label_name, bk_biz_id=bk_biz_id, strategy_id=strategy_id
        ).exists():
            # 如果有 /a/b/c/.*/，则表示创建的是上层目录，啥都不做即可。
            logger.info(f"label_name: {label_name} exists, nothing to do")
            if label_id:
                # 如果是编辑，那么原标签可以删掉了
                target_label = StrategyLabel.objects.get(
                    label_name=label_id, bk_biz_id=bk_biz_id, strategy_id=strategy_id
                )
                logger.info(f"{target_label.label_name} -> {label_name}, already exists another label, will delete ")
                target_label.delete()
            return None
        if label_id is None:
            label_obj = StrategyLabel.objects.create(
                label_name=label_name, bk_biz_id=bk_biz_id, strategy_id=strategy_id
            )
            label_id = label_obj.label_name
        else:
            StrategyLabel.objects.filter(label_name=label_id, bk_biz_id=bk_biz_id, strategy_id=strategy_id).update(
                label_name=label_name
            )
        return label_id

    @classmethod
    def get_global_label(cls, label_name):
        return StrategyLabel.objects.filter(label_name=label_name, bk_biz_id=0, strategy_id=0).first()

    def perform_request(self, validated_request_data):
        label_id = validated_request_data.get("id")
        if label_id:
            label_id = self.gen_label_name(label_id)
        label_name = validated_request_data["label_name"]
        strategy_id = validated_request_data["strategy_id"]
        bk_biz_id = validated_request_data["bk_biz_id"]
        return self.edit_label(label_name, label_id, strategy_id=strategy_id, bk_biz_id=bk_biz_id)

    @classmethod
    def gen_label_name(cls, label):
        return f"/{label.strip('/')}/"

    def get_parent_labels(self, label_name):
        labels = []
        for label in filter(lambda x: x, label_name.split("/")):
            if labels:
                labels.append(self.gen_label_name("/".join([labels[-1].strip("/"), label])))
            else:
                labels.append(self.gen_label_name(label))
        if labels:
            if labels.pop(-1) != label_name:
                raise
        return labels


class DeleteStrategyLabelResource(Resource):
    """
    删除策略标签
    """

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(required=False, default=0, label="业务ID")
        strategy_id = serializers.IntegerField(required=False, default=0, label="策略ID")
        label_name = serializers.CharField(required=False, label="标签名", default="")

        def validate_label_name(self, value):
            label_name = StrategyLabelResource.gen_label_name(value) if value else ""
            return label_name

        def validate(self, attrs):
            if attrs["bk_biz_id"] == attrs["strategy_id"] == 0:
                if not attrs["label_name"]:
                    raise ValidationError(_("参数缺少label_name"))
            return attrs

    def perform_request(self, validated_request_data):
        label_name = validated_request_data["label_name"]
        strategy_id = validated_request_data["strategy_id"]
        bk_biz_id = validated_request_data["bk_biz_id"]
        if strategy_id == bk_biz_id == 0:
            StrategyLabel.objects.filter(label_name__startswith=label_name, bk_biz_id=0, strategy_id=0).delete()
            # 如果标签上级只剩下被删除标签，则创建上层级标签
            # a/b 删除后， 变成 a
            parents = resource.strategies.strategy_label.get_parent_labels(label_name)
            if parents:
                if not StrategyLabel.objects.filter(
                    label_name__startswith=parents[-1], bk_biz_id=0, strategy_id=0
                ).exists():
                    StrategyLabel.objects.create(label_name=parents[-1], bk_biz_id=0, strategy_id=0)
        elif strategy_id != 0:
            # 基于策略ID删除全部标签
            StrategyModel.ensure_editable([strategy_id])
            StrategyLabel.objects.filter(strategy_id=strategy_id).delete()


class StrategyLabelList(Resource):
    """
    获取策略标签列表
    """

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(required=False, default=0, label="业务ID")
        strategy_id = serializers.IntegerField(required=False, default=0, label="策略ID")

    def perform_request(self, validated_request_data):
        strategy_id = validated_request_data["strategy_id"]
        bk_biz_id = validated_request_data["bk_biz_id"]
        # strategy_id != 0 表示获取单策略的标签
        # strategy_id == 0 & bk_biz_id != 0 表示获取业务下策略标签+全局标签
        # bk_biz_id == 0 表示获取全局标签
        global_labels = StrategyLabel.objects.filter(bk_biz_id=0)
        if strategy_id != 0:
            labels = StrategyLabel.objects.filter(strategy_id=strategy_id)
        else:
            if bk_biz_id != 0:
                labels = StrategyLabel.objects.filter(bk_biz_id__in=[0, bk_biz_id])
            else:
                labels = global_labels
        return self.group_labels(labels, global_labels)

    def group_labels(self, labels, global_labels):
        labels_dict = {"global": {}, "custom": {}, "global_parent_nodes": [], "custom_parent_nodes": []}
        global_label_set = global_labels.values_list("label_name", flat=True)
        for label in labels.values("label_name", "id"):
            if label["label_name"] in global_label_set:
                labels_dict["global"][label["label_name"]] = label["label_name"].strip("/")
            else:
                labels_dict["custom"][label["label_name"]] = label["label_name"].strip("/")
        global_dict = labels_dict["global"]
        custom_dict = labels_dict["custom"]
        labels_dict["global"] = [{"label_name": v, "id": k} for k, v in global_dict.items()]
        global_parent_nodes = []
        custom_parent_nodes = []
        for label_id in global_dict.keys():
            global_parent_nodes.extend(resource.strategies.strategy_label.get_parent_labels(label_id))
        for label_id in custom_dict.keys():
            custom_parent_nodes.extend(resource.strategies.strategy_label.get_parent_labels(label_id))
        labels_dict["custom"] = [{"label_name": v, "id": k} for k, v in custom_dict.items()]
        for label_id in set(global_parent_nodes).difference(set(global_dict.keys())):
            labels_dict.setdefault("global_parent_nodes", []).append(
                {"label_name": label_id.strip("/"), "label_id": label_id}
            )
        for label_id in set(custom_parent_nodes).difference(set(custom_dict.keys())):
            labels_dict.setdefault("custom_parent_nodes", []).append(
                {"label_name": label_id.strip("/"), "label_id": label_id}
            )
        return labels_dict


class FetchItemStatus(Resource):
    """获取指定 Item 的策略配置及告警情况。

    :return: 两种响应格式：
        - metric_ids 为空时：{"strategy_count": int, "alert_count": int}
        - metric_ids 非空时：{"{metric_id}": {"status": 0|1|2, "alert_number": int, "strategy_number": int}}
          其中 status: 0-未配置策略, 1-已配置策略, 2-告警中
    """

    # 按标签关联返回的 strategy_numbers 使用固定 key
    LABEL_ASSOCIATE_KEY = "__all__"
    ALARM_EVENT_NUM_CACHE_TTL = 30
    ALARM_EVENT_NUM_CACHE_KEY_PREFIX = "strategy:alarm_event_num"

    BCS_TAG_NAMES = {
        "bcs_cluster_id",
        "namespace",
        "pod_name",
        "workload_kind",
        "workload_name",
        "container_name",
        "bk_monitor_name",
        "monitor_type",
    }

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(required=True, label="业务ID")
        metric_ids = serializers.ListField(required=False, default=[], label="指标ID")
        target = serializers.DictField(required=False, default={}, label="当前目标")
        labels = serializers.ListField(
            required=False,
            default=[],
            label="标签过滤",
            child=serializers.CharField(allow_blank=False),
        )

    @classmethod
    def _get_alarm_event_num_cache_key(cls, bk_biz_id: int, target: dict, labels: list[str]) -> str:
        bk_tenant_id = get_request_tenant_id(peaceful=True) or "system"
        fingerprint = count_md5(
            json.dumps(
                {"target": target or {}, "labels": sorted(set(labels or []))},
                sort_keys=True,
                ensure_ascii=False,
                default=str,
            )
        )
        return f"{cls.ALARM_EVENT_NUM_CACHE_KEY_PREFIX}:{bk_tenant_id}:{bk_biz_id}:{fingerprint}"

    @classmethod
    def get_alarm_event_num(cls, validated_request_data: dict) -> dict:
        """获得告警事件数量 ."""
        bk_biz_id = validated_request_data["bk_biz_id"]
        target = validated_request_data["target"]
        labels = validated_request_data.get("labels", [])

        cache_key = None
        if cls.ALARM_EVENT_NUM_CACHE_TTL > 0:
            cache_key = cls._get_alarm_event_num_cache_key(bk_biz_id, target, labels)
            try:
                cached = cache.get(cache_key)
            except Exception as err:
                logger.warning("get alarm event num cache failed, bk_biz_id=%s, error=%s", bk_biz_id, err)
                cached = None
            if cached is not None:
                return dict(cached)

        ip = target.get("bk_target_ip")
        bk_cloud_id = target.get("bk_target_cloud_id", 0)
        bk_service_instance_id = target.get("bk_service_instance_id")
        search_object = (
            AlertDocument.search(all_indices=True)
            .filter("term", status=EventStatus.ABNORMAL)
            .exclude("term", is_shielded=True)
            .filter("term", **{"event.bk_biz_id": bk_biz_id})
        )
        if ip:
            search_object = search_object.filter("term", **{"event.ip": ip}).filter(
                "term", **{"event.bk_cloud_id": bk_cloud_id}
            )
        elif bk_service_instance_id:
            search_object = search_object.filter("term", **{"event.bk_service_instance_id": bk_service_instance_id})
        # 添加event.tags查询
        search_object = cls.add_event_tags_query(search_object, target)
        # 添加策略标签过滤
        search_object = cls.add_labels_query(search_object, labels)
        # 获得告警策略关联的告警事件的数量
        search_object = search_object[:0]
        search_object.aggs.bucket("strategy_id", "terms", field="strategy_id", size=10000)
        search_result = search_object.execute()
        strategy_alert_num = {}
        if search_result.aggs:
            for bucket in search_result.aggs.strategy_id.buckets:
                strategy_id = int(bucket.key)
                strategy_alert_num[strategy_id] = bucket.doc_count

        if cache_key is not None:
            try:
                cache.set(cache_key, strategy_alert_num, cls.ALARM_EVENT_NUM_CACHE_TTL)
            except Exception as err:
                logger.warning("set alarm event num cache failed, bk_biz_id=%s, error=%s", bk_biz_id, err)

        return dict(strategy_alert_num)

    @classmethod
    def add_event_tags_query(cls, search_object, target):
        """添加event.tags查询 ."""
        bcs_cluster_id = target.get("bcs_cluster_id")
        if not bcs_cluster_id:
            return search_object
        query_dsl = cls.transform_target_to_dsl(target)
        if query_dsl:
            search_object = search_object.query(query_dsl)

        return search_object

    @classmethod
    def transform_target_to_dsl(cls, target: dict) -> Optional[Q]:  # noqa
        """将target转换为es dsl ."""
        if not target:
            return None
        # 构造query_string
        nested_list = []
        for key, value in target.items():
            if key not in cls.BCS_TAG_NAMES:
                continue
            if isinstance(value, list):
                continue
            nested_list.append(
                Q(
                    "nested",
                    path="event.tags",
                    query=Q(
                        "bool",
                        must=[
                            Q("term", **{"event.tags.key": {"value": key}}),
                            Q("match_phrase", **{"event.tags.value": {"query": value}}),
                        ],
                    ),
                )
            )
        if not nested_list:
            return None

        query = Q("bool", must=nested_list)

        return query

    @classmethod
    def add_labels_query(cls, search_object, labels: list[str]):
        """基于策略标签过滤告警"""
        if not labels:
            return search_object

        # 直接使用策略标签进行过滤，如 ["APM-APP(trpc_demo)", "APM-SERVICE(example.greeter)"]
        search_object = search_object.filter("terms", labels=labels)
        return search_object

    @staticmethod
    def _filter_strategy_ids_by_labels(
        bk_biz_id: int, labels: list[str], strategy_ids: set[int] | None = None
    ) -> set[int]:
        """按标签过滤策略 ID（AND 语义）。

        要求策略同时关联所有传入的 labels，取交集。

        :param bk_biz_id: 业务 ID
        :param labels: 原始标签列表
        :param strategy_ids: 策略 ID 集合，为 None 时不限制范围
        """
        if not labels:
            return set()

        formatted_labels: list[str] = [StrategyLabelResource.gen_label_name(label) for label in labels]
        queryset = StrategyLabel.objects.filter(bk_biz_id=bk_biz_id, label_name__in=formatted_labels)
        if strategy_ids is not None:
            queryset = queryset.filter(strategy_id__in=strategy_ids)

        # 必须给定初始值（包含所有 label），避免仅存在部分的场景误判为存在全部标签的策略。
        strategy_ids_by_label: dict[str, set[int]] = {label: set() for label in formatted_labels}
        for strategy_id, label_name in queryset.values_list("strategy_id", "label_name"):
            strategy_ids_by_label[label_name].add(strategy_id)

        # 取交集，确保策略同时关联所有标签
        return set.intersection(*strategy_ids_by_label.values())

    @classmethod
    def get_strategy_numbers(cls, bk_biz_id: int, metric_ids: list[str], labels: list[str]) -> dict[str, list[int]]:
        """获取关联的告警策略"""
        if not metric_ids:
            return cls._get_strategy_numbers_by_labels(bk_biz_id, labels)
        return cls._get_strategy_numbers_by_metric_ids(bk_biz_id, metric_ids, labels)

    @classmethod
    def _get_strategy_numbers_by_labels(cls, bk_biz_id: int, labels: list[str]) -> dict[str, list[int]]:
        """基于标签获取关联策略 ID。

        直接通过 bk_biz_id 和 label_name 查询 StrategyLabel
        """
        if not labels:
            return {}

        strategy_ids: set[int] = cls._filter_strategy_ids_by_labels(bk_biz_id, labels)
        return {cls.LABEL_ASSOCIATE_KEY: list(strategy_ids)}

    @classmethod
    def _get_strategy_numbers_by_metric_ids(
        cls, bk_biz_id: int, metric_ids: list[str], labels: list[str]
    ) -> dict[str, list[int]]:
        """基于指标获取关联策略 ID。

        可通过标签进一步过滤
        """
        # 获得业务下的 Item
        all_strategy_ids: list[int] = list(
            StrategyModel.objects.filter(bk_biz_id=bk_biz_id).values_list("id", flat=True).distinct()
        )

        # 获得指标关联的告警策略
        strategy_ids: set[int] = set()
        strategy_numbers: dict[str, list[int]] = defaultdict(list)
        for metric_id, strategy_id in QueryConfigModel.objects.filter(
            strategy_id__in=all_strategy_ids, metric_id__in=metric_ids
        ).values_list("metric_id", "strategy_id"):
            strategy_ids.add(strategy_id)
            strategy_numbers[metric_id].append(strategy_id)

        if not labels or not strategy_ids:
            # 如果没有标签过滤条件，或者没有找到任何策略，直接返回结果。
            return strategy_numbers

        # 找到配置所有 labels 的策略 ID
        strategy_ids = cls._filter_strategy_ids_by_labels(bk_biz_id, labels, strategy_ids=strategy_ids)
        if not strategy_ids:
            # 没有任何策略包含这些标签，直接返回空结果。
            return {}

        # 基于标签过滤策略
        return {
            metric_id: list(set(partial_strategy_ids) & strategy_ids)
            for metric_id, partial_strategy_ids in strategy_numbers.items()
        }

    def perform_request(self, validated_request_data: dict) -> dict:
        bk_biz_id: int = validated_request_data["bk_biz_id"]
        metric_ids: list[str] = validated_request_data["metric_ids"]
        labels: list[str] = validated_request_data["labels"]

        # 获得当前目标下未恢复告警事件，若无当前目标则获取所有未恢复告警事件
        strategy_alert_num: dict[int, int] = self.get_alarm_event_num(validated_request_data)
        # 获得关联的告警策略
        strategy_numbers: dict[str, list[int]] = self.get_strategy_numbers(bk_biz_id, metric_ids, labels)

        if not metric_ids:
            return self._build_labels_response(strategy_numbers, strategy_alert_num)
        return self._build_metrics_response(strategy_numbers, strategy_alert_num, metric_ids)

    @classmethod
    def _build_labels_response(cls, strategy_numbers: dict[str, list[int]], strategy_alert_num: dict[int, int]) -> dict:
        """构建按标签关联告警策略的响应"""
        strategy_id_list: list[int] = strategy_numbers.get(cls.LABEL_ASSOCIATE_KEY, [])
        alert_count: int = sum(strategy_alert_num.get(sid, 0) for sid in strategy_id_list)
        return {"strategy_count": len(strategy_id_list), "alert_count": alert_count}

    @staticmethod
    def _build_metrics_response(
        strategy_numbers: dict[str, list[int]], strategy_alert_num: dict[int, int], metric_ids: list[str]
    ) -> dict:
        """构建按指标关联告警策略的响应"""
        alert_status: dict[str, dict] = {}
        for metric_id, strategy_id_list in strategy_numbers.items():
            alert_number: int = sum(strategy_alert_num.get(sid, 0) for sid in strategy_id_list)
            alert_status[metric_id] = {
                # status: 1（配置了策略）；2（告警中）
                "status": 2 if alert_number > 0 else 1,
                # 告警数
                "alert_number": alert_number,
                # 已设置的告警数
                "strategy_number": len(strategy_id_list),
            }

        for metric_id in metric_ids:
            if metric_id not in alert_status:
                alert_status[metric_id] = {"status": 0, "alert_number": 0, "strategy_number": 0}

        return alert_status


class GetScenarioListResource(Resource):
    """
    获取平台全部的监控对象
    """

    def perform_request(self, validated_request_data):
        return resource.commons.get_label()


class GetUnitListResource(Resource):
    """
    获取指标单位列表
    """

    def perform_request(self, validated_request_data):
        unit_list = []
        for cat in UNITS:
            unit_list.append(
                {
                    "name": cat,
                    "formats": [
                        {"name": item.name, "id": item.gid, "suffix": item.suffix}
                        for item in six.itervalues(UNITS[cat])
                    ],
                }
            )
        return unit_list


class GetUnitInfoResource(Resource):
    """
    获取指标单位详细信息
    """

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(required=False, default=0, label="业务ID")
        unit_id = serializers.CharField(required=False, label="二级标签", default="", allow_blank=True)

    def perform_request(self, validated_request_data):
        unit_instance = load_unit(validated_request_data["unit_id"])
        return {
            "name": unit_instance.name,
            "id": unit_instance.gid,
            "suffix": unit_instance.suffix,
            "unit_series": unit_instance.fn.unit_series(),
        }


class MultivariateAnomalyScenesResource(Resource):
    """
    获取智能AI观察场景列表
    """

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(required=False, default=0, label="业务ID")

    def perform_request(self, validated_request_data):
        scenes = []

        for scene_id, scene_metric_list in SCENE_METRIC_MAP.items():
            metric_list = parse_scene_metrics(plan_args={"$metric_list": ",".join(scene_metric_list)})
            scenes.append(
                {
                    "scene_id": scene_id,
                    "scene_name": SCENE_NAME_MAPPING[scene_id],
                    "query_config": {
                        "data_source_label": metric_list[0]["metric"]["data_source_label"],
                        "data_type_label": metric_list[0]["metric"]["data_type_label"],
                        "result_table_id": metric_list[0]["metric"]["result_table_id"],
                        "metric_field": metric_list[0]["metric"]["metric_field"],
                        "extend_fields": {"values": []},
                        "agg_dimension": metric_list[0]["metric"]["default_dimensions"],
                        "agg_method": "AVG",
                        "agg_interval": 60,
                        "agg_condition": metric_list[0]["metric"]["default_condition"],
                        "alias": "a",
                    },
                    "metrics": metric_list,
                }
            )

        return scenes


class DashboardPanelToQueryConfig(Resource):
    """
    将仪表盘图表转换为查询配置
    """

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        dashboard_uid = serializers.CharField(label="仪表盘UID")
        panel_id = serializers.IntegerField(label="图表ID")
        ref_id = serializers.CharField(label="图表RefID")
        variables = serializers.DictField(label="变量", child=serializers.ListField(label="变量值"), allow_empty=True)

    def perform_request(self, params: dict[str, Any]):
        panel_query = get_grafana_panel_query(
            params["bk_biz_id"], params["dashboard_uid"], params["panel_id"], params["ref_id"]
        )
        if not panel_query:
            raise ValidationError(_("无法获取到Grafana图表查询配置"))

        try:
            converted_config = grafana_panel_to_config(panel_query, params["variables"])
        except (ValidationError, ValueError):
            raise ValidationError(_("Grafana图表查询配置转换失败"))

        return converted_config
