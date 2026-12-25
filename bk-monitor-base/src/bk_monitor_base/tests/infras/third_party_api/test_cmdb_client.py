"""测试 CmdbClient 去除 bk_supplier_account 参数注入与 APIGW 路径占位兼容"""

from unittest.mock import MagicMock, patch

import pytest

from bk_monitor_base.config import Config
from bk_monitor_base.infras.third_party_api.cmdb import api as cmdb_api
from bk_monitor_base.infras.third_party_api.cmdb.client import (
    SearchBusiness,
    SearchModule,
    SearchObjectAttribute,
    SearchSet,
)


def _make_mock_response(data=None) -> MagicMock:
    resp = MagicMock()
    resp.status_code = 200
    resp.request.url = "http://bkapi.example.com/mock"
    resp.json.return_value = {"result": True, "data": [] if data is None else data}
    resp.raise_for_status.return_value = None
    return resp


def _make_config(*, esb_enabled: bool, enable_multi_tenancy: bool = False) -> Config:
    return Config.model_validate(
        {
            "blueking": {
                "app_code": "bk_monitorv3",
                "app_secret": "test-secret",
                "api_url": "http://bkapi.example.com",
                "esb_enabled": esb_enabled,
                "enable_multi_tenancy": enable_multi_tenancy,
            }
        }
    )


@pytest.mark.parametrize("esb_enabled", [True, False])
def test_search_object_attribute_does_not_send_supplier_account(esb_enabled: bool) -> None:
    client = SearchObjectAttribute(config=_make_config(esb_enabled=esb_enabled))
    captured: dict = {}

    def _fake_request(**kwargs):
        captured.update(kwargs)
        return _make_mock_response()

    client.session.request = _fake_request  # type: ignore[method-assign]

    client.request(
        bk_tenant_id="default",
        user_params={"bk_username": "admin"},
        params={"bk_obj_id": "host", "bk_biz_id": 2},
    )

    assert "bk_supplier_account" not in captured["json"]
    assert captured["json"] == {"bk_obj_id": "host", "bk_biz_id": 2}


def test_esb_search_business_does_not_inject_supplier_account() -> None:
    client = SearchBusiness(config=_make_config(esb_enabled=True))
    captured: dict = {}

    def _fake_request(**kwargs):
        captured.update(kwargs)
        return _make_mock_response()

    client.session.request = _fake_request  # type: ignore[method-assign]

    client.request(
        bk_tenant_id="default",
        user_params={"bk_username": "admin"},
        params={"fields": ["bk_biz_id"]},
    )

    assert captured["url"].endswith("/api/c/compapi/v2/cc/search_business")
    assert captured["json"] == {"fields": ["bk_biz_id"]}


def test_apigw_path_placeholder_defaults_without_polluting_body() -> None:
    config = _make_config(esb_enabled=False)

    for client_cls, params, expected_suffix in (
        (SearchBusiness, {"fields": ["bk_biz_id"]}, "/api/v3/biz/search/0"),
        (SearchBusiness, {"fields": ["bk_biz_id"], "bk_supplier_account": ""}, "/api/v3/biz/search/0"),
        (SearchSet, {"bk_biz_id": 2}, "/api/v3/set/search/0/2"),
        (SearchModule, {"bk_biz_id": 2, "bk_set_id": 10}, "/api/v3/module/search/0/2/10"),
    ):
        client = client_cls(config=config)
        captured: dict = {}

        def _fake_request(_captured=captured, **kwargs):
            _captured.update(kwargs)
            return _make_mock_response()

        client.session.request = _fake_request  # type: ignore[method-assign]
        client.request(bk_tenant_id="default", user_params={"bk_username": "admin"}, params=params)

        assert captured["url"].endswith(expected_suffix)
        assert "bk_supplier_account" not in captured["json"]


def test_apigw_path_placeholder_preserves_explicit_supplier_account() -> None:
    client = SearchBusiness(config=_make_config(esb_enabled=False))
    captured: dict = {}

    def _fake_request(**kwargs):
        captured.update(kwargs)
        return _make_mock_response()

    client.session.request = _fake_request  # type: ignore[method-assign]
    client.request(
        bk_tenant_id="default",
        user_params={"bk_username": "admin"},
        params={"bk_supplier_account": "custom_vendor", "fields": ["bk_biz_id"]},
    )

    assert captured["url"].endswith("/api/v3/biz/search/custom_vendor")
    assert captured["json"] == {"fields": ["bk_biz_id"]}


@pytest.mark.parametrize("esb_enabled", [True, False])
@pytest.mark.parametrize("bk_supplier_account", [None, "custom_vendor"])
def test_search_module_across_sets_propagates_supplier_account(
    esb_enabled: bool,
    bk_supplier_account: str | None,
) -> None:
    config = _make_config(esb_enabled=esb_enabled)
    set_client = SearchSet(config=config)
    module_client = SearchModule(config=config)
    captured_set: dict = {}
    captured_module: dict = {}

    def _fake_set_request(**kwargs):
        captured_set.update(kwargs)
        return _make_mock_response(
            data={
                "count": 1,
                "info": [{"bk_set_id": 10, "bk_set_name": "set-1", "bk_biz_id": 2}],
            }
        )

    def _fake_module_request(**kwargs):
        captured_module.update(kwargs)
        return _make_mock_response(
            data={
                "count": 1,
                "info": [{"bk_biz_id": 2, "bk_set_id": 10, "bk_module_id": 100, "bk_module_name": "mod-1"}],
            }
        )

    set_client.session.request = _fake_set_request  # type: ignore[method-assign]
    module_client.session.request = _fake_module_request  # type: ignore[method-assign]

    with (
        patch.object(cmdb_api, "search_set_client", set_client),
        patch.object(cmdb_api, "search_module_client", module_client),
    ):
        module_num, module_list = cmdb_api.search_module(
            bk_tenant_id="default",
            bk_biz_id=2,
            bk_supplier_account=bk_supplier_account,
        )

    assert module_num == 1
    assert [m.bk_module_id for m in module_list] == [100]

    if esb_enabled:
        if bk_supplier_account is None:
            assert "bk_supplier_account" not in captured_set["json"]
            assert "bk_supplier_account" not in captured_module["json"]
        else:
            assert captured_set["json"].get("bk_supplier_account") == bk_supplier_account
            assert captured_module["json"].get("bk_supplier_account") == bk_supplier_account
    else:
        expected_account = bk_supplier_account or "0"
        assert captured_set["url"].endswith(f"/api/v3/set/search/{expected_account}/2")
        assert captured_module["url"].endswith(f"/api/v3/module/search/{expected_account}/2/10")
        assert "bk_supplier_account" not in captured_set["json"]
        assert "bk_supplier_account" not in captured_module["json"]
