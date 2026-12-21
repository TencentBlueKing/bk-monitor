from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest
from django.test import override_settings

from core.drf_resource.routers import ResourceRouter


@pytest.mark.parametrize(("slot_id", "slot_token", "enabled"), [(0, "", False), (1, "", False), (1, "fixture", True)])
def test_gse_slot_route_uses_slot_configuration(slot_id, slot_token, enabled):
    # Load the view module without importing unrelated V4 resources.
    path = Path(__file__).resolve().parents[1] / "views" / "v4" / "gse.py"
    spec = spec_from_file_location("gse_slot_view_for_test", path)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)

    with override_settings(GSE_SLOT_ID=slot_id, GSE_SLOT_TOKEN=slot_token):
        router = ResourceRouter()
        router.register_module(module)
        callback = next(pattern.callback for pattern in router.urls if pattern.name == "bk_gse_slot-list")

    assert callback.actions == {"post": "create"}
    assert getattr(callback, "login_exempt", False) is enabled
