"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import logging
import time
from contextlib import contextmanager
from datetime import datetime
from urllib.parse import urlsplit
from uuid import uuid4

from bkstorages.utils import safe_join
from django.conf import settings
from django.utils import timezone
from django.utils.translation import gettext as _
from rest_framework import serializers
from rest_framework.exceptions import APIException, ValidationError

from api.cmdb import client as cmdb_client
from apm.constants import ACTIVE_PROFILING_TASK_STATUS_BY_ENABLED
from apm.resources import ListApplicationResources, QueryTraceDetailResource, QuerySpanDetailResource
from apm_web.profile.active_collection import resources as active_collection
from apm_web.profile.active_collection.constants import (
    COLLECTION_TYPE_CHOICES,
    COLLECTION_TYPES_BY_METHOD,
    META_CONFIG,
    PROCESS_PREVIEW_MAX_HOSTS,
    PROCESS_SELECTOR_TYPE_CHOICES,
    SCHEDULE_TYPE_CHOICES,
)
from apm_web.profile.active_collection.serializers import (
    EventListRequestSerializer,
    PlannedTaskSubmitRequestSerializer,
    ProcessPreviewRequestSerializer,
    TaskEditRequestSerializer,
    TaskSubmitRequestSerializer,
)
from apm_web.profile.constants import DEFAULT_EXPORT_FORMAT, EBPF_PROFILING_APP_PREFIX, PROFILE_MCP_EXPORT_PATH
from apm_web.profile.file_handler import ProfilingFileHandler
from apm_web.profile.resources import (
    GrafanaQueryProfileLabelResource,
    GrafanaQueryProfileResource,
    ListApplicationServicesResource,
    QueryServicesDetailResource,
)
from apm_web.profile.serializers import ProfileQueryExportSerializer
from apm_web.trace.resources import ListTraceViewConfigResource, ListFlattenSpanResource
from bkmonitor.commons.tools import batch_request
from bkmonitor.iam import ActionEnum, Permission
from bkmonitor.utils.ip import exploded_ip, is_v6
from bkmonitor.utils.request import get_request
from core.drf_resource import api
from kernel_api.resource.mcp_response import MCPResource as Resource
from kernel_api.serializers.mixins import TimeSpanValidationPassThroughSerializer
from kernel_api.unified_mcp.permissions import (
    _principal,
    authenticated_session_user,
    is_attested_inline_session_request,
)

logger = logging.getLogger(__name__)

# -------------------- APM MCP 相关服务接口 -------------------- #

"""
Tracing 工作流:
1. 获取业务下的APM应用列表  - ListApmApplicationResource
2. 获取某个APM应用的搜索过滤条件 - GetApmSearchFiltersResource
3. 组装过滤条件,查询Trace / Span 列表 - ListApmSpanResource
4. 查询单个的Trace / Span 详情 - QueryApmTraceDetailResource / QueryApmSpanDetailResource

Profiling 工作流 (与前端 grafana 插件链路一致, 比 samples() 更轻量):
1. 获取业务下已有 profile 数据的应用/服务列表 - GetProfileApplicationServiceResource
2. 获取指定服务可用的 profile 数据类型 (data_type) - GetProfileTypeResource
3. 获取指定服务的 profile label keys (用于 filter_labels 过滤) - GetProfileLabelResource
4. 查询 profile 火焰图数据 (返回 grafana flame graph 格式) - QueryGraphProfileResource
"""


class ListApmApplicationResource(Resource):
    """
    获取 APM 应用列表,类似 list_services
    """

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")

    def perform_request(self, validated_request_data):
        """
        获取 APM 应用列表
        """
        return ListApplicationResources().request(**validated_request_data)


class GetApmSearchFiltersResource(Resource):
    """
    获取某个APM应用的搜索过滤条件
    """

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        app_name = serializers.CharField(label="应用名称")

    def perform_request(self, validated_request_data):
        """
        获取某个APM应用的搜索过滤条件
        """
        return ListTraceViewConfigResource().request(**validated_request_data)


class ListApmSpanResource(Resource):
    """
    查询APM应用的Span列表
    """

    RequestSerializer = TimeSpanValidationPassThroughSerializer

    def perform_request(self, validated_request_data):
        """
        查询APM应用的Span列表
        """
        return ListFlattenSpanResource().request(**validated_request_data)


class QueryApmTraceDetailResource(Resource):
    """
    查询APM应用的Trace详情
    """

    RequestSerializer = TimeSpanValidationPassThroughSerializer

    def perform_request(self, validated_request_data):
        return QueryTraceDetailResource().request(**validated_request_data)

    def validate_response_data(self, response_data):
        try:
            return super().validate_response_data(response_data)
        except ValidationError as exc:
            # 仅小鲸进程内请求可提供摘要函数。外部 MCP 契约不变，摘要仍须通过同一大小校验。
            if not isinstance(exc.detail, dict) or exc.detail.get("reason") != "result_too_large":
                raise
            summarize = getattr(get_request(peaceful=True), "inline_trace_summary", None)
            if not callable(summarize) or not (summary := summarize(response_data)):
                raise
            return super().validate_response_data({"trace_summary": summary, "summary_only": True})


class QueryApmSpanDetailResource(Resource):
    """
    查询APM应用的Span详情
    """

    RequestSerializer = TimeSpanValidationPassThroughSerializer

    def perform_request(self, validated_request_data):
        return QuerySpanDetailResource().request(**validated_request_data)


# -------------------- APM Profiling MCP 子工作流 -------------------- #


class _ProfileQueryGraphSerializer(TimeSpanValidationPassThroughSerializer):
    """
    用于 query_graph_profile 的 MCP 透传序列化器:
        - 在通用 MCP 时间跨度校验 (MCP_MAX_TIME_SPAN_SECONDS) 之上,
          再叠加一层 Profile 专属的更严限制 (APM_PROFILING_MCP_MAX_TIME_SPAN_SECONDS)
        - 兼容微秒 (start/end) 与秒级 (start_time/end_time) 两种时间字段
        - 业务字段不做严格校验, 全部透传给下游 GrafanaQueryProfileResource
          (其内部使用 ProfileQuerySerializer 做完整校验)
    """

    DEFAULT_MAX_TIME_SPAN_SECONDS = 30 * 60

    @classmethod
    def _get_max_time_span_seconds(cls) -> int:
        return getattr(
            settings,
            "APM_PROFILING_MCP_MAX_TIME_SPAN_SECONDS",
            cls.DEFAULT_MAX_TIME_SPAN_SECONDS,
        )

    def to_internal_value(self, data):
        validated = super().to_internal_value(data)

        start = validated.get("start")
        end = validated.get("end")
        if start is not None and end is not None:
            actual_seconds = (int(end) - int(start)) / 1_000_000
        else:
            start_time = validated.get("start_time")
            end_time = validated.get("end_time")
            if start_time is None or end_time is None:
                # 让下游 ProfileQuerySerializer 报缺失时间字段的错误
                return validated
            actual_seconds = int(end_time) - int(start_time)

        max_span_seconds = self._get_max_time_span_seconds()
        if actual_seconds > max_span_seconds:
            raise serializers.ValidationError(
                {
                    "time_span": (
                        f"Profiling 查询时间跨度过大 ({actual_seconds / 60:.1f} 分钟), "
                        f"为避免数据量爆炸/LLM 上下文超限/下游查询超时, "
                        f"请控制在 {max_span_seconds // 60} 分钟内"
                    )
                }
            )
        if actual_seconds <= 0:
            raise serializers.ValidationError({"time_span": "end 必须大于 start"})
        return validated


class GetProfileApplicationServiceResource(Resource):
    """
    Profiling 工作流-1: 获取业务下已有 profile 数据的 应用 + 服务 列表
    返回 {normal: [{app_name, services: [...]}], no_data: [...]}
    """

    RequestSerializer = TimeSpanValidationPassThroughSerializer

    def perform_request(self, validated_request_data):
        return ListApplicationServicesResource().request(**validated_request_data)


class GetProfileTypeResource(Resource):
    """
    Profiling 工作流-2: 获取指定 app+service 的可用 profile data_type
    返回 {data_types: [{key, name, default_agg_method}], last_check_time, last_report_time, ...}
    """

    RequestSerializer = TimeSpanValidationPassThroughSerializer

    def perform_request(self, validated_request_data):
        return QueryServicesDetailResource().request(**validated_request_data)


class GetProfileLabelResource(Resource):
    """
    Profiling 工作流-3: 获取指定 app+service 的 profile label keys (用于 filter_labels 过滤)
    返回 {label_keys: [...]}
    """

    RequestSerializer = TimeSpanValidationPassThroughSerializer

    def perform_request(self, validated_request_data):
        return GrafanaQueryProfileLabelResource().request(**validated_request_data)


class QueryGraphProfileResource(Resource):
    """
    Profiling 工作流-4: 查询 profile 火焰图数据 (返回 grafana flame graph 格式 frame_data)
    时间跨度受 settings.APM_PROFILING_MCP_MAX_TIME_SPAN_SECONDS 限制(默认 30 分钟)
    """

    RequestSerializer = _ProfileQueryGraphSerializer

    def perform_request(self, validated_request_data):
        return GrafanaQueryProfileResource().request(**validated_request_data)


class ProfileExportUnavailable(APIException):
    status_code = 503
    default_detail = "Profiling export download is currently unavailable."
    default_code = "profile_export_unavailable"


class ExportProfilePprofResource(Resource):
    """导出 APM 服务的采样或当前业务上传的 Profile，返回限时下载链接。"""

    DOWNLOAD_TTL_SECONDS = 15 * 60

    class RequestSerializer(ProfileQueryExportSerializer):
        start_time = serializers.IntegerField(min_value=1)
        end_time = serializers.IntegerField(min_value=1)
        start = end = None
        export_format = serializers.HiddenField(default=DEFAULT_EXPORT_FORMAT)
        confirm = serializers.BooleanField()

        def validate(self, attrs):
            attrs = super().validate(attrs)
            if not attrs.pop("confirm"):
                raise serializers.ValidationError({"confirm": "Confirm the pprof export before calling this tool."})
            if attrs["global_query"] and not attrs["profile_id"]:
                raise serializers.ValidationError({"profile_id": "Provide a Profile ID uploaded in the current space."})
            if not attrs["global_query"] and attrs["app_name"].startswith(EBPF_PROFILING_APP_PREFIX):
                raise serializers.ValidationError({"app_name": "Select an APM application with Profiling enabled."})
            duration = attrs["end_time"] - attrs["start_time"]
            limit = min(settings.MCP_MAX_TIME_SPAN_SECONDS, settings.APM_PROFILING_MCP_MAX_TIME_SPAN_SECONDS)
            if not 0 < duration <= limit:
                raise serializers.ValidationError(
                    {"time_span": f"Expected a positive time span of at most {limit} seconds."}
                )
            return attrs

    @staticmethod
    def _redact_storage_request(response, *args, **kwargs):
        # The storage SDK logs a curl command from response.request.
        request = response.request.copy()
        request.headers.pop("Authorization", None)
        request.body = None
        response.request = request

    def perform_request(self, validated_request_data):
        from apm_web.profile.views import EmptyProfileExport, InvalidProfileScope, ProfileQueryViewSet

        try:
            profile = ProfileQueryViewSet.query_export(validated_request_data).content
        except EmptyProfileExport as exc:
            raise serializers.ValidationError({"profile": str(exc)}, code="empty_profile") from exc
        except InvalidProfileScope as exc:
            raise serializers.ValidationError({"profile_id": str(exc)}, code="invalid_profile_scope") from exc

        return self.publish_download(profile)

    @classmethod
    def publish_download(cls, profile):
        """把 gzip 压缩的 pprof 上传到私有制品库并签发限时下载链接；主动采集的结果导出共用这一步"""
        client = ProfilingFileHandler().bk_repo_storage.client
        client.get_client().hooks["response"].append(cls._redact_storage_request)
        if client.get_bucket_metadata().get("public") is not False:
            raise ProfileExportUnavailable("Profiling exports require a private artifact repository.")

        filename = f"profile-{uuid4().hex}.pprof"
        key = f"{PROFILE_MCP_EXPORT_PATH}{filename}"
        client.upload_fileobj(profile, key=key, allow_overwrite=False)
        download_url = client.generate_presigned_url(key=key, expires_in=cls.DOWNLOAD_TTL_SECONDS)

        # The storage client can return an unsigned fallback when the object is missing.
        unsigned_url = safe_join(
            client.endpoint_url, f"generic/temporary/token/download/{client.project}/{client.bucket}/{key}"
        )
        url = urlsplit(download_url)
        if (
            url.scheme not in {"http", "https"}
            or not url.hostname
            or url.username is not None
            or download_url == unsigned_url
        ):
            raise ProfileExportUnavailable()

        return {
            "download_url": download_url,
            "filename": filename,
            "size_bytes": len(profile),
            "expires_in_seconds": cls.DOWNLOAD_TTL_SECONDS,
        }


# -------------------- Profiling 主动采集 MCP 子工作流 -------------------- #

"""
Profiling 主动采集工作流：门面只做面向 Agent 的参数补全与返回裁剪，校验、下发与查询复用 Profiling 页面的主动采集 Resource。

查询:
1. 确认业务已开通并取得默认参数 - GetActiveProfilingConfigResource
2. 查询计划 / 任务历史 / 已采数据 - ListActiveProfilingPlansResource / SearchActiveProfilingExecutionsResource /
   SearchActiveProfilingHostExecutionsResource
3. 查询单次执行详情 - GetActiveProfilingExecutionResource
4. 查询单台主机的采集结果（函数 TopN）- QueryActiveProfilingResultResource

采集:
1. Perf 采集先预览命令行匹配的进程 - PreviewActiveProfilingProcessesResource
2. 立即执行 / 创建计划 - StartActiveProfilingResource / CreateActiveProfilingPlanResource
3. 修改 / 启停 / 删除计划 - UpdateActiveProfilingPlanResource / SwitchActiveProfilingPlanResource /
   DeleteActiveProfilingPlanResource
4. 取消运行中的执行 - CancelActiveProfilingResource

资源归属：计划、执行与目标主机都必须属于请求的业务，校验函数供 Resource 与原生权限校验共用。
"""

# 不小于该值的时间戳按毫秒处理，否则按秒处理后转为毫秒
MILLISECOND_TIMESTAMP_THRESHOLD = 10**12
LIST_DEFAULT_LIMIT = 20
LIST_MAX_LIMIT = 100
RESULT_DEFAULT_LIMIT = 50
RESULT_MAX_LIMIT = 500
# 计划列表按更新时间倒序分页，按 ID 或名称定位计划时逐页查找
TASK_LOOKUP_PAGE_SIZE = 100
# 列表接口返回的前端表头不进入模型上下文
DISPLAY_COLUMN_KEYS = ("columns", "task_columns", "host_columns")
TARGET_NODE_TYPE = "INSTANCE"
# 按 IP 解析目标主机时只需要这些 CMDB 字段
HOST_LOOKUP_FIELDS = ["bk_host_id", "bk_cloud_id", "bk_host_innerip", "bk_host_innerip_v6"]
PLANNED_SCHEDULE_TYPES = ("once_at", "cron")
RESULT_SORT_FIELDS = ("self", "total")

COLLECTION_METHOD_BY_TYPE = {
    collection_type: method
    for method, collection_types in COLLECTION_TYPES_BY_METHOD.items()
    for collection_type in collection_types
}


def to_milliseconds(value):
    return value if value >= MILLISECOND_TIMESTAMP_THRESHOLD else value * 1000


def strip_display_columns(result):
    return {key: value for key, value in result.items() if key not in DISPLAY_COLUMN_KEYS}


@contextmanager
def user_facing_errors():
    """页面接口在 SaaS 本地用 ValueError 报业务错误（如未开通、调用栈超限），转为 400 让 Agent 看到原因"""
    try:
        yield
    except ValueError as error:
        raise ValidationError({"detail": str(error)}) from error


class TimestampField(serializers.IntegerField):
    """秒级或毫秒级时间戳，统一转为主动采集接口使用的毫秒"""

    def __init__(self, **kwargs):
        kwargs.setdefault("min_value", 0)
        super().__init__(**kwargs)

    def to_internal_value(self, data):
        return to_milliseconds(super().to_internal_value(data))


def _split_ips(value):
    return [ip.strip() for ip in value.split(",") if ip.strip()] if value else []


def _inner_ips(bk_host_innerip, bk_host_innerip_v6):
    return _split_ips(bk_host_innerip) + _split_ips(bk_host_innerip_v6)


def _snapshot_ip(bk_host_innerip, bk_host_innerip_v6):
    """执行端按主机 ID 取第一个内网 IPv4（没有再取 IPv6）写入执行快照，查询结果与取消都按它匹配；
    返回给调用方的主机 IP 与它保持一致，调用方才能原样传给后续工具"""
    return (_inner_ips(bk_host_innerip, bk_host_innerip_v6) or [""])[0]


def _hosts_by_inner_ips(bk_biz_id, ips):
    """一次批量查询业务内命中这些内网 IP 的主机，返回 {ip: {bk_host_id: CMDB 原始主机记录}}。
    CMDB 主机接口归一化后只保留第一个内网 IP，多 IP 主机按其他地址命中后看不出命中的是哪个，
    所以这里用归一化之前的原始记录按完整的内网 IP 列表匹配；IPv6 统一转为展开格式比较"""
    wanted = {exploded_ip(ip) for ip in ips}
    rules = []
    for field, values in (
        ("bk_host_innerip", sorted(ip for ip in wanted if not is_v6(ip))),
        ("bk_host_innerip_v6", sorted(ip for ip in wanted if is_v6(ip))),
    ):
        if values:
            rules.append({"field": field, "operator": "in", "value": values})
    params = {
        "bk_biz_id": bk_biz_id,
        "fields": HOST_LOOKUP_FIELDS,
        "host_property_filter": {"condition": "OR", "rules": rules},
    }

    matched = {}
    for record in batch_request(cmdb_client.list_biz_hosts_topo, params):
        host = record["host"]
        for value in _inner_ips(host.get("bk_host_innerip"), host.get("bk_host_innerip_v6")):
            key = exploded_ip(value)
            if key in wanted:
                matched.setdefault(key, {})[host["bk_host_id"]] = host
    return {ip: matched.get(exploded_ip(ip), {}) for ip in ips}


def resolve_target_nodes(bk_biz_id, ips=None, bk_host_ids=None):
    """把 IP 与主机 ID 解析为业务内的目标主机，返回 [{bk_host_id, ip}]，ip 为执行快照使用的主内网 IP；
    查不到或 IP 对应多台主机时报错。

    统一 MCP 入口在查 IAM 前与 Resource 内各校验一次主机归属，两次都在同一个请求里、参数相同；
    解析成功的结果按业务与参数记在本次请求上复用，只查一次 CMDB。失败直接抛出，不记录"""
    ips = list(dict.fromkeys(ips or []))
    bk_host_ids = list(dict.fromkeys(bk_host_ids or []))
    if not ips and not bk_host_ids:
        raise ValidationError({"ips": _("ips 与 bk_host_ids 至少传一个")})

    request = get_request(peaceful=True)
    resolved = getattr(request, "active_profiling_target_nodes", None)
    if request is not None and resolved is None:
        resolved = {}
        request.active_profiling_target_nodes = resolved
    key = (bk_biz_id, tuple(ips), tuple(bk_host_ids))
    if resolved is not None and key in resolved:
        return [dict(node) for node in resolved[key]]

    nodes = _resolve_target_nodes(bk_biz_id, ips, bk_host_ids)
    if resolved is not None:
        resolved[key] = [dict(node) for node in nodes]
    return nodes


def _resolve_target_nodes(bk_biz_id, ips, bk_host_ids):
    nodes = {}
    errors = {}
    if bk_host_ids:
        hosts = {
            host.bk_host_id: host for host in api.cmdb.get_host_by_id(bk_biz_id=bk_biz_id, bk_host_ids=bk_host_ids)
        }
        missing = [str(bk_host_id) for bk_host_id in bk_host_ids if bk_host_id not in hosts]
        if missing:
            errors["bk_host_ids"] = _("以下主机不属于业务 {}：{}").format(bk_biz_id, "、".join(missing))
        for bk_host_id in bk_host_ids:
            if bk_host_id in hosts:
                host = hosts[bk_host_id]
                nodes[bk_host_id] = _snapshot_ip(host.bk_host_innerip, host.bk_host_innerip_v6)

    if ips:
        missing, ambiguous = [], []
        for ip, hosts in _hosts_by_inner_ips(bk_biz_id, ips).items():
            if not hosts:
                missing.append(ip)
            elif len(hosts) > 1:
                # 同一个 IP 命中多台主机，即不同云区域的同 IP 主机
                ambiguous.append(
                    "{}（{}）".format(
                        ip,
                        "、".join(
                            f"bk_host_id={host['bk_host_id']}, bk_cloud_id={host.get('bk_cloud_id', 0)}"
                            for host in hosts.values()
                        ),
                    )
                )
            else:
                host = next(iter(hosts.values()))
                nodes.setdefault(
                    host["bk_host_id"], _snapshot_ip(host.get("bk_host_innerip"), host.get("bk_host_innerip_v6"))
                )
        messages = []
        if missing:
            messages.append(_("以下 IP 不在业务 {} 的主机中：{}").format(bk_biz_id, "、".join(missing)))
        if ambiguous:
            messages.append(_("以下 IP 对应多台主机，请改用 bk_host_ids 指定：{}").format("；".join(ambiguous)))
        if messages:
            errors["ips"] = "；".join(messages)

    if errors:
        raise ValidationError(errors)
    return [{"bk_host_id": bk_host_id, "ip": ip} for bk_host_id, ip in nodes.items()]


def build_target_config(nodes):
    return {"node_type": TARGET_NODE_TYPE, "nodes": [{"bk_host_id": node["bk_host_id"]} for node in nodes]}


def build_process_selector(process_selector):
    """动态采集未指定时，没勾选进程即按命令行动态匹配，勾选了进程即只采这些进程"""
    if process_selector is None:
        return None
    config = dict(process_selector["config"])
    if process_selector["type"] == "command":
        config.setdefault("enable_dynamic_collection", not config.get("host_pids"))
    return {"type": process_selector["type"], "config": config}


def build_collector_config(collection_type, *configs):
    """采集参数以页面表单默认值为底，依次覆盖已有配置与本次传入的部分字段"""
    merged = dict(META_CONFIG["collector_config"][collection_type])
    for config in configs:
        merged.update(config or {})
    return merged


def build_resource_guard_config(*configs):
    merged = dict(META_CONFIG["resource_guard_config"])
    for config in configs:
        merged.update(config or {})
    return merged


def build_planned_schedule(schedule, default_timezone=None):
    """计划调度只保留对应类型的字段，时区未传时沿用原计划或当前时区"""
    result = {
        "type": schedule["type"],
        "timezone": schedule.get("timezone") or default_timezone or timezone.get_current_timezone_name(),
    }
    if schedule["type"] == "once_at":
        result["execute_at"] = schedule["execute_at"]
    else:
        result["cron_expression"] = schedule["cron_expression"]
        for field in ("effective_start_at", "effective_end_at"):
            if field in schedule:
                result[field] = schedule[field]
    return result


def build_execution_key(validated_request_data):
    """执行定位键：立即执行按计划时间定位，不带 task_id；页面接口对立即执行传 task_id 会报错，这里直接丢弃"""
    key = {
        "bk_biz_id": validated_request_data["bk_biz_id"],
        "schedule_type": validated_request_data["schedule_type"],
        "scheduled_at": validated_request_data["scheduled_at"],
    }
    if validated_request_data["schedule_type"] != "immediate":
        if "task_id" not in validated_request_data:
            raise ValidationError({"task_id": _("once_at/cron 执行必须传 task_id")})
        key["task_id"] = validated_request_data["task_id"]
    return key


def find_task(bk_biz_id, task_id=None, name=None):
    """按 ID 或名称定位计划；页面只提供分页列表，逐页查找"""
    page = 1
    while True:
        result = active_collection.ListTasksResource().request(
            bk_biz_id=bk_biz_id, page=page, page_size=TASK_LOOKUP_PAGE_SIZE
        )
        for task in result["data"]:
            if (task_id is not None and task["task_id"] == task_id) or (name is not None and task["name"] == name):
                return task
        if page * TASK_LOOKUP_PAGE_SIZE >= result["total"] or not result["data"]:
            return None
        page += 1


def ensure_active_profiling_plan_belongs_to_biz(bk_biz_id, task_id):
    """计划必须属于请求的业务，返回计划当前的完整配置"""
    task = find_task(bk_biz_id, task_id=task_id)
    if task is None:
        raise ValidationError({"task_id": _("计划 {} 不属于业务 {}").format(task_id, bk_biz_id)})
    return task


def ensure_active_profiling_plan_name_available(bk_biz_id, name, task_id=None):
    """任务名在业务内唯一：重名时后台抛 ValueError，经内层 API 包装后会变成 500，这里先按名称查一次"""
    task = find_task(bk_biz_id, name=name)
    if task is not None and task["task_id"] != task_id:
        raise ValidationError({"name": _("任务名称 {} 已被计划 {} 使用，请换一个名称").format(name, task["task_id"])})


def ensure_active_profiling_enabled(bk_biz_id):
    """业务未开通时后台接口抛 ValueError，经内层 API 包装后会变成 500；
    这里按页面同样的条件先判断（内置 Profiling 数据源已有 DataID），直接提示开通"""
    if not active_collection.ActiveProfilingMetaConfigResource._is_enabled(bk_biz_id):
        raise ValidationError({"bk_biz_id": _("业务 {} 未开通主动 Profiling，请先在页面开通").format(bk_biz_id)})


def ensure_active_profiling_execution_belongs_to_biz(validated_request_data):
    """执行必须属于请求的业务：按定位键在该业务的任务历史中精确查找，返回定位键"""
    ensure_active_profiling_enabled(validated_request_data["bk_biz_id"])
    key = build_execution_key(validated_request_data)
    filters = {"schedule_types": [key["schedule_type"]]}
    if "task_id" in key:
        filters["task_id"] = key["task_id"]
    rows = active_collection.ListExecutionsResource().request(
        bk_biz_id=key["bk_biz_id"],
        start_time=key["scheduled_at"],
        end_time=key["scheduled_at"],
        filters=filters,
        limit=1,
    )["data"]
    if not rows:
        raise ValidationError({"scheduled_at": _("该执行不属于业务 {}").format(key["bk_biz_id"])})
    return key


ACTIVE_PROFILING_TARGET_KINDS = ("active_profiling_plan", "active_profiling_execution", "active_profiling_hosts")


def ensure_active_profiling_target_belongs_to_biz(target_kind, bk_biz_id, context):
    """原生权限在查 IAM 前调用，与 Resource 内的归属校验相同；参数不合法或查询出错都直接抛出，不会放行。
    与其他工具一致，只按业务探测权限、没有提供资源标识时跳过；执行工具时这些标识都是必传参数"""
    if target_kind == "active_profiling_execution":
        if "scheduled_at" in context:
            serializer = ExecutionKeySerializer(data={**context, "bk_biz_id": bk_biz_id})
            serializer.is_valid(raise_exception=True)
            ensure_active_profiling_execution_belongs_to_biz(serializer.validated_data)
        return
    if target_kind == "active_profiling_plan" and "task_id" in context:
        task_id = serializers.IntegerField(min_value=1).run_validation(context["task_id"])
        ensure_active_profiling_plan_belongs_to_biz(bk_biz_id, task_id)
    if context.get("ips") or context.get("bk_host_ids"):
        serializer = TargetHostsSerializerMixin(data=context)
        serializer.is_valid(raise_exception=True)
        resolve_target_nodes(
            bk_biz_id, serializer.validated_data.get("ips"), serializer.validated_data.get("bk_host_ids")
        )


class TargetHostsSerializerMixin(serializers.Serializer):
    ips = serializers.ListField(label="目标 IP", child=serializers.CharField(), required=False)
    bk_host_ids = serializers.ListField(label="目标主机 ID", child=serializers.IntegerField(), required=False)


class ProcessSelectorSerializer(serializers.Serializer):
    """选择器配置原样交给页面接口校验，这里只约束类型"""

    type = serializers.ChoiceField(label="进程选择类型", choices=PROCESS_SELECTOR_TYPE_CHOICES)
    config = serializers.DictField(label="选择器配置")


class PlannedScheduleSerializer(serializers.Serializer):
    type = serializers.ChoiceField(label="调度类型", choices=PLANNED_SCHEDULE_TYPES)
    timezone = serializers.CharField(label="时区", required=False)
    execute_at = TimestampField(label="执行时间", required=False)
    cron_expression = serializers.CharField(label="Cron 表达式", required=False)
    effective_start_at = TimestampField(label="生效开始时间", required=False)
    effective_end_at = TimestampField(label="生效结束时间", required=False)

    def validate(self, attrs):
        if attrs["type"] == "once_at":
            if "execute_at" not in attrs:
                raise serializers.ValidationError(_("once_at 必须传 execute_at"))
            if attrs["execute_at"] <= int(time.time() * 1000):
                raise serializers.ValidationError(_("execute_at 必须晚于当前时间"))
        elif "cron_expression" not in attrs:
            raise serializers.ValidationError(_("cron 必须传 cron_expression"))
        return attrs


class CollectionConfigSerializerMixin(TargetHostsSerializerMixin):
    process_selector = ProcessSelectorSerializer(label="进程选择器", required=False)
    collector_config = serializers.DictField(label="采集参数", required=False)
    resource_guard_config = serializers.DictField(label="资源保护参数", required=False)


class ExecutionKeySerializer(serializers.Serializer):
    bk_biz_id = serializers.IntegerField(label="业务 ID")
    schedule_type = serializers.ChoiceField(label="执行方式", choices=SCHEDULE_TYPE_CHOICES)
    scheduled_at = serializers.IntegerField(label="执行计划时间")
    task_id = serializers.IntegerField(label="任务 ID", required=False)

    def validate_scheduled_at(self, value):
        # 执行定位键必须原样使用毫秒值，秒级值换算后也可能对不上同一毫秒内的执行
        if value < MILLISECOND_TIMESTAMP_THRESHOLD:
            raise serializers.ValidationError(_("scheduled_at 是毫秒执行定位键，请原样传前序工具返回的值"))
        return value


class TaskKeySerializer(serializers.Serializer):
    bk_biz_id = serializers.IntegerField(label="业务 ID")
    task_id = serializers.IntegerField(label="任务 ID")


class EventListSerializer(EventListRequestSerializer):
    """复用页面的筛选与时间范围校验，只让时间同时接受秒与毫秒，并限制每页数量"""

    start_time = TimestampField(label="查询开始时间")
    end_time = TimestampField(label="查询结束时间")
    limit = serializers.IntegerField(
        label="每页数量", min_value=1, max_value=LIST_MAX_LIMIT, default=LIST_DEFAULT_LIMIT
    )

    def validate(self, attrs):
        attrs = super().validate(attrs)
        # limit 只限制返回行数，底层仍按整个时间窗查询和计数，与其他 MCP 查询共用跨度上限
        max_span_seconds = settings.MCP_MAX_TIME_SPAN_SECONDS
        if attrs["end_time"] - attrs["start_time"] > max_span_seconds * 1000:
            raise serializers.ValidationError(
                {
                    "time_span": _("查询时间跨度不能超过 {} 秒（{} 小时），请缩短时间范围").format(
                        max_span_seconds, max_span_seconds // 3600
                    )
                }
            )
        return attrs


# -------------------- 鉴权 -------------------- #


class ActiveProfilingMCPMixin:
    """与拨测、指标采集 MCP 一致：Resource 自身校验网关用户、租户与业务，
    未经 MCP 权限链放行（legacy / native）时按业务检查本工具的 MCP 动作；写操作要求用户确认"""

    mcp_action_id = ActionEnum.USING_APM_MCP.id
    requires_confirmation = False
    # 与页面一致，未开通时只能查看开通状态与计划列表
    requires_enabled = True

    def validate_request_data(self, request_data):
        bk_biz_id = serializers.IntegerField().run_validation(request_data.get("bk_biz_id"))
        if not bk_biz_id:
            raise ValidationError({"bk_biz_id": "A concrete business is required."})
        request = get_request(peaceful=True)
        if not self.requires_confirmation and is_attested_inline_session_request(request):
            user = authenticated_session_user(request, bk_biz_id)
        else:
            user = _principal(request, bk_biz_id)
        if getattr(request, "mcp_permission_source", "none") not in {"legacy", "native"}:
            permission = Permission(user.username, bk_tenant_id=user.tenant_id)
            permission.skip_check = False
            permission.is_allowed_by_biz(bk_biz_id, self.mcp_action_id, raise_exception=True)
        if self.requires_confirmation and request_data.get("confirm") is not True:
            raise ValidationError({"confirm": _("用户确认后必须传 true")})
        if self.requires_enabled:
            ensure_active_profiling_enabled(bk_biz_id)
        return super().validate_request_data(request_data)


class ActiveProfilingCollectMCPMixin(ActiveProfilingMCPMixin):
    """会在主机上执行作业或下发计划的写操作，使用独立的管理权限"""

    mcp_action_id = ActionEnum.USING_PROFILING_COLLECT_MCP.id
    requires_confirmation = True


def validate_page_request(serializer_class, payload):
    """在 MCP 边界先用页面序列化器校验：页面 Resource 校验失败会被包装成 500，这里按 400 返回字段原因"""
    serializer_class(data=payload).is_valid(raise_exception=True)


# -------------------- 查询 -------------------- #


class GetActiveProfilingConfigResource(ActiveProfilingMCPMixin, Resource):
    """业务是否已开通主动采集，以及表单默认参数与枚举"""

    requires_enabled = False

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务 ID")

    def perform_request(self, validated_request_data):
        return active_collection.ActiveProfilingMetaConfigResource().request(**validated_request_data)


class ListActiveProfilingPlansResource(ActiveProfilingMCPMixin, Resource):
    """指定时间 / 周期计划列表，含完整采集配置"""

    requires_enabled = False

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务 ID")
        page = serializers.IntegerField(label="页码", min_value=1, default=1)
        page_size = serializers.IntegerField(
            label="每页数量", min_value=1, max_value=LIST_MAX_LIMIT, default=LIST_DEFAULT_LIMIT
        )

    def perform_request(self, validated_request_data):
        return strip_display_columns(active_collection.ListTasksResource().request(**validated_request_data))


class _EventListResource(ActiveProfilingMCPMixin, Resource):
    RequestSerializer = EventListSerializer
    web_resource_class = None

    def perform_request(self, validated_request_data):
        result = self.web_resource_class().request(**validated_request_data)
        data, total = result["data"], result.get("total")
        offset, limit = validated_request_data["offset"], validated_request_data["limit"]
        return {
            "items": data,
            "offset": offset,
            "limit": limit,
            "total": total,
            # 有总数时按总数判断；总数未知时取满一页说明可能还有下一页
            "has_more": offset + len(data) < total if total is not None else len(data) >= limit,
        }


class SearchActiveProfilingExecutionsResource(_EventListResource):
    """任务历史：一次执行一行，按计划时间倒序"""

    web_resource_class = active_collection.ListExecutionsResource


class SearchActiveProfilingHostExecutionsResource(_EventListResource):
    """已采数据：一台主机的一次执行一行，按计划时间倒序"""

    web_resource_class = active_collection.QueryHostsResource


class GetActiveProfilingExecutionResource(ActiveProfilingMCPMixin, Resource):
    """单次执行详情及全部主机的状态、失败原因"""

    RequestSerializer = ExecutionKeySerializer

    def perform_request(self, validated_request_data):
        execution_key = ensure_active_profiling_execution_belongs_to_biz(validated_request_data)
        return strip_display_columns(active_collection.ExecutionDetailResource().request(**execution_key))


class ResultLocatorSerializer(ExecutionKeySerializer):
    """单次采集结果的定位参数：执行定位键加该次执行中的一台主机，采样类型不传时取第一个可用类型"""

    bk_host_id = serializers.IntegerField(label="主机 ID", required=False)
    ip = serializers.CharField(label="主机 IP", required=False)
    data_type = serializers.CharField(label="采样类型", required=False)
    # 多进程用一次 perf 合并采集，样本带 pid 标签；不传时合并全部进程
    pid = serializers.IntegerField(label="进程 PID", min_value=1, required=False)

    def validate(self, attrs):
        if "bk_host_id" not in attrs and not attrs.get("ip"):
            raise serializers.ValidationError(_("bk_host_id 与 ip 至少传一个"))
        return attrs


def _find_result_host(hosts, validated_request_data):
    if "bk_host_id" in validated_request_data:
        matched = [host for host in hosts if host["bk_host_id"] == validated_request_data["bk_host_id"]]
    else:
        matched = [host for host in hosts if host["ip"] == validated_request_data["ip"]]
    if not matched:
        if "bk_host_id" in validated_request_data:
            raise ValidationError({"detail": _("该主机不属于该次执行")})
        raise ValidationError(
            {
                "ip": _(
                    "该 IP 不在该次执行中；执行按主机的主内网 IP 记录，"
                    "请使用 get_active_profiling_execution 返回的 ip，或改用 bk_host_id"
                )
            }
        )
    if len(matched) > 1:
        raise ValidationError({"ip": _("该 IP 在该次执行中对应多台主机，请改用 bk_host_id")})
    return matched[0]


def locate_active_profiling_result(validated_request_data):
    """校验执行归属后定位单台主机的一次采集，返回 (主机摘要, 页面结果接口的定位参数, 本次采集包含的采样类型)；
    起止时间由服务端从主机执行行取，主机必须已结束采集"""
    execution_key = ensure_active_profiling_execution_belongs_to_biz(validated_request_data)
    detail = active_collection.ExecutionDetailResource().request(**execution_key)
    host = _find_result_host(detail["hosts"], validated_request_data)
    if host["started_at"] is None or host["finished_at"] is None:
        raise ValidationError(
            {"detail": _("该主机采集尚未结束（状态：{}），请结束后再查询结果").format(host["status"])}
        )

    result_key = {
        "bk_biz_id": execution_key["bk_biz_id"],
        "scheduled_at": execution_key["scheduled_at"],
        "bk_host_id": host["bk_host_id"],
        "started_at": host["started_at"],
        "finished_at": host["finished_at"],
    }
    if "task_id" in execution_key:
        result_key["task_id"] = execution_key["task_id"]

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
        # 本次采集到的进程，传 pid 可只看其中一个进程
        "processes": processes,
    }
    with user_facing_errors():
        data_types = [
            item["key"] for item in active_collection.QueryResultDataTypesResource().request(**result_key)["data_types"]
        ]
    return summary, result_key, data_types


def select_data_type(data_types, requested):
    data_type = requested or data_types[0]
    if data_type not in data_types:
        raise ValidationError({"data_type": _("该次采集没有 {}，可选：{}").format(data_type, "、".join(data_types))})
    return data_type


class QueryActiveProfilingResultResource(ActiveProfilingMCPMixin, Resource):
    """单台主机一次采集的函数 TopN：取数复用页面结果接口的表格视图，按 self 或 total 排序截断"""

    class RequestSerializer(ResultLocatorSerializer):
        sort_by = serializers.ChoiceField(label="排序字段", choices=RESULT_SORT_FIELDS, default="self")
        limit = serializers.IntegerField(
            label="返回函数数", min_value=1, max_value=RESULT_MAX_LIMIT, default=RESULT_DEFAULT_LIMIT
        )

    def perform_request(self, validated_request_data):
        summary, result_key, data_types = locate_active_profiling_result(validated_request_data)
        if not data_types:
            # 成功结束后数据还在解析入库时状态为 parsing，稍后再查
            return {"host": summary, "data_types": [], "items": []}

        data_type = select_data_type(data_types, validated_request_data.get("data_type"))
        with user_facing_errors():
            result = active_collection.QueryResultsResource().request(
                **result_key, data_type=data_type, diagram_types=["table"]
            )
        response = {
            "host": summary,
            "data_types": data_types,
            "data_type": data_type,
            "unit": result.get("unit", ""),
            **self._top_n(result.get("table_data"), validated_request_data["sort_by"], validated_request_data["limit"]),
        }
        if "pid" in result_key:
            response["pid"] = result_key["pid"]
        return response

    @staticmethod
    def _top_n(table_data, sort_by, limit):
        """去掉表格的 total 汇总行，按 sort_by 倒序取前 limit 个函数并补上占比"""
        if not table_data:
            return {"total": 0, "sort_by": sort_by, "function_count": 0, "truncated": False, "items": []}

        total = table_data["total"]
        functions = sorted(
            (item for item in table_data["items"] if item["id"] != "total"),
            key=lambda item: item[sort_by],
            reverse=True,
        )

        def percent(value):
            return round(value * 100 / total, 2) if total else 0

        items = []
        for item in functions[:limit]:
            row = {"name": item["name"]}
            # 同名函数可能来自不同文件，id 与 name 不同时一并返回用于区分
            if item["id"] != item["name"]:
                row["id"] = item["id"]
            row["self"] = item["self"]
            row["self_percent"] = percent(item["self"])
            row["total"] = item["total"]
            row["total_percent"] = percent(item["total"])
            items.append(row)
        return {
            "total": total,
            "sort_by": sort_by,
            "function_count": len(functions),
            "truncated": len(functions) > limit,
            "items": items,
        }


class ExportActiveProfilingResultResource(ActiveProfilingMCPMixin, Resource):
    """导出单台主机一次采集的 pprof：样本定位与打包复用页面的结果导出，
    上传私有制品库与签发限时下载链接复用持续 Profiling 的 pprof 导出"""

    class RequestSerializer(ResultLocatorSerializer):
        confirm = serializers.BooleanField(label="用户确认导出")

        def validate(self, attrs):
            attrs = super().validate(attrs)
            if not attrs.pop("confirm"):
                raise serializers.ValidationError({"confirm": "Confirm the pprof export before calling this tool."})
            return attrs

    def perform_request(self, validated_request_data):
        from apm_web.profile.views import EmptyProfileExport

        summary, result_key, data_types = locate_active_profiling_result(validated_request_data)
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
        }
        if "pid" in result_key:
            response["pid"] = result_key["pid"]
        return response


# -------------------- 采集 -------------------- #


class PreviewActiveProfilingProcessesResource(ActiveProfilingCollectMCPMixin, Resource):
    """通过作业平台在目标主机上执行匹配脚本，预览进程选择器命中的进程"""

    class RequestSerializer(TargetHostsSerializerMixin):
        bk_biz_id = serializers.IntegerField(label="业务 ID")
        process_selector = ProcessSelectorSerializer(label="进程选择器")

    def perform_request(self, validated_request_data):
        bk_biz_id = validated_request_data["bk_biz_id"]
        nodes = resolve_target_nodes(
            bk_biz_id, validated_request_data.get("ips"), validated_request_data.get("bk_host_ids")
        )
        if len(nodes) > PROCESS_PREVIEW_MAX_HOSTS:
            raise ValidationError({"ips": _("预览主机数不能超过 {} 台").format(PROCESS_PREVIEW_MAX_HOSTS)})
        payload = {
            "bk_biz_id": bk_biz_id,
            "target_config": build_target_config(nodes),
            "process_selector": validated_request_data["process_selector"],
        }
        validate_page_request(ProcessPreviewRequestSerializer, payload)
        with user_facing_errors():
            result = active_collection.PreviewProcessesResource().request(**payload)
        return {"processes": result["data"]}


class _TaskSubmitResource(ActiveProfilingCollectMCPMixin, Resource):
    @staticmethod
    def build_payload(validated_request_data, nodes, schedule, name):
        collection_type = validated_request_data["collection_type"]
        collection_method = COLLECTION_METHOD_BY_TYPE[collection_type]
        payload = {
            "bk_biz_id": validated_request_data["bk_biz_id"],
            "name": name,
            "collection_method": collection_method,
            "collection_type": collection_type,
            "target_config": build_target_config(nodes),
            "schedule": schedule,
            "collector_config": build_collector_config(collection_type, validated_request_data.get("collector_config")),
            "resource_guard_config": build_resource_guard_config(validated_request_data.get("resource_guard_config")),
        }
        # Golang 不传进程选择器，Perf 未传时交给页面接口报错
        if collection_method != "golang" and "process_selector" in validated_request_data:
            payload["process_selector"] = build_process_selector(validated_request_data["process_selector"])
        return payload

    @staticmethod
    def resolve_nodes(validated_request_data):
        return resolve_target_nodes(
            validated_request_data["bk_biz_id"],
            validated_request_data.get("ips"),
            validated_request_data.get("bk_host_ids"),
        )


class StartActiveProfilingResource(_TaskSubmitResource):
    """立即执行一次采集：执行时间取当前时间，返回执行定位键供后续查询进度、结果与取消"""

    class RequestSerializer(CollectionConfigSerializerMixin):
        bk_biz_id = serializers.IntegerField(label="业务 ID")
        name = serializers.CharField(label="任务名称", max_length=128, required=False)
        collection_type = serializers.ChoiceField(label="采集类型", choices=COLLECTION_TYPE_CHOICES)

    def perform_request(self, validated_request_data):
        nodes = self.resolve_nodes(validated_request_data)
        scheduled_at = int(time.time() * 1000)
        name = validated_request_data.get("name") or "{}_{}".format(
            validated_request_data["collection_type"],
            datetime.now(timezone.get_current_timezone()).strftime("%Y%m%d%H%M%S"),
        )
        schedule = {"type": "immediate", "timezone": timezone.get_current_timezone_name(), "execute_at": scheduled_at}
        payload = self.build_payload(validated_request_data, nodes, schedule, name)
        validate_page_request(TaskSubmitRequestSerializer, payload)
        with user_facing_errors():
            active_collection.SubmitTaskResource().request(**payload)
        return {
            "schedule_type": "immediate",
            "scheduled_at": scheduled_at,
            "name": name,
            "collection_type": payload["collection_type"],
            "collector_config": payload["collector_config"],
            "hosts": nodes,
        }


class CreateActiveProfilingPlanResource(_TaskSubmitResource):
    """创建指定时间或周期计划，由节点管理异步下发到目标主机"""

    class RequestSerializer(CollectionConfigSerializerMixin):
        bk_biz_id = serializers.IntegerField(label="业务 ID")
        name = serializers.CharField(label="任务名称", max_length=128)
        collection_type = serializers.ChoiceField(label="采集类型", choices=COLLECTION_TYPE_CHOICES)
        schedule = PlannedScheduleSerializer(label="调度配置")

    def perform_request(self, validated_request_data):
        nodes = self.resolve_nodes(validated_request_data)
        ensure_active_profiling_plan_name_available(validated_request_data["bk_biz_id"], validated_request_data["name"])
        payload = self.build_payload(
            validated_request_data,
            nodes,
            build_planned_schedule(validated_request_data["schedule"]),
            validated_request_data["name"],
        )
        validate_page_request(PlannedTaskSubmitRequestSerializer, payload)
        with user_facing_errors():
            active_collection.SubmitTaskResource().request(**payload)
        # 提交接口不返回计划 ID，任务名在业务内唯一，按名称回查；
        # 计划此时已创建，回查失败也按提交成功返回，避免调用方误以为失败而重试，撞上任务重名
        try:
            task = find_task(payload["bk_biz_id"], name=payload["name"])
        except Exception:  # pylint: disable=broad-except
            logger.exception(
                "[ActiveProfilingMCP] lookup created plan failed, bk_biz_id->[%s], name->[%s]",
                payload["bk_biz_id"],
                payload["name"],
            )
            task = None
        result = {
            "task_id": task["task_id"] if task else None,
            "deployment_status": task["deployment_status"] if task else None,
            **{key: value for key, value in payload.items() if key != "bk_biz_id"},
            "hosts": nodes,
        }
        if task is None:
            result["message"] = _(
                "计划已提交，但未能回查到计划 ID，请用 list_active_profiling_plans 按名称查询，不要重复创建"
            )
        return result


class UpdateActiveProfilingPlanResource(ActiveProfilingCollectMCPMixin, Resource):
    """修改计划：未传的字段沿用原计划，采集参数与资源保护参数按字段覆盖"""

    class RequestSerializer(CollectionConfigSerializerMixin, TaskKeySerializer):
        name = serializers.CharField(label="任务名称", max_length=128, required=False)
        collection_type = serializers.ChoiceField(label="采集类型", choices=COLLECTION_TYPE_CHOICES, required=False)
        schedule = PlannedScheduleSerializer(label="调度配置", required=False)

    def perform_request(self, validated_request_data):
        bk_biz_id = validated_request_data["bk_biz_id"]
        task = ensure_active_profiling_plan_belongs_to_biz(bk_biz_id, validated_request_data["task_id"])
        if validated_request_data.get("name", task["name"]) != task["name"]:
            ensure_active_profiling_plan_name_available(bk_biz_id, validated_request_data["name"], task["task_id"])

        collection_type = validated_request_data.get("collection_type", task["collection_type"])
        collection_method = COLLECTION_METHOD_BY_TYPE[collection_type]
        # 换了采集类型时原采集参数的字段不再适用，以新类型的默认值为底
        current_collector_config = task["collector_config"] if collection_type == task["collection_type"] else {}
        if "ips" in validated_request_data or "bk_host_ids" in validated_request_data:
            target_config = build_target_config(
                resolve_target_nodes(
                    bk_biz_id, validated_request_data.get("ips"), validated_request_data.get("bk_host_ids")
                )
            )
        else:
            target_config = task["target_config"]
        if "schedule" in validated_request_data:
            schedule = build_planned_schedule(validated_request_data["schedule"], task["schedule"].get("timezone"))
        else:
            schedule = task["schedule"]

        payload = {
            "bk_biz_id": bk_biz_id,
            "task_id": task["task_id"],
            "name": validated_request_data.get("name", task["name"]),
            "collection_method": collection_method,
            "collection_type": collection_type,
            "target_config": target_config,
            "schedule": schedule,
            "collector_config": build_collector_config(
                collection_type, current_collector_config, validated_request_data.get("collector_config")
            ),
            "resource_guard_config": build_resource_guard_config(
                task["resource_guard_config"], validated_request_data.get("resource_guard_config")
            ),
        }
        if collection_method != "golang":
            if "process_selector" in validated_request_data:
                payload["process_selector"] = build_process_selector(validated_request_data["process_selector"])
            elif task["process_selector"]:
                payload["process_selector"] = task["process_selector"]

        validate_page_request(TaskEditRequestSerializer, payload)
        with user_facing_errors():
            active_collection.EditTaskResource().request(**payload)
        return {key: value for key, value in payload.items() if key != "bk_biz_id"}


class SwitchActiveProfilingPlanResource(ActiveProfilingCollectMCPMixin, Resource):
    """启用或停用计划"""

    class RequestSerializer(TaskKeySerializer):
        enabled = serializers.BooleanField(label="是否启用")

    def perform_request(self, validated_request_data):
        ensure_active_profiling_plan_belongs_to_biz(
            validated_request_data["bk_biz_id"], validated_request_data["task_id"]
        )
        # 启用时有主机要手动升级 bkmonitorbeat 会报 ValueError
        with user_facing_errors():
            active_collection.SwitchTaskResource().request(**validated_request_data)
        return {"task_id": validated_request_data["task_id"], "enabled": validated_request_data["enabled"]}


class DeleteActiveProfilingPlanResource(ActiveProfilingCollectMCPMixin, Resource):
    """删除计划，删除前必须先停用"""

    RequestSerializer = TaskKeySerializer

    def perform_request(self, validated_request_data):
        task = ensure_active_profiling_plan_belongs_to_biz(
            validated_request_data["bk_biz_id"], validated_request_data["task_id"]
        )
        # 后台对启用中的计划抛 ValueError，经内层 API 包装后会变成 500，这里先按计划状态提示
        if task.get("task_status") == ACTIVE_PROFILING_TASK_STATUS_BY_ENABLED[True]:
            raise ValidationError(
                {
                    "task_id": _(
                        "计划 {} 仍在启用，删除前请先用 switch_active_profiling_plan(enabled=false) 停用"
                    ).format(task["task_id"])
                }
            )
        active_collection.DeleteTaskResource().request(**validated_request_data)
        return {"task_id": validated_request_data["task_id"], "deleted": True}


class CancelActiveProfilingResource(ActiveProfilingCollectMCPMixin, Resource):
    """取消执行：未指定主机时取消全部运行中的主机，已结束的主机跳过"""

    class RequestSerializer(TargetHostsSerializerMixin, ExecutionKeySerializer):
        pass

    def perform_request(self, validated_request_data):
        execution_key = ensure_active_profiling_execution_belongs_to_biz(validated_request_data)
        hosts = active_collection.ExecutionDetailResource().request(**execution_key)["hosts"]

        if "ips" in validated_request_data or "bk_host_ids" in validated_request_data:
            requested = self._select_hosts(
                hosts, validated_request_data.get("ips") or [], validated_request_data.get("bk_host_ids") or []
            )
        else:
            # 两个筛选都不传才取消全部主机
            requested = hosts

        running = [
            {"bk_host_id": host["bk_host_id"], "ip": host["ip"]} for host in requested if host["status"] == "running"
        ]
        skipped = [
            {"bk_host_id": host["bk_host_id"], "ip": host["ip"], "status": host["status"]}
            for host in requested
            if host["status"] != "running"
        ]
        if running:
            active_collection.CancelExecutionResource().request(**execution_key, hosts=running)
        return {"cancelled_hosts": running, "skipped_hosts": skipped}

    @staticmethod
    def _select_hosts(hosts, ips, bk_host_ids):
        """按 IP 与主机 ID 选出该次执行中的主机：显式空筛选与有歧义的 IP 都报错，避免扩大取消范围"""
        ips, bk_host_ids = list(dict.fromkeys(ips)), list(dict.fromkeys(bk_host_ids))
        if not ips and not bk_host_ids:
            raise ValidationError({"ips": _("ips 与 bk_host_ids 不能都为空；取消全部运行中的主机时两者都不传")})
        selected, outside, outside_ips, ambiguous = {}, [], [], []
        for ip in ips:
            matched = [host for host in hosts if host["ip"] == ip]
            if not matched:
                outside_ips.append(ip)
            elif len(matched) > 1:
                ambiguous.append(
                    "{}（{}）".format(ip, "、".join(f"bk_host_id={host['bk_host_id']}" for host in matched))
                )
            else:
                selected[matched[0]["bk_host_id"]] = matched[0]
        hosts_by_id = {host["bk_host_id"]: host for host in hosts}
        for bk_host_id in bk_host_ids:
            if bk_host_id in hosts_by_id:
                selected[bk_host_id] = hosts_by_id[bk_host_id]
            else:
                outside.append(str(bk_host_id))
        errors = {}
        if outside:
            errors["detail"] = _("以下主机不属于该次执行：{}").format("、".join(outside))
        if outside_ips:
            errors["ips"] = _(
                "以下 IP 不在该次执行中：{}；执行按主机的主内网 IP 记录，"
                "请使用 get_active_profiling_execution 返回的 ip，或改用 bk_host_ids"
            ).format("、".join(outside_ips))
        if ambiguous:
            message = _("以下 IP 在该次执行中对应多台主机，请改用 bk_host_ids 指定：{}").format("；".join(ambiguous))
            errors["ips"] = "；".join(filter(None, [errors.get("ips"), message]))
        if errors:
            raise ValidationError(errors)
        return list(selected.values())


class UpdateActiveProfilingExecutionNameResource(ActiveProfilingCollectMCPMixin, Resource):
    """修改单次执行的任务名：只改执行行上的任务名快照，计划本身的名字不变，允许重复"""

    class RequestSerializer(ExecutionKeySerializer):
        task_name = serializers.CharField(label="任务名称", max_length=128)

    def perform_request(self, validated_request_data):
        execution_key = ensure_active_profiling_execution_belongs_to_biz(validated_request_data)
        active_collection.RenameExecutionResource().request(
            **execution_key, task_name=validated_request_data["task_name"]
        )
        return {
            **{key: value for key, value in execution_key.items() if key != "bk_biz_id"},
            "task_name": validated_request_data["task_name"],
        }
