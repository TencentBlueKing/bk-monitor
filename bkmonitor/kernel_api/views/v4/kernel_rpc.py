"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from rest_framework.exceptions import PermissionDenied

from core.drf_resource.viewsets import ResourceRoute, ResourceViewSet
from kernel_api.resource.kernel_rpc import KernelRPCResource


class KernelRPCViewSet(ResourceViewSet):
    """
    Kernel RPC 通用服务
    """

    def check_permissions(self, request):
        # 此内部网关资源按应用授权。直连身份和其他令牌不能代替网关验签。
        jwt_client = getattr(request, "jwt", None)
        if not (
            getattr(jwt_client, "is_valid", False)
            and jwt_client.app.get("verified") is True
            and jwt_client.app.get("app_code")
        ):
            raise PermissionDenied()
        super().check_permissions(request)

    resource_routes = [
        ResourceRoute("POST", KernelRPCResource, endpoint="call"),
    ]
