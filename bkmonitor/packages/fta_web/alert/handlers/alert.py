"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import logging
import operator
import re
import time
from collections import defaultdict
from datetime import datetime, timezone
from functools import reduce
from itertools import chain

from django.db.models import Q as DQ
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy as _lazy
from elasticsearch_dsl import Q
from elasticsearch_dsl.response.aggs import BucketData
from luqum.tree import AndOperation, FieldGroup, OrOperation, Phrase, SearchField, Word
from rest_framework.exceptions import ValidationError

from bkmonitor.documents import ActionInstanceDocument, AlertDocument, AlertLog
from bkmonitor.models import ActionInstance, ConvergeRelation, MetricListCache, Shield
from bkmonitor.models.fta.action import ActionConfig
from bk_monitor_base.strategy import get_metric_id
from bkmonitor.utils.ip import exploded_ip
from bkmonitor.utils.request import get_request_tenant_id
from bkmonitor.utils.time_tools import hms_string
from constants.action import ActionPluginType, ConvergeStatus, NoticeWay
from constants.alert import (
    EVENT_SEVERITY,
    EVENT_STATUS,
    EVENT_STATUS_DICT,
    EVENT_TARGET_TYPE,
    IGNORED_TAGS,
    AlertFieldDisplay,
    EventStatus,
)
from constants.data_source import (
    DATA_SOURCE_LABEL_CHOICE,
    DataTypeLabel,
    OthersResultTableLabel,
)
from core.drf_resource import resource
from fta_web.alert.handlers.action import ActionQueryHandler
from fta_web.alert.handlers.base import (
    AlertDimensionFormatter,
    BaseBizQueryHandler,
    BaseQueryTransformer,
    QueryField,
)
from fta_web.alert.handlers.fulltext import FulltextFieldKind, FulltextSearchField
from fta_web.alert.handlers.translator import (
    BizTranslator,
    CategoryTranslator,
    MetricTranslator,
    PluginTranslator,
    StrategyTranslator,
    TopoNodeTranslator,
)
from fta_web.alert.utils import is_include_promql

logger = logging.getLogger(__name__)


def readable_name_alias_to_id(node: SearchField):
    """将 readable name 挂载到 metric id 查询"""
    bk_tenant_id = get_request_tenant_id()

    # 尝试查找是否存在对应的 readable_name
    metric = MetricListCache.objects.filter(bk_tenant_id=bk_tenant_id, readable_name=str(node.expr).strip('"')).first()
    if not metric:
        return

    # 存在时将 readable_name 查询转换为 metric_id 查询
    metric_id = get_metric_id(
        data_source_label=metric.data_source_label,
        data_type_label=metric.data_type_label,
        result_table_id=metric.result_table_id,
        metric_field=metric.metric_field,
        index_set_id=metric.related_id,
        custom_event_name=metric.extend_fields.get("custom_event_name"),
    )
    node.expr = Phrase(f'"{metric_id}"')
    return


def get_alert_ids_by_action_id(action_ids: list) -> tuple[list, dict]:
    try:
        actions = ActionInstanceDocument.mget(action_ids)
        # 构造action_alert_map是为了后续处理query_string时，可以对其中的action_id进行精准替换为对应的
        action_alert_map = {}  # 以action_id为key的映射
        if actions:
            for action in actions:
                action_alert_map[action.id] = action.alert_id

        if len(actions) < len(action_ids):
            action_ids = set(action_ids) - set(action_alert_map.keys())
            action_ids = [int(str(action_id)[10:]) for action_id in action_ids]
            actions = ActionInstance.objects.filter(id__in=action_ids)
            for action in actions:
                # 构造action_id: 10位时间戳+action.id
                action_id = f"{int(action.create_time.timestamp())}{action.id}"
                action_alert_map[action_id] = action.alerts
    except Exception as e:
        logger.exception(f"Failed to get alert ids by action ids, error: {e}")
        action_alert_map = {}

    # 展平所有告警ID
    alert_ids = set(chain.from_iterable(action_alert_map.values()))
    return list(alert_ids), action_alert_map


def get_alert_ids_by_action_name(action_names, include=False, exclude=False, **kwargs) -> list:
    """通过处理套餐名称获取告警ID"""
    if not isinstance(action_names, list):
        action_names = [action_names]

    # 边界检查：排除无效参数组合
    if include and exclude:
        raise ValueError("Parameters 'include' and 'exclude' cannot be True simultaneously")

    if "page_size" in kwargs:
        # 增加额外的查询数量
        kwargs["page_size"] = kwargs["page_size"] + 50

    alert_ids = _query_alert_ids_from_es(action_names, include=include, exclude=exclude, **kwargs)
    if alert_ids:
        return alert_ids

    # ES无结果时，回退到Django ORM查询
    return _query_alert_ids_from_db(action_names, include=include, exclude=exclude, **kwargs)


def _query_alert_ids_from_es(action_names, include=False, exclude=False, **kwargs):
    """内部方法：通过ES查询获取告警ID"""
    method = "exclude" if exclude else "include" if include else "eq"

    kwargs["conditions"] = [{"key": "action_name.raw", "value": action_names, "method": method, "condition": "and"}]

    action_handler = ActionQueryHandler(**kwargs)
    search_obj = action_handler.get_search_object()
    search_obj = action_handler.add_conditions(search_obj)
    search_obj = action_handler.add_pagination(search_obj)
    search_obj = search_obj.source(["alert_id"])  # 仅请求必要字段

    result = search_obj.execute()
    alert_ids = [item for hit in result.hits for item in hit.alert_id]
    return list(set(alert_ids))


def _query_alert_ids_from_db(
    action_names, bk_biz_ids, start_time, end_time, page, page_size, include=False, exclude=False
):
    """内部方法：通过DB查询获取告警ID"""
    # 构建查询条件
    if include:
        # 模糊查询多个名称
        name_conditions = DQ()
        for action_name in action_names:
            name_conditions |= DQ(name__icontains=action_name)
        filter_params = {"bk_biz_id__in": bk_biz_ids}
        filter_params_query = DQ(**filter_params) & name_conditions
    else:
        filter_params_query = DQ(name__in=action_names, bk_biz_id__in=bk_biz_ids)

    if include is False and exclude:
        filter_params_query = ~filter_params_query

    action_config_ids = ActionConfig.objects.filter(filter_params_query).values_list("id", flat=True)

    start_time = datetime.fromtimestamp(start_time, tz=timezone.utc)
    end_time = datetime.fromtimestamp(end_time, tz=timezone.utc)

    alert_id_ids = (
        ActionInstance.objects.filter(
            action_config_id__in=list(action_config_ids), create_time__gte=start_time, create_time__lte=end_time
        )
        .values_list("alerts", flat=True)
        .order_by("id")[(page - 1) * page_size : page * page_size]
    )
    alert_ids = set(chain.from_iterable(alert_id_ids))
    return list(alert_ids)


class AlertQueryTransformer(BaseQueryTransformer):
    NESTED_KV_FIELDS = {"tags": "event.tags", "assign_tags": "assign_tags"}

    # 需要同时搜索 assign_tags 的字段映射：es_field → assign_tags 中对应的 key
    ASSIGN_TAGS_FALLBACK_FIELDS = {
        "event.ip": "ip",
        "event.bk_cloud_id": "bk_cloud_id",
    }

    VALUE_TRANSLATE_FIELDS = {
        "severity": EVENT_SEVERITY,
        "status": EVENT_STATUS,
        "event.target_type": EVENT_TARGET_TYPE,
        "event.data_type": DATA_SOURCE_LABEL_CHOICE,
    }
    doc_cls = AlertDocument
    query_fields = [
        QueryField("id", AlertFieldDisplay.ID),
        QueryField("alert_name", _lazy("告警名称"), agg_field="alert_name.raw", is_char=True),
        QueryField("status", _lazy("状态")),
        QueryField("description", _lazy("告警内容"), es_field="event.description", is_char=True),
        QueryField("severity", _lazy("级别")),
        QueryField(
            "metric", _lazy("指标ID"), es_field="event.metric", is_char=True, alias_func=readable_name_alias_to_id
        ),
        QueryField("labels", _lazy("策略标签"), is_char=True),
        QueryField("bk_biz_id", _lazy("业务ID"), es_field="event.bk_biz_id"),
        QueryField("ip", _lazy("目标IP"), es_field="event.ip", is_char=True),
        QueryField("ipv6", _lazy("目标IPv6"), es_field="event.ipv6", is_char=True),
        QueryField("bk_host_id", _lazy("主机ID"), es_field="event.bk_host_id"),
        QueryField("bk_cloud_id", _lazy("目标云区域ID"), es_field="event.bk_cloud_id"),
        QueryField("bk_service_instance_id", _lazy("目标服务实例ID"), es_field="event.bk_service_instance_id"),
        QueryField("bk_topo_node", _lazy("目标节点"), es_field="event.bk_topo_node"),
        QueryField("assignee", _lazy("通知人")),
        QueryField("assignee", _lazy("告警接收人")),
        QueryField("appointee", _lazy("负责人")),
        QueryField("supervisor", _lazy("知会人")),
        QueryField("follower", _lazy("关注人")),
        QueryField("is_ack", _lazy("是否已确认")),
        QueryField("is_shielded", _lazy("是否已屏蔽")),
        QueryField("shield_left_time", _lazy("屏蔽剩余时间")),
        QueryField("shield_id", _lazy("屏蔽配置ID")),
        QueryField("is_handled", _lazy("是否已处理")),
        QueryField("is_blocked", _lazy("是否熔断")),
        QueryField("strategy_id", _lazy("策略ID")),
        QueryField("issue_id", _lazy("Issue ID")),
        QueryField("create_time", _lazy("创建时间")),
        QueryField("update_time", _lazy("更新时间")),
        QueryField("begin_time", _lazy("开始时间")),
        QueryField("end_time", _lazy("结束时间")),
        QueryField("latest_time", _lazy("最新事件时间")),
        QueryField("first_anomaly_time", _lazy("首次异常时间")),
        QueryField("target_type", _lazy("告警目标类型"), es_field="event.target_type", is_char=True),
        QueryField("target", _lazy("告警目标"), es_field="event.target", is_char=True),
        QueryField("category", _lazy("分类"), es_field="event.category"),
        QueryField("tags", _lazy("维度"), es_field="event.tags", is_char=True),
        QueryField("category_display", _lazy("分类名称"), searchable=False),
        QueryField("duration", _lazy("持续时间")),
        QueryField("ack_duration", _lazy("确认时间")),
        QueryField("data_type", _lazy("数据类型"), es_field="event.data_type"),
        QueryField("action_id", _lazy("处理记录ID"), es_field="id"),
        QueryField("action_name", _lazy("处理套餐名称"), es_field="id"),
        QueryField("converge_id", _lazy("收敛记录ID"), es_field="id"),
        QueryField("event_id", _lazy("事件ID"), es_field="event.event_id", is_char=True),
        QueryField("plugin_id", _lazy("告警来源"), es_field="event.plugin_id", is_char=True),
        QueryField("plugin_display_name", _lazy("告警源名称"), searchable=False),
        QueryField("strategy_name", _lazy("策略名称"), es_field="alert_name", agg_field="alert_name.raw", is_char=True),
        QueryField("module_id", _lazy("模块ID"), es_field="event.bk_topo_node"),
        QueryField("set_id", _lazy("集群ID"), es_field="event.bk_topo_node"),
    ]

    def visit_search_field(self, node: SearchField, context: dict):
        if context.get("ignore_search_field"):
            yield from self.generic_visit(node, context)
        else:
            context["ignore_generic_visit"] = True
            node, context = list(super().visit_search_field(node, context))[0]

            process_fun_list = [
                self._process_stage_field,
                self._process_metric_field,
            ]

            for fun in process_fun_list:
                new_node, new_context = fun(node, context)
                if new_node is not None:
                    node, context = new_node, new_context
                    break

            node = self._expand_assign_tags_fallback(node, context)

            yield from self.generic_visit(node, context)

    def _expand_assign_tags_fallback(self, node, context):
        """
        对 ASSIGN_TAGS_FALLBACK_FIELDS 中的字段自动扩展 OR 查询。
        将 event.ip:"127.0.0.1" 扩展为：
          (event.ip:"127.0.0.1") OR nested(assign_tags, key="ip" AND value.raw="127.0.0.1")
        这样传统主机告警（event.ip 有值）和 K8s 告警（assign_tags 中有 ip）都能被搜到。

        注意：必须通过 context 中的 assign_tags_expanded 标记防止重入。
        因为 generic_visit → clone_children → visit_iter 会递归遍历替换后节点的子节点，
        其中包含原始的 SearchField("event.ip", ...) ，会再次触发 visit_search_field，
        如果不加防护就会无限递归。
        """
        if context.get("assign_tags_expanded"):
            return node

        if not isinstance(node, SearchField):
            return node

        assign_tag_key = self.ASSIGN_TAGS_FALLBACK_FIELDS.get(node.name)
        if not assign_tag_key:
            return node

        context["assign_tags_expanded"] = True
        self.has_nested_field = True
        # 构造 nested assign_tags 查询节点
        nested_node = SearchField(
            "assign_tags",
            FieldGroup(
                AndOperation(
                    SearchField("key", Word(assign_tag_key)),
                    SearchField("value.raw", node.expr),
                )
            ),
        )
        # 用 OR 组合原始条件和 nested 条件
        return FieldGroup(OrOperation(node, nested_node))

    def visit_word(self, node: Word, context: dict):
        if context.get("ignore_word"):
            yield from self.generic_visit(node, context)
        else:
            process_fun_list = [
                self._process_not_search_field_name,
                self._process_value_translate_fields,
                self._process_action_id,
                self._process_converge_id,
                self._process_event_ipv6,
                self._process_action_name,
                self._process_module_id,
                self._process_set_id,
            ]

            for fun in process_fun_list:
                new_node, new_context = fun(node, context)
                if new_node is not None:
                    node, context = new_node, new_context
                    break

            yield from self.generic_visit(node, context)

    def _process_not_search_field_name(self, node: Word, context: dict) -> tuple:
        search_field_name = context.get("search_field_name")
        if search_field_name:
            return None, None

        for key, choices in self.VALUE_TRANSLATE_FIELDS.items():
            origin_value = None
            for value, display in choices:
                # 尝试将匹配翻译值，并转换回原值。例如: severity: 致命 => severity: 1
                if display == node.value:
                    origin_value = str(value)

            if origin_value is not None:
                # 例如:  致命 =>  致命 OR (severity: 1)
                node = FieldGroup(OrOperation(node, SearchField(key, Word(origin_value))))
                context.update({"ignore_search_field": True, "ignore_word": True})

                break
        else:
            node.value = f'"{node.value}"'
        return node, context

    def _process_value_translate_fields(self, node: Word, context: dict) -> tuple:
        """处理值翻译字段"""
        search_field_name = context.get("search_field_name")
        if search_field_name not in self.VALUE_TRANSLATE_FIELDS:
            return None, None

        for value, display in self.VALUE_TRANSLATE_FIELDS[search_field_name]:
            # 尝试将匹配翻译值，并转换回原值
            if display == node.value:
                node.value = str(value)

        return node, context

    def _process_action_id(self, node: Word, context: dict) -> tuple:
        """
        处理动作ID

        同步维护：fta_web/alert/resources.py::SearchAlertResource.detect_action_id_query 的 regex 需与本白名单一致，
        否则会出现 Path A 扩了时间窗但 Path B 未改写 query 的语义冲突（ES 把字面字段当未知字段，0 命中）。

        FIXME: `_("处理记录ID")` 在 locale=en 下返回 "Handling Record ID"（含空格），但 luqum parser 不接受含空格的
        field name，"Handling Record ID : X" 会被切碎为 UnknownOperation(Word('Handling'), Word('Record'),
        SearchField('ID', Word('X')))，本分支拿到的 search_field_origin_name 是 'ID'，不会命中白名单。这意味着
        en locale 下用户输入英文 i18n 显示名的查询永远失效。这是 v1.0 之前就存在的遗留缺陷，需独立 PR 修复
        （方案：进 luqum 前规范化字段名 / 改用 ASCII-safe 英文翻译 / 要求前端只发 action_id）。
        """
        search_field_name = context.get("search_field_name")
        if search_field_name == "id" and context.get("search_field_origin_name") in [
            "action_id",
            _("处理记录ID"),
            # 显式列出 zh 字面，避免 _() 受 locale 切换影响时 zh 用户失效
            "处理记录ID",
        ]:
            action_alert_map = context.get("action_alert_map", {})
            if action_alert_map:
                alert_ids = action_alert_map.get(node.value, [])
            else:
                alert_ids, action_alert_map = get_alert_ids_by_action_id([node.value])
            node = FieldGroup(OrOperation(*[Word(str(alert_id)) for alert_id in alert_ids or [0]]))
            context.update({"ignore_search_field": True, "ignore_word": True})

            return node, context
        return None, None

    def _process_converge_id(self, node: Word, context: dict) -> tuple:
        """处理收敛ID"""
        search_field_name = context.get("search_field_name")
        if search_field_name == "id" and context.get("search_field_origin_name") in [
            "converge_id",
            _("收敛记录ID"),
        ]:
            # 收敛动作ID不是告警的标准字段，需要从动作ID中提取出告警ID，再将其作为查询条件
            converge_id = node.value
            try:
                # TODO 这一部分的内容要进行调整， 统一通过ES查询
                action_instance = ActionInstanceDocument.get(converge_id)
                if action_instance.is_converge_primary:
                    queryset = ConvergeRelation.objects.filter(
                        converge_id=action_instance.converge_id, converge_status=ConvergeStatus.SKIPPED
                    )
                    alert_ids = list(chain(*[converge.alerts for converge in queryset]))
                else:
                    alert_ids = []
            except Exception:
                alert_ids = []
            node = FieldGroup(OrOperation(*[Word(str(alert_id)) for alert_id in alert_ids or [0]]))
            context.update({"ignore_search_field": True, "ignore_word": True})

            return node, context
        return None, None

    def _process_event_ipv6(self, node: Word, context: dict) -> tuple:
        """处理事件IPv6"""
        search_field_name = context.get("search_field_name")
        if search_field_name == "event.ipv6":
            ip = exploded_ip(node.value.strip('"'))
            node.value = f'"{ip}"'
            return node, context
        return None, None

    def _process_action_name(self, node: Word, context: dict) -> tuple:
        """处理动作名称"""
        search_field_name = context.get("search_field_name")

        if search_field_name == "id" and context.get("search_field_origin_name") in [
            "action_name",
            _("处理套餐名称"),
        ]:
            params = {
                "action_names": [node.value],
                "bk_biz_ids": context.get("bk_biz_ids", []),
                "start_time": context.get("start_time"),
                "end_time": context.get("end_time"),
                "page": context.get("page", 1),
                "page_size": context.get("page_size", 10),
            }

            alert_ids = get_alert_ids_by_action_name(**params)
            node = FieldGroup(OrOperation(*[Word(str(alert_id)) for alert_id in alert_ids or [0]]))
            context = {"ignore_search_field": True, "ignore_word": True}
            return node, context

        return None, None

    def _process_module_id(self, node: Word, context: dict) -> tuple:
        """处理模块ID"""
        search_field_name = context.get("search_field_name")
        search_field_origin_name = context.get("search_field_origin_name")
        bk_biz_ids = set(context.get("bk_biz_ids", []))

        is_need_process = search_field_name == "event.bk_topo_node" and search_field_origin_name in [
            "module_id",
            _("模块ID"),
        ]

        if not is_need_process:
            return None, None

        # 如果值不是数字，则将其作为模块名，并尝试查询对应的模块ID
        if not node.value.isdigit():
            if bk_biz_ids:
                values = resource.commons.get_topo_list(
                    bk_biz_ids=bk_biz_ids,
                    bk_obj_id="module",
                    condition={"bk_module_name": node.value},
                )
            else:
                values = []

            if len(values) == 1:
                node.value = f"module|{values[0]['bk_module_id']}"
            elif len(values) > 1:
                node = FieldGroup(OrOperation(*[Word(f"module|{value['bk_module_id']}") for value in values]))
            else:
                node.value = "module|''"

        else:
            node.value = f"module|{node.value}"

        context.update({"ignore_search_field": True, "ignore_word": True})
        return node, context

    def _process_set_id(self, node: Word, context: dict) -> tuple:
        """处理集群ID"""
        search_field_name = context.get("search_field_name")
        search_field_origin_name = context.get("search_field_origin_name")
        bk_biz_ids = context.get("bk_biz_ids", [])

        is_need_process = search_field_name == "event.bk_topo_node" and search_field_origin_name in [
            "set_id",
            _("集群ID"),
        ]

        if not is_need_process:
            return None, None

        if not node.value.isdigit():
            if bk_biz_ids:
                values = resource.commons.get_topo_list(
                    bk_biz_ids=bk_biz_ids,
                    bk_obj_id="set",
                    condition={"bk_set_name": node.value},
                )
            else:
                values = []

            if len(values) == 1:
                node.value = f"set|{values[0]['bk_set_id']}"
            elif len(values) > 1:
                node = FieldGroup(OrOperation(*[Word(f"set|{value['bk_set_id']}") for value in values]))
            else:
                node.value = "set|''"

        else:
            node.value = f"set|{node.value}"

        context.update({"ignore_search_field": True, "ignore_word": True})
        return node, context

    def _process_stage_field(self, node: SearchField, context: dict) -> tuple:
        """
        处理阶段字段：
            1、将处理阶段的中文描述转换为对应的英文字段名
            2、如果是已通知状态，添加已屏蔽过滤条件
        """

        # 阶段值映射表
        stage_mapping = {
            "已通知": "is_handled",
            "已确认": "is_ack",
            "已屏蔽": "is_shielded",
            "已流控": "is_blocked",
            "is_handled": "is_handled",
            "is_ack": "is_ack",
            "is_shielded": "is_shielded",
            "is_blocked": "is_blocked",
        }

        # 判断是否为处理阶段字段查询
        value = str(node.expr)
        is_stage_field = node.name in ["处理阶段", "stage"] and value in list(stage_mapping.keys())

        if not is_stage_field:
            return None, None

        mapped_field = stage_mapping[value]
        # 对于"已通知"状态，需要额外过滤已屏蔽的告警
        if mapped_field == "is_handled":
            from luqum.tree import AndOperation

            # 构建组合条件：(is_handled: true AND is_shielded: false)
            node = FieldGroup(
                AndOperation(SearchField("is_handled", Word("true")), SearchField("is_shielded", Word("false")))
            )
        else:
            # 构建单一条件：{field}: true
            node = SearchField(mapped_field, Word("true"))

        context.update({"ignore_search_field": True})
        return node, context

    def _process_metric_field(self, node: SearchField, context: dict) -> tuple:
        """
        处理指标字段：将指标ID查询转换为event.metric字段，并添加通配符支持模糊查询
        """
        if node.name not in ["指标ID", "metric", "event.metric"]:
            return None, None

        # 处理指标值：移除外层引号并添加通配符
        value = str(node.expr).strip("\"'*")
        if value.endswith("..."):
            value = value[:-3]
        node = SearchField("event.metric", Word(f"*{value}*"))

        context.update({"ignore_search_field": True})
        return node, context


class AlertQueryHandler(BaseBizQueryHandler):
    """
    告警查询
    """

    query_transformer = AlertQueryTransformer
    FULLTEXT_BIZ_ID_FIELD = "event.bk_biz_id"
    # 产品锁定对照故障：ID、名称、内容、标签、负责人、关注人、所属业务
    FULLTEXT_SEARCH_FIELDS = [
        FulltextSearchField("id", FulltextFieldKind.KEYWORD),
        FulltextSearchField("alert_name", FulltextFieldKind.TEXT),
        FulltextSearchField("event.description", FulltextFieldKind.TEXT),
        FulltextSearchField("labels", FulltextFieldKind.KEYWORD),
        FulltextSearchField("appointee", FulltextFieldKind.KEYWORD),
        FulltextSearchField("follower", FulltextFieldKind.KEYWORD),
        FulltextSearchField("event.bk_biz_id", FulltextFieldKind.KEYWORD),
    ]

    # 导出时需要排除的无用字段（这些字段会在处理过程中被移除）
    EXCLUDED_EXPORT_FIELDS = {"action_id", "action_name", "module_id", "set_id"}

    # “我的告警” 状态名称
    MINE_STATUS_NAME = "MINE"
    MY_APPOINTEE_STATUS_NAME = "MY_APPOINTEE"
    MY_ASSIGNEE_STATUS_NAME = "MY_ASSIGNEE"
    MY_FOLLOW_STATUS_NAME = "MY_FOLLOW"
    SHIELD_ABNORMAL_STATUS_NAME = "SHIELDED_ABNORMAL"
    NOT_SHIELD_ABNORMAL_STATUS_NAME = "NOT_SHIELDED_ABNORMAL"
    NOTICE_WAY_CANDIDATE_LIMIT = 10000
    # 每页 composite 桶数，加上兄弟聚合须低于集群 search.max_buckets
    # （ES 7.9 起默认 65,535，之前为 10,000）
    NOTICE_WAY_PAIRS_PAGE_SIZE = 9000

    def __init__(
        self,
        bk_biz_ids: list[int] = None,
        username: str = "",
        status: list[str] = None,
        is_time_partitioned: bool = False,
        is_finaly_partition: bool = False,
        need_bucket_count: bool = True,
        **kwargs,
    ):
        super().__init__(bk_biz_ids, username, need_bucket_count=need_bucket_count, **kwargs)
        self.must_exists_fields = kwargs.get("must_exists_fields", [])
        self.status = [status] if isinstance(status, str) else status
        if not self.ordering:
            # 默认排序
            self.ordering = ["status", "-create_time", "-seq_id"]
        self.is_time_partitioned = is_time_partitioned
        self.is_finaly_partition = is_finaly_partition
        self.need_bucket_count = need_bucket_count
        self._notice_ways_cache: dict[str, set] | None = None
        # 候选告警的最早 begin_time（秒级时间戳），作为通知历史检索下界
        self._notice_way_start_time: int | None = None
        self.allow_partial = kwargs.get("allow_partial", True)
        self.partial_reasons: list[dict] = []
        self.query_context = kwargs.get("context", {})
        self.query_context.update(
            {
                "bk_biz_ids": self.bk_biz_ids,
                "start_time": self.start_time,
                "end_time": self.end_time,
                "page": self.page,
                "page_size": self.page_size,
            }
        )
        # 合并/拆分独立映射层：按 issue_id 过滤告警时把主 Issue 展开为 [main, ...members]
        self._expand_merged_issue_conditions()

    def _mark_partial(self, code: str, scopes: list[str], **details):
        reason = {"code": code, "scopes": scopes, **details}
        if reason not in self.partial_reasons:
            self.partial_reasons.append(reason)

        if not self.allow_partial:
            raise ValidationError(_("查询结果不完整，请缩小时间范围或增加过滤条件"))

    def get_partial_metadata(self) -> dict:
        return {
            "is_partial": bool(self.partial_reasons),
            "partial_reasons": self.partial_reasons,
        }

    def _check_search_response_completeness(self, search_result):
        if getattr(search_result, "timed_out", False):
            self._mark_partial(
                code="alert_search_timeout",
                scopes=["alerts", "total", "overview", "aggs"],
            )

        failed_shards = getattr(getattr(search_result, "_shards", None), "failed", 0)
        if failed_shards:
            self._mark_partial(
                code="alert_search_shard_failure",
                scopes=["alerts", "total", "overview", "aggs"],
                failed_shards=failed_shards,
            )

    def _expand_merged_issue_conditions(self):
        """合并/拆分独立映射层：把 issue_id 过滤条件展开为 [main, ...active members]。

        合并不改写 alert.issue_id（被并入 Issue 的告警物理上仍指向自身），主 Issue
        要在告警列表 / 趋势 / 维度统计里聚合展示被并入 Issue 的告警，必须在「按
        issue_id 反查 alert」时把查询值扩展为主 + 全部 active member。语义与
        IssueQueryHandler.add_alert_trend 一致。

        在 __init__ 内对 self.conditions 原地改写，可一处覆盖所有经 AlertQueryHandler
        的查询路径（search / date_histogram / TopN）。

        biz 维度用已解析的 self.authorized_bizs 而非原始 self.bk_biz_ids：全业务查询传
        bk_biz_ids=[-1] 时 BaseBizQueryHandler 已把它解析为用户实际授权的业务集
        （authorized_bizs），用它查合并关系才命中；直接用 [-1] 查 IssueMergeRelation 无结果，
        会让全业务列表 / TopN / histogram 的 issue_id 过滤漏掉 active members。

        fail-open：关系层异常或无合并关系时保持原条件，体感等同「无合并」。
        """
        conditions = self.conditions or []
        issue_conditions = [c for c in conditions if c.get("origin_key") == "issue_id" and c.get("value")]
        biz_ids = self.authorized_bizs
        if not issue_conditions or not biz_ids:
            return
        try:
            from bkmonitor.issue_merge import IssueMergeResolver, MergeResolverContext

            ctx = MergeResolverContext(biz_ids)
            ctx.load()
            if ctx.degraded:
                return
            for condition in issue_conditions:
                values = condition["value"] if isinstance(condition["value"], list) else [condition["value"]]
                condition["value"] = IssueMergeResolver.expand_to_full_ids(values, ctx)
        except Exception:
            logger.warning("[issue-merge] expand issue_id conditions failed (fail-open)", exc_info=True)

    def get_search_object(
        self,
        start_time: int = None,
        end_time: int = None,
        is_time_partitioned: bool = False,
        is_finaly_partition: bool = False,
    ):
        """
        获取查询对象
        """
        start_time = start_time or self.start_time
        end_time = end_time or self.end_time
        is_time_partitioned = is_time_partitioned or self.is_time_partitioned
        is_finaly_partition = is_finaly_partition or self.is_finaly_partition

        search_object = AlertDocument.search(start_time=self.start_time, end_time=self.end_time)

        if start_time and end_time:
            if is_time_partitioned:
                if is_finaly_partition:
                    search_object = search_object.filter(
                        (Q("range", end_time={"gte": start_time}) | ~Q("exists", field="end_time"))
                        & (Q("range", begin_time={"lte": end_time}) | Q("range", create_time={"lte": end_time}))
                    )
                else:
                    # ES 的时间切片应该使用 [start, end)
                    search_object = search_object.filter(
                        (Q("range", end_time={"gte": start_time, "lt": end_time}) | ~Q("exists", field="end_time"))
                        & (Q("range", begin_time={"lt": end_time}) | Q("range", create_time={"lt": end_time}))
                    )
            else:
                search_object = search_object.filter(
                    (Q("range", end_time={"gte": start_time}) | ~Q("exists", field="end_time"))
                    & (Q("range", begin_time={"lte": end_time}) | Q("range", create_time={"lte": end_time}))
                )

        search_object = self.add_biz_condition(search_object)

        if self.username:
            # 当接口明确存在用户名称的时候，仅过滤指定用户的告警
            search_object = search_object.filter(Q("term", assignee=self.username) | Q("term", appointee=self.username))

        if self.status:
            queries = []
            for status in self.status:
                if status == self.MINE_STATUS_NAME:
                    queries.append(
                        Q("term", assignee=self.request_username) | Q("term", appointee=self.request_username)
                    )
                if status == self.MY_ASSIGNEE_STATUS_NAME:
                    queries.append(Q("term", assignee=self.request_username))
                if status == self.MY_APPOINTEE_STATUS_NAME:
                    queries.append(Q("term", appointee=self.request_username))
                if status == self.MY_FOLLOW_STATUS_NAME:
                    queries.append(Q("term", follower=self.request_username))
                elif status == self.SHIELD_ABNORMAL_STATUS_NAME:
                    queries.append(Q("term", status=EventStatus.ABNORMAL) & Q("term", is_shielded=True))
                elif status == self.NOT_SHIELD_ABNORMAL_STATUS_NAME:
                    queries.append(Q("term", status=EventStatus.ABNORMAL) & ~Q("term", is_shielded=True))
                else:
                    queries.append(Q("term", status=status))

            if queries:
                search_object = search_object.filter(reduce(operator.or_, queries))

        for field in self.must_exists_fields:
            search_object = search_object.filter("exists", field=field)

        return search_object

    def add_conditions(self, search_object, conditions: list = None):
        """扩展父类条件过滤：对 issue_id 等值查询同时命中单值 issue_id、多值 issue_ids 与 MySQL 关联表。"""
        raw_conditions = (
            self.conditions if conditions is None else self.query_transformer.transform_condition_fields(conditions)
        )
        if not raw_conditions:
            return search_object

        from bkmonitor.issue_followup.alert_relation import build_issue_alert_es_query
        from bkmonitor.models.issue import IssueAlertRelation

        issue_conditions = []
        other_conditions = []
        for cond in raw_conditions:
            origin_key = cond.get("origin_key") or cond.get("key")
            method = cond.get("method") or "eq"
            if origin_key == "issue_id" and method in ("eq", "neq") and cond.get("value"):
                issue_conditions.append(cond)
            else:
                other_conditions.append(cond)

        if other_conditions:
            search_object = super().add_conditions(search_object, conditions=other_conditions)

        # 提取有效业务 ID 集合以命中 IssueAlertRelation(bk_biz_id, issue_id) 前导索引
        biz_filter_ids = [
            int(b)
            for b in (getattr(self, "authorized_bizs", None) or getattr(self, "bk_biz_ids", None) or [])
            if b and int(b) != -1
        ]

        for cond in issue_conditions:
            method = cond.get("method") or "eq"
            raw_vals = cond["value"] if isinstance(cond["value"], list) else [cond["value"]]
            ids = [str(v) for v in raw_vals if v]
            if not ids:
                continue
            es_q = build_issue_alert_es_query(ids)
            try:
                rel_qs = IssueAlertRelation.objects.filter(issue_id__in=ids)
                if biz_filter_ids:
                    rel_qs = rel_qs.filter(bk_biz_id__in=biz_filter_ids)
                db_alert_ids = list(rel_qs.values_list("alert_id", flat=True)[:1000])
                if db_alert_ids:
                    es_q = es_q | Q("terms", _id=db_alert_ids)
            except Exception:
                # fail-open：DB 异常时仅按 ES issue_id / issue_ids 过滤
                pass
            if method == "neq":
                search_object = search_object.exclude(es_q)
            else:
                search_object = search_object.filter(es_q)

        return search_object

    def search_raw(self, show_overview=False, show_aggs=False, show_dsl=False):
        search_object = self.get_search_object()
        search_object = self.add_conditions(search_object)
        search_object = self.add_query_string(search_object, context=self.query_context)
        search_object = self.add_ordering(search_object)
        search_object = self.add_pagination(search_object)

        if show_overview:
            search_object = self.add_overview(search_object)

        if show_aggs:
            search_object = self.add_aggs(search_object)

        search_result = search_object.params(track_total_hits=10000).execute()

        if show_dsl:
            return search_result, search_object.to_dict()

        return search_result, None

    def search(self, show_overview=False, show_aggs=False, show_dsl=False):
        exc = None
        try:
            search_result, dsl = self.search_raw(show_overview, show_aggs, show_dsl)
        except Exception as e:
            logger.exception("search alerts error: %s", e)
            search_result = self.make_empty_response()
            dsl = None
            exc = e

        if not exc:
            self._check_search_response_completeness(search_result)

        alerts = self.handle_hit_list(search_result)
        self.handle_operator(alerts)

        # 字段翻译
        MetricTranslator(bk_biz_ids=self.bk_biz_ids).translate_from_dict(
            list(chain(*[alert["metric_display"] for alert in alerts])), "id", "name"
        )
        StrategyTranslator().translate_from_dict(alerts, "strategy_id", "strategy_name")
        BizTranslator().translate_from_dict(alerts, "bk_biz_id", "bk_biz_name")
        CategoryTranslator().translate_from_dict(alerts, "category", "category_display")
        PluginTranslator().translate_from_dict(alerts, "plugin_id", "plugin_display_name")

        result = {"alerts": alerts, "total": search_result.hits.total.value}

        if show_overview:
            result["overview"] = self.handle_overview(search_result)

        if show_aggs:
            result["aggs"] = self.handle_aggs(search_result)

        if dsl:
            result["dsl"] = dsl

        total_relation = getattr(search_result.hits.total, "relation", "eq")
        if any("total" in reason["scopes"] for reason in self.partial_reasons):
            total_relation = "gte"
        result.update(total_relation=total_relation, **self.get_partial_metadata())

        if exc:
            exc.data = result
            raise exc

        return result

    def _get_buckets(
        self,
        result: dict[tuple[tuple[str, any]], any],
        dimensions: dict[str, any],
        aggregation: BucketData,
        agg_fields: list[str],
    ):
        """
        获取聚合结果
        """
        if agg_fields:
            field = agg_fields[0]
            if field.startswith("tags."):
                buckets = aggregation[field].key.value.buckets
            else:
                buckets = aggregation[field].buckets
            if isinstance(buckets, dict):
                for bucket_key, bucket in buckets.items():
                    dimensions[field] = bucket_key
                    self._get_buckets(result, dimensions, bucket, agg_fields[1:])
            else:
                for bucket in buckets:
                    dimensions[field] = bucket.key
                    self._get_buckets(result, dimensions, bucket, agg_fields[1:])
        else:
            dimension_tuple: tuple = tuple(dimensions.items())
            result[dimension_tuple] = aggregation

    def date_histogram(
        self,
        interval: str = "auto",
        group_by: list[str] | None = None,
        bucket_size: int = 100,
        issue_scope_map: dict[str, list[str]] | None = None,
    ):
        new_interval: int = self.calculate_agg_interval(self.start_time, self.end_time, interval)

        # 默认按status聚合
        if group_by is None:
            group_by = ["status"]

        # status 会被单独处理
        status_group = False
        if "status" in group_by:
            status_group = True
            group_by = [field for field in group_by if field != "status"]

        # TODO: tags开头的字段是否能够进行嵌套聚合？
        tags_field_count = 0
        for field in group_by:
            if field.startswith("tags."):
                tags_field_count += 1
        if tags_field_count > 1:
            raise ValueError("can not group by more than one tags field")

        # 将tags开头的字段放在后面
        group_by = sorted(group_by, key=lambda x: x.startswith("tags."))

        # 查询时间对齐
        start_time = self.start_time // new_interval * new_interval
        end_time = self.end_time // new_interval * new_interval + new_interval
        now_time = int(time.time()) // new_interval * new_interval + new_interval

        search_object = self.get_search_object(start_time=start_time, end_time=end_time)
        search_object = self.add_conditions(search_object)
        search_object = self.add_query_string(search_object)

        # 已经恢复或关闭的告警，按end_time聚合
        ended_object = search_object.aggs.bucket(
            "end_time", "filter", {"range": {"end_time": {"lte": end_time}}}
        ).bucket("end_alert", "filter", {"terms": {"status": [EventStatus.RECOVERED, EventStatus.CLOSED]}})
        # 查询时间范围内产生的告警，按begin_time聚合
        new_anomaly_object = search_object.aggs.bucket(
            "begin_time", "filter", {"range": {"begin_time": {"gte": start_time, "lte": end_time}}}
        )
        # 开始时间在查询时间范围之前的告警总数
        old_anomaly_object = search_object.aggs.bucket(
            "init_alert", "filter", {"range": {"begin_time": {"lt": start_time}}}
        )

        # 时间聚合
        ended_object = ended_object.bucket(
            "time", "date_histogram", field="end_time", fixed_interval=f"{new_interval}s"
        ).bucket("status", "terms", field="status")
        new_anomaly_object = new_anomaly_object.bucket(
            "time", "date_histogram", field="begin_time", fixed_interval=f"{new_interval}s"
        )

        # 维度聚合：按 issue_id 分组且传入 issue_scope_map 时，使用 filters 桶同时命中
        # issue_id 与多值 issue_ids，并在单桶内对合并主/子 Issue 自动去重
        if issue_scope_map and group_by == ["issue_id"]:
            from bkmonitor.issue_followup.alert_relation import build_issue_alert_es_query

            scope_filters = {
                disp_id: build_issue_alert_es_query(scope_ids).to_dict()
                for disp_id, scope_ids in issue_scope_map.items()
                if scope_ids
            }
            ended_object = ended_object.bucket("issue_id", "filters", filters=scope_filters)
            new_anomaly_object = new_anomaly_object.bucket("issue_id", "filters", filters=scope_filters)
            old_anomaly_object = old_anomaly_object.bucket("issue_id", "filters", filters=scope_filters)
        else:
            for field in group_by:
                ended_object = self.add_agg_bucket(ended_object, field, size=bucket_size)
                new_anomaly_object = self.add_agg_bucket(new_anomaly_object, field, size=bucket_size)
                old_anomaly_object = self.add_agg_bucket(old_anomaly_object, field, size=bucket_size)

        # 查询
        search_result = search_object[:0].execute()

        result = defaultdict(
            lambda: {
                status: {ts * 1000: 0 for ts in range(start_time, min(now_time, end_time), new_interval)}
                for status in EVENT_STATUS_DICT
            }
        )
        if hasattr(search_result.aggs, "begin_time"):
            for time_bucket in search_result.aggs.begin_time.time.buckets:
                begin_time_result = {}
                self._get_buckets(begin_time_result, {}, time_bucket, group_by)

                key = int(time_bucket.key_as_string) * 1000
                for dimension_tuple, bucket in begin_time_result.items():
                    if key in result[dimension_tuple][EventStatus.ABNORMAL]:
                        result[dimension_tuple][EventStatus.ABNORMAL][key] = bucket.doc_count

        if hasattr(search_result.aggs, "end_time") and hasattr(search_result.aggs.end_time, "end_alert"):
            for time_bucket in search_result.aggs.end_time.end_alert.time.buckets:
                for status_bucket in time_bucket.status.buckets:
                    end_time_result = {}
                    self._get_buckets(end_time_result, {}, status_bucket, group_by)

                    key = int(time_bucket.key_as_string) * 1000
                    for dimension_tuple, bucket in end_time_result.items():
                        if key in result[dimension_tuple][status_bucket.key]:
                            result[dimension_tuple][status_bucket.key][key] = bucket.doc_count

        init_alert_result = {}
        if hasattr(search_result.aggs, "init_alert"):
            self._get_buckets(init_alert_result, {}, search_result.aggs.init_alert, group_by)

        # 获取全部维度
        all_dimensions = set(result.keys()) | set(init_alert_result.keys())

        # 按维度分别统计事件数量
        for dimension_tuple in all_dimensions:
            all_series = result[dimension_tuple]

            if dimension_tuple in init_alert_result:
                current_abnormal_count = init_alert_result[dimension_tuple].doc_count
            else:
                current_abnormal_count = 0

            for ts in all_series[EventStatus.ABNORMAL]:
                # 异常是一个持续的状态，会随着时间的推移不断叠加
                # 一旦有恢复或关闭的告警，异常告警将会相应减少
                all_series[EventStatus.ABNORMAL][ts] = (
                    current_abnormal_count
                    + all_series[EventStatus.ABNORMAL][ts]
                    - all_series[EventStatus.CLOSED][ts]
                    - all_series[EventStatus.RECOVERED][ts]
                )
                current_abnormal_count = all_series[EventStatus.ABNORMAL][ts]

            # 如果不按status聚合，需要将status聚合的结果合并到一起
            if not status_group:
                for ts in all_series[EventStatus.ABNORMAL]:
                    all_series[EventStatus.ABNORMAL][ts] += (
                        all_series[EventStatus.CLOSED][ts] + all_series[EventStatus.RECOVERED][ts]
                    )
                all_series.pop(EventStatus.CLOSED, None)
                all_series.pop(EventStatus.RECOVERED, None)
        return result

    def parse_condition_item(self, condition: dict) -> Q:
        if condition["key"] == "stage":
            conditions = []
            for value in condition["value"]:
                if value == "is_handled":
                    conditions.append(
                        ~Q("term", is_shielded=True) & ~Q("term", is_ack=True) & Q("term", is_handled=True)
                    )
                elif value == "is_ack":
                    conditions.append(~Q("term", is_shielded=True) & Q("term", is_ack=True))
                elif value == "is_shielded":
                    conditions.append(Q("term", is_shielded=True))
                elif value == "is_blocked":
                    conditions.append(Q("term", is_blocked=True))
            # 对 key 为 stage 进行特殊处理
            return reduce(operator.or_, conditions)
        elif condition["origin_key"] == "notice_way":
            # 通知类型过滤：查询 ActionInstanceDocument 获取匹配的 alert_id
            alert_ids = self._get_alert_ids_by_notice_way(condition["value"])
            if condition["method"] == "neq" and any("alerts" in reason["scopes"] for reason in self.partial_reasons):
                raise ValidationError(_lazy("通知方式排除条件无法返回部分结果，请缩小时间范围或增加过滤条件"))
            if not alert_ids:
                alert_ids = [0]
            return Q("terms", id=alert_ids)
        elif condition["key"].startswith("tags."):
            # 对 tags 开头的字段进行特殊处理
            return Q(
                "nested",
                path="event.tags",
                query=Q("term", **{"event.tags.key": condition["key"][5:]})
                & Q("terms", **{"event.tags.value.raw": condition["value"]}),
            )
        elif condition["key"] == "alert_name":
            condition["key"] = "alert_name.raw"

        elif condition["origin_key"] == "action_name" and condition["key"] == "id":
            # 用于支持对处理套餐名称查询
            params = {
                "action_names": condition["value"],
                "bk_biz_ids": self.bk_biz_ids,
                "start_time": self.start_time,
                "end_time": self.end_time,
                "page": self.page,
                "page_size": self.page_size,
                "include": condition["method"] == "include",
                "exclude": condition["method"] == "exclude",
            }
            alert_ids = get_alert_ids_by_action_name(**params)

            # 如果没有找到匹配的告警ID，则构造一个不可能匹配的条件
            if not alert_ids:
                alert_ids = [0]

            return Q("ids", values=alert_ids)

        elif condition["origin_key"] == "converge_id" and condition["key"] == "id":
            # 收敛记录ID查询：通过 converge_id 批量获取动作实例，找到被收敛的告警ID列表
            alert_ids = []
            try:
                action_instances = ActionInstanceDocument.mget(
                    condition["value"], ["converge_id", "is_converge_primary"]
                )
                converge_ids = [inst.converge_id for inst in action_instances if inst and inst.is_converge_primary]
                if converge_ids:
                    queryset = ConvergeRelation.objects.filter(
                        converge_id__in=converge_ids, converge_status=ConvergeStatus.SKIPPED
                    ).only("alerts")
                    alert_ids = list(chain(*[converge.alerts for converge in queryset]))
            except Exception:
                pass

            if not alert_ids:
                alert_ids = [0]

            return Q("ids", values=list(set(alert_ids)))

        elif condition["origin_key"] == "action_id" and condition["key"] == "id":
            # 处理记录ID查询：通过 action_id 获取关联的告警ID列表
            alert_ids, _ = get_alert_ids_by_action_id(condition["value"])
            if not alert_ids:
                alert_ids = [0]
            return Q("ids", values=alert_ids)

        elif condition["key"] == "event.ipv6":
            # IPv6 地址查询：将缩写的 IPv6 地址展开为完整格式
            condition["value"] = [exploded_ip(v) for v in condition["value"]]

        elif condition["key"] == "query_string":
            # UI 全字段：按字面文本走白名单（foo:bar / CPU AND memory 不解析为 Lucene）
            return self.build_query_string_condition_q(condition.get("value"), context=self.query_context)
        return super().parse_condition_item(condition)

    def add_biz_condition(self, search_object):
        queries = []
        if self.authorized_bizs is not None and self.bk_biz_ids and not self.is_tenant_wide_authorized():
            # 进行我有权限的告警过滤
            authorized_query = self.build_es_terms_query("event.bk_biz_id", self.authorized_bizs)
            if authorized_query is not None:
                queries.append(authorized_query)

        user_condition = Q(
            Q("term", assignee=self.request_username)
            | Q("term", appointee=self.request_username)
            | Q("term", supervisor=self.request_username)
        )
        if not self.bk_biz_ids:
            # 如果不带任何业务信息，表示获取跟自己相关的告警
            queries.append(user_condition)

        if self.unauthorized_bizs and self.request_username:
            unauthorized_query = self.build_es_terms_query("event.bk_biz_id", self.unauthorized_bizs)
            if unauthorized_query is not None:
                queries.append(unauthorized_query & user_condition)

        return self.finalize_biz_condition(search_object, queries)

    def add_filter(self, search_object, start_time: int = None, end_time: int = None):
        # 条件过滤
        # 该方法当前无调用方（保留为历史）。若被复用：此处直接用 self.bk_biz_ids 做 terms 过滤，
        #    bk_biz_ids 含 -1（"全部授权业务"哨兵）时会查空——改用 self.get_biz_filter_ids()
        #    （已解析 -1），告警可见性请走 add_biz_condition。勿照此模板复制。
        if self.bk_biz_ids:
            search_object = search_object.filter("terms", **{"event.bk_biz_id": self.bk_biz_ids})

        start_time = start_time or self.start_time
        end_time = end_time or self.end_time
        if start_time and end_time:
            search_object = search_object.filter(
                Q("range", end_time={"gte": start_time, "lte": end_time}) | ~Q("exists", field="end_time")
            )

        return search_object

    def add_overview(self, search_object):
        # 总览聚合
        search_object.aggs.bucket("status", "terms", field="status").bucket(
            "is_shielded",
            "terms",
            field="is_shielded",
            missing=False,
            size=10000,
        )
        # search_object.aggs.bucket("status", "terms", field="status")
        search_object.aggs.bucket(
            "mine", "filter", (Q("term", assignee=self.request_username) | Q("term", appointee=self.request_username))
        )

        search_object.aggs.bucket("assignee", "filter", {"term": {"assignee": self.request_username}})
        search_object.aggs.bucket("appointee", "filter", {"term": {"appointee": self.request_username}})
        search_object.aggs.bucket("follower", "filter", {"term": {"follower": self.request_username}})
        return search_object

    def add_aggs(self, search_object):
        # 高级筛选聚合
        search_object.aggs.bucket("severity", "terms", field="severity")
        search_object.aggs.bucket("data_type", "terms", field="event.data_type", missing=DataTypeLabel.EVENT)
        search_object.aggs.bucket(
            "category", "terms", field="event.category", missing=OthersResultTableLabel.other_rt, size=10000
        )
        search_object.aggs.bucket("is_shielded", "filter", Q("term", is_shielded=True))
        search_object.aggs.bucket(
            "is_ack",
            "filter",
            (~Q("term", is_shielded=True) & Q("term", is_ack=True)),
        )
        search_object.aggs.bucket(
            "is_handled",
            "filter",
            (~Q("term", is_shielded=True) & ~Q("term", is_ack=True) & Q("term", is_handled=True)),
        )

        search_object.aggs.bucket("is_blocked", "filter", Q("term", is_blocked=True))

        # 收集匹配告警的 id，供通知类型聚合使用
        # id 每条唯一，默认的 global_ordinals 会为整个分片建序号并常驻堆内存；map 只处理命中文档
        search_object.aggs.bucket(
            "alert_ids", "terms", field="id", size=self.NOTICE_WAY_CANDIDATE_LIMIT, execution_hint="map"
        )
        search_object.aggs.metric("min_begin_time", "min", field="begin_time")

        return search_object

    @classmethod
    def handle_operator(cls, alerts):
        """
        处理人转换
        :param alerts:
        :return:
        """
        ack_alerts = {}
        shield_alerts = {}
        for alert in alerts:
            alert["ack_operator"] = ""
            alert["shield_operator"] = set()
            if alert["is_ack"]:
                ack_alerts[alert["id"]] = alert
            if alert["is_shielded"]:
                shield_alerts[alert["id"]] = alert

        if ack_alerts:
            cls.handle_ack_operator(ack_alerts)
        if shield_alerts:
            cls.handle_shield_operator(shield_alerts)

    @classmethod
    def handle_ack_operator(cls, ack_alerts):
        ack_logs = AlertLog.get_ack_logs(list(ack_alerts.keys()))
        alert_operators = {}
        for ack_log in ack_logs:
            log_alerts = {alert_id: ack_log.operator for alert_id in ack_log.alert_id}
            alert_operators.update(log_alerts)
        for alert_id, alert in ack_alerts.items():
            alert["ack_operator"] = alert_operators.get(alert_id, "")

    @classmethod
    def handle_shield_operator(cls, shield_alerts):
        shield_ids = []
        shield_alert_relation = defaultdict(list)
        for alert in shield_alerts.values():
            if not alert["shield_id"]:
                continue
            shield_ids.extend(alert["shield_id"])
            for shield_id in alert["shield_id"]:
                shield_alert_relation[shield_id].append(alert)

        for shield_obj in Shield.objects.filter(id__in=shield_ids).order_by("create_user", "id"):
            alerts = shield_alert_relation[shield_obj.id]
            for alert in alerts:
                alert["shield_operator"].add(shield_obj.create_user)

    def handle_aggs(self, search_result):
        """
        处理搜索结果的聚合分析

        参数:
            search_result (dict): 包含原始搜索结果的数据字典

        返回值:
            list: 包含五个元素的聚合结果列表，依次为：
                - 严重度分布聚合结果
                - 阶段分布聚合结果
                - 数据类型分布聚合结果
                - 分类分布聚合结果
                - 告警通知类型分布聚合结果
        """
        # 从聚合结果中提取所有匹配的 alert_id，供通知类型聚合使用
        alert_ids = []
        if search_result.aggs:
            # 未走筛选路径时，历史下界只能从这里拿；必须在 handle_aggs_notice_way 之前保存
            self._save_notice_way_start_time(search_result.aggs)
            alert_ids = set(bucket.key for bucket in search_result.aggs.alert_ids.buckets)
            if getattr(search_result.aggs.alert_ids, "sum_other_doc_count", 0) > 0:
                self._mark_partial(
                    code="notice_way_aggregation_candidate_limit",
                    scopes=["aggs.notice_way"],
                    scanned_candidate_count=len(alert_ids),
                    candidate_limit=self.NOTICE_WAY_CANDIDATE_LIMIT,
                )

        agg_result = [
            self.handle_aggs_severity(search_result),
            self.handle_aggs_notice_way(alert_ids),
            self.handle_aggs_stage(search_result),
            self.handle_aggs_data_type(search_result),
            self.handle_aggs_category(search_result),
        ]

        return agg_result

    @classmethod
    def handle_aggs_severity(cls, search_result):
        if search_result.aggs:
            severity_dict = {bucket.key: bucket.doc_count for bucket in search_result.aggs.severity.buckets}
        else:
            severity_dict = {}

        result = {
            "id": "severity",
            "name": _("级别"),
            "count": sum(severity_dict.values()),
            "children": [
                {"id": severity, "name": str(display), "count": severity_dict.get(severity, 0)}
                for severity, display in EVENT_SEVERITY
            ],
        }
        return result

    @classmethod
    def handle_aggs_category(cls, search_result):
        if search_result.aggs:
            category_dict = {bucket.key: bucket.doc_count for bucket in search_result.aggs.category.buckets}
        else:
            category_dict = {}

        try:
            labels = resource.commons.get_label()
        except Exception:
            labels = []
        for first_label in labels:
            first_label["count"] = 0
            for second_label in first_label["children"]:
                count = category_dict.get(second_label["id"], 0)
                second_label["count"] = count
                first_label["count"] += count

            first_label["children"].sort(key=lambda x: x["index"])

        return {
            "id": "category",
            "name": _("分类"),
            "count": sum(category_dict.values()),
            "children": labels,
        }

    @classmethod
    def handle_aggs_stage(cls, search_result):
        handled_count = search_result.aggs.is_handled.doc_count if search_result.aggs else 0
        ack_count = search_result.aggs.is_ack.doc_count if search_result.aggs else 0
        shielded_count = search_result.aggs.is_shielded.doc_count if search_result.aggs else 0
        blocked_count = search_result.aggs.is_blocked.doc_count if search_result.aggs else 0

        return {
            "id": "stage",
            "name": _("处理阶段"),
            "count": handled_count + ack_count + shielded_count,
            "children": [
                {"id": "is_handled", "name": _("已通知"), "count": handled_count},
                {"id": "is_ack", "name": _("已确认"), "count": ack_count},
                {"id": "is_shielded", "name": _("已屏蔽"), "count": shielded_count},
                {"id": "is_blocked", "name": _("已流控"), "count": blocked_count},
            ],
        }

    @classmethod
    def handle_aggs_data_type(cls, search_result):
        if search_result.aggs:
            data_type_dict = {bucket.key: bucket.doc_count for bucket in search_result.aggs.data_type.buckets}
        else:
            data_type_dict = {}

        return {
            "id": "data_type",
            "name": _("数据类型"),
            "count": sum(data_type_dict.values()),
            "children": [
                {"id": data_type, "name": display, "count": data_type_dict.get(data_type, 0)}
                for data_type, display in DATA_SOURCE_LABEL_CHOICE
            ],
        }

    def _save_notice_way_start_time(self, aggs):
        """保存候选告警的最早开始时间（秒），作为通知历史检索下界"""
        # ES 对 date 字段的 min 聚合固定返回毫秒；项目锁定的 arrow 0.6.0 会把毫秒当秒解析，年份越界
        value = getattr(getattr(aggs, "min_begin_time", None), "value", None)
        if value is not None and self._notice_way_start_time is None:
            self._notice_way_start_time = int(value // 1000)

    def _query_alert_notice_ways(
        self,
        alert_ids: set,
        partial_scopes: list[str] | None = None,
    ) -> dict[str, set]:
        """候选告警通知历史中产生过的渠道并集：非父通知记录，不限执行状态，按（告警，渠道）去重"""
        if not alert_ids:
            return {}

        start_time = self._notice_way_start_time
        if start_time is None:
            # 下界缺失时只能查页面时间范围，历史通知可能漏掉，必须让用户看到结果不完整
            self._mark_partial(
                code="notice_way_history_start_missing",
                scopes=partial_scopes or ["alerts", "total", "overview", "aggs"],
            )
            start_time = self.start_time

        # 分页之间不变的过滤条件提到循环外：管理员场景 authorized_bizs 可达十万级，
        # 每页重建会重复构造大量 terms 子句（与主查询保持一致，租户级授权时省略）
        alert_id_query = Q("terms", alert_id=list(alert_ids))
        authorized_query = None
        if self.authorized_bizs is not None and self.bk_biz_ids and not self.is_tenant_wide_authorized():
            authorized_query = self.build_es_terms_query("bk_biz_id", self.authorized_bizs)

        result: dict[str, set] = defaultdict(set)
        after_key = None
        page_no = 0
        page_count = 0
        pair_count = 0
        total_took = 0
        while True:
            search = ActionInstanceDocument.search(start_time=start_time)
            search = search.filter("term", action_plugin_type=ActionPluginType.NOTICE)
            search = search.exclude("term", is_parent_action=True)
            search = search.filter(alert_id_query)
            if authorized_query is not None:
                search = search.filter(authorized_query)

            composite = {
                "size": self.NOTICE_WAY_PAIRS_PAGE_SIZE,
                "sources": [
                    {"alert_id": {"terms": {"field": "alert_id"}}},
                    # 字段名与写入侧共用常量，避免两处漂移
                    {NoticeWay.NOTICE_WAY_FIELD: {"terms": {"field": NoticeWay.NOTICE_WAY_FIELD}}},
                ],
            }
            if after_key:
                composite["after"] = after_key
            search.aggs.bucket("pairs", "composite", **composite)
            if page_no == 0:
                search.aggs.bucket("unfilled", "filter", ~Q("exists", field=NoticeWay.NOTICE_WAY_FIELD))

            # 只取聚合结果，不需要 total；track_total_hits=False 可免掉一次全量计数
            search_result = search.extra(size=0, track_total_hits=False).execute()
            page_count += 1
            total_took += int(getattr(search_result, "took", 0) or 0)
            self._check_action_search_completeness(search_result, partial_scopes)

            if page_no == 0 and search_result.aggs.unfilled.doc_count:
                # 升级前的通知记录默认不回填；缺字段时显式标记结果不完整。
                self._mark_partial(
                    code="notice_way_field_missing",
                    scopes=partial_scopes or ["alerts", "total", "overview", "aggs"],
                    missing_count=search_result.aggs.unfilled.doc_count,
                )

            # 原始桶数用于判断是否还有下一页；pair_count 只统计最终入库的组合
            raw_page_pairs = len(search_result.aggs.pairs.buckets)
            for bucket in search_result.aggs.pairs.buckets:
                alert_id, way = bucket.key.alert_id, bucket.key.notice_way
                if alert_id not in alert_ids or way == NoticeWay.NOTICE_WAY_NONE:
                    continue
                pair_count += 1
                result[alert_id].add(NoticeWay.ALIASES.get(way, way))

            after_key = getattr(search_result.aggs.pairs, "after_key", None)
            if not after_key or raw_page_pairs < self.NOTICE_WAY_PAIRS_PAGE_SIZE:
                # 页数随「候选告警最早开始时间」拉长而增长，留痕便于定位性能退化
                logger.info(
                    "notice_way records: candidates=%s pages=%s pairs=%s took_ms=%s start_time=%s",
                    len(alert_ids),
                    page_count,
                    pair_count,
                    total_took,
                    start_time,
                )
                return dict(result)
            page_no += 1

    def _check_action_search_completeness(self, search_result, partial_scopes: list[str] | None):
        """标记动作查询的超时或分片失败"""
        if getattr(search_result, "timed_out", False):
            self._mark_partial(
                code="notice_way_action_timeout",
                scopes=partial_scopes or ["alerts", "total", "overview", "aggs"],
            )

        failed_shards = getattr(getattr(search_result, "_shards", None), "failed", 0)
        if failed_shards:
            self._mark_partial(
                code="notice_way_action_shard_failure",
                scopes=partial_scopes or ["alerts", "total", "overview", "aggs"],
                failed_shards=failed_shards,
            )

    def _get_alert_ids_by_notice_way(self, notice_ways: list) -> list:
        """根据通知类型过滤，返回匹配的 alert_id 列表"""
        target_ways = {NoticeWay.ALIASES.get(way, way) for way in notice_ways}
        matched_alert_ids = []

        # 先获取当前查询条件匹配的 alert_ids，限定查询范围
        alert_ids = self._collect_current_alert_ids()
        if not alert_ids:
            return []

        alert_notice_ways = self._query_alert_notice_ways(
            alert_ids=alert_ids,
            partial_scopes=["alerts", "total", "overview", "aggs"],
        )
        self._notice_ways_cache = alert_notice_ways

        for alert_id, ways in alert_notice_ways.items():
            if ways & target_ways:
                matched_alert_ids.append(alert_id)

        return matched_alert_ids

    def _collect_current_alert_ids(self) -> set:
        """通过当前查询条件（排除 notice_way）获取匹配的 alert_id 集合"""
        search_object = self.get_search_object()

        # 过滤掉 notice_way 条件，避免循环依赖
        filtered_conditions = [c for c in (self.conditions or []) if c.get("origin_key") != "notice_way"]
        original_conditions = self.conditions
        self.conditions = filtered_conditions
        try:
            search_object = self.add_conditions(search_object)
        finally:
            self.conditions = original_conditions
        search_object = self.add_query_string(search_object)
        search_object = search_object[:0]
        search_object.aggs.bucket(
            "alert_ids", "terms", field="id", size=self.NOTICE_WAY_CANDIDATE_LIMIT, execution_hint="map"
        )
        search_object.aggs.metric("min_begin_time", "min", field="begin_time")
        # 该查询只取聚合结果，不需要 total
        result = search_object.extra(track_total_hits=False).execute()
        if getattr(result, "timed_out", False):
            self._mark_partial(
                code="notice_way_candidate_timeout",
                scopes=["alerts", "total", "overview", "aggs"],
            )

        failed_shards = getattr(getattr(result, "_shards", None), "failed", 0)
        if failed_shards:
            self._mark_partial(
                code="notice_way_candidate_shard_failure",
                scopes=["alerts", "total", "overview", "aggs"],
                failed_shards=failed_shards,
            )

        if result.aggs:
            # 筛选路径先执行，其候选集是最终结果的超集，下界可以直接沿用
            self._save_notice_way_start_time(result.aggs)
            ids = set(bucket.key for bucket in result.aggs.alert_ids.buckets)
            if getattr(result.aggs.alert_ids, "sum_other_doc_count", 0) > 0:
                logger.warning(
                    "_collect_current_alert_ids: reached candidate limit, notice_way filter is incomplete. "
                    "bk_biz_ids=%s, start_time=%s, end_time=%s",
                    self.bk_biz_ids,
                    self.start_time,
                    self.end_time,
                )
                self._mark_partial(
                    code="notice_way_candidate_limit",
                    scopes=["alerts", "total", "overview", "aggs"],
                    scanned_candidate_count=len(ids),
                    candidate_limit=self.NOTICE_WAY_CANDIDATE_LIMIT,
                )
            return ids
        return set()

    def handle_aggs_notice_way(self, alert_ids):
        """通过ES聚合统计告警通知类型分布"""
        # 需要聚合的通知方式
        notice_ways = [
            NoticeWay.SMS,  # 短信
            NoticeWay.MAIL,  # 邮件
            NoticeWay.WEIXIN,  # 微信
            NoticeWay.QY_WEIXIN,  # 企微
            NoticeWay.VOICE,  # 语音
            NoticeWay.WX_BOT,  # 群机器人
        ]
        notice_way_count = defaultdict(int)
        alert_notice_ways = {}
        is_partial = any(
            "aggs" in reason["scopes"] or "aggs.notice_way" in reason["scopes"] for reason in self.partial_reasons
        )

        try:
            if not alert_ids:
                return {
                    "id": "notice_way",
                    "name": _("通知类型"),
                    "count": 0,
                    "children": [
                        {
                            "id": way_key,
                            "name": str(NoticeWay.NOTICE_WAY_MAPPING.get(way_key, way_key)),
                            "count": 0,
                        }
                        for way_key in notice_ways
                    ],
                    "is_partial": is_partial,
                }

            # 优先复用 notice_way 过滤阶段已查询的缓存，避免重复查询 action 索引
            if self._notice_ways_cache is not None:
                alert_notice_ways = {k: v for k, v in self._notice_ways_cache.items() if k in alert_ids}
            else:
                alert_notice_ways = self._query_alert_notice_ways(
                    alert_ids=alert_ids,
                    partial_scopes=["aggs.notice_way"],
                )

            # 统计每种通知方式的告警数量
            for ways in alert_notice_ways.values():
                for way in ways:
                    notice_way_count[way] += 1

        except Exception as e:  # noqa: BLE001
            logger.error(f"handle_aggs_notice_way error, error: {e}")
            self._mark_partial(
                code="notice_way_aggregation_failed",
                scopes=["aggs.notice_way"],
            )

        result = {
            "id": "notice_way",
            "name": _("通知类型"),
            "count": len(alert_notice_ways),
            "children": [
                {
                    "id": way_key,
                    "name": str(NoticeWay.NOTICE_WAY_MAPPING.get(way_key, way_key)),
                    "count": notice_way_count.get(way_key, 0),
                }
                for way_key in notice_ways
            ],
        }
        result["is_partial"] = any(
            "aggs" in reason["scopes"] or "aggs.notice_way" in reason["scopes"] for reason in self.partial_reasons
        )
        return result

    @classmethod
    def handle_overview(cls, search_result):
        agg_result = {
            cls.SHIELD_ABNORMAL_STATUS_NAME: 0,
            cls.NOT_SHIELD_ABNORMAL_STATUS_NAME: 0,
            EventStatus.RECOVERED: 0,
            EventStatus.CLOSED: 0,
        }

        if search_result.aggs:
            for status_bucket in search_result.aggs.status.buckets:
                status = status_bucket.key
                if status == EventStatus.ABNORMAL:
                    for is_shielded_bucket in status_bucket.is_shielded.buckets:
                        # 只记录已屏蔽，未恢复的告警数量
                        if is_shielded_bucket.key:
                            agg_result[cls.SHIELD_ABNORMAL_STATUS_NAME] = is_shielded_bucket.doc_count
                        else:
                            agg_result[cls.NOT_SHIELD_ABNORMAL_STATUS_NAME] = is_shielded_bucket.doc_count
                elif status in agg_result:
                    agg_result[status] = status_bucket.doc_count

        result = {
            "id": "alert",
            "name": _("告警"),
            "count": search_result.hits.total.value,
            "children": [
                {
                    "id": cls.MINE_STATUS_NAME,
                    "name": _("我的告警"),
                    "count": search_result.aggs.mine.doc_count if search_result.aggs else 0,
                },
                {
                    "id": cls.MY_APPOINTEE_STATUS_NAME,
                    "name": _("我负责的"),
                    "count": search_result.aggs.appointee.doc_count if search_result.aggs else 0,
                },
                {
                    "id": cls.MY_FOLLOW_STATUS_NAME,
                    "name": _("我关注的"),
                    "count": search_result.aggs.follower.doc_count if search_result.aggs else 0,
                },
                {
                    "id": cls.MY_ASSIGNEE_STATUS_NAME,
                    "name": _("我收到的"),
                    "count": search_result.aggs.assignee.doc_count if search_result.aggs else 0,
                },
                {
                    "id": cls.NOT_SHIELD_ABNORMAL_STATUS_NAME,
                    "name": _("未恢复"),
                    "count": agg_result[cls.NOT_SHIELD_ABNORMAL_STATUS_NAME],
                },
                {
                    "id": cls.SHIELD_ABNORMAL_STATUS_NAME,
                    "name": _("未恢复(已屏蔽)"),
                    "count": agg_result[cls.SHIELD_ABNORMAL_STATUS_NAME],
                },
                {
                    "id": EventStatus.RECOVERED,
                    "name": _("已恢复"),
                    "count": agg_result[EventStatus.RECOVERED],
                },
                {
                    "id": EventStatus.CLOSED,
                    "name": _("已失效"),
                    "count": agg_result[EventStatus.CLOSED],
                },
            ],
        }
        return result

    def export_with_docs(self) -> tuple[list[AlertDocument], list[dict]]:
        """导出告警数据，并附带原始文档。"""
        raw_docs = [AlertDocument(**hit.to_dict()) for hit in self.scan(source_fields=self.get_export_fields())]
        cleaned_docs = (self.clean_document(doc, exclude=["extra_info"]) for doc in raw_docs)
        return raw_docs, list(self.translate_field_names(cleaned_docs))

    def get_export_fields(self):
        """
        获取导出时需要查询的字段列表
        """
        fields = set()

        # 从 query_fields 中提取需要的字段，排除无用字段
        for field in self.query_transformer.query_fields:
            if field.field in self.EXCLUDED_EXPORT_FIELDS:
                continue
            if field.es_field:
                fields.add(field.es_field)
            elif field.field:
                fields.add(field.field)

        # 关联信息AlertRelatedInfo依赖的字段
        fields.update({"extra_info", "dimensions"})

        # 添加排序字段
        for field in self.ordering:
            field = field.lstrip("-")
            es_field = self.query_transformer.transform_field_to_es_field(field)
            if es_field:
                fields.add(es_field)

        return list(fields)

    @classmethod
    def handle_hit(cls, hit):
        return cls.clean_document(AlertDocument(**hit.to_dict()), exclude=["extra_info"])

    @classmethod
    def clean_document(cls, doc: AlertDocument, exclude: list = None) -> dict:
        """
        清洗告警数据，填充空字段
        """
        data = doc.to_dict()
        cleaned_data = {}

        # 固定字段（跳过无用字段）
        for field in cls.query_transformer.query_fields:
            if field.field in cls.EXCLUDED_EXPORT_FIELDS:
                continue
            cleaned_data[field.field] = field.get_value_by_es_field(data)

        condition_mapping = {
            "bk_agent_id": "Agent ID",
            "bk_biz_id": "业务ID",
            "bk_cloud_id": "采集器云区域ID",
            "bk_host_id": "采集主机ID",
            "bk_target_cloud_id": "云区域ID",
            "bk_target_host_id": "目标主机ID",
            "bk_target_ip": "目标IP",
            "device_name": "设备名",
            "device_type": "设备类型",
            "hostname": "主机名",
            "ip": "采集器IP",
            "mount_point": "挂载点",
        }

        dimension_translation = data.get("extra_info", {}).get("origin_alarm", {}).get("dimension_translation", {})
        items = []
        for item in data.get("extra_info", {}).get("strategy", {}).get("items", []):
            query_configs = []
            for config in item.get("query_configs", []):
                agg_dimension = {
                    d: dimension_translation.get(
                        d,
                        {
                            "value": d,
                            "display_name": d,
                            "display_value": d,
                        },
                    )
                    for d in config.get("agg_dimension", [])
                }

                for condition in config.get("agg_condition", []):
                    condition["dimension_name"] = condition_mapping.get(condition["key"], condition["key"])

                query_configs.append(
                    {
                        "alias": config.get("alias", ""),
                        "metric_id": config.get("metric_id", ""),
                        "functions": config.get("functions", []),
                        "agg_method": config.get("agg_method"),
                        "agg_interval": config.get("agg_interval"),
                        "agg_dimension": agg_dimension,
                        "agg_condition": config.get("agg_condition", []),
                    }
                )

            items.append(
                {
                    "id": item.get("id"),
                    "name": item.get("name", ""),
                    "expression": item.get("expression", ""),
                    "functions": item.get("functions", []),
                    "origin_sql": item.get("origin_sql", ""),
                    "query_configs": query_configs,
                }
            )

        # 额外字段
        # tags 字段修复：列表"维度"列展示与详情同源，取 alert.dimensions（enricher 补充后）
        # 而非 event.tags（Trigger 原始 tags，enricher 不会回写）。
        # 触发 bug 场景：CMDB/系统类告警（如主机重启/Corefile/OOM）的 event.tags 原本为空，
        # 但 StandardTranslateEnricher 会向 alert.dimensions 补充 ip/bk_host_id/bk_topo_node 等 CMDB 维度。
        # 历史链路：QueryField("tags", es_field="event.tags") 仍保留供 query_string 检索（向后兼容
        # SavedSearch / 通知模板等），仅修改列表 row 的展示值。
        # 兼容回退：dimensions 为空时回退 event.tags（极少数旧数据可能仅有 tags 没 dimensions）。
        dimensions_value = data.get("dimensions") or []
        cleaned_data.update(
            {
                # "strategy_name": doc.strategy.get("name") if doc.strategy else None,
                "stage_display": doc.stage_display,
                "duration": hms_string(doc.duration),
                "shield_left_time": hms_string(doc.shield_left_time or 0),
                "dimensions": dimensions_value,
                "tags": dimensions_value or data.get("event", {}).get("tags") or [],
                "seq_id": data.get("seq_id"),
                "dedupe_md5": data.get("dedupe_md5"),
                "dedupe_keys": data.get("event", {}).get("dedupe_keys"),
                "extra_info": data.get("extra_info"),
                "dimension_message": AlertDimensionFormatter.get_dimensions_str(dimensions_value),
                "metric_display": [{"id": metric, "name": metric} for metric in cleaned_data.get("metric") or []],
                "target_key": AlertDimensionFormatter.get_target_key(cleaned_data.get("target_type"), dimensions_value),
                "items": items,
            }
        )

        if exclude:
            # 剔除指定字段
            for field in exclude:
                cleaned_data.pop(field, None)
        # 快照为旧执行端保留停发位，详情中的 noise 仍只表示旧全局阻断，不能回写原快照。
        extra_info = cleaned_data.get("extra_info") or {}
        matched = extra_info.get("matched_rule_info") or {}
        result = matched.get("dispatch_result") or {}
        if result.get("noise") and result.get("noise_scopes"):
            cleaned_data["extra_info"] = {
                **extra_info,
                "matched_rule_info": {**matched, "dispatch_result": {**result, "noise": False}},
            }
        return cleaned_data

    @classmethod
    def adapt_to_event(cls, alert):
        """
        将告警数据适配为事件数据
        """
        event = alert["event"]

        for field in ["id", "status", "assignee"]:
            event[field] = alert.get(field)
        return event

    def top_n(self, fields: list, size=10, translators: dict = None, char_add_quotes=True):
        if self.authorized_bizs is not None:
            bk_biz_ids = self.authorized_bizs
        else:
            bk_biz_ids = self.bk_biz_ids

        translators = {
            "metric": MetricTranslator(name_format="{name} ({id})", bk_biz_ids=bk_biz_ids),
            "bk_biz_id": BizTranslator(),
            "strategy_id": StrategyTranslator(),
            "category": CategoryTranslator(),
            "plugin_id": PluginTranslator(),
            "bk_topo_node": TopoNodeTranslator(bk_biz_ids=bk_biz_ids),  # noqa
        }

        result = super().top_n(fields, size, translators, char_add_quotes)

        # 对metric字段进行特殊处理
        # metric对应的id可能是promql语句，需要进行转义
        if "metric" not in fields:
            return result

        regex = r'([+\-=&|><!(){}[\]^"~*?\\:\/ ])'
        special_chars = re.compile(regex)
        for field in result["fields"]:
            if field["field"] != "metric":
                continue

            for bucket in field["buckets"]:
                bucket_id = bucket["id"]
                if not is_include_promql(bucket_id):
                    continue
                bucket_id = bucket_id.strip("'\"")
                bucket["id"] = special_chars.sub(r"\\\1", bucket_id)

        return result

    def list_tags(self):
        """
        获取告警标签列表
        :return:
        [
            {
                "id": "device_name",
                "name": "device_name",
                "count": 1234,
            }
        ]
        """
        search_object = self.get_search_object()
        search_object = self.add_conditions(search_object)
        search_object = self.add_query_string(search_object)

        # tags_count = defaultdict(int)
        # tags_name = {}
        #
        # for hit in search_object.source(fields=["event.tags", "dimensions"]).scan():
        #     hit_dict = hit.to_dict()
        #     for dimension in hit_dict.get("dimensions", []):
        #         if not dimension["key"].startswith("tags."):
        #             continue
        #         key = dimension["key"][len("tags.") :]
        #         if key != dimension.get("display_key"):
        #             tags_name[key] = dimension["display_key"]
        #
        #     for tag in hit_dict.get("event", {}).get("tags", []):
        #         tags_count[tag["key"]] += 1
        #
        # result = [
        #     {"id": f"tags.{key}", "name": tags_name.get(key, key), "count": value}
        #     for key, value in tags_count.items()
        #     if key not in IGNORED_TAGS
        # ]
        # result.sort(key=lambda item: item["count"], reverse=True)

        search_object.aggs.bucket("tags", "nested", path="event.tags").bucket(
            "key", "terms", field="event.tags.key", size=1000
        )
        search_result = search_object[:0].execute()

        result = []
        if search_result.aggs:
            result = [
                {
                    "id": f"tags.{bucket.key}",
                    "name": bucket.key,
                    "count": bucket.doc_count,
                }
                for bucket in search_result.aggs.tags.key.buckets
                if bucket.key not in IGNORED_TAGS
            ]

        return result
