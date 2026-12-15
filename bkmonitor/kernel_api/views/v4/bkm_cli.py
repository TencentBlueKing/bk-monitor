"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from django.conf import settings
from rest_framework.exceptions import PermissionDenied

from core.drf_resource.viewsets import ResourceRoute, ResourceViewSet
from kernel_api.resource.bkm_cli import BkmCliOpCallResource
from kernel_api.rpc.authentication import require_verified_apigw_app
from kernel_api.rpc.bkm_cli_registry import BkmCliOpRegistry


class BkmCliViewSet(ResourceViewSet):
    """
    bkm-cli 服务端桥接入口。
    """

    def check_permissions(self, request):
        app_code = require_verified_apigw_app(request)
        if app_code not in settings.BKM_CLI_ADMIN_APP_CODES:
            cli_reader = app_code in settings.BKM_CLI_READ_APP_CODES
            if not cli_reader and app_code != settings.SAAS_APP_CODE:
                raise PermissionDenied()
            serializer = BkmCliOpCallResource.RequestSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            op_id = serializer.validated_data["op_id"]
            # The Web service uses this bridge only to read Redis cost snapshots.
            if not cli_reader and op_id != "read-redis-strategy-cost-snapshots":
                raise PermissionDenied()
            op = BkmCliOpRegistry.resolve(op_id)
            if op.requires_confirmation or op.risk_level not in {"readonly", "low", "medium"}:
                raise PermissionDenied()
        super().check_permissions(request)

    def handle_exception(self, exc):
        response = super().handle_exception(exc)
        if isinstance(exc, PermissionDenied):
            response.status_code = exc.status_code
        return response

    resource_routes = [
        ResourceRoute("POST", BkmCliOpCallResource, endpoint="op/call"),
    ]
