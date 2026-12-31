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

from django.core.management.base import BaseCommand, CommandError
from rest_framework.exceptions import ValidationError

from metadata.operations import execute


class Command(BaseCommand):
    help = "同步执行 Metadata 运维操作，使用 help.list 和 help.describe 查看操作说明"

    def add_arguments(self, parser):
        parser.add_argument("operation")
        parser.add_argument("--bk_tenant_id", required=True)
        parser.add_argument("--params", default="{}", help="JSON 对象")

    def handle(self, operation, bk_tenant_id, params, **options):
        try:
            data = json.loads(params)
            if not isinstance(data, dict):
                raise CommandError("--params 必须是 JSON 对象")
            result = execute(operation, bk_tenant_id, data)
        except (ValueError, ValidationError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(json.dumps(result, ensure_ascii=False))
        if any(item.get("success") is False for item in result.get("items", [])):
            raise CommandError("部分对象执行失败")
