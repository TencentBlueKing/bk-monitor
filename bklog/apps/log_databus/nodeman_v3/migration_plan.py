"""
Tencent is pleased to support the open source community by making BK-LOG 蓝鲸日志平台 available.
Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
BK-LOG 蓝鲸日志平台 is licensed under the MIT License.
License for BK-LOG 蓝鲸日志平台:
--------------------------------------------------------------------
Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
documentation files (the "Software"), to deal in the Software without restriction, including without limitation
the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software,
and to permit persons to whom the Software is furnished to do so, subject to the following conditions:
The above copyright notice and this permission notice shall be included in all copies or substantial
portions of the Software.
THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT
LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN
NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY,
WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE
SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
We undertake not to change the open source license (MIT license) applicable to the current version of
the project delivered to anyone in the future.
"""

import copy
from collections import Counter
from contextlib import contextmanager

from django.db.models import F, Q

from apps.api import NodeApi
from apps.exceptions import ApiError
from apps.log_databus.constants import LogPluginInfo, TargetObjectTypeEnum
from apps.log_databus.exceptions import StorageNotExistException
from apps.log_databus.models import CollectorConfig
from apps.log_databus.nodeman_v3.client import get_client
from apps.log_databus.nodeman_v3.constants import (
    RESOURCE_TYPE_COLLECTOR_CONFIG,
    SCOPE_TYPE_INSTANCE,
    NodeManV3OperationStatus,
    NodeManV3OperationType,
)
from apps.log_databus.nodeman_v3.exceptions import (
    BaseNodeManV3Exception,
    NodeManV3CapabilityBlocked,
)
from apps.log_databus.nodeman_v3.installer import NodeManV3CollectorInstaller
from apps.log_databus.nodeman_v3.models import NodeManV3Binding
from apps.log_databus.nodeman_v3.policy import (
    SubscriptionStepsTranslator,
    build_policy_payload,
    calculate_fingerprint,
    merge_scopes,
)
from apps.log_databus.nodeman_v3.scopes import build_scopes
from apps.log_databus.nodeman_v3.targets import expand_target_hosts
from apps.log_databus.nodeman_v3.versions import resolve_plugin_version
from apps.utils.local import del_local_param, get_local_param, set_local_param

MIGRATION_RESOURCE = "collector_migration"
SUBSCRIPTION_BATCH_SIZE = 100
PROCESS_PAGE_SIZE = 100


def _read_v2_subscriptions(bk_tenant_id, bk_biz_id, subscription_ids):
    subscriptions = {}
    failed_ids = set()
    ids = sorted(subscription_ids)
    for offset in range(0, len(ids), SUBSCRIPTION_BATCH_SIZE):
        batch = ids[offset : offset + SUBSCRIPTION_BATCH_SIZE]
        try:
            result = NodeApi.get_subscription_info(
                {"subscription_id_list": batch, "bk_biz_id": bk_biz_id, "no_request": True},
                bk_tenant_id=bk_tenant_id,
                request_cookies=False,
            )
        except ApiError:
            failed_ids.update(batch)
            continue
        rows = result.get("list") if isinstance(result, dict) else result
        if not isinstance(rows, list):
            failed_ids.update(batch)
            continue
        subscriptions.update((row["id"], row) for row in rows if isinstance(row, dict) and row.get("id") in batch)
    return subscriptions, failed_ids


def _read_processes(fetch, bk_biz_id):
    processes = []
    offset = 0
    while True:
        result = fetch(
            {
                "page": {"offset": offset, "limit": PROCESS_PAGE_SIZE},
                "exact_include_conditions": {"bk_biz_id": [bk_biz_id], "plugin_name": [LogPluginInfo.NAME]},
            }
        )
        rows = result.get("items") or []
        total = result.get("total")
        if not isinstance(total, int) or offset + len(rows) > total or (not rows and offset < total):
            raise ValueError("Incomplete NodeMan process inventory")
        for row in rows:
            if int(row["bk_biz_id"]) != bk_biz_id or row.get("plugin_name") != LogPluginInfo.NAME:
                raise ValueError("NodeMan returned a process outside the requested business and plugin")
            info = row.get("process_info") or {}
            processes.append(
                {
                    "bk_host_id": int(row["bk_host_id"]),
                    "status": info.get("status"),
                    "version": info.get("version"),
                    "last_sync_at": info.get("last_sync_at"),
                }
            )
        offset += len(rows)
        if offset >= total:
            return processes


def _target_scopes(collector, source, issues):
    bk_biz_id = collector.bk_biz_id
    if collector.target_object_type != TargetObjectTypeEnum.HOST.value:
        issues.append("v3_requires_host_scope")
        return []
    expected = build_scopes(bk_biz_id, collector.target_node_type, collector.target_nodes)
    if source is None:
        return expected
    source_scope = source.get("scope") or {}
    source_biz_ids = source.get("bk_biz_scope") or []
    if source_scope.get("bk_biz_id") != bk_biz_id or any(biz_id != bk_biz_id for biz_id in source_biz_ids):
        issues.append("v2_subscription_crosses_business_boundary")
        return expected
    if source_scope.get("object_type") != collector.target_object_type:
        issues.append("v2_subscription_object_type_differs")
        return expected
    actual = build_scopes(bk_biz_id, source_scope.get("node_type"), source_scope.get("nodes"))
    # Scope lists represent sets, so reordering host IDs must not look like drift.
    if not _equivalent_scopes(actual, expected):
        issues.append("v2_subscription_scope_differs")
    return expected


def _equivalent_scopes(left, right):
    return merge_scopes([left, right]) == merge_scopes([left]) and merge_scopes([right, left]) == merge_scopes([right])


def _collector_plan(bk_tenant_id, collector, binding, source, subscription_error):
    issues = []
    entry = {
        "collector_config_id": collector.collector_config_id,
        "scenario": collector.collector_scenario_id,
        "subscription_id": collector.subscription_id,
        "bk_data_id": collector.bk_data_id,
        "is_active": collector.is_active,
        "current_backend": "v3" if binding else "v2",
        "existing_deploy_policy_id": binding.deploy_policy_id if binding else None,
        "v2_subscription_enabled": source.get("enable") if source is not None else None,
        "issues": issues,
    }
    if binding and binding.bk_tenant_id != bk_tenant_id:
        entry["existing_deploy_policy_id"] = None
        issues.append("v3_binding_tenant_differs")
    if binding and not binding.deploy_policy_id:
        issues.append("v3_binding_missing_policy")
    if collector.subscription_id:
        if subscription_error:
            issues.append("v2_subscription_query_failed")
        elif source is None:
            issues.append("v2_subscription_not_returned")
        else:
            steps = source.get("steps") or []
            if not any((step.get("config") or {}).get("plugin_name") == LogPluginInfo.NAME for step in steps):
                issues.append("v2_subscription_missing_bkunifylogbeat_step")
            data_ids = {
                str(((step.get("params") or {}).get("context") or {}).get("dataid"))
                for step in steps
                if step.get("id") == LogPluginInfo.NAME
            }
            if data_ids != {str(collector.bk_data_id)}:
                issues.append("v2_subscription_dataid_differs")
            if not binding and source.get("enable") != collector.is_active:
                issues.append("v2_subscription_enabled_state_differs")
            if binding and source.get("enable") is True:
                issues.append("v2_subscription_still_enabled_for_v3_collector")
            elif binding and source.get("enable") is not False:
                issues.append("v2_subscription_unknown_state_for_v3_collector")

    try:
        entry["configured_scopes"] = _target_scopes(collector, source, issues)
        if collector.target_object_type == TargetObjectTypeEnum.HOST.value:
            entry["expected_host_ids"] = sorted(
                expand_target_hosts(collector.bk_biz_id, collector.target_node_type, collector.target_nodes)
            )
    except NodeManV3CapabilityBlocked as error:
        issues.append(str(error))
    except (ApiError, KeyError, TypeError, ValueError) as error:
        issues.append(f"target_scope_unavailable:{type(error).__name__}")

    if collector.target_object_type != TargetObjectTypeEnum.HOST.value:
        return entry
    try:
        installer = NodeManV3CollectorInstaller(collector)
        params = copy.deepcopy(collector.params or {})
        params.setdefault("encoding", collector.data_encoding)
        candidate = build_policy_payload(
            collector_config_id=collector.collector_config_id,
            bk_biz_id=collector.bk_biz_id,
            target_node_type=collector.target_node_type,
            target_nodes=collector.target_nodes if collector.is_active else [],
            steps=installer.build_steps(params),
        )
        # Do not output the original context: inputs can include Redis and Kafka credentials.
        entry["candidate_policy"] = {
            "name": candidate["name"],
            "fingerprint": calculate_fingerprint(candidate),
            "scopes": candidate["scopes"],
            "templates": [
                detail["template_name"]
                for spec in candidate["specs"]
                for detail in spec["param"]["config_files_detail"]
            ],
        }
        if source is not None:
            try:
                source_specs = SubscriptionStepsTranslator().build_specs(source.get("steps") or [])
            except NodeManV3CapabilityBlocked:
                issues.append("v2_subscription_config_not_translatable")
            else:
                if source_specs != candidate["specs"]:
                    issues.append("v2_subscription_config_differs_from_current_bklog_config")
    except NodeManV3CapabilityBlocked as error:
        issues.append(str(error))
    except StorageNotExistException:
        issues.append("edge_kafka_cluster_not_found")
    except (ApiError, KeyError, TypeError, ValueError, NotImplementedError) as error:
        issues.append(f"v3_policy_unavailable:{type(error).__name__}")
    return entry


@contextmanager
def migration_tenant(bk_tenant_id):
    """Use the migration tenant for helpers that resolve identity from local context."""
    previous_tenant_id = get_local_param("bk_tenant_id")
    set_local_param("bk_tenant_id", bk_tenant_id)
    try:
        yield
    finally:
        if previous_tenant_id is None:
            del_local_param("bk_tenant_id")
        else:
            set_local_param("bk_tenant_id", previous_tenant_id)


def build_business_migration_plan(bk_tenant_id, bk_biz_id):
    """Inventory BKLog-owned subscriptions and V3 bindings without writing either control plane."""
    with migration_tenant(bk_tenant_id):
        return _build_business_migration_plan(bk_tenant_id, bk_biz_id)


def _build_business_migration_plan(bk_tenant_id, bk_biz_id):
    bindings = {}
    ambiguous = set()
    for binding in NodeManV3Binding.objects.filter(
        bk_biz_id=bk_biz_id, resource_type=RESOURCE_TYPE_COLLECTOR_CONFIG
    ).order_by("collector_config_id", "bk_tenant_id"):
        if binding.collector_config_id in bindings:
            ambiguous.add(binding.collector_config_id)
        bindings[binding.collector_config_id] = binding
    collectors = list(
        CollectorConfig.objects.filter(
            Q(subscription_id__gt=0) | Q(collector_config_id__in=bindings), bk_biz_id=bk_biz_id
        ).order_by("collector_config_id")
    )
    subscription_uses = Counter(collector.subscription_id for collector in collectors if collector.subscription_id)
    subscriptions, failed_ids = _read_v2_subscriptions(bk_tenant_id, bk_biz_id, subscription_uses)
    entries = []
    for collector in collectors:
        entry = _collector_plan(
            bk_tenant_id,
            collector,
            bindings.get(collector.collector_config_id),
            subscriptions.get(collector.subscription_id),
            collector.subscription_id in failed_ids,
        )
        if collector.collector_config_id in ambiguous:
            entry["existing_deploy_policy_id"] = None
            entry["issues"].append("v3_binding_ambiguous")
        if subscription_uses[collector.subscription_id] > 1:
            entry["issues"].append("v2_subscription_shared_between_collectors")
        entries.append(entry)
    plan = {
        "mode": "read_only",
        "bk_tenant_id": bk_tenant_id,
        "bk_biz_id": bk_biz_id,
        "collectors": entries,
        "issues": [],
    }
    # A V2 deletion does not know about configurations staged by --prepare_only.
    pending_ids = [entry["collector_config_id"] for entry in entries if entry["current_backend"] == "v2"]
    orphan_preparations = NodeManV3Binding.objects.filter(
        bk_tenant_id=bk_tenant_id,
        bk_biz_id=bk_biz_id,
        resource_type=MIGRATION_RESOURCE,
        collector_config_id__gt=0,
    ).exclude(collector_config_id__in=pending_ids)
    stale_ids = sorted(orphan_preparations.filter(is_enabled=True).values_list("collector_config_id", flat=True))
    # Older commands could discard the original hosts before the empty-scope update succeeded.
    # Do not guess those hosts or report completion when that update is still unverified.
    missing_snapshots = orphan_preparations.filter(
        is_enabled=False,
        operations__generation=F("generation"),
        operations__operation_type=NodeManV3OperationType.RECONCILE,
        operations__request_summary__scope_types=[],
        operations__status__in=[
            status for status in NodeManV3OperationStatus if status != NodeManV3OperationStatus.SUCCESS
        ],
    )
    missing_snapshots = missing_snapshots.filter(operations__request_summary__scope_types__0=SCOPE_TYPE_INSTANCE)
    if lost_ids := sorted(set(missing_snapshots.values_list("collector_config_id", flat=True))):
        plan["missing_cleanup_snapshot_ids"] = lost_ids
        plan["issues"].append("missing_cleanup_snapshots")
    if stale_ids:
        plan["stale_prepared_collector_ids"] = stale_ids
    orphan_bindings = sorted(set(bindings) - {collector.collector_config_id for collector in collectors})
    if orphan_bindings:
        plan["orphan_v3_binding_collector_ids"] = orphan_bindings
        plan["issues"].append("orphan_v3_bindings")
    if not collectors and not bindings:
        if not stale_ids and not lost_ids:
            plan["issues"].append("no_bklog_subscriptions_or_v3_bindings")
        return plan
    client = get_client(bk_biz_id, bk_tenant_id=bk_tenant_id)
    if subscription_uses:
        try:
            plan["v3_default_plugin_version"] = resolve_plugin_version(client)
        except NodeManV3CapabilityBlocked as error:
            plan["issues"].append(str(error))
        except BaseNodeManV3Exception:
            plan["issues"].append("v3_release_query_failed")
    for version, fetch in (("v2", client.list_v2_processes), ("v3", client.list_processes)):
        try:
            plan[f"{version}_process_records"] = _read_processes(fetch, bk_biz_id)
        except (BaseNodeManV3Exception, KeyError, TypeError, ValueError):
            plan["issues"].append(f"{version}_process_inventory_unavailable")
    active_v2_entries = [entry for entry in entries if entry["current_backend"] == "v2" and entry["is_active"]]
    unresolved_collectors = [
        entry["collector_config_id"] for entry in active_v2_entries if "expected_host_ids" not in entry
    ]
    active_v2_hosts = {host_id for entry in active_v2_entries for host_id in entry.get("expected_host_ids", [])}
    plan["active_v2_expected_host_ids"] = sorted(active_v2_hosts)
    if unresolved_collectors:
        plan["active_v2_collectors_with_unresolved_targets"] = unresolved_collectors
        plan["issues"].append("active_v2_target_inventory_incomplete")
    if "v2_process_records" in plan:
        recorded_v2_hosts = {process["bk_host_id"] for process in plan["v2_process_records"]}
        plan["active_v2_hosts_without_process_records"] = sorted(active_v2_hosts - recorded_v2_hosts)
        # A host may still belong to an unresolved collector's scope.
        if not unresolved_collectors:
            plan["v2_process_hosts_outside_active_targets"] = sorted(recorded_v2_hosts - active_v2_hosts)
    if "v3_process_records" in plan:
        running_v3_hosts = {
            process["bk_host_id"] for process in plan["v3_process_records"] if process["status"] == "running"
        }
        plan["active_v2_hosts_with_running_v3_records"] = sorted(active_v2_hosts & running_v3_hosts)
    return plan
