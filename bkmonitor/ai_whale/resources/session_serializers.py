"""Accept chat-helper message fields and preserve the platform write schema."""

from copy import deepcopy

from rest_framework import serializers

from ai_agent.services.agent_trace import AGENT_TRACE_ID_KEY
from ai_agent.services.agui_history import (
    EVIDENCE_SCOPES_KEY,
    HISTORY_SCOPE_KEY,
    NO_EVIDENCE_KEY,
    UNVERIFIED_EVIDENCE_KEY,
    WEB_STOPPED_KEY,
)


class SessionContentSerializer(serializers.Serializer):
    session_code = serializers.CharField(max_length=64)
    role = serializers.CharField()
    input = serializers.CharField(required=False, allow_blank=True, trim_whitespace=False)
    content = serializers.JSONField(required=False, allow_null=True)
    status = serializers.ChoiceField(
        choices=("pending", "streaming", "complete", "error", "loading", "fail", "success"), required=False
    )
    property = serializers.DictField(required=False)
    message_id = serializers.CharField(required=False, max_length=255)
    tool_calls = serializers.ListField(child=serializers.DictField(), required=False)
    tool_call_id = serializers.CharField(required=False)
    duration = serializers.FloatField(required=False, min_value=0)
    error = serializers.BooleanField(required=False)

    def validate(self, attrs):
        attrs = deepcopy(attrs)
        prop = attrs.get("property", {})
        if prop.get("fork_info") is not None:
            raise serializers.ValidationError({"property": "分支来源仅允许平台写入"})
        try:
            from hermes_core.whale import WhaleInterruptPermissionError, validate_client_session_content_write

            validate_client_session_content_write(role=attrs.get("role"), property_data=prop)
        except ImportError:
            if str(attrs.get("role") or "").strip().lower() == "interrupt":
                raise serializers.ValidationError({"role": "客户端无权直接写入 role=interrupt"}) from None
            builtin_chk = prop.get("builtin_property") if isinstance(prop, dict) else None
            if isinstance(builtin_chk, dict) and builtin_chk.get("type") in {"ask_user_question", "tool_approval"}:
                raise serializers.ValidationError({"property": "客户端无权直接写入系统中断属性"}) from None
        except WhaleInterruptPermissionError as exc:
            field_name = "role" if str(attrs.get("role") or "").strip().lower() == "interrupt" else "property"
            raise serializers.ValidationError({field_name: str(exc)}) from None
        if isinstance(prop, dict) and isinstance(prop.get("extra"), dict):
            # Only the server can attest to a final answer or bind evidence to it.
            prop["extra"].pop("generative_ui_publications", None)
            prop["extra"].pop(AGENT_TRACE_ID_KEY, None)
            prop["extra"].pop("manual_alert_task", None)
            prop["extra"].pop("alert_queries", None)
            prop["extra"].pop("final_answer", None)
            prop["extra"].pop(HISTORY_SCOPE_KEY, None)
            prop["extra"].pop(EVIDENCE_SCOPES_KEY, None)
            prop["extra"].pop(NO_EVIDENCE_KEY, None)
            prop["extra"].pop(UNVERIFIED_EVIDENCE_KEY, None)
            prop["extra"].pop(WEB_STOPPED_KEY, None)
        builtin = prop.get("builtin_property") or {}
        if not isinstance(builtin, dict):
            raise serializers.ValidationError({"property": "builtin_property 必须是对象"})
        for key in ("message_id", "tool_calls", "tool_call_id", "error"):
            if key in attrs:
                value = attrs.pop(key)
                if key in builtin and builtin[key] != value:
                    raise serializers.ValidationError({key: "与 property.builtin_property 不一致"})
                builtin[key] = value
        if "duration" in attrs:
            extra = builtin.get("additional_kwargs") or {}
            if not isinstance(extra, dict):
                raise serializers.ValidationError({"property": "additional_kwargs 必须是对象"})
            extra["duration"] = attrs.pop("duration")
            builtin["additional_kwargs"] = extra
        if builtin:
            prop["builtin_property"] = builtin
            attrs["property"] = prop
        calls = builtin.get("tool_calls", [])
        if not isinstance(calls, list):
            raise serializers.ValidationError({"tool_calls": "必须是数组"})
        ids = set()
        for call in calls:
            function = call.get("function") if isinstance(call, dict) else None
            if (
                not isinstance(call, dict)
                or not isinstance(call.get("id"), str)
                or not call["id"]
                or call["id"] in ids
                or call.get("type") != "function"
                or not isinstance(function, dict)
                or not isinstance(function.get("name"), str)
                or not function["name"]
                or not isinstance(function.get("arguments"), str)
            ):
                raise serializers.ValidationError({"tool_calls": "工具调用须包含唯一 id 及合法 function"})
            ids.add(call["id"])
        role = attrs.get("role")
        if calls and role not in (None, "assistant", "ai"):
            raise serializers.ValidationError({"tool_calls": "仅 assistant 消息支持工具调用"})
        if not self.partial and role == "tool" and not builtin.get("tool_call_id"):
            raise serializers.ValidationError({"tool_call_id": "tool 消息需要关联调用 ID"})
        user_input = attrs.pop("input", None)
        if user_input:
            attrs["content"] = user_input
        if "content" in attrs:
            content = attrs["content"]
            if content is None:
                content = attrs["content"] = ""
            if not isinstance(content, str | dict | list) or (
                isinstance(content, list) and not all(isinstance(item, dict) for item in content)
            ):
                raise serializers.ValidationError({"content": "仅支持字符串、对象或对象列表"})
        if not self.partial and not attrs.get("content"):
            if not ((role in ("assistant", "ai") and calls) or (role == "tool" and builtin.get("tool_call_id"))):
                raise serializers.ValidationError({"content": "正文不能为空（结构化工具消息除外）"})
            attrs["content"] = ""
        return attrs


class UpdateSessionContentSerializer(SessionContentSerializer):
    id = serializers.CharField()
    session_code = serializers.CharField(required=False, max_length=64)
    role = serializers.CharField(required=False)

    def __init__(self, *args, **kwargs):
        kwargs["partial"] = True
        super().__init__(*args, **kwargs)

    def validate(self, attrs):
        if not attrs.get("id"):
            raise serializers.ValidationError({"id": "必须提供内容 ID"})
        return super().validate(attrs)
