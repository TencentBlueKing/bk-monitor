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
主动 Profiling 外部应用态接口，供流水线等外部系统调用：发起采集 -> 轮询状态 -> 查看结果或导出 pprof。

与 MCP 门面（kernel_api.resource.apm）的差异：
- 应用态请求没有已验证的网关用户，不走 MCP 的用户、租户与 MCP 权限校验；与其他外部应用态接口一致，
  调用方由网关的应用权限审批与 app_code 的业务授权控制；
- 写操作不需要 confirm；
- 查询接口返回执行状态与全部主机状态，指定主机且该主机已结束时附带函数 TopN，可直接用于轮询。

参数组装、执行归属校验、结果定位与 pprof 发布都复用 MCP 门面的实现，门面本身不改动。
"""

from django.utils.translation import gettext as _
from rest_framework import serializers
from rest_framework.exceptions import ValidationError

from apm_web.profile.active_collection import resources as active_collection
from core.drf_resource import Resource
from kernel_api.resource.apm import (
    RESULT_DEFAULT_LIMIT,
    RESULT_MAX_LIMIT,
    RESULT_SORT_FIELDS,
    ExecutionKeySerializer,
    ExportActiveProfilingResultResource,
    QueryActiveProfilingResultResource,
    ResultLocatorSerializer,
    StartActiveProfilingResource,
    ensure_active_profiling_enabled,
    ensure_active_profiling_execution_belongs_to_biz,
    strip_display_columns,
)


class ActiveProfilingAppMixin:
    """要求具体业务；下发前确认业务已开通。查询与导出在执行归属校验里同样会检查开通状态"""

    requires_enabled = False

    def validate_request_data(self, request_data):
        bk_biz_id = serializers.IntegerField().run_validation(request_data.get("bk_biz_id"))
        if not bk_biz_id:
            raise ValidationError({"bk_biz_id": _("bk_biz_id 必须是具体业务")})
        if self.requires_enabled:
            ensure_active_profiling_enabled(bk_biz_id)
        return super().validate_request_data(request_data)


def find_execution_host(hosts, validated_request_data):
    """在一次执行的主机中按 bk_host_id 或 ip 找到一台主机，ip 为执行记录的主内网 IP"""
    if "bk_host_id" in validated_request_data:
        matched = [host for host in hosts if host["bk_host_id"] == validated_request_data["bk_host_id"]]
        if not matched:
            raise ValidationError({"bk_host_id": _("该主机不在该次执行中")})
    else:
        matched = [host for host in hosts if host["ip"] == validated_request_data["ip"]]
        if not matched:
            raise ValidationError(
                {
                    "ip": _(
                        "该 IP 不在该次执行中；执行按主机的主内网 IP 记录，请使用返回的 hosts[].ip，或改用 bk_host_id"
                    )
                }
            )
    if len(matched) > 1:
        raise ValidationError({"ip": _("该 IP 在该次执行中对应多台主机，请改用 bk_host_id")})
    return matched[0]


def is_host_finished(host):
    return host["started_at"] is not None and host["finished_at"] is not None


def get_execution_detail(validated_request_data):
    """校验执行属于请求的业务后返回执行详情（含全部主机）"""
    execution_key = ensure_active_profiling_execution_belongs_to_biz(validated_request_data)
    return strip_display_columns(active_collection.ExecutionDetailResource().request(**execution_key))


class StartActiveProfilingAppResource(ActiveProfilingAppMixin, Resource):
    """立即执行一次采集，返回执行定位键（schedule_type、scheduled_at）与目标主机"""

    requires_enabled = True
    RequestSerializer = StartActiveProfilingResource.RequestSerializer

    def perform_request(self, validated_request_data):
        return StartActiveProfilingResource().perform_request(validated_request_data)


class QueryActiveProfilingAppResource(ActiveProfilingAppMixin, Resource):
    """查询一次执行：返回执行状态与全部主机状态；指定主机且该主机已结束采集时，result 为该主机的函数 TopN。
    主机状态为 parsing 时数据仍在入库，result.items 为空，稍后重试"""

    class RequestSerializer(ExecutionKeySerializer):
        bk_host_id = serializers.IntegerField(label="主机 ID", required=False)
        ip = serializers.CharField(label="主机 IP", required=False)
        data_type = serializers.CharField(label="采样类型", required=False)
        pid = serializers.IntegerField(label="进程 PID", min_value=1, required=False)
        sort_by = serializers.ChoiceField(label="排序字段", choices=RESULT_SORT_FIELDS, default="self")
        limit = serializers.IntegerField(
            label="返回函数数", min_value=1, max_value=RESULT_MAX_LIMIT, default=RESULT_DEFAULT_LIMIT
        )

    def perform_request(self, validated_request_data):
        detail = get_execution_detail(validated_request_data)
        result = None
        if "bk_host_id" in validated_request_data or validated_request_data.get("ip"):
            host = find_execution_host(detail["hosts"], validated_request_data)
            if is_host_finished(host):
                result = QueryActiveProfilingResultResource().perform_request(validated_request_data)
        return {**detail, "result": result}


class ExportActiveProfilingAppResource(ActiveProfilingAppMixin, Resource):
    """导出单台主机一次采集的 gzip pprof，返回 15 分钟有效的下载链接；主机须已结束采集"""

    RequestSerializer = ResultLocatorSerializer

    def perform_request(self, validated_request_data):
        host = find_execution_host(get_execution_detail(validated_request_data)["hosts"], validated_request_data)
        if not is_host_finished(host):
            # 运行中的主机还没有结束时间；下发失败的主机没有开始时间，两者都没有可导出的数据
            raise ValidationError({"detail": _("该主机没有已结束的采集（状态：{}），无法导出").format(host["status"])})
        return ExportActiveProfilingResultResource().perform_request(validated_request_data)
