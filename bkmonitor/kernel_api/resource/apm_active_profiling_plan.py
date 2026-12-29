"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

"""
主动 Profiling 外部接口的计划部分：管理指定时间（once_at）与周期（cron）计划，查计划的历次执行，读默认参数与枚举。

业务授权、操作人权限的校验与立即执行的接口相同，见 ActiveProfilingAppMixin；应用态不强制带操作人。
参数补全、归属校验与修改时的合并规则复用 MCP 门面，门面不改动。提交、编辑、启停都经页面的 SaaS Resource，
页面在这几步上的检查对这里同样生效。自动升级 bkmonitorbeat（PR #14123）改的就是这几步，合入后这里不用改：
主机无法自动升级时，页面报的 ValueError 按 400 返回。
"""

from django.utils.translation import gettext as _
from rest_framework import serializers
from rest_framework.exceptions import ValidationError

from apm.constants import ACTIVE_PROFILING_TASK_STATUS_BY_ENABLED
from apm_web.profile.active_collection import resources as active_collection
from apm_web.profile.active_collection.serializers import PlannedTaskSubmitRequestSerializer
from core.drf_resource import Resource
from kernel_api.resource.apm import (
    LIST_DEFAULT_LIMIT,
    LIST_MAX_LIMIT,
    CreateActiveProfilingPlanResource,
    GetActiveProfilingConfigResource,
    ListActiveProfilingPlansResource,
    SwitchActiveProfilingPlanResource,
    TaskKeySerializer,
    TimestampField,
    UpdateActiveProfilingPlanResource,
    build_planned_schedule,
    ensure_active_profiling_plan_belongs_to_biz,
    ensure_active_profiling_plan_name_available,
    strip_display_columns,
    user_facing_errors,
    validate_page_request,
)
from kernel_api.resource.apm_active_profiling import ActiveProfilingAppMixin


class GetActiveProfilingConfigAppResource(ActiveProfilingAppMixin, Resource):
    """业务是否已开通主动采集，以及各采集类型的默认参数与枚举"""

    RequestSerializer = GetActiveProfilingConfigResource.RequestSerializer

    def perform_request(self, validated_request_data):
        return GetActiveProfilingConfigResource().perform_request(validated_request_data)


class CreateActiveProfilingPlanAppResource(ActiveProfilingAppMixin, Resource):
    """创建指定时间或周期计划，由节点管理下发到目标主机，部署结果看计划列表的 deployment_status"""

    requires_enabled = True
    RequestSerializer = CreateActiveProfilingPlanResource.RequestSerializer

    def perform_request(self, validated_request_data):
        bk_biz_id, name = validated_request_data["bk_biz_id"], validated_request_data["name"]
        nodes = CreateActiveProfilingPlanResource.resolve_nodes(validated_request_data)
        ensure_active_profiling_plan_name_available(bk_biz_id, name)
        payload = CreateActiveProfilingPlanResource.build_payload(
            validated_request_data, nodes, build_planned_schedule(validated_request_data["schedule"]), name
        )
        validate_page_request(PlannedTaskSubmitRequestSerializer, payload)
        with user_facing_errors():
            submitted = active_collection.SubmitTaskResource().request(**payload)
        return {
            "task_id": submitted["task_id"],
            **{key: value for key, value in payload.items() if key != "bk_biz_id"},
            "hosts": nodes,
        }


class ListActiveProfilingPlansAppResource(ActiveProfilingAppMixin, Resource):
    """计划列表，按更新时间倒序分页，含完整采集配置与部署状态"""

    RequestSerializer = ListActiveProfilingPlansResource.RequestSerializer

    def perform_request(self, validated_request_data):
        return ListActiveProfilingPlansResource().perform_request(validated_request_data)


class UpdateActiveProfilingPlanAppResource(ActiveProfilingAppMixin, Resource):
    """修改计划并重新下发：未传的字段沿用原计划，采集参数与资源保护参数按字段覆盖"""

    requires_enabled = True
    RequestSerializer = UpdateActiveProfilingPlanResource.RequestSerializer

    def perform_request(self, validated_request_data):
        return UpdateActiveProfilingPlanResource().perform_request(validated_request_data)


class SwitchActiveProfilingPlanAppResource(ActiveProfilingAppMixin, Resource):
    """启用或停用计划"""

    requires_enabled = True
    RequestSerializer = SwitchActiveProfilingPlanResource.RequestSerializer

    def perform_request(self, validated_request_data):
        return SwitchActiveProfilingPlanResource().perform_request(validated_request_data)


class DeleteActiveProfilingPlanAppResource(ActiveProfilingAppMixin, Resource):
    """删除计划并移除主机上的配置，删除前必须先停用"""

    requires_enabled = True
    RequestSerializer = TaskKeySerializer

    def perform_request(self, validated_request_data):
        task_id = validated_request_data["task_id"]
        plan = ensure_active_profiling_plan_belongs_to_biz(validated_request_data["bk_biz_id"], task_id)
        # 后台对启用中的计划也会拒绝，但经内层 API 包装后变成 500，这里先按计划状态返回 400
        if plan["task_status"] == ACTIVE_PROFILING_TASK_STATUS_BY_ENABLED[True]:
            raise ValidationError({"task_id": _("计划 {} 仍在启用，请先停用再删除").format(task_id)})
        active_collection.DeleteTaskResource().request(**validated_request_data)
        return {"task_id": task_id, "deleted": True}


class ListActiveProfilingExecutionsAppResource(ActiveProfilingAppMixin, Resource):
    """执行列表：一次执行一行，按计划时间倒序。用 execution_id 查询结果、导出 pprof"""

    requires_enabled = True

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务 ID")
        task_id = serializers.IntegerField(label="计划 ID", min_value=1, required=False)
        start_time = TimestampField(label="查询开始时间")
        end_time = TimestampField(label="查询结束时间")
        offset = serializers.IntegerField(label="偏移", min_value=0, default=0)
        limit = serializers.IntegerField(
            label="每页数量", min_value=1, max_value=LIST_MAX_LIMIT, default=LIST_DEFAULT_LIMIT
        )

        def validate(self, attrs):
            if attrs["start_time"] > attrs["end_time"]:
                raise serializers.ValidationError(_("start_time 不能大于 end_time"))
            return attrs

    def perform_request(self, validated_request_data):
        params = dict(validated_request_data)
        # 按计划筛选时，除计划自己触发的执行，也包含从页面计划上点「立即执行」的执行
        if "task_id" in params:
            params["filters"] = {"task_id": params.pop("task_id")}
        result = strip_display_columns(active_collection.ListExecutionsResource().request(**params))
        return {
            "offset": params["offset"],
            "limit": params["limit"],
            # 总数未知（后台汇总落后、改按 Event 查询）时为 null
            "total": result["total"],
            # 执行行由后台按上报的 Event 生成，汇总落后时列表里可能有还没生成执行行的执行，execution_id 为 null
            "data": [{"execution_id": row["id"], **row} for row in result["data"]],
        }
