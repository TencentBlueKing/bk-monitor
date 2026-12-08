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

from django.conf import settings
from django.utils.translation import gettext_lazy as _

from apps.generic import APIViewSet
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from bkm_space.utils import space_uid_to_bk_biz_id
from apps.log_databus.serializers import (
    LogCollectorSerializer,
    GetCollectorFieldEnumsSerializer,
    GetCollectorStatusSerializer,
)

from apps.utils.drf import list_route
from apps.log_databus.handlers.collector_handler.log import LogCollectorHandler
from apps.log_databus.models import CollectorConfig

from apps.iam.handlers.drf import ViewBusinessPermission, insert_permission_field
from apps.iam import ActionEnum, ResourceEnum


def get_request_space_uid(request):
    """获取请求所在空间：GET 取 query、POST 取 body，都没有时回退请求头 X-Bk-Space-Uid"""
    params = request.query_params if request.method == "GET" else request.data
    space_uid = params.get("space_uid") or request.headers.get("X-Bk-Space-Uid")
    return space_uid.strip() if isinstance(space_uid, str) else space_uid


class LogAccessPermission(ViewBusinessPermission):
    """日志接入接口按请求空间鉴权，space_uid 优先，避免伪造 bk_biz_id 绕过校验"""

    @classmethod
    def fetch_biz_id_by_request(cls, request):
        space_uid = get_request_space_uid(request)
        if not space_uid:
            raise ValidationError(_("缺少空间参数"))
        bk_biz_id = space_uid_to_bk_biz_id(space_uid)
        if not bk_biz_id:
            raise ValidationError(_("无效的空间"))
        return bk_biz_id

    def has_permission(self, request, view):
        if settings.IGNORE_IAM_PERMISSION:
            return True
        return super().has_permission(request, view)


class LogAccessViewSet(APIViewSet):
    permission_classes = [LogAccessPermission]

    @list_route(methods=["POST"], url_path="collector")
    def collector(self, request):
        data = self.params_valid(LogCollectorSerializer)
        if not data["visible_collectors_only"]:
            return self._list_collectors(data)
        if not getattr(request.user, "username", ""):
            raise PermissionDenied(_("查询采集项需要用户身份"))
        result = LogCollectorHandler(data["space_uid"]).find_visible_collectors(
            data["keyword"], data["page"], data["pagesize"]
        )
        return Response(result)

    @insert_permission_field(
        id_field=lambda d: d.get("collector_config_id"),
        data_field=lambda d: d["list"],
        actions=[ActionEnum.VIEW_COLLECTION, ActionEnum.MANAGE_COLLECTION],
        resource_meta=ResourceEnum.COLLECTION,
    )
    @insert_permission_field(
        id_field=lambda d: d["index_set_id"],
        data_field=lambda d: d["list"],
        actions=[ActionEnum.SEARCH_LOG, ActionEnum.MANAGE_INDICES],
        resource_meta=ResourceEnum.INDICES,
    )
    def _list_collectors(self, data):
        result = LogCollectorHandler(data["space_uid"]).get_log_collectors(data)
        return Response(result)

    @list_route(methods=["GET"], url_path="collector_field_enums")
    def get_collector_field_enums(self, request):
        data = self.params_valid(GetCollectorFieldEnumsSerializer)
        result = LogCollectorHandler(data["space_uid"]).get_collector_field_enums(
            data.get("include_related_spaces", False)
        )
        return Response(result)

    @list_route(methods=["POST"], url_path="collector_status")
    def get_collector_status(self, request):
        data = self.params_valid(GetCollectorStatusSerializer)
        collector_config_id_list = data["collector_config_id_list"]
        space_uid = get_request_space_uid(request)
        if space_uid:
            # 只返回当前空间及其关联空间的采集项状态，关联空间无需再单独鉴权
            scope_bk_biz_ids = LogCollectorHandler(space_uid).all_related_bk_biz_ids
            collector_config_id_list = list(
                CollectorConfig.objects.filter(
                    collector_config_id__in=collector_config_id_list, bk_biz_id__in=scope_bk_biz_ids
                ).values_list("collector_config_id", flat=True)
            )
        result = LogCollectorHandler.get_collector_status(collector_config_id_list)
        return Response(result)
