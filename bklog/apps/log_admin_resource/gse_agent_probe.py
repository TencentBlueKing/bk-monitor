"""Fixed read-only probe contract and bounded evidence builder for host bk-gse-agent runtime."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from apps.log_admin_resource.collector_probe import FixedProbeError, parse_probe_output
from apps.log_admin_resource.handlers.inspection import sanitize_json, sanitize_sensitive_text
from apps.log_admin_resource.inspection_runtime import filter_runtime_logs


GSE_AGENT_PROBE_SCRIPT_PATH = Path(__file__).resolve().parent / "scripts" / "gse_agent_inspection.sh"
GSE_AGENT_PROBE_PROTOCOL = "bklog.gse_agent.inspection.probe.v1"
GSE_AGENT_PROBE_VERSION = "141489826.3"
GSE_AGENT_PROBE_ID = "bklog.gse_agent.fixed_read_only"
MAX_GSE_AGENT_PROBE_OUTPUT_BYTES = 2 * 1024 * 1024
ALLOWED_HOST_ROOTS = ("/", "/var/host")
_SAFE_SETUP_PATH_RE = re.compile(r"^/[A-Za-z0-9_./-]{1,511}$")

_LOG_STREAM_SPECS = (
    ("warn", "gse_agent_warn_log", "warn_log_path"),
    ("info", "gse_agent_info_log", "info_log_path"),
)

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


def build_gse_agent_probe_evidence(
    parsed: dict[str, Any],
    *,
    runtime_log_options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build bounded, sanitized raw log and config evidence from a validated gse_agent probe."""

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
    files, unavailable_files = _build_log_files(values, streams)

    has_any_evidence = bool(conf_stream or files)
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
                "unavailable_files": unavailable_files,
            },
            "warnings": warnings,
        }

    conf_projection = _safe_gse_agent_config(str(conf_stream.get("content") or "")) if conf_stream else None
    returned_log_bytes = sum(int(item.get("returned_size_bytes") or 0) for item in files)

    evidence: dict[str, Any] = {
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
        "files": files,
        "unavailable_files": unavailable_files,
        "returned_size_bytes": returned_log_bytes,
        "truncated": any(bool(item.get("truncated")) for item in files),
    }

    sanitized = sanitize_json(evidence, redact_text=True)
    # Apply caller-supplied literal filtering strictly after redaction so keywords cannot probe secrets.
    if runtime_log_options:
        filter_runtime_logs(sanitized, runtime_log_options)

    return {
        "status": "success",
        "code": "gse_agent_runtime_inspected",
        "summary": "bounded host bk-gse-agent configuration and system logs were inspected",
        "evidence": sanitized,
        "warnings": warnings,
    }


def _build_log_files(
    values: dict[str, str], streams: dict[str, dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    files: list[dict[str, Any]] = []
    unavailable_files: list[dict[str, Any]] = []
    for name, stream_key, path_key in _LOG_STREAM_SPECS:
        stream = streams.get(stream_key)
        path = values.get(path_key)
        unavailable_reason = values.get(f"{stream_key}.unavailable")
        if stream:
            files.append(
                {
                    "name": name,
                    "path": path or stream.get("path"),
                    "resolved_path": values.get(f"{stream_key}.resolved_path"),
                    "mtime_epoch": _optional_int(values.get(f"{stream_key}.mtime_epoch")),
                    "total_size_bytes": stream.get("total_size_bytes"),
                    "returned_size_bytes": stream.get("returned_size_bytes"),
                    "truncated": bool(stream.get("truncated")),
                    "content": str(stream.get("content") or ""),
                }
            )
        elif unavailable_reason or path:
            unavailable_files.append(
                {
                    "name": name,
                    "path": path,
                    "unavailable_reason": unavailable_reason,
                }
            )
    return files, unavailable_files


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
        "unexpected_ownership": (
            "gse_agent_unexpected_ownership",
            "skipped a gse_agent path because its ownership or permissions did not match host root expectations",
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
        "gse_agent_unexpected_ownership",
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


def _optional_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
