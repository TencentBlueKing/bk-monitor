"""强制用户态鉴权的拨测配置 MCP 入口。"""

from core.drf_resource.viewsets import ResourceRoute, ResourceViewSet
from kernel_api.resource import uptime_check_mcp as _uptime_check_mcp


class UptimeCheckMCPViewSet(ResourceViewSet):
    resource_routes = [
        ResourceRoute("GET", _uptime_check_mcp.ListUptimeCheckNodesResource, endpoint="list_nodes"),
        ResourceRoute("POST", _uptime_check_mcp.ListUptimeCheckTasksResource, endpoint="list_tasks"),
        ResourceRoute("GET", _uptime_check_mcp.GetUptimeCheckTaskResource, endpoint="get_task"),
        ResourceRoute("POST", _uptime_check_mcp.GetUptimeCheckTaskMetricsResource, endpoint="get_task_metrics"),
        ResourceRoute("GET", _uptime_check_mcp.GetUptimeCheckTaskStatusResource, endpoint="get_task_status"),
        ResourceRoute("GET", _uptime_check_mcp.ListUptimeCheckGroupsResource, endpoint="list_groups"),
        ResourceRoute("POST", _uptime_check_mcp.RunUptimeCheckTestResource, endpoint="run_test"),
        ResourceRoute("POST", _uptime_check_mcp.AddUptimeCheckTaskResource, endpoint="add_task"),
        ResourceRoute("POST", _uptime_check_mcp.UpdateUptimeCheckTaskResource, endpoint="update_task"),
        ResourceRoute("POST", _uptime_check_mcp.ApplyUptimeCheckTaskResource, endpoint="apply_task"),
        ResourceRoute("POST", _uptime_check_mcp.ToggleUptimeCheckTaskResource, endpoint="toggle_task"),
        ResourceRoute("POST", _uptime_check_mcp.CloneUptimeCheckTaskResource, endpoint="clone_task"),
        ResourceRoute("POST", _uptime_check_mcp.RemoveUptimeCheckTaskResource, endpoint="remove_task"),
    ]
