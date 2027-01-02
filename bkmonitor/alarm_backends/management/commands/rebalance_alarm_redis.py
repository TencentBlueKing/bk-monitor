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
from contextlib import contextmanager

from django.core.management.base import BaseCommand, CommandError
from django.db import router, transaction
from redis import Redis
from redis.exceptions import RedisError

from alarm_backends.core.cluster import get_cluster
from alarm_backends.core.storage import rebalance_gate
from alarm_backends.core.storage.rebalance import Transfer, key_patterns
from alarm_backends.core.storage.rebalance_gate import gate, load_node, require
from alarm_backends.core.storage.redis_cluster import RedisNode
from bkmonitor.models import CacheRouter
from kernel_api.rpc.functions.bkm_cli.cache_routing import (
    _build_plan,
    _load_cluster_strategy_rows,
    list_cache_routing,
    manage_cache_routing,
)
from kernel_api.rpc.functions.bkm_cli.management import validate_management_request


def preview(sid, target):
    snapshot = list_cache_routing({"operation": "snapshot"})
    require(snapshot["topology_validation"]["valid"], "invalid routing topology")
    routes = {r["strategy_score"]: r["node_id"] for r in snapshot["raw_routes"] if r["strategy_score"] > 0}
    require(0 < sid <= snapshot["max_strategy_id"], "invalid strategy")
    source = routes[min(score for score in routes if score > sid)]
    eligible = {n["id"] for n in snapshot["nodes"] if n["is_enable"] and not n["is_default"]}
    require(source != target and {source, target} <= eligible, "expected distinct enabled shards")
    # Router scores are exclusive upper bounds. Preserve an existing left boundary.
    routes.setdefault(sid, source)
    routes[sid + 1] = target
    params = {
        "operation": "preview",
        "expected_snapshot_id": snapshot["snapshot_id"],
        "desired_routes": [{"strategy_score": s, "node_id": n} for s, n in sorted(routes.items())],
    }
    if source not in routes.values():
        params.update(operation="drain_preview", drain_node_id=source)
    plan = list_cache_routing(params)
    impact = plan["impact_summary"]
    require(
        impact["apply_allowed"]
        and impact["affected_strategy_count"] == 1
        and impact["affected_enabled_strategy_count"] == 1,
        "blocked or inactive strategy",
    )
    # Reject a forward move if its reverse would violate a routing guard
    # (e.g. collapsing the cluster back onto a single shard).
    reverse = [dict(r) for r in params["desired_routes"]]
    for route in reverse:
        if route["strategy_score"] == sid + 1:
            route["node_id"] = source
    reverse_plan = _build_plan(
        plan["after"],
        reverse,
        plan["expected_after_snapshot_id"],
        check_current_snapshot=True,
        strategy_rows=_load_cluster_strategy_rows(
            using=router.db_for_read(CacheRouter) or "default", max_strategy_id=snapshot["max_strategy_id"]
        ),
        drain_node_id=target if not any(r["node_id"] == target for r in reverse) else None,
    )
    require(reverse_plan["impact_summary"]["apply_allowed"], "reverse route blocked by routing safety limits")
    params.update(
        operation="drain_apply" if "drain_node_id" in params else "apply",
        plan_id=plan["plan_id"],
        expected_after_snapshot_id=plan["expected_after_snapshot_id"],
    )
    return snapshot["cluster_name"], source, params


def binary_client(node, backend):
    require(node.cache_type == RedisNode.redis_type, "only standalone Redis nodes are supported")
    conf = RedisNode(node.host, node.port, node.password).gen_connection_conf(backend)
    conf.update(decode_responses=False, socket_timeout=2, socket_connect_timeout=2)
    return Redis(**conf)


class Command(BaseCommand):
    help = "Preview a single strategy move. Prepare its owner before enrolling all writers. Never remove enrollment while moving."

    def add_arguments(self, parser):
        parser.add_argument("operation", choices=["preview", "prepare", "move", "rollback", "recover"])
        parser.add_argument("--strategy", type=int, required=True)
        parser.add_argument("--target", type=int, required=True)
        parser.add_argument(
            "--controller-stopped", action="store_true", help="Previous controller has terminated and cannot resume"
        )
        parser.add_argument("--operator")
        parser.add_argument("--plan-id")
        parser.add_argument("--confirmed", action="store_true")
        parser.add_argument("--exclusive-change-window", action="store_true")
        parser.add_argument(
            "--workers-enrolled",
            action="store_true",
            help="All readers and writers use the gate and direct writers are stopped",
        )

    def handle(self, *args, **options):
        try:
            self.run_transfer(**options)
        except RedisError as exc:
            raise CommandError(str(exc)) from exc

    def run_transfer(self, operation, strategy, target, **options):
        using = router.db_for_write(CacheRouter) or "default"
        cluster = get_cluster().name

        def read_owner():
            # Wait behind an uncertain transaction instead of reading a stale
            # consistent snapshot after a lost COMMIT reply.
            with transaction.atomic(using=using):
                return (
                    CacheRouter.objects.using(using)
                    .select_for_update()
                    .filter(cluster_name=cluster, strategy_score__gt=strategy)
                    .order_by("strategy_score")
                    .values_list("node_id", flat=True)
                    .first()
                )

        authorization = {k: options[k] for k in ("operator", "confirmed")}
        if operation != "preview":
            validate_management_request(authorization, allowed_fields=set(authorization), max_operator_length=128)
            require(options["exclusive_change_window"], "exclusive window required")
        if operation == "recover":
            require(
                strategy > 0 and options["controller_stopped"] and strategy in rebalance_gate.ENROLLED,
                "confirm previous controller termination",
            )
            control = gate(strategy)
            old, phase, _, pending, token = control.state()
            require(phase in ("copy", "frozen") and int(pending) == target, "no matching transfer")
            actual = read_owner()
            require(actual in (int(old), target), "unexpected route")
            control.transition(token, phase, "idle", actual)
            self.stdout.write("Admission restored to verified primary owner")
            return
        cluster, source, params = preview(strategy, target)
        summary = {
            "cluster": cluster,
            "strategy": strategy,
            "source": source,
            "target": target,
            "plan_id": params["plan_id"],
        }
        self.stdout.write(json.dumps(summary))
        if operation == "preview":
            return
        require(options["plan_id"] == params["plan_id"], "fresh preview and exclusive window required")
        require(read_owner() == source, "primary route drift")
        control = gate(strategy)
        if operation == "prepare":
            control.initialize(source)
            self.stdout.write("Owner prepared. Enroll all readers and writers before moving.")
            return
        require(strategy in rebalance_gate.ENROLLED and options["workers_enrolled"], "worker enrollment required")
        patterns = key_patterns(strategy)
        require({"service", "queue"} <= patterns.keys(), "missing alarm backends")
        pairs = {b: (binary_client(load_node(source), b), binary_client(load_node(target), b)) for b in patterns}
        transfer = Transfer(control, patterns, pairs, source, target)

        @contextmanager
        def prepare_routes():
            with transaction.atomic(using=using, durable=True):
                manage_cache_routing({**params, **authorization, "exclusive_change_window": True})
                require(read_owner() == target, "unexpected route")
                yield

        transfer.run(lambda: transfer.check(True), read_owner, rollback=operation == "rollback", prepare=prepare_routes)
        self.stdout.write("Committed and owner verified. Previous shard retained for reverse sync.")
