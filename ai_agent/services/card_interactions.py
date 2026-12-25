"""Server-trusted card interaction builders for @blueking/ai-whale-cards."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import ipaddress
import json
import re
import time
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

from django.conf import settings

from ai_agent.services.agent_trace import valid_trace_id
from ai_agent.services.generative_ui import normalize_bk_biz_id

_SPAN_ID_RE = re.compile(r"^[0-9a-f]{16}$")
_APP_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,50}$")
_K8S_CLUSTER_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
_K8S_RESOURCE_RE = re.compile(r"^[^\s<>'\"`,\x00-\x1f\x7f]{1,253}$")
_POSITIVE_ID_RE = re.compile(r"^[1-9][0-9]{0,18}$")
_ALERT_ID_RE = re.compile(r"^[0-9]{1,32}$")
_CLOUD_ID_RE = re.compile(r"^[0-9]{1,10}$")
_SAFE_SITE_PATH_RE = re.compile(r"^/(?!/)[^\\\s?#<>'\"\x00-\x1f\x7f]*$")
_SAFE_HOST_NETLOC_RE = re.compile(r"^[A-Za-z0-9.-]+(?::[0-9]{1,5})?$")
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")
_RAW_CHAT_BAD_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_TRACE_KEYWORD_RE = re.compile(r"(?i)(?:trace|span|调用链|链路)")
_EVENT_K8S_TARGET_RE = re.compile(
    r"^(?P<cluster>[A-Za-z0-9_.-]{1,128})/"
    r"(?:(?P<ns>[A-Za-z0-9_.-]{1,128})/(?P<kind>Pod|Service|Deployment|StatefulSet|DaemonSet|Job|CronJob)/(?P<name>[A-Za-z0-9_.-]{1,253})"
    r"|Node/(?P<node>[A-Za-z0-9_.-]{1,253}))$"
)
_SHANGHAI_TZ = timezone(timedelta(hours=8))

_TRACE_ADD_TO_CHAT_PROMPT = {"text": "请结合这条 Trace 线索继续分析。"}
_DIMENSION_ADD_TO_CHAT_PROMPT = {"text": "请结合这个异常维度继续分析。"}
_METRIC_DIM_ADD_TO_CHAT_PROMPT = {"text": "请结合这个指标维度继续分析。"}
_LOG_ADD_TO_CHAT_PROMPT = {"text": "请结合这条日志聚类线索继续分析。"}
_LOG_RECORD_ADD_TO_CHAT_PROMPT = {"text": "请结合这条日志样本继续分析。"}
_EVENT_ADD_TO_CHAT_PROMPT = {"text": "请结合这条关联事件继续分析。"}
_CONCLUSION_ADD_TO_CHAT_PROMPT = {"text": "请结合这条诊断结论继续分析。"}
_SUGGESTION_ADD_TO_CHAT_PROMPT = {"text": "请结合这条处理建议说明具体排查或执行步骤。"}
_LIST_FIELD_ADD_TO_CHAT_PROMPT = {"text": "请结合这条记录字段继续分析。"}

_CONCLUSION_CHAT_LABELS = frozenset(
    {
        "告警问题",
        "告警原因",
        "故障原因",
        "分析结论",
        "影响程度",
        "影响范围",
        "处理建议",
        "故障结论",
        "故障根因",
        "关联故障结论",
        "相关证据",
        "当前判断",
    }
)
_DIM_KEY_ALIASES: dict[str, str] = {
    "app_name": "app_name",
    "apm_application_name": "app_name",
    "所属应用": "app_name",
    "应用名称": "app_name",
    "service_name": "service_name",
    "apm_service_name": "service_name",
    "所属服务": "service_name",
    "服务名称": "service_name",
    "bcs_cluster_id": "bcs_cluster_id",
    "cluster_id": "bcs_cluster_id",
    "集群ID": "bcs_cluster_id",
    "集群": "bcs_cluster_id",
    "namespace": "namespace",
    "k8s_namespace": "namespace",
    "命名空间": "namespace",
    "pod": "pod",
    "pod_name": "pod",
    "k8s_pod": "pod",
    "Pod": "pod",
    "Pod名称": "pod",
    "node": "node",
    "node_name": "node",
    "k8s_node": "node",
    "节点": "node",
    "节点名称": "node",
    "workload": "workload",
    "workload_name": "workload_name",
    "工作负载": "workload",
    "workload_kind": "workload_kind",
    "工作负载类型": "workload_kind",
    "service": "service",
    "k8s_service": "service",
    "bk_host_id": "bk_host_id",
    "host_id": "bk_host_id",
    "主机ID": "bk_host_id",
    "ip": "ip",
    "bk_target_ip": "ip",
    "target_ip": "ip",
    "host_ip": "ip",
    "目标IP": "ip",
    "主机IP": "ip",
    "bk_cloud_id": "bk_cloud_id",
    "bk_target_cloud_id": "bk_cloud_id",
    "cloud_id": "bk_cloud_id",
    "云区域ID": "bk_cloud_id",
    "strategy_id": "strategy_id",
    "策略ID": "strategy_id",
    "策略 ID": "strategy_id",
    "alert_id": "alert_id",
    "告警ID": "alert_id",
    "告警 ID": "alert_id",
    "target": "target",
    "目标": "target",
    "target_type": "target_type",
}
_MAX_SAFE_TEXT_LEN = 500
_MAX_SAFE_LONG_TEXT_LEN = 2000
_MAX_TIMESTAMP_MS = 253_402_300_799_999  # Last millisecond of year 9999.


def valid_span_id(value: Any) -> bool:
    return isinstance(value, str) and bool(_SPAN_ID_RE.fullmatch(value)) and value != "0" * 16


def valid_app_name(value: Any) -> bool:
    return isinstance(value, str) and bool(_APP_NAME_RE.fullmatch(value))


def _safe_site_prefix() -> str:
    raw = str(getattr(settings, "SITE_URL", "/") or "/").strip()
    if not _SAFE_SITE_PATH_RE.fullmatch(raw):
        return "/"
    return raw if raw.endswith("/") else f"{raw}/"


def _valid_biz_id_for_link(bk_biz_id: Any) -> int | None:
    if isinstance(bk_biz_id, str) and len(bk_biz_id.strip()) > 20:
        return None
    biz_id = normalize_bk_biz_id(bk_biz_id)
    if biz_id in (None, 0, -1, -2) or abs(biz_id) > 2**53 - 1:
        return None
    return biz_id


def _monitor_hash_url(hash_fragment: str, bk_biz_id: Any = None, *, require_biz: bool = False) -> str:
    biz_id = _valid_biz_id_for_link(bk_biz_id)
    if biz_id is not None:
        return f"{_safe_site_prefix()}?bizId={biz_id}{hash_fragment}"
    if require_biz:
        return ""
    return hash_fragment


def _safe_external_host(setting_name: str) -> str:
    raw = str(getattr(settings, setting_name, "") or "").strip().rstrip("/")
    if not raw or _CONTROL_CHAR_RE.search(raw):
        return ""
    if raw.startswith("/") and not raw.startswith("//"):
        return raw if _SAFE_SITE_PATH_RE.fullmatch(raw) else ""
    parsed = urlsplit(raw)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return ""
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        return ""
    if not _SAFE_HOST_NETLOC_RE.fullmatch(parsed.netloc):
        return ""
    if parsed.path and not _SAFE_SITE_PATH_RE.fullmatch(parsed.path):
        return ""
    return raw


def _is_safe_chat_text(value: Any, *, max_len: int = _MAX_SAFE_TEXT_LEN) -> bool:
    return (
        isinstance(value, str)
        and bool(value.strip())
        and len(value) <= max_len
        and not _RAW_CHAT_BAD_CHAR_RE.search(value)
    )


def _valid_ipv4(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    clean = value.strip()
    if not clean or len(clean) > 15:
        return False
    try:
        ipaddress.IPv4Address(clean)
        return True
    except ValueError:
        return False


def _prompt_alert_prefix(source_alert_id: Any) -> str:
    clean = str(source_alert_id or "").strip()
    return f"针对告警 {clean}，" if _ALERT_ID_RE.fullmatch(clean) else ""


def build_trace_hash_link(
    *,
    app_name: str,
    trace_id: str,
    span_id: str = "",
    bk_biz_id=None,
    time_window: dict[str, Any] | None = None,
) -> str:
    """Build an environment-independent in-app link for APM Trace/Span navigation."""
    clean_app = str(app_name or "").strip()
    clean_trace = str(trace_id or "").strip().lower()
    clean_span = str(span_id or "").strip().lower()
    if not valid_app_name(clean_app) or not valid_trace_id(clean_trace):
        return ""
    resolved_span = clean_span if valid_span_id(clean_span) else ""
    incident_query = {
        "type": "spanDetail" if resolved_span else "traceDetail",
        "trace_id": clean_trace,
        "span_id": resolved_span,
    }
    params: dict[str, Any] = {
        "app_name": clean_app,
        "sceneMode": "trace",
        "search_type": "accurate",
        "trace_id": clean_trace,
        "incident_query": json.dumps(incident_query, separators=(",", ":")),
    }
    if window := _resolve_window_ms(time_window):
        params["start_time"], params["end_time"] = window
    hash_fragment = f"#/trace/home?{urlencode(params)}"
    return _monitor_hash_url(hash_fragment, bk_biz_id)


def build_apm_application_hash_link(*, app_name: str, bk_biz_id=None, time_window: dict[str, Any] | None = None) -> str:
    clean_app = str(app_name or "").strip()
    if not valid_app_name(clean_app):
        return ""
    params: dict[str, Any] = {"filter-app_name": clean_app}
    if window := _resolve_window_ms(time_window):
        params["from"], params["to"] = window
    return _monitor_hash_url(f"#/apm/application?{urlencode(params, quote_via=quote)}", bk_biz_id)


def build_apm_service_hash_link(
    *,
    app_name: str,
    service_name: str,
    bk_biz_id=None,
    time_window: dict[str, Any] | None = None,
) -> str:
    clean_app = str(app_name or "").strip()
    clean_service = str(service_name or "").strip()
    if not valid_app_name(clean_app) or not _valid_service_name(clean_service):
        return ""
    params: dict[str, Any] = {
        "filter-app_name": clean_app,
        "filter-service_name": clean_service,
    }
    if window := _resolve_window_ms(time_window):
        params["from"], params["to"] = window
    return _monitor_hash_url(f"#/apm/service?{urlencode(params, quote_via=quote)}", bk_biz_id)


def build_k8s_hash_link(
    *,
    cluster: str,
    namespace: str = "",
    pod: str = "",
    node: str = "",
    service: str = "",
    workload: str = "",
    preferred: str = "",
    bk_biz_id=None,
    time_window: dict[str, Any] | None = None,
) -> str:
    clean_cluster = str(cluster or "").strip()
    if not _K8S_CLUSTER_RE.fullmatch(clean_cluster):
        return ""
    clean_ns = str(namespace or "").strip() if _K8S_RESOURCE_RE.fullmatch(str(namespace or "").strip()) else ""
    clean_pod = str(pod or "").strip() if _K8S_RESOURCE_RE.fullmatch(str(pod or "").strip()) else ""
    clean_node = str(node or "").strip() if _K8S_RESOURCE_RE.fullmatch(str(node or "").strip()) else ""
    clean_svc = str(service or "").strip() if _K8S_RESOURCE_RE.fullmatch(str(service or "").strip()) else ""
    clean_wl = str(workload or "").strip() if _K8S_RESOURCE_RE.fullmatch(str(workload or "").strip()) else ""

    target_kind = preferred or (
        "pod"
        if clean_pod
        else (
            "node"
            if clean_node
            else ("service" if clean_svc else ("workload" if clean_wl else ("namespace" if clean_ns else "cluster")))
        )
    )
    scene = "Performance"
    group_by: list[str] = []
    filter_by: dict[str, list[str]] = {}
    if target_kind == "pod":
        if not clean_pod:
            return ""
        group_by = ["pod"]
        if clean_ns:
            filter_by["namespace"] = [clean_ns]
        if clean_wl:
            filter_by["workload"] = [clean_wl]
        filter_by["pod"] = [clean_pod]
    elif target_kind == "node":
        if not clean_node:
            return ""
        scene = "Capacity"
        group_by = ["node"]
        filter_by["node"] = [clean_node]
    elif target_kind == "service":
        if not clean_svc:
            return ""
        scene = "Network"
        group_by = ["service"]
        if clean_ns:
            filter_by["namespace"] = [clean_ns]
        filter_by["service"] = [clean_svc]
    elif target_kind == "workload":
        if not clean_wl:
            return ""
        group_by = ["workload", "pod"]
        if clean_ns:
            filter_by["namespace"] = [clean_ns]
        filter_by["workload"] = [clean_wl]
    elif target_kind == "namespace":
        if not clean_ns:
            return ""
        group_by = ["namespace"]
        filter_by["namespace"] = [clean_ns]
    elif target_kind != "cluster":
        return ""

    params: dict[str, Any] = {
        "cluster": clean_cluster,
        "scene": scene,
        "groupBy": json.dumps(group_by, separators=(",", ":")),
        "activeTab": "chart",
        "filterBy": json.dumps(filter_by, separators=(",", ":")),
    }
    if window := _resolve_window_ms(time_window):
        params["from"], params["to"] = window
    return _monitor_hash_url(f"#/k8s-new/?{urlencode(params, quote_via=quote)}", bk_biz_id)


def build_host_hash_link(
    *,
    bk_host_id: Any = None,
    ip: str = "",
    bk_cloud_id: Any = None,
    bk_biz_id=None,
    time_window: dict[str, Any] | None = None,
) -> str:
    clean_host_id = str(bk_host_id or "").strip()
    clean_ip = str(ip or "").strip()
    clean_cloud = str(bk_cloud_id if bk_cloud_id is not None else "").strip()
    params: dict[str, Any] = {}
    if _POSITIVE_ID_RE.fullmatch(clean_host_id):
        path = f"/trace/host/{clean_host_id}"
    elif _valid_ipv4(clean_ip):
        path = "/trace/host"
        if _CLOUD_ID_RE.fullmatch(clean_cloud):
            params["legacyIpv4"] = f"{clean_ip}-{clean_cloud}"
        else:
            params["keyword"] = clean_ip
    else:
        return ""
    if window := _resolve_window_ms(time_window):
        params["from"], params["to"] = window
    hash_fragment = f"#{path}?{urlencode(params, quote_via=quote)}" if params else f"#{path}"
    return _monitor_hash_url(hash_fragment, bk_biz_id)


def build_strategy_hash_link(*, strategy_id: Any, bk_biz_id=None) -> str:
    clean_id = str(strategy_id or "").strip()
    if not _POSITIVE_ID_RE.fullmatch(clean_id):
        return ""
    return _monitor_hash_url(f"#/strategy-config/detail/{clean_id}", bk_biz_id)


def build_alert_detail_hash_link(*, alert_id: Any, bk_biz_id=None) -> str:
    clean_id = str(alert_id or "").strip()
    if not _ALERT_ID_RE.fullmatch(clean_id):
        return ""
    return _monitor_hash_url(f"#/trace/alarm-center/detail/{clean_id}", bk_biz_id)


def build_alert_ids_query_hash_link(
    *, alert_ids: list[Any], bk_biz_id=None, time_window: dict[str, Any] | None = None
) -> str:
    clean_ids = [str(aid).strip() for aid in (alert_ids or []) if _ALERT_ID_RE.fullmatch(str(aid or "").strip())]
    if not clean_ids:
        return ""
    if len(clean_ids) == 1:
        return _monitor_hash_url(f"#/trace/alarm-center/detail/{clean_ids[0]}", bk_biz_id, require_biz=True)
    params: dict[str, Any] = {
        "alarmType": "alert",
        "filterMode": "queryString",
        "queryString": " OR ".join(f"id : {aid}" for aid in clean_ids[:10]),
    }
    if window := _resolve_window_ms(time_window):
        params["from"], params["to"] = window
    return _monitor_hash_url(f"#/trace/alarm-center?{urlencode(params, quote_via=quote)}", bk_biz_id, require_biz=True)


def build_log_retrieve_link(
    *,
    index_set_id: Any,
    bk_biz_id=None,
    time_window: dict[str, Any] | None = None,
    keyword: Any = None,
) -> str:
    host = _safe_external_host("BKLOGSEARCH_HOST")
    biz_id = _valid_biz_id_for_link(bk_biz_id)
    if not host or biz_id is None or isinstance(index_set_id, bool):
        return ""
    if isinstance(index_set_id, int):
        idx = index_set_id
    elif isinstance(index_set_id, str) and index_set_id.strip().isascii() and index_set_id.strip().isdigit():
        idx = int(index_set_id.strip())
    else:
        return ""
    if not (0 < idx <= 10**18):
        return ""

    params: dict[str, Any] = {
        "bizId": biz_id,
        "addition": "[]",
    }
    if window := _resolve_window_ms(time_window):
        start_dt = datetime.fromtimestamp(window[0] / 1000, tz=_SHANGHAI_TZ)
        end_dt = datetime.fromtimestamp(window[1] / 1000, tz=_SHANGHAI_TZ)
        params["start_time"] = start_dt.strftime("%Y-%m-%d %H:%M:%S%z")
        params["end_time"] = end_dt.strftime("%Y-%m-%d %H:%M:%S%z")
        params["time_range"] = "customized"
    if isinstance(keyword, str):
        clean_kw = keyword.strip()
        if (
            clean_kw
            and clean_kw != "*"
            and len(clean_kw) <= _MAX_SAFE_TEXT_LEN
            and not _CONTROL_CHAR_RE.search(clean_kw)
        ):
            params["keyword"] = clean_kw
    return f"{host}/#/retrieve/{idx}?{urlencode(params, quote_via=quote)}"


def build_incident_fault_link(*, incident_id: Any, workspace_version_id: Any, bk_biz_id=None) -> str:
    host = _safe_external_host("BK_INCIDENT_SAAS_HOST")
    biz_id = _valid_biz_id_for_link(bk_biz_id)
    clean_incident = str(incident_id or "").strip()
    if (
        not host
        or biz_id is None
        or not _POSITIVE_ID_RE.fullmatch(clean_incident)
        or type(workspace_version_id) is not int
        or workspace_version_id <= 0
    ):
        return ""
    try:
        from bkm_space.scope import bk_biz_id_to_scope_id

        scope = bk_biz_id_to_scope_id(biz_id)
    except Exception:
        scope = ""
    if not isinstance(scope, str) or not scope.strip():
        return ""
    return f"{host}/{quote(scope.strip(), safe='')}/record/fault/{clean_incident}?workspace_version_id={workspace_version_id}"


def _valid_service_name(value: Any) -> bool:
    return isinstance(value, str) and 1 <= len(value) <= 255 and not _CONTROL_CHAR_RE.search(value)


def _to_window_bound_ms(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int | float):
        if not (0 < value <= _MAX_TIMESTAMP_MS):
            return None
        ms = int(value * 1000) if value < 1e11 else int(value)
        return ms if 0 < ms <= _MAX_TIMESTAMP_MS else None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", text):
            return _to_window_bound_ms(float(text))
        try:
            iso = text[:-1] + "+00:00" if text.endswith("Z") else text
            dt = datetime.fromisoformat(iso)
            if dt.utcoffset() is None:
                return None
            ms = int(dt.timestamp() * 1000)
            return ms if 0 < ms <= _MAX_TIMESTAMP_MS else None
        except (ValueError, OverflowError, OSError):
            return None
    return None


def _resolve_window_ms(
    time_window: dict[str, Any] | None,
    query_args: dict[str, Any] | None = None,
) -> tuple[int, int] | None:
    for source in (time_window, query_args):
        if not isinstance(source, dict):
            continue
        start_raw = (
            source.get("start_utc")
            if source.get("start_utc") is not None
            else (source.get("start_time") if source.get("start_time") is not None else source.get("begin_time"))
        )
        end_raw = source.get("end_utc") if source.get("end_utc") is not None else source.get("end_time")
        start_ms = _to_window_bound_ms(start_raw)
        end_ms = _to_window_bound_ms(end_raw)
        if start_ms is not None and end_ms is not None and start_ms <= end_ms:
            return start_ms, end_ms
    return None


def _list_link(
    card_type: str,
    result: dict,
    bk_biz_id,
    event_query: dict | None,
    time_window: dict | None = None,
) -> str:
    if isinstance(bk_biz_id, str) and len(bk_biz_id.strip()) > 20:
        return ""
    biz_id = normalize_bk_biz_id(bk_biz_id)
    if biz_id in (None, 0, -1, -2) or abs(biz_id) > 2**53 - 1:
        return ""

    is_alert = card_type == "alert_list"
    rows = result.get("alerts" if is_alert else "items")
    if not isinstance(rows, list) or not rows or not all(isinstance(row, dict) for row in rows):
        return ""
    times = [row.get("beginTime" if is_alert else "time") for row in rows]
    if not all(type(t) is int and 0 < t <= _MAX_TIMESTAMP_MS - 1000 for t in times):
        return ""

    window_bounds = _resolve_window_ms(time_window, event_query)
    if is_alert:
        ids = [row.get("id") for row in rows]
        if not all(isinstance(aid, str) and re.fullmatch(r"[0-9]{1,32}", aid) for aid in ids):
            return ""
        from_ms = max(1, min(times) - 1000)
        to_ms = max(times) + 1000
        if window_bounds is not None:
            from_ms = min(from_ms, window_bounds[0])
            to_ms = max(to_ms, window_bounds[1])
        if any(row.get("status") == "abnormal" for row in rows):
            now_ms = min(_MAX_TIMESTAMP_MS, int(time.time() * 1000))
            if now_ms > to_ms:
                to_ms = now_ms
        route = "trace/alarm-center"
        params: dict[str, int | str] = {
            "from": from_ms,
            "to": to_ms,
            "alarmType": "alert",
            "filterMode": "queryString",
            "queryString": " OR ".join(f"id : {aid}" for aid in ids),
        }
    else:
        if not isinstance(event_query, dict):
            return ""
        if window_bounds is not None:
            from_ms = min(window_bounds[0], min(times))
            to_ms = max(window_bounds[1], max(times))
            if from_ms == to_ms:
                to_ms = min(_MAX_TIMESTAMP_MS, to_ms + 1000)
        else:
            from_ms = max(1, min(times) - 1000)
            to_ms = max(times) + 1000
        params = {"from": from_ms, "to": to_ms}

        raw_app = event_query.get("app_name")
        raw_service = event_query.get("service_name")
        for raw_val in (raw_app, raw_service):
            if raw_val is not None and (not isinstance(raw_val, str) or (raw_val and not raw_val.strip())):
                return ""
        clean_app = raw_app.strip() if isinstance(raw_app, str) else ""
        clean_service = raw_service.strip() if isinstance(raw_service, str) else ""

        if clean_app and clean_service:
            if not valid_app_name(clean_app) or not _valid_service_name(clean_service):
                return ""
            route = "apm/service"
            config: dict[str, Any] = {
                "result_table_id": "builtin",
                "data_source_label": "apm",
                "data_type_label": "event",
            }
            params.update(
                {
                    "sceneId": "apm_service",
                    "sceneType": "overview",
                    "dashboardId": "service-default-event",
                    "filter-app_name": clean_app,
                    "filter-service_name": clean_service,
                }
            )
        else:
            table = event_query.get("table") if event_query.get("table") is not None else event_query.get("table_id")
            source = event_query.get("data_source_label")
            kind = event_query.get("data_type_label")
            if not isinstance(table, str) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,255}", table):
                return ""
            if (source, kind) not in (("custom", "event"), ("bk_monitor", "log")):
                return ""
            route = "event-explore"
            config = {"result_table_id": table, "data_source_label": source, "data_type_label": kind}

        raw_qs = event_query.get("query_string")
        if raw_qs is not None:
            if not isinstance(raw_qs, str) or len(raw_qs) > 2000 or _CONTROL_CHAR_RE.search(raw_qs):
                return ""
            clean_qs = raw_qs.strip()
            if clean_qs and clean_qs != "*":
                config["query_string"] = clean_qs
                params["filterMode"] = "queryString"
        params["targets"] = json.dumps([{"data": {"query_configs": [config]}}], separators=(",", ":"))

    return f"{_safe_site_prefix()}?bizId={biz_id}#/{route}?{urlencode(params, quote_via=quote)}"


def _is_safe_trace_add_to_chat(item: dict[str, Any]) -> bool:
    """0.1.3 shares addToChat across all rows in a trace item; disable if error/pattern is oversized or raw-control."""
    for key in ("error", "pattern"):
        value = item.get(key)
        if value is None:
            continue
        if (
            not isinstance(value, str)
            or len(value) > _MAX_SAFE_TEXT_LEN
            or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", value)
        ):
            return False
    return any(
        isinstance(item.get(key), str) and item[key].strip() for key in ("traceId", "spanId", "serviceName", "appName")
    )


def _normalize_dimension_lookup_key(raw_key: str) -> str:
    clean = raw_key.strip()
    for prefix in ("tags.", "dimensions."):
        if clean.startswith(prefix) and len(clean) > len(prefix):
            clean = clean[len(prefix) :]
            break
    return _DIM_KEY_ALIASES.get(clean, _DIM_KEY_ALIASES.get(clean.lower(), clean))


def _scalar_dim_text(value: Any) -> str:
    if isinstance(value, bool) or value is None:
        return ""
    if isinstance(value, int | float):
        return str(value)
    if isinstance(value, str):
        clean = value.strip()
        return clean if "," not in clean else ""
    if isinstance(value, list) and len(value) == 1:
        return _scalar_dim_text(value[0])
    return ""


def _parse_apm_target_pair(value: str) -> tuple[str, str]:
    if ":" not in value:
        return "", ""
    app_part, svc_part = value.split(":", 1)
    clean_app = app_part.strip()
    clean_svc = svc_part.strip()
    if valid_app_name(clean_app) and _valid_service_name(clean_svc) and "," not in clean_svc:
        return clean_app, clean_svc
    return "", ""


def _dimension_field_interactions(
    dimensions: dict[str, Any],
    *,
    bk_biz_id=None,
    time_window: dict[str, Any] | None = None,
) -> dict[str, dict[str, str]]:
    canonical_values: dict[str, str] = {}
    key_to_canonical: dict[str, str] = {}
    for raw_key, raw_val in dimensions.items():
        key_str = str(raw_key)
        canonical = _normalize_dimension_lookup_key(key_str)
        key_to_canonical[key_str] = canonical
        scalar = _scalar_dim_text(raw_val)
        if scalar and canonical not in canonical_values:
            canonical_values[canonical] = scalar

    app_name = canonical_values.get("app_name", "")
    service_name = canonical_values.get("service_name", "")
    target_val = canonical_values.get("target", "")
    target_type = canonical_values.get("target_type", "").upper()
    if (not app_name or not service_name) and target_val and (target_type == "APM-SERVICE" or app_name):
        parsed_app, parsed_svc = _parse_apm_target_pair(target_val)
        if parsed_app and parsed_svc and (not app_name or app_name == parsed_app):
            app_name = app_name or parsed_app
            service_name = service_name or parsed_svc

    cluster = canonical_values.get("bcs_cluster_id", "")
    namespace = canonical_values.get("namespace", "")
    pod = canonical_values.get("pod", "")
    node = canonical_values.get("node", "")
    k8s_service = canonical_values.get("service", "")
    workload = canonical_values.get("workload", "")
    if not workload and canonical_values.get("workload_kind") and canonical_values.get("workload_name"):
        workload = f"{canonical_values['workload_kind']}:{canonical_values['workload_name']}"
    elif not workload and canonical_values.get("workload_name"):
        workload = canonical_values["workload_name"]

    cloud_id = canonical_values.get("bk_cloud_id", "")
    interactions: dict[str, dict[str, str]] = {}
    for raw_key, raw_val in dimensions.items():
        key_str = str(raw_key)
        scalar = _scalar_dim_text(raw_val)
        if not scalar:
            continue
        canonical = key_to_canonical[key_str]
        url = ""
        if canonical == "app_name":
            url = build_apm_application_hash_link(app_name=scalar, bk_biz_id=bk_biz_id, time_window=time_window)
        elif canonical == "service_name" and app_name and "," not in scalar:
            url = build_apm_service_hash_link(
                app_name=app_name, service_name=scalar, bk_biz_id=bk_biz_id, time_window=time_window
            )
        elif canonical == "bcs_cluster_id":
            url = build_k8s_hash_link(
                cluster=scalar,
                namespace=namespace,
                pod=pod,
                node=node,
                service=k8s_service,
                workload=workload,
                bk_biz_id=bk_biz_id,
                time_window=time_window,
            )
        elif canonical in ("pod", "node", "namespace") and cluster:
            url = build_k8s_hash_link(
                cluster=cluster,
                namespace=namespace,
                pod=scalar if canonical == "pod" else pod,
                node=scalar if canonical == "node" else node,
                service=k8s_service,
                workload=workload,
                preferred=canonical,
                bk_biz_id=bk_biz_id,
                time_window=time_window,
            )
        elif canonical in ("workload", "workload_name", "workload_kind") and cluster and workload:
            url = build_k8s_hash_link(
                cluster=cluster,
                namespace=namespace,
                workload=workload,
                preferred="workload",
                bk_biz_id=bk_biz_id,
                time_window=time_window,
            )
        elif canonical == "service" and cluster and target_type != "APM-SERVICE":
            url = build_k8s_hash_link(
                cluster=cluster,
                namespace=namespace,
                service=scalar,
                preferred="service",
                bk_biz_id=bk_biz_id,
                time_window=time_window,
            )
        elif canonical == "bk_host_id":
            url = build_host_hash_link(bk_host_id=scalar, bk_biz_id=bk_biz_id, time_window=time_window)
        elif canonical == "ip":
            url = build_host_hash_link(ip=scalar, bk_cloud_id=cloud_id, bk_biz_id=bk_biz_id, time_window=time_window)
        elif canonical == "strategy_id":
            url = build_strategy_hash_link(strategy_id=scalar, bk_biz_id=bk_biz_id)
        elif canonical == "alert_id":
            url = build_alert_detail_hash_link(alert_id=scalar, bk_biz_id=bk_biz_id)
        elif canonical == "target":
            if _valid_ipv4(scalar):
                url = build_host_hash_link(
                    ip=scalar, bk_cloud_id=cloud_id, bk_biz_id=bk_biz_id, time_window=time_window
                )
            elif parsed_pair := _parse_apm_target_pair(scalar):
                if parsed_pair[0] and parsed_pair[1] and (target_type == "APM-SERVICE" or app_name == parsed_pair[0]):
                    url = build_apm_service_hash_link(
                        app_name=parsed_pair[0],
                        service_name=parsed_pair[1],
                        bk_biz_id=bk_biz_id,
                        time_window=time_window,
                    )
        if url:
            interactions[key_str] = {"type": "link", "target": url}
    return interactions


def _is_safe_dimensions_for_chat(dimensions: dict[str, Any]) -> bool:
    for raw_k, raw_v in dimensions.items():
        if not _is_safe_chat_text(str(raw_k), max_len=128):
            return False
        rendered = ", ".join(map(str, raw_v)) if isinstance(raw_v, list) else str(raw_v)
        if rendered and not _is_safe_chat_text(rendered, max_len=_MAX_SAFE_TEXT_LEN):
            return False
    return True


def _decorate_record_field(
    field: dict[str, Any],
    *,
    is_mock: bool,
    bk_biz_id=None,
    time_window: dict[str, Any] | None = None,
) -> None:
    for action_key in ("interaction", "addToChat", "addToChatPrompt", "reference"):
        field.pop(action_key, None)
    key = str(field.get("key") or "").strip()
    val = str(field.get("value") or "").strip()
    if not key or not val:
        return
    if not is_mock and _valid_biz_id_for_link(bk_biz_id) is not None:
        canonical = _normalize_dimension_lookup_key(key)
        target_url = ""
        if canonical == "alert_id" and _ALERT_ID_RE.fullmatch(val):
            target_url = build_alert_detail_hash_link(alert_id=val, bk_biz_id=bk_biz_id)
        elif canonical == "strategy_id" and _POSITIVE_ID_RE.fullmatch(val):
            target_url = build_strategy_hash_link(strategy_id=val, bk_biz_id=bk_biz_id)
        elif canonical in ("ip", "target") and _valid_ipv4(val):
            target_url = build_host_hash_link(ip=val, bk_biz_id=bk_biz_id, time_window=time_window)
        elif canonical == "target" and (k8s_match := _EVENT_K8S_TARGET_RE.fullmatch(val)):
            cluster = k8s_match.group("cluster")
            if node_name := k8s_match.group("node"):
                target_url = build_k8s_hash_link(
                    cluster=cluster, node=node_name, preferred="node", bk_biz_id=bk_biz_id, time_window=time_window
                )
            else:
                ns = k8s_match.group("ns") or ""
                kind = k8s_match.group("kind") or ""
                res_name = k8s_match.group("name") or ""
                if kind == "Pod":
                    target_url = build_k8s_hash_link(
                        cluster=cluster,
                        namespace=ns,
                        pod=res_name,
                        preferred="pod",
                        bk_biz_id=bk_biz_id,
                        time_window=time_window,
                    )
                elif kind == "Service":
                    target_url = build_k8s_hash_link(
                        cluster=cluster,
                        namespace=ns,
                        service=res_name,
                        preferred="service",
                        bk_biz_id=bk_biz_id,
                        time_window=time_window,
                    )
                else:
                    target_url = build_k8s_hash_link(
                        cluster=cluster,
                        namespace=ns,
                        workload=f"{kind}:{res_name}",
                        preferred="workload",
                        bk_biz_id=bk_biz_id,
                        time_window=time_window,
                    )
        if target_url:
            field["interaction"] = {"type": "link", "target": target_url}
    if _is_safe_chat_text(val, max_len=_MAX_SAFE_TEXT_LEN):
        field["addToChat"] = True
        field["addToChatPrompt"] = dict(_LIST_FIELD_ADD_TO_CHAT_PROMPT)


def _decorate_log_line(line: Any, *, interaction_target: str, prompt: dict[str, str]) -> Any:
    tokens = line.get("tokens") if isinstance(line, dict) else (line if isinstance(line, list) else None)
    if not isinstance(tokens, list) or not tokens:
        return line
    joined = "".join(
        tok.get("text", "") for tok in tokens if isinstance(tok, dict) and isinstance(tok.get("text"), str)
    )
    wrapped: dict[str, Any] = {"tokens": tokens}
    if interaction_target:
        wrapped["interaction"] = {"type": "link", "target": interaction_target}
    if _is_safe_chat_text(joined, max_len=_MAX_SAFE_LONG_TEXT_LEN):
        wrapped["addToChat"] = True
        wrapped["addToChatPrompt"] = dict(prompt)
    return wrapped if len(wrapped) > 1 else tokens


def decorate_trusted_card_data(
    card_type: str,
    data: dict[str, Any],
    *,
    is_mock: bool = False,
    bk_biz_id=None,
    event_query: dict | None = None,
    time_window: dict | None = None,
    query_context: dict | None = None,
    diagnosis_summary: dict | None = None,
    source_alert_id: str = "",
) -> dict[str, Any]:
    """Attach server-validated interactions on trusted card projections."""
    if not isinstance(data, dict):
        return data
    copied = deepcopy(data)

    if card_type in ("alert_list", "event_records"):
        result = copied.get("result")
        if isinstance(result, dict):
            result.pop("interaction", None)
            if not is_mock and (target := _list_link(card_type, result, bk_biz_id, event_query, time_window)):
                result["interaction"] = {"type": "link", "target": target}
            rows = result.get("alerts" if card_type == "alert_list" else "items")
            if isinstance(rows, list):
                for row in rows:
                    if isinstance(row, dict) and isinstance(row.get("fields"), list):
                        for field in row["fields"]:
                            if isinstance(field, dict):
                                _decorate_record_field(
                                    field, is_mock=is_mock, bk_biz_id=bk_biz_id, time_window=time_window
                                )
        return copied

    if card_type == "alert_trace":
        items = copied.get("items")
        ctx_app = str((query_context or {}).get("app_name") or "").strip() if isinstance(query_context, dict) else ""
        if isinstance(items, list):
            for idx, item in enumerate(items):
                if not isinstance(item, dict):
                    continue
                raw_item_app = str(item.get("appName") or "").strip()
                app_name = raw_item_app or ctx_app
                service_name = str(item.get("serviceName") or "").strip()
                trace_id = str(item.get("traceId") or "").strip().lower()
                span_id = str(item.get("spanId") or "").strip().lower()
                if not is_mock:
                    field_interactions: dict[str, dict[str, str]] = {}
                    if raw_item_app and (
                        app_target := build_apm_application_hash_link(
                            app_name=raw_item_app, bk_biz_id=bk_biz_id, time_window=time_window
                        )
                    ):
                        field_interactions["appName"] = {"type": "link", "target": app_target}
                    if service_name and (
                        svc_target := build_apm_service_hash_link(
                            app_name=app_name,
                            service_name=service_name,
                            bk_biz_id=bk_biz_id,
                            time_window=time_window,
                        )
                    ):
                        field_interactions["serviceName"] = {"type": "link", "target": svc_target}
                    if trace_target := build_trace_hash_link(
                        app_name=app_name, trace_id=trace_id, bk_biz_id=bk_biz_id, time_window=time_window
                    ):
                        field_interactions["traceId"] = {"type": "link", "target": trace_target}
                    if valid_span_id(span_id) and (
                        span_target := build_trace_hash_link(
                            app_name=app_name,
                            trace_id=trace_id,
                            span_id=span_id,
                            bk_biz_id=bk_biz_id,
                            time_window=time_window,
                        )
                    ):
                        field_interactions["spanId"] = {"type": "link", "target": span_target}
                    if field_interactions:
                        item["fieldInteractions"] = field_interactions
                if _is_safe_trace_add_to_chat(item):
                    item["addToChat"] = True
                    item["addToChatPrompt"] = dict(_TRACE_ADD_TO_CHAT_PROMPT)
                    if not is_mock and valid_app_name(app_name) and valid_trace_id(trace_id):
                        span_note = f"（Span {span_id}）" if valid_span_id(span_id) else ""
                        item["promptAction"] = {
                            "text": f"请继续分析应用 {app_name} 的 Trace {trace_id}{span_note}，定位具体错误原因与关键耗时子调用。",
                            "label": "继续分析该 Trace",
                            "reference": {
                                "displayText": trace_id,
                                "panel": "trace_analysis",
                                "itemId": str(item.get("id") or f"trace-{idx + 1}"),
                            },
                        }
        return copied

    if card_type == "alert_dimension":
        items = copied.get("items")
        alert_prefix = _prompt_alert_prefix(source_alert_id)
        if isinstance(items, list):
            for idx, item in enumerate(items):
                if not isinstance(item, dict) or not isinstance(item.get("dimensions"), dict) or not item["dimensions"]:
                    continue
                if not is_mock:
                    if dim_fi := _dimension_field_interactions(
                        item["dimensions"], bk_biz_id=bk_biz_id, time_window=time_window
                    ):
                        item["fieldInteractions"] = dim_fi
                if _is_safe_dimensions_for_chat(item["dimensions"]):
                    item["addToChat"] = True
                    item["addToChatPrompt"] = dict(_DIMENSION_ADD_TO_CHAT_PROMPT)
                    if not is_mock:
                        item["promptAction"] = {
                            "text": f"{alert_prefix}异常维度（组合）{idx + 1} 关联了哪些告警与指标异常？",
                            "label": "继续分析该异常维度",
                            "reference": {
                                "displayText": f"异常维度（组合）{idx + 1}",
                                "panel": "alerts_analysis",
                                "itemId": str(item.get("id") or f"dim-{idx + 1}"),
                            },
                        }
        return copied

    if card_type == "alert_log":
        items = copied.get("items")
        index_set_id = query_context.get("index_set_id") if isinstance(query_context, dict) else None
        log_target = (
            build_log_retrieve_link(index_set_id=index_set_id, bk_biz_id=bk_biz_id, time_window=time_window)
            if not is_mock
            else ""
        )
        alert_prefix = _prompt_alert_prefix(source_alert_id)
        if isinstance(items, list):
            for idx, item in enumerate(items):
                if not isinstance(item, dict):
                    continue
                pattern = item.get("pattern")
                sample = item.get("sample")
                if log_target:
                    fi: dict[str, dict[str, str]] = {}
                    if isinstance(pattern, str) and pattern.strip():
                        fi["pattern"] = {"type": "link", "target": log_target}
                    if isinstance(sample, str) and sample.strip():
                        fi["sample"] = {"type": "link", "target": log_target}
                    if fi:
                        item["fieldInteractions"] = fi
                text_fields = [v for v in (pattern, sample) if v is not None]
                if text_fields and all(_is_safe_chat_text(v, max_len=_MAX_SAFE_LONG_TEXT_LEN) for v in text_fields):
                    item["addToChat"] = True
                    item["addToChatPrompt"] = dict(_LOG_ADD_TO_CHAT_PROMPT)
                    if not is_mock:
                        count_val = item.get("logCount")
                        count_note = f"（共 {count_val} 条日志）" if type(count_val) is int and count_val > 0 else ""
                        item["promptAction"] = {
                            "text": f"{alert_prefix}日志分析中的聚类结果 {idx + 1}{count_note} 反映了什么异常原因？",
                            "label": "继续分析该日志聚类",
                            "reference": {
                                "displayText": f"聚类结果 {idx + 1}",
                                "panel": "logs_analysis",
                                "itemId": str(item.get("id") or f"log-{idx + 1}"),
                            },
                        }
        return copied

    if card_type == "log_records":
        result = copied.get("result")
        if isinstance(result, dict):
            index_set_id = (
                query_context.get("index_set_id")
                if isinstance(query_context, dict) and query_context.get("target_type") != "scene"
                else None
            )
            keyword = query_context.get("query_string") if isinstance(query_context, dict) else None
            log_target = (
                build_log_retrieve_link(
                    index_set_id=index_set_id, bk_biz_id=bk_biz_id, time_window=time_window, keyword=keyword
                )
                if not is_mock
                else ""
            )
            result["pattern"] = _decorate_log_line(
                result.get("pattern"), interaction_target=log_target, prompt=_LOG_RECORD_ADD_TO_CHAT_PROMPT
            )
            if isinstance(result.get("samples"), list):
                result["samples"] = [
                    _decorate_log_line(sample, interaction_target=log_target, prompt=_LOG_RECORD_ADD_TO_CHAT_PROMPT)
                    for sample in result["samples"]
                ]
        return copied

    if card_type == "alert_event":
        groups = copied.get("groups")
        alert_prefix = _prompt_alert_prefix(source_alert_id)
        if isinstance(groups, list):
            for grp_idx, group in enumerate(groups):
                if not isinstance(group, dict):
                    continue
                items = group.get("items")
                if not isinstance(items, list) or not items:
                    continue
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    present_vals = [
                        item[k] for k in ("eventName", "reason", "time", "title") if item.get(k) is not None
                    ]
                    has_display = any(
                        isinstance(item.get(k), str) and item[k].strip() for k in ("eventName", "reason", "time")
                    )
                    if has_display and all(_is_safe_chat_text(v, max_len=1000) for v in present_vals):
                        item["addToChat"] = True
                        item["addToChatPrompt"] = dict(_EVENT_ADD_TO_CHAT_PROMPT)
                if not is_mock:
                    raw_title = str(group.get("title") or group.get("id") or f"事件分组 {grp_idx + 1}").strip()
                    safe_title = (
                        raw_title[:40]
                        if _is_safe_chat_text(raw_title, max_len=80) and not _TRACE_KEYWORD_RE.search(raw_title)
                        else "该事件分组"
                    )
                    total = group["total"] if type(group.get("total")) is int and group["total"] > 0 else len(items)
                    group["promptAction"] = {
                        "text": f"{alert_prefix}{safe_title}这 {total} 个事件分别是什么？",
                        "label": "查看该类事件明细",
                        "reference": {
                            "displayText": raw_title[:80] or f"事件分组 {grp_idx + 1}",
                            "panel": "events_analysis",
                            "itemId": str(group.get("id") or f"grp-{grp_idx + 1}"),
                        },
                    }
        return copied

    if card_type == "alert_conclusion":
        fields = copied.get("fields")
        summary = diagnosis_summary if isinstance(diagnosis_summary, dict) else {}
        clean_alert_id = str(source_alert_id or "").strip()
        if isinstance(fields, list):
            for field in fields:
                if not isinstance(field, dict):
                    continue
                raw_val = field.get("value")
                content = raw_val.get("content") if isinstance(raw_val, dict) else raw_val
                if not isinstance(content, str) or not content.strip():
                    continue
                raw_format = raw_val.get("format") if isinstance(raw_val, dict) else None
                clean_label = str(field.get("label") or "").strip().rstrip("：:")
                if clean_label == "受限证据":
                    if isinstance(raw_val, dict):
                        from ai_agent.services.alert_diagnosis_cards import sanitize_apply_url

                        raw_inter = raw_val.get("interaction") if isinstance(raw_val.get("interaction"), dict) else {}
                        safe_target = (
                            sanitize_apply_url(raw_inter.get("target"))
                            if not is_mock and raw_inter.get("type") == "link"
                            else ""
                        )
                        field["value"] = (
                            {"content": content, "interaction": {"type": "link", "target": safe_target}}
                            if safe_target
                            else content
                        )
                    else:
                        field["value"] = content
                    continue
                interaction_url = ""
                if not is_mock:
                    if clean_label == "数据范围" and summary.get("incident_id") and summary.get("workspace_version_id"):
                        interaction_url = build_incident_fault_link(
                            incident_id=summary["incident_id"],
                            workspace_version_id=summary["workspace_version_id"],
                            bk_biz_id=bk_biz_id,
                        )
                    elif clean_label == "已核验关联告警" and isinstance(summary.get("related_alert_ids"), list):
                        interaction_url = build_alert_ids_query_hash_link(
                            alert_ids=summary["related_alert_ids"],
                            bk_biz_id=bk_biz_id,
                            time_window=time_window,
                        )
                    elif (
                        clean_label in ("告警问题", "分析范围")
                        and _ALERT_ID_RE.fullmatch(clean_alert_id)
                        and _valid_biz_id_for_link(bk_biz_id) is not None
                    ):
                        interaction_url = build_alert_detail_hash_link(alert_id=clean_alert_id, bk_biz_id=bk_biz_id)

                can_chat = clean_label in _CONCLUSION_CHAT_LABELS and _is_safe_chat_text(
                    content, max_len=_MAX_SAFE_LONG_TEXT_LEN
                )
                if interaction_url or can_chat:
                    wrapped_val: dict[str, Any] = {"content": content}
                    if isinstance(raw_format, str) and raw_format in {"json", "markdown", "text"}:
                        wrapped_val["format"] = raw_format
                    if interaction_url:
                        wrapped_val["interaction"] = {"type": "link", "target": interaction_url}
                    if can_chat:
                        wrapped_val["addToChat"] = True
                        wrapped_val["addToChatPrompt"] = dict(
                            _SUGGESTION_ADD_TO_CHAT_PROMPT
                            if clean_label == "处理建议"
                            else _CONCLUSION_ADD_TO_CHAT_PROMPT
                        )
                    field["value"] = wrapped_val
        return copied

    if card_type == "metric_series":
        result = copied.get("result")
        dims = result.get("dimensions") if isinstance(result, dict) else None
        if isinstance(dims, list):
            for dim in dims:
                if isinstance(dim, dict) and str(dim.get("key") or "").strip():
                    dim["addToChat"] = True
                    dim["addToChatPrompt"] = dict(_METRIC_DIM_ADD_TO_CHAT_PROMPT)
        return copied

    return copied
