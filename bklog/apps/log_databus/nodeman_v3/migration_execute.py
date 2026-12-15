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

import re
import time
from collections import defaultdict
from copy import deepcopy

from django.core.management.base import CommandError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.api import NodeApi
from apps.log_databus.constants import LogPluginInfo
from apps.log_databus.models import CollectorConfig
from apps.log_databus.nodeman_v3.client import get_client
from apps.log_databus.nodeman_v3.constants import (
    RESOURCE_TYPE_COLLECTOR_CONFIG,
    SCOPE_TYPE_INSTANCE,
    SUB_CONFIG_NAME_DEPLOY_INFIX,
    NodeManV3DispatchStatus,
    NodeManV3OperationStatus,
    NodeManV3OperationType,
)
from apps.log_databus.nodeman_v3.identity import build_sub_config_name, sub_config_names_for_host
from apps.log_databus.nodeman_v3.installer import NodeManV3CollectorInstaller
from apps.log_databus.nodeman_v3.migration_plan import (
    MIGRATION_RESOURCE,
    _read_processes,
    _read_v2_subscriptions,
    build_business_migration_plan,
    migration_tenant,
)
from apps.log_databus.nodeman_v3.models import (
    NodeManV3Binding,
    NodeManV3Operation,
    NodeManV3SubConfigTarget,
)
from apps.log_databus.nodeman_v3.policy import calculate_fingerprint
from apps.log_databus.nodeman_v3.reconciler import CollectorPolicyReconciler, PolicyReconcilerBase
from apps.log_databus.nodeman_v3.scopes import build_scopes
from apps.log_databus.nodeman_v3.status import PAGE_LIMIT, iter_paged
from apps.log_databus.nodeman_v3.targets import expand_target_hosts
from apps.utils.local import get_backend_username
from apps.utils.lock import RedisLock

V2_STOPPED = {"stopped", "unregister"}
TERMINAL_WORKFLOWS = {"success", "failed", "partial_failed"}
CONFIG_DRIFT = "v2_subscription_config_differs_from_current_bklog_config"
SUBSCRIPTION_STATE_DRIFT = "v2_subscription_enabled_state_differs"
POLL_INTERVAL = 2
WORKFLOW_TYPES = {
    "install_no_start": "install_plugin_no_start",
    "stop_v2": "stop_plugin_v2",
    "start_v3": "start_plugin",
}
# The host submission API client can wait up to 60 seconds for its response.
SUBMISSION_RECHECK_SECONDS = 120
SHA256_HEX = re.compile(r"[a-f0-9]{64}")


class MigrationPolicy(CollectorPolicyReconciler):
    """Persist preparation and workflow IDs without changing the collector's routing."""

    def _binding_lookup(self):
        return {**super()._binding_lookup(), "resource_type": MIGRATION_RESOURCE}

    def dispatch(self, payload):
        return self._apply_desired_state(payload, operation_type=NodeManV3OperationType.RECONCILE, force=True)


class PreparedPolicyCleanup(PolicyReconcilerBase):
    """Only clear the existing policy's scope, without reconciling the shared plugin."""

    def clear_targets(self, binding, payload=None):
        # Deleted collectors have no current spec. Only update their scope.
        fields = None
        if payload is None:
            payload = {"name": binding.policy_name, "description": "", "enabled": True, "specs": [], "scopes": []}
            fields = {"scopes": True, "specs": False}
        fingerprint = calculate_fingerprint(payload)
        operation = binding.operations.create(
            operation_type=NodeManV3OperationType.REMOVE,
            generation=binding.generation,
            status=NodeManV3OperationStatus.PENDING,
            request_summary={"phase": "cleanup_prepared_policy", "fingerprint": fingerprint},
        )
        self._dispatch(binding, operation, payload, fingerprint, update_fields=fields)
        return operation


def execute_business_migration(
    tenant,
    biz_id,
    *,
    prepare_only,
    timeout,
    batch_size,
    report,
    handoff=None,
    retry_unsubmitted=(),
):
    lock = RedisLock(f"bklog_nodeman_migration:{tenant}:{biz_id}", ttl=timeout + 120)
    if not lock.acquire():
        raise CommandError("A NodeMan migration is already running for this business")
    try:
        with migration_tenant(tenant):
            return BusinessMigration(
                tenant,
                biz_id,
                timeout,
                batch_size,
                report,
                handoff=handoff,
                retry_unsubmitted=retry_unsubmitted,
            ).run(prepare_only)
    finally:
        lock.release()


class BusinessMigration:
    def __init__(
        self,
        tenant,
        biz_id,
        timeout,
        batch_size,
        report,
        *,
        handoff=None,
        retry_unsubmitted=(),
    ):
        self.tenant = tenant
        self.biz_id = biz_id
        self.deadline = time.monotonic() + timeout
        self.batch_size = batch_size
        self.report = report
        self.handoff = handoff or {}
        self.retry_unsubmitted = set(retry_unsubmitted)
        self.resumed_hosts = set()
        self.client = get_client(biz_id, bk_tenant_id=tenant)

    def run(self, prepare_only):
        plan = build_business_migration_plan(self.tenant, self.biz_id)
        if lost_ids := plan.get("missing_cleanup_snapshot_ids"):
            raise CommandError(f"Cannot verify previous cleanup for collectors {lost_ids}: missing original hosts")
        pending = [item for item in plan["collectors"] if item["current_backend"] == "v2"]
        skipped = len(plan["collectors"]) - len(pending)
        for entry in plan["collectors"]:
            if entry["current_backend"] != "v3":
                continue
            # The plan withholds ambiguous or cross-tenant policy IDs.
            if not entry["existing_deploy_policy_id"] or (
                entry["subscription_id"] and entry["v2_subscription_enabled"] is not False
            ):
                raise CommandError(f"Cannot skip collector {entry['collector_config_id']}: {entry['issues']}")

        items = self._load_items(plan, pending) if pending else []
        for collector_id in plan.get("stale_prepared_collector_ids", []):
            self._cleanup_prepared_policy(collector_id)
        if not pending:
            return {
                "mode": "prepare" if prepare_only else "execute",
                "completed": 0,
                "skipped": skipped,
            }

        hosts = set().union(*(item["hosts"] for item in items))
        journal, _ = NodeManV3Binding.objects.get_or_create(
            bk_tenant_id=self.tenant,
            bk_biz_id=self.biz_id,
            resource_type=MIGRATION_RESOURCE,
            resource_key="business",
        )

        self._resume_workflows(journal)
        self._prepare_hosts(journal, hosts, plan.get("v3_default_plugin_version"))
        for item in items:
            self._prepare_policy(item)
        self._verify_configs(items)
        if prepare_only:
            return {
                "mode": "prepare",
                "prepared": len(items),
                "skipped": skipped,
                "hosts": len(hosts),
            }

        self._verify_inventory(items)
        for item in items:
            self._disable_subscription(item)

        windows_event_hosts = set().union(
            *(item["hosts"] for item in items if item["collector"].collector_scenario_id == "wineventlog")
        )
        for batch in self._batches(hosts):
            self._switch_hosts(journal, set(batch), windows_event_hosts)
        self._verify_configs(items)
        self._verify_inventory(items)
        for item in items:
            self._publish(item)
        return {
            "mode": "execute",
            "completed": len(items),
            "skipped": skipped,
            "hosts": len(hosts),
        }

    def _switch_hosts(self, journal, hosts, windows_event_hosts):
        v2 = self._processes(self.client.list_v2_processes)
        verified_stops = self._stop_workflow_ids(journal)
        stopped = {host for host in verified_stops if v2.get(host) in V2_STOPPED}
        self._host_batches(journal, "stop_v2", self._client_method("stop_plugin_v2"), hosts - stopped)
        self._require_process_state(self.client.list_v2_processes, hosts, V2_STOPPED, "V2 stop")

        v3 = self._processes(self.client.list_processes)
        running = self._verified_running_hosts(journal, hosts, v3)
        to_start = hosts - running
        self._verify_registry_handoff(journal, hosts, windows_event_hosts)
        self._host_batches(journal, "start_v3", self._client_method("start_plugin"), to_start)
        self._require_process_state(self.client.list_processes, hosts, {"running"}, "V3 start")
        self._require_process_state(self.client.list_v2_processes, hosts, V2_STOPPED, "V2 final verification")

    def _verify_registry_handoff(self, journal, hosts, windows_event_hosts):
        """Accept per-host source/destination checksums collected by the operator after the V2 stop."""
        if not hosts:
            return
        stop_ids = self._stop_workflow_ids(journal)
        recorded = self._registered_handoffs(journal)
        pending, validated = {}, {}
        for host in sorted(hosts):
            stop_id = stop_ids.get(host)
            if stop_id and recorded.get(str(host)) == stop_id:
                continue
            proof = self.handoff.get(str(host)) or {}
            artifacts = ["registry", "windows_event_registry"] if host in windows_event_hosts else ["registry"]
            if (
                not stop_id
                or proof.get("stop_workflow_id") != stop_id
                or not all(self._valid_checksum_pair((proof.get("artifacts") or {}).get(name)) for name in artifacts)
            ):
                pending[host] = stop_id or "unverified"
            else:
                validated[str(host)] = stop_id
        if validated:
            journal.operations.create(
                operation_type=NodeManV3OperationType.RECONCILE,
                status=NodeManV3OperationStatus.SUCCESS,
                request_summary={
                    "phase": "registry_handoff",
                    "stop_workflows": validated,
                },
            )
        if pending:
            raise CommandError(
                f"V2 is stopped. Verify the source and destination registry for hosts and stop workflows {pending}, "
                "then rerun with --state_handoff_file to start V3"
            )

    @staticmethod
    def _valid_checksum_pair(pair):
        if not isinstance(pair, dict):
            return False
        source, target = pair.get("source_sha256"), pair.get("target_sha256")
        return isinstance(source, str) and source == target and SHA256_HEX.fullmatch(source) is not None

    @staticmethod
    def _registered_handoffs(journal):
        return {
            host: workflow_id
            for summary in journal.operations.filter(request_summary__phase="registry_handoff")
            .order_by("created_at")
            .values_list("request_summary", flat=True)
            for host, workflow_id in summary["stop_workflows"].items()
        }

    def _batches(self, hosts):
        ordered = sorted(hosts)
        for offset in range(0, len(ordered), self.batch_size):
            yield ordered[offset : offset + self.batch_size]

    def _load_items(self, plan, pending):
        issues = set(plan["issues"]) - {"orphan_v3_bindings"}
        if issues:
            raise CommandError(f"Unable to build a complete business plan: {sorted(issues)}")
        collectors = CollectorConfig.objects.filter(bk_biz_id=self.biz_id).in_bulk(
            [item["collector_config_id"] for item in pending]
        )
        v2 = {record["bk_host_id"]: record["status"] for record in plan["v2_process_records"]}
        v3 = {record["bk_host_id"]: record["status"] for record in plan["v3_process_records"]}
        items = []
        for entry in pending:
            collector = collectors.get(entry["collector_config_id"])
            if collector is None or collector.subscription_id != entry["subscription_id"]:
                raise CommandError("Collector inventory changed; rerun the migration")
            hosts = set(entry.get("expected_host_ids", [])) if collector.is_active else set()
            policy = MigrationPolicy(collector)
            binding = NodeManV3Binding.objects.filter(
                resource_type=MIGRATION_RESOURCE,
                bk_biz_id=self.biz_id,
                bk_tenant_id=self.tenant,
                collector_config_id=collector.pk,
            ).first()
            issues = set(entry["issues"]) - {CONFIG_DRIFT}
            if (
                binding
                and entry["v2_subscription_enabled"] is False
                and self._disable_recorded(binding, collector.subscription_id)
            ):
                issues.discard(SUBSCRIPTION_STATE_DRIFT)
            if issues:
                raise CommandError(f"Collector {collector.pk} cannot be migrated: {sorted(issues)}")
            if collector.is_active and not hosts:
                raise CommandError(f"Collector {collector.pk} has no resolved hosts")
            uncertain = {host for host in hosts if v2.get(host) not in V2_STOPPED | {"running"}}
            overlap = {host for host in hosts if v2.get(host) == v3.get(host) == "running"}
            if uncertain or overlap:
                raise CommandError(
                    f"Collector {collector.pk}: unverified V2 hosts {sorted(uncertain)}, "
                    f"concurrent V2 and V3 processes on {sorted(overlap)}"
                )

            params = deepcopy(collector.params or {})
            params.setdefault("encoding", collector.data_encoding)
            steps = NodeManV3CollectorInstaller(collector).build_steps(params)
            desired = policy.build_desired_payload(steps, collector.target_nodes if collector.is_active else [])
            staged = {
                **desired,
                "scopes": build_scopes(
                    self.biz_id,
                    "INSTANCE",
                    [{"bk_host_id": host} for host in sorted(hosts)],
                ),
            }
            items.append(
                {
                    "collector": collector,
                    "hosts": hosts,
                    "policy": policy,
                    "desired": desired,
                    "staged": staged,
                    "entry": entry,
                }
            )
        return items

    @staticmethod
    def _verified_running_hosts(journal, hosts, states):
        running = {host for host in hosts if states.get(host) == "running"}
        if not running:
            return set()
        # A successful host in a partially failed batch can resume. A new stop invalidates
        # both the prior handoff and the start, even if the host ID has not changed.
        stopped, handed_off, started = {}, set(), set()
        for summary in journal.operations.order_by("created_at").values_list("request_summary", flat=True):
            phase = summary.get("phase")
            succeeded = set(summary.get("succeeded_hosts") or []) & running
            if phase == "stop_v2" and summary.get("workflow_id"):
                stopped.update(dict.fromkeys(succeeded, summary["workflow_id"]))
                handed_off -= succeeded
                started -= succeeded
            elif phase == "registry_handoff":
                receipts = summary["stop_workflows"]
                handed_off.update(host for host, stop in stopped.items() if receipts.get(str(host)) == stop)
            elif phase == "start_v3" and summary.get("workflow_id"):
                started.update(succeeded & handed_off)
        if running - started:
            raise CommandError(f"Unverified running V3 processes on hosts {sorted(running - started)}")
        return running

    def _prepare_hosts(self, journal, hosts, version):
        if not hosts:
            return
        if not version:
            raise CommandError("No verified default V3 collector version")
        v3 = self._processes(self.client.list_processes)
        self._verified_running_hosts(journal, hosts, v3)
        failed = self._failed_install_hosts(journal)
        retryable = {host for host in hosts & failed if v3.get(host) == "init"}
        unknown = {host for host in hosts & v3.keys() if v3[host] not in {"running", "stopped"}} - retryable
        if unknown:
            raise CommandError(f"Cannot determine V3 state on hosts {sorted(unknown)}")
        self._host_batches(
            journal,
            "install_no_start",
            self._client_method("install_plugin_no_start"),
            (hosts - v3.keys()) | retryable,
            version,
        )
        current = self._require_process_state(
            self.client.list_processes, hosts, {"running", "stopped"}, "V3 preparation"
        )
        self.resumed_hosts = self._verified_running_hosts(journal, hosts, current)

    @staticmethod
    def _failed_install_hosts(journal):
        failed = set()
        operations = journal.operations.filter(
            request_summary__phase="install_no_start",
            workflows__isnull=False,
            status__in=[
                NodeManV3OperationStatus.SUCCESS,
                NodeManV3OperationStatus.FAILED,
            ],
        ).order_by("created_at")
        for operation in operations.distinct():
            summary = operation.request_summary
            succeeded = set(summary.get("succeeded_hosts") or [])
            failed.difference_update(succeeded)
            if operation.status == NodeManV3OperationStatus.FAILED:
                failed.update(set(summary["hosts"]) - succeeded)
        return failed

    def _cleanup_prepared_policy(self, collector_id):
        """Reconcile only the temporary policy; retain its hosts until removal is verified."""
        self._check_deadline("clean up staged policy")
        binding = NodeManV3Binding.objects.get(
            bk_tenant_id=self.tenant,
            bk_biz_id=self.biz_id,
            resource_type=MIGRATION_RESOURCE,
            collector_config_id=collector_id,
            is_enabled=True,
        )
        if CollectorConfig.objects.filter(pk=collector_id, bk_biz_id=self.biz_id, subscription_id__gt=0).exists():
            raise CommandError(f"Collector {collector_id} is no longer stale; rerun the migration")
        self._clear_prepared_targets(binding)

    def _clear_prepared_targets(self, binding, payload=None):
        collector_id = binding.collector_config_id
        previous = binding.operations.order_by("-created_at").first()
        removal = None
        if previous and previous.status == NodeManV3OperationStatus.RUNNING:
            self._wait_policy(previous)
            if previous.operation_type == NodeManV3OperationType.REMOVE:
                removal = previous

        reconciler = PreparedPolicyCleanup(self.biz_id)
        if not binding.deploy_policy_id and (binding.generation or binding.desired_scopes):
            binding.deploy_policy_id = reconciler.recover_deploy_policy_id(binding)
            if not binding.deploy_policy_id:
                raise CommandError(f"Cannot identify staged policy for collector {collector_id}")
        if binding.deploy_policy_id:
            if NodeManV3Binding.objects.filter(
                Q(collector_config_id=collector_id) | Q(deploy_policy_id=binding.deploy_policy_id),
                resource_type=RESOURCE_TYPE_COLLECTOR_CONFIG,
                bk_biz_id=self.biz_id,
            ).exists():
                raise CommandError(f"Staged policy for collector {collector_id} conflicts with a V3 binding")
            hosts = set()
            for scope in binding.desired_scopes or []:
                target = scope["scope"]
                if scope["type"] != SCOPE_TYPE_INSTANCE or target["bk_biz_id"] != self.biz_id:
                    raise CommandError(f"Unexpected staged scope for collector {collector_id}")
                hosts.update(target["instance_ids"])
            if not hosts:
                raise CommandError(f"No staged hosts to verify for collector {collector_id}")
            if removal is None:
                self._check_deadline("clear prepared targets")
                removal = reconciler.clear_targets(binding, payload)
                self._wait_policy(removal)
            self._verify_removal(binding, hosts)
        binding.desired_scopes = []
        binding.is_enabled = False
        binding.save(update_fields=["desired_scopes", "is_enabled", "updated_at"])
        self.report(f"cleared staged targets for collector {collector_id}")
        return removal

    def _verify_removal(self, binding, hosts):
        policy_id = binding.deploy_policy_id
        # Deleted collectors no longer have a template. Match both NodeMan filename variants.
        suffix = re.compile(rf"{SUB_CONFIG_NAME_DEPLOY_INFIX}{policy_id}(?:_host_[0-9]+)?(?:[.][^.]*)?$")
        for host in sorted(hosts):
            self._check_deadline("verify staged policy cleanup")
            files = self.client.list_config_files(host, LogPluginInfo.NAME).get("items")
            if not isinstance(files, list) or any(
                row.get("bk_host_id", host) != host
                or row.get("set") == f"deploy_policy_{policy_id}"
                or suffix.search(row.get("name") or "")
                for row in files
            ):
                raise CommandError(
                    f"Cannot verify removal of staged collector {binding.collector_config_id} on host {host}"
                )

    def _prepare_policy(self, item):
        policy = item["policy"]
        binding = policy.get_or_create_binding()
        item["binding"] = binding
        resumed = item["hosts"] & self.resumed_hosts
        if resumed and (
            item["entry"]["v2_subscription_enabled"] is not False
            or not self._disable_recorded(binding, item["collector"].subscription_id)
        ):
            raise CommandError(f"Cannot stage a new subscription on running V3 hosts {sorted(resumed)}")
        payload = item["staged"]
        # Normal reconciliation persists the new scope before dispatch. For a deactivation
        # we still need the old hosts to verify removal, even if the collector is deleted next.
        if not payload["scopes"] and binding.desired_scopes:
            removal = self._clear_prepared_targets(binding, payload)
            item["workflow_id"] = removal.workflows.get().parent_workflow_id
            return
        fingerprint = calculate_fingerprint(payload)
        operation = (
            binding.operations.filter(generation=binding.generation, request_summary__has_key="fingerprint")
            .order_by("-created_at")
            .first()
        )
        if operation and operation.status == NodeManV3OperationStatus.RUNNING:
            self._wait_policy(operation)
        if not (
            binding.deploy_policy_id
            and binding.policy_fingerprint == fingerprint
            and operation
            and operation.status == NodeManV3OperationStatus.SUCCESS
            and self._config_matches(item, strict=False)
        ):
            if resumed:
                raise CommandError(f"Cannot restage changed configuration on running V3 hosts {sorted(resumed)}")
            self._check_deadline("stage collector")
            operation = policy.dispatch(payload)
            binding.refresh_from_db()
            self._wait_policy(operation)
        workflow = operation.workflows.first() if operation else None
        item["workflow_id"] = workflow.parent_workflow_id if workflow else ""

    def _wait_policy(self, operation):
        workflow = operation.workflows.first()
        if not workflow or not workflow.parent_workflow_id:
            raise CommandError(f"Missing deployment workflow for operation {operation.pk}")
        phase = "clear" if operation.operation_type == NodeManV3OperationType.REMOVE else "prepare"
        self.report(
            f"{phase} V3 config workflow {workflow.parent_workflow_id}, collector {operation.binding.collector_config_id}"
        )
        parent = self._wait_workflow(self.client.list_deploy_policy_workflows, workflow.parent_workflow_id)
        children = [child["workflow_id"] for child in parent.get("children") or [] if child.get("type") == "plugin"]
        workflow.plugin_workflow_ids = children
        workflow.save(update_fields=["plugin_workflow_ids"])
        states = [self._wait_workflow(self.client.list_workflows, child)["status"] for child in children]
        success = parent["status"] == "success" and all(state == "success" for state in states)
        workflow.normalized_status = NodeManV3OperationStatus.SUCCESS if success else NodeManV3OperationStatus.FAILED
        workflow.save(update_fields=["normalized_status"])
        self._finish(
            operation,
            success,
            [workflow.parent_workflow_id, *children],
        )

    def _config_matches(self, item, *, strict=True):
        binding = item["binding"]
        expected = {
            build_sub_config_name(detail["template_name"], binding.deploy_policy_id): (
                detail["template_name"],
                spec["param"]["custom_config_context"],
            )
            for spec in item["staged"]["specs"]
            for detail in spec["param"]["config_files_detail"]
        }
        verified = []
        mismatched = []
        for host in sorted(item["hosts"]):
            self._check_deadline("verify configuration")
            files = self.client.list_config_files(host, LogPluginInfo.NAME).get("items") or []
            for name, (template, context) in expected.items():
                names = sub_config_names_for_host(name, host)
                matches = [row for row in files if row.get("name") in names]
                if len(matches) > 1:
                    raise CommandError(
                        f"Ambiguous V3 configuration for collector {binding.collector_config_id}, host {host}"
                    )
                row = matches[0] if matches else {}
                if (
                    row.get("md5")
                    and row.get("bk_host_id", host) == host
                    and not row.get("is_main_config")
                    and row.get("template_name") == template
                    and row.get("custom_config_context") == context
                ):
                    verified.append((host, name, row["md5"]))
                else:
                    mismatched.append(host)
        if strict and mismatched:
            raise CommandError(
                f"V3 configuration not verified for collector {binding.collector_config_id}, "
                f"hosts {sorted(set(mismatched))}, workflow {item.get('workflow_id', '')}"
            )
        item["verified"] = verified
        return not mismatched

    def _verify_configs(self, items):
        for item in items:
            self._config_matches(item)

    def _verify_inventory(self, items):
        pending_ids = set(
            CollectorConfig.objects.filter(bk_biz_id=self.biz_id, subscription_id__gt=0)
            .exclude(
                pk__in=NodeManV3Binding.objects.filter(
                    bk_biz_id=self.biz_id, resource_type=RESOURCE_TYPE_COLLECTOR_CONFIG
                ).values("collector_config_id")
            )
            .values_list("pk", flat=True)
        )
        if pending_ids != {item["collector"].pk for item in items}:
            raise CommandError("Business collector inventory changed; rerun the migration")
        for item in items:
            old = item["collector"]
            current = CollectorConfig.objects.filter(pk=old.pk, bk_biz_id=self.biz_id).first()
            if not current or current.updated_at != old.updated_at:
                raise CommandError(f"Collector {old.pk} changed; rerun the migration")
            if (
                old.is_active
                and expand_target_hosts(self.biz_id, old.target_node_type, old.target_nodes) != item["hosts"]
            ):
                raise CommandError(f"Collector {old.pk} target hosts changed; rerun the migration")

    @staticmethod
    def _disable_recorded(binding, subscription_id):
        return binding.operations.filter(
            request_summary__phase="disable_v2",
            request_summary__subscription_id=subscription_id,
        ).exists()

    def _disable_subscription(self, item):
        collector = item["collector"]
        subscription_id = collector.subscription_id
        operation = (
            item["binding"]
            .operations.filter(
                request_summary__phase="disable_v2",
                request_summary__subscription_id=subscription_id,
            )
            .order_by("-created_at")
            .first()
        )
        if item["entry"]["v2_subscription_enabled"] is not False:
            self._check_deadline("disable V2 subscription")
            operation = operation or NodeManV3Operation.objects.create(
                binding=item["binding"],
                operation_type=NodeManV3OperationType.RECONCILE,
                status=NodeManV3OperationStatus.PENDING,
                request_summary={
                    "phase": "disable_v2",
                    "subscription_id": subscription_id,
                },
            )
            NodeApi.switch_subscription(
                {
                    "subscription_id": subscription_id,
                    "action": "disable",
                    "no_request": True,
                    "bk_biz_id": self.biz_id,
                },
                bk_tenant_id=self.tenant,
                request_cookies=False,
            )
        sources, _ = _read_v2_subscriptions(self.tenant, self.biz_id, [subscription_id])
        if sources.get(subscription_id, {}).get("enable") is not False:
            raise CommandError(f"Cannot verify that V2 subscription {subscription_id} is disabled")
        if operation and operation.status != NodeManV3OperationStatus.SUCCESS:
            operation.status = NodeManV3OperationStatus.SUCCESS
            operation.save(update_fields=["status", "updated_at"])

    def _publish(self, item):
        collector = item["collector"]
        binding = item["binding"]
        desired = item["desired"]
        if desired["scopes"] != item["staged"]["scopes"]:
            self._check_deadline("restore policy scope")
            get_client(self.biz_id, str(binding.pk), self.tenant).update_deploy_policy(
                {
                    "deploy_policies": [
                        {
                            "deploy_policy_id": binding.deploy_policy_id,
                            "scopes": desired["scopes"],
                        }
                    ],
                    "fields": {"scopes": True},
                }
            )
        with transaction.atomic():
            current = CollectorConfig.objects.select_for_update().get(pk=collector.pk, bk_biz_id=self.biz_id)
            if current.updated_at != collector.updated_at:
                raise CommandError(f"Collector {collector.pk} changed before V3 handoff")
            binding.resource_type = RESOURCE_TYPE_COLLECTOR_CONFIG
            binding.desired_scopes = desired["scopes"]
            binding.policy_fingerprint = calculate_fingerprint(desired)
            binding.sub_config_template_names = [
                detail["template_name"] for spec in desired["specs"] for detail in spec["param"]["config_files_detail"]
            ]
            binding.target_snapshot_at = timezone.now()
            binding.save(
                update_fields=[
                    "resource_type",
                    "desired_scopes",
                    "policy_fingerprint",
                    "sub_config_template_names",
                    "target_snapshot_at",
                    "updated_at",
                ]
            )
            NodeManV3SubConfigTarget.objects.bulk_create(
                [
                    NodeManV3SubConfigTarget(
                        binding=binding,
                        bk_host_id=host,
                        config_file_name=name,
                        applied_md5=md5,
                        generation=binding.generation,
                        applied_at=binding.target_snapshot_at,
                    )
                    for host, name, md5 in item["verified"]
                ]
            )
            current.subscription_id = None
            current.task_id_list = [item["workflow_id"]] if item["workflow_id"] else []
            current.save(update_fields=["subscription_id", "task_id_list", "updated_at"])
        self.report(f"collector {collector.pk} migrated to V3 policy {binding.deploy_policy_id}")

    def _check_deadline(self, phase):
        if time.monotonic() >= self.deadline:
            raise CommandError(f"Migration timed out at {phase}; rerun to resume")

    def _client_method(self, name):
        def submit(operation_id, plugins):
            client = get_client(self.biz_id, str(operation_id), self.tenant)
            return getattr(client, name)(plugins)

        return submit

    def _host_batches(self, journal, phase, submit, hosts, version=None):
        for chunk in self._batches(hosts):
            self._check_deadline(phase)
            # Replacements are safe only after the original workflow is known to be terminal.
            operation = journal.operations.create(
                operation_type=NodeManV3OperationType.RECONCILE,
                status=NodeManV3OperationStatus.PENDING,
                request_summary={"phase": phase, "hosts": chunk},
            )
            plugins = [{"bk_host_id": host, "plugin_name": LogPluginInfo.NAME} for host in chunk]
            if version:
                operation.request_summary["version"] = version
                for plugin in plugins:
                    plugin["version"] = version
            operation.request_summary["submitted_at"] = int(timezone.now().timestamp())
            operation.status = NodeManV3OperationStatus.DISPATCHING
            operation.save(update_fields=["status", "request_summary", "updated_at"])
            try:
                workflow_id = submit(operation.pk, plugins).get("workflow_id")
            except Exception as error:
                # A gateway rejection is definitive. A transport error may have submitted a workflow.
                cause = error.__cause__ or error.__context__ or error
                status = getattr(cause, "http_status", None)
                operation.status = (
                    NodeManV3OperationStatus.FAILED
                    if status in {400, 401, 403, 404}
                    else NodeManV3OperationStatus.UNKNOWN
                )
                operation.save(update_fields=["status", "updated_at"])
                raise CommandError(f"{phase} submission failed for hosts {chunk}, operation {operation.pk}") from error
            if not workflow_id:
                raise CommandError(f"{phase} did not return a workflow ID, operation {operation.pk}")
            self._record_workflow(operation, workflow_id)
            self.report(f"{phase} workflow {workflow_id}, hosts {chunk}")
            self._wait_host_workflow(operation, workflow_id)

    @staticmethod
    def _record_workflow(operation, workflow_id):
        with transaction.atomic():
            operation.workflows.create(
                workflow_id=workflow_id,
                dispatch_status=NodeManV3DispatchStatus.SUBMITTED,
            )
            operation.status = NodeManV3OperationStatus.RUNNING
            operation.save(update_fields=["status", "updated_at"])

    def _resume_workflows(self, journal):
        for operation in journal.operations.filter(
            status__in=[
                NodeManV3OperationStatus.PENDING,
                NodeManV3OperationStatus.DISPATCHING,
                NodeManV3OperationStatus.RUNNING,
                NodeManV3OperationStatus.UNKNOWN,
            ]
        ).order_by("created_at"):
            if operation.status == NodeManV3OperationStatus.PENDING:
                # PENDING is committed before the dispatch marker and no request can have been sent.
                self._mark_unsubmitted(operation)
                continue
            workflow = operation.workflows.first()
            workflow_id = workflow.workflow_id if workflow else self._find_unrecorded_workflow(operation)
            if not workflow_id:
                if str(operation.pk) in self.retry_unsubmitted:
                    self._mark_unsubmitted(operation)
                    continue
                raise CommandError(
                    f"{operation.request_summary['phase']} has no identifiable workflow for operation {operation.pk}. "
                    "After checking NodeMan has no submission, rerun with --retry_unsubmitted OPERATION_ID"
                )
            if not workflow:
                self._record_workflow(operation, workflow_id)
            self.report(f"resume {operation.request_summary['phase']} workflow {workflow_id}")
            self._wait_host_workflow(operation, workflow_id)

    @staticmethod
    def _mark_unsubmitted(operation):
        operation.status = NodeManV3OperationStatus.FAILED
        operation.save(update_fields=["status", "updated_at"])

    def _find_unrecorded_workflow(self, operation):
        summary = operation.request_summary
        stamp = summary.get("submitted_at") or int(operation.updated_at.timestamp())
        now = int(timezone.now().timestamp())
        if now - stamp < SUBMISSION_RECHECK_SECONDS:
            raise CommandError(f"Wait for NodeMan submission visibility before resuming operation {operation.pk}")
        workflow_type = WORKFLOW_TYPES[summary["phase"]]
        operator = get_backend_username(bk_tenant_id=self.tenant)
        if not operator:
            raise CommandError(f"Cannot resolve operator for NodeMan operation {operation.pk}")
        hosts = set(summary["hosts"])
        matches = []
        for items in iter_paged(
            lambda offset: self.client.list_workflows(
                {
                    "page": {"offset": offset, "limit": PAGE_LIMIT},
                    "exact_include_conditions": {
                        "type": [workflow_type],
                        "operator": [operator],
                        "bk_biz_id": [self.biz_id],
                        "bk_host_id": sorted(hosts),
                    },
                    "operate_time_range": {
                        "start_timestamp_sec": stamp - 1,
                        "end_timestamp_sec": stamp + SUBMISSION_RECHECK_SECONDS,
                    },
                }
            ),
            "items",
        ):
            for item in items:
                if set(item.get("bk_host_id") or []) != hosts:
                    continue
                workflow_id = item["workflow_id"]
                deployments = [row["plugin_deployment_info"] for row in self._host_operations(workflow_id, hosts)]
                plugins = {row.get("plugin_name") for row in deployments}
                if plugins and LogPluginInfo.NAME not in plugins:
                    continue
                version = summary.get("version")
                versions = {row.get("plugin_version") for row in deployments}
                if version and versions and None not in versions and version not in versions:
                    continue
                if (
                    plugins != {LogPluginInfo.NAME}
                    or (version and versions != {version})
                    or {row["bk_host_id"] for row in deployments} != hosts
                    or {row.get("bk_biz_id") for row in deployments} != {self.biz_id}
                ):
                    raise CommandError(f"Cannot identify operations in NodeMan workflow {workflow_id}")
                matches.append(workflow_id)
        if len(matches) > 1:
            raise CommandError(f"Multiple matching NodeMan workflows for operation {operation.pk}: {matches}")
        return matches[0] if matches else ""

    @staticmethod
    def _stop_workflow_ids(journal):
        return {
            host: summary["workflow_id"]
            for summary in journal.operations.filter(request_summary__phase="stop_v2")
            .order_by("created_at")
            .values_list("request_summary", flat=True)
            if summary.get("workflow_id")
            for host in summary.get("succeeded_hosts", [])
        }

    def _wait_host_workflow(self, operation, workflow_id):
        workflow = self._wait_workflow(self.client.list_workflows, workflow_id)
        hosts = set(operation.request_summary["hosts"])
        operations = defaultdict(list)
        for row in self._host_operations(workflow_id, hosts):
            host = row["plugin_deployment_info"]["bk_host_id"]
            state = (row.get("latest_oper_inst_brief_data") or {}).get("life_cycle") or {}
            operations[host].append(state.get("state"))
        succeeded = {host for host in hosts if operations[host] and set(operations[host]) == {"success"}}
        self._finish(
            operation,
            workflow["status"] == "success" and succeeded == hosts,
            [workflow_id],
            succeeded,
        )

    def _host_operations(self, workflow_id, hosts):
        for page in iter_paged(
            lambda offset: self.client.list_workflow_operations(
                {
                    "workflow_id": workflow_id,
                    "exact_include_conditions": {"bk_host_id": sorted(hosts)},
                    "page": {"offset": offset, "limit": PAGE_LIMIT},
                }
            ),
            "operations",
        ):
            yield from page

    def _wait_workflow(self, fetch, workflow_id):
        while True:
            self._check_deadline(f"workflow {workflow_id}")
            result = fetch(
                {
                    "page": {"offset": 0, "limit": 1},
                    "exact_include_conditions": {"workflow_id": [workflow_id]},
                }
            )
            for workflow in result.get("items") or []:
                if workflow.get("workflow_id") == workflow_id and workflow.get("status") in TERMINAL_WORKFLOWS:
                    return workflow
            time.sleep(POLL_INTERVAL)

    @staticmethod
    def _finish(operation, success, workflow_ids, succeeded_hosts=None):
        summary = operation.request_summary or {}
        if succeeded_hosts is not None:
            summary["succeeded_hosts"] = sorted(succeeded_hosts)
            summary["workflow_id"] = workflow_ids[0]
        operation.request_summary = summary
        operation.status = NodeManV3OperationStatus.SUCCESS if success else NodeManV3OperationStatus.FAILED
        operation.save(update_fields=["status", "request_summary", "updated_at"])
        if not success:
            hosts = sorted(set(summary.get("hosts", [])) - set(succeeded_hosts or []))
            raise CommandError(
                f"{summary.get('phase', 'prepare V3 config')} failed, operation {operation.pk}, "
                f"workflows {workflow_ids}, unfinished hosts {hosts}"
            )

    def _processes(self, fetch):
        processes = {}
        for record in _read_processes(fetch, self.biz_id):
            host = record["bk_host_id"]
            if host in processes and processes[host] != record["status"]:
                raise CommandError(f"Conflicting plugin process states for host {host}")
            processes[host] = record["status"]
        return processes

    def _require_process_state(self, fetch, hosts, states, phase):
        if not hosts:
            return
        while True:
            current = self._processes(fetch)
            unexpected = {host: current.get(host) for host in sorted(hosts) if current.get(host) not in states}
            if not unexpected:
                return current
            self._check_deadline(f"{phase} process readback on {unexpected}")
            time.sleep(POLL_INTERVAL)
