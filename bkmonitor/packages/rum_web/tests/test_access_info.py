"""RUM 接入信息、配置隔离与业务权限。"""

import pytest
from django.urls import resolve
from rest_framework.exceptions import PermissionDenied
from rest_framework.test import APIRequestFactory

from bkmonitor.iam import ActionEnum, ResourceEnum
from rum_web.meta.resources import GetAccessInfoResource, GetMetaConfigInfoResource
from rum_web.models.application import Application

BK_BIZ_ID = 7


def test_access_info_keeps_endpoints_out_of_business_metadata(settings, mocker):
    settings.RUM_REPORT_ENDPOINTS = [
        {"endpoint": " https://collector.example.org/gateway/v1/rum/ ", "alias": " 主入口 "},
    ]
    settings.RUM_GUIDE_URLS = {
        "access_url": "https://docs.example.org/start",
        "func_introduction": "https://docs.example.org/intro",
    }
    mocker.patch.object(GetMetaConfigInfoResource, "get_setup_config_value", return_value=1)

    setup = GetMetaConfigInfoResource().request(bk_biz_id=BK_BIZ_ID)["setup"]
    assert "endpoints" not in setup
    assert setup["guide_url"] == {"access_url": settings.RUM_GUIDE_URLS["access_url"]}
    assert GetAccessInfoResource().request(bk_biz_id=BK_BIZ_ID) == {
        "endpoints": [{"endpoint": "https://collector.example.org/gateway", "alias": "主入口"}],
        "guide_url": setup["guide_url"],
    }


def test_endpoints_preserve_priority_and_first_alias(settings):
    settings.RUM_REPORT_ENDPOINTS = [
        None,
        {"endpoint": "https://missing-alias.example.org"},
        {"endpoint": "invalid", "alias": "无效地址"},
        {"endpoint": "https://b.example.org/web/v1/rum/", "alias": "主入口"},
        {"endpoint": "https://a.example.org", "alias": "备用入口"},
        {"endpoint": "https://b.example.org/web", "alias": "重复地址"},
        {"endpoint": "https://b.example.org/other/", "alias": "其他网关"},
        {"endpoint": "http://localhost:8080/v1/rum", "alias": "本地"},
    ]
    assert GetAccessInfoResource().request(bk_biz_id=BK_BIZ_ID)["endpoints"] == [
        {"endpoint": "https://b.example.org/web", "alias": "主入口"},
        {"endpoint": "https://a.example.org", "alias": "备用入口"},
        {"endpoint": "https://b.example.org/other", "alias": "其他网关"},
        {"endpoint": "http://localhost:8080", "alias": "本地"},
    ]


@pytest.mark.parametrize("configured", [[], None, "invalid", {}])
def test_no_endpoints_never_falls_back_to_apm(settings, configured):
    settings.RUM_REPORT_ENDPOINTS = configured
    settings.CUSTOM_REPORT_ENDPOINTS = [{"endpoint": "cluster.example.org", "alias": "集群内"}]
    settings.CUSTOM_REPORT_DEFAULT_PROXY_DOMAIN = ["proxy.example.org"]
    assert GetAccessInfoResource().request(bk_biz_id=BK_BIZ_ID)["endpoints"] == []


@pytest.mark.parametrize(
    "endpoint",
    [
        None,
        "",
        "ftp://collector.example.org",
        "https://collector.example.org:0",
        "https://collector.example.org:99999",
        "https://user@collector.example.org",
        "https://collector.example.org/?key=value",
        "https://collector.example.org/#fragment",
    ],
)
def test_invalid_report_endpoint(settings, endpoint):
    settings.RUM_REPORT_ENDPOINTS = [{"endpoint": endpoint, "alias": "入口"}]
    assert GetAccessInfoResource().request(bk_biz_id=BK_BIZ_ID)["endpoints"] == []


def test_access_info_requires_only_business_id():
    serializer = GetAccessInfoResource.RequestSerializer(data={})
    assert set(serializer.fields) == {"bk_biz_id"}
    assert not serializer.is_valid()
    assert "bk_biz_id" in serializer.errors


@pytest.mark.parametrize("allowed", [True, False])
def test_access_info_requires_business_view(mocker, allowed):
    path = "/rum/meta/application/access_info/"
    request = APIRequestFactory().post(path, {"bk_biz_id": BK_BIZ_ID}, format="json")
    request.biz_id = BK_BIZ_ID
    mocker.patch("bkmonitor.iam.drf.is_biz_in_tenant", return_value=True)
    lookup = mocker.patch.object(Application, "get_application_id_by_app_name")
    check = mocker.patch("bkmonitor.iam.drf._fw_check_any", side_effect=None if allowed else PermissionDenied())
    response = resolve(path).func(request)

    lookup.assert_not_called()
    check.assert_called_once()
    _, actions, resources = check.call_args.args
    assert actions == [ActionEnum.VIEW_BUSINESS]
    assert [(item.type, item.id) for item in resources] == [(ResourceEnum.BUSINESS.id, str(BK_BIZ_ID))]
    assert response.status_code == (200 if allowed else 403)
    assert ("endpoints" in response.data) is allowed


@pytest.mark.parametrize("endpoint", ["query_rum_token", "setup"])
def test_token_and_setup_require_application_management(mocker, endpoint):
    path = f"/rum/meta/application/{endpoint}/"
    request = APIRequestFactory().post(path, {"bk_biz_id": BK_BIZ_ID, "app_name": "sample"}, format="json")
    lookup = mocker.patch.object(Application, "get_application_id_by_app_name", return_value=19)
    check = mocker.patch("bkmonitor.iam.drf._fw_check_any", side_effect=PermissionDenied())
    response = resolve(path).func(request)

    assert response.status_code == 403
    lookup.assert_called_once_with("sample")
    _, actions, resources = check.call_args.args
    assert actions == [ActionEnum.MANAGE_RUM_APPLICATION]
    assert [(item.type, item.id) for item in resources] == [(ResourceEnum.RUM_APPLICATION.id, "19")]
