from blueapps.account.decorators import login_exempt
from django.conf import settings

from core.drf_resource import resource
from core.drf_resource.viewsets import ResourceRoute, ResourceViewSet


class BkGseSlotViewSet(ResourceViewSet):
    """
    GSE消息槽回调接口
    """

    resource_routes = [ResourceRoute("POST", resource.metadata.gse_slot)]

    @classmethod
    def as_view(cls, actions=None, **initkwargs):
        callback = super().as_view(actions, **initkwargs)
        if actions == {"post": "create"} and settings.GSE_SLOT_CALLBACK_AUTHENTICATED_UPSTREAM:
            return login_exempt(callback)
        return callback
