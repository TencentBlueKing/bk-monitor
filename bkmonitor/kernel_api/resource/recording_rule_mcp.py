"""RecordingRule MCP 用户入口，业务执行复用公共配置 Resource。"""

from rest_framework import serializers

from bkmonitor.iam import ActionEnum, Permission
from bkmonitor.utils.request import get_request
from kernel_api.resource import recording_rule
from kernel_api.unified_mcp.permissions import _principal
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


class PreviewConfigResource(RecordingRuleMCPMixin, recording_rule.PreviewConfigResource):
    pass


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
        except Exception:
            status = None
        if status is None:
            return {"succeeded": False, "flow_status": None, "error": "Flow 状态暂时无法获取"}
        return {"succeeded": status == "ok", "flow_status": status, "error": "" if status == "ok" else status}


class ApplyConfigResource(RecordingRuleMCPMixin, recording_rule.ApplyConfigResource):
    requires_confirmation = True


class ListConfigsResource(RecordingRuleMCPMixin, recording_rule.ListConfigsResource):
    pass
