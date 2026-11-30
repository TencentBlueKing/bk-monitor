"""强制用户态鉴权的指标采集管理 MCP 入口。"""

from core.drf_resource.viewsets import ResourceRoute, ResourceViewSet
from kernel_api.resource import metric_collector_mcp as _metric_collector_mcp


class MetricCollectorMCPViewSet(ResourceViewSet):
    resource_routes = [
        ResourceRoute("GET", _metric_collector_mcp.ListMetricCollectorPluginsResource, endpoint="list_plugins"),
        ResourceRoute("GET", _metric_collector_mcp.GetMetricCollectorPluginResource, endpoint="get_plugin"),
        ResourceRoute("POST", _metric_collector_mcp.ListMetricCollectorsResource, endpoint="list_collectors"),
        ResourceRoute("GET", _metric_collector_mcp.GetMetricCollectorResource, endpoint="get_collector"),
        ResourceRoute("GET", _metric_collector_mcp.GetMetricCollectorStatusResource, endpoint="get_collector_status"),
        ResourceRoute("GET", _metric_collector_mcp.GetMetricCollectorLogResource, endpoint="get_collector_log"),
        ResourceRoute("POST", _metric_collector_mcp.CreateMetricCollectorResource, endpoint="create_collector"),
        ResourceRoute("POST", _metric_collector_mcp.UpdateMetricCollectorResource, endpoint="update_collector"),
        ResourceRoute("POST", _metric_collector_mcp.ToggleMetricCollectorResource, endpoint="toggle_collector"),
        ResourceRoute("POST", _metric_collector_mcp.RetryMetricCollectorResource, endpoint="retry_collector"),
        ResourceRoute("POST", _metric_collector_mcp.CloneMetricCollectorResource, endpoint="clone_collector"),
        ResourceRoute("POST", _metric_collector_mcp.DeleteMetricCollectorResource, endpoint="delete_collector"),
    ]
