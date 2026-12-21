"""
索引组聚类配置、告警策略读写、通知模板与路由可用性校验。
"""

import copy
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.api import MonitorApi
from apps.exceptions import ValidationError
from apps.log_clustering.constants import (
    ALARM_INTERVAL_CLUSTERING,
    DEFAULT_ACTION_NOTICE,
    DEFAULT_ALGORITHMS,
    DEFAULT_ALERT_NOTICE,
    DEFAULT_DATA_SOURCE_LABEL,
    DEFAULT_DATA_TYPE_LABEL,
    DEFAULT_EXPRESSION,
    DEFAULT_LABEL,
    DEFAULT_NO_DATA_CONFIG,
    DEFAULT_NOTICE_WAY,
    DEFAULT_PATTERN_MONITOR_MSG,
    DEFAULT_SCENARIO,
    DEFAULT_TIME_FIELD,
    DETECTS,
    GROUP_NORMAL_NOTICE_TEMPLATE,
    GROUP_PATTERN_NOTICE_TEMPLATE,
    NEW_SERIES_ALGORITHM_TYPE,
    NEW_SERIES_NOTICE_TEMPLATE,
    NEW_SERIES_THRESHOLD_CONFIG_KEY,
    QUIX_CLUSTERED_LOG_AGG_CONDITION,
    SIGNATURE_FIELD,
    TRIGGER_CONFIG,
    StrategiesType,
)
from apps.log_clustering.exceptions import (
    ClusteringGroupRouteNotReadyException,
    ClusteringIndexSetNotExistException,
    ClusteringOwnersNotExistException,
)
from apps.log_clustering.handlers.group import (
    GroupClusteringContext,
    group_clustering_lock,
)
from apps.log_clustering.models import (
    ClusteringGroupConfig,
    ClusteringGroupPatternStrategy,
    ClusteringGroupRouteState,
    ClusteringGroupStrategyOperation,
    ClusteringRemark,
    SignatureStrategySettings,
)
from apps.log_clustering.utils.monitor import MonitorUtils
from apps.log_clustering.utils.pattern import is_remark_group_inherit_allowed
from apps.log_search.models import LogIndexSet, Space
from apps.utils.log import logger
from apps.utils.time_handler import DAY
from bkm_space.utils import space_uid_to_bk_biz_id

GROUP_ROUTE_CACHE_SECONDS = 60
GROUP_STRATEGY_OP_STATUSES = (
    ClusteringGroupStrategyOperation.Status.PENDING,
    ClusteringGroupStrategyOperation.Status.REMOTE_APPLIED,
)
STRATEGY_NAME_SUFFIX = {
    StrategiesType.NEW_CLS_strategy: " - 日志新类异常告警",
    StrategiesType.NORMAL_STRATEGY: " - 日志数量突增异常告警",
}


class GroupRouteNotReady(ClusteringGroupRouteNotReadyException):
    pass


def _normalize_labels(labels) -> list[str]:
    result = []
    for label in labels or []:
        normalized = str(label).strip("/")
        if normalized and normalized not in result:
            result.append(normalized)
    return result


def _strategy_type_from_remote(strategy: dict):
    algorithms = [
        algorithm.get("type")
        for item in strategy.get("items") or []
        for algorithm in item.get("algorithms") or []
    ]
    if "Threshold" in algorithms:
        return "pattern"
    if NEW_SERIES_ALGORITHM_TYPE in algorithms:
        return StrategiesType.NEW_CLS_strategy
    if "IntelligentDetect" in algorithms:
        return StrategiesType.NORMAL_STRATEGY
    return ""


def check_group_routes_available(group: LogIndexSet, tenant_id: str | None = None, enforce_cache: bool = True) -> bool:
    """比对组当前生效成员期望的两张虚拟表集合与 Metadata 只读状态。"""
    from apps.api import TransferApi

    context = GroupClusteringContext(group, tenant_id=tenant_id)
    if context.M < 1:
        raise GroupRouteNotReady(
            ClusteringGroupRouteNotReadyException.MESSAGE.format(
                index_set_id=context.group_id, detail="no active clustering child index set"
            )
        )
    state = ClusteringGroupRouteState.objects.filter(
        bk_tenant_id=context.bk_tenant_id, index_set_id=context.group_id
    ).first()
    if state is None or state.pending_sync or state.published_version < state.pending_version:
        raise GroupRouteNotReady(
            ClusteringGroupRouteNotReadyException.MESSAGE.format(
                index_set_id=context.group_id, detail="route state is not published"
            )
        )
    if enforce_cache:
        if state.first_ready_at is None or timezone.now() - state.first_ready_at < timedelta(
            seconds=GROUP_ROUTE_CACHE_SECONDS
        ):
            raise GroupRouteNotReady(
                ClusteringGroupRouteNotReadyException.MESSAGE.format(
                    index_set_id=context.group_id, detail="route cache is warming up"
                )
            )
    space_type, space_id = context.router_space
    if not (space_type and space_id):
        raise GroupRouteNotReady(
            ClusteringGroupRouteNotReadyException.MESSAGE.format(
                index_set_id=context.group_id, detail="invalid space"
            )
        )
    expected = context.expected_routes
    result = TransferApi.get_log_clustering_routes_status(
        {"space_type": space_type, "space_id": space_id, "data_labels": list(expected)}
    ) or {}
    if result.get("pending_sink_pks"):
        raise GroupRouteNotReady(
            ClusteringGroupRouteNotReadyException.MESSAGE.format(
                index_set_id=context.group_id, detail="sink route sync pending"
            )
        )
    tables = result.get("tables") or {}
    for label, table_infos in expected.items():
        expected_ids = {info["table_id"]: info for info in table_infos}
        actual_ids = {
            table_id: row for table_id, row in tables.items() if row.get("data_label") == label
        }
        if set(expected_ids) != set(actual_ids):
            raise GroupRouteNotReady(
                ClusteringGroupRouteNotReadyException.MESSAGE.format(
                    index_set_id=context.group_id, detail=f"route set mismatch for {label}"
                )
            )
        for table_id, info in expected_ids.items():
            row = actual_ids[table_id]
            aliases = {
                alias["query_alias"]: alias["field_name"]
                for alias in info.get("query_alias_settings") or []
            }
            if (
                not row.get("is_enable")
                or row.get("is_deleted")
                or row.get("origin_table_id") != info["origin_table_id"]
                or not row.get("storage_cluster_id")
                or row.get("route_sync_pending")
                or not row.get("redis_published")
                or row.get("redis_storage_id") != row.get("storage_cluster_id")
                or row.get("redis_data_label") != label
                or (row.get("redis_field_alias") or {}) != aliases
            ):
                raise GroupRouteNotReady(
                    ClusteringGroupRouteNotReadyException.MESSAGE.format(
                        index_set_id=context.group_id, detail=f"route not ready: {table_id}"
                    )
                )
    return True


class GroupClusteringConfigHandler:
    """索引组聚类配置只读摘要及分组字段写入。"""

    def __init__(self, index_set_id: int):
        self.index_set_id = int(index_set_id)
        self.group = LogIndexSet.objects.filter(index_set_id=self.index_set_id, is_group=True).first()
        if not self.group:
            raise ClusteringIndexSetNotExistException(
                ClusteringIndexSetNotExistException.MESSAGE.format(index_set_id=self.index_set_id)
            )
        self.tenant_id = Space.get_tenant_id(space_uid=self.group.space_uid, is_need_default=False)

    def _config(self) -> ClusteringGroupConfig | None:
        return ClusteringGroupConfig.objects.filter(index_set_id=self.index_set_id).first()

    def _ensure_config(self) -> ClusteringGroupConfig:
        config = self._config()
        if config:
            return config
        bk_biz_id = space_uid_to_bk_biz_id(self.group.space_uid) or 0
        config, __ = ClusteringGroupConfig.objects.get_or_create(
            index_set_id=self.index_set_id,
            defaults={
                "bk_biz_id": bk_biz_id,
                "related_space_pre_bk_biz_id": bk_biz_id or None,
                "group_fields": [],
            },
        )
        return config

    def _summary_payload(self) -> dict:
        context = GroupClusteringContext(self.group, tenant_id=self.tenant_id)
        config = self._config()
        return {
            "is_group": True,
            "index_set_id": self.index_set_id,
            "index_set_name": self.group.index_set_name,
            "access_finished": context.M > 0,
            "is_active": context.M > 0,
            "group_fields": list(config.group_fields or []) if config else [],
            "new_cls_strategy_enable": bool(config.new_cls_strategy_enable) if config else False,
            "normal_strategy_enable": bool(config.normal_strategy_enable) if config else False,
            "placeholder_analysis_supported": False,
            "group_summary": context.summary(),
        }

    def get_config(self) -> dict:
        return self._summary_payload()

    def get_access_status(self, **kwargs) -> dict:
        payload = self._summary_payload()
        payload.update({"status": "finished" if payload["access_finished"] else "not_joined"})
        return payload

    def retrieve(self) -> dict:
        return self.get_config()

    def update_group_fields(self, group_fields: list[str]) -> dict:
        dedup_fields = list(dict.fromkeys(field for field in group_fields or [] if field))
        with group_clustering_lock(self.index_set_id):
            latest_group = LogIndexSet.objects.filter(
                index_set_id=self.index_set_id, is_group=True
            ).first()
            if not latest_group:
                raise ClusteringIndexSetNotExistException(
                    ClusteringIndexSetNotExistException.MESSAGE.format(index_set_id=self.index_set_id)
                )
            config = self._ensure_config()
            if config.new_cls_strategy_enable:
                binding = SignatureStrategySettings.objects.filter(
                    index_set_id=self.index_set_id,
                    strategy_type=StrategiesType.NEW_CLS_strategy,
                    signature="",
                ).first()
                if binding and binding.strategy_id:
                    handler = GroupClusteringMonitorHandler(self.index_set_id)
                    handler.resave_new_cls_with_fields(dedup_fields, int(binding.strategy_id), acquire_lock=False)
            config = ClusteringGroupConfig.objects.get(pk=config.pk)
            config.group_fields = dedup_fields
            config.save(update_fields=["group_fields", "updated_at", "updated_by"])
        return self._summary_payload()


class GroupClusteringMonitorHandler:
    """组级新类、数量突增、单 Pattern 策略的统一读写与持久化操作追踪。"""

    def __init__(self, index_set_id: int, tenant_id: str | None = None):
        self.index_set_id = int(index_set_id)
        self.index_set = LogIndexSet.objects.filter(
            index_set_id=self.index_set_id, is_group=True
        ).first()
        if not self.index_set:
            raise ClusteringIndexSetNotExistException(
                ClusteringIndexSetNotExistException.MESSAGE.format(index_set_id=self.index_set_id)
            )
        self.tenant_id = tenant_id or Space.get_tenant_id(space_uid=self.index_set.space_uid, is_need_default=False)
        self.group_name = self.index_set.index_set_name

    @property
    def labels(self) -> list[str]:
        labels = list(DEFAULT_LABEL)
        labels.extend([f"LogClustering/Count/{self.index_set_id}", f"LogClustering/Group/{self.index_set_id}"])
        return labels

    def _config(self) -> ClusteringGroupConfig | None:
        return ClusteringGroupConfig.objects.filter(index_set_id=self.index_set_id).first()

    def _bk_biz_id(self) -> int:
        config = self._config()
        if config:
            return config.related_space_pre_bk_biz_id or config.bk_biz_id
        return space_uid_to_bk_biz_id(self.index_set.space_uid) or 0

    def _ensure_config(self) -> ClusteringGroupConfig:
        config = self._config()
        if config:
            return config
        bk_biz_id = space_uid_to_bk_biz_id(self.index_set.space_uid) or 0
        config, __ = ClusteringGroupConfig.objects.get_or_create(
            index_set_id=self.index_set_id,
            defaults={
                "bk_biz_id": bk_biz_id,
                "related_space_pre_bk_biz_id": bk_biz_id or None,
                "group_fields": [],
            },
        )
        return config


    @property
    def is_quix(self):
        return True

    def is_legacy_new_class_strategy(self):
        """组级策略始终使用组签名路由，不读取单集旧模型字段。"""
        return False

    def save_new_cls_clustering_strategy(self, pattern_level="", params=None):
        return self.create_or_update_clustering_strategy(StrategiesType.NEW_CLS_strategy, params or {})

    def save_normal_clustering_strategy(self, pattern_level="", params=None):
        return self.create_or_update_clustering_strategy(StrategiesType.NORMAL_STRATEGY, params or {})

    def save_pattern_strategy(self, table_id, params):
        return self.create_or_update_pattern_strategy(params)

    def resave_new_cls_clustering_strategy(self):
        binding = SignatureStrategySettings.objects.filter(
            index_set_id=self.index_set_id,
            strategy_type=StrategiesType.NEW_CLS_strategy,
            signature="",
        ).first()
        if not binding or not binding.strategy_id:
            return
        config = self._config()
        self.resave_new_cls_with_fields(list(config.group_fields or []) if config else [], int(binding.strategy_id))

    def get_notice(
        self,
        label_index_set_id,
        user_groups,
        dimensions=None,
        message_template=GROUP_PATTERN_NOTICE_TEMPLATE,
    ):
        template = message_template
        if template == DEFAULT_PATTERN_MONITOR_MSG or not template:
            template = GROUP_PATTERN_NOTICE_TEMPLATE
        if "__clustering_field__" in str(template):
            template = template.replace("__clustering_field__", ",".join(self._config().group_fields or []) if self._config() else "")
        return self._build_notice(user_groups, dimensions or [], template)

    def _require_route_ready(self):
        check_group_routes_available(self.index_set, tenant_id=self.tenant_id)

    def _build_query_config(self, dimensions, conditions):
        return {
            "data_source_label": DEFAULT_DATA_SOURCE_LABEL,
            "data_type_label": DEFAULT_DATA_TYPE_LABEL,
            "alias": DEFAULT_EXPRESSION,
            "agg_interval": 60,
            "agg_dimension": dimensions,
            "agg_condition": conditions,
            "metric_id": f"bk_log_search.index_set.{self.index_set_id}",
            "index_set_id": self.index_set_id,
            "result_table_id": "",
            "query_string": "*",
            "functions": [],
            "time_field": DEFAULT_TIME_FIELD,
        }

    def _build_notice(self, user_groups, dimensions, template: str, signals=None):
        if not user_groups:
            user_groups = [
                MonitorUtils.get_or_create_notice_group(
                    log_index_set_id=self.index_set_id, bk_biz_id=self._bk_biz_id()
                )
            ]
        signal_list = signals or ["abnormal"]
        return {
            "config_id": 0,
            "user_groups": user_groups,
            "signal": signal_list,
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
                        "signal": signal,
                        "message_tmpl": template,
                        "title_tmpl": "{{business.bk_biz_name}} - {{alarm.name}}{{alarm.display_type}}",
                    }
                    for signal in signal_list
                ],
            },
        }

    def _build_new_cls_payload(self, params: dict, enabled: bool, group_fields=None, strategy_id=None):
        group_fields = list(dict.fromkeys(group_fields if group_fields is not None else (self._config().group_fields if self._config() else [])))
        level = params.get("level", 2)
        interval = params.get("interval", 30)
        threshold = params.get("threshold", 1)
        dimensions = list(dict.fromkeys([SIGNATURE_FIELD, *(group_fields or [])]))
        item = {
            "name": "COUNT(signature)",
            "no_data_config": {**DEFAULT_NO_DATA_CONFIG, "level": level},
            "target": [],
            "expression": DEFAULT_EXPRESSION,
            "functions": [],
            "origin_sql": "",
            "metric_type": "log",
            "query_configs": [
                self._build_query_config(dimensions, QUIX_CLUSTERED_LOG_AGG_CONDITION)
            ],
            "algorithms": [
                {
                    "level": level,
                    "type": NEW_SERIES_ALGORITHM_TYPE,
                    "config": {
                        "detect_range": interval * DAY,
                        NEW_SERIES_THRESHOLD_CONFIG_KEY: max(int(threshold) - 1, 0),
                    },
                    "unit_prefix": "",
                }
            ],
        }
        payload = {
            "type": "monitor",
            "bk_biz_id": self._bk_biz_id(),
            "scenario": DEFAULT_SCENARIO,
            "name": f"{self.group_name}{STRATEGY_NAME_SUFFIX[StrategiesType.NEW_CLS_strategy]}",
            "labels": self.labels,
            "is_enabled": enabled,
            "items": [item],
            "detects": [{**DETECTS[0], "level": level}],
            "actions": [],
            "notice": self._build_notice(
                params.get("user_groups"),
                dimensions,
                NEW_SERIES_NOTICE_TEMPLATE,
            ),
        }
        if strategy_id:
            payload["id"] = strategy_id
        return payload

    def _normal_plan_id(self):
        from apps.feature_toggle.handlers.toggle import FeatureToggleObject
        from apps.feature_toggle.plugins.constants import BKDATA_CLUSTERING_TOGGLE

        try:
            toggle = FeatureToggleObject.toggle(BKDATA_CLUSTERING_TOGGLE)
            return (toggle.feature_config or {}).get("normal_plan_id")
        except Exception:
            return None

    def _build_normal_payload(self, params: dict, enabled: bool, strategy_id=None):
        level = params.get("level", 2)
        sensitivity = params.get("sensitivity", 5)
        dimensions = [SIGNATURE_FIELD]
        item = {
            "name": f"COUNT({self.group_name})",
            "no_data_config": DEFAULT_NO_DATA_CONFIG,
            "target": [],
            "expression": DEFAULT_EXPRESSION,
            "functions": [],
            "origin_sql": "",
            "metric_type": "log",
            "query_configs": [
                self._build_query_config(dimensions, QUIX_CLUSTERED_LOG_AGG_CONDITION)
            ],
            "algorithms": [
                {
                    "level": level,
                    "type": "IntelligentDetect",
                    "config": {
                        "plan_id": self._normal_plan_id(),
                        "visual_type": "none",
                        "args": {
                            "$alert_down": "1",
                            "$sensitivity": sensitivity,
                            "$alert_upward": "1",
                            "$alert_slight_shake": "0",
                        },
                    },
                    "unit_prefix": "",
                }
            ],
        }
        payload = {
            "type": "monitor",
            "bk_biz_id": self._bk_biz_id(),
            "scenario": DEFAULT_SCENARIO,
            "name": f"{self.group_name}{STRATEGY_NAME_SUFFIX[StrategiesType.NORMAL_STRATEGY]}",
            "labels": self.labels,
            "is_enabled": enabled,
            "items": [item],
            "detects": [{**DETECTS[0], "level": level}],
            "actions": [],
            "notice": self._build_notice(
                params.get("user_groups"),
                dimensions,
                GROUP_NORMAL_NOTICE_TEMPLATE,
            ),
        }
        if strategy_id:
            payload["id"] = strategy_id
        return payload

    def _build_payload(self, strategy_type, params, enabled, group_fields=None, strategy_id=None):
        if strategy_type == StrategiesType.NEW_CLS_strategy:
            return self._build_new_cls_payload(params, enabled, group_fields, strategy_id)
        if strategy_type == StrategiesType.NORMAL_STRATEGY:
            return self._build_normal_payload(params, enabled, strategy_id)
        raise ValidationError(_("不支持的组级策略类型: {}").format(strategy_type))

    @staticmethod
    def _merge_existing_params(strategy_type: str, remote: dict, params: dict) -> dict:
        merged = {}
        try:
            algorithm = remote["items"][0]["algorithms"][0]
            config = algorithm.get("config") or {}
            merged["level"] = algorithm.get("level", 2)
            merged["user_groups"] = list((remote.get("notice") or {}).get("user_groups") or [])
            if strategy_type == StrategiesType.NEW_CLS_strategy:
                if algorithm.get("type") == NEW_SERIES_ALGORITHM_TYPE:
                    merged["interval"] = int(config.get("detect_range", 30 * DAY)) // DAY
                    merged["threshold"] = config.get(NEW_SERIES_THRESHOLD_CONFIG_KEY, 0) + 1
                else:
                    args = config.get("args") or {}
                    merged["interval"] = args.get("$new_class_interval", 30)
                    merged["threshold"] = args.get("$new_class_alert_th", 1)
            else:
                merged["sensitivity"] = (config.get("args") or {}).get("$sensitivity", 5)
        except (KeyError, IndexError, TypeError):
            pass
        for key in ("level", "user_groups", "interval", "threshold", "sensitivity"):
            if params.get(key) is not None:
                merged[key] = params[key]
        return merged

    def _read_remote_strategy(self, bk_biz_id: int, strategy_id: int) -> dict | None:
        result = MonitorApi.search_alarm_strategy_v3(
            {
                "bk_biz_id": bk_biz_id,
                "conditions": [{"key": "strategy_id", "value": [str(strategy_id)]}],
                "page": 1,
                "page_size": 1,
                "with_notice_group": False,
            }
        ) or {}
        if result.get("result") is False:
            raise RuntimeError(f"query strategy failed: {result}")
        for strategy in result.get("strategy_config_list") or []:
            if str(strategy.get("id")) == str(strategy_id):
                return strategy
        return None

    def _strategy_owned(self, strategy: dict, strategy_type: str, remark_id: int = 0) -> bool:
        if _strategy_type_from_remote(strategy) != (strategy_type or "pattern"):
            return False
        labels = set(_normalize_labels(strategy.get("labels")))
        required = {
            f"LogClustering/Count/{self.index_set_id}",
            f"LogClustering/Group/{self.index_set_id}",
        }
        if not required.issubset(labels):
            return False
        for item in strategy.get("items") or []:
            for query in item.get("query_configs") or []:
                if str(query.get("index_set_id")) != str(self.index_set_id):
                    return False
                if query.get("metric_id") != f"bk_log_search.index_set.{self.index_set_id}":
                    return False
                if query.get("result_table_id"):
                    return False
        if remark_id:
            name = strategy.get("name") or ""
            if f"#{remark_id}_" not in name:
                return False
        return True

    def _find_group_remote_strategies(self, bk_biz_id: int, strategy_type: str, remark_id: int = 0):
        matches = []
        seen_ids = set()
        page = 1
        previous_batch = None
        while page <= 20:
            result = MonitorApi.search_alarm_strategy_v3(
                {
                    "bk_biz_id": bk_biz_id,
                    "conditions": [],
                    "page": page,
                    "page_size": 1000,
                    "with_notice_group": False,
                }
            ) or {}
            if result.get("result") is False:
                raise RuntimeError(f"query group strategies failed: {result}")
            batch = result.get("strategy_config_list") or []
            if not batch:
                break
            ids = tuple(item.get("id") for item in batch)
            if ids == previous_batch:
                break
            previous_batch = ids
            for strategy in batch:
                if strategy.get("id") in seen_ids:
                    continue
                if self._strategy_owned(strategy, strategy_type, remark_id):
                    seen_ids.add(strategy.get("id"))
                    matches.append(strategy)
            if len(batch) < 1000:
                break
            page += 1
        return matches

    def _pending_operations(self, strategy_type: str, remark_id: int = 0):
        return ClusteringGroupStrategyOperation.objects.filter(
            bk_tenant_id=self.tenant_id,
            index_set_id=self.index_set_id,
            strategy_type=strategy_type,
            remark_id=remark_id,
            status__in=GROUP_STRATEGY_OP_STATUSES,
        ).order_by("id")

    def _resolve_pending_operation(self, strategy_type: str, bk_biz_id: int, remark_id: int = 0):
        ops = list(self._pending_operations(strategy_type, remark_id))
        if not ops:
            return None, None
        found = {}
        for op in ops:
            if op.remote_strategy_id:
                remote = self._read_remote_strategy(bk_biz_id, op.remote_strategy_id)
                if remote:
                    found[op.remote_strategy_id] = remote
        if not found:
            for strategy in self._find_group_remote_strategies(bk_biz_id, strategy_type, remark_id):
                found[int(strategy["id"])] = strategy
        if len(found) > 1:
            raise ValidationError(_("存在多个待核对的组级告警策略，请先在监控平台确认"))
        if found:
            strategy_id, strategy = next(iter(found.items()))
            for op in ops:
                op.remote_strategy_id = strategy_id
                op.status = ClusteringGroupStrategyOperation.Status.FAILED
                op.last_error = "reconciled by a subsequent inspected operation"
                op.finished_at = timezone.now()
                op.save(
                    update_fields=[
                        "remote_strategy_id",
                        "status",
                        "last_error",
                        "finished_at",
                        "updated_at",
                        "updated_by",
                    ]
                )
            return strategy_id, strategy
        # 查询确认远端不存在，保留旧记录作为审计并允许后续写入
        for op in ops:
            op.status = ClusteringGroupStrategyOperation.Status.FAILED
            op.last_error = "remote strategy confirmed absent"
            op.finished_at = timezone.now()
            op.save(update_fields=["status", "last_error", "finished_at", "updated_at", "updated_by"])
        return None, None

    def _start_operation(self, strategy_type: str, operation: str, remark_id: int = 0) -> ClusteringGroupStrategyOperation:
        ownership_key = (
            f"{self.tenant_id}:{self.index_set_id}:{strategy_type}"
            + (f":{remark_id}" if remark_id else "")
        )
        return ClusteringGroupStrategyOperation.objects.create(
            bk_tenant_id=self.tenant_id,
            index_set_id=self.index_set_id,
            bk_biz_id=self._bk_biz_id(),
            strategy_type=strategy_type,
            remark_id=remark_id,
            operation=operation,
            status=ClusteringGroupStrategyOperation.Status.PENDING,
            ownership_key=ownership_key,
        )

    def _finish_operation(self, operation, error=None):
        if operation is None:
            return
        if error is None:
            operation.status = ClusteringGroupStrategyOperation.Status.CONFIRMED
            operation.last_error = ""
            operation.finished_at = timezone.now()
        else:
            operation.last_error = str(error)[:2000]
        operation.save(update_fields=["status", "last_error", "finished_at", "updated_at", "updated_by"])

    def _verify_remote_strategy(self, bk_biz_id: int, strategy_id: int, strategy_type: str, expected_enabled: bool, params: dict, remark_id: int = 0):
        remote = self._read_remote_strategy(bk_biz_id, strategy_id)
        if not remote:
            raise RuntimeError(f"strategy readback missing: {strategy_id}")
        if not self._strategy_owned(remote, strategy_type, remark_id):
            raise RuntimeError(f"strategy readback ownership mismatch: {strategy_id}")
        if bool(remote.get("is_enabled")) != bool(expected_enabled):
            raise RuntimeError(f"strategy readback enabled mismatch: {strategy_id}")
        if strategy_type == StrategiesType.NEW_CLS_strategy:
            config = self._config()
            config_fields = list(config.group_fields or []) if config else []
            expected_dims = set(dict.fromkeys([SIGNATURE_FIELD, *(params.get("_group_fields") or config_fields)]))
            query = remote["items"][0]["query_configs"][0]
            if set(query.get("agg_dimension") or []) != expected_dims:
                raise RuntimeError("new class strategy agg_dimension mismatch")
            if NEW_SERIES_NOTICE_TEMPLATE not in [t.get("message_tmpl") for t in remote["notice"]["config"]["template"]]:
                raise RuntimeError("new class strategy notice template mismatch")
        elif strategy_type == StrategiesType.NORMAL_STRATEGY:
            query = remote["items"][0]["query_configs"][0]
            if set(query.get("agg_dimension") or []) != {SIGNATURE_FIELD}:
                raise RuntimeError("normal strategy agg_dimension mismatch")
            if GROUP_NORMAL_NOTICE_TEMPLATE not in [t.get("message_tmpl") for t in remote["notice"]["config"]["template"]]:
                raise RuntimeError("normal strategy notice template mismatch")
        return remote

    def get_strategy(self, strategy_type: str, strategy_id: int):
        remote = self._read_remote_strategy(self._bk_biz_id(), strategy_id)
        if not remote:
            return {}
        algorithm = remote["items"][0]["algorithms"][0]
        config = algorithm.get("config") or {}
        data = {
            "strategy_id": strategy_id,
            "level": algorithm.get("level"),
            "user_groups": remote["notice"]["user_groups"],
            "label_name": [
                f"LogClustering/Count/{self.index_set_id}",
                f"LogClustering/Group/{self.index_set_id}",
            ],
            "is_enabled": bool(remote.get("is_enabled")),
        }
        if strategy_type == StrategiesType.NEW_CLS_strategy:
            if algorithm.get("type") == NEW_SERIES_ALGORITHM_TYPE:
                data["interval"] = int(config.get("detect_range", 0)) // DAY
                data["threshold"] = config.get(NEW_SERIES_THRESHOLD_CONFIG_KEY, 0) + 1
            else:
                args = config.get("args") or {}
                data["interval"] = args.get("$new_class_interval", "")
                data["threshold"] = args.get("$new_class_alert_th", "")
        else:
            data["sensitivity"] = (config.get("args") or {}).get("$sensitivity", "")
        return data

    def create_or_update_clustering_strategy(self, strategy_type: str, params: dict | None = None):
        params = dict(params or {})
        with group_clustering_lock(self.index_set_id):
            latest_group = LogIndexSet.objects.filter(
                index_set_id=self.index_set_id, is_group=True
            ).first()
            if not latest_group:
                raise ClusteringIndexSetNotExistException(
                    ClusteringIndexSetNotExistException.MESSAGE.format(index_set_id=self.index_set_id)
                )
            binding = SignatureStrategySettings.objects.filter(
                index_set_id=self.index_set_id,
                strategy_type=strategy_type,
                signature="",
            ).first()
            explicit_enabled = params.get("is_enabled")
            if binding is None and explicit_enabled is not True:
                raise ValidationError(_("首次创建组级告警策略必须显式启用"))
            target_enabled = bool(explicit_enabled) if explicit_enabled is not None else bool(binding.enabled)
            if explicit_enabled is True and binding is not None:
                # 显式重启也必须校验路由
                pass
            if target_enabled:
                self._require_route_ready()
            bk_biz_id = self._bk_biz_id()
            pending_remote_id, pending_remote = self._resolve_pending_operation(strategy_type, bk_biz_id)
            original_id = pending_remote_id or (binding.strategy_id if binding else 0)
            remote = pending_remote
            if original_id and remote is None:
                remote = self._read_remote_strategy(bk_biz_id, original_id)
                if remote and not self._strategy_owned(remote, strategy_type):
                    raise ValidationError(_("原告警策略归属不匹配，请先在监控平台核对"))
            if binding is not None and explicit_enabled is None:
                target_enabled = bool(remote.get("is_enabled")) if remote else bool(binding.enabled)
            merged_params = self._merge_existing_params(strategy_type, remote, params) if remote else dict(params)
            operation = None
            try:
                operation = self._start_operation(
                    strategy_type,
                    "update" if original_id else "create",
                )
                if remote and original_id:
                    payload = self._build_payload(
                        strategy_type,
                        merged_params,
                        target_enabled,
                        strategy_id=original_id,
                    )
                    if strategy_type == StrategiesType.NEW_CLS_strategy:
                        payload["items"][0]["algorithms"][0]["config"]["plan_id"] = (
                            remote["items"][0]["algorithms"][0].get("config") or {}
                        ).get("plan_id")
                else:
                    payload = self._build_payload(strategy_type, merged_params, target_enabled)
                if strategy_type == StrategiesType.NEW_CLS_strategy:
                    remote_config = ((remote or {}).get("items") or [{}])[0]
                    remote_plan = None
                    try:
                        remote_plan = remote_config["algorithms"][0]["config"].get("plan_id")
                    except (KeyError, IndexError, TypeError):
                        remote_plan = None
                    if remote_plan is not None:
                        payload["items"][0]["algorithms"][0]["config"]["plan_id"] = remote_plan
                saved = MonitorApi.save_alarm_strategy_v3(params=payload)
                strategy_id = int(saved["id"]) if isinstance(saved, dict) else int(saved)
                operation.remote_strategy_id = strategy_id
                operation.status = ClusteringGroupStrategyOperation.Status.REMOTE_APPLIED
                operation.save(update_fields=["remote_strategy_id", "status", "updated_at", "updated_by"])
                verify_params = dict(merged_params)
                verify_params["_group_fields"] = self._config().group_fields if self._config() else []
                self._verify_remote_strategy(
                    bk_biz_id, strategy_id, strategy_type, target_enabled, verify_params
                )
                with transaction.atomic():
                    config = self._ensure_config()
                    binding_obj = SignatureStrategySettings.objects.filter(
                        index_set_id=self.index_set_id,
                        strategy_type=strategy_type,
                        signature="",
                    ).first()
                    if binding_obj is None:
                        binding_obj = SignatureStrategySettings(
                            index_set_id=self.index_set_id,
                            strategy_type=strategy_type,
                            signature="",
                            bk_biz_id=bk_biz_id,
                        )
                    binding_obj.strategy_id = strategy_id
                    binding_obj.enabled = target_enabled
                    binding_obj.bk_biz_id = bk_biz_id
                    binding_obj.save()
                    if strategy_type == StrategiesType.NEW_CLS_strategy:
                        config.new_cls_strategy_enable = target_enabled
                    else:
                        config.normal_strategy_enable = target_enabled
                    config.save(
                        update_fields=[
                            "new_cls_strategy_enable" if strategy_type == StrategiesType.NEW_CLS_strategy else "normal_strategy_enable",
                            "updated_at",
                            "updated_by",
                        ]
                    )
                    self._finish_operation(operation)
                return {"strategy_id": strategy_id, "label_name": self.labels}
            except Exception as exc:
                if operation is not None:
                    try:
                        self._finish_operation(operation, error=exc)
                    except Exception:
                        logger.exception("record group strategy operation failure error failed")
                raise

    def resave_new_cls_with_fields(self, group_fields: list[str], strategy_id: int, acquire_lock: bool = True):
        """组字段变更时在远端核对并保存唯一匹配的 NewSeries 查询。"""
        if acquire_lock:
            with group_clustering_lock(self.index_set_id):
                return self._resave_new_cls_with_fields_locked(group_fields, strategy_id)
        return self._resave_new_cls_with_fields_locked(group_fields, strategy_id)

    def _resave_new_cls_with_fields_locked(self, group_fields: list[str], strategy_id: int):
        bk_biz_id = self._bk_biz_id()
        pending_id, pending_remote = self._resolve_pending_operation(
            StrategiesType.NEW_CLS_strategy, bk_biz_id
        )
        original_id = pending_id or strategy_id
        remote = pending_remote or self._read_remote_strategy(bk_biz_id, original_id)
        if not remote:
            raise ValidationError(_("未找到组级新类告警策略，无法同步分组字段"))
        if not self._strategy_owned(remote, StrategiesType.NEW_CLS_strategy):
            raise ValidationError(_("组级新类告警策略归属不匹配"))
        merged_params = self._merge_existing_params(StrategiesType.NEW_CLS_strategy, remote, {})
        operation = self._start_operation(StrategiesType.NEW_CLS_strategy, "update")
        try:
            payload = self._build_payload(
                StrategiesType.NEW_CLS_strategy,
                merged_params,
                bool(remote.get("is_enabled")),
                group_fields=group_fields,
                strategy_id=original_id,
            )
            remote_plan = None
            try:
                remote_plan = remote["items"][0]["algorithms"][0]["config"].get("plan_id")
            except (KeyError, IndexError, TypeError):
                remote_plan = None
            if remote_plan is not None:
                payload["items"][0]["algorithms"][0]["config"]["plan_id"] = remote_plan
            saved = MonitorApi.save_alarm_strategy_v3(params=payload)
            strategy_id = int(saved["id"]) if isinstance(saved, dict) else int(saved)
            operation.remote_strategy_id = strategy_id
            operation.status = ClusteringGroupStrategyOperation.Status.REMOTE_APPLIED
            operation.save(update_fields=["remote_strategy_id", "status", "updated_at", "updated_by"])
            verify_params = {**merged_params, "_group_fields": group_fields}
            self._verify_remote_strategy(
                bk_biz_id,
                strategy_id,
                StrategiesType.NEW_CLS_strategy,
                bool(remote.get("is_enabled")),
                verify_params,
            )
            self._finish_operation(operation)
        except Exception as exc:
            self._finish_operation(operation, error=exc)
            raise

    def delete_strategy(self, strategy_type: str):
        with group_clustering_lock(self.index_set_id):
            binding = SignatureStrategySettings.objects.filter(
                index_set_id=self.index_set_id,
                strategy_type=strategy_type,
                signature="",
            ).first()
            if not binding or not binding.strategy_id:
                return ""
            bk_biz_id = self._bk_biz_id()
            pending_id, pending_remote = self._resolve_pending_operation(strategy_type, bk_biz_id)
            strategy_id = pending_id or int(binding.strategy_id)
            remote = pending_remote or self._read_remote_strategy(bk_biz_id, strategy_id)
            if remote and not self._strategy_owned(remote, strategy_type):
                raise ValidationError(_("告警策略归属不匹配，禁止删除"))
            operation = self._start_operation(strategy_type, "delete")
            try:
                operation.remote_strategy_id = strategy_id
                operation.save(update_fields=["remote_strategy_id", "updated_at", "updated_by"])
                if remote:
                    MonitorApi.delete_alarm_strategy_v3(
                        params={"bk_biz_id": bk_biz_id, "ids": [strategy_id]}
                    )
                if self._read_remote_strategy(bk_biz_id, strategy_id):
                    raise RuntimeError(f"strategy still exists after delete: {strategy_id}")
                with transaction.atomic():
                    SignatureStrategySettings.objects.filter(
                        index_set_id=self.index_set_id,
                        strategy_type=strategy_type,
                        signature="",
                    ).delete()
                    config = self._config()
                    if config:
                        if strategy_type == StrategiesType.NEW_CLS_strategy:
                            config.new_cls_strategy_enable = False
                        else:
                            config.normal_strategy_enable = False
                        config.save(
                            update_fields=[
                                "new_cls_strategy_enable" if strategy_type == StrategiesType.NEW_CLS_strategy else "normal_strategy_enable",
                                "updated_at",
                                "updated_by",
                            ]
                        )
                    self._finish_operation(operation)
                return str(strategy_id)
            except Exception as exc:
                self._finish_operation(operation, error=exc)
                raise

    def _ensure_notice_group(self, owners: list[str], remark_id: int, existing_id: int = 0) -> int:
        bk_biz_id = self._bk_biz_id()
        if existing_id:
            groups = MonitorApi.search_user_groups(
                {"bk_biz_ids": [bk_biz_id], "ids": [existing_id]}
            ) or []
            if groups:
                group = groups[0]
                if settings.USE_NEW_MONITOR_APIGATEWAY:
                    MonitorApi.save_notice_group(
                        params={
                            "id": existing_id,
                            "name": group.get("name") or f"{self.group_name}#{remark_id}_日志聚类告警组",
                            "bk_biz_id": bk_biz_id,
                            "duty_arranges": [
                                {"users": [{"type": "user", "id": owner} for owner in owners]}
                            ],
                            "alert_notice": DEFAULT_ALERT_NOTICE,
                            "action_notice": DEFAULT_ACTION_NOTICE,
                        }
                    )
                else:
                    MonitorApi.save_notice_group(
                        params={
                            "id": existing_id,
                            "bk_biz_id": bk_biz_id,
                            "notice_receiver": [{"type": "user", "id": owner} for owner in owners],
                        }
                    )
                return existing_id
        created = MonitorUtils.save_notice_group(
            bk_biz_id=bk_biz_id,
            name=f"{self.group_name}#{remark_id}_日志聚类告警组",
            message="",
            notice_receiver=[{"type": "user", "id": owner} for owner in owners],
            notice_way=DEFAULT_NOTICE_WAY,
        )
        return int(created["id"])

    def _build_pattern_payload(self, remark: ClusteringRemark, owners: list[str], notice_group_id: int, enabled: bool, strategy_id=None):
        groups = remark.groups or {}
        dimensions = [SIGNATURE_FIELD, *groups.keys()]
        conditions = [
            {
                "key": SIGNATURE_FIELD,
                "dimension_name": SIGNATURE_FIELD,
                "value": [remark.signature],
                "method": "eq",
                "condition": "and",
            }
        ] + [
            {
                "key": field,
                "dimension_name": field,
                "value": [value],
                "method": "eq",
                "condition": "and",
            }
            for field, value in groups.items()
        ]
        query = {
            **self._build_query_config(dimensions, conditions),
            "agg_method": "COUNT",
            "metric_field": "_index",
            "custom_event_name": "",
            "bkmonitor_strategy_id": "_index",
            "alert_name": "_index",
        }
        item = {
            "name": f"COUNT({self.group_name})",
            "no_data_config": DEFAULT_NO_DATA_CONFIG,
            "target": [],
            "expression": DEFAULT_EXPRESSION,
            "functions": [],
            "origin_sql": "",
            "query_configs": [query],
            "algorithms": DEFAULT_ALGORITHMS,
        }
        notice = self._build_notice(
            [notice_group_id],
            dimensions,
            GROUP_PATTERN_NOTICE_TEMPLATE,
            signals=["abnormal", "recovered", "closed"],
        )
        payload = {
            "type": "monitor",
            "bk_biz_id": self._bk_biz_id(),
            "scenario": DEFAULT_SCENARIO,
            "name": f"{self.group_name}#{remark.id}_日志聚类数量告警",
            "labels": self.labels,
            "is_enabled": enabled,
            "items": [item],
            "detects": [{**DETECTS[0], "trigger_config": TRIGGER_CONFIG}],
            "actions": [],
            "notice": notice,
        }
        if strategy_id:
            payload["id"] = strategy_id
        return payload

    def create_or_update_pattern_strategy(self, params: dict):
        strategy_type = "pattern"
        with group_clustering_lock(self.index_set_id):
            latest_group = LogIndexSet.objects.filter(
                index_set_id=self.index_set_id, is_group=True
            ).first()
            if not latest_group:
                raise ClusteringIndexSetNotExistException(
                    ClusteringIndexSetNotExistException.MESSAGE.format(index_set_id=self.index_set_id)
                )
            enabled = bool(params.get("strategy_enabled"))
            config = self._config()
            bk_biz_id = self._bk_biz_id()
            if enabled:
                if config is None:
                    config = self._ensure_config()
                from apps.feature_toggle.handlers.toggle import FeatureToggleObject
                from apps.feature_toggle.plugins.constants import BKDATA_CLUSTERING_TOGGLE

                toggle = FeatureToggleObject.toggle(BKDATA_CLUSTERING_TOGGLE)
                allow_inherit = is_remark_group_inherit_allowed(
                    (toggle.feature_config if toggle else {}) or {}, self._config().bk_biz_id
                )
                remark_obj = ClusteringRemark.materialize_inherited_remark(
                    bk_biz_id=self._config().bk_biz_id,
                    signature=params["signature"],
                    origin_pattern=params.get("origin_pattern") or "",
                    groups=params.get("groups") or {},
                    group_fields=list(config.group_fields or []),
                    allow_inherit=allow_inherit,
                )
            else:
                remark_obj = (
                    ClusteringRemark.get_exact_remark(
                        config.bk_biz_id,
                        params["signature"],
                        params.get("origin_pattern") or "",
                        params.get("groups") or {},
                    )
                    if config
                    else None
                )
            if not remark_obj:
                if enabled:
                    raise ClusteringOwnersNotExistException()
                return {"strategy_id": None}
            if enabled and not remark_obj.owners:
                raise ClusteringOwnersNotExistException()
            binding_snapshot = ClusteringGroupPatternStrategy.objects.filter(
                index_set_id=self.index_set_id, remark_id=remark_obj.id
            ).first()
            if enabled:
                self._require_route_ready()
            pending_id, pending_remote = self._resolve_pending_operation(
                strategy_type, bk_biz_id, remark_id=remark_obj.id
            )
            original_id = pending_id or (binding_snapshot.strategy_id if binding_snapshot else 0)
            if binding_snapshot is None and not enabled and not pending_id:
                return {"strategy_id": None}
            operation = self._start_operation(
                strategy_type, "enable" if enabled else "disable", remark_obj.id
            )
            remote_id = 0
            try:
                with transaction.atomic():
                    locked_remark = ClusteringRemark.objects.select_for_update().get(pk=remark_obj.pk)
                    binding = (
                        ClusteringGroupPatternStrategy.objects.select_for_update()
                        .filter(index_set_id=self.index_set_id, remark_id=locked_remark.id)
                        .first()
                    )
                    if enabled and not locked_remark.owners:
                        raise ClusteringOwnersNotExistException()
                    remote = pending_remote
                    if original_id and remote is None:
                        remote = self._read_remote_strategy(bk_biz_id, original_id)
                        if remote and not self._strategy_owned(remote, strategy_type, locked_remark.id):
                            raise ValidationError(_("原单 Pattern 策略归属不匹配"))
                    if original_id and remote is None and not enabled:
                        remote_id = original_id
                        if binding:
                            binding.strategy_enabled = False
                            binding.save(update_fields=["strategy_enabled", "updated_at", "updated_by"])
                    else:
                        notice_group_id = binding.notice_group_id if binding else 0
                        if not enabled and remote:
                            # 停用只切换开关，保留已绑定的通知组、模板和参数
                            payload = copy.deepcopy(remote)
                            payload["is_enabled"] = False
                            payload["id"] = remote.get("id", original_id)
                            if not notice_group_id:
                                remote_user_groups = (remote.get("notice") or {}).get("user_groups") or []
                                notice_group_id = int(remote_user_groups[0]) if remote_user_groups else 0
                        else:
                            notice_group_id = self._ensure_notice_group(
                                list(locked_remark.owners or []),
                                locked_remark.id,
                                existing_id=notice_group_id,
                            )
                            payload = self._build_pattern_payload(
                                locked_remark,
                                list(locked_remark.owners or []),
                                notice_group_id,
                                enabled,
                                strategy_id=original_id if remote else None,
                            )
                        saved = MonitorApi.save_alarm_strategy_v3(params=payload)
                        remote_id = int(saved["id"]) if isinstance(saved, dict) else int(saved)
                        verified = self._read_remote_strategy(bk_biz_id, remote_id)
                        if not verified:
                            raise RuntimeError(f"pattern strategy readback missing: {remote_id}")
                        if not self._strategy_owned(verified, strategy_type, locked_remark.id):
                            raise RuntimeError("pattern strategy ownership mismatch")
                        if bool(verified.get("is_enabled")) != enabled:
                            raise RuntimeError("pattern strategy enabled mismatch")
                        if enabled:
                            query = verified["items"][0]["query_configs"][0]
                            expected_dims = {SIGNATURE_FIELD, *(locked_remark.groups or {}).keys()}
                            if set(query.get("agg_dimension") or []) != expected_dims:
                                raise RuntimeError("pattern strategy agg_dimension mismatch")
                            templates = [t.get("message_tmpl") for t in verified["notice"]["config"]["template"]]
                            if GROUP_PATTERN_NOTICE_TEMPLATE not in templates:
                                raise RuntimeError("pattern strategy template mismatch")
                        if binding is None:
                            binding = ClusteringGroupPatternStrategy(
                                index_set_id=self.index_set_id, remark_id=locked_remark.id
                            )
                        binding.strategy_id = remote_id
                        binding.strategy_enabled = enabled
                        binding.notice_group_id = notice_group_id
                        binding.save()
                operation.remote_strategy_id = remote_id
                operation.status = ClusteringGroupStrategyOperation.Status.REMOTE_APPLIED
                operation.save(update_fields=["remote_strategy_id", "status", "updated_at", "updated_by"])
                self._finish_operation(operation)
                return {"strategy_id": remote_id}
            except Exception as exc:
                if remote_id:
                    operation.remote_strategy_id = remote_id
                    operation.status = ClusteringGroupStrategyOperation.Status.REMOTE_APPLIED
                    operation.save(
                        update_fields=["remote_strategy_id", "status", "updated_at", "updated_by"]
                    )
                self._finish_operation(operation, error=exc)
                raise
