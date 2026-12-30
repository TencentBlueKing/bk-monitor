"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from __future__ import annotations

from typing import Any

from django.http.response import HttpResponseBase
from rest_framework import serializers
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from ai_whale.mcp.alert_evidence import get_alert_evidence
from ai_whale.mcp.contracts import ALERT_ID_RE, SCHEMA_VERSION, SESSION_CODE_RE
from ai_whale.mcp.duty_brief import get_duty_brief
from ai_whale.mcp.identity import list_authorized_spaces, require_whale_actor
from ai_whale.mcp.sessions import ask_whale, cancel_whale_run, get_whale_session, list_whale_sessions
from ai_whale.mcp.settings import current_environment_summary, parse_strict_biz_id
from bkmonitor.utils.request import get_request
from bkmonitor.views.renderers import MonitorJSONRenderer, is_status_code_ok
from kernel_api.resource.mcp_response import MCPResource, check_json_size, get_max_response_bytes, is_mcp_request


class AIWhaleMCPRenderer(MonitorJSONRenderer):
    """Standard Monitor envelope + trace_id without recursive ApiRenderer field renaming.

    Preserves structured Generative UI `artifacts[].spec` fields verbatim (e.g. `app_id`,
    `biz_id`, `plat_id`) instead of rewriting nested keys via `API_FIELD_FORMATED_MAPPINGS`.
    """

    def get_result(self, data, renderer_context=None):
        response = (renderer_context or {}).get("response")
        if (
            response is not None
            and not is_status_code_ok(response.status_code)
            and isinstance(data, dict)
            and data.get("result") is False
            and "code" in data
        ):
            result = data.copy()
        else:
            result = super().get_result(data, renderer_context)
        request = renderer_context.get("request") if renderer_context else None
        if isinstance(result, dict):
            from bkmonitor.utils.request import get_mcp_trace_id

            trace_id = get_mcp_trace_id(request)
            if trace_id:
                result.setdefault("trace_id", trace_id)
        return result


class StrictIntegerField(serializers.IntegerField):
    """IntegerField that rejects booleans and floats rather than silently coercing them."""

    def to_internal_value(self, data):
        if isinstance(data, bool | float):
            self.fail("invalid")
        if isinstance(data, str) and not (data.strip().lstrip("+-").isdigit()):
            self.fail("invalid")
        return super().to_internal_value(data)


class StrictBooleanField(serializers.BooleanField):
    """BooleanField that only accepts strict JSON booleans."""

    def to_internal_value(self, data):
        if not isinstance(data, bool):
            self.fail("invalid")
        return data


class StrictBizIdField(serializers.Field):
    """Accepts signed non-zero business/space integers or digit strings; rejects sentinels."""

    def to_internal_value(self, data):
        parsed = parse_strict_biz_id(data)
        if parsed is None:
            raise ValidationError("业务 ID 必须为有效的非零整数（支持负数空间 ID，不支持 0/-1/-2）")
        return parsed

    def to_representation(self, value):
        return value


class StrictAIWhaleSerializer(serializers.Serializer):
    """Base serializer rejecting non-object payloads and unknown keys (mirrors OpenAPI additionalProperties=false)."""

    def to_internal_value(self, data):
        if not isinstance(data, dict):
            raise ValidationError("请求体必须为 JSON 对象")
        unknown = sorted(set(data.keys()) - set(self.fields.keys()))
        if unknown:
            raise ValidationError({key: "不支持该参数" for key in unknown})
        return super().to_internal_value(data)


def _record_audit_biz(result: Any) -> None:
    """Attach resolved bk_biz_id to request for MCP_USAGE audit logs when unambiguously present."""
    request = get_request(peaceful=True)
    if request is None or not isinstance(result, dict):
        return
    biz_id = result.get("bk_biz_id")
    if biz_id is None and isinstance(result.get("scope"), dict):
        biz_id = result["scope"].get("bk_biz_id")
    if biz_id is None and isinstance(result.get("alert"), dict):
        biz_id = result["alert"].get("bk_biz_id")
    if isinstance(biz_id, int) and not isinstance(biz_id, bool):
        request.biz_id = biz_id


class AIWhaleMCPResource(MCPResource):
    """Base resource for AI Whale MCP endpoints with exact-schema response size guard."""

    def validate_response_data(self, response_data):
        result = super(MCPResource, self).validate_response_data(response_data)
        if not is_mcp_request() or isinstance(result, HttpResponseBase):
            return result
        request = get_request(peaceful=True)
        formatted = AIWhaleMCPRenderer().get_result(
            result.copy() if isinstance(result, dict) else result,
            renderer_context={"request": request, "response": Response()},
        )
        check_json_size(formatted, get_max_response_bytes())
        return result


class WhaleListSpacesResource(AIWhaleMCPResource):
    """List VIEW_BUSINESS-authorized spaces/businesses for the authenticated gateway user."""

    class RequestSerializer(StrictAIWhaleSerializer):
        keyword = serializers.CharField(required=False, default="", allow_blank=True, max_length=128)
        page = StrictIntegerField(required=False, default=1, min_value=1, max_value=1000)
        page_size = StrictIntegerField(required=False, default=20, min_value=1, max_value=100)

    def perform_request(self, validated_request_data):
        actor = require_whale_actor()
        result = list_authorized_spaces(
            actor,
            keyword=validated_request_data["keyword"],
            page=validated_request_data["page"],
            page_size=validated_request_data["page_size"],
        )
        return {
            "schema_version": SCHEMA_VERSION,
            "account": {"username": actor.username, **current_environment_summary()},
            **result,
        }


class WhaleGetDutyBriefResource(AIWhaleMCPResource):
    """One-hop deduplicated duty alert overview and priority triage for an authorized space."""

    class RequestSerializer(StrictAIWhaleSerializer):
        bk_biz_id = StrictBizIdField(required=False, default=None, allow_null=True)
        bk_biz_name = serializers.CharField(required=False, default="", allow_blank=True, max_length=128)
        lookback_hours = StrictIntegerField(required=False, default=24, min_value=1, max_value=24)
        limit = StrictIntegerField(required=False, default=5, min_value=1, max_value=20)
        severity = serializers.ListField(
            required=False,
            default=None,
            allow_null=True,
            max_length=3,
            child=StrictIntegerField(min_value=1, max_value=3),
        )
        keyword = serializers.CharField(required=False, default="", allow_blank=True, max_length=128)

        def validate(self, attrs):
            if attrs.get("bk_biz_id") is None and not (attrs.get("bk_biz_name") or "").strip():
                raise ValidationError("请提供 bk_biz_id 或精确业务全名 bk_biz_name")
            return attrs

    def perform_request(self, validated_request_data):
        actor = require_whale_actor()
        result = get_duty_brief(
            actor,
            bk_biz_id=validated_request_data["bk_biz_id"],
            bk_biz_name=validated_request_data["bk_biz_name"],
            lookback_hours=validated_request_data["lookback_hours"],
            limit=validated_request_data["limit"],
            severity=validated_request_data["severity"],
            keyword=validated_request_data["keyword"],
        )
        _record_audit_biz(result)
        return result


class WhaleGetAlertEvidenceResource(AIWhaleMCPResource):
    """One-hop first-party in-process alert evidence pack (zero inner LLM, zero bkoauth trap)."""

    class RequestSerializer(StrictAIWhaleSerializer):
        alert_id = serializers.CharField(required=False, default="", allow_blank=True, max_length=32)
        web_url = serializers.CharField(required=False, default="", allow_blank=True, max_length=2048)
        bk_biz_id = StrictBizIdField(required=False, default=None, allow_null=True)
        bk_biz_name = serializers.CharField(required=False, default="", allow_blank=True, max_length=128)
        include_metric = StrictBooleanField(required=False, default=True)
        include_diagnosis = StrictBooleanField(required=False, default=True)
        include_instances = StrictBooleanField(required=False, default=True)
        include_traces = StrictBooleanField(required=False, default=True)
        include_logs = StrictBooleanField(required=False, default=True)

        def validate_alert_id(self, value):
            clean = (value or "").strip()
            if clean and not ALERT_ID_RE.fullmatch(clean):
                raise ValidationError("告警 ID 必须为 1–32 位纯数字字符串")
            return clean

        def validate(self, attrs):
            if not attrs.get("alert_id") and not (attrs.get("web_url") or "").strip():
                raise ValidationError("请提供 alert_id 或监控平台告警详情链接 web_url")
            return attrs

    def perform_request(self, validated_request_data):
        actor = require_whale_actor()
        result = get_alert_evidence(
            actor,
            alert_id=validated_request_data["alert_id"],
            web_url=validated_request_data["web_url"],
            bk_biz_id=validated_request_data["bk_biz_id"],
            bk_biz_name=validated_request_data["bk_biz_name"],
            include_metric=validated_request_data["include_metric"],
            include_diagnosis=validated_request_data["include_diagnosis"],
            include_instances=validated_request_data["include_instances"],
            include_traces=validated_request_data["include_traces"],
            include_logs=validated_request_data["include_logs"],
        )
        _record_audit_biz(result)
        return result


class WhaleListSessionsResource(AIWhaleMCPResource):
    """List verified personal Monitor XiaoJing sessions scoped to currently authorized spaces."""

    class RequestSerializer(StrictAIWhaleSerializer):
        bk_biz_id = StrictBizIdField(required=False, default=None, allow_null=True)
        bk_biz_name = serializers.CharField(required=False, default="", allow_blank=True, max_length=128)
        page = StrictIntegerField(required=False, default=1, min_value=1, max_value=1000)
        page_size = StrictIntegerField(required=False, default=20, min_value=1, max_value=50)
        include_spaces = StrictBooleanField(required=False, default=False)

    def perform_request(self, validated_request_data):
        actor = require_whale_actor()
        result = list_whale_sessions(
            actor,
            bk_biz_id=validated_request_data["bk_biz_id"],
            bk_biz_name=validated_request_data["bk_biz_name"],
            page=validated_request_data["page"],
            page_size=validated_request_data["page_size"],
            include_spaces=validated_request_data["include_spaces"],
        )
        _record_audit_biz(result)
        return result


class WhaleGetSessionResource(AIWhaleMCPResource):
    """Poll an active MCP run or read verified session transcript, tool summaries, and Generative UI artifacts."""

    class RequestSerializer(StrictAIWhaleSerializer):
        bk_biz_id = StrictBizIdField(required=False, default=None, allow_null=True)
        request_id = serializers.UUIDField(required=False, default=None, allow_null=True)
        session_code = serializers.CharField(required=False, default="", allow_blank=True, max_length=128)
        web_url = serializers.CharField(required=False, default="", allow_blank=True, max_length=2048)
        limit = StrictIntegerField(required=False, default=10, min_value=1, max_value=20)

        def validate_session_code(self, value):
            clean = (value or "").strip()
            if clean and not SESSION_CODE_RE.fullmatch(clean):
                raise ValidationError("session_code 格式无效")
            return clean

        def validate(self, attrs):
            provided = sum(
                1
                for val in (attrs.get("request_id"), attrs.get("session_code"), (attrs.get("web_url") or "").strip())
                if val
            )
            if provided != 1:
                raise ValidationError("请从 request_id、session_code、web_url 中精确提供一项")
            return attrs

    def perform_request(self, validated_request_data):
        actor = require_whale_actor()
        req_id = validated_request_data["request_id"]
        result = get_whale_session(
            actor,
            request_id=str(req_id) if req_id else "",
            bk_biz_id=validated_request_data["bk_biz_id"],
            session_code=validated_request_data["session_code"],
            web_url=validated_request_data["web_url"],
            limit=validated_request_data["limit"],
        )
        _record_audit_biz(result)
        return result


class WhaleAskResource(AIWhaleMCPResource):
    """Submit an idempotent async question to Monitor XiaoJing (Hermes + AG-UI + 66 read-only tools)."""

    class RequestSerializer(StrictAIWhaleSerializer):
        message = serializers.CharField(required=True, min_length=1, max_length=16384, trim_whitespace=False)
        idempotency_key = serializers.CharField(required=True, min_length=1, max_length=255)
        new_session = StrictBooleanField(required=False, default=False)
        bk_biz_id = StrictBizIdField(required=False, default=None, allow_null=True)
        bk_biz_name = serializers.CharField(required=False, default="", allow_blank=True, max_length=128)
        session_code = serializers.CharField(required=False, default="", allow_blank=True, max_length=128)
        web_url = serializers.CharField(required=False, default="", allow_blank=True, max_length=2048)
        session_name = serializers.CharField(required=False, default="", allow_blank=True, max_length=64)
        wait_seconds = StrictIntegerField(required=False, default=0, min_value=0, max_value=20)

        def validate_message(self, value):
            if not value or not value.strip():
                raise ValidationError("提问内容不能为空")
            return value

        def validate_idempotency_key(self, value):
            clean = value.strip()
            if not clean:
                raise ValidationError("idempotency_key 不能为空")
            return clean

        def validate_session_code(self, value):
            clean = (value or "").strip()
            if clean and not SESSION_CODE_RE.fullmatch(clean):
                raise ValidationError("session_code 格式无效")
            return clean

        def validate(self, attrs):
            has_existing = bool(attrs.get("session_code") or (attrs.get("web_url") or "").strip())
            if attrs.get("session_code") and (attrs.get("web_url") or "").strip():
                raise ValidationError("session_code 与 web_url 只能提供一项")
            if has_existing and attrs.get("new_session"):
                raise ValidationError("续聊已有会话时不能同时设置 new_session=true")
            if not has_existing and attrs.get("bk_biz_id") is None and not (attrs.get("bk_biz_name") or "").strip():
                raise ValidationError("新会话请提供 bk_biz_id 或 bk_biz_name，续聊请提供 session_code 或 web_url")
            return attrs

    def perform_request(self, validated_request_data):
        actor = require_whale_actor()
        result = ask_whale(
            actor,
            message=validated_request_data["message"],
            idempotency_key=validated_request_data["idempotency_key"],
            new_session=validated_request_data["new_session"],
            bk_biz_id=validated_request_data["bk_biz_id"],
            bk_biz_name=validated_request_data["bk_biz_name"],
            session_code=validated_request_data["session_code"],
            web_url=validated_request_data["web_url"],
            session_name=validated_request_data["session_name"],
            wait_seconds=validated_request_data["wait_seconds"],
        )
        _record_audit_biz(result)
        return result


class WhaleCancelRunResource(AIWhaleMCPResource):
    """Precisely cancel one owned in-flight Monitor XiaoJing MCP run."""

    class RequestSerializer(StrictAIWhaleSerializer):
        request_id = serializers.UUIDField(required=True)
        session_code = serializers.CharField(required=False, default="", allow_blank=True, max_length=128)

        def validate_session_code(self, value):
            clean = (value or "").strip()
            if clean and not SESSION_CODE_RE.fullmatch(clean):
                raise ValidationError("session_code 格式无效")
            return clean

    def perform_request(self, validated_request_data):
        actor = require_whale_actor()
        return cancel_whale_run(
            actor,
            request_id=str(validated_request_data["request_id"]),
            session_code=validated_request_data["session_code"],
        )
