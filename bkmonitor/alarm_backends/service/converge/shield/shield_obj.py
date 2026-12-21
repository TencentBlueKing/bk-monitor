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
import logging
from datetime import datetime

import arrow
from django.conf import settings
from django.utils import timezone
from django.utils.translation import gettext as _

from alarm_backends.core.cache.cmdb.dynamic_group import DynamicGroupManager
from alarm_backends.core.cache.key import NOTICE_SHIELD_KEY_LOCK
from alarm_backends.core.context.utils import get_business_roles
from alarm_backends.core.control.strategy import Strategy
from alarm_backends.service.converge.shield.display_manager import DisplayManager
from alarm_backends.service.converge.shield.window import business_timezone, matching_window
from alarm_backends.service.converge.shield_conditions import (
    DIMENSION_CONDITION_CLASSES,
    PROMQL_EXPRESSION_DIMENSION,
)
from bkmonitor.documents.alert import AlertDocument
from bkmonitor.utils import time_tools
from bkmonitor.utils.range import (
    CONDITION_CLASS_MAP,
    TIME_MATCH_CLASS_MAP,
    load_field_instance,
)
from bkmonitor.utils.range.conditions import AndCondition, Condition, EqualCondition, OrCondition
from bkmonitor.utils.range.period import TimeMatch, TimeMatchByMonth, TimeMatchBySingle, TimeMatchByWeek
from bkmonitor.utils.send import Sender
from bkmonitor.utils.sms import format_sms_time, get_sms_template_mode
from bkmonitor.utils.tenant import bk_biz_id_to_bk_tenant_id
from constants.shield import ScopeType, ShieldCategory
from core.errors.alarm_backends import StrategyNotFound

logger = logging.getLogger("fta_action")


class _NeverMatchCondition(Condition):
    """永不命中的占位条件。

    用于 dimension_condition 解析失败时兜底（fail-close）：所在 AND 组整体不命中，
    确保解析失败不会让屏蔽范围被动扩大（过度屏蔽导致漏告警，比屏蔽不生效更危险）。
    """

    def is_match(self, data):
        return False


class ShieldObj:
    """
    每条屏蔽配置对应的obj
    """

    def __init__(self, config):
        self.config = config
        self.id = config["id"]

        self.dimension_check = None
        self.time_check = None
        self.notice_lock_key = NOTICE_SHIELD_KEY_LOCK.get_key(shield_id=self.config["id"])
        self.display_manager = DisplayManager()
        self._parse_dimension_config()
        self._parse_cycle_config()

    @property
    def is_dimension_scope(self):
        return self.config["category"] == ShieldCategory.DIMENSION

    def _parse_cycle_config(self):
        """
         将config_list转成datetime_config_list 避免重复转换
        :return: list
        """
        cycle_config = self.config.get("cycle_config")

        begin_time = TimeMatch.convert_datetime_to_arrow(self.config.get("begin_time"))
        end_time = TimeMatch.convert_datetime_to_arrow(self.config.get("end_time"))

        # 1.拿到时间屏蔽的类型, 如果cycle是{}，则shield_type是-1
        shield_type = int(cycle_config.get("type", "-1"))
        time_match_class = TIME_MATCH_CLASS_MAP.get(shield_type, TimeMatchBySingle)
        self.time_check = time_match_class(cycle_config, begin_time, end_time)

    def _parse_dimension_conditions(self, clean_dimension):
        """
        根据维度信息配置屏蔽条件
        :param clean_dimension:
        :return:
        """
        dimension_conditions = clean_dimension.pop("dimension_conditions", [])
        or_condition = OrCondition()
        and_condition = AndCondition()
        for condition in dimension_conditions:
            if not isinstance(condition, dict):
                logger.error(
                    "shield(%s) invalid dimension_condition(%s), treat as never-match",
                    self.id,
                    condition,
                )
                and_condition.add(_NeverMatchCondition())
                continue
            # 分组边界仅由 condition 声明的 and/or 关系决定，与解析成败无关，保证解析失败时分组结构不漂移
            if condition.get("condition") == "or" and and_condition.conditions:
                or_condition.add(and_condition)
                and_condition = AndCondition()
            try:
                field = load_field_instance(condition["key"], condition["value"])
                condition_class = CONDITION_CLASS_MAP.get(condition.get("method"), EqualCondition)
                and_condition.add(condition_class(field))
            except Exception as e:
                # 解析失败的条件替换为永不命中的占位条件（fail-close）：
                # 所在 AND 组整体不命中，避免条件被静默丢弃后屏蔽范围被动扩大（过度屏蔽导致漏告警）
                logger.error(
                    "shield(%s) parse dimension_condition(%s) failed: %s, treat as never-match",
                    self.id,
                    condition,
                    e,
                )
                and_condition.add(_NeverMatchCondition())
        if and_condition.conditions:
            or_condition.add(and_condition)
        if or_condition.conditions:
            self.dimension_check.add(or_condition)

    def _parse_dimension_config(self):
        """
        将config_list转成condition_list 避免重复转换
        :return: list[condition]
        """

        self.dimension_check = AndCondition()

        clean_dimension = self._clean_dimension()
        if self.is_dimension_scope:
            # 如果是按维度屏蔽，直接获取维度信息
            self._parse_dimension_conditions(clean_dimension)
            return
        if self.config["category"] == ShieldCategory.STRATEGY:
            # 如果是按策略屏蔽，需要获取维度信息进行屏蔽配置之后，还需要额外添加一层屏蔽配置
            self._parse_dimension_conditions(clean_dimension)

            # 如果是按照节点进行屏蔽，则需要判断是否是按照业务屏蔽的
            if self.config["scope_type"] == ScopeType.NODE:
                bk_topo_node = clean_dimension.pop("bk_topo_node", [])
                if not (len(bk_topo_node) == 1 and bk_topo_node[0]["bk_obj_id"] == ScopeType.BIZ):
                    clean_dimension["bk_topo_node"] = bk_topo_node

        if self.config["category"] == ShieldCategory.SCOPE:
            # 范围屏蔽支持维度过滤条件（如 regex/nregex），进一步筛选目标范围内的匹配维度
            self._parse_dimension_conditions(clean_dimension)

        if self.config["category"] in (ShieldCategory.ALERT, ShieldCategory.EVENT):
            # 告警屏蔽（含移动端 EVENT 类型映射）支持维度过滤条件
            has_dimension_conditions = bool(clean_dimension.get("dimension_conditions"))
            self._parse_dimension_conditions(clean_dimension)
            # 存量快捷告警屏蔽曾把全量原始维度与 dimension_conditions 一并写入。
            # 匹配时这些等值 key 会 AND 掉 conditions 的范围；部署后按 conditions 归一化。
            # PC 批量快捷屏蔽无 conditions，不会进入此分支。
            if self.config.get("is_quick") and has_dimension_conditions:
                for key in list(clean_dimension.keys()):
                    if key not in {"strategy_id", "level"}:
                        clean_dimension.pop(key)

        # 解析动态分组配置
        if self.config["scope_type"] == ScopeType.DYNAMIC_GROUP:
            dynamic_group_ids = set()
            for dg in clean_dimension.pop("dynamic_group", []):
                dynamic_group_ids.add(dg["dynamic_group_id"])
            dynamic_group_ids = list(dynamic_group_ids)

            # 查询动态分组所属的主机
            dynamic_groups = []
            if dynamic_group_ids:
                bk_tenant_id = bk_biz_id_to_bk_tenant_id(self.config["bk_biz_id"])
                dynamic_groups = list(
                    DynamicGroupManager.mget(bk_tenant_id=bk_tenant_id, dynamic_group_ids=dynamic_group_ids).values()
                )

            bk_host_ids: set = {0}
            for dynamic_group in dynamic_groups:
                if dynamic_group.get("bk_obj_id") == "host":
                    bk_host_ids.update(dynamic_group["bk_inst_ids"])
            # 动态分组所属的主机为空，则表示屏蔽规则失效，依然需要将bk_host_id: [0] 设置到待匹配维度中
            clean_dimension["bk_host_id"] = list(bk_host_ids)

        for k, v in list(clean_dimension.items()):
            field = load_field_instance(k, v)
            condition_class = DIMENSION_CONDITION_CLASSES.get(k, EqualCondition)
            self.dimension_check.add(condition_class(field))

    def _clean_dimension(self):
        """
        对配置中的维度进行初始化，删除下划线开头的，包含all的等
        :return:
        """

        def is_contains_00(para):
            """
            判断是否包含00
            :param : str|list
            :return: bool
            """
            if isinstance(para, str):
                return "00" == para
            elif isinstance(para, list):
                return "00" in para
            return False

        def is_start_with__(parm):
            """
            判断key是否以“_”开头
            :param parm:str
            :return: bool
            """
            if isinstance(parm, str):
                return parm[0] == "_"
            return False

        def is_contains_all(parm):
            """
            判断当key等于category是value是否是all
            :param parm: dict
            :return: bool
            """
            category = parm.get("category")
            if isinstance(category, str):
                return category == "all"
            elif isinstance(category, list):
                return "all" in category
            return False

        del_key = []

        dimension = copy.deepcopy(self.config.get("dimension_config"))

        # 1. 找出 key为category且value为all的维度
        if is_contains_all(dimension):
            del_key.append("category")

        for key, value in list(dimension.items()):
            # 2. 找出value包含00的维度
            # 3. 找出key以下划线打头的维度
            if is_contains_00(value) or is_start_with__(key):
                del_key.append(key)

        # 4. 删除1-3中找出的无效维度配置
        for k in del_key:
            dimension.pop(k)
        return dimension

    def is_match(self, alarm):
        """
        判断时间和维度是否都匹配
        :param alarm: 告警事件
        :rtype Event
        :return: true|false
        """

        source_time = arrow.now()
        dimension = copy.deepcopy(alarm.origin_alarm["data"]["dimensions"])
        dimension["strategy_id"] = alarm.strategy_id
        dimension["level"] = alarm.level
        dimension["metric_id"] = alarm.origin_config["item_list"][0]["metric_id"]

        if "bk_target_ip" in dimension and "ip" not in dimension:
            dimension["ip"] = dimension["bk_target_ip"]

        if "bk_target_cloud_id" in dimension and "bk_cloud_id" not in dimension:
            dimension["bk_cloud_id"] = dimension["bk_target_cloud_id"]

        return self.time_check.is_match(source_time) and self.dimension_check.is_match(dimension)

    def get_now_datetime(self):
        """
        获取当前时间
        """
        return arrow.now()

    def can_send_start_notice(self):
        """
        检查是否满足发送开始通知条件
        """
        if not self.config.get("notice_config"):
            return False
        notice_time = self.config["notice_config"]["notice_time"]

        # 判断依据：x 分钟后在屏蔽范围
        begin_time = self.get_now_datetime()
        end_time = begin_time.replace(minutes=notice_time)
        is_time_match = self.time_check.is_match(end_time)
        self._sms_start_notice_probe = end_time

        if not is_time_match:
            # 未到发送时间，忽略
            return False

        # 查询是否已经发送过

        lock = NOTICE_SHIELD_KEY_LOCK.client.get(self.notice_lock_key)
        if lock:
            # 如果已经有锁，说明已经发送过则则只更新key过期时间
            NOTICE_SHIELD_KEY_LOCK.expire(shield_id=self.config["id"])
            return False
        return True

    def can_send_end_notice(self):
        """
        检查是否满足发送结束通知条件
        """
        if not self.config.get("notice_config"):
            return False
        notice_time = self.config["notice_config"]["notice_time"]

        # 判断依据：x 分钟后不在屏蔽范围
        begin_time = self.get_now_datetime()
        end_time = begin_time.replace(minutes=notice_time + 1)
        is_time_match = not self.time_check.is_match(end_time)
        self._sms_end_notice_probe = end_time.replace(minutes=-1)

        if not is_time_match:
            # 未到发送时间，忽略
            return False

        lock = NOTICE_SHIELD_KEY_LOCK.client.get(self.notice_lock_key)
        if not lock:
            # 如果没有锁，则无需发送结束通知
            return False

        # 有锁，则说明屏蔽已经在发生，可以发送结束通知
        return True

    def check_and_send_notice(self):
        """
        检查是否满足屏蔽通知条件，若满足则发送
        """
        start_notice_sent_result = None
        end_notice_sent_result = None
        if self.can_send_start_notice():
            # 满足可以进行屏蔽开始通知的时间
            NOTICE_SHIELD_KEY_LOCK.client.set(self.notice_lock_key, "__lock__", NOTICE_SHIELD_KEY_LOCK.ttl)
            start_notice_sent_result = self.send_notice("start")

        if self.can_send_end_notice():
            # 满足可以进行屏蔽结束通知的时间
            NOTICE_SHIELD_KEY_LOCK.client.delete(self.notice_lock_key)
            end_notice_sent_result = self.send_notice("end")

        return start_notice_sent_result, end_notice_sent_result

    def send_notice(self, notice_type):
        """
        发送通知
        :param notice_type: 通知类型，start 或 end
        """
        if not self.config.get("notice_config"):
            return {}

        # 解析通知人员
        notice_receivers = self.parse_notice_receivers()
        if not notice_receivers:
            return {}

        # 获取通知模板上下文
        notice_ways = self.config["notice_config"]["notice_way"]
        sms_template_mode = get_sms_template_mode() if "sms" in notice_ways else "legacy"
        context = self.get_notice_context(notice_type, include_standard_sms=sms_template_mode == "standard")

        all_notice_result = {}

        for notice_way in self.config["notice_config"]["notice_way"]:
            sender = Sender(
                bk_tenant_id=bk_biz_id_to_bk_tenant_id(self.config["bk_biz_id"]),
                title_template_path=f"notice/shield/{notice_way}_title.jinja",
                content_template_path=f"notice/shield/{notice_way}_content.jinja",
                context=context,
                sms_template_mode=sms_template_mode,
            )
            logger.debug(
                "[屏蔽通知] shield({}) 通知方式：{}, 内容：{}".format(self.config["id"], notice_way, sender.content)
            )
            notice_result = sender.send(notice_way, notice_receivers)
            all_notice_result[notice_way] = notice_result

        return all_notice_result

    def parse_notice_receivers(self):
        if not self.config.get("notice_config"):
            return []
        business_roles = get_business_roles(self.config["bk_biz_id"])
        receivers = []
        receivers_set = set()
        for notice_receiver in self.config["notice_config"]["notice_receiver"]:
            receiver_type, receiver_name = notice_receiver.split("#")
            if receiver_type == "user":
                receivers.append(receiver_name)
            else:
                receivers.extend(business_roles.get(receiver_name, []))

        # 去重
        actual_receivers = []
        for name in receivers:
            if name not in receivers_set:
                receivers_set.add(name)
                actual_receivers.append(name)

        return actual_receivers

    def get_notice_context(self, notice_type, include_standard_sms=False):
        """
        获取屏蔽通知上下文
        :param notice_type:
        :return:
        """
        if notice_type == "start":
            notice_type_desc = _("开始")
            start_time = self.config["begin_time"]
        else:
            notice_type_desc = _("结束")
            start_time = self.config["end_time"]

        context = {
            "notice_type": notice_type_desc,
            "shield_id": self.config["id"],
            # TODO: 开始时间需要带上日期，需要计算出最近一次的屏蔽时间
            "start_time": time_tools.utc2biz_str(start_time, _format="%H:%M"),
            "category_name": self.display_manager.get_category_name(self.config),
            "cycle_duration": self.display_manager.get_cycle_duration(self.config),
            "shield_content": self.display_manager.get_shield_content(self.config),
            "description": self.config["description"],
        }
        if include_standard_sms:
            try:
                context["sms_event_time_formatted"] = format_sms_time(
                    self._get_sms_notice_boundary(notice_type),
                    tz=business_timezone(self.config["bk_biz_id"]),
                    language=settings.DEFAULT_LOCALE,
                )
            except Exception:
                logger.warning("failed to resolve shield SMS event time", exc_info=True)
                context["sms_event_time_formatted"] = format_sms_time(None, language=settings.DEFAULT_LOCALE)

        return context

    def _get_sms_notice_boundary(self, notice_type):
        """Resolve the window from the probe used by the existing notice decision."""
        probe = getattr(self, f"_sms_{notice_type}_notice_probe", None)
        if probe is None or not self.time_check.is_match(probe):
            return None

        if self.config.get("end_policy") != "close" and isinstance(
            self.time_check, (TimeMatchByWeek, TimeMatchByMonth)
        ):
            system_offset = datetime.fromtimestamp(probe.timestamp).astimezone().utcoffset()
            current_offset = timezone.localtime(probe.datetime).utcoffset()
            if system_offset != current_offset:
                # The matcher combines the system calendar with Django's current wall clock.
                return None

        window = matching_window(self.time_check, probe)
        if window is None:
            return None
        return window[0 if notice_type == "start" else 1]


class AlertShieldObj(ShieldObj):
    def __init__(self, config, business_timezone_name=None):
        self.business_timezone_name = business_timezone_name
        super().__init__(config)

    def _parse_cycle_config(self):
        if self.config.get("end_policy") != "close":
            return super()._parse_cycle_config()
        from django.utils import timezone

        from alarm_backends.service.converge.shield.window import business_timezone, close_time_matcher

        if not getattr(self, "business_timezone_name", None):
            self.business_timezone_name = business_timezone(self.config.get("bk_biz_id"))
        with timezone.override(self.business_timezone_name):
            self.time_check = close_time_matcher(
                self.config["cycle_config"], self.config["begin_time"], self.config["end_time"]
            )

    # 类级别的缓存，用于存储告警维度信息
    _alert_dimension_cache = {}

    @classmethod
    def _get_cached_alert_dimension(cls, alert: AlertDocument):
        """获取缓存的告警维度信息，避免重复计算

        :param alert: 告警文档对象
        :return: 告警维度字典
        """
        cache_key = f"{alert.id}_{alert.strategy_id}"

        if cache_key in cls._alert_dimension_cache:
            return cls._alert_dimension_cache[cache_key]

        # 计算告警维度
        dimension = cls._calculate_alert_dimension(alert)

        # 缓存结果，限制缓存大小避免内存泄漏
        if len(cls._alert_dimension_cache) > 1000:
            # 简单的缓存清理策略：删除最旧的一半缓存
            keys_to_remove = list(cls._alert_dimension_cache.keys())[:500]
            for key in keys_to_remove:
                cls._alert_dimension_cache.pop(key, None)

        cls._alert_dimension_cache[cache_key] = dimension
        return dimension

    @staticmethod
    def _calculate_alert_dimension(alert: AlertDocument):
        """计算告警维度信息

        :param alert: 告警文档对象
        :return: 告警维度字典
        """
        dimension = {}
        try:
            # 检查 origin_alarm 是否为空，避免重复的异常日志
            if alert.origin_alarm and alert.origin_alarm.get("data"):
                dimension = copy.deepcopy(alert.origin_alarm["data"]["dimensions"])
        except (TypeError, KeyError):
            # 有可能第三方告警没有维度信息
            pass
        except BaseException as error:
            logger.exception("get origin alarm dimensions of alert(%s) error, %s", alert.id, str(error))

        alert_dimensions = [d.to_dict() for d in alert.dimensions]
        dimension.update({d["key"]: d.get("value", "") for d in alert_dimensions})
        dimension["strategy_id"] = alert.strategy_id
        dimension["level"] = alert.severity
        dimension["bk_topo_node"] = dimension.get("bk_topo_node") or [
            node for node in alert.event_document.bk_topo_node
        ]
        dimension["bk_host_id"] = dimension.get("bk_host_id") or alert.event_document.bk_host_id
        dimension["bk_biz_id"] = alert.event_document.bk_biz_id
        metric_ids = []
        promql_expressions = []

        if alert.strategy_id:
            # 需要判断当前的alert是否有策略ID
            strategy = Strategy(alert.strategy_id, default_config=alert.strategy)
            # 策略缓存获取不到，则无法后续判定，此时 直接抛出异常
            if not strategy.config:
                raise StrategyNotFound(key=alert.strategy_id)

            for query_config in strategy.config["items"][0]["query_configs"]:
                metric_ids.append(query_config["metric_id"])

                # PromQL 策略的 metric_id 受 QueryConfig.metric_id 字段长度（128）限制，超长时被
                # 截断成 promql[:125] + "..."，指标名可能整个落在截断之外。未截断的表达式存在
                # config JSONField 中，无长度限制，单独放一个维度键供按指标屏蔽匹配使用。
                promql = query_config.get("promql")
                if promql:
                    promql_expressions.append(promql)

        dimension["metric_id"] = metric_ids
        dimension[PROMQL_EXPRESSION_DIMENSION] = promql_expressions

        if "tags.bk_target_ip" in dimension and "ip" not in dimension:
            dimension["ip"] = dimension["tags.bk_target_ip"]

        if "bk_target_ip" not in dimension and "ip" in dimension:
            dimension["bk_target_ip"] = dimension["ip"]

        if "tags.bk_target_cloud_id" in dimension and "bk_cloud_id" not in dimension:
            dimension["bk_cloud_id"] = dimension["tags.bk_target_cloud_id"]

        if "bk_target_cloud_id" not in dimension and "bk_cloud_id" in dimension:
            dimension["bk_target_cloud_id"] = dimension["bk_cloud_id"]

        if "tags.bk_target_service_instance_id" in dimension and "service_instance_id" not in dimension:
            dimension["service_instance_id"] = dimension["tags.bk_target_service_instance_id"]

        if "bk_service_instance_id" in dimension and "service_instance_id" not in dimension:
            dimension["service_instance_id"] = dimension["bk_service_instance_id"]

        if "bk_target_service_instance_id" not in dimension and "service_instance_id" in dimension:
            dimension["bk_target_service_instance_id"] = dimension["service_instance_id"]

        if "bk_service_instance_id" not in dimension and "service_instance_id" in dimension:
            dimension["bk_service_instance_id"] = dimension["service_instance_id"]

        new_dimensions = {}
        tag_prefix = "tags."
        for key, value in dimension.items():
            new_dimensions[key] = value
            if key.startswith(tag_prefix) and key[len(tag_prefix) :] not in dimension:
                # 将带tags前缀的维度转换为不带前缀，扩大搜索维度  (tags.device_name => device_name)
                new_dimensions[key[len(tag_prefix) :]] = value
        return new_dimensions

    def get_dimension(self, alert: AlertDocument):
        """获取告警维度信息（使用缓存优化）

        :param alert: 告警文档对象
        :return: 告警维度字典
        """
        return self._get_cached_alert_dimension(alert)

    def is_match(self, alert: AlertDocument, source_time=None):
        source_time = source_time or arrow.now()
        if self.config.get("end_policy") == "close":
            from django.utils import timezone

            from alarm_backends.service.converge.shield.window import business_timezone, matching_window

            with timezone.override(
                getattr(self, "business_timezone_name", None) or business_timezone(self.config.get("bk_biz_id"))
            ):
                window = matching_window(self.time_check, source_time)
            if not window or not window[0] <= alert.begin_time <= window[1]:
                return False
        elif not self.time_check.is_match(source_time):
            return False
        return self.dimension_check.is_match(self.get_dimension(alert))
