"""观测资源检索 MCP 入口；每个工具按所属领域的 MCP 权限鉴权。"""

from core.drf_resource.viewsets import ResourceRoute, ResourceViewSet
from kernel_api.resource import resource_find as _resource_find


class ResourceFindViewSet(ResourceViewSet):
    resource_routes = [
        ResourceRoute("POST", _resource_find.FindMetricsResource, endpoint="find_metrics"),
        ResourceRoute("GET", _resource_find.FindIndexSetsResource, endpoint="find_index_sets"),
        ResourceRoute("GET", _resource_find.FindApmApplicationsResource, endpoint="find_apm_applications"),
    ]
