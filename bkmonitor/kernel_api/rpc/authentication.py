from collections.abc import Mapping

from rest_framework.exceptions import PermissionDenied


def require_verified_apigw_app(request) -> str:
    jwt_client = getattr(request, "jwt", None)
    app = getattr(jwt_client, "app", None)
    if getattr(jwt_client, "is_valid", False) is True and isinstance(app, Mapping) and app.get("verified") is True:
        app_code = app.get("app_code")
        if isinstance(app_code, str) and app_code:
            return app_code
    raise PermissionDenied()
