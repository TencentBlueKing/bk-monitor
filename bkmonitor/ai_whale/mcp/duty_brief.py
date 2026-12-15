"""First-party duty alert triage and exact deduplicated statistics for AI Whale MCP."""

from __future__ import annotations

import logging
import time
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from typing import Any

from ai_whale.mcp.contracts import (
    ALERT_ID_RE,
    SCHEMA_VERSION,
    build_web_url,
    format_shanghai_iso,
    sanitize_untrusted_text,
)
from ai_whale.mcp.identity import WhaleActor, authorize_observability_tool, resolve_authorized_business
from ai_whale.mcp.settings import DUTY_TIMEOUT_SECONDS

logger = logging.getLogger("ai_whale")

_COMPOSITE_PAGE_SIZE = 1000
_MAX_COMPOSITE_PAGES = 50
_SEVERITY_KEYS = ("1", "2", "3", "unknown")


def _severity_key(value: Any) -> str:
    if isinstance(value, int) and not isinstance(value, bool) and value in {1, 2, 3}:
        return str(value)
    if isinstance(value, str) and value.strip() in {"1", "2", "3"}:
        return value.strip()
    return "unknown"


def _int_timestamp(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int | float):
        return int(value / 1000) if value > 10_000_000_000 else int(value)
    if isinstance(value, str) and value.isascii() and value.isdigit():
        return _int_timestamp(int(value))
    return None


def _priority_sort_key(row: dict[str, Any]) -> tuple:
    # Unshielded first, higher severity (smaller number) first, unacked first, newer first, id tie-break.
    shield_rank = 0 if row.get("is_shielded") is False else (1 if row.get("is_shielded") is None else 2)
    sev = row.get("severity")
    sev_rank = sev if isinstance(sev, int) and sev in {1, 2, 3} else 99
    ack_rank = 0 if row.get("is_ack") is False else (1 if row.get("is_ack") is None else 2)
    begin_ts = row.get("_begin_ts") or 0
    return (shield_rank, sev_rank, ack_rank, -begin_ts, str(row.get("alert_id") or ""))


def _project_priority_item(doc: dict[str, Any], bk_biz_id: int) -> dict[str, Any]:
    alert_id = str(doc.get("id") or "")
    extra = doc.get("extra_info") if isinstance(doc.get("extra_info"), dict) else {}
    begin_ts = _int_timestamp(doc.get("first_anomaly_time")) or _int_timestamp(doc.get("begin_time"))
    latest_ts = _int_timestamp(doc.get("latest_time")) or _int_timestamp(doc.get("update_time"))
    sev = doc.get("severity")
    sev_val = sev if isinstance(sev, int) and not isinstance(sev, bool) and sev in {1, 2, 3} else None
    is_shielded = doc.get("is_shielded") if isinstance(doc.get("is_shielded"), bool) else None
    is_ack = doc.get("is_ack") if isinstance(doc.get("is_ack"), bool) else None
    is_handled = doc.get("is_handled") if isinstance(doc.get("is_handled"), bool) else None
    is_recovering = bool(extra.get("is_recovering")) if isinstance(extra, dict) else False
    return {
        "alert_id": alert_id,
        "alert_name": sanitize_untrusted_text(doc.get("alert_name"), max_length=120),
        "severity": sev_val,
        "status": "ABNORMAL",
        "is_recovering": is_recovering,
        "is_shielded": is_shielded,
        "is_ack": is_ack,
        "is_handled": is_handled,
        "strategy_id": doc.get("strategy_id") if isinstance(doc.get("strategy_id"), int) else None,
        "begin_time": format_shanghai_iso(begin_ts),
        "latest_time": format_shanghai_iso(latest_ts),
        "web_url": build_web_url(bk_biz_id, alert_id=alert_id) if ALERT_ID_RE.fullmatch(alert_id) else None,
        "_begin_ts": begin_ts or 0,
    }


def _strip_internal_fields(item: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in item.items() if not k.startswith("_")}


def _query_deduplicated_active_alerts(
    *,
    tenant_id: str,
    bk_biz_id: int,
    start_ts: int,
    end_ts: int,
    severity: list[int] | None = None,
    keyword: str = "",
    deadline: float,
) -> tuple[list[dict[str, Any]], bool, list[str]]:
    """Page window candidates, then select their latest copies across all indices."""
    from elasticsearch_dsl import Q

    from bkmonitor.documents import AlertDocument

    warnings: list[str] = []
    search = AlertDocument.search(all_indices=True).filter("term", **{"event.bk_biz_id": bk_biz_id})
    if tenant_id:
        search = search.filter("term", bk_tenant_id=tenant_id)
    candidates = search.filter("term", status="ABNORMAL").filter(
        Q("range", begin_time={"lte": end_ts})
        & (Q("range", end_time={"gte": start_ts}) | ~Q("exists", field="end_time"))
    )
    source_fields = [
        "id",
        "bk_tenant_id",
        "event.bk_biz_id",
        "alert_name",
        "severity",
        "status",
        "is_shielded",
        "is_ack",
        "is_handled",
        "strategy_id",
        "begin_time",
        "first_anomaly_time",
        "end_time",
        "latest_time",
        "update_time",
        "extra_info.is_recovering",
    ]

    def fetch_page(query, *, after=None, latest=False):
        remaining = deadline - time.monotonic()
        if remaining <= 0.2:
            warnings.append("值班告警统计达到时间预算，仅返回已扫描部分的局部统计。")
            return None
        page = query.extra(size=0, track_total_hits=False, timeout=f"{max(1, int(remaining))}s")
        agg = page.aggs.bucket(
            "by_alert_id",
            "composite",
            size=_COMPOSITE_PAGE_SIZE,
            sources=[{"alert_id": {"terms": {"field": "id", "order": "desc"}}}],
            **({"after": after} if after else {}),
        )
        if latest:
            agg.metric(
                "latest_doc",
                "top_hits",
                size=1,
                sort=[{"update_time": {"order": "desc"}}],
                _source={"includes": source_fields},
            )
        try:
            response = page.execute()
        except Exception as exc:
            logger.warning("Whale duty brief ES query failed: error_type=%s", type(exc).__name__)
            warnings.append("告警检索服务响应异常，无法确认完整统计总数。")
            return None
        shards = getattr(response, "_shards", None)
        if not shards or getattr(shards, "total", 0) <= 0 or getattr(shards, "failed", 0):
            warnings.append("部分告警索引分片未确认，统计结果可能不完整。")
        if getattr(response, "timed_out", False) or time.monotonic() >= deadline:
            warnings.append("告警索引查询超时，统计结果可能不完整。")
        result = getattr(getattr(response, "aggregations", None), "by_alert_id", None)
        buckets = getattr(result, "buckets", None)
        try:
            if isinstance(buckets, str | bytes | Mapping):
                raise TypeError
            buckets = list(buckets)
        except TypeError:
            warnings.append("告警聚合桶格式无效，无法确认精确统计。")
            return None
        cursor = getattr(result, "after_key", None)
        return buckets, cursor.to_dict() if hasattr(cursor, "to_dict") else cursor

    docs: list[dict[str, Any]] = []
    after_key = None
    for _page in range(_MAX_COMPOSITE_PAGES):
        page = fetch_page(candidates, after=after_key)
        if page is None:
            break
        buckets, cursor = page
        if not buckets:
            break
        ids = set()
        for bucket in buckets:
            key = getattr(bucket, "key", None)
            alert_id = key.get("alert_id") if isinstance(key, dict) else getattr(key, "alert_id", None)
            if type(alert_id) not in (str, int) or not alert_id:
                warnings.append("部分候选告警缺少标识，统计结果可能不完整。")
                continue
            ids.add(str(alert_id))
        if not ids:
            break
        # The second query must NOT inherit the time or status filters. A more
        # recent recovered copy can be outside the selected time window.
        latest = fetch_page(search.filter("terms", id=sorted(ids)), latest=True)
        if latest is None:
            break
        for bucket in latest[0]:
            hits = getattr(getattr(bucket, "latest_doc", None), "hits", None)
            hit_list = getattr(hits, "hits", None)
            if not hit_list:
                continue
            hit = hit_list[0]
            src = hit.to_dict() if hasattr(hit, "to_dict") else dict(hit)
            src = src.get("_source", src)
            doc_id = str(src.get("id") or "")
            if doc_id not in ids:
                warnings.append("告警快照与候选标识不匹配，统计结果可能不完整。")
                continue
            # Defensive tenant/biz isolation check on returned hits.
            ev_biz = (
                (src.get("event") or {}).get("bk_biz_id")
                if isinstance(src.get("event"), dict)
                else src.get("bk_biz_id")
            )
            if ev_biz is not None and str(ev_biz) != str(bk_biz_id):
                continue
            if tenant_id and src.get("bk_tenant_id") and str(src.get("bk_tenant_id")) != str(tenant_id):
                continue
            ids.remove(doc_id)
            if src.get("status") != "ABNORMAL":
                continue
            begin = _int_timestamp(src.get("begin_time"))
            end = _int_timestamp(src.get("end_time"))
            if (begin is not None and begin > end_ts) or (end is not None and end < start_ts):
                continue
            # Apply mutable filters AFTER choosing the latest copy per alert ID.
            if severity and src.get("severity") not in severity:
                continue
            if keyword:
                needle = keyword.strip().casefold()
                if needle and needle not in str(src.get("alert_name") or "").casefold():
                    continue
            docs.append(src)

        if ids:
            warnings.append("部分候选告警缺少最新文档快照，统计结果降级为局部统计。")
        if not cursor or len(buckets) < _COMPOSITE_PAGE_SIZE:
            break
        if cursor == after_key:
            warnings.append("告警分页未推进，统计结果可能不完整。")
            break
        after_key = cursor
    else:
        warnings.append("活跃告警数量超出单次全量扫描上限，仅返回已扫描部分的局部统计。")

    return docs, not warnings, list(dict.fromkeys(warnings))


def render_duty_brief_text(
    *,
    bk_biz_id: int,
    lookback_hours: int,
    stats: dict[str, Any],
    priority_alerts: list[dict[str, Any]],
    filtered: bool = False,
) -> str:
    """Render a strictly template-based brief_text interpolating ONLY trusted numbers, enums, and alert IDs."""
    scope_prefix = "（已按指定条件筛选）" if filtered else ""
    if not stats["exact"]:
        inspected = stats["inspected_active_count"]
        return (
            f"业务 {bk_biz_id} 近 {lookback_hours} 小时值班概览{scope_prefix}未取得完整全量统计"
            f"（已扫描活跃告警 {inspected} 条），请缩小时间窗或筛选条件复核。"
        )

    active_total = stats["active_total"]
    if active_total == 0:
        if filtered:
            return f"业务 {bk_biz_id} 在当前筛选条件下无匹配的未恢复告警（回溯窗口 {lookback_hours} 小时，不代表业务全局无告警）。"
        return f"业务 {bk_biz_id} 当前无未恢复告警（回溯窗口 {lookback_hours} 小时）。"

    started = stats["started_in_window"]
    actionable = stats["actionable_total"]
    sev = stats["by_severity"]
    shield = stats["by_shield"]
    ack = stats["by_ack"]

    lines = [
        (
            f"业务 {bk_biz_id} 当前未恢复告警 {active_total} 条"
            f"（近 {lookback_hours} 小时新发 {started} 条，恢复观察 {stats['recovering']} 条）。"
        ),
        (
            f"级别分布：致命 {sev['1']}、预警 {sev['2']}、提醒 {sev['3']}"
            + (f"、未知 {sev['unknown']}" if sev["unknown"] else "")
            + f"；未屏蔽 {shield['unshielded']} / 已屏蔽 {shield['shielded']}"
            + f"；未确认 {ack['unacknowledged']} / 已确认 {ack['acknowledged']}。"
        ),
        f"待优先处置（未屏蔽且未确认）共 {actionable} 条。",
    ]
    top_ids = [
        item["alert_id"] for item in priority_alerts[:3] if ALERT_ID_RE.fullmatch(str(item.get("alert_id") or ""))
    ]
    if top_ids:
        lines.append(f"建议优先核查告警 ID：{', '.join(top_ids)}。")
    return "\n".join(lines)


def get_duty_brief(
    actor: WhaleActor,
    *,
    bk_biz_id: Any = None,
    bk_biz_name: str = "",
    lookback_hours: int = 24,
    limit: int = 5,
    severity: list[int] | None = None,
    keyword: str = "",
    query_fn=None,
) -> dict[str, Any]:
    """Run one-hop duty alert triage for an authorized business."""
    space, resolution_err = resolve_authorized_business(actor, bk_biz_id=bk_biz_id, bk_biz_name=bk_biz_name)
    if resolution_err is not None:
        return {"schema_version": SCHEMA_VERSION, **resolution_err}

    target_biz = space["bk_biz_id"]
    # Enforce exact alarm-query IAM permission (`using_alarm_mcp` / native `view_event_v2`) before ES access.
    authorize_observability_tool(actor, target_biz, "list_alerts", resource_context={"bk_biz_id": target_biz})

    now_dt = datetime.now(timezone.utc)
    start_dt = now_dt - timedelta(hours=lookback_hours)
    start_ts = int(start_dt.timestamp())
    end_ts = int(now_dt.timestamp())
    deadline = time.monotonic() + DUTY_TIMEOUT_SECONDS

    fetcher = query_fn or _query_deduplicated_active_alerts
    docs, exact, warnings = fetcher(
        tenant_id=actor.tenant_id,
        bk_biz_id=target_biz,
        start_ts=start_ts,
        end_ts=end_ts,
        severity=severity,
        keyword=keyword,
        deadline=deadline,
    )

    by_severity = {k: 0 for k in _SEVERITY_KEYS}
    by_shield = {"shielded": 0, "unshielded": 0, "unknown": 0}
    by_ack = {"acknowledged": 0, "unacknowledged": 0, "unknown": 0}
    started_in_window = 0
    recovering = 0
    actionable_total = 0

    projected = [_project_priority_item(doc, target_biz) for doc in docs]
    for item in projected:
        by_severity[_severity_key(item.get("severity"))] += 1
        if item["is_shielded"] is True:
            by_shield["shielded"] += 1
        elif item["is_shielded"] is False:
            by_shield["unshielded"] += 1
        else:
            by_shield["unknown"] += 1

        if item["is_ack"] is True:
            by_ack["acknowledged"] += 1
        elif item["is_ack"] is False:
            by_ack["unacknowledged"] += 1
        else:
            by_ack["unknown"] += 1

        if item["is_recovering"]:
            recovering += 1
        if item["_begin_ts"] >= start_ts:
            started_in_window += 1
        if item["is_shielded"] is False and item["is_ack"] is False:
            actionable_total += 1

    projected.sort(key=_priority_sort_key)
    priority_alerts = [_strip_internal_fields(item) for item in projected[:limit]]

    statistics = {
        "active_total": len(projected) if exact else None,
        "inspected_active_count": len(projected),
        "started_in_window": started_in_window if exact else None,
        "recovering": recovering if exact else None,
        "by_severity": by_severity if exact else None,
        "by_shield": by_shield if exact else None,
        "by_ack": by_ack if exact else None,
        "actionable_total": actionable_total if exact else None,
        "exact": exact,
    }

    filtered = bool(severity or (keyword or "").strip())
    brief_text = render_duty_brief_text(
        bk_biz_id=target_biz,
        lookback_hours=lookback_hours,
        stats=statistics,
        priority_alerts=priority_alerts,
        filtered=filtered,
    )

    return {
        "schema_version": SCHEMA_VERSION,
        "status": "ok" if exact else "partial",
        "scope": {
            "bk_biz_id": target_biz,
            "space_uid": space["space_uid"],
            "space_name": space["space_name"],
            "display_name": space["display_name"],
        },
        "window": {
            "lookback_hours": lookback_hours,
            "start": format_shanghai_iso(start_ts),
            "end": format_shanghai_iso(end_ts),
        },
        "statistics": statistics,
        "priority_alerts": priority_alerts,
        "brief_text": brief_text,
        "partial": not exact,
        "warnings": warnings,
    }
