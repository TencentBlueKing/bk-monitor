"""RUM 接入信息、配置隔离与应用权限。"""

import pytest
from django.urls import resolve
from rest_framework.exceptions import PermissionDenied
from rest_framework.test import APIRequestFactory

from bkmonitor.iam import ActionEnum, ResourceEnum
from rum_web.meta.resources import GetAccessInfoResource, GetMetaConfigInfoResource
from rum_web.models.application import Application

APP = {"bk_biz_id": 7, "app_name": "sample"}


def test_access_info_keeps_endpoints_out_of_business_metadata(settings, mocker):
    settings.RUM_REPORT_ENDPOINTS = [
        {"endpoint": " https://collector.example.org/gateway/v1/rum/ ", "alias": " 主入口 "},
    ]
    settings.RUM_ACCESS_URL = "https://docs.example.org/start"
    settings.RUM_BEST_PRACTICE_URL = "https://docs.example.org/practice"
    settings.RUM_METRIC_DESCRIPTION_URL = ""
    mocker.patch.object(GetMetaConfigInfoResource, "get_setup_config_value", return_value=1)

    setup = GetMetaConfigInfoResource().request(bk_biz_id=APP["bk_biz_id"])["setup"]
    assert "endpoints" not in setup
    assert setup["guide_url"] == {
        "access_url": settings.RUM_ACCESS_URL,
        "best_practice": settings.RUM_BEST_PRACTICE_URL,
        "metric_description": "",
    }
    assert GetAccessInfoResource().request(APP) == {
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
    ]
    assert GetAccessInfoResource().request(APP)["endpoints"] == [
        {"endpoint": "https://b.example.org/web", "alias": "主入口"},
        {"endpoint": "https://a.example.org", "alias": "备用入口"},
        {"endpoint": "https://b.example.org/other", "alias": "其他网关"},
    ]


@pytest.mark.parametrize("configured", [[], None, "invalid", {}])
def test_no_endpoints_never_falls_back_to_apm(settings, configured):
    settings.RUM_REPORT_ENDPOINTS = configured
    settings.CUSTOM_REPORT_ENDPOINTS = [{"endpoint": "cluster.example.org", "alias": "集群内"}]
    settings.CUSTOM_REPORT_DEFAULT_PROXY_DOMAIN = ["proxy.example.org"]
    assert GetAccessInfoResource().request(APP)["endpoints"] == []


@pytest.mark.parametrize(
    ("configured", "expected"),
    [
        ("https://collector.example.org", "https://collector.example.org"),
        ("http://localhost:8080/prefix/", "http://localhost:8080/prefix"),
        ("https://collector.example.org/v1/rum", "https://collector.example.org"),
        ("", ""),
        (None, ""),
        ("invalid", ""),
        ("ftp://collector.example.org", ""),
        ("https://collector.example.org:99999", ""),
        ("https://user@collector.example.org", ""),
        ("https://collector.example.org/?key=value", ""),
        ("https://collector.example.org/#fragment", ""),
    ],
)
def test_report_endpoint(settings, configured, expected):
    settings.RUM_REPORT_ENDPOINTS = [{"endpoint": configured, "alias": "入口"}]
    settings.RUM_ACCESS_URL = "https://docs.example.org/start"
    result = GetAccessInfoResource().request(APP)
    assert result["endpoints"] == ([{"endpoint": expected, "alias": "入口"}] if expected else [])
    assert result["guide_url"]["access_url"] == settings.RUM_ACCESS_URL


@pytest.mark.parametrize("field", ["bk_biz_id", "app_name"])
def test_access_info_requires_application_context(field):
    params = APP.copy()
    params.pop(field)
    serializer = GetAccessInfoResource.RequestSerializer(data=params)
    assert not serializer.is_valid()
    assert field in serializer.errors


@pytest.mark.parametrize("allowed", [True, False])
def test_access_info_requires_application_management(mocker, allowed):
    path = "/rum/meta/application/access_info/"
    request = APIRequestFactory().post(path, APP, format="json")
    lookup = mocker.patch.object(Application, "get_application_id_by_app_name", return_value=19)
    check = mocker.patch("bkmonitor.iam.drf._fw_check_any", side_effect=None if allowed else PermissionDenied())
    response = resolve(path).func(request)

    lookup.assert_called_once_with(APP["app_name"])
    _, actions, resources = check.call_args.args
    assert actions == [ActionEnum.MANAGE_RUM_APPLICATION]
    assert [(item.type, item.id) for item in resources] == [(ResourceEnum.RUM_APPLICATION.id, "19")]
    assert response.status_code == (200 if allowed else 403)
    assert ("endpoints" in response.data) is allowed
