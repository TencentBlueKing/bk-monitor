"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from collections.abc import Callable
from dataclasses import dataclass

from rest_framework import serializers

from core.drf_resource.tools import get_serializer_fields, render_schema


@dataclass
class Operation:
    name: str
    params: type[serializers.Serializer]
    run: Callable
    write: bool
    asynchronous: bool

    def describe(self, detail=False):
        data = dict(
            name=self.name,
            description=self.run.__doc__,
            type="write" if self.write else "read",
            execution="async" if self.asynchronous else "sync",
        )
        if detail:
            data["params"] = render_schema(get_serializer_fields(self.params))
        return data


operations: dict[str, Operation] = {}


def operation(name, params, *, write=False, asynchronous=False):
    def register(func):
        operations[name] = Operation(name, params, func, write, asynchronous)
        return func

    return register


class Describe(serializers.Serializer):
    name = serializers.CharField()


def execute(operation, bk_tenant_id, params=None, *, execution=None, app_code=None):
    """本地调用默认同步，网关按应用授权和操作默认执行方式分发。"""
    from django.conf import settings
    from rest_framework.exceptions import PermissionDenied

    params = {} if params is None else params
    available = operations
    if app_code is not None:
        grants = settings.METADATA_OPERATION_GRANTS.get(app_code, [])
        if not grants:
            raise PermissionDenied()
        available = {name: op for name, op in operations.items() if name in grants}
    if operation == "help.list":
        return {"items": [op.describe() for op in available.values()]}
    if operation == "task.get":
        from metadata.task.operation import get_status

        return get_status(app_code, bk_tenant_id, params)
    if operation == "help.describe":
        query = Describe(data=params)
        query.is_valid(raise_exception=True)
        name = query.validated_data["name"]
    else:
        name = operation
    if name not in available:
        raise serializers.ValidationError({"operation": "操作不存在或未授权"})
    op = available[name]
    if operation == "help.describe":
        return op.describe(detail=True)
    serializer = op.params(data=params)
    serializer.is_valid(raise_exception=True)
    if execution == "async" or (app_code is not None and execution is None and op.asynchronous):
        from metadata.task.operation import submit

        return submit(app_code, bk_tenant_id, name, serializer.validated_data)
    return op.run(bk_tenant_id, **serializer.validated_data)
