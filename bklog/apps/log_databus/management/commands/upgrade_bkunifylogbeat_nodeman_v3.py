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

from django.core.management.base import BaseCommand, CommandError

from apps.log_databus.nodeman_v3.migration_plan import build_business_migration_plan
from apps.log_search.models import Space


class Command(BaseCommand):
    help = "Preview an entire BKLog business migration from NodeMan V2 to V3. No changes are made."

    def add_arguments(self, parser):
        parser.add_argument("--bk_tenant_id", required=True, help="Tenant that owns the business")
        parser.add_argument("--bk_biz_id", type=int, required=True, help="Business to inspect in full")
        parser.add_argument(
            "--confirm", action="store_true", help="Request execution; unavailable until cutover checks exist"
        )
        phase = parser.add_mutually_exclusive_group()
        phase.add_argument("--prepare_only", action="store_true", help="Select V3 preparation")
        phase.add_argument("--rollback", action="store_true", help="Select manual recovery")

    def handle(self, *args, **options):
        bk_tenant_id = options["bk_tenant_id"].strip()
        bk_biz_id = options["bk_biz_id"]
        if not bk_tenant_id or bk_biz_id <= 0:
            raise CommandError("A non-empty --bk_tenant_id and a positive --bk_biz_id are required")
        if Space.get_tenant_id(bk_biz_id=bk_biz_id, is_need_default=False) != bk_tenant_id:
            raise CommandError("The business was not found in the specified BKLog tenant")
        if options["confirm"]:
            if options["prepare_only"]:
                raise CommandError("Preparation requires isolated V3 policies and verified per-host config delivery")
            if options["rollback"]:
                raise CommandError("Recovery requires verified V2 process re-adoption and collector state handback")
            raise CommandError("Cutover requires verified V2 process exit, collector state handoff, and recovery")

        plan = build_business_migration_plan(bk_tenant_id, bk_biz_id)
        if options["prepare_only"]:
            plan["requested_phase"] = "prepare"
        elif options["rollback"]:
            plan["requested_phase"] = "rollback"
        self.stdout.write(json.dumps(plan, ensure_ascii=False, indent=2))
