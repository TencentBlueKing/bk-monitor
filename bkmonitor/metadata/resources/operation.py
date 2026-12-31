"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from rest_framework import serializers

from bkmonitor.utils.request import get_request
from bkmonitor.utils.serializers import TenantIdField
from core.drf_resource import Resource
from kernel_api.rpc.authentication import require_verified_apigw_app
from metadata.operations import execute


class MetadataOperationResource(Resource):
    """执行已授权的 Metadata 运维操作。"""

    class RequestSerializer(serializers.Serializer):
        bk_tenant_id = TenantIdField()
        operation = serializers.CharField()
        params = serializers.DictField(default=dict)
        execution = serializers.ChoiceField(choices=("sync", "async"), required=False)

    def perform_request(self, validated_request_data):
        return execute(**validated_request_data, app_code=require_verified_apigw_app(get_request()))
