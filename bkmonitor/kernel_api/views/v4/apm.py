from apm_web.llm.views import LLMViewSet as _LLMViewSet
from apm_web.meta.views import ApplicationViewSet
from apm_web.service.views import ServiceViewSet
from apm_web.trace.views import TraceQueryViewSet
from apm_web.event.views import EventViewSet
from apm_web.metric.views import MetricViewSet
from apm_web.profile.views import ProfileQueryViewSet
from core.drf_resource.viewsets import ResourceRoute, ResourceViewSet
from kernel_api.resource.apm import (
    ExportActiveProfilingResultResource,
    ExportProfilePprofResource,
    CancelActiveProfilingResource,
    CreateActiveProfilingPlanResource,
    DeleteActiveProfilingPlanResource,
    GetActiveProfilingConfigResource,
    GetActiveProfilingExecutionResource,
    GetApmSearchFiltersResource,
    GetProfileApplicationServiceResource,
    GetProfileLabelResource,
    GetProfileTypeResource,
    ListActiveProfilingPlansResource,
    ListApmApplicationResource,
    ListApmSpanResource,
    PreviewActiveProfilingProcessesResource,
    QueryActiveProfilingResultResource,
    QueryApmSpanDetailResource,
    QueryApmTraceDetailResource,
    QueryGraphProfileResource,
    SearchActiveProfilingExecutionsResource,
    SearchActiveProfilingHostExecutionsResource,
    StartActiveProfilingResource,
    SwitchActiveProfilingPlanResource,
    UpdateActiveProfilingExecutionNameResource,
    UpdateActiveProfilingPlanResource,
)
from kernel_api.resource.apm_active_profiling import (
    ExportActiveProfilingAppResource,
    QueryActiveProfilingAppResource,
    StartActiveProfilingAppResource,
)
from kernel_api.resource.apm_active_profiling_plan import (
    CreateActiveProfilingPlanAppResource,
    DeleteActiveProfilingPlanAppResource,
    GetActiveProfilingConfigAppResource,
    ListActiveProfilingExecutionsAppResource,
    ListActiveProfilingPlansAppResource,
    SwitchActiveProfilingPlanAppResource,
    UpdateActiveProfilingPlanAppResource,
)


class ApmProfileQueryWebViewSet(ProfileQueryViewSet):
    """
    APM Profile 相关 API
    """


class ApmLLMWebViewSet(_LLMViewSet):
    """APM LLM 相关 API"""


class ApmMetricWebViewSet(MetricViewSet):
    """
    APM 指标相关 API
    """


class ApmEventWebViewSet(EventViewSet):
    """
    APM 事件相关 API
    """


class ApplicationWebViewSet(ApplicationViewSet):
    """
    应用相关API
    """


class TraceQueryWebViewSet(TraceQueryViewSet):
    """
    trace 检索相关API
    """


class ServiceWebViewSet(ServiceViewSet):
    """
    应用下服务相关API
    """


class ApmMcpViewSet(ResourceViewSet):
    """
    APM MCP 相关API
    """

    resource_routes = [
        ResourceRoute("GET", ListApmApplicationResource, endpoint="list_apm_application"),
        ResourceRoute("GET", GetApmSearchFiltersResource, endpoint="get_apm_search_filters"),
        ResourceRoute("POST", ListApmSpanResource, endpoint="list_apm_span"),
        ResourceRoute("POST", QueryApmTraceDetailResource, endpoint="query_apm_trace_detail"),
        ResourceRoute("POST", QueryApmSpanDetailResource, endpoint="query_apm_span_detail"),
        # ---- Profiling 子工作流 ----
        ResourceRoute("POST", GetProfileApplicationServiceResource, endpoint="get_profile_application_service"),
        ResourceRoute("POST", GetProfileTypeResource, endpoint="get_profile_type"),
        ResourceRoute("POST", GetProfileLabelResource, endpoint="get_profile_label"),
        ResourceRoute("POST", QueryGraphProfileResource, endpoint="query_graph_profile"),
        ResourceRoute("POST", ExportProfilePprofResource, endpoint="export_profile_pprof"),
        # ---- Profiling 主动采集子工作流：端点名与 MCP 工具名一致 ----
        ResourceRoute("POST", GetActiveProfilingConfigResource, endpoint="get_active_profiling_config"),
        ResourceRoute("POST", ListActiveProfilingPlansResource, endpoint="list_active_profiling_plans"),
        ResourceRoute("POST", SearchActiveProfilingExecutionsResource, endpoint="search_active_profiling_executions"),
        ResourceRoute(
            "POST", SearchActiveProfilingHostExecutionsResource, endpoint="search_active_profiling_host_executions"
        ),
        ResourceRoute("POST", GetActiveProfilingExecutionResource, endpoint="get_active_profiling_execution"),
        ResourceRoute("POST", QueryActiveProfilingResultResource, endpoint="query_active_profiling_result"),
        ResourceRoute("POST", ExportActiveProfilingResultResource, endpoint="export_active_profiling_result"),
        ResourceRoute("POST", PreviewActiveProfilingProcessesResource, endpoint="preview_active_profiling_processes"),
        ResourceRoute("POST", StartActiveProfilingResource, endpoint="start_active_profiling"),
        ResourceRoute("POST", CreateActiveProfilingPlanResource, endpoint="create_active_profiling_plan"),
        ResourceRoute("POST", UpdateActiveProfilingPlanResource, endpoint="update_active_profiling_plan"),
        ResourceRoute("POST", SwitchActiveProfilingPlanResource, endpoint="switch_active_profiling_plan"),
        ResourceRoute("POST", DeleteActiveProfilingPlanResource, endpoint="delete_active_profiling_plan"),
        ResourceRoute("POST", CancelActiveProfilingResource, endpoint="cancel_active_profiling"),
        ResourceRoute(
            "POST", UpdateActiveProfilingExecutionNameResource, endpoint="update_active_profiling_execution_name"
        ),
    ]


class ApmActiveProfilingViewSet(ResourceViewSet):
    """
    主动 Profiling 外部应用态 API，供流水线等外部系统调用
    """

    resource_routes = [
        ResourceRoute("POST", StartActiveProfilingAppResource, endpoint="start"),
        ResourceRoute("POST", QueryActiveProfilingAppResource, endpoint="query_result"),
        ResourceRoute("POST", ExportActiveProfilingAppResource, endpoint="export_result"),
        ResourceRoute("POST", GetActiveProfilingConfigAppResource, endpoint="get_config"),
        ResourceRoute("POST", CreateActiveProfilingPlanAppResource, endpoint="create_plan"),
        ResourceRoute("POST", ListActiveProfilingPlansAppResource, endpoint="list_plans"),
        ResourceRoute("POST", UpdateActiveProfilingPlanAppResource, endpoint="update_plan"),
        ResourceRoute("POST", SwitchActiveProfilingPlanAppResource, endpoint="switch_plan"),
        ResourceRoute("POST", DeleteActiveProfilingPlanAppResource, endpoint="delete_plan"),
        ResourceRoute("POST", ListActiveProfilingExecutionsAppResource, endpoint="list_executions"),
    ]


class UserApmActiveProfilingViewSet(ResourceViewSet):
    """
    主动 Profiling 外部用户态 API，参数与返回同应用态；网关验证用户身份，按该用户校验业务访问权限
    """

    resource_routes = ApmActiveProfilingViewSet.resource_routes
