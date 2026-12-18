"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from core.drf_resource.viewsets import ResourceRoute, ResourceViewSet
from kernel_api.resource.user_as_code import UserExportConfigResource, UserImportConfigResource


class UserAsCodeViewSet(ResourceViewSet):
    """
    Monitor As Code 用户态接口（强制网关用户认证与业务级 IAM 鉴权）
    """

    resource_routes = [
        # 导入配置
        ResourceRoute("POST", UserImportConfigResource, endpoint="import_config"),
        # 导出配置
        ResourceRoute("POST", UserExportConfigResource, endpoint="export_config"),
    ]
