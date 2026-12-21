from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest
from django.test import override_settings

from core.drf_resource.routers import ResourceRouter


@pytest.mark.parametrize("authenticated_upstream", [False, True])
def test_gse_slot_route_uses_configured_authentication(authenticated_upstream):
    # Load the view module without importing unrelated V4 resources.
    path = Path(__file__).resolve().parents[1] / "views" / "v4" / "gse.py"
    spec = spec_from_file_location("gse_slot_view_for_test", path)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)

    with override_settings(GSE_SLOT_CALLBACK_AUTHENTICATED_UPSTREAM=authenticated_upstream):
        router = ResourceRouter()
        router.register_module(module)
        callback = next(pattern.callback for pattern in router.urls if pattern.name == "bk_gse_slot-list")

    assert callback.actions == {"post": "create"}
    assert getattr(callback, "login_exempt", False) is authenticated_upstream
