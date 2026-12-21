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
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlencode

import arrow
from django.conf import settings

from bkmonitor.data_source import load_data_source, DataSource, UnifyQuery
from bkmonitor.documents import AlertDocument
from bkmonitor.models import Event, QueryConfigModel
from bkmonitor.utils.alert_drilling import (
    CLUSTERING_SIGNATURE_FIELD,
    ClusteringType,
    get_alert_query_config_or_none,
    get_log_clustering_filter_dict,
    get_log_clustering_info,
    get_log_clustering_time_range,
)
from bkmonitor.utils import time_tools
from constants.data_source import DataSourceLabel, DataTypeLabel, GrayUnifyQueryDataSources

__all__ = ["get_event_relation_info", "get_alert_relation_info"]

from core.drf_resource import api

logger = logging.getLogger("fta_action.run")

# 小型化聚类结果里的签名元数据字段，关联日志展示时去掉。
SIGNATURE_RECORD_FIELDS = {CLUSTERING_SIGNATURE_FIELD, "__log_signature", "__log_cluster_publish_revision"}


def get_event_relation_info(event: Event):
    """
    获取事件最近的日志
    1. 自定义事件：查询事件关联的最近一条事件信息
    2. 日志关键字：查询符合条件的一条日志信息
    """
    query_config = (
        QueryConfigModel.objects.filter(strategy_id=event.strategy_id)
        .values("data_source_label", "data_type_label", "config")
        .first()
    )

    # 关联日志信息目前固定单指标
    if not query_config or (query_config["data_source_label"], query_config["data_type_label"]) not in (
        (DataSourceLabel.BK_MONITOR_COLLECTOR, DataTypeLabel.LOG),
        (DataSourceLabel.BK_LOG_SEARCH, DataTypeLabel.LOG),
        (DataSourceLabel.BK_LOG_SEARCH, DataTypeLabel.TIME_SERIES),
        (DataSourceLabel.CUSTOM, DataTypeLabel.EVENT),
    ):
        return ""

    bk_biz_id: int = event.bk_biz_id
    query_config: dict[str, Any] = event.origin_config["items"][0]["query_configs"][0]
    dimensions: dict[str, str] = event.origin_alarm.get("data", {}).get("dimensions", {})
    content = get_data_source_log(
        bk_biz_id, query_config, dimensions, int(event.latest_anomaly_record.source_time.timestamp())
    )
    return content[: settings.EVENT_RELATED_INFO_LENGTH] if settings.EVENT_RELATED_INFO_LENGTH else content


def get_alert_relation_info(alert: AlertDocument, length_limit=True, query_config=None):
    """
    获取事件最近的日志
    1. 自定义事件：查询事件关联的最近一条事件信息
    2. 日志关键字：查询符合条件的一条日志信息
    3. 第三方告警源： 查询符合条件的一条告警信息

    :param query_config: 调用方预取的 QueryConfigModel 数据（含 data_source_label / data_type_label），
                         传入时跳过 DB 查询，适用于批量场景。
    """
    if not alert.strategy:
        return ""

    content = ""
    if query_config is None:
        query_config = (
            QueryConfigModel.objects.filter(strategy_id=alert.strategy["id"])
            .values("data_source_label", "data_type_label")
            .first()
        )

    has_group_marker, group_index_set_id = get_log_group_marker(alert.strategy, get_alert_query_config_or_none(alert))
    if has_group_marker:
        content = get_alert_info_for_log_clustering_group(alert, group_index_set_id)
        if length_limit:
            content = content[: settings.EVENT_RELATED_INFO_LENGTH] if settings.EVENT_RELATED_INFO_LENGTH else content
        return content

    alert_info_getters: dict[str, Callable[[AlertDocument, str], str]] = {
        ClusteringType.COUNT: get_alert_info_for_log_clustering_count,
        ClusteringType.NEW_CLASS: get_alert_info_for_log_clustering_new_class,
    }
    clustering_type, clustering_index_set_id = get_log_clustering_info(alert.strategy)
    if clustering_type and clustering_index_set_id and clustering_type in alert_info_getters:
        content = alert_info_getters[clustering_type](alert, clustering_index_set_id)

    # 关联日志信息目前固定单指标
    if (
        not content
        and query_config
        and (query_config["data_source_label"], query_config["data_type_label"])
        in (
            (DataSourceLabel.BK_MONITOR_COLLECTOR, DataTypeLabel.LOG),
            (DataSourceLabel.BK_LOG_SEARCH, DataTypeLabel.LOG),
            (DataSourceLabel.BK_LOG_SEARCH, DataTypeLabel.TIME_SERIES),
            (DataSourceLabel.CUSTOM, DataTypeLabel.EVENT),
            (DataSourceLabel.BK_FTA, DataTypeLabel.EVENT),
        )
    ):
        content = get_alert_relation_info_for_log(alert, not length_limit)

    if length_limit:
        content = content[: settings.EVENT_RELATED_INFO_LENGTH] if settings.EVENT_RELATED_INFO_LENGTH else content
    return content


def get_alert_info_for_log_clustering_count(alert: AlertDocument, index_set_id: str):
    query_config: dict[str, Any] | None = get_alert_query_config_or_none(alert)
    time_range: tuple[int, int] | None = get_log_clustering_time_range(alert, ClusteringType.COUNT)
    if query_config is None or time_range is None:
        return ""

    start_time, end_time = time_range
    group_by = query_config.get("agg_dimension", [])

    try:
        dimensions = alert.origin_alarm["data"]["dimensions"]
    except Exception as e:
        logger.exception("[get_alert_info_for_log_clustering_count] get dimension error: %s", e)
        return ""

    extra_filter_dict: dict[str, list[str]] = get_log_clustering_filter_dict(
        alert, ClusteringType.COUNT, start_time, end_time
    )
    if not extra_filter_dict:
        return ""

    return get_clustering_log(alert, index_set_id, start_time, end_time, extra_filter_dict, group_by, dimensions)


def get_alert_info_for_log_clustering_new_class(alert: AlertDocument, index_set_id: str):
    """
    get_alert_relation_info_for_log_clustering_new_class
    """
    query_config: dict[str, Any] | None = get_alert_query_config_or_none(alert)
    if not query_config:
        return ""

    time_range: tuple[int, int] | None = get_log_clustering_time_range(alert, ClusteringType.NEW_CLASS)
    if not time_range:
        return ""

    start_time, end_time = time_range
    group_by = query_config.get("agg_dimension", [])
    try:
        dimensions = alert.origin_alarm["data"]["dimensions"]
    except Exception as e:
        logger.exception("[get_alert_info_for_log_clustering_new_class] get dimension error: %s", e)
        dimensions = {}

    extra_filter_dict: dict[str, list[str]] = get_log_clustering_filter_dict(
        alert, ClusteringType.NEW_CLASS, start_time, end_time
    )
    if not extra_filter_dict:
        return ""

    return get_clustering_log(alert, index_set_id, start_time, end_time, extra_filter_dict, group_by, dimensions)


def get_clustering_log(
    alert: AlertDocument,
    index_set_id: str,
    start_time: int,
    end_time: int,
    extra_filter_dict: dict[str, list[str]],
    group_by: list[str],
    dimensions: dict[str, Any],
):
    start_time_str = time_tools.utc2biz_str(start_time)
    end_time_str = time_tools.utc2biz_str(end_time)

    sensitivity, signatures = next(iter(extra_filter_dict.items()))
    is_signature_field: bool = sensitivity == CLUSTERING_SIGNATURE_FIELD
    builtin_dimension_fields = ["sensitivity", "signature", "__dist_05"]

    addition = [{"field": sensitivity, "operator": "=", "value": ",".join(str(signature) for signature in signatures)}]
    addition.extend(
        [
            {"field": dimension_field, "operator": "=", "value": dimension_value}
            for dimension_field, dimension_value in dimensions.items()
            if dimension_field not in builtin_dimension_fields
        ]
    )
    params = {
        "bizId": alert.event.bk_biz_id,
        "addition": json.dumps(addition),
        "start_time": start_time_str,
        "end_time": end_time_str,
    }

    # 拼接查询链接
    bklog_link = f"{settings.BKLOGSEARCH_HOST}#/retrieve/{index_set_id}?{urlencode(params)}"

    # 查询关联日志，最多展示1条
    record = {}
    # 小型化告警的 signature 维度就是签名，无需从日志字段中提取。
    log_signature = str(signatures[0]) if is_signature_field and signatures else None
    try:
        log_data_source = load_data_source(DataSourceLabel.BK_LOG_SEARCH, DataTypeLabel.LOG).init_by_query_config(
            {
                "index_set_id": index_set_id,
                "result_table_id": "",
                "agg_condition": [{"key": sensitivity, "method": "eq", "value": signatures}]
                + [
                    {"key": dimension_field, "method": "eq", "value": [dimension_value]}
                    for dimension_field, dimension_value in dimensions.items()
                    if dimension_field not in builtin_dimension_fields
                ],
            },
            bk_biz_id=alert.event.bk_biz_id,
        )
        log_data_source.order_by = [f"{log_data_source.time_field} desc"]
        uq: UnifyQuery = UnifyQuery(bk_biz_id=alert.event.bk_biz_id, data_sources=[log_data_source], expression="")
        # 显式指定降序，确保 limit=1 取到最接近告警时间的最新日志
        logs, __ = uq.query_log(start_time * 1000, end_time * 1000, limit=1)
        if logs:
            record = logs[0]
            for key in record.copy():
                if key.startswith("__dist_") or (is_signature_field and key in SIGNATURE_RECORD_FIELDS):
                    # 获取pattern
                    if key == sensitivity and not is_signature_field:
                        log_signature = record[key]
                    # 去掉数据签名相关字段，精简显示内容
                    record.pop(key)

    except Exception as e:
        logger.exception(f"get alert[{alert.id}] log clustering new class log error: {e}")

    record["bklog_link"] = bklog_link

    if log_signature:
        try:
            addition = [{"field": sensitivity, "operator": "=", "value": log_signature}]
            # 增加聚类分组告警维度值作为查询条件
            addition.extend(
                [
                    {"field": dimension_field, "operator": "=", "value": dimension_value}
                    for dimension_field, dimension_value in dimensions.items()
                    if dimension_field not in builtin_dimension_fields
                ]
            )
            pattern_params = {
                "bizId": alert.event.bk_biz_id,
                "addition": addition,
                "start_time": start_time_str,
                "end_time": end_time_str,
                "index_set_id": index_set_id,
                "show_new_pattern": False,
            }
            # 小型化只有单一档位，由日志平台使用默认值。
            if not is_signature_field:
                pattern_params["pattern_level"] = sensitivity.lstrip("__dist_")
            # 增加聚类分组参数
            group_by = [group for group in group_by if group not in builtin_dimension_fields]
            if group_by:
                pattern_params["group_by"] = group_by
                record["group_by"] = group_by

            patterns = api.log_search.search_pattern(pattern_params)
            log_pattern = patterns[0]
            record["pattern"] = log_pattern["pattern"]
            record["owners"] = ",".join(log_pattern["owners"])
            if log_pattern["remark"]:
                remark = log_pattern["remark"][-1]
                record["remark_text"] = remark["remark"]
                record["remark_user"] = remark["username"]
                # 获取备注创建时间字符串
                record["remark_time"] = arrow.get(remark["create_time"] / 1000).to("local").format("YYYY-MM-DD HH:mm")
        except Exception as e:
            logger.exception(f"get alert[{alert.id}] signature[{log_signature}] log clustering new pattern error: {e}")

    content = json.dumps(record, ensure_ascii=False)
    return content



GROUP_ALLOWED_FIELDS = (
    "bklog_link",
    "pattern",
    "owners",
    "remark_text",
    "remark_user",
    "remark_time",
    "group_by",
    "log",
)


def _normalize_strategy_label(label) -> str:
    return str(label or "").strip("/")


def get_log_group_marker(strategy: dict[str, Any], query_config: dict[str, Any] | None) -> tuple[bool, str]:
    """识别索引组聚类策略标记并核对 Count/Group 标签与查询目标一致。"""
    labels = [_normalize_strategy_label(label) for label in strategy.get("labels") or []]
    group_ids = set()
    count_ids = set()
    has_group = False
    for label in labels:
        parts = label.split("/")
        if len(parts) == 3 and parts[0] == "LogClustering" and parts[1] == "Group" and parts[2].isdigit():
            has_group = True
            group_ids.add(parts[2])
        elif len(parts) == 3 and parts[0] == "LogClustering" and parts[1] == "Count" and parts[2].isdigit():
            count_ids.add(parts[2])
    if not has_group:
        return False, ""
    if len(group_ids) != 1 or count_ids != group_ids:
        return True, ""
    group_id = next(iter(group_ids))
    if not query_config or str(query_config.get("index_set_id") or "") != group_id:
        return True, ""
    return True, group_id


def get_alert_info_for_log_clustering_group(alert: AlertDocument, group_index_set_id: str) -> str:
    """组级告警只通过组 Pattern 接口组装结构化关联信息，不回落原始日志兜底。"""
    if not group_index_set_id:
        return "{}"
    query_config = get_alert_query_config_or_none(alert)
    if not query_config or str(query_config.get("index_set_id") or "") != str(group_index_set_id):
        return "{}"
    time_range = get_log_clustering_time_range(alert, ClusteringType.COUNT)
    if not time_range:
        return "{}"
    start_time, end_time = time_range
    dimensions = (alert.origin_alarm or {}).get("data", {}).get("dimensions")
    if not isinstance(dimensions, dict) or not dimensions:
        return "{}"
    signature = dimensions.get("signature")
    if signature in (None, ""):
        return "{}"
    signature = str(signature)
    builtin_fields = {"signature", "sensitivity", "__dist_05"}
    group_by = [
        field
        for field in query_config.get("agg_dimension") or []
        if field not in builtin_fields and field not in ("", None)
    ]
    group_values = []
    for field in group_by:
        if field not in dimensions or dimensions[field] is None:
            return "{}"
        group_values.append(str(dimensions[field]))
    record: dict[str, Any] = {}
    addition = [
        {"field": "signature", "operator": "=", "value": signature},
        *[
            {"field": field, "operator": "=", "value": value}
            for field, value in zip(group_by, group_values)
        ],
    ]
    params = {
        "bizId": alert.event.bk_biz_id,
        "addition": json.dumps(addition),
        "start_time": time_tools.utc2biz_str(start_time),
        "end_time": time_tools.utc2biz_str(end_time),
    }
    record["bklog_link"] = f"{settings.BKLOGSEARCH_HOST}#/retrieve/{group_index_set_id}?{urlencode(params)}"
    if group_by:
        record["group_by"] = group_by
    record["log"] = ""
    pattern_params = {
        "bizId": alert.event.bk_biz_id,
        "addition": addition,
        "start_time": time_tools.utc2biz_str(start_time),
        "end_time": time_tools.utc2biz_str(end_time),
        "index_set_id": group_index_set_id,
        "show_new_pattern": False,
        "include_origin_log": True,
        "size": 1,
    }
    if group_by:
        pattern_params["group_by"] = group_by
    try:
        patterns = api.log_search.search_pattern(pattern_params)
    except Exception as e:  # pylint: disable=broad-except
        logger.exception("[get_alert_info_for_log_clustering_group] search pattern error: %s", e)
        patterns = []
    matched_row = None
    for row in patterns or []:
        if not isinstance(row, dict):
            continue
        if str(row.get("signature") or "") != signature:
            continue
        row_group = [str(value) for value in row.get("group") or []]
        if row_group != group_values:
            continue
        matched_row = row
        break
    if matched_row:
        record["pattern"] = matched_row.get("pattern") or ""
        record["owners"] = ",".join(str(owner) for owner in matched_row.get("owners") or [])
        remark_list = matched_row.get("remark") or []
        if remark_list:
            remark = remark_list[-1]
            if isinstance(remark, dict):
                record["remark_text"] = remark.get("remark") or ""
                record["remark_user"] = remark.get("username") or ""
                create_time = remark.get("create_time")
                if create_time is not None:
                    try:
                        record["remark_time"] = (
                            arrow.get(create_time / 1000).to("local").format("YYYY-MM-DD HH:mm")
                        )
                    except Exception:
                        record["remark_time"] = ""
        if matched_row.get("origin_log_resolved"):
            record["log"] = matched_row.get("origin_log") or ""
    # 只输出协议允许字段并返回非空序列化记录，避免调用方继续走通用日志查询
    record = {key: record[key] for key in GROUP_ALLOWED_FIELDS if key in record}
    return json.dumps(record, ensure_ascii=False)

def get_alert_relation_info_for_log(alert: AlertDocument, is_raw=False):
    bk_biz_id: int = alert.event.bk_biz_id
    retry_interval = settings.DELAY_TO_GET_RELATED_INFO_INTERVAL
    query_config: dict[str, Any] = alert.strategy["items"][0]["query_configs"][0]
    dimensions: dict[str, str] = alert.origin_alarm.get("data", {}).get("dimensions", {})
    try:
        content = get_data_source_log(bk_biz_id, query_config, dimensions, alert.event.time, is_raw)
        if content:
            return content
        logger.info("alert(%s) related info is empty, try again after %s ms", alert.id, retry_interval)
    except BaseException as error:
        logger.error("alert(%s) related info failed: %s, try again after %s ms", alert.id, str(error), retry_interval)

    # 当第一次获取失败之后，再重新获取一次
    time.sleep(retry_interval / 1000)
    return get_data_source_log(bk_biz_id, query_config, dimensions, alert.event.time, is_raw)


def get_data_source_log(
    bk_biz_id: int, query_config: dict[str, Any], dimensions: dict[str, str], source_time: int, is_raw=False
) -> str:
    """
    查询指定数据源日志
    :param bk_biz_id: 业务 ID
    :param query_config: 查询配置
    :param dimensions: 告警维度
    :param source_time: 异常事件时间戳
    :param is_raw:
    :return:
    """

    data_source_key: tuple[str, str] = (query_config["data_source_label"], query_config["data_type_label"])
    data_source: DataSource = load_data_source(*data_source_key).init_by_query_config(query_config, bk_biz_id=bk_biz_id)
    data_source.filter_dict.update(
        {
            key: value
            for key, value in dimensions.items()
            if key in query_config.get("agg_dimension", []) and value not in ("", None)
        }
    )

    # 查询时间为事件开始到5个周期后
    interval: int = query_config.get("agg_interval", 60)
    start_time = int(source_time) - 5 * interval
    end_time = int(source_time) + interval
    if data_source_key in GrayUnifyQueryDataSources:
        # 支持 UnifyQuery 的数据源通过 UnifyQuery 模块进行查询，以支持多数据源联合查询的灰度能力。
        uq: UnifyQuery = UnifyQuery(bk_biz_id=bk_biz_id, data_sources=[data_source], expression="")
        records, __ = uq.query_log(start_time * 1000, end_time * 1000, limit=1)
    else:
        records, __ = data_source.query_log(start_time=start_time * 1000, end_time=end_time * 1000, limit=1)

    if not records:
        return ""

    record = records[0]
    if data_source_key in ((DataSourceLabel.BK_LOG_SEARCH, DataTypeLabel.LOG),):
        index_set_id = query_config["index_set_id"]
        start_time_str = time_tools.utc2biz_str(start_time)
        end_time_str = time_tools.utc2biz_str(end_time)
        addition = [
            {"field": dimension_field, "operator": "=", "value": dimension_value}
            for dimension_field, dimension_value in dimensions.items()
            if dimension_field in query_config.get("agg_dimension", []) and dimension_value not in ("", None)
        ]
        params = {
            "bizId": bk_biz_id,
            "addition": json.dumps(addition),
            "start_time": start_time_str,
            "end_time": end_time_str,
            "keyword": query_config["query_string"],
        }
        # 如果为指定不截断原始关联信息，则拼接查询链接
        if is_raw:
            bklog_link = f"{settings.BKLOGSEARCH_HOST}#/retrieve/{index_set_id}?{urlencode(params)}"
            record["bklog_link"] = bklog_link
    if query_config["data_source_label"] in [DataSourceLabel.BK_MONITOR_COLLECTOR, DataSourceLabel.CUSTOM]:
        content = record["event"]["content"]
    elif query_config["data_source_label"] == DataSourceLabel.BK_FTA:
        content = record["description"]
    else:
        content = json.dumps(record, ensure_ascii=False)
    return content
