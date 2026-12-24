"""测试 CmdbClient 去除 bk_supplier_account 参数注入与 APIGW 路径占位兼容"""

from unittest.mock import MagicMock

import pytest

from bk_monitor_base.config import Config
from bk_monitor_base.infras.third_party_api.cmdb.client import (
    SearchBusiness,
    SearchModule,
    SearchObjectAttribute,
    SearchSet,
)


def _make_mock_response() -> MagicMock:
    resp = MagicMock()
    resp.status_code = 200
    resp.request.url = "http://bkapi.example.com/mock"
    resp.json.return_value = {"result": True, "data": []}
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
