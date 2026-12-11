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

import json
from pathlib import Path
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError

from apps.log_databus.nodeman_v3.migration_execute import execute_business_migration
from apps.log_databus.nodeman_v3.migration_plan import build_business_migration_plan
from apps.log_search.models import Space


class Command(BaseCommand):
    help = "Preview or execute an entire BKLog business migration from NodeMan V2 to V3."

    def add_arguments(self, parser):
        parser.epilog = (
            "For cutover, supply a JSON object with bk_tenant_id, bk_biz_id and hosts. "
            "Start with an empty hosts object when ready to stop V2. After the stop workflow, "
            "verify the registry transfer and add each host ID with stop_workflow_id and artifacts. "
            "Each artifact (registry and, for Windows event logs, windows_event_registry) "
            "contains source_sha256 and target_sha256. Rerun the same command to resume."
        )
        parser.add_argument("--bk_tenant_id", required=True, help="Tenant that owns the business")
        parser.add_argument("--bk_biz_id", type=int, required=True, help="Business to inspect in full")
        parser.add_argument("--confirm", action="store_true", help="Execute or resume the migration")
        parser.add_argument(
            "--prepare_only",
            action="store_true",
            help="Install V3 and stage subconfigs without cutover",
        )
        parser.add_argument(
            "--timeout",
            type=int,
            default=1800,
            help="Maximum total execution time in seconds",
        )
        parser.add_argument(
            "--host_batch_size",
            type=int,
            default=20,
            help="Maximum number of hosts per plugin task",
        )
        parser.add_argument(
            "--state_handoff_file",
            type=Path,
            help="Read per-host registry checksums verified after the recorded V2 stop workflow",
        )
        parser.add_argument(
            "--retry_unsubmitted",
            type=UUID,
            action="append",
            default=[],
            help="Retry an operation after verifying NodeMan did not accept the original submission",
        )

    def handle(self, *args, **options):
        bk_tenant_id = options["bk_tenant_id"].strip()
        bk_biz_id = options["bk_biz_id"]
        if not bk_tenant_id or bk_biz_id <= 0:
            raise CommandError("A non-empty --bk_tenant_id and a positive --bk_biz_id are required")
        if Space.get_tenant_id(bk_biz_id=bk_biz_id, is_need_default=False) != bk_tenant_id:
            raise CommandError("The business was not found in the specified BKLog tenant")
        if options["confirm"]:
            if options["timeout"] <= 0 or options["host_batch_size"] <= 0:
                raise CommandError("Timeout and host batch size must be positive")
            if not options["prepare_only"] and options["state_handoff_file"] is None:
                raise CommandError("Cutover requires --state_handoff_file")
            plan = execute_business_migration(
                bk_tenant_id,
                bk_biz_id,
                prepare_only=options["prepare_only"],
                timeout=options["timeout"],
                batch_size=options["host_batch_size"],
                report=self.stderr.write,
                handoff=self._read_handoff(options["state_handoff_file"], bk_tenant_id, bk_biz_id),
                retry_unsubmitted=map(str, options["retry_unsubmitted"]),
            )
        else:
            plan = build_business_migration_plan(bk_tenant_id, bk_biz_id)
            if options["prepare_only"]:
                plan["requested_phase"] = "prepare"
        self.stdout.write(json.dumps(plan, ensure_ascii=False, indent=2))

    @staticmethod
    def _read_handoff(path, tenant, biz_id):
        if path is None:
            return {}
        try:
            receipt = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise CommandError("Cannot read the registry handoff file") from error
        if (
            not isinstance(receipt, dict)
            or receipt.get("bk_tenant_id") != tenant
            or receipt.get("bk_biz_id") != biz_id
            or not isinstance(receipt.get("hosts"), dict)
        ):
            raise CommandError("Registry handoff file does not match this tenant and business")
        if not all(
            key.isascii()
            and key.isdigit()
            and int(key) > 0
            and isinstance(proof, dict)
            and isinstance(proof.get("stop_workflow_id"), str)
            and isinstance(proof.get("artifacts"), dict)
            for key, proof in receipt["hosts"].items()
        ):
            raise CommandError("Registry handoff file contains an invalid host receipt")
        return receipt["hosts"]
