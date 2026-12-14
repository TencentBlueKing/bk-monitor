"""Discover readable log collectors within one business."""

from collections.abc import Mapping

from django.conf import settings
from requests.exceptions import HTTPError, RequestException, Timeout
from rest_framework import serializers
from rest_framework.exceptions import APIException, PermissionDenied
from urllib3.exceptions import ReadTimeoutError

from api.log_search.default import LogAccessCollectorResource
from bkm_space.utils import bk_biz_id_to_space_uid
from bkmonitor.utils.request import get_request
from constants.common import DEFAULT_TENANT_ID
from core.errors.api import BKAPIError
from core.errors.iam import APIPermissionDeniedError
from kernel_api.resource.mcp_response import MCPResource


class LogCollectorSearchUnavailable(APIException):
    status_code = 502
    default_detail = "日志采集项查询暂不可用。"
    default_code = "log_collector_search_unavailable"


class LogCollectorSearchTimeout(LogCollectorSearchUnavailable):
    status_code = 504
    default_detail = "日志采集项查询超时。"
    default_code = "log_collector_search_timeout"


class FindLogCollectorsResource(MCPResource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        keyword = serializers.CharField(max_length=128, label="搜索关键字")
        page = serializers.IntegerField(default=1, min_value=1, label="页码")
        page_size = serializers.IntegerField(default=20, min_value=1, max_value=100, label="每页数量")

        def validate_bk_biz_id(self, value):
            if value == 0:
                raise serializers.ValidationError("业务 ID 不能为 0。")
            return value

    def perform_request(self, validated_request_data):
        bk_biz_id = validated_request_data["bk_biz_id"]
        space_uid = bk_biz_id_to_space_uid(bk_biz_id)
        if not space_uid:
            raise PermissionDenied("无权访问指定业务的日志采集项。")
        keyword = validated_request_data["keyword"]
        page = validated_request_data["page"]
        page_size = validated_request_data["page_size"]
        result = self._search(space_uid, keyword, page, page_size)

        if not isinstance(result, Mapping) or result.get("visible_collectors_only") is not True:
            # Older log platforms ignore the opt-in field and return unfiltered data.
            raise LogCollectorSearchUnavailable()
        total, rows = result.get("total"), result.get("list")
        offset = (page - 1) * page_size
        if (
            type(total) is not int
            or total < 0
            or not isinstance(rows, list)
            or len(rows) != min(max(total - offset, 0), page_size)
        ):
            raise LogCollectorSearchUnavailable()

        items = [self._to_item(row, bk_biz_id) for row in rows]
        has_more = page * page_size < total
        return {
            "type": "log_collector",
            "status": "success" if items else "empty",
            "items": items,
            "total": total,
            "page": page,
            "page_size": page_size,
            "has_more": has_more,
            "continuation": {
                "bk_biz_id": bk_biz_id,
                "keyword": keyword,
                "page": page + 1,
                "page_size": page_size,
            }
            if has_more
            else None,
        }

    @staticmethod
    def _search(space_uid, keyword, page, page_size):
        request = get_request(peaceful=True)
        user = getattr(request, "user", None)
        username = getattr(user, "username", "")
        tenant_id = getattr(user, "tenant_id", "") if settings.ENABLE_MULTI_TENANT_MODE else DEFAULT_TENANT_ID
        if not username or not tenant_id:
            raise PermissionDenied("查询日志采集项需要请求用户和租户。")

        # APIResource stores user and tenant on the instance. A shared instance could reuse another caller's identity.
        client = LogAccessCollectorResource()
        call = getattr(client.request, "cacheless", client.request)
        try:
            return call(
                space_uid=space_uid,
                keyword=keyword,
                page=page,
                pagesize=page_size,
                visible_collectors_only=True,
                bk_username=username,
                bk_tenant_id=tenant_id,
            )
        except APIPermissionDeniedError as error:
            raise PermissionDenied("无权访问指定业务的日志采集项。") from error
        except (BKAPIError, RequestException) as error:
            cause = error.__cause__
            if isinstance(cause, HTTPError) and cause.response is not None and cause.response.status_code == 403:
                raise PermissionDenied("无权访问指定业务的日志采集项。") from error
            if isinstance(error, Timeout) or isinstance(cause, Timeout | ReadTimeoutError):
                raise LogCollectorSearchTimeout() from error
            raise LogCollectorSearchUnavailable() from error

    @staticmethod
    def _to_item(row, bk_biz_id):
        if not isinstance(row, Mapping):
            raise LogCollectorSearchUnavailable()
        collector_id, name, matched_by = row.get("id"), row.get("name"), row.get("matched_by")
        if (
            type(collector_id) is not int
            or collector_id <= 0
            or not isinstance(name, str)
            or matched_by not in ("id", "name", "name_en", "table_id", "keyword")
        ):
            raise LogCollectorSearchUnavailable()
        return {
            "type": "log_collector",
            "id": collector_id,
            "name": name,
            "bk_biz_id": bk_biz_id,
            "matched_by": matched_by,
            "next_tool": {
                "name": "get_log_collector",
                "arguments": {"bk_biz_id": bk_biz_id, "collector_config_id": collector_id},
            },
        }
