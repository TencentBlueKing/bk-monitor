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
from itertools import product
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


# 空维度在聚类分桶里同时包含空串和字段缺失，最多对 3 个空维度展开（至多 8 组 OR），
# 超过上限时降级跳过空维度，避免组合爆炸或下推正则扫描。
_MAX_EMPTY_DIMENSION_EXPANSION = 3


def _is_empty_dimension_value(value: Any) -> bool:
    return value in ("", None)


def _extract_sample_field(sample: dict[str, Any], field: str) -> Any:
    if field in sample:
        return sample[field]
    if "." not in field:
        return None
    current: Any = sample
    for part in field.split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


def _clustering_conditions(sensitivity: str, signatures: list[str], dimensions: dict[str, Any]) -> list[dict[str, Any]]:
    """构造聚类关联日志回查条件，兼容空串与缺失字段并限制条件展开规模。"""
    signature = {"key": sensitivity, "method": "eq", "value": signatures}
    fixed = []
    empty_fields = []
    for field, value in dimensions.items():
        if _is_empty_dimension_value(value):
            empty_fields.append(field)
        else:
            fixed.append({"key": field, "method": "eq", "value": [value]})

    if not empty_fields or len(empty_fields) > _MAX_EMPTY_DIMENSION_EXPANSION:
        return [signature, *fixed]

    # UQ 平铺条件按 OR 分组，每组均保留聚类签名和所有非空维度。
    conditions = []
    for methods in product(("eq", "nexists"), repeat=len(empty_fields)):
        conditions.append({**signature, "condition": "or"} if conditions else dict(signature))
        conditions.extend(dict(item) for item in fixed)
        conditions.extend(
            {"key": field, "method": method, "value": [""]} for field, method in zip(empty_fields, methods)
        )
    return conditions


def _clustering_addition(dimensions: dict[str, Any], sample: dict[str, Any] | None) -> list[dict[str, Any]]:
    """构造日志检索与聚类详情的 addition（仅支持 AND）。

    对空维度优先按最新样本还原实际字段状态；无样本或样本中该字段非空（如超限降级）时跳过，
    避免下推无效空串匹配导致检索或 pattern 查询为空。
    """
    addition = []
    for field, value in dimensions.items():
        if _is_empty_dimension_value(value):
            if sample is None:
                continue
            sample_value = _extract_sample_field(sample, field)
            if sample_value is None:
                addition.append({"field": field, "operator": "does not exists", "value": [""]})
            elif sample_value == "":
                addition.append({"field": field, "operator": "=", "value": [""]})
            continue

        if not isinstance(value, str | list):
            value = [str(value)]
        addition.append({"field": field, "operator": "=", "value": value})
    return addition


def _match_pattern_group(pattern: dict[str, Any], group_by: list[str], dimensions: dict[str, Any]) -> bool:
    """按日志平台的 "|" 拼接口径核对 search_pattern 返回的分组是否与当前告警维度一致。"""
    if not group_by or "group" not in pattern:
        return True

    pattern_group = pattern["group"]
    if not isinstance(pattern_group, list):
        return False

    expected = [
        "" if _is_empty_dimension_value(dimensions.get(field)) else str(dimensions.get(field)) for field in group_by
    ]
    actual = ["" if _is_empty_dimension_value(value) else str(value) for value in pattern_group]
    # 日志平台先按 "|" 拼接 group_values[1:] 再按 "|" 切分（单空分组折叠为 []），
    # 重新拼接后比对可同时兼容单空分组 [] 与维度值本身含 "|" 的场景。
    return "|".join(actual) == "|".join(expected)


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
    dimensions = {
        dimension_field: dimension_value
        for dimension_field, dimension_value in dimensions.items()
        if dimension_field not in builtin_dimension_fields
    }
    empty_fields = [field for field, value in dimensions.items() if _is_empty_dimension_value(value)]
    omitted_empty_fields = empty_fields if len(empty_fields) > _MAX_EMPTY_DIMENSION_EXPANSION else []

    # 查询关联日志，最多展示1条
    record = None
    # 小型化告警的 signature 维度就是签名，无需从日志字段中提取。
    log_signature = str(signatures[0]) if is_signature_field and signatures else None
    try:
        log_data_source = load_data_source(DataSourceLabel.BK_LOG_SEARCH, DataTypeLabel.LOG).init_by_query_config(
            {
                "index_set_id": index_set_id,
                "result_table_id": "",
                "agg_condition": _clustering_conditions(sensitivity, signatures, dimensions),
            },
            bk_biz_id=alert.event.bk_biz_id,
        )
        log_data_source.order_by = [f"{log_data_source.time_field} desc"]
        uq: UnifyQuery = UnifyQuery(bk_biz_id=alert.event.bk_biz_id, data_sources=[log_data_source], expression="")
        # 显式指定降序，确保 limit=1 取到最接近告警时间的最新日志
        logs, __ = uq.query_log(start_time * 1000, end_time * 1000, limit=1)
        if logs:
            sample = logs[0]
            # 超限降级省略了空维度条件时，先校验样本确实属于当前空维度分组，避免串展其他分组日志。
            if not any(
                not _is_empty_dimension_value(_extract_sample_field(sample, field)) for field in omitted_empty_fields
            ):
                record = sample
                for key in record.copy():
                    if key.startswith("__dist_") or (is_signature_field and key in SIGNATURE_RECORD_FIELDS):
                        # 获取pattern
                        if key == sensitivity and not is_signature_field:
                            log_signature = record[key]
                        # 去掉数据签名相关字段，精简显示内容
                        record.pop(key)

    except Exception as e:
        logger.exception(f"get alert[{alert.id}] log clustering new class log error: {e}")

    dimension_addition = _clustering_addition(dimensions, record)
    record = record or {}
    addition = [{"field": sensitivity, "operator": "=", "value": ",".join(map(str, signatures))}, *dimension_addition]
    params = {
        "bizId": alert.event.bk_biz_id,
        "addition": json.dumps(addition),
        "start_time": start_time_str,
        "end_time": end_time_str,
    }
    # 拼接查询链接
    record["bklog_link"] = f"{settings.BKLOGSEARCH_HOST}#/retrieve/{index_set_id}?{urlencode(params)}"
    is_group = f"LogClustering/Group/{index_set_id}" in (alert.strategy.get("labels") or [])
    if is_group:
        # 组内子集的聚类字段可能不同，普通 log 字段不能作为兜底样例。
        record["log"] = ""

    if log_signature:
        try:
            pattern_params = {
                "bk_biz_id": alert.event.bk_biz_id,
                "addition": [{"field": sensitivity, "operator": "=", "value": log_signature}, *dimension_addition],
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

            if is_group:
                pattern_params["include_origin_log"] = True
            patterns = api.log_search.search_pattern(pattern_params)
            matched_patterns = [pattern for pattern in patterns if _match_pattern_group(pattern, group_by, dimensions)]
            if not matched_patterns:
                return json.dumps(record, ensure_ascii=False)
            log_pattern = matched_patterns[0]
            record["pattern"] = log_pattern["pattern"]
            # 若维度值含 "|" 导致多条分组拼接结果碰撞，仅保留同签名模板，避免串写负责人和备注。
            if len(matched_patterns) == 1:
                if is_group:
                    record["log"] = log_pattern.get("origin_log") or ""
                record["owners"] = ",".join(log_pattern["owners"])
                if log_pattern["remark"]:
                    remark = log_pattern["remark"][-1]
                    record["remark_text"] = remark["remark"]
                    record["remark_user"] = remark["username"]
                    # 获取备注创建时间字符串
                    record["remark_time"] = (
                        arrow.get(remark["create_time"] / 1000).to("local").format("YYYY-MM-DD HH:mm")
                    )
        except Exception as e:
            logger.exception(f"get alert[{alert.id}] signature[{log_signature}] log clustering new pattern error: {e}")

    content = json.dumps(record, ensure_ascii=False)
    return content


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
