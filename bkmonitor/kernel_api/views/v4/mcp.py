"""User MCP read endpoints; application APIs retain their original backend URLs."""

from apm_web.llm.resources import CalculateByRangeResource as LLMCalculateByRangeResource
from apm_web.llm.resources import ListFlowsResource as LLMListFlowsResource
from apm_web.llm.resources import ListSpansResource as LLMListSpansResource
from apm_web.llm.resources import ListTracesResource as LLMListTracesResource
from apm_web.metric.resources import CalculateByRangeResource
from apm_web.service.resources import ServiceListResource

from core.drf_resource import resource
from core.drf_resource.viewsets import ResourceRoute, ResourceViewSet
from kernel_api.resource.dashboard_variable import GetDashboardVariableValueResource
from metadata.resources import GetTimeSeriesMetricsResource, ListSpacesResource
from monitor_web.grafana.resources.manage import GetDashboardDetail, GetDirectoryTree


class MCPViewSet(ResourceViewSet):
    # AuthenticationMiddleware resolves these routes through the same YAML tool
    # catalog as Unified MCP and executes its user/resource permission checks.
    resource_routes = [
        ResourceRoute("GET", resource.alert.alert_detail, endpoint="get_alert_info"),
        ResourceRoute("GET", GetTimeSeriesMetricsResource, endpoint="list_time_series_metrics"),
        ResourceRoute("GET", ListSpacesResource, endpoint="search_spaces"),
        ResourceRoute("GET", GetDirectoryTree, endpoint="get_dashboard_tree_list"),
        ResourceRoute("GET", GetDashboardDetail, endpoint="get_dashboard_detail_by_uid"),
        ResourceRoute("POST", GetDashboardVariableValueResource, endpoint="get_dashboard_variable_value"),
        ResourceRoute("POST", ServiceListResource, endpoint="list_apm_services"),
        ResourceRoute("POST", CalculateByRangeResource, endpoint="calculate_by_range"),
        ResourceRoute("POST", LLMListTracesResource, endpoint="llm_mcp_search_traces"),
        ResourceRoute("POST", LLMListFlowsResource, endpoint="llm_mcp_search_flows"),
        ResourceRoute("POST", LLMListSpansResource, endpoint="llm_mcp_search_spans"),
        ResourceRoute("POST", LLMCalculateByRangeResource, endpoint="llm_mcp_calculate_by_range"),
    ]
