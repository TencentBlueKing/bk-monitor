"""RecordingRule MCP 用户入口，业务执行复用公共配置 Resource。"""

import requests
from rest_framework import serializers
from rest_framework.exceptions import APIException
from urllib3.exceptions import ReadTimeoutError

from bkmonitor.iam import ActionEnum, Permission
from bkmonitor.utils.request import get_request
from core.errors.api import BKAPIError
from core.errors.recording_rule import RecordingRulePreviewError
from kernel_api.resource import recording_rule
from kernel_api.unified_mcp.permissions import _principal
from metadata.models.record_rule.constants import RecordRuleV4FlowStatus
from metadata.models.record_rule.v4.runner import RecordRuleV4Runner


class RecordingRuleMCPMixin:
    requires_confirmation = False

    def validate_request_data(self, request_data):
        # MCP 必须提供明确的业务上下文；身份只取经过网关验证的请求用户。
        bk_biz_id = serializers.IntegerField().run_validation(request_data.get("bk_biz_id"))
        user = _principal(get_request(), bk_biz_id)
        permission = Permission(user.username, bk_tenant_id=user.tenant_id)
        permission.skip_check = False
        action = ActionEnum.MANAGE_RECORDING_RULE if self.requires_confirmation else ActionEnum.VIEW_RECORDING_RULE
        permission.is_allowed_by_biz(bk_biz_id, action.id, raise_exception=True)
        if self.requires_confirmation and request_data.get("confirm") is not True:
            raise serializers.ValidationError({"confirm": "用户确认后必须传 true"})
        # 普通 Resource 将序列化错误包装为 CustomException。MCP 保留字段路径和 400 语义。
        self._request_serializer = self.RequestSerializer(data=request_data, many=self.many_request_data)
        self._request_serializer.is_valid(raise_exception=True)
        return self._request_serializer.validated_data


class PreviewUpstreamError(APIException):
    status_code = 502
    default_detail = "预解析依赖服务调用失败，请稍后重试。"


class PreviewUpstreamTimeout(PreviewUpstreamError):
    status_code = 504
    default_detail = "预解析依赖服务请求超时，请稍后重试。"


class PreviewConfigResource(RecordingRuleMCPMixin, recording_rule.PreviewConfigResource):
    @staticmethod
    def resolve_error(error, path):
        # 网关可能把读超时包装成 BKAPIError。只检查异常类型，不回显上游地址和响应。
        cause = error.__cause__ if isinstance(error, BKAPIError) else error
        if isinstance(cause, requests.Timeout | ReadTimeoutError | TimeoutError):
            return PreviewUpstreamTimeout()
        if isinstance(error, BKAPIError | requests.RequestException):
            return PreviewUpstreamError()

        # Resolver 异常可能包含完整查询、表名等信息，只返回固定的定位提示。
        message = "无法解析规则，请检查查询表达式与来源配置。"
        if isinstance(error, ValueError):
            reason = str(error)
            if reason.startswith("incomplete self-reference"):
                message = "自引用规则缺少输出绑定，请检查输出配置。"
            elif reason.startswith("source result tables"):
                message = "来源表未接入所需的时序存储，请检查数据源。"
            elif reason.startswith("unify-query check"):
                message = "查询校验未得到唯一有效的结果，请检查表达式和数据源。"
        return RecordingRulePreviewError("RESOLVE_FAILED", message, path)


class CreateConfigResource(RecordingRuleMCPMixin, recording_rule.CreateConfigResource):
    requires_confirmation = True


class UpdateConfigResource(RecordingRuleMCPMixin, recording_rule.UpdateConfigResource):
    requires_confirmation = True


class DeleteConfigResource(RecordingRuleMCPMixin, recording_rule.DeleteConfigResource):
    requires_confirmation = True


class GetConfigResource(RecordingRuleMCPMixin, recording_rule.GetConfigResource):
    @staticmethod
    def observe(rule):
        flow = rule.get_applied_flow()
        if flow is None:
            return {"succeeded": False, "flow_status": None, "error": "尚未下发 Flow"}
        try:
            status = RecordRuleV4Runner(rule).observe_flow_status(flow)
        except Exception as error:
            status = RecordRuleV4FlowStatus.NOT_FOUND.value if RecordRuleV4Runner.is_not_found_error(error) else None
        if status is None:
            return {"succeeded": False, "flow_status": None, "error": "Flow 状态暂时无法获取"}
        return {"succeeded": status == "ok", "flow_status": status, "error": "" if status == "ok" else status}


class ApplyConfigResource(RecordingRuleMCPMixin, recording_rule.ApplyConfigResource):
    requires_confirmation = True


class ListConfigsResource(RecordingRuleMCPMixin, recording_rule.ListConfigsResource):
    pass
