#!/bin/sh
# Resource-owned fixed read-only probe for host bk-gse-agent config and runtime logs.
# Accepts only one server-controlled host root prefix: "/" or "/var/host".

set -u
LC_ALL=C
export LC_ALL

if [ "$#" -ne 1 ]; then
    exit 64
fi

HOST_ROOT=$1
case "$HOST_ROOT" in
    /|/var/host) ;;
    *) exit 64 ;;
esac

PROTOCOL="bklog.gse_agent.inspection.probe.v1"
PROBE_VERSION="141489826.1"
OUTPUT_BUDGET_BYTES=2097152
OUTPUT_FINAL_RESERVE_BYTES=4096
MAX_CONF_BYTES=65536
MAX_WARN_BYTES=262144
MAX_INFO_BYTES=262144
MAX_SCAN_CANDIDATES=16

output_used_bytes=0
content_kv_count=0
stream_count=0
output_budget_exhausted=false

safe_field() {
    printf '%s' "$1" | tr '\t\r\n' '___'
}

emit_kv() {
    key=$(safe_field "$1")
    value=$(safe_field "${2-}")
    line=$(printf 'BKLOG_KV\t%s\t%s' "$key" "$value")
    line_size=$((${#line} + 1))
    if [ "$((output_used_bytes + line_size + OUTPUT_FINAL_RESERVE_BYTES))" -gt "$OUTPUT_BUDGET_BYTES" ]; then
        output_budget_exhausted=true
        return 1
    fi
    printf '%s\n' "$line"
    output_used_bytes=$((output_used_bytes + line_size))
    content_kv_count=$((content_kv_count + 1))
}

emit_manifest_kv() {
    key=$(safe_field "$1")
    value=$(safe_field "${2-}")
    line=$(printf 'BKLOG_KV\t%s\t%s' "$key" "$value")
    line_size=$((${#line} + 1))
    if [ "$((output_used_bytes + line_size))" -gt "$OUTPUT_BUDGET_BYTES" ]; then
        return 1
    fi
    printf '%s\n' "$line"
    output_used_bytes=$((output_used_bytes + line_size))
}

decoded_base64_size() {
    encoded_value=$1
    if [ -z "$encoded_value" ]; then
        printf '0'
        return
    fi
    printf '%s' "$encoded_value" | base64 -d 2>/dev/null | wc -c | tr -d ' '
}

emit_encoded_stream() {
    stream_name_value=$(safe_field "$1")
    stream_path_value=$(safe_field "$2")
    stream_returned=$3
    stream_total=$4
    stream_truncated=$5
    stream_encoded=$6
    stream_encoded_size=${#stream_encoded}
    stream_header=$(printf 'BKLOG_STREAM\t%s\t%s\t%s\t%s\t%s\t%s' \
        "$stream_name_value" "$stream_path_value" "$stream_returned" "$stream_total" \
        "$stream_truncated" "$stream_encoded_size")
    stream_payload=$(printf 'BKLOG_B64\t%s\t%s' "$stream_name_value" "$stream_encoded")
    stream_end=$(printf 'BKLOG_END_STREAM\t%s' "$stream_name_value")
    stream_output_size=$((${#stream_header} + ${#stream_payload} + ${#stream_end} + 3))
    if [ "$((output_used_bytes + stream_output_size + OUTPUT_FINAL_RESERVE_BYTES))" -gt "$OUTPUT_BUDGET_BYTES" ]; then
        output_budget_exhausted=true
        emit_kv "${stream_name_value}.unavailable" "output_budget_exhausted" || true
        return 1
    fi
    printf '%s\n%s\n%s\n' "$stream_header" "$stream_payload" "$stream_end"
    output_used_bytes=$((output_used_bytes + stream_output_size))
    stream_count=$((stream_count + 1))
}

is_safe_abs_path() {
    candidate=$1
    case "$candidate" in
        /*) ;;
        *) return 1 ;;
    esac
    case "$candidate" in
        */../*|*/..|../*|..) return 1 ;;
    esac
    return 0
}

join_host_path() {
    rel=$1
    if ! is_safe_abs_path "$rel"; then
        return 1
    fi
    if [ "$HOST_ROOT" = "/" ]; then
        printf '%s' "$rel"
    else
        case "$rel" in
            "$HOST_ROOT"|"$HOST_ROOT"/*) printf '%s' "$rel" ;;
            *) printf '%s%s' "$HOST_ROOT" "$rel" ;;
        esac
    fi
}

within_host_root() {
    target=$1
    if [ "$HOST_ROOT" = "/" ]; then
        case "$target" in
            /*) return 0 ;;
            *) return 1 ;;
        esac
    fi
    case "$target" in
        "$HOST_ROOT"/*) return 0 ;;
        *) return 1 ;;
    esac
}

resolve_safe_host_file() {
    # Resolve a path (and handle host-root absolute symlinks) while ensuring the
    # final target stays strictly inside HOST_ROOT.
    raw_path=$1
    if [ -z "$raw_path" ]; then
        printf 'MISSING'
        return 1
    fi
    if [ ! -e "$raw_path" ] && [ ! -L "$raw_path" ]; then
        printf 'MISSING'
        return 1
    fi
    effective="$raw_path"
    if [ -L "$raw_path" ]; then
        link_target=$(readlink "$raw_path" 2>/dev/null || true)
        case "$link_target" in
            /*)
                if [ "$HOST_ROOT" != "/" ]; then
                    if ! is_safe_abs_path "$link_target"; then
                        printf 'ESCAPED'
                        return 1
                    fi
                    effective=$(join_host_path "$link_target") || {
                        printf 'ESCAPED'
                        return 1
                    }
                fi
                ;;
        esac
    fi
    if command -v readlink >/dev/null 2>&1; then
        resolved=$(readlink -f "$effective" 2>/dev/null || true)
        if [ -n "$resolved" ]; then
            if ! within_host_root "$resolved"; then
                printf 'ESCAPED'
                return 1
            fi
            effective="$resolved"
        fi
    fi
    if ! within_host_root "$effective"; then
        printf 'ESCAPED'
        return 1
    fi
    if [ ! -e "$effective" ]; then
        printf 'MISSING'
        return 1
    fi
    if [ ! -f "$effective" ]; then
        printf 'NOT_REGULAR'
        return 1
    fi
    if [ ! -r "$effective" ]; then
        printf 'PERMISSION_DENIED'
        return 1
    fi
    printf '%s' "$effective"
    return 0
}

emit_host_head_blob() {
    blob_name=$1
    raw_path=$2
    maximum=$3
    resolved=$(resolve_safe_host_file "$raw_path") || {
        case "$resolved" in
            ESCAPED) emit_kv "${blob_name}.unavailable" "symlink_escaped" ;;
            PERMISSION_DENIED) emit_kv "${blob_name}.unavailable" "permission_denied" ;;
            NOT_REGULAR) emit_kv "${blob_name}.unavailable" "not_regular_file" ;;
            *) emit_kv "${blob_name}.unavailable" "not_found" ;;
        esac
        return 1
    }
    if ! command -v base64 >/dev/null 2>&1; then
        emit_kv "${blob_name}.unavailable" "base64_missing"
        return 1
    fi
    emit_kv "${blob_name}.resolved_path" "$resolved"
    total=$(wc -c < "$resolved" 2>/dev/null | tr -d ' ')
    case "$total" in
        ''|*[!0-9]*) total=0 ;;
    esac
    emit_kv "${blob_name}.mtime_epoch" "$(stat -Lc '%Y' "$resolved" 2>/dev/null || stat -Lf '%m' "$resolved" 2>/dev/null || true)"
    returned=$total
    truncated=false
    if [ "$returned" -gt "$maximum" ]; then
        returned=$maximum
        truncated=true
    fi
    encoded=$(dd if="$resolved" bs=1 count="$returned" 2>/dev/null | base64 | tr -d '\r\n')
    actual_returned=$(decoded_base64_size "$encoded")
    emit_encoded_stream "$blob_name" "$raw_path" "$actual_returned" "$total" "$truncated" "$encoded" || true
    return 0
}

emit_host_tail_blob() {
    blob_name=$1
    raw_path=$2
    maximum=$3
    resolved=$(resolve_safe_host_file "$raw_path") || {
        case "$resolved" in
            ESCAPED) emit_kv "${blob_name}.unavailable" "symlink_escaped" ;;
            PERMISSION_DENIED) emit_kv "${blob_name}.unavailable" "permission_denied" ;;
            NOT_REGULAR) emit_kv "${blob_name}.unavailable" "not_regular_file" ;;
            *) emit_kv "${blob_name}.unavailable" "not_found" ;;
        esac
        return 1
    }
    if ! command -v base64 >/dev/null 2>&1; then
        emit_kv "${blob_name}.unavailable" "base64_missing"
        return 1
    fi
    emit_kv "${blob_name}.resolved_path" "$resolved"
    total=$(wc -c < "$resolved" 2>/dev/null | tr -d ' ')
    case "$total" in
        ''|*[!0-9]*) total=0 ;;
    esac
    emit_kv "${blob_name}.mtime_epoch" "$(stat -Lc '%Y' "$resolved" 2>/dev/null || stat -Lf '%m' "$resolved" 2>/dev/null || true)"
    returned=$total
    truncated=false
    if [ "$returned" -gt "$maximum" ]; then
        returned=$maximum
        truncated=true
    fi
    encoded=$(tail -c "$returned" "$resolved" 2>/dev/null | base64 | tr -d '\r\n')
    actual_returned=$(decoded_base64_size "$encoded")
    emit_encoded_stream "$blob_name" "$raw_path" "$actual_returned" "$total" "$truncated" "$encoded" || true
    return 0
}

extract_log_dir_from_conf() {
    conf_file=$1
    awk '
        match($0, /"log"[[:space:]]*:[[:space:]]*"([^"]+)"/) {
            val = substr($0, RSTART, RLENGTH)
            sub(/^"log"[[:space:]]*:[[:space:]]*"/, "", val)
            sub(/"$/, "", val)
            if (val ~ /^\//) {
                print val
                exit 0
            }
        }
    ' "$conf_file" 2>/dev/null
}

emit_kv "protocol" "$PROTOCOL"
emit_kv "probe_version" "$PROBE_VERSION"
emit_kv "host_root" "$HOST_ROOT"

if [ "$HOST_ROOT" != "/" ] && [ ! -d "$HOST_ROOT" ]; then
    emit_kv "host_root_missing" "true"
    emit_manifest_kv "manifest_kv_count" "$content_kv_count" || exit 70
    emit_manifest_kv "manifest_stream_count" "$stream_count" || exit 70
    emit_manifest_kv "output_budget_bytes" "$OUTPUT_BUDGET_BYTES" || exit 70
    emit_manifest_kv "output_budget_exhausted" "$output_budget_exhausted" || exit 70
    emit_manifest_kv "completed" "true" || exit 70
    exit 0
fi

# 1. Discover gse_agent.conf from fixed allowlisted installation roots.
conf_selected=""
conf_candidate_count=0
prefix=""
if [ "$HOST_ROOT" != "/" ]; then
    prefix="$HOST_ROOT"
fi

for candidate in \
    ${prefix}/usr/local/gse2*/agent/etc/gse_agent.conf \
    ${prefix}/usr/local/gse/agent/etc/gse_agent.conf \
    ${prefix}/usr/local/gse_*/agent/etc/gse_agent.conf \
    ${prefix}/etc/gse/gse_agent.conf
do
    if [ ! -e "$candidate" ] && [ ! -L "$candidate" ]; then
        continue
    fi
    conf_candidate_count=$((conf_candidate_count + 1))
    if [ -z "$conf_selected" ]; then
        conf_selected="$candidate"
    fi
    if [ "$conf_candidate_count" -ge "$MAX_SCAN_CANDIDATES" ]; then
        break
    fi
done

emit_kv "conf_candidate_count" "$conf_candidate_count"
configured_log_dir=""
if [ -n "$conf_selected" ]; then
    emit_kv "conf_path" "$conf_selected"
    if emit_host_head_blob "gse_agent_conf" "$conf_selected" "$MAX_CONF_BYTES"; then
        resolved_conf=$(resolve_safe_host_file "$conf_selected" 2>/dev/null || true)
        if [ -n "$resolved_conf" ] && [ -r "$resolved_conf" ]; then
            configured_log_dir=$(extract_log_dir_from_conf "$resolved_conf" || true)
        fi
    fi
else
    emit_kv "gse_agent_conf.unavailable" "not_found"
fi

# Native host execution can safely read gse_agent version; never exec host binaries inside a container.
if [ "$HOST_ROOT" = "/" ] && [ -n "$conf_selected" ]; then
    agent_dir=$(dirname "$(dirname "$conf_selected")" 2>/dev/null || true)
    if [ -n "$agent_dir" ] && [ -x "$agent_dir/bin/gse_agent" ]; then
        agent_version=$("$agent_dir/bin/gse_agent" -v 2>&1 | head -n 5 | tr '\n' ' ')
        if [ -n "$agent_version" ]; then
            emit_kv "gse_agent_version" "$agent_version"
        fi
    fi
fi

# 2. Locate gse_agent log directory: prefer configured "log" path, fall back to standard roots.
log_dir_selected=""
if [ -n "$configured_log_dir" ]; then
    emit_kv "configured_log_dir" "$configured_log_dir"
    mapped_dir=$(join_host_path "$configured_log_dir" 2>/dev/null || true)
    if [ -n "$mapped_dir" ] && [ -d "$mapped_dir" ]; then
        log_dir_selected="$mapped_dir"
    fi
fi

if [ -z "$log_dir_selected" ]; then
    for dir_candidate in \
        ${prefix}/var/log/gse2* \
        ${prefix}/var/log/gse \
        ${prefix}/var/log/gse_* \
        ${prefix}/usr/local/gse2*/agent/logs \
        ${prefix}/usr/local/gse/agent/logs
    do
        if [ ! -d "$dir_candidate" ]; then
            continue
        fi
        if [ -e "$dir_candidate/bk-gse-agent-system.WARN" ] || [ -L "$dir_candidate/bk-gse-agent-system.WARN" ] || \
           [ -e "$dir_candidate/bk-gse-agent-system.INFO" ] || [ -L "$dir_candidate/bk-gse-agent-system.INFO" ]; then
            log_dir_selected="$dir_candidate"
            break
        fi
        # Also match rotated glog files when symlink is absent.
        for rotated in "$dir_candidate"/bk-gse-agent-system.*.log.WARNING.* "$dir_candidate"/bk-gse-agent-system.*.log.INFO.*; do
            if [ -f "$rotated" ]; then
                log_dir_selected="$dir_candidate"
                break
            fi
        done
        if [ -n "$log_dir_selected" ]; then
            break
        fi
    done
fi

if [ -n "$log_dir_selected" ]; then
    emit_kv "log_dir" "$log_dir_selected"

    warn_path=""
    if [ -e "$log_dir_selected/bk-gse-agent-system.WARN" ] || [ -L "$log_dir_selected/bk-gse-agent-system.WARN" ]; then
        warn_path="$log_dir_selected/bk-gse-agent-system.WARN"
    else
        warn_path=$(find "$log_dir_selected" -maxdepth 1 -type f -name 'bk-gse-agent-system.*.log.WARNING.*' 2>/dev/null | sort | tail -n 1)
    fi
    if [ -n "$warn_path" ]; then
        emit_kv "warn_log_path" "$warn_path"
        emit_host_tail_blob "gse_agent_warn_log" "$warn_path" "$MAX_WARN_BYTES" || true
    else
        emit_kv "gse_agent_warn_log.unavailable" "not_found"
    fi

    info_path=""
    if [ -e "$log_dir_selected/bk-gse-agent-system.INFO" ] || [ -L "$log_dir_selected/bk-gse-agent-system.INFO" ]; then
        info_path="$log_dir_selected/bk-gse-agent-system.INFO"
    else
        info_path=$(find "$log_dir_selected" -maxdepth 1 -type f -name 'bk-gse-agent-system.*.log.INFO.*' 2>/dev/null | sort | tail -n 1)
    fi
    if [ -n "$info_path" ]; then
        emit_kv "info_log_path" "$info_path"
        emit_host_tail_blob "gse_agent_info_log" "$info_path" "$MAX_INFO_BYTES" || true
    else
        emit_kv "gse_agent_info_log.unavailable" "not_found"
    fi
else
    emit_kv "log_dir_unavailable" "not_found"
    emit_kv "gse_agent_warn_log.unavailable" "not_found"
    emit_kv "gse_agent_info_log.unavailable" "not_found"
fi

emit_manifest_kv "manifest_kv_count" "$content_kv_count" || exit 70
emit_manifest_kv "manifest_stream_count" "$stream_count" || exit 70
emit_manifest_kv "output_budget_bytes" "$OUTPUT_BUDGET_BYTES" || exit 70
emit_manifest_kv "output_budget_exhausted" "$output_budget_exhausted" || exit 70
emit_manifest_kv "completed" "true" || exit 70
exit 0
