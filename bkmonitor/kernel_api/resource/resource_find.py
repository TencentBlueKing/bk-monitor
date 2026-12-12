"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import re
import time

from rest_framework import serializers

from bkmonitor.iam import Permission
from bkmonitor.models.metric_list_cache import MetricListCache
from bkmonitor.strategy.new_strategy import parse_metric_id
from bkmonitor.utils.request import get_request_tenant_id
from kernel_api.resource.alert import ensure_alert_belongs_to_biz
from kernel_api.resource.apm import ListApmApplicationResource
from kernel_api.resource.log_search import GetIndexSetListResource
from kernel_api.resource.mcp_response import MCPResource as Resource
from kernel_api.resource.metric_find_diagnostic import (
    DEFAULT_CANDIDATE_LIMIT,
    GAUGE_SUM_SUFFIXES,
    MAX_CANDIDATE_LIMIT,
    ensure_alert_access_strict,
    execute_diagnostic_find_metrics,
)
from monitor_web.strategies.resources.v2 import GetMetricListV2Resource

PROMQL_METRIC_NAME = re.compile(r"[a-zA-Z_:][a-zA-Z0-9_:]*")
PROMQL_LABEL_NAME = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]*")
# 没有默认维度时，按常见实体维度挑一个做聚合，避免模板直接把所有序列压成一条。
GROUP_BY_CANDIDATES = ("service_name", "bk_target_ip", "pod_name", "pod", "namespace", "instance")
# 主机类告警维度使用 ip/bk_cloud_id，指标标签是 bk_target_ip/bk_target_cloud_id。
ALERT_DIMENSION_ALIASES = {"ip": "bk_target_ip", "bk_cloud_id": "bk_target_cloud_id"}
ALERT_LOOKBACK_SECONDS = 1800
MAX_QUERY_SECONDS = 86400
APM_SWITCHES = ("is_enabled_trace", "is_enabled_metric", "is_enabled_log", "is_enabled_profiling")
METRIC_FIELDS = (
    "metric_id",
    "metric_field",
    "metric_field_name",
    "result_table_id",
    "result_table_name",
    "data_source_label",
    "data_label",
    "related_name",
    "unit",
    "description",
    "promql_metric",
)


def _escape_label_value(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def infer_metric_type(metric: dict) -> str:
    """MetricListCache 不记录指标类型，只能按数据源和指标名后缀推断。"""
    if metric["data_source_label"] == "bk_monitor" and metric["result_table_id"].startswith(
        ("system.", "uptimecheck.")
    ):
        # 采集器内置的主机、拨测指标上报的是周期值。
        return "gauge"
    field = metric["metric_field"].lower()
    if field.endswith("_bucket"):
        return "histogram"
    if field.endswith(GAUGE_SUM_SUFFIXES):
        return "gauge"
    if field.endswith(("_total", "_count", "_sum")):
        return "counter"
    return "gauge"


def _selector(name: str, label_filters: dict[str, str]) -> str:
    labels = [f'{key}="{_escape_label_value(value)}"' for key, value in label_filters.items()]
    if PROMQL_METRIC_NAME.fullmatch(name):
        return f"{name}{{{', '.join(labels)}}}" if labels else name
    # 结果表 ID 可含 "-" 等字符，裸写指标名无法解析，改用 __name__ 选择器。
    return "{" + ", ".join([f'__name__="{_escape_label_value(name)}"', *labels]) + "}"


def build_promql_templates(metric: dict, label_filters: dict[str, str] | None = None) -> list[dict]:
    """按推断的指标类型生成可直接交给 execute_range_query 的 PromQL。"""
    name = metric.get("promql_metric")
    if not name:
        return []
    dimensions = [dimension["id"] for dimension in metric.get("dimensions") or []]
    filters = {key: value for key, value in (label_filters or {}).items() if key in dimensions}
    group_by = [d for d in metric.get("default_dimensions") or [] if d in dimensions and d != "le"][:2]
    group_by = group_by or [d for d in GROUP_BY_CANDIDATES if d in dimensions][:1]
    selector = _selector(name, filters)
    metric_type = infer_metric_type(metric)

    def agg(op: str, expr: str, labels: list[str] = group_by) -> str:
        return f"{op} by ({', '.join(labels)}) ({expr})" if labels else f"{op}({expr})"

    if metric_type == "histogram":
        return [
            {
                "name": f"p{quantile}",
                "description": f"P{quantile} 分位值",
                "promql": f"histogram_quantile(0.{quantile}, {agg('sum', f'rate({selector}[5m])', ['le', *group_by])})",
            }
            for quantile in (99, 95)
        ]
    if metric_type == "counter":
        return [
            {"name": "rate", "description": "每秒速率", "promql": agg("sum", f"rate({selector}[5m])")},
            {"name": "increase", "description": "5 分钟增量", "promql": agg("sum", f"increase({selector}[5m])")},
        ]
    templates = [
        {"name": "avg", "description": "平均值", "promql": agg("avg", selector)},
        {"name": "max", "description": "最大值", "promql": agg("max", selector)},
    ]
    if group_by:
        templates.append(
            {"name": "top10", "description": "最高的 10 个", "promql": f"topk(10, {agg('avg', selector)})"}
        )
    return templates


def _alert_label_filters(alert) -> dict[str, str]:
    """只取指标标签（tags.*）和主机维度，告警目标类字段不是指标标签。"""
    filters = {}
    for dimension in getattr(alert, "dimensions", None) or []:
        item = dimension.to_dict() if hasattr(dimension, "to_dict") else dict(dimension)
        key, value = str(item.get("key") or ""), item.get("value")
        if key.startswith("tags."):
            key = key[len("tags.") :]
        elif key in ALERT_DIMENSION_ALIASES:
            key = ALERT_DIMENSION_ALIASES[key]
        else:
            continue
        if value not in (None, "") and PROMQL_LABEL_NAME.fullmatch(key) and not key.startswith("__"):
            filters[key] = str(value)
    return filters


def _alert_metric_ids(alert) -> list[str]:
    """event.metric 混有 "AVG(...)" 等展示文本，只保留可解析的指标 ID。"""
    metric_ids = []
    for metric_id in getattr(getattr(alert, "event", None), "metric", None) or []:
        try:
            parsed = parse_metric_id(str(metric_id))
        except IndexError:
            continue
        if parsed.get("metric_field"):
            metric_ids.append(str(metric_id))
    return metric_ids


def _alert_strategy_promqls(alert) -> list[str]:
    """PromQL 策略的 event.metric 只有展示文本，原始查询要从策略快照取。"""
    items = (getattr(alert, "strategy", None) or {}).get("items") or []
    query_configs = (items[0].get("query_configs") or []) if items else []
    return [config["promql"] for config in query_configs if isinstance(config, dict) and config.get("promql")]


def _ensure_alert_access(bk_biz_id: int) -> None:
    """告警名称和维度属于告警数据，指标权限之外还需要告警查看权限；IAM 异常时严格失败关闭。"""
    ensure_alert_access_strict(bk_biz_id, permission_cls=Permission)


def _alert_context(bk_biz_id: int, alert_id: str) -> dict:
    _ensure_alert_access(bk_biz_id)
    alert = ensure_alert_belongs_to_biz(bk_biz_id, alert_id)
    metric_ids = _alert_metric_ids(alert)
    start_time = int(alert.begin_time) - ALERT_LOOKBACK_SECONDS
    # execute_range_query 单次最多 1 天；长告警保留开始阶段，便于看异常起点。
    end_time = min(int(alert.end_time or 0) or int(time.time()), start_time + MAX_QUERY_SECONDS)
    return {
        "alert_id": str(alert.id),
        "alert_name": alert.alert_name,
        "strategy_id": alert.strategy_id,
        "metric_ids": metric_ids,
        "related_tables": sorted(
            {table for table in (parse_metric_id(m).get("result_table_id") for m in metric_ids) if table}
        ),
        "strategy_promqls": _alert_strategy_promqls(alert),
        "label_filters": _alert_label_filters(alert),
        "time_range": {"start_time": start_time, "end_time": end_time},
    }


class FindMetricsResource(Resource):
    """按关键字、结果表或告警查找业务可见的时序指标，并附带 PromQL 模板。"""

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        keyword = serializers.CharField(label="关键字", required=False, allow_blank=True, default="", max_length=256)
        table_id = serializers.CharField(label="结果表ID", required=False, allow_blank=True, default="", max_length=512)
        alert_id = serializers.CharField(label="告警ID", required=False, allow_blank=True, default="", max_length=64)
        data_source_label = serializers.ListField(
            label="数据源", child=serializers.CharField(max_length=64), required=False, default=list, max_length=10
        )
        page = serializers.IntegerField(label="页码", min_value=1, default=1)
        page_size = serializers.IntegerField(label="每页条数", min_value=1, max_value=50, default=20)
        mode = serializers.ChoiceField(
            label="检索模式",
            choices=("legacy", "diagnostic"),
            required=False,
            default="legacy",
        )
        candidate_limit = serializers.IntegerField(
            label="每组候选上限",
            min_value=1,
            max_value=MAX_CANDIDATE_LIMIT,
            required=False,
            default=DEFAULT_CANDIDATE_LIMIT,
        )
        include_all_templates = serializers.BooleanField(label="返回全部模板", required=False, default=False)
        window_page = serializers.IntegerField(label="时间分段页码", min_value=1, required=False, default=1)
        entity_ref = serializers.CharField(
            label="指定实体引用", required=False, allow_blank=True, default="", max_length=256
        )

    def perform_request(self, validated_request_data):
        params = validated_request_data
        if params.get("mode") == "diagnostic":
            return execute_diagnostic_find_metrics(
                params,
                permission_cls=Permission,
                ensure_alert_fn=ensure_alert_belongs_to_biz,
                now_fn=time.time,
            )
        bk_biz_id = params["bk_biz_id"]
        alert = _alert_context(bk_biz_id, params["alert_id"]) if params["alert_id"] else None

        conditions = []
        if params["keyword"]:
            conditions.append({"key": "query", "value": [params["keyword"]]})
        if params["table_id"]:
            conditions.append({"key": "result_table_id", "value": [params["table_id"]]})
        alert_only = alert is not None and not conditions
        if alert_only:
            # 只给告警时返回告警自身的指标；同表其他指标用 related_tables 里的 table_id 继续查。
            conditions.append({"key": "metric_id", "value": alert["metric_ids"]})
        # 空的 metric_id 条件会被选择器忽略并返回全部指标，这里直接返回空结果。
        no_alert_metric = alert_only and not alert["metric_ids"]
        items, total = ([], 0) if no_alert_metric else self._search(bk_biz_id, conditions, params)

        label_filters = alert["label_filters"] if alert else {}
        metrics = []
        for item in items:
            metric = {field: item.get(field, "") for field in METRIC_FIELDS}
            metric["dimensions"] = [dimension["id"] for dimension in item.get("dimensions") or []]
            metric["metric_type"] = infer_metric_type(item)
            metric["promql_templates"] = build_promql_templates(item, label_filters)
            metrics.append(metric)

        result = {"total": total, "page": params["page"], "page_size": params["page_size"], "metrics": metrics}
        if alert:
            result["alert"] = alert
        return result

    @staticmethod
    def _search(bk_biz_id: int, conditions: list[dict], params: dict) -> tuple[list[dict], int]:
        # 复用指标选择器的过滤、排序、分页和 PromQL 名称生成；只查时序指标，不触发缓存刷新。
        selector = GetMetricListV2Resource
        query = selector().validate_request_data(
            {
                "bk_biz_id": bk_biz_id,
                "data_type_label": "time_series",
                "data_source_label": params["data_source_label"],
                "conditions": conditions,
                "page": params["page"],
                "page_size": params["page_size"],
            }
        )
        metrics = MetricListCache.objects.filter(bk_tenant_id=get_request_tenant_id(), bk_biz_id__in=[0, bk_biz_id])
        metrics = selector.filter_by_conditions(metrics, query)
        metrics = selector.data_type_filter(metrics, query)
        metrics = selector.data_source_filter(metrics, query)
        metrics, total = selector.page_filter(metrics, query)
        return selector.get_metric_list(bk_biz_id, metrics), total


class KeywordPageSerializer(serializers.Serializer):
    bk_biz_id = serializers.IntegerField(label="业务ID")
    keyword = serializers.CharField(label="关键字", required=False, allow_blank=True, default="", max_length=256)
    page = serializers.IntegerField(label="页码", min_value=1, default=1)
    page_size = serializers.IntegerField(label="每页条数", min_value=1, max_value=100, default=20)


def _keyword_page(items: list[dict], params: dict, texts) -> dict:
    """上游只给全量目录，这里按关键字（不区分大小写）过滤后分页。"""
    keyword = params["keyword"].lower()
    if keyword:
        items = [item for item in items if any(keyword in str(text).lower() for text in texts(item))]
    offset = (params["page"] - 1) * params["page_size"]
    return {
        "total": len(items),
        "page": params["page"],
        "page_size": params["page_size"],
        "items": items[offset : offset + params["page_size"]],
    }


class FindIndexSetsResource(Resource):
    """按名称、ID、结果表或标签查找业务下的日志索引集，只返回定位字段。"""

    RequestSerializer = KeywordPageSerializer

    def perform_request(self, validated_request_data):
        result = GetIndexSetListResource().request(bk_biz_id=validated_request_data["bk_biz_id"])
        items = [
            {
                "index_set_id": item.get("index_set_id"),
                "index_set_name": item.get("index_set_name"),
                "scenario_id": item.get("scenario_id"),
                "scenario_name": item.get("scenario_name"),
                "is_group": item.get("is_group"),
                "space_uid": item.get("space_uid"),
                "result_table_ids": [
                    i.get("result_table_id") for i in item.get("indices") or [] if isinstance(i, dict)
                ],
                "tags": [tag.get("name") for tag in item.get("tags") or [] if isinstance(tag, dict)],
                "searchable": (item.get("permission") or {}).get("search_log_v2"),
            }
            for item in result or []
            if isinstance(item, dict)
        ]
        return _keyword_page(
            items,
            validated_request_data,
            lambda item: [item["index_set_id"], item["index_set_name"], *item["result_table_ids"], *item["tags"]],
        )


class FindApmApplicationsResource(Resource):
    """按应用名、别名或描述查找业务下的 APM 应用；不返回上报 Token 等配置。"""

    RequestSerializer = KeywordPageSerializer

    def perform_request(self, validated_request_data):
        result = ListApmApplicationResource().request(bk_biz_id=validated_request_data["bk_biz_id"])
        items = [
            {
                "application_id": item.get("id", item.get("application_id")),
                "app_name": item.get("app_name"),
                "app_alias": item.get("app_alias"),
                "description": item.get("description"),
                **{key: item.get(key) for key in APM_SWITCHES},
            }
            for item in result or []
            if isinstance(item, dict)
        ]
        return _keyword_page(
            items, validated_request_data, lambda item: [item["app_name"], item["app_alias"], item["description"]]
        )
