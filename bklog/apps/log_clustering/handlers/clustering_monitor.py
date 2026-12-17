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

import copy
from functools import cached_property

from django.db.transaction import atomic
from django.utils.translation import gettext as _

from apps.api import MonitorApi
from apps.exceptions import ApiResultError, ValidationError
from apps.feature_toggle.handlers.toggle import FeatureToggleObject
from apps.feature_toggle.plugins.constants import BKDATA_CLUSTERING_TOGGLE, NEW_CLASS_ALERT_NEW_SERIES
from apps.log_clustering.constants import (
    AGG_DIMENSION_NORMAL,
    ALARM_INTERVAL_CLUSTERING,
    CLUSTERED_LOG_AGG_CONDITION,
    DEFAULT_AGG_INTERVAL,
    DEFAULT_AGG_METHOD,
    DEFAULT_ALGORITHMS,
    DEFAULT_DATA_SOURCE_LABEL,
    DEFAULT_DATA_SOURCE_LABEL_BKDATA,
    DEFAULT_DATA_TYPE_LABEL,
    DEFAULT_DATA_TYPE_LABEL_BKDATA,
    DEFAULT_EXPRESSION,
    DEFAULT_LABEL,
    DEFAULT_METRIC_CLUSTERING,
    DEFAULT_NO_DATA_CONFIG,
    DEFAULT_NOTICE_WAY,
    DEFAULT_PATTERN_MONITOR_MSG,
    DEFAULT_SCENARIO,
    DEFAULT_TIME_FIELD,
    DETECTS,
    ITEM_NAME_CLUSTERING,
    ITEM_NAME_NEW_CLASS,
    LEGACY_NEW_CLASS_AGG_CONDITION,
    LEGACY_NEW_CLASS_AGG_DIMENSION,
    NEW_SERIES_ALGORITHM_TYPE,
    NEW_SERIES_NOTICE_TEMPLATE,
    NEW_SERIES_THRESHOLD_CONFIG_KEY,
    PATTERN_MONITOR_MSG_BY_SWITCH,
    QUIX_AGG_DIMENSION_NORMAL,
    QUIX_CLUSTERED_LOG_AGG_CONDITION,
    SIGNATURE_FIELD,
    TRIGGER_CONFIG,
    StrategiesType,
)
from apps.log_clustering.exceptions import (
    ClusteringIndexSetNotExistException,
    ClusteringOwnersNotExistException,
)
from apps.log_clustering.models import (
    ClusteringConfig,
    ClusteringRemark,
    LogClusteringOperation,
    LogClusteringRuntime,
    SignatureStrategySettings,
)
from apps.log_clustering.utils.monitor import MonitorUtils
from apps.log_clustering.utils.pattern import is_remark_group_inherit_allowed
from apps.log_search.models import LogIndexSet
from apps.utils.log import logger
from apps.utils.time_handler import DAY


class ClusteringMonitorHandler:
    def __init__(self, index_set_id):
        self.index_set_id = index_set_id
        self.index_set = LogIndexSet.objects.filter(index_set_id=self.index_set_id).first()
        if not self.index_set:
            raise ClusteringIndexSetNotExistException(
                ClusteringIndexSetNotExistException.MESSAGE.format(index_set_id=self.index_set_id)
            )
        self.log_index_set_data, *_ = self.index_set.indexes
        self.clustering_config = ClusteringConfig.get_by_index_set_id(index_set_id=self.index_set_id)
        self.bk_biz_id = (
            self.clustering_config.bk_biz_id
            if not self.clustering_config.related_space_pre_bk_biz_id
            else self.clustering_config.related_space_pre_bk_biz_id
        )
        self.conf = FeatureToggleObject.toggle(BKDATA_CLUSTERING_TOGGLE).feature_config

    @cached_property
    def is_quix(self):
        """小型化聚类的告警以 signature 为签名字段，旧聚类沿用 __dist_05。"""
        return LogClusteringRuntime.objects.filter(index_set_id=self.index_set_id).exists()

    def _build_log_search_query_config(self, agg_dimension, agg_condition):
        """构造日志聚类告警共用的日志检索数据源配置。"""
        return {
            "data_source_label": DEFAULT_DATA_SOURCE_LABEL,
            "data_type_label": DEFAULT_DATA_TYPE_LABEL,
            "alias": DEFAULT_EXPRESSION,
            "agg_interval": self.conf.get("agg_interval", DEFAULT_AGG_INTERVAL),
            "agg_dimension": agg_dimension,
            "agg_condition": agg_condition,
            "metric_id": f"bk_log_search.index_set.{self.index_set_id}",
            "index_set_id": self.index_set_id,
            "result_table_id": self.log_index_set_data["result_table_id"],
            "query_string": "*",
            "functions": [],
            "time_field": DEFAULT_TIME_FIELD,
        }

    def is_new_class_new_series_enabled(self):
        """新类告警 NewSeries 灰度开关；未配置时默认开启。"""
        return FeatureToggleObject.switch(
            NEW_CLASS_ALERT_NEW_SERIES,
            biz_id=self.clustering_config.bk_biz_id,
            default=True,
        )

    def is_legacy_new_class_strategy(self):
        """存量 IntelligentDetect 策略或灰度关闭时继续使用旧链路。"""
        if self.clustering_config.new_cls_strategy_output or self.clustering_config.new_cls_pattern_rt:
            return True
        flow_config = self.clustering_config.log_count_aggregation_flow or {}
        # 没有 BKData 日志数量聚合流时旧链路无结果表可用，固定使用 NewSeries。
        if flow_config.get("include_agg") is False or not flow_config.get("agg"):
            return False
        return not self.is_new_class_new_series_enabled()

    @atomic
    def save_legacy_new_cls_clustering_strategy(
        self,
        pattern_level="",
        table_id=None,
        metric="",
        params=None,
    ):
        """保存新类告警策略"""
        params = params or {}
        label_index_set_id = self.clustering_config.new_cls_index_set_id or self.index_set_id

        labels = DEFAULT_LABEL.copy()
        labels += [f"LogClustering/Count/{label_index_set_id}"]

        name = _("{} - 日志新类异常告警").format(self.index_set.index_set_name)
        args = {
            "$model_file_id": self.clustering_config.model_output_rt,  # 预测节点输出
            "$new_class_interval": params.get("interval", 30),
            "$new_class_alert_th": params.get("threshold", 1),
        }
        items = [
            {
                "name": ITEM_NAME_CLUSTERING,
                "no_data_config": DEFAULT_NO_DATA_CONFIG,
                "target": [],
                "expression": DEFAULT_EXPRESSION,
                "functions": [],
                "origin_sql": "",
                "query_configs": [
                    {
                        "data_source_label": DEFAULT_DATA_SOURCE_LABEL_BKDATA,
                        "data_type_label": DEFAULT_DATA_TYPE_LABEL_BKDATA,
                        "alias": DEFAULT_EXPRESSION,
                        "result_table_id": table_id,
                        "agg_method": DEFAULT_AGG_METHOD,
                        "agg_interval": self.conf.get("agg_interval", 60),
                        "agg_dimension": LEGACY_NEW_CLASS_AGG_DIMENSION,
                        "agg_condition": LEGACY_NEW_CLASS_AGG_CONDITION,
                        "metric_field": metric,
                        "unit": "",
                        "metric_id": f"bk_data.{table_id}.{metric}",
                        "index_set_id": "",
                        "query_string": "*",
                        "custom_event_name": "log_count",
                        "functions": [],
                        "time_field": "dtEventTimeStamp",
                        "bkmonitor_strategy_id": "log_count",
                        "alert_name": "log_count",
                    }
                ],
                "algorithms": [
                    {
                        "level": params.get("level", 2),
                        "type": "IntelligentDetect",
                        "config": {
                            "plan_id": self.conf.get("algorithm_plan_id"),
                            "visual_type": "score",
                            "args": args,
                        },
                        "unit_prefix": "",
                    }
                ],
            }
        ]

        notice = self.get_notice(
            label_index_set_id=label_index_set_id,
            user_groups=params.get("user_groups"),
        )
        request_params = {
            "type": "monitor",
            "bk_biz_id": self.bk_biz_id,
            "scenario": DEFAULT_SCENARIO,
            "name": name,
            "labels": labels,
            "is_enabled": True,
            "items": items,
            "detects": DETECTS,
            "actions": [],
            "notice": notice,
        }

        strategy_id = self.save_strategy_infos(
            strategy_type=StrategiesType.NEW_CLS_strategy,
            pattern_level=pattern_level,
            request_params=request_params,
            table_id=table_id,
        )

        return {"strategy_id": strategy_id, "label_name": labels}

    @atomic
    def save_new_cls_clustering_strategy(self, pattern_level="", params=None):
        """保存基于 NewSeries 的新类告警策略。"""
        params = params or {}
        label_index_set_id = self.clustering_config.new_cls_index_set_id or self.index_set_id
        level = params.get("level", 2)
        detect_range = params.get("interval", 30) * DAY
        # BKLOG 对外语义是日志数 >= threshold，NewSeries 检测器使用严格大于判断。
        new_class_threshold = params.get("threshold", 1) - 1
        agg_dimension = [SIGNATURE_FIELD, *(self.clustering_config.group_fields or [])]

        labels = DEFAULT_LABEL.copy()
        labels += [f"LogClustering/Count/{label_index_set_id}"]

        name = _("{} - 日志新类异常告警").format(self.index_set.index_set_name)
        new_series_algorithm_config = {
            "detect_range": detect_range,
            NEW_SERIES_THRESHOLD_CONFIG_KEY: new_class_threshold,
        }

        items = [
            {
                "name": ITEM_NAME_NEW_CLASS,
                "no_data_config": {**DEFAULT_NO_DATA_CONFIG, "level": level},
                "target": [],
                "expression": DEFAULT_EXPRESSION,
                "functions": [],
                "origin_sql": "",
                "metric_type": "log",
                "query_configs": [
                    self._build_log_search_query_config(
                        agg_dimension=agg_dimension,
                        agg_condition=QUIX_CLUSTERED_LOG_AGG_CONDITION if self.is_quix else CLUSTERED_LOG_AGG_CONDITION,
                    )
                ],
                "algorithms": [
                    {
                        "level": level,
                        "type": NEW_SERIES_ALGORITHM_TYPE,
                        "config": new_series_algorithm_config,
                        "unit_prefix": "",
                    }
                ],
            }
        ]

        notice = self.get_notice(
            label_index_set_id=label_index_set_id,
            user_groups=params.get("user_groups"),
            message_template=NEW_SERIES_NOTICE_TEMPLATE,
        )
        request_params = {
            "type": "monitor",
            "bk_biz_id": self.bk_biz_id,
            "scenario": DEFAULT_SCENARIO,
            "name": name,
            "labels": labels,
            "is_enabled": True,
            "items": items,
            "detects": [{**DETECTS[0], "level": level}],
            "actions": [],
            "notice": notice,
        }

        if not self.is_quix:
            # 旧聚类 NewSeries 的 signature 维度依赖聚类结果表读别名，保存策略前确保路由已同步；
            # 小型化的聚类路由由开启流程注册。
            from apps.log_clustering.handlers.dataflow.dataflow_handler import DataFlowHandler

            DataFlowHandler.sync_clustered_route(index_set_id=self.index_set_id, raise_exception=True)
        strategy_id = self.save_strategy_infos(
            strategy_type=StrategiesType.NEW_CLS_strategy,
            pattern_level=pattern_level,
            request_params=request_params,
        )
        return {"strategy_id": strategy_id, "label_name": labels}

    @atomic
    def save_normal_clustering_strategy(
        self,
        pattern_level="",
        params=None,
    ):
        """保存数量突增告警策略"""
        params = params or {}
        label_index_set_id = self.clustering_config.new_cls_index_set_id or self.index_set_id

        labels = DEFAULT_LABEL.copy()
        labels += [f"LogClustering/Count/{label_index_set_id}"]
        name = f"{self.index_set.index_set_name} - 日志数量突增异常告警"
        agg_dimension = QUIX_AGG_DIMENSION_NORMAL if self.is_quix else AGG_DIMENSION_NORMAL
        args = {
            "$alert_down": "1",
            "$sensitivity": params.get("sensitivity", 5),
            "$alert_upward": "1",
            "$alert_slight_shake": "0",
        }
        items = [
            {
                "name": f"COUNT({self.index_set.index_set_name})",
                "no_data_config": DEFAULT_NO_DATA_CONFIG,
                "target": [],
                "expression": DEFAULT_EXPRESSION,
                "functions": [],
                "origin_sql": "",
                "metric_type": "log",
                "query_configs": [
                    self._build_log_search_query_config(
                        agg_dimension=agg_dimension,
                        agg_condition=QUIX_CLUSTERED_LOG_AGG_CONDITION if self.is_quix else CLUSTERED_LOG_AGG_CONDITION,
                    )
                ],
                "algorithms": [
                    {
                        "level": params.get("level", 2),
                        "type": "IntelligentDetect",
                        "config": {
                            "plan_id": self.conf.get("normal_plan_id"),
                            "visual_type": "none",
                            "args": args,
                        },
                        "unit_prefix": "",
                    }
                ],
            }
        ]

        notice = self.get_notice(
            label_index_set_id=label_index_set_id,
            user_groups=params.get("user_groups"),
            dimensions=agg_dimension,
        )

        request_params = {
            "type": "monitor",
            "bk_biz_id": self.bk_biz_id,
            "scenario": DEFAULT_SCENARIO,
            "name": name,
            "labels": labels,
            "is_enabled": True,
            "items": items,
            "detects": DETECTS,
            "actions": [],
            "notice": notice,
        }
        strategy_id = self.save_strategy_infos(
            strategy_type=StrategiesType.NORMAL_STRATEGY,
            pattern_level=pattern_level,
            request_params=request_params,
        )

        return {"strategy_id": strategy_id, "label_name": labels}

    def get_notice(
        self, label_index_set_id, user_groups, dimensions=None, message_template=DEFAULT_PATTERN_MONITOR_MSG
    ):
        if not user_groups:
            # 没配置告警组的就创建一个默认的
            user_groups = [
                MonitorUtils.get_or_create_notice_group(
                    log_index_set_id=label_index_set_id,
                    bk_biz_id=self.bk_biz_id,
                )
            ]
        dimensions = dimensions or []
        anomaly_template = message_template.replace("__clustering_field__", self.clustering_config.clustering_fields)
        notice = {
            "config_id": 0,
            "user_groups": user_groups,
            "signal": ["abnormal"],
            "options": {
                "converge_config": {"need_biz_converge": True},
                "exclude_notice_ways": {"recovered": [], "closed": [], "ack": []},
                "noise_reduce_config": {"is_enabled": False, "count": 10, "dimensions": dimensions},
                "upgrade_config": {"is_enabled": False, "user_groups": []},
                "assign_mode": ["by_rule", "only_notice"],
                "chart_image_enabled": False,
            },
            "config": {
                "interval_notify_mode": "standard",
                "notify_interval": ALARM_INTERVAL_CLUSTERING,
                "template": [
                    {
                        "signal": "abnormal",
                        "message_tmpl": anomaly_template,
                        "title_tmpl": "{{business.bk_biz_name}} - {{alarm.name}}{{alarm.display_type}}",
                    }
                ],
            },
        }
        return notice

    def save_strategy_infos(self, strategy_type, pattern_level, request_params, table_id=""):
        signature_strategy_settings, created = SignatureStrategySettings.objects.get_or_create(
            index_set_id=self.index_set_id,
            strategy_type=strategy_type,
            signature="",
            is_deleted=False,
            defaults={
                "strategy_id": None,
                "bk_biz_id": self.bk_biz_id,
                "pattern_level": pattern_level,
            },
        )
        if signature_strategy_settings.strategy_id and self._read_strategy(signature_strategy_settings.strategy_id):
            request_params["id"] = signature_strategy_settings.strategy_id
        strategy = MonitorApi.save_alarm_strategy_v3(params=request_params)
        strategy_id = strategy["id"]
        signature_strategy_settings.strategy_id = strategy_id
        signature_strategy_settings.save()

        if strategy_type == StrategiesType.NORMAL_STRATEGY:
            self.clustering_config.normal_strategy_output = ""
            self.clustering_config.normal_strategy_enable = True
        else:
            algorithm_type = request_params["items"][0]["algorithms"][0]["type"]
            if algorithm_type == NEW_SERIES_ALGORITHM_TYPE:
                self.clustering_config.new_cls_strategy_output = ""
            else:
                self.clustering_config.new_cls_strategy_output = (
                    f"{table_id}_{strategy_id}_plan_{self.conf.get('algorithm_plan_id')}"
                )
            self.clustering_config.new_cls_strategy_enable = True

        self.clustering_config.save(
            update_fields=[
                "normal_strategy_output",
                "normal_strategy_enable",
                "new_cls_strategy_output",
                "new_cls_strategy_enable",
            ]
        )
        return strategy_id

    def _read_strategy(self, strategy_id):
        conditions = [{"key": "strategy_id", "value": [strategy_id]}]
        result = MonitorApi.search_alarm_strategy_v3({"bk_biz_id": self.bk_biz_id, "conditions": conditions})
        return next(iter(result["strategy_config_list"]), None)

    def _bound_strategy(self, strategy_type):
        strategy_id = (
            SignatureStrategySettings.objects.filter(
                index_set_id=self.index_set_id, strategy_type=strategy_type, signature="", is_deleted=False
            )
            .values_list("strategy_id", flat=True)
            .first()
        )
        return self._read_strategy(strategy_id) if strategy_id else None

    def get_strategy(self, strategy_type, strategy_id):
        strategy = self._read_strategy(strategy_id)
        if not strategy:
            return {}
        return self._strategy_form(strategy_type, strategy_id, strategy)

    def _strategy_form(self, strategy_type, strategy_id, strategy_config):
        algorithms_config = strategy_config["items"][0]["algorithms"][0]
        level = algorithms_config["level"]
        user_groups = strategy_config["notice"]["user_groups"]
        label_index_set_id = self.clustering_config.new_cls_index_set_id or self.index_set_id
        labels = [f"LogClustering/Count/{label_index_set_id}"]
        data = {"strategy_id": strategy_id, "level": level, "user_groups": user_groups, "label_name": labels}
        if strategy_type == StrategiesType.NEW_CLS_strategy:
            if algorithms_config["type"] == NEW_SERIES_ALGORITHM_TYPE:
                detect_range = algorithms_config["config"].get("detect_range", 0)
                # 将 NewSeries 的严格大于阈值还原为 BKLOG 的最小日志条数。
                new_class_threshold = algorithms_config["config"].get(NEW_SERIES_THRESHOLD_CONFIG_KEY, 0) + 1
                data.update(
                    {
                        "interval": detect_range // DAY,
                        "threshold": new_class_threshold,
                    }
                )
            else:
                interval = ""
                threshold = ""
                if isinstance(algorithms_config["config"], dict):
                    interval = algorithms_config["config"].get("args", {}).get("$new_class_interval", "")
                    threshold = algorithms_config["config"].get("args", {}).get("$new_class_alert_th", "")
                data.update({"interval": interval, "threshold": threshold})
        else:
            sensitivity = ""
            if isinstance(algorithms_config["config"], dict):
                sensitivity = algorithms_config["config"].get("args", {}).get("$sensitivity", "")
            data.update({"sensitivity": sensitivity})
        return data

    def resave_new_cls_clustering_strategy(self):
        """分组变化只同步当前索引集 NewSeries 查询的聚合维度。"""
        strategy = self._bound_strategy(StrategiesType.NEW_CLS_strategy)
        if not strategy:
            return
        items = [
            item
            for item in strategy["items"]
            if any(algorithm["type"] == NEW_SERIES_ALGORITHM_TYPE for algorithm in item["algorithms"])
        ]
        if not items:
            return
        queries = [
            query
            for item in items
            for query in item["query_configs"]
            if str(query.get("index_set_id")) == str(self.index_set_id)
        ]
        if len(queries) != 1:
            raise ValidationError(_("无法唯一识别当前索引集的新类告警查询，请在监控平台检查策略配置"))
        query = queries[0]
        dimensions = list(dict.fromkeys([SIGNATURE_FIELD, *(self.clustering_config.group_fields or [])]))
        if set(query["agg_dimension"]) != set(dimensions):
            query["agg_dimension"] = dimensions
            self._save_existing_strategy(strategy)

    @staticmethod
    def _save_existing_strategy(strategy):
        # 存量策略的可选字符串可能为 null，保存接口仅接受字符串或省略。
        params = {k: v for k, v in strategy.items() if v is not None or k not in ("app", "path", "priority_group_key")}
        MonitorApi.save_alarm_strategy_v3(params=params)

    def _update_existing_strategy(self, strategy, strategy_type, params):
        form = self._strategy_form(strategy_type, strategy["id"], strategy)
        # 旧模型的表单参数可能是数字字符串，NewSeries 周期在页面上以整天展示。
        changes = {key: value for key, value in params.items() if key in form and str(value) != str(form[key])}
        algorithm = strategy["items"][0]["algorithms"][0]
        config = algorithm["config"]
        if algorithm["type"] == NEW_SERIES_ALGORITHM_TYPE and strategy_type == StrategiesType.NEW_CLS_strategy:
            if "interval" in changes:
                config["detect_range"] = changes["interval"] * DAY
            if "threshold" in changes:
                config[NEW_SERIES_THRESHOLD_CONFIG_KEY] = changes["threshold"] - 1
        elif algorithm["type"] == "IntelligentDetect":
            for field, arg in (
                ("interval", "$new_class_interval"),
                ("threshold", "$new_class_alert_th"),
                ("sensitivity", "$sensitivity"),
            ):
                if field in changes:
                    config.setdefault("args", {})[arg] = changes[field]
        elif changes.keys() & {"interval", "threshold", "sensitivity"}:
            raise ValidationError(
                _("当前检测算法 {} 不支持页面提交的聚类参数，请在监控平台编辑策略").format(algorithm["type"])
            )

        if "user_groups" in changes:
            strategy["notice"]["user_groups"] = changes["user_groups"] or [
                MonitorUtils.get_or_create_notice_group(
                    log_index_set_id=self.clustering_config.new_cls_index_set_id or self.index_set_id,
                    bk_biz_id=self.bk_biz_id,
                )
            ]
        if "level" in changes:
            level = changes["level"]
            detects = strategy["detects"]
            if not any(rule["level"] == level for rule in detects):
                # 单算法旧模板的唯一触发规则可能与原算法级别不同。
                levels = [a["level"] for item in strategy["items"] for a in item["algorithms"]]
                rules = (
                    detects
                    if len(levels) == 1 and len(detects) == 1
                    else [rule for rule in detects if rule["level"] == algorithm["level"]]
                )
                if len(rules) != 1 or levels.count(algorithm["level"]) > 1:
                    raise ValidationError(_("无法确定该级别对应的触发规则，请在监控平台调整级别"))
                rules[0]["level"] = level
            algorithm["level"] = level
        if changes:
            self._save_existing_strategy(strategy)
        return {"strategy_id": strategy["id"], "label_name": strategy["labels"]}

    @atomic
    def delete_strategy(self, strategy_type):
        obj = SignatureStrategySettings.objects.filter(
            index_set_id=self.index_set_id,
            strategy_type=strategy_type,
            signature="",
        ).first()
        if not obj or not obj.strategy_id:
            return ""
        strategy_id = obj.strategy_id
        obj.delete()

        if strategy_type == StrategiesType.NORMAL_STRATEGY:
            self.clustering_config.normal_strategy_output = ""
            self.clustering_config.normal_strategy_enable = False
        else:
            self.clustering_config.new_cls_strategy_output = ""
            self.clustering_config.new_cls_strategy_enable = False

        self.clustering_config.save(
            update_fields=[
                "normal_strategy_output",
                "normal_strategy_enable",
                "new_cls_strategy_output",
                "new_cls_strategy_enable",
            ]
        )

        MonitorApi.delete_alarm_strategy_v3(params={"bk_biz_id": self.bk_biz_id, "ids": [strategy_id]})
        return strategy_id

    def create_or_update_clustering_strategy(self, strategy_type, params=None):
        # 接入流程不传表单，沿用原有模板同步数据源和模型配置。
        if params is not None:
            strategy = self._bound_strategy(strategy_type)
            if strategy:
                return self._update_existing_strategy(strategy, strategy_type, params)

        # 创建/更新 新类或数量突增报警
        if strategy_type == StrategiesType.NORMAL_STRATEGY:
            result = self.save_normal_clustering_strategy(params=params)
        elif self.is_legacy_new_class_strategy():
            # 存量 IntelligentDetect 策略继续沿用 BKData 结果表，不在编辑时隐式迁移。
            table_id = (
                self.clustering_config.new_cls_pattern_rt
                if self.clustering_config.new_cls_pattern_rt
                else self.clustering_config.log_count_aggregation_flow["agg"]["result_table_id"]
            )
            result = self.save_legacy_new_cls_clustering_strategy(
                table_id=table_id,
                metric=DEFAULT_METRIC_CLUSTERING,
                params=params,
            )
        else:
            result = self.save_new_cls_clustering_strategy(
                params=params,
            )
        return result

    def create_or_update_pattern_strategy(self, params=None):
        # 日志聚类-告警策略 开关控制启/停
        data_list = self.index_set.get_indexes(has_applied=True)
        table_id = ",".join(data["result_table_id"] for data in data_list)
        return self.save_pattern_strategy(
            table_id=table_id,
            params=params,
        )

    def _update_remark_strategy_fields(self, remark_obj, groups, strategy_lock=None, **updates):
        with ClusteringRemark.lock_group(self.clustering_config.bk_biz_id, groups):
            if strategy_lock is not None:
                strategy_lock.ensure_owned()
            current = ClusteringRemark.objects.select_for_update().filter(pk=remark_obj.id).first()
            target = current or remark_obj
            for field, value in updates.items():
                setattr(target, field, value)
            target.save(update_fields=list(updates))

    def _cleanup_materialized_remark_on_failure(
        self,
        remark_id,
        groups,
        initial_remark,
        initial_owners,
        strategy_lock=None,
        notice_group_id=0,
        allow_delete=True,
    ):
        with ClusteringRemark.lock_group(self.clustering_config.bk_biz_id, groups):
            if strategy_lock is not None:
                strategy_lock.ensure_owned()
            current = ClusteringRemark.objects.select_for_update().filter(pk=remark_id).first()
            if not current:
                return
            if (
                allow_delete
                and current.remark == initial_remark
                and list(current.owners or []) == initial_owners
                and not current.strategy_id
                and not current.strategy_enabled
            ):
                current.delete()
                return
            update_fields = []
            if notice_group_id and not current.notice_group_id:
                current.notice_group_id = notice_group_id
                update_fields.append("notice_group_id")
            if allow_delete and current.strategy_recovery_pending:
                current.strategy_recovery_pending = False
                update_fields.append("strategy_recovery_pending")
            if update_fields:
                current.save(update_fields=update_fields)

    @staticmethod
    def _normalize_int_id(value):
        if isinstance(value, bool) or value is None:
            return None
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    @classmethod
    def _matches_pattern_strategy(cls, strategy, notice_group_id, label_index_set_id, agg_condition):
        if not isinstance(strategy, dict) or not strategy.get("id"):
            return False
        expected_notice_group_id = cls._normalize_int_id(notice_group_id)
        expected_index_set_id = cls._normalize_int_id(label_index_set_id)
        if expected_notice_group_id is None or expected_index_set_id is None:
            return False
        notice = strategy.get("notice")
        actual_user_groups = {
            cls._normalize_int_id(ug) for ug in ((notice.get("user_groups") or []) if isinstance(notice, dict) else [])
        }
        if expected_notice_group_id not in actual_user_groups:
            return False
        items = strategy.get("items")
        if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict):
            return False
        query_configs = items[0].get("query_configs")
        if not isinstance(query_configs, list) or len(query_configs) != 1 or not isinstance(query_configs[0], dict):
            return False
        qc = query_configs[0]
        if (
            qc.get("data_source_label") != "bk_log_search"
            or cls._normalize_int_id(qc.get("index_set_id")) != expected_index_set_id
        ):
            return False
        expected_conds = {
            (c.get("key"), c.get("method"), tuple(str(v) for v in (c.get("value") or []))) for c in agg_condition
        }
        actual_conds = {
            (c.get("key"), c.get("method"), tuple(str(v) for v in (c.get("value") or [])))
            for c in (qc.get("agg_condition") or [])
            if isinstance(c, dict)
        }
        return actual_conds == expected_conds

    def _recover_existing_pattern_strategy_id(self, notice_group_id, label_index_set_id, agg_condition):
        """按不随语言变化的通知组、索引集和分组条件分页核验唯一匹配策略，避免误覆盖同名策略或跨语言重复创建。"""
        notice_group_id_int = self._normalize_int_id(notice_group_id)
        if notice_group_id_int is None:
            return 0
        page = 1
        page_size = 100
        seen_ids = set()
        matched_ids = set()
        while True:
            existing_result = MonitorApi.search_alarm_strategy_v3(
                {
                    "bk_biz_id": self.bk_biz_id,
                    # 兼容旧版监控 filter_by_conditions 对单值转字符串导致 user_group_id 与整数求交为空的问题。
                    "conditions": [{"key": "user_group_id", "value": [notice_group_id_int, notice_group_id_int]}],
                    "page": page,
                    "page_size": page_size,
                    "with_alert_summary": False,
                }
            )
            if not isinstance(existing_result, dict):
                break
            existing_list = existing_result.get("strategy_config_list") or []
            for item in existing_list:
                if not isinstance(item, dict):
                    continue
                sid = item.get("id")
                if sid in seen_ids:
                    continue
                seen_ids.add(sid)
                if self._matches_pattern_strategy(item, notice_group_id_int, label_index_set_id, agg_condition):
                    matched_ids.add(sid)
                    if len(matched_ids) > 1:
                        raise ApiResultError(_("存在多条匹配的日志聚类告警策略，无法安全恢复，已停止写入。"))
            total = existing_result.get("total")
            if len(existing_list) < page_size:
                break
            if isinstance(total, int) and page * page_size >= total:
                break
            page += 1
        return next(iter(matched_ids)) if matched_ids else 0

    def _sync_notice_group_owners(self, user_group, notice_group_id, owners, remark_id, label_index_set_id):
        fallback_name = ""
        if not (isinstance(user_group, dict) and user_group.get("name")):
            log_index_set = LogIndexSet.objects.filter(index_set_id=label_index_set_id).first()
            index_set_name = log_index_set.index_set_name if log_index_set else self.index_set.index_set_name
            fallback_name = _("{}#{}_日志聚类告警组").format(index_set_name, remark_id)
        MonitorUtils.sync_notice_group_owners(
            bk_biz_id=self.bk_biz_id,
            notice_group_id=notice_group_id,
            owners=owners,
            user_group=user_group,
            fallback_name=fallback_name,
            monitor_api=MonitorApi,
        )

    def save_pattern_strategy(self, table_id, params):
        # 用独立可续租的策略锁串行化同分组启停与负责人同步；DB 读写仍走短分组锁，不阻塞普通备注写入。
        groups = params.get("groups", {})
        remark_created_after = LogClusteringOperation.reaccess_cutoff(self.index_set_id) if self.is_quix else None
        allow_inherit = is_remark_group_inherit_allowed(self.conf, self.clustering_config.bk_biz_id)

        with ClusteringRemark.lock_strategy(self.clustering_config.bk_biz_id, groups) as strategy_lock:
            with ClusteringRemark.lock_group(self.clustering_config.bk_biz_id, groups):
                strategy_lock.ensure_owned()
                existing_exact = ClusteringRemark.get_exact_remark(
                    bk_biz_id=self.clustering_config.bk_biz_id,
                    signature=params["signature"],
                    origin_pattern=params.get("origin_pattern") or "",
                    groups=groups,
                    remark_created_after=remark_created_after,
                )
                # 策略：责任人可能来自继承，先物化成当前分组组合的记录再挂策略
                remark_obj = ClusteringRemark.materialize_inherited_remark(
                    bk_biz_id=self.clustering_config.bk_biz_id,
                    signature=params["signature"],
                    origin_pattern=params.get("origin_pattern") or "",
                    groups=groups,
                    group_fields=self.clustering_config.group_fields or [],
                    allow_inherit=allow_inherit,
                    remark_created_after=remark_created_after,
                )

                if not remark_obj:
                    # 该分组组合既没有备注记录也没有可继承内容：启用缺少责任人，停用则没有策略可停
                    if params["strategy_enabled"]:
                        raise ClusteringOwnersNotExistException()
                    return {"strategy_id": None}

                if params["strategy_enabled"] and not remark_obj.owners:
                    raise ClusteringOwnersNotExistException()
                if not params["strategy_enabled"] and not remark_obj.strategy_id:
                    return {"strategy_id": None}

                created_by_strategy = existing_exact is None and isinstance(remark_obj, ClusteringRemark)
                initial_remark = copy.deepcopy(remark_obj.remark) if created_by_strategy else None
                initial_owners = list(remark_obj.owners or []) if created_by_strategy else []
                remark_id = remark_obj.id
                strategy_id = remark_obj.strategy_id
                notice_group_id = remark_obj.notice_group_id
                recovery_pending = bool(remark_obj.strategy_recovery_pending)
                owners = list(remark_obj.owners or [])

            created_notice_group_id = 0
            strategy_save_attempted = False
            saved_strategy_id = 0
            track_recovery = False
            try:
                if strategy_id:
                    conditions = [{"key": "strategy_id", "value": [strategy_id]}]
                    result_data = MonitorApi.search_alarm_strategy_v3(
                        {"bk_biz_id": self.bk_biz_id, "conditions": conditions}
                    )
                    if not result_data["strategy_config_list"]:
                        strategy_id = 0
                        recovery_pending = False
                        self._update_remark_strategy_fields(
                            remark_obj,
                            groups,
                            strategy_lock=strategy_lock,
                            strategy_id=0,
                            strategy_enabled=False,
                            strategy_recovery_pending=False,
                        )
                        if not params["strategy_enabled"]:
                            return {"strategy_id": None}

                # 获取维度条件
                signature_field = SIGNATURE_FIELD if self.is_quix else AGG_DIMENSION_NORMAL[0]
                agg_dimension = [signature_field]
                agg_condition = [
                    {
                        "key": signature_field,
                        "dimension_name": signature_field,
                        "value": [params["signature"]],
                        "method": "eq",
                        "condition": "and",
                    }
                ]
                if groups:
                    group_data = list(groups.keys())
                    agg_dimension += group_data
                    agg_condition += [
                        {"key": agg, "dimension_name": agg, "value": [groups[agg]], "method": "eq", "condition": "and"}
                        for agg in group_data
                    ]

                label_index_set_id = self.clustering_config.new_cls_index_set_id or self.index_set_id
                labels = DEFAULT_LABEL.copy()
                name = _("{}#{}_日志聚类数量告警").format(self.index_set.index_set_name, remark_id)
                time_field = self.index_set.time_field

                items = [
                    {
                        "name": f"COUNT({self.index_set.index_set_name})",
                        "no_data_config": DEFAULT_NO_DATA_CONFIG,
                        "target": [],
                        "expression": DEFAULT_EXPRESSION,
                        "functions": [],
                        "origin_sql": "",
                        "query_configs": [
                            {
                                "data_source_label": "bk_log_search",
                                "data_type_label": "log",
                                "alias": DEFAULT_EXPRESSION,
                                "result_table_id": table_id,
                                "agg_method": "COUNT",
                                "agg_interval": 60,
                                "agg_dimension": agg_dimension,
                                "agg_condition": agg_condition,
                                "metric_field": "_index",
                                "unit": "",
                                "metric_id": f"bk_log_search.index_set.{label_index_set_id}",
                                "index_set_id": label_index_set_id,
                                "query_string": "*",
                                "custom_event_name": "",
                                "functions": [],
                                "time_field": time_field,
                                "bkmonitor_strategy_id": "_index",
                                "alert_name": "_index",
                            }
                        ],
                        "algorithms": DEFAULT_ALGORITHMS,
                    }
                ]
                detects = [
                    {
                        "level": 2,
                        "expression": "",
                        "trigger_config": TRIGGER_CONFIG,
                        "recovery_config": {"check_window": 5},
                        "connector": "and",
                    }
                ]

                notice_group = MonitorApi.search_user_groups({"bk_biz_ids": [self.bk_biz_id], "ids": [notice_group_id]})
                if not notice_group:
                    log_index_set = LogIndexSet.objects.filter(index_set_id=label_index_set_id).first()
                    index_set_name = log_index_set.index_set_name if log_index_set else self.index_set.index_set_name
                    group_name = _("{}#{}_日志聚类告警组").format(index_set_name, remark_id)
                    group = MonitorUtils.save_notice_group(
                        bk_biz_id=self.bk_biz_id,
                        name=group_name,
                        message="",
                        notice_receiver=[{"type": "user", "id": name} for name in owners],
                        notice_way=DEFAULT_NOTICE_WAY,
                    )
                    notice_group_id = group["id"]
                    created_notice_group_id = notice_group_id
                    if not created_by_strategy:
                        self._update_remark_strategy_fields(
                            remark_obj, groups, strategy_lock=strategy_lock, notice_group_id=notice_group_id
                        )
                elif params["strategy_enabled"] and owners:
                    self._sync_notice_group_owners(
                        notice_group[0], notice_group_id, owners, remark_id, label_index_set_id
                    )
                user_groups = [notice_group_id]

                notice = {
                    "config_id": 0,
                    "user_groups": user_groups,
                    "signal": ["abnormal"],
                    "options": {
                        "converge_config": {"need_biz_converge": True},
                        "exclude_notice_ways": {"recovered": [], "closed": [], "ack": []},
                        "noise_reduce_config": {"is_enabled": False, "count": 10, "dimensions": []},
                        "upgrade_config": {"is_enabled": False, "user_groups": []},
                        "assign_mode": ["by_rule", "only_notice"],
                        "chart_image_enabled": False,
                    },
                    "config": {
                        "interval_notify_mode": "standard",
                        "notify_interval": ALARM_INTERVAL_CLUSTERING,
                        "template": [
                            {
                                "signal": "abnormal",
                                "message_tmpl": PATTERN_MONITOR_MSG_BY_SWITCH,
                                "title_tmpl": "{{business.bk_biz_name}} - {{alarm.name}}{{alarm.display_type}}",
                            },
                            {
                                "signal": "recovered",
                                "message_tmpl": PATTERN_MONITOR_MSG_BY_SWITCH,
                                "title_tmpl": "{{business.bk_biz_name}} - {{alarm.name}}{{alarm.display_type}}",
                            },
                            {
                                "signal": "closed",
                                "message_tmpl": PATTERN_MONITOR_MSG_BY_SWITCH,
                                "title_tmpl": "{{business.bk_biz_name}} - {{alarm.name}}{{alarm.display_type}}",
                            },
                        ],
                    },
                }
                request_params = {
                    "type": "monitor",
                    "bk_biz_id": self.bk_biz_id,
                    "scenario": DEFAULT_SCENARIO,
                    "name": name,
                    "labels": labels,
                    "is_enabled": params["strategy_enabled"],
                    "items": items,
                    "detects": detects,
                    "actions": [],
                    "notice": notice,
                }

                if (
                    not strategy_id
                    and recovery_pending
                    and notice_group_id
                    and not created_notice_group_id
                    and params["strategy_enabled"]
                ):
                    # 仅对“首次创建结果未知”的持久化记录执行跨语言唯一回查；
                    # 已确认原策略被删除时直接按新建处理，避免误匹配并覆盖监控端克隆出的独立策略。
                    strategy_id = self._recover_existing_pattern_strategy_id(
                        notice_group_id=notice_group_id,
                        label_index_set_id=label_index_set_id,
                        agg_condition=agg_condition,
                    )

                if strategy_id:
                    request_params["id"] = strategy_id

                # 仅对本次新建专用通知组（或前一次创建结果仍未知）的首次建策略持久化待恢复标记，
                # 在调用远程保存前落盘，确保超时、进程异常或后续本地回写失败时均可安全恢复且不误命中历史克隆副本。
                track_recovery = (
                    (not strategy_id)
                    and params["strategy_enabled"]
                    and (bool(created_notice_group_id) or recovery_pending)
                )
                if track_recovery:
                    self._update_remark_strategy_fields(
                        remark_obj,
                        groups,
                        strategy_lock=strategy_lock,
                        notice_group_id=notice_group_id,
                        strategy_recovery_pending=True,
                    )

                strategy_lock.ensure_owned()
                strategy_save_attempted = True
                strategy = MonitorApi.save_alarm_strategy_v3(params=request_params)
                strategy_id = strategy["id"]
                saved_strategy_id = strategy_id
                self._update_remark_strategy_fields(
                    remark_obj,
                    groups,
                    strategy_lock=strategy_lock,
                    strategy_id=strategy_id,
                    strategy_enabled=params["strategy_enabled"],
                    notice_group_id=notice_group_id,
                    strategy_recovery_pending=False,
                )
            except Exception as exc:
                # 仅在确认监控端未创建策略（未发保存请求或收到明确业务拒绝）时撤销本次新建副本或清除待恢复标记；
                # 超时/结果未知或拿到策略 ID 后回写失败必须保留副本、通知组与待恢复状态，避免失联和重复创建。
                allow_delete = (not strategy_save_attempted) or (
                    not saved_strategy_id and isinstance(exc, ApiResultError)
                )
                if created_by_strategy:
                    try:
                        self._cleanup_materialized_remark_on_failure(
                            remark_id,
                            groups,
                            initial_remark,
                            initial_owners,
                            strategy_lock=strategy_lock,
                            notice_group_id=created_notice_group_id,
                            allow_delete=allow_delete,
                        )
                    except Exception:  # pylint: disable=broad-except
                        logger.warning(
                            "Failed to cleanup materialized remark(%s) after strategy save failure.",
                            remark_id,
                            exc_info=True,
                        )
                elif track_recovery and allow_delete:
                    try:
                        self._update_remark_strategy_fields(
                            remark_obj,
                            groups,
                            strategy_lock=strategy_lock,
                            strategy_recovery_pending=False,
                        )
                    except Exception:  # pylint: disable=broad-except
                        logger.warning(
                            "Failed to reset strategy_recovery_pending on remark(%s) after strategy save failure.",
                            remark_id,
                            exc_info=True,
                        )
                raise

            return {"strategy_id": strategy_id}
