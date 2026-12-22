"""Fixed read-only probe contract and parser for host bk-gse-agent runtime evidence."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

from apps.log_admin_resource.collector_probe import FixedProbeError, parse_probe_output
from apps.log_admin_resource.handlers.inspection import sanitize_json, sanitize_sensitive_text


GSE_AGENT_PROBE_SCRIPT_PATH = Path(__file__).resolve().parent / "scripts" / "gse_agent_inspection.sh"
GSE_AGENT_PROBE_PROTOCOL = "bklog.gse_agent.inspection.probe.v1"
GSE_AGENT_PROBE_VERSION = "141489826.2"
GSE_AGENT_PROBE_ID = "bklog.gse_agent.fixed_read_only"
MAX_GSE_AGENT_PROBE_OUTPUT_BYTES = 2 * 1024 * 1024
ALLOWED_HOST_ROOTS = ("/", "/var/host")
_SAFE_SETUP_PATH_RE = re.compile(r"^/[A-Za-z0-9_./-]{1,511}$")

MAX_RECONNECT_EVENTS = 30
MAX_RECENT_WARNING_LINES = 50
MAX_ACTIVE_CONNECTIONS = 32
MAX_RECENT_CONNECTION_EVENTS = 30
MAX_RECENT_INFO_LINES = 50

_SAFE_CONFIG_KEYS = (
    "enable_static_access",
    "log",
    "log_level",
    "log_filesize",
    "log_filenum",
    "agent_id",
    "cloud_id",
    "zone_id",
    "city_id",
    "run_mode",
    "ipc",
    "data_ip",
    "data_port",
    "task_ip",
    "task_port",
    "file_ip",
    "file_port",
    "proxy_ip",
    "proxy_port",
)

_SENSITIVE_KEY_FRAGMENT = re.compile(
    r"(password|passwd|secret|token|cookie|credential|cert|private_key|ca_file|key_file|auth)", re.IGNORECASE
)
_GLOG_HEADER_RE = re.compile(
    r"^(?P<level>[IWEF])(?P<date>\d{4})\s+(?P<time>\d{2}:\d{2}:\d{2}(?:\.\d+)?)\s+(?P<tid>\d+)\s+(?P<source>[^\]]+?)\]\s*(?P<msg>.*)$"
)
_KEEPALIVE_RE = re.compile(r"keepalive-duration\((\d+)ms\)", re.IGNORECASE)
_MAX_TIMEOUT_RE = re.compile(r"max-timeout\((\d+)ms\)", re.IGNORECASE)
_RECONNECT_COUNT_RE = re.compile(r"reconnect\((\d+)\)", re.IGNORECASE)
_ENDPOINT_RE = re.compile(r"(?:\b\d{1,3}(?:\.\d{1,3}){3}:\d{1,5}\b|\[[0-9a-fA-F:]+\]:\d{1,5})")
_DATA_CONN_RE = re.compile(r"data[-_]?connection", re.IGNORECASE)
_CONN_EVENT_RE = re.compile(
    r"(make reconnect now|reconnect|connected to|connect to|disconnect|timeout|keepalive)", re.IGNORECASE
)


def gse_agent_probe_script() -> bytes:
    """Return the exact repository-owned fixed read-only shell script."""

    return GSE_AGENT_PROBE_SCRIPT_PATH.read_bytes()


def _normalize_setup_path(setup_path: str | None) -> str | None:
    if not setup_path:
        return None
    normalized = str(setup_path).strip().rstrip("/")
    if not normalized or normalized == "/":
        return None
    if not _SAFE_SETUP_PATH_RE.fullmatch(normalized) or ".." in normalized.split("/"):
        return None
    return normalized


def gse_agent_probe_arguments(host_root: str, *, setup_path: str | None = None) -> tuple[str, ...]:
    if host_root not in ALLOWED_HOST_ROOTS:
        raise ValueError(f"host_root must be one of {ALLOWED_HOST_ROOTS}")
    normalized_setup = _normalize_setup_path(setup_path)
    if normalized_setup:
        return (host_root, normalized_setup)
    return (host_root,)


def gse_agent_probe_command(host_root: str, *, setup_path: str | None = None) -> list[str]:
    return ["/bin/sh", "-s", "--", *gse_agent_probe_arguments(host_root, setup_path=setup_path)]


def gse_agent_probe_metadata(*, host_root: str, setup_path: str | None = None, **transport: Any) -> dict[str, Any]:
    source = gse_agent_probe_script()
    normalized_setup = _normalize_setup_path(setup_path)
    return {
        "probe_id": GSE_AGENT_PROBE_ID,
        "probe_protocol": GSE_AGENT_PROBE_PROTOCOL,
        "probe_version": GSE_AGENT_PROBE_VERSION,
        "script_sha256": hashlib.sha256(source).hexdigest(),
        "command": gse_agent_probe_command(host_root, setup_path=normalized_setup),
        "host_root": host_root,
        **({"setup_path_hint": normalized_setup} if normalized_setup else {}),
        "mutations_permitted": False,
        **transport,
    }


def parse_and_validate_gse_agent_probe_output(value: str) -> dict[str, Any]:
    returned_size_bytes = len(value.encode("utf-8", errors="replace"))
    if returned_size_bytes > MAX_GSE_AGENT_PROBE_OUTPUT_BYTES:
        raise FixedProbeError(
            "gse_agent_probe_output_limit_exceeded",
            "fixed gse_agent probe exceeded the 2 MiB output limit",
            retryable=False,
        )
    parsed = parse_probe_output(value)
    values = parsed.get("values") or {}
    if values.get("protocol") != GSE_AGENT_PROBE_PROTOCOL:
        raise FixedProbeError("gse_agent_probe_protocol_invalid", "fixed gse_agent probe returned an invalid protocol")
    if values.get("probe_version") != GSE_AGENT_PROBE_VERSION:
        raise FixedProbeError("gse_agent_probe_version_invalid", "fixed gse_agent probe returned an unexpected version")
    if values.get("completed") != "true":
        raise FixedProbeError("gse_agent_probe_incomplete", "fixed gse_agent probe did not reach completion")
    _validate_manifest(parsed)
    parsed["returned_size_bytes"] = returned_size_bytes
    parsed["maximum_size_bytes"] = MAX_GSE_AGENT_PROBE_OUTPUT_BYTES
    return parsed


def build_gse_agent_probe_evidence(parsed: dict[str, Any]) -> dict[str, Any]:
    """Build bounded, sanitized structured evidence from a validated gse_agent probe."""

    values = parsed.get("values") or {}
    streams = parsed.get("streams") or {}
    warnings: list[dict[str, Any]] = []

    if values.get("host_root_missing") == "true":
        return {
            "status": "warning",
            "code": "host_root_mount_unavailable",
            "summary": "host root filesystem mount is unavailable inside the collector runtime",
            "evidence": {"host_root": values.get("host_root")},
            "warnings": [
                {
                    "code": "host_root_mount_unavailable",
                    "message": "configured host root path does not exist in the runtime environment",
                    "retryable": False,
                }
            ],
        }

    _collect_unavailable_warnings(values, warnings)
    if values.get("output_budget_exhausted") == "true":
        warnings.append(
            {
                "code": "probe_output_budget_exhausted",
                "message": "lower-priority gse_agent evidence was omitted to stay below the transport output limit",
                "retryable": False,
            }
        )

    conf_stream = streams.get("gse_agent_conf") or {}
    warn_stream = streams.get("gse_agent_warn_log") or {}
    info_stream = streams.get("gse_agent_info_log") or {}

    conf_projection = _safe_gse_agent_config(str(conf_stream.get("content") or "")) if conf_stream else None
    warn_summary = _parse_gse_agent_warn(str(warn_stream.get("content") or "")) if warn_stream else None
    info_summary = _parse_gse_agent_info(str(info_stream.get("content") or "")) if info_stream else None

    has_any_evidence = bool(conf_stream or warn_stream or info_stream)
    if not has_any_evidence:
        primary_code = _primary_unavailable_code(warnings)
        return {
            "status": "warning",
            "code": primary_code,
            "summary": "no readable host bk-gse-agent configuration or system log was found",
            "evidence": {
                "host_root": values.get("host_root"),
                "conf_path": values.get("conf_path"),
                "log_dir": values.get("log_dir"),
                "configured_log_dir": values.get("configured_log_dir"),
            },
            "warnings": warnings,
        }

    evidence = {
        "host_root": values.get("host_root"),
        "discovery": {
            "gse_agent_pid": _optional_int(values.get("gse_agent_pid")),
            "conf_source": values.get("conf_source"),
            "process_exe_path": values.get("process_exe_path"),
            "setup_path_hint": values.get("setup_path_hint"),
        },
        "gse_agent_version": sanitize_sensitive_text(values["gse_agent_version"], maximum=256)
        if values.get("gse_agent_version")
        else None,
        "config": {
            "path": values.get("conf_path"),
            "resolved_path": values.get("gse_agent_conf.resolved_path"),
            "candidate_count": _optional_int(values.get("conf_candidate_count")),
            "mtime_epoch": _optional_int(values.get("gse_agent_conf.mtime_epoch")),
            "total_size_bytes": conf_stream.get("total_size_bytes") if conf_stream else None,
            "truncated": bool(conf_stream.get("truncated")) if conf_stream else False,
            "unavailable_reason": values.get("gse_agent_conf.unavailable"),
            "safe_projection": conf_projection,
        },
        "log_dir": values.get("log_dir"),
        "configured_log_dir": values.get("configured_log_dir"),
        "warn_log": {
            "path": values.get("warn_log_path"),
            "resolved_path": values.get("gse_agent_warn_log.resolved_path"),
            "mtime_epoch": _optional_int(values.get("gse_agent_warn_log.mtime_epoch")),
            "total_size_bytes": warn_stream.get("total_size_bytes") if warn_stream else None,
            "returned_size_bytes": warn_stream.get("returned_size_bytes") if warn_stream else None,
            "truncated": bool(warn_stream.get("truncated")) if warn_stream else False,
            "unavailable_reason": values.get("gse_agent_warn_log.unavailable"),
            "summary": warn_summary,
        },
        "info_log": {
            "path": values.get("info_log_path"),
            "resolved_path": values.get("gse_agent_info_log.resolved_path"),
            "mtime_epoch": _optional_int(values.get("gse_agent_info_log.mtime_epoch")),
            "total_size_bytes": info_stream.get("total_size_bytes") if info_stream else None,
            "returned_size_bytes": info_stream.get("returned_size_bytes") if info_stream else None,
            "truncated": bool(info_stream.get("truncated")) if info_stream else False,
            "unavailable_reason": values.get("gse_agent_info_log.unavailable"),
            "summary": info_summary,
        },
    }
    return {
        "status": "success",
        "code": "gse_agent_runtime_inspected",
        "summary": "bounded host bk-gse-agent configuration and system logs were inspected",
        "evidence": sanitize_json(evidence, redact_text=True),
        "warnings": warnings,
    }


def _validate_manifest(parsed: dict[str, Any]) -> None:
    values = parsed["values"]
    streams = parsed["streams"]
    integrity = parsed["integrity"]
    declared_kv_count = _optional_int(values.get("manifest_kv_count"))
    declared_stream_count = _optional_int(values.get("manifest_stream_count"))
    declared_budget = _optional_int(values.get("output_budget_bytes"))
    if declared_budget != MAX_GSE_AGENT_PROBE_OUTPUT_BYTES:
        raise FixedProbeError("gse_agent_probe_manifest_invalid", "fixed gse_agent probe returned an invalid budget")
    if declared_kv_count != integrity["content_kv_count"]:
        raise FixedProbeError("gse_agent_probe_incomplete", "fixed gse_agent probe KV manifest is incomplete")
    if declared_stream_count != integrity["stream_count"]:
        raise FixedProbeError("gse_agent_probe_incomplete", "fixed gse_agent probe stream manifest is incomplete")
    if integrity["duplicate_stream_names"] or integrity["unmatched_end_streams"]:
        raise FixedProbeError("gse_agent_probe_stream_invalid", "fixed gse_agent probe returned an invalid stream")
    for stream in streams.values():
        if not stream["ended"] or stream["base64_record_count"] != 1:
            raise FixedProbeError("gse_agent_probe_incomplete", "fixed gse_agent probe returned an incomplete stream")
        if stream.get("decode_error"):
            raise FixedProbeError("gse_agent_probe_stream_invalid", "fixed gse_agent probe returned invalid base64")
        if stream["encoded_size_bytes"] != stream.get("actual_encoded_size_bytes"):
            raise FixedProbeError("gse_agent_probe_incomplete", "fixed gse_agent probe stream encoded size mismatch")
        if stream["returned_size_bytes"] != stream.get("actual_decoded_size_bytes"):
            raise FixedProbeError("gse_agent_probe_incomplete", "fixed gse_agent probe stream decoded size mismatch")


def _collect_unavailable_warnings(values: dict[str, str], warnings: list[dict[str, Any]]) -> None:
    reason_map = {
        "symlink_escaped": (
            "gse_agent_symlink_escaped",
            "rejected a gse_agent file whose symlink target escaped the allowed host root",
        ),
        "permission_denied": (
            "gse_agent_permission_denied",
            "insufficient permission to read a host bk-gse-agent file from the collector runtime",
        ),
        "not_regular_file": (
            "gse_agent_not_regular_file",
            "skipped a gse_agent path because it is not a regular file",
        ),
        "base64_missing": (
            "probe_dependency_missing",
            "base64 is unavailable in the runtime environment; gse_agent file content was not returned",
        ),
    }
    seen: set[tuple[str, str]] = set()
    for field in ("gse_agent_conf", "gse_agent_warn_log", "gse_agent_info_log"):
        reason = values.get(f"{field}.unavailable")
        if not reason or reason == "output_budget_exhausted":
            continue
        if reason in reason_map:
            code, base_msg = reason_map[reason]
            key = (code, field)
            if key not in seen:
                seen.add(key)
                warnings.append({"code": code, "message": f"{base_msg} ({field})", "retryable": False})
        elif reason == "not_found":
            key = ("gse_agent_file_not_found", field)
            if key not in seen:
                seen.add(key)
                warnings.append(
                    {
                        "code": "gse_agent_file_not_found",
                        "message": f"host bk-gse-agent file was not found ({field})",
                        "retryable": False,
                    }
                )


def _primary_unavailable_code(warnings: list[dict[str, Any]]) -> str:
    codes = [item.get("code") for item in warnings if isinstance(item, dict)]
    for preferred in (
        "gse_agent_symlink_escaped",
        "gse_agent_permission_denied",
        "probe_dependency_missing",
    ):
        if preferred in codes:
            return preferred
    return "gse_agent_files_not_found"


def _safe_gse_agent_config(content: str) -> dict[str, Any]:
    if not content.strip():
        return {"parsed": False}
    try:
        parsed = json.loads(content)
    except ValueError:
        return {"parsed": False}
    if not isinstance(parsed, dict):
        return {"parsed": False}

    projected: dict[str, Any] = {"parsed": True}
    for key in _SAFE_CONFIG_KEYS:
        if key not in parsed:
            continue
        projected[key] = _strip_sensitive_value(parsed[key])

    # Project non-sensitive summary for nested access/data endpoints if present.
    access = parsed.get("access")
    if isinstance(access, dict):
        projected["access"] = {
            key: _strip_sensitive_value(val)
            for key, val in access.items()
            if isinstance(key, str) and not _SENSITIVE_KEY_FRAGMENT.search(key)
        }
    return projected


def _strip_sensitive_value(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _strip_sensitive_value(val)
            for key, val in value.items()
            if isinstance(key, str) and not _SENSITIVE_KEY_FRAGMENT.search(key)
        }
    if isinstance(value, list):
        return [_strip_sensitive_value(item) for item in value[:50]]
    if isinstance(value, str):
        return sanitize_sensitive_text(value, maximum=512)
    return value


def _parse_gse_agent_warn(content: str) -> dict[str, Any]:
    lines = content.splitlines()
    thread_last_endpoint: dict[str, str] = {}
    reconnect_events: list[dict[str, Any]] = []
    endpoint_counter: Counter[str] = Counter()
    keepalive_warning_count = 0
    recent_warnings: list[str] = []

    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue
        parsed_header = _parse_glog_line(line)
        tid = parsed_header.get("thread_id")
        endpoint = _extract_endpoint(line)
        if tid and endpoint:
            thread_last_endpoint[tid] = endpoint

        lower = line.lower()
        is_keepalive = "keepalive-duration" in lower or "max-timeout" in lower
        if is_keepalive:
            keepalive_warning_count += 1

        if "make reconnect now" in lower:
            resolved_endpoint = endpoint or (thread_last_endpoint.get(tid) if tid else None)
            if resolved_endpoint:
                endpoint_counter[resolved_endpoint] += 1
            reconnect_events.append(
                {
                    "timestamp": parsed_header.get("timestamp"),
                    "thread_id": tid,
                    "endpoint": resolved_endpoint,
                    "keepalive_duration_ms": _match_int(_KEEPALIVE_RE, line),
                    "max_timeout_ms": _match_int(_MAX_TIMEOUT_RE, line),
                    "reconnect_count": _match_int(_RECONNECT_COUNT_RE, line),
                    "data_connection": bool(_DATA_CONN_RE.search(line)),
                    "line": sanitize_sensitive_text(line, maximum=512),
                }
            )

        if _DATA_CONN_RE.search(line) or is_keepalive or "reconnect" in lower:
            recent_warnings.append(sanitize_sensitive_text(line, maximum=512))

    return {
        "scanned_line_count": len(lines),
        "reconnect_event_count": len(reconnect_events),
        "keepalive_warning_count": keepalive_warning_count,
        "reconnect_endpoint_counts": [
            {"endpoint": ep, "count": count} for ep, count in endpoint_counter.most_common(20)
        ],
        "reconnect_events": reconnect_events[-MAX_RECONNECT_EVENTS:],
        "recent_warning_lines": recent_warnings[-MAX_RECENT_WARNING_LINES:],
    }


def _parse_gse_agent_info(content: str) -> dict[str, Any]:
    lines = content.splitlines()
    active_by_thread: dict[str, dict[str, Any]] = {}
    recent_events: list[dict[str, Any]] = []
    recent_info_lines: list[str] = []

    for raw_line in lines:
        line = raw_line.strip()
        if not line or not _DATA_CONN_RE.search(line):
            continue
        parsed_header = _parse_glog_line(line)
        tid = parsed_header.get("thread_id")
        endpoint = _extract_endpoint(line)
        keepalive_ms = _match_int(_KEEPALIVE_RE, line)
        sanitized_line = sanitize_sensitive_text(line, maximum=512)
        recent_info_lines.append(sanitized_line)

        if tid:
            entry = active_by_thread.get(tid) or {"thread_id": tid, "endpoint": None, "last_seen_at": None}
            if endpoint:
                entry["endpoint"] = endpoint
            if parsed_header.get("timestamp"):
                entry["last_seen_at"] = parsed_header["timestamp"]
            if keepalive_ms is not None:
                entry["last_keepalive_duration_ms"] = keepalive_ms
            active_by_thread[tid] = entry

        if _CONN_EVENT_RE.search(line):
            recent_events.append(
                {
                    "timestamp": parsed_header.get("timestamp"),
                    "thread_id": tid,
                    "endpoint": endpoint or (active_by_thread.get(tid, {}).get("endpoint") if tid else None),
                    "keepalive_duration_ms": keepalive_ms,
                    "line": sanitized_line,
                }
            )

    active_connections = sorted(
        active_by_thread.values(),
        key=lambda item: (str(item.get("last_seen_at") or ""), str(item.get("thread_id") or "")),
        reverse=True,
    )[:MAX_ACTIVE_CONNECTIONS]
    distinct_endpoints = sorted({item["endpoint"] for item in active_connections if item.get("endpoint")})

    return {
        "scanned_line_count": len(lines),
        "data_connection_line_count": len(recent_info_lines),
        "observed_data_connection_threads": len(active_by_thread),
        "distinct_endpoints": distinct_endpoints,
        "active_data_connections": active_connections,
        "recent_connection_events": recent_events[-MAX_RECENT_CONNECTION_EVENTS:],
        "recent_info_lines": recent_info_lines[-MAX_RECENT_INFO_LINES:],
    }


def _parse_glog_line(line: str) -> dict[str, Any]:
    match = _GLOG_HEADER_RE.match(line)
    if not match:
        return {}
    return {
        "level": match.group("level"),
        "timestamp": f"{match.group('date')} {match.group('time')}",
        "thread_id": match.group("tid"),
        "source": match.group("source"),
        "message": match.group("msg"),
    }


def _extract_endpoint(line: str) -> str | None:
    match = _ENDPOINT_RE.search(line)
    return match.group(0) if match else None


def _match_int(pattern: re.Pattern[str], line: str) -> int | None:
    match = pattern.search(line)
    if not match:
        return None
    try:
        return int(match.group(1))
    except ValueError:
        return None


def _optional_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
