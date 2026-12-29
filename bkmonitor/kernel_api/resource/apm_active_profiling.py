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
主动 Profiling 外部接口，供流水线等外部系统调用：发起采集 -> 轮询状态 -> 查看结果或导出 pprof。
应用态（/app/）与用户态（/user/）共用这组 Resource，用户态请求由中间件保证带有网关验证过的用户。

与 MCP 门面（kernel_api.resource.apm）的差异：
- 应用态请求没有已验证的网关用户，不走 MCP 的用户、租户与 MCP 权限校验；与其他外部应用态接口一致，
  调用方由网关的应用权限审批与 app_code 的业务授权控制，网关请求按实际操作的业务再校验一次应用授权；
- 用户态请求必有用户，应用态请求可以声明操作人，两种情况都按页面权限校验这个人能否访问实际操作的业务；
- 写操作不需要 confirm；
- 立即执行返回 execution_id（执行行 id，与 task_id 相同），查询与导出只带它即可精确定位；原来的三个定位字段仍可用，
  带 task_id 时同样精确。执行详情在本进程直接调用后台接口精确查找（含 ES 回退），不经过任务历史分页；
- 结果只在主机成功结束后查询，parsing 期间数据还未刷盘；查询返回 ready（数据可取）与 terminal（不用再等），
  调用方据此决定继续轮询还是取结果，不必自己解释两层状态。

参数组装、目标主机解析、TopN 裁剪与 pprof 发布复用 MCP 门面的函数，门面本身不改动。
计划、执行列表与配置接口见 kernel_api.resource.apm_active_profiling_plan。
"""

import copy
import json
import logging
import time
from datetime import datetime
from urllib.parse import quote, urljoin

from django.conf import settings
from django.utils import timezone
from django.utils.translation import gettext as _
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied, ValidationError

from apm.constants import ACTIVE_PROFILING_ERROR_TYPE_DISPATCH_FAILED, ACTIVE_PROFILING_SUCCEED_STATUSES
from apm.models import ActiveProfilingExecution
from apm.resources import QueryActiveProfilingExecutionDetailResource
from apm_web.profile.active_collection import resources as active_collection
from apm_web.profile.active_collection.constants import SCHEDULE_TYPE_CHOICES
from apm_web.profile.active_collection.serializers import TaskSubmitRequestSerializer
from bkmonitor.iam.drf import ViewBusinessPermission
from bkmonitor.utils.request import get_request, get_request_tenant_id
from core.drf_resource import Resource
from kernel_api.mcp_read_routes import is_user_gateway_route
from kernel_api.middlewares.authentication import AuthenticationMiddleware, is_match_api_token
from kernel_api.resource.apm import (
    RESULT_DEFAULT_LIMIT,
    RESULT_MAX_LIMIT,
    RESULT_SORT_FIELDS,
    ExecutionKeySerializer,
    ExportProfilePprofResource,
    QueryActiveProfilingResultResource,
    StartActiveProfilingResource,
    ensure_active_profiling_enabled,
    select_data_type,
    user_facing_errors,
    validate_page_request,
)
from kernel_api.resource.apm_active_profiling_suggestion import build_suggestion

logger = logging.getLogger(__name__)

# 只有成功结束、且已过数据刷盘窗口（parsing）的主机才有可查询的结果
RESULT_READY_STATUSES = ACTIVE_PROFILING_SUCCEED_STATUSES
PARSING_STATUS = "parsing"
# 还会变化的主机状态。自动升级 bkmonitorbeat（PR #14123）合入后，升级期间的主机也是 running，同样继续等，这里不用改
PENDING_STATUSES = ("running", PARSING_STATUS)
# 采集端没采到样本时上报 failed，所以成功的主机查不到数据只会是还没入库；超过这么久仍没有就不再等
RESULT_WAIT_MS = 5 * 60 * 1000


def ensure_app_can_access_business(bk_biz_id):
    """中间件按请求参数中最先出现的业务字段校验应用授权，Resource 按请求体的 bk_biz_id 执行；
    与图片渲染接口一致，网关请求按实际操作的业务再校验一次应用授权；拒绝时用 DRF 的 PermissionDenied，对外返回 403。
    用户态请求只看用户本人的权限，与中间件一致，不校验应用授权"""
    request = get_request(peaceful=True)
    if request and AuthenticationMiddleware.use_apigw_auth(request) and not is_user_gateway_route(request.path_info):
        jwt_app = getattr(getattr(request, "jwt", None), "app", None) or {}
        app_code = jwt_app.get("app_code")
        if app_code:
            scoped_request = copy.copy(request)
            scoped_request.biz_id = bk_biz_id
            if not is_match_api_token(scoped_request, get_request_tenant_id(), app_code):
                raise PermissionDenied("You have no permission to access this business")


def ensure_operator_can_access_business(bk_biz_id):
    """用页面同一个权限类校验操作人能否访问该业务。
    用户态请求的操作人是网关验证过的用户，中间件保证一定有；应用态请求的操作人由调用方应用在
    X-Bkapi-Authorization 的 bk_username 声明、网关不验证，应用要取使用者改写不了的身份，没带时维持只校验应用授权"""
    request = get_request(peaceful=True)
    if not request or not AuthenticationMiddleware.use_apigw_auth(request):
        return
    # 没带操作人时中间件会把 request.user 换成后台用户，只能从 JWT 判断调用方有没有带
    jwt_user = getattr(getattr(request, "jwt", None), "user", None) or {}
    if not jwt_user.get("username"):
        return
    scoped_request = copy.copy(request)
    scoped_request.biz_id = bk_biz_id
    # API 角色默认跳过 IAM 校验，这里必须真实校验
    scoped_request.skip_check = False
    if not ViewBusinessPermission().has_permission(scoped_request, None):
        raise PermissionDenied("You have no permission to access this business")


class ActiveProfilingAppMixin:
    """要求具体业务，并按该业务校验应用授权与操作人权限；下发前确认业务已开通，查询与导出在取执行详情前检查开通状态"""

    requires_enabled = False

    def validate_request_data(self, request_data):
        bk_biz_id = serializers.IntegerField().run_validation(request_data.get("bk_biz_id"))
        if not bk_biz_id:
            raise ValidationError({"bk_biz_id": _("bk_biz_id 必须是具体业务")})
        ensure_app_can_access_business(bk_biz_id)
        ensure_operator_can_access_business(bk_biz_id)
        if self.requires_enabled:
            ensure_active_profiling_enabled(bk_biz_id)
        return super().validate_request_data(request_data)


class ExecutionLocatorSerializer(ExecutionKeySerializer):
    """执行定位键：传 execution_id（执行行 id，由下发与执行列表接口返回）即可。
    不传时用执行方式、计划时间与 task_id 定位：立即执行的 task_id 就是执行行 id，传入后精确定位；计划执行必须传计划 ID"""

    execution_id = serializers.IntegerField(label="执行 ID", min_value=1, required=False)
    schedule_type = serializers.ChoiceField(label="执行方式", choices=SCHEDULE_TYPE_CHOICES, required=False)
    scheduled_at = serializers.IntegerField(label="执行计划时间", required=False)
    task_id = serializers.IntegerField(label="任务 ID", min_value=1, required=False)

    def validate(self, attrs):
        attrs = super().validate(attrs)
        if "execution_id" in attrs:
            return attrs
        missing = [field for field in ("schedule_type", "scheduled_at") if field not in attrs]
        if missing:
            raise serializers.ValidationError({field: _("不传 execution_id 时必传") for field in missing})
        if attrs["schedule_type"] != "immediate" and "task_id" not in attrs:
            raise serializers.ValidationError({"task_id": _("once_at/cron 执行必须传 task_id")})
        return attrs


class HostLocatorSerializer(ExecutionLocatorSerializer):
    bk_host_id = serializers.IntegerField(label="主机 ID", required=False)
    ip = serializers.CharField(label="主机 IP", required=False)
    data_type = serializers.CharField(label="采样类型", required=False)
    # 多进程用一次 perf 合并采集，样本带 pid 标签；不传时合并全部进程
    pid = serializers.IntegerField(label="进程 PID", min_value=1, required=False)


def build_execution_key(validated_request_data):
    """后台按执行方式、计划时间与 task_id 查找执行、匹配样本标签，传 execution_id 时先换成这组定位键"""
    if "execution_id" in validated_request_data:
        return find_execution_key(validated_request_data)
    key = {field: validated_request_data[field] for field in ("bk_biz_id", "schedule_type", "scheduled_at")}
    if "task_id" in validated_request_data:
        key["task_id"] = validated_request_data["task_id"]
    return key


def find_execution_key(validated_request_data):
    """按执行行 id 在请求的业务内查找；同时传了其他定位字段时须与这次执行一致，不一致按不存在处理"""
    bk_biz_id = validated_request_data["bk_biz_id"]
    others = {
        field: validated_request_data[field]
        for field in ("schedule_type", "scheduled_at", "task_id")
        if field in validated_request_data
    }
    execution = ActiveProfilingExecution.objects.filter(
        bk_tenant_id=get_request_tenant_id(), bk_biz_id=bk_biz_id, id=validated_request_data["execution_id"], **others
    ).first()
    if execution is None:
        raise ValidationError({"execution_id": _("执行记录不存在")})
    key = {
        "bk_biz_id": bk_biz_id,
        "schedule_type": execution.schedule_type,
        "scheduled_at": execution.scheduled_at,
    }
    # 早期的立即执行没有上报 task_id，执行行里是 0，样本也没有这个标签
    if execution.task_id:
        key["task_id"] = execution.task_id
    return key


def build_report_url(execution_key, bk_host_id=None):
    """监控 Profiling 页面的采集结果链接：不指定主机时列出这次执行的全部主机，指定时直接打开该主机的结果。
    查看要登录且有业务访问权限，结果过了 Profiling 数据保留期会显示已过期。

    profiling 参数是前端 profiling-explore 页面的状态，只传定位需要的字段，其余由页面补默认值；页面调整这几个字段
    （view.tab、collection.tab、collection.result）时要同步这里。立即执行不带 task_id：页面按下发时间定位立即执行"""
    result = {"schedule_type": execution_key["schedule_type"], "scheduled_at": execution_key["scheduled_at"]}
    if execution_key["schedule_type"] != "immediate":
        result["task_id"] = execution_key["task_id"]
    if bk_host_id is None:
        result["scope"] = "execution"
    else:
        result.update(scope="host", bk_host_id=bk_host_id)
    state = {"view": {"tab": "collection"}, "collection": {"tab": "results", "result": result}}
    profiling = quote(json.dumps(state, separators=(",", ":")), safe="")
    return urljoin(
        settings.BK_MONITOR_HOST,
        f"?bizId={execution_key['bk_biz_id']}#/trace/profiling-explore?profiling={profiling}",
    )


def get_execution_detail(execution_key):
    """在本进程直接调用后台执行详情，按业务、执行方式、计划时间与 task_id 精确查找（MySQL 查不到时后台按 Event 回查，
    两边都按执行方式过滤，计划 ID 与立即执行的执行行 id 数值相同时也不会混在一起）。
    执行不属于该业务或不存在时后台抛 ValueError，转为 400；Event 回查失败也会表现为不存在，
    立即执行由下发接口同步写入执行表，不经过回查，计划执行才可能暂时查不到。
    下发失败时主机信息是作业平台的原始异常，对外只给固定说明，失败类型仍保留在 error_type"""
    ensure_active_profiling_enabled(execution_key["bk_biz_id"])
    with user_facing_errors():
        detail = QueryActiveProfilingExecutionDetailResource().request(execution_key)
    # 后台已按执行方式过滤，这里再核对一次作为兜底
    if detail.get("schedule_type", execution_key["schedule_type"]) != execution_key["schedule_type"]:
        raise ValidationError({"detail": _("执行记录不存在")})
    for host in detail["hosts"]:
        if host.get("error_type") == ACTIVE_PROFILING_ERROR_TYPE_DISPATCH_FAILED:
            host["message"] = _("采集作业下发失败，请检查目标主机的 Agent 状态后重试")
    return detail


def mark_progress(execution_key, detail):
    """给每台主机和整次执行标出 ready（数据已入库，可以查结果与导出）与 terminal（不用再等）。
    主机：ready 即 terminal；未成功的主机结束后 terminal 而不 ready；成功却一直查不到数据的，超过 RESULT_WAIT_MS 后 terminal。
    整次执行：全部主机都满足时才为真，部分主机失败时 terminal 为真、ready 为假，按主机的 ready 取结果"""
    hosts = detail["hosts"]
    succeeded = [host for host in hosts if host["status"] in RESULT_READY_STATUSES]
    results = []
    if succeeded:
        with user_facing_errors():
            results = active_collection.QueryResultDataTypesResource().bulk_request(
                [build_result_key(execution_key, host) for host in succeeded]
            )
    ready_host_ids = {host["bk_host_id"] for host, result in zip(succeeded, results) if result["data_types"]}
    now = int(time.time() * 1000)
    for host in hosts:
        host["ready"] = host["bk_host_id"] in ready_host_ids
        if host["status"] in RESULT_READY_STATUSES:
            host["terminal"] = host["ready"] or now - host["finished_at"] > RESULT_WAIT_MS
        else:
            host["terminal"] = host["status"] not in PENDING_STATUSES
    detail["ready"] = all(host["ready"] for host in hosts)
    detail["terminal"] = all(host["terminal"] for host in hosts)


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


def build_result_key(execution_key, host):
    """页面结果接口的定位参数；带 task_id 时按样本的 task_id 标签精确匹配"""
    result_key = {
        "bk_biz_id": execution_key["bk_biz_id"],
        "scheduled_at": execution_key["scheduled_at"],
        "bk_host_id": host["bk_host_id"],
        "started_at": host["started_at"],
        "finished_at": host["finished_at"],
    }
    if "task_id" in execution_key:
        result_key["task_id"] = execution_key["task_id"]
    return result_key


def locate_result(execution_key, host, validated_request_data):
    """定位单台主机一次采集的样本，返回 (主机摘要, 页面结果接口的定位参数, 本次采集包含的采样类型)"""
    result_key = build_result_key(execution_key, host)
    processes = host.get("processes") or []
    if "pid" in validated_request_data:
        pid = validated_request_data["pid"]
        # 采集端上报了进程列表时校验 PID，列表为空（如 Golang 采集）时交给样本查询，查不到即没有数据
        pids = {str(process.get("pid")) for process in processes if isinstance(process, dict)}
        if pids and str(pid) not in pids:
            raise ValidationError(
                {
                    "pid": _("该主机本次采集的进程中没有 PID {}，可选：{}").format(
                        pid, "、".join(f"{process.get('process_name')}:{process.get('pid')}" for process in processes)
                    )
                }
            )
        result_key["pid"] = pid

    summary = {
        "bk_host_id": host["bk_host_id"],
        "ip": host["ip"],
        "status": host["status"],
        "started_at": host["started_at"],
        "finished_at": host["finished_at"],
        "processes": processes,
    }
    with user_facing_errors():
        data_types = [
            item["key"] for item in active_collection.QueryResultDataTypesResource().request(**result_key)["data_types"]
        ]
    return summary, result_key, data_types


class StartActiveProfilingAppResource(ActiveProfilingAppMixin, Resource):
    """立即执行一次采集，返回 execution_id、结果链接与目标主机"""

    requires_enabled = True
    RequestSerializer = StartActiveProfilingResource.RequestSerializer

    def perform_request(self, validated_request_data):
        nodes = StartActiveProfilingResource.resolve_nodes(validated_request_data)
        scheduled_at = int(time.time() * 1000)
        name = validated_request_data.get("name") or "{}_{}".format(
            validated_request_data["collection_type"],
            datetime.now(timezone.get_current_timezone()).strftime("%Y%m%d%H%M%S"),
        )
        schedule = {"type": "immediate", "timezone": timezone.get_current_timezone_name(), "execute_at": scheduled_at}
        payload = StartActiveProfilingResource.build_payload(validated_request_data, nodes, schedule, name)
        validate_page_request(TaskSubmitRequestSerializer, payload)
        with user_facing_errors():
            submitted = active_collection.SubmitTaskResource().request(**payload)
        # 采集已下发，取不到 task_id（如滚动升级时请求到旧版本后台）也不能报错，否则调用方重试会重复采集
        task_id = (submitted or {}).get("task_id")
        if task_id is None:
            logger.warning(
                "[ActiveProfiling] submit returned no task_id, bk_biz_id->[%s], scheduled_at->[%s]",
                validated_request_data["bk_biz_id"],
                scheduled_at,
            )
        execution_key = {
            "bk_biz_id": validated_request_data["bk_biz_id"],
            "schedule_type": "immediate",
            "scheduled_at": scheduled_at,
        }
        return {
            # 立即执行的 task_id 就是执行行 id；计划执行的 task_id 是计划 ID，所以对外统一用 execution_id 定位
            "execution_id": task_id,
            "report_url": build_report_url(execution_key),
            "schedule_type": "immediate",
            "scheduled_at": scheduled_at,
            "task_id": task_id,
            "name": name,
            "collection_type": payload["collection_type"],
            "collector_config": payload["collector_config"],
            "hosts": nodes,
        }


class QueryActiveProfilingAppResource(ActiveProfilingAppMixin, Resource):
    """查询一次执行：返回执行状态、全部主机状态、是否就绪与是否不用再等；指定主机且该主机成功结束（不再是 parsing）时，
    result 为该主机的函数 TopN，否则为 null"""

    class RequestSerializer(HostLocatorSerializer):
        sort_by = serializers.ChoiceField(label="排序字段", choices=RESULT_SORT_FIELDS, default="self")
        limit = serializers.IntegerField(
            label="返回函数数", min_value=1, max_value=RESULT_MAX_LIMIT, default=RESULT_DEFAULT_LIMIT
        )

    def perform_request(self, validated_request_data):
        execution_key = build_execution_key(validated_request_data)
        detail = get_execution_detail(execution_key)
        result, bk_host_id = None, None
        if "bk_host_id" in validated_request_data or validated_request_data.get("ip"):
            host = find_execution_host(detail["hosts"], validated_request_data)
            bk_host_id = host["bk_host_id"]
            if host["status"] in RESULT_READY_STATUSES:
                result = self._query_top_n(execution_key, host, validated_request_data)
        mark_progress(execution_key, detail)
        for host in detail["hosts"]:
            suggestion = build_suggestion(host)
            if suggestion:
                host["suggestion"] = suggestion
        return {
            **detail,
            # 执行行由后台按上报的 Event 生成，还没生成时按 Event 回查，没有行 id
            "execution_id": detail["id"],
            "report_url": build_report_url(execution_key, bk_host_id),
            "result": result,
        }

    @staticmethod
    def _query_top_n(execution_key, host, validated_request_data):
        summary, result_key, data_types = locate_result(execution_key, host, validated_request_data)
        if not data_types:
            # parsing 只是固定的展示窗口，成功结束后数据可能仍未入库，也可能本次没有采到样本；调用方按整体超时判断
            return {"host": summary, "data_types": [], "items": []}

        data_type = select_data_type(data_types, validated_request_data.get("data_type"))
        with user_facing_errors():
            table = active_collection.QueryResultsResource().request(
                **result_key, data_type=data_type, diagram_types=["table"]
            )
        result = {
            "host": summary,
            "data_types": data_types,
            "data_type": data_type,
            "unit": table.get("unit", ""),
            **QueryActiveProfilingResultResource._top_n(
                table.get("table_data"), validated_request_data["sort_by"], validated_request_data["limit"]
            ),
        }
        if "pid" in result_key:
            result["pid"] = result_key["pid"]
        return result


class ExportActiveProfilingAppResource(ActiveProfilingAppMixin, Resource):
    """导出单台主机一次采集的 gzip pprof，返回 15 分钟有效的下载链接；主机须已成功结束且数据已刷盘"""

    class RequestSerializer(HostLocatorSerializer):
        def validate(self, attrs):
            attrs = super().validate(attrs)
            if "bk_host_id" not in attrs and not attrs.get("ip"):
                raise serializers.ValidationError(_("bk_host_id 与 ip 至少传一个"))
            return attrs

    def perform_request(self, validated_request_data):
        from apm_web.profile.views import EmptyProfileExport

        execution_key = build_execution_key(validated_request_data)
        host = find_execution_host(get_execution_detail(execution_key)["hosts"], validated_request_data)
        if host["status"] == PARSING_STATUS:
            raise ValidationError({"detail": _("该主机的采集数据仍在入库，请稍后重试")})
        if host["status"] not in RESULT_READY_STATUSES:
            raise ValidationError(
                {"detail": _("该主机没有成功结束的采集（状态：{}），无法导出").format(host["status"])}
            )

        summary, result_key, data_types = locate_result(execution_key, host, validated_request_data)
        if not data_types:
            raise ValidationError(
                {"profile": _("该次采集没有可导出的 Profiling 数据（状态：{}）").format(summary["status"])},
                code="empty_profile",
            )
        data_type = select_data_type(data_types, validated_request_data.get("data_type"))
        try:
            profile = active_collection.ExportResultsResource().request(**result_key, data_type=data_type).content
        except EmptyProfileExport as exc:
            raise ValidationError({"profile": str(exc)}, code="empty_profile") from exc
        except ValueError as exc:
            # 页面导出在 SaaS 本地用 ValueError 报业务错误，如调用栈超过上限
            raise ValidationError({"detail": str(exc)}) from exc
        response = {
            **ExportProfilePprofResource.publish_download(profile),
            "data_type": data_type,
            "data_types": data_types,
            "host": summary,
            "report_url": build_report_url(execution_key, host["bk_host_id"]),
        }
        if "pid" in result_key:
            response["pid"] = result_key["pid"]
        return response
