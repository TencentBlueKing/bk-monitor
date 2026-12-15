"""Dispatch queued Monitor XiaoJing MCP runs and reconcile expired leases."""

from __future__ import annotations

import json
import signal
import time

from django.core.management.base import BaseCommand

from ai_whale.mcp.dispatch import dispatch_pending_runs, reconcile_expired_runs


class Command(BaseCommand):
    help = "Dispatch queued AI Whale MCP runs to SchedulerCelery and reconcile expired leases."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="Run one dispatch + reconcile cycle and exit.")
        parser.add_argument(
            "--local",
            action="store_true",
            help="Execute queued runs locally (requires AI_WHALE_ANYWHERE_ALLOW_LOCAL_EXECUTION=true).",
        )
        parser.add_argument("--interval", type=float, default=1.0, help="Dispatch polling interval in seconds.")
        parser.add_argument(
            "--reconcile-interval",
            type=float,
            default=10.0,
            help="Reconciliation sweep interval in seconds.",
        )
        parser.add_argument("--batch-size", type=int, default=20, help="Max queued runs dispatched per tick.")

    def handle(self, *args, **options):
        once = bool(options["once"])
        local_execute = bool(options["local"])
        interval = max(0.2, float(options["interval"]))
        reconcile_interval = max(1.0, float(options["reconcile_interval"]))
        batch_size = max(1, min(int(options["batch_size"]), 200))

        running = True

        def _stop(_signum, _frame):
            nonlocal running
            running = False

        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)

        last_reconcile = 0.0
        while running:
            now = time.monotonic()
            dispatch_stats = dispatch_pending_runs(limit=batch_size, local_execute=local_execute)
            reconcile_stats = None
            if once or (now - last_reconcile) >= reconcile_interval:
                reconcile_stats = reconcile_expired_runs(limit=max(batch_size, 50))
                last_reconcile = now

            if once:
                self.stdout.write(
                    json.dumps(
                        {"dispatch": dispatch_stats, "reconcile": reconcile_stats},
                        ensure_ascii=False,
                    )
                )
                return

            time.sleep(interval)
