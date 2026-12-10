"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2021 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import json
from datetime import datetime, timezone
from secrets import token_hex

from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.constants import ApiTokenAuthType
from apps.iam import ActionEnum, ResourceEnum
from apps.iam.exceptions import PermissionDeniedError
from apps.iam.handlers.drf import IAMPermission, PlatformAwareIndexSearchPermission
from apps.log_commons.exceptions import TokenExpiredException, TokenValidatedException
from apps.log_commons.models import ApiAuthToken, TokenAccessRecord
from apps.utils.local import get_request
from bkm_space.utils import space_uid_to_bk_biz_id


class ShareHandler:
    @staticmethod
    def _check_search_permission(request, space_uid, data):
        # The web client stores the single index in route.params and the
        # union selection as a JSON list in route.query. Older links may
        # have a top-level data.index_set_id.
        route = data.get("route") or {}
        try:
            route_params = route.get("params") or {}
            route_query = route.get("query") or {}
            union_ids = route_query.get("unionList") or []
            if isinstance(union_ids, str):
                union_ids = json.loads(union_ids)
            if not isinstance(union_ids, list):
                raise ValueError
            index_ids = {
                int(index_id)
                for index_id in [
                    data.get("index_set_id"),
                    route_params.get("indexId"),
                    route_query.get("indexId"),
                    *union_ids,
                ]
                if index_id not in (None, "")
            }
        except (AttributeError, TypeError, ValueError) as error:
            raise ValidationError("Invalid share index set selection") from error

        if index_ids:
            permission = PlatformAwareIndexSearchPermission([ActionEnum.SEARCH_LOG], ResourceEnum.INDICES)
            for index_id in index_ids:
                permission.has_index_permission(request, index_id, scope=(None, space_uid))
        else:
            # An empty selection can still share the space and time range.
            bk_biz_id = space_uid_to_bk_biz_id(space_uid)
            if not bk_biz_id:
                raise ValidationError("Invalid share space")
            IAMPermission(
                [ActionEnum.VIEW_BUSINESS], [ResourceEnum.BUSINESS.create_instance(bk_biz_id)]
            ).has_permission(request, None)

    @staticmethod
    def create_or_update(data):
        ShareHandler._check_search_permission(get_request(), data["space_uid"], data["data"])
        # 创建唯一token，长度8位
        exist_tokens = set(ApiAuthToken.objects.values_list("token", flat=True).distinct())
        token = token_hex(8)
        while token in exist_tokens:
            token = token_hex(8)
        create_params = {
            "space_uid": data["space_uid"],
            "type": ApiTokenAuthType.SEARCH.value.lower(),
            "token": token,
            "expire_time": datetime.fromtimestamp(data["expire_time"], tz=timezone.utc),
            "params": {
                "lock_search": data["lock_search"],
                "start_time": data["start_time"],
                "end_time": data["end_time"],
                "default_time_range": data["default_time_range"],
                "expire_period": data["expire_period"],
                "data": data["data"],
            },
        }
        token_obj = ApiAuthToken.objects.create(**create_params)
        return {"token": token_obj.token, "expire_time": int(token_obj.expire_time.timestamp()), **token_obj.params}

    @staticmethod
    def get_share_params(token):
        try:
            token_obj = ApiAuthToken.objects.get(token=token, type__iexact=ApiTokenAuthType.SEARCH.value)
        except (ApiAuthToken.DoesNotExist, ApiAuthToken.MultipleObjectsReturned) as error:
            raise TokenValidatedException from error
        if token_obj.is_expired():
            raise TokenExpiredException
        request = get_request(peaceful=True)
        has_permission = False
        if request and request.user.is_authenticated:
            try:
                ShareHandler._check_search_permission(request, token_obj.space_uid, token_obj.params["data"])
                has_permission = True
            except (PermissionDenied, PermissionDeniedError, ValidationError):
                TokenAccessRecord.objects.update_or_create(
                    defaults={"updated_at": datetime.now(tz=timezone.utc)},
                    created_by=request.user.username or "unknown",
                    token=token_obj.token,
                )
        return {
            "has_permission": has_permission,
            "token": token_obj.token,
            "type": token_obj.type,
            "expire_time": int(token_obj.expire_time.timestamp()),
            **token_obj.params,
        }
