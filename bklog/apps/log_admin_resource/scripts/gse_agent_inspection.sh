#!/bin/sh
# Resource-owned fixed read-only probe for host bk-gse-agent config and runtime logs.
# Accepts 1 or 2 server-controlled arguments:
#   $1: host root prefix ("/" or "/var/host")
#   $2 (optional): setup_path hint from NodeMan (safe absolute path or "-")

set -u
LC_ALL=C
export LC_ALL

if [ "$#" -lt 1 ] || [ "$#" -gt 2 ]; then
    exit 64
fi

HOST_ROOT=$1
case "$HOST_ROOT" in
    /|/var/host) ;;
    *) exit 64 ;;
esac

SETUP_PATH_HINT=${2--}
case "$SETUP_PATH_HINT" in
    -)
        SETUP_PATH_HINT=""
        ;;
    /*)
        case "$SETUP_PATH_HINT" in
            *[!A-Za-z0-9_./-]*) exit 64 ;;
            */../*|*/..|../*|..) exit 64 ;;
        esac
        if [ "${#SETUP_PATH_HINT}" -gt 512 ]; then
            exit 64
        fi
        while [ "$SETUP_PATH_HINT" != "/" ]; do
            case "$SETUP_PATH_HINT" in
                */) SETUP_PATH_HINT=${SETUP_PATH_HINT%/} ;;
                *) break ;;
            esac
        done
        if [ "$SETUP_PATH_HINT" = "/" ]; then
            SETUP_PATH_HINT=""
        fi
        ;;
    *)
        exit 64
        ;;
esac

PROTOCOL="bklog.gse_agent.inspection.probe.v1"
PROBE_VERSION="141489826.3"
OUTPUT_BUDGET_BYTES=2097152
OUTPUT_FINAL_RESERVE_BYTES=4096
MAX_CONF_BYTES=65536
MAX_WARN_BYTES=262144
MAX_INFO_BYTES=262144
MAX_SCAN_CANDIDATES=16
MAX_PROC_SCAN=20000
MAX_SYMLINK_HOPS=16

output_used_bytes=0
content_kv_count=0
stream_count=0
output_budget_exhausted=false

prefix=""
if [ "$HOST_ROOT" != "/" ]; then
    prefix="$HOST_ROOT"
fi

require_root_ownership=false
if [ "$HOST_ROOT" = "/" ] || [ "$HOST_ROOT" = "/var/host" ]; then
    require_root_ownership=true
fi

path_owner_uid() {
    stat -c '%u' "$1" 2>/dev/null || stat -f '%u' "$1" 2>/dev/null || true
}

path_mode_octal() {
    stat -c '%a' "$1" 2>/dev/null || stat -f '%Lp' "$1" 2>/dev/null || true
}

is_root_owned_not_world_writable() {
    target_path=$1
    owner_uid=$(path_owner_uid "$target_path")
    [ "$owner_uid" = "0" ] || return 1
    mode_octal=$(path_mode_octal "$target_path")
    case "$mode_octal" in
        ''|*[!0-7]*) return 1 ;;
    esac
    if [ "$(( 0$mode_octal & 02 ))" -ne 0 ]; then
        return 1
    fi
    return 0
}

proc_status_uids_are_root() {
    status_file="$1/status"
    [ -r "$status_file" ] || return 1
    uid_line=$(awk '/^Uid:/ { print $2, $3, $4, $5; exit }' "$status_file" 2>/dev/null || true)
    [ "$uid_line" = "0 0 0 0" ]
}

is_host_root_process() {
    cand_dir=$1
    expected_mnt_ns=$2
    cand_uid=$(path_owner_uid "$cand_dir")
    [ "$cand_uid" = "0" ] || return 1
    if [ -e "$cand_dir/status" ]; then
        proc_status_uids_are_root "$cand_dir" || return 1
    elif [ "$require_root_ownership" = "true" ]; then
        return 1
    fi
    if [ -n "$expected_mnt_ns" ]; then
        cand_mnt_ns=$(readlink "$cand_dir/ns/mnt" 2>/dev/null || true)
        [ "$cand_mnt_ns" = "$expected_mnt_ns" ] || return 1
    fi
    return 0
}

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

to_logical_host_path() {
    raw_in=$1
    if [ -z "$raw_in" ]; then
        return 1
    fi
    if [ "$HOST_ROOT" = "/" ]; then
        case "$raw_in" in
            /*) printf '%s' "$raw_in" ;;
            *) return 1 ;;
        esac
        return 0
    fi
    case "$raw_in" in
        "$HOST_ROOT")
            printf '/'
            ;;
        "$HOST_ROOT"/*)
            printf '%s' "${raw_in#"$HOST_ROOT"}"
            ;;
        /*)
            printf '%s' "$raw_in"
            ;;
        *)
            return 1
            ;;
    esac
}

join_host_path() {
    logical=$1
    if [ "$HOST_ROOT" = "/" ]; then
        printf '%s' "$logical"
    elif [ "$logical" = "/" ]; then
        printf '%s' "$HOST_ROOT"
    else
        printf '%s%s' "$HOST_ROOT" "$logical"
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
        "$HOST_ROOT"|"$HOST_ROOT"/*) return 0 ;;
        *) return 1 ;;
    esac
}

resolve_safe_host_path() {
    # Component-wise symlink resolver confined strictly inside HOST_ROOT.
    # Supports host-absolute directory symlinks (e.g. /var/log/gse -> /data/log/gse)
    # and multi-hop symlinks while rejecting any relative escape above HOST_ROOT.
    logical=$(to_logical_host_path "$1") || {
        printf 'MISSING'
        return 1
    }
    remaining="${logical#/}"
    cur=""
    hops=0

    while [ -n "$remaining" ]; do
        case "$remaining" in
            */*)
                comp=${remaining%%/*}
                remaining=${remaining#*/}
                ;;
            *)
                comp=$remaining
                remaining=""
                ;;
        esac
        if [ -z "$comp" ] || [ "$comp" = "." ]; then
            continue
        fi
        if [ "$comp" = ".." ]; then
            if [ -z "$cur" ]; then
                printf 'ESCAPED'
                return 1
            fi
            case "$cur" in
                */*) cur=${cur%/*} ;;
                *) cur="" ;;
            esac
            continue
        fi

        if [ -z "$cur" ]; then
            next_logical="/$comp"
        else
            next_logical="$cur/$comp"
        fi
        phys=$(join_host_path "$next_logical")

        if [ -L "$phys" ]; then
            if [ "$require_root_ownership" = "true" ]; then
                link_uid=$(path_owner_uid "$phys")
                link_parent=$(dirname "$phys" 2>/dev/null || true)
                if [ "$link_uid" != "0" ] || [ -z "$link_parent" ] || ! is_root_owned_not_world_writable "$link_parent"; then
                    printf 'OWNERSHIP'
                    return 1
                fi
            fi
            hops=$((hops + 1))
            if [ "$hops" -gt "$MAX_SYMLINK_HOPS" ]; then
                printf 'ESCAPED'
                return 1
            fi
            link_target=$(readlink "$phys" 2>/dev/null || true)
            if [ -z "$link_target" ]; then
                printf 'MISSING'
                return 1
            fi
            case "$link_target" in
                /*)
                    cur=""
                    if [ -n "$remaining" ]; then
                        remaining="${link_target#/}/$remaining"
                    else
                        remaining="${link_target#/}"
                    fi
                    ;;
                *)
                    if [ -n "$remaining" ]; then
                        remaining="$link_target/$remaining"
                    else
                        remaining="$link_target"
                    fi
                    ;;
            esac
            continue
        fi

        cur="$next_logical"
    done

    final_logical=${cur:-/}
    final_phys=$(join_host_path "$final_logical")
    if ! within_host_root "$final_phys"; then
        printf 'ESCAPED'
        return 1
    fi
    if [ ! -e "$final_phys" ]; then
        printf 'MISSING'
        return 1
    fi
    printf '%s' "$final_phys"
    return 0
}

resolve_safe_host_file() {
    effective=$(resolve_safe_host_path "$1") || {
        printf '%s' "$effective"
        return 1
    }
    if [ ! -f "$effective" ]; then
        printf 'NOT_REGULAR'
        return 1
    fi
    if [ ! -r "$effective" ]; then
        printf 'PERMISSION_DENIED'
        return 1
    fi
    if [ "$require_root_ownership" = "true" ]; then
        parent_dir=$(dirname "$effective" 2>/dev/null || true)
        if ! is_root_owned_not_world_writable "$effective" || [ -z "$parent_dir" ] || ! is_root_owned_not_world_writable "$parent_dir"; then
            printf 'OWNERSHIP'
            return 1
        fi
    fi
    printf '%s' "$effective"
    return 0
}

resolve_safe_host_dir() {
    effective=$(resolve_safe_host_path "$1") || {
        return 1
    }
    if [ ! -d "$effective" ] || [ ! -r "$effective" ]; then
        return 1
    fi
    if [ "$require_root_ownership" = "true" ]; then
        if ! is_root_owned_not_world_writable "$effective"; then
            return 1
        fi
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
            OWNERSHIP) emit_kv "${blob_name}.unavailable" "unexpected_ownership" ;;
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
    encoded=$(head -c "$returned" "$resolved" 2>/dev/null | base64 | tr -d '\r\n')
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
            OWNERSHIP) emit_kv "${blob_name}.unavailable" "unexpected_ownership" ;;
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
        {
            line = $0
            while (match(line, /"(log|log_path)"[[:space:]]*:[[:space:]]*"([^"]+)"/)) {
                val = substr(line, RSTART, RLENGTH)
                sub(/^"(log|log_path)"[[:space:]]*:[[:space:]]*"/, "", val)
                sub(/"$/, "", val)
                if (length(val) > 0) {
                    print val
                }
                line = substr(line, RSTART + RLENGTH)
            }
        }
    ' "$conf_file" 2>/dev/null
}

dir_has_gse_logs() {
    check_dir=$1
    if [ -e "$check_dir/bk-gse-agent-system.WARN" ] || [ -L "$check_dir/bk-gse-agent-system.WARN" ] || \
       [ -e "$check_dir/bk-gse-agent-system.INFO" ] || [ -L "$check_dir/bk-gse-agent-system.INFO" ]; then
        return 0
    fi
    for rotated in "$check_dir"/bk-gse-agent-system.*.log.WARNING.* "$check_dir"/bk-gse-agent-system.*.log.INFO.*; do
        if [ -f "$rotated" ]; then
            return 0
        fi
    done
    return 1
}

derive_agent_dir_from_exe() {
    exe_in=$1
    bin_dir=$(dirname "$exe_in" 2>/dev/null || true)
    if [ -n "$bin_dir" ] && [ "$bin_dir" != "/" ]; then
        case "$bin_dir" in
            */bin) dirname "$bin_dir" 2>/dev/null || true ;;
            *) printf '%s' "$bin_dir" ;;
        esac
    fi
}

derive_agent_dir_from_conf() {
    conf_in=$1
    etc_dir=$(dirname "$conf_in" 2>/dev/null || true)
    if [ -n "$etc_dir" ] && [ "$etc_dir" != "/" ]; then
        case "$etc_dir" in
            */etc) dirname "$etc_dir" 2>/dev/null || true ;;
            *) printf '%s' "$etc_dir" ;;
        esac
    fi
}

discover_gse_agent_process() {
    # Inspect host /proc read-only to find the active gse_agent process and its config/exe paths.
    # Uses zero-fork /proc/<pid>/comm pre-filtering when available so busy K8s nodes scan fast
    # without missing high-PID processes, and prefers a process with a verified -f/--config file.
    proc_root="${prefix}/proc"
    if [ ! -d "$proc_root" ]; then
        return 0
    fi
    scanned=0
    fallback_pid=""
    fallback_exe=""
    fallback_cwd=""
    fallback_conf_logical=""
    require_root_proc=$require_root_ownership
    if [ "$require_root_proc" != "true" ] && [ -d "$proc_root/1" ]; then
        require_root_proc=true
    fi
    init_mnt_ns=""
    if [ "$require_root_proc" = "true" ] && [ -L "$proc_root/1/ns/mnt" ]; then
        init_mnt_ns=$(readlink "$proc_root/1/ns/mnt" 2>/dev/null || true)
    fi

    for proc_dir in "$proc_root"/[0-9]*; do
        [ -r "$proc_dir/cmdline" ] || continue
        scanned=$((scanned + 1))
        if [ "$scanned" -gt "$MAX_PROC_SCAN" ]; then
            break
        fi
        if [ -r "$proc_dir/comm" ]; then
            comm=""
            IFS= read -r comm < "$proc_dir/comm" 2>/dev/null || true
            case "$comm" in
                gse_agent|bk-gse-agent) ;;
                *) continue ;;
            esac
        fi
        if [ "$require_root_proc" = "true" ]; then
            is_host_root_process "$proc_dir" "$init_mnt_ns" || continue
        fi
        argv=$(tr '\000' '\n' < "$proc_dir/cmdline" 2>/dev/null || true)
        [ -n "$argv" ] || continue
        first=$(printf '%s\n' "$argv" | sed -n '1p')
        case "$first" in
            gse_agent|*/gse_agent)
                cand_pid=${proc_dir##*/}
                cand_exe=$(readlink "$proc_dir/exe" 2>/dev/null || true)
                cand_exe=${cand_exe%" (deleted)"}
                cand_cwd=$(readlink "$proc_dir/cwd" 2>/dev/null || true)
                prev=""
                cand_conf_arg=""
                while IFS= read -r arg; do
                    case "$prev" in
                        -f|--config)
                            cand_conf_arg=$arg
                            break
                            ;;
                    esac
                    case "$arg" in
                        -f=*)
                            cand_conf_arg=${arg#-f=}
                            break
                            ;;
                        --config=*)
                            cand_conf_arg=${arg#--config=}
                            break
                            ;;
                    esac
                    prev=$arg
                done <<EOF
$argv
EOF
                if [ -z "$cand_exe" ]; then
                    case "$first" in
                        /*) cand_exe=$first ;;
                    esac
                fi
                cand_conf_logical=""
                if [ -n "$cand_conf_arg" ]; then
                    case "$cand_conf_arg" in
                        /*)
                            cand_conf_logical=$cand_conf_arg
                            ;;
                        *)
                            if [ -n "$cand_cwd" ]; then
                                cand_conf_logical="${cand_cwd%/}/$cand_conf_arg"
                            elif [ -n "$cand_exe" ]; then
                                cand_exe_dir=$(dirname "$cand_exe" 2>/dev/null || true)
                                cand_conf_logical="${cand_exe_dir%/}/$cand_conf_arg"
                            fi
                            ;;
                    esac
                fi
                if [ -n "$cand_conf_logical" ]; then
                    cand_host_conf=$(join_host_path "$cand_conf_logical")
                    if resolve_safe_host_file "$cand_host_conf" >/dev/null 2>&1; then
                        proc_pid=$cand_pid
                        proc_exe=$cand_exe
                        proc_cwd=$cand_cwd
                        proc_conf_logical=$cand_conf_logical
                        return 0
                    fi
                fi
                if [ -z "$fallback_pid" ]; then
                    fallback_pid=$cand_pid
                    fallback_exe=$cand_exe
                    fallback_cwd=$cand_cwd
                    fallback_conf_logical=$cand_conf_logical
                fi
                ;;
        esac
    done

    if [ -z "$proc_pid" ] && [ -n "$fallback_pid" ]; then
        proc_pid=$fallback_pid
        proc_exe=$fallback_exe
        proc_cwd=$fallback_cwd
        proc_conf_logical=$fallback_conf_logical
    fi
}

emit_kv "protocol" "$PROTOCOL"
emit_kv "probe_version" "$PROBE_VERSION"
emit_kv "host_root" "$HOST_ROOT"
if [ -n "$SETUP_PATH_HINT" ]; then
    emit_kv "setup_path_hint" "$SETUP_PATH_HINT"
fi

if [ "$HOST_ROOT" != "/" ] && [ ! -d "$HOST_ROOT" ]; then
    emit_kv "host_root_missing" "true"
    emit_manifest_kv "manifest_kv_count" "$content_kv_count" || exit 70
    emit_manifest_kv "manifest_stream_count" "$stream_count" || exit 70
    emit_manifest_kv "output_budget_bytes" "$OUTPUT_BUDGET_BYTES" || exit 70
    emit_manifest_kv "output_budget_exhausted" "$output_budget_exhausted" || exit 70
    emit_manifest_kv "completed" "true" || exit 70
    exit 0
fi

# 1. Discover gse_agent.conf dynamically:
#    Priority 1: running host gse_agent process (/proc/*/cmdline -f & exe)
#    Priority 2: NodeMan setup_path hint (when supplied)
#    Priority 3: bounded fallback scan across common installation roots
proc_pid=""
proc_exe=""
proc_cwd=""
proc_conf_logical=""
discover_gse_agent_process

if [ -n "$proc_pid" ]; then
    emit_kv "gse_agent_pid" "$proc_pid"
fi
if [ -n "$proc_exe" ]; then
    emit_kv "process_exe_path" "$proc_exe"
fi

conf_selected=""
conf_source=""
conf_candidate_count=0
proc_agent_dir=""

if [ -n "$proc_exe" ]; then
    proc_agent_dir=$(derive_agent_dir_from_exe "$proc_exe")
fi

# Priority 1a: process -f / --config argument
if [ -n "$proc_conf_logical" ]; then
    cand=$(join_host_path "$proc_conf_logical")
    if [ -e "$cand" ] || [ -L "$cand" ] || resolve_safe_host_path "$cand" >/dev/null 2>&1; then
        conf_selected="$cand"
        conf_source="process_argument"
        conf_candidate_count=1
    fi
fi

# Priority 1b: process exe derived <agent_dir>/etc/gse_agent.conf
if [ -z "$conf_selected" ] && [ -n "$proc_agent_dir" ]; then
    for rel_cand in \
        "${proc_agent_dir}/etc/gse_agent.conf" \
        "${proc_agent_dir}/agent/etc/gse_agent.conf"
    do
        cand=$(join_host_path "$rel_cand")
        if [ -e "$cand" ] || [ -L "$cand" ] || resolve_safe_host_path "$cand" >/dev/null 2>&1; then
            conf_selected="$cand"
            conf_source="process_exe"
            conf_candidate_count=1
            break
        fi
    done
fi

# Priority 2: NodeMan setup_path hint
if [ -z "$conf_selected" ] && [ -n "$SETUP_PATH_HINT" ]; then
    for rel_cand in \
        "${SETUP_PATH_HINT}/agent/etc/gse_agent.conf" \
        "${SETUP_PATH_HINT}/etc/gse_agent.conf"
    do
        cand=$(join_host_path "$rel_cand")
        if [ -e "$cand" ] || [ -L "$cand" ] || resolve_safe_host_path "$cand" >/dev/null 2>&1; then
            conf_selected="$cand"
            conf_source="nodeman_setup_path"
            conf_candidate_count=1
            break
        fi
    done
fi

# Priority 3: bounded fallback scan across common installation roots
if [ -z "$conf_selected" ]; then
    for candidate in \
        ${prefix}/usr/local/gse2*/agent/etc/gse_agent.conf \
        ${prefix}/usr/local/gse/agent/etc/gse_agent.conf \
        ${prefix}/usr/local/gse_*/agent/etc/gse_agent.conf \
        ${prefix}/opt/gse*/agent/etc/gse_agent.conf \
        ${prefix}/data/gse*/agent/etc/gse_agent.conf \
        ${prefix}/etc/gse/gse_agent.conf
    do
        if ! resolve_safe_host_file "$candidate" >/dev/null 2>&1; then
            continue
        fi
        conf_candidate_count=$((conf_candidate_count + 1))
        if [ -z "$conf_selected" ]; then
            conf_selected="$candidate"
            conf_source="fallback_scan"
        fi
        if [ "$conf_candidate_count" -ge "$MAX_SCAN_CANDIDATES" ]; then
            break
        fi
    done
fi

emit_kv "conf_candidate_count" "$conf_candidate_count"
if [ -n "$conf_source" ]; then
    emit_kv "conf_source" "$conf_source"
fi

configured_log_dirs=""
conf_agent_dir=""
if [ -n "$conf_selected" ]; then
    emit_kv "conf_path" "$conf_selected"
    if emit_host_head_blob "gse_agent_conf" "$conf_selected" "$MAX_CONF_BYTES"; then
        resolved_conf=$(resolve_safe_host_file "$conf_selected" 2>/dev/null || true)
        if [ -n "$resolved_conf" ] && [ -r "$resolved_conf" ]; then
            configured_log_dirs=$(extract_log_dir_from_conf "$resolved_conf" || true)
            conf_logical=$(to_logical_host_path "$resolved_conf" 2>/dev/null || true)
        fi
    fi
    if [ -z "${conf_logical-}" ]; then
        conf_logical=$(to_logical_host_path "$conf_selected" 2>/dev/null || true)
    fi
    if [ -n "${conf_logical-}" ]; then
        conf_agent_dir=$(derive_agent_dir_from_conf "$conf_logical")
    fi
else
    emit_kv "gse_agent_conf.unavailable" "not_found"
fi

# 2. Locate gse_agent log directory dynamically:
#    Priority 1: "log" / "log_path" from gse_agent.conf (verified to contain logs)
#    Priority 2: process/config/setup_path agent logs directory
#    Priority 3: common /var/log/gse*, /data/log/gse*, /opt/gse*, /usr/local/gse* directories
log_dir_selected=""
first_existing_configured_dir=""
first_configured_log_raw=""

if [ -n "$configured_log_dirs" ]; then
    while IFS= read -r raw_log_dir; do
        [ -n "$raw_log_dir" ] || continue
        if [ -z "$first_configured_log_raw" ]; then
            first_configured_log_raw="$raw_log_dir"
        fi
        case "$raw_log_dir" in
            /*)
                cand_logical="$raw_log_dir"
                ;;
            *)
                base_dir=${conf_agent_dir:-$proc_agent_dir}
                if [ -n "$base_dir" ]; then
                    cand_logical="${base_dir%/}/$raw_log_dir"
                else
                    continue
                fi
                ;;
        esac
        resolved_dir=$(resolve_safe_host_dir "$(join_host_path "$cand_logical")" 2>/dev/null || true)
        if [ -n "$resolved_dir" ]; then
            if [ -z "$first_existing_configured_dir" ]; then
                first_existing_configured_dir="$resolved_dir"
            fi
            if dir_has_gse_logs "$resolved_dir"; then
                log_dir_selected="$resolved_dir"
                break
            fi
        fi
    done <<EOF
$configured_log_dirs
EOF
    if [ -n "$first_configured_log_raw" ]; then
        emit_kv "configured_log_dir" "$first_configured_log_raw"
    fi
fi

if [ -z "$log_dir_selected" ]; then
    for rel_dir in \
        "${proc_agent_dir:+$proc_agent_dir/logs}" \
        "${proc_agent_dir:+$proc_agent_dir/log}" \
        "${conf_agent_dir:+$conf_agent_dir/logs}" \
        "${conf_agent_dir:+$conf_agent_dir/log}" \
        "${SETUP_PATH_HINT:+$SETUP_PATH_HINT/agent/logs}" \
        "${SETUP_PATH_HINT:+$SETUP_PATH_HINT/logs}"
    do
        [ -n "$rel_dir" ] || continue
        resolved_dir=$(resolve_safe_host_dir "$(join_host_path "$rel_dir")" 2>/dev/null || true)
        if [ -n "$resolved_dir" ] && dir_has_gse_logs "$resolved_dir"; then
            log_dir_selected="$resolved_dir"
            break
        fi
    done
fi

if [ -z "$log_dir_selected" ]; then
    for dir_candidate in \
        ${prefix}/var/log/gse2* \
        ${prefix}/var/log/gse \
        ${prefix}/var/log/gse_* \
        ${prefix}/data/log/gse* \
        ${prefix}/data/var/log/gse* \
        ${prefix}/opt/gse*/agent/logs \
        ${prefix}/data/gse*/agent/logs \
        ${prefix}/usr/local/gse2*/agent/logs \
        ${prefix}/usr/local/gse/agent/logs
    do
        resolved_dir=$(resolve_safe_host_dir "$dir_candidate" 2>/dev/null || true)
        if [ -n "$resolved_dir" ] && dir_has_gse_logs "$resolved_dir"; then
            log_dir_selected="$resolved_dir"
            break
        fi
    done
fi

if [ -z "$log_dir_selected" ] && [ -n "$first_existing_configured_dir" ]; then
    log_dir_selected="$first_existing_configured_dir"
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
