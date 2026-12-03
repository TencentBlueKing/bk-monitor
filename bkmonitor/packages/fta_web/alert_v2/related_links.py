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
from typing import TypedDict

from bkmonitor.documents import AlertDocument
from bkmonitor.utils.alert_drilling import (
    build_log_search_url,
    get_alert_dimensions,
    get_log_clustering_info,
    get_log_clustering_time_range,
    get_log_search_time_range,
)
from constants.alert import APMTargetType, AlertRedirectType
from constants.apm import ApmAlertHelper
from fta_web.alert_v2.target import APMServiceTarget

logger = logging.getLogger(__name__)


class RelatedLink(TypedDict):
    type: str
    text: str
    url: str
    display: bool


def _get_log_links(alert: AlertDocument, target: APMServiceTarget) -> list[RelatedLink]:
    log_targets = target.list_related_log_targets()
    if not log_targets:
        return []

    default_window = get_log_search_time_range(alert.first_anomaly_time or alert.event.time)
    clustering_type, clustering_index = get_log_clustering_info(alert.strategy or {})
    clustering_window = get_log_clustering_time_range(alert, clustering_type) if clustering_type else None
    kind = AlertRedirectType.LOG_SEARCH
    links: list[RelatedLink] = []
    for index in log_targets:
        index_id = index["index_set_id"]
        start, end = clustering_window if clustering_window and str(index_id) == clustering_index else default_window
        keyword = index.get("keyword") or ""
        url = build_log_search_url(
            bk_biz_id=index.get("bk_biz_id") or alert.event.bk_biz_id,
            index_set_id=index_id,
            start_time=start,
            end_time=end,
            keyword=keyword,
            addition=index.get("addition") or [],
            search_mode="ui" if keyword.strip() in ("", "*") else None,
        )
        text = f"{kind.label} ({index.get('index_set_name') or index_id})"
        links.append({"type": kind.value, "text": text, "url": url, "display": False})
    return links


def get_alert_related_links(alert: AlertDocument) -> list[RelatedLink]:
    """根据当前告警的 APM 服务目标生成详情下钻链接。"""
    event = alert.event
    if event.target_type != APMTargetType.SERVICE or not event.time:
        return []

    target = APMServiceTarget(alert)
    apm_targets = target.list_related_apm_targets()
    if not apm_targets:
        return []

    dimensions = {**get_alert_dimensions(alert), **apm_targets[0]}
    strategy = alert.strategy or {}
    links: list[RelatedLink] = []
    for kind, get_url in (
        (AlertRedirectType.APM_RPC, ApmAlertHelper.get_rpc_url),
        (AlertRedirectType.APM_TRACE, ApmAlertHelper.get_trace_url),
    ):
        url = get_url(event.bk_biz_id, strategy, dimensions, event.time, alert.duration or 60)
        if url:
            links.append(
                {"type": kind.value, "text": kind.label, "url": url, "display": kind == AlertRedirectType.APM_RPC}
            )

    try:
        links.extend(_get_log_links(alert, target))
    except Exception:
        logger.exception("Failed to build related log links for alert %s", alert.id)
    return links
