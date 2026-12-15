"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from django.core.management.base import BaseCommand, CommandError

from alarm_backends.service.access.data.batch_state import confirm_drained
from core.errors.alarm_backends import LockError


class Command(BaseCommand):
    help = "Confirm a legacy source group after stopping scheduling and verifying its old deliveries have drained."

    def add_arguments(self, parser):
        parser.add_argument(
            "--retire-task",
            help="Only retire the named child after verifying it is absent from the broker and recovered.",
        )
        parser.add_argument("--group", required=True, help="Published legacy query_md5")
        parser.add_argument(
            "--confirm-drained",
            action="store_true",
            help="Confirm scheduling is stopped and pre-upgrade broker tasks and detection data have drained.",
        )

    def handle(self, *args, **options):
        if not options["confirm_drained"]:
            raise CommandError("Verify the external drain first and pass --confirm-drained")
        try:
            confirm_drained(options["group"], options.get("retire_task"))
        except (ValueError, LockError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write("Delivery retired" if options.get("retire_task") else "Legacy access drain confirmed")
