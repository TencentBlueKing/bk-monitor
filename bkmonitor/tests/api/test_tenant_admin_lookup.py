import json

import pytest

from bkmonitor.utils.user import get_admin_username
from core.drf_resource import api


@pytest.mark.parametrize("tenant", ["tenant-a", "tenant-b"])
def test_tenant_admin_lookup(tenant, settings, mocker):
    settings.ENABLE_MULTI_TENANT_MODE = True
    settings.BK_ADMIN_USERNAME = "custom-login"
    lookup = mocker.patch.object(api.bk_login, "batch_lookup_virtual_user", return_value=[{"bk_username": tenant}])
    assert get_admin_username.__wrapped__(tenant) == tenant
    lookup.assert_called_once_with(bk_tenant_id=tenant, lookup_field="login_name", lookups="custom-login")


def test_single_tenant_admin(settings):
    settings.ENABLE_MULTI_TENANT_MODE = False
    settings.COMMON_USERNAME = "single-user"
    assert get_admin_username.__wrapped__("system") == "single-user"


@pytest.mark.parametrize("configured", [None, "", "   "])
def test_backend_without_login_keeps_original_identity(settings, mocker, configured):
    from bkmonitor.utils.user import get_backend_username

    settings.ENABLE_MULTI_TENANT_MODE = False
    settings.BK_ADMIN_USERNAME = configured
    settings.COMMON_USERNAME = "legacy"
    lookup = mocker.patch.object(api.bk_login, "batch_lookup_virtual_user")
    assert get_backend_username(bk_tenant_id="system") == "legacy"
    lookup.assert_not_called()


def test_configured_single_tenant_datalink(settings, mocker):
    from api.bk_login.default import BatchLookupVirtualUserResource
    from api.bkdata.default import GetDataLink
    from bkmonitor.utils.user import _single_tenant_admin_username

    settings.ENABLE_MULTI_TENANT_MODE = False
    settings.BK_ADMIN_USERNAME = "  service-login  "
    _single_tenant_admin_username.cache_clear()
    lookup = mocker.patch.object(
        api.bk_login, "batch_lookup_virtual_user", return_value=[{"bk_username": "virtual-id"}]
    )
    assert "/api/bk-user/" in BatchLookupVirtualUserResource().base_url or settings.BK_USER_API_BASE_URL
    resource = GetDataLink()
    mocker.patch.object(resource, "report_api_request_count_metric")
    response = mocker.Mock()
    response.json.return_value = {"code": 0, "data": {}}
    send = mocker.patch.object(resource.session, "get", return_value=response)
    resource.request(bk_tenant_id="system", namespace="sample", kind="resulttables", name="sample")
    lookup.assert_called_once_with(bk_tenant_id="default", lookups="service-login", lookup_field="login_name")
    args = send.call_args.kwargs
    assert "/v4/namespaces/" in args["url"]
    assert args["headers"]["X-Bk-Tenant-Id"] == "system"
    assert (
        json.loads(args["headers"]["x-bkapi-authorization"])["bk_username"]
        == args["params"]["bk_username"]
        == "virtual-id"
    )


@pytest.mark.parametrize("username", [None, "explicit-user"])
def test_lookup_sends_app_credentials_without_resolving_a_user(settings, mocker, username):
    from api.bk_login.default import BatchLookupVirtualUserResource

    resource = BatchLookupVirtualUserResource()
    mocker.patch("core.drf_resource.contrib.api.make_userinfo", side_effect=AssertionError("recursive user lookup"))
    mocker.patch.object(resource, "report_api_request_count_metric")
    response = mocker.Mock()
    response.json.return_value = {"code": 0, "data": [{"bk_username": "virtual-id"}]}
    send = mocker.patch.object(resource.session, "get", return_value=response)

    user = {"bk_username": username} if username else {}
    assert resource.request(bk_tenant_id="tenant-a", lookup_field="login_name", lookups="service-login", **user) == [
        {"bk_username": "virtual-id"}
    ]
    kwargs = send.call_args.kwargs
    assert json.loads(kwargs["headers"]["x-bkapi-authorization"]) == {
        "bk_app_code": settings.APP_CODE,
        "bk_app_secret": settings.SECRET_KEY,
        **user,
    }
    assert kwargs["headers"]["X-Bk-Tenant-Id"] == "tenant-a"
    assert kwargs["params"] == {"lookup_field": "login_name", "lookups": "service-login"}


def test_query_token_does_not_require_admin_lookup(settings, mocker):
    from api.bkdata.default import QueryDataResource

    settings.ENABLE_MULTI_TENANT_MODE = False
    settings.BK_ADMIN_USERNAME = "unavailable"
    settings.BKDATA_DATA_TOKEN = "test-token"
    settings.COMMON_USERNAME = "legacy"
    mocker.patch("api.bkdata.default.get_request_username", return_value=None)
    mocker.patch("api.bkdata.default.get_local_username", return_value=None)
    lookup = mocker.patch.object(api.bk_login, "batch_lookup_virtual_user")
    params = QueryDataResource().full_request_data({"sql": "SELECT 1"})
    assert params["bk_username"] == "legacy"
    assert params["bkdata_authentication_method"] == "token"
    assert params["bkdata_data_token"] == "test-token"
    lookup.assert_not_called()


@pytest.mark.parametrize(
    ("resource_name", "params", "request_user", "local_user", "multi", "token", "expected_user", "lookup_tenant"),
    [
        ("query_data", {}, None, None, True, "", "virtual-user", "query-tenant"),
        ("query_data", {"bk_username": ""}, None, None, True, "", "virtual-user", "query-tenant"),
        ("query_data", {"bk_username": "caller"}, "viewer", None, True, "", "caller", None),
        ("query_data", {}, None, "job-user", True, "", "job-user", None),
        ("query_profile_data", {"_user_request": True}, "viewer", None, True, "test-token", "viewer", None),
        ("query_data", {}, "viewer", None, True, "test-token", "viewer", None),
        ("query_data", {}, None, None, False, "", "virtual-user", "default"),
        ("query_data", {}, None, None, False, "test-token", "legacy", None),
    ],
)
def test_query_sync_outbound_identity(
    settings,
    mocker,
    monkeypatch,
    resource_name,
    params,
    request_user,
    local_user,
    multi,
    token,
    expected_user,
    lookup_tenant,
):
    from bkmonitor.utils.local import local
    from bkmonitor.utils.user import _single_tenant_admin_username
    from core.drf_resource.contrib.api import APIResource

    settings.ENABLE_MULTI_TENANT_MODE = multi
    settings.BK_ADMIN_USERNAME = "query-service-login"
    settings.BKDATA_DATA_TOKEN = token
    settings.COMMON_USERNAME = "legacy"
    settings.SAAS_APP_CODE = "query-app"
    settings.SAAS_SECRET_KEY = "test-key"
    get_admin_username.cache_clear()
    _single_tenant_admin_username.cache_clear()
    request = mocker.Mock(user=mocker.Mock(username=request_user)) if request_user else None
    monkeypatch.setattr(local, "current_request", request, raising=False)
    monkeypatch.setattr(local, "username", local_user, raising=False)
    mocker.patch.object(APIResource, "report_api_request_count_metric")

    lookup_response = mocker.Mock()
    lookup_response.json.return_value = {"code": 0, "data": [{"bk_username": "virtual-user"}]}
    lookup = mocker.patch("requests.sessions.Session.get", return_value=lookup_response)
    query_response = mocker.Mock()
    query_response.json.return_value = {"code": 0, "data": {"list": []}}
    query = mocker.patch("requests.sessions.Session.request", return_value=query_response)

    result = getattr(api.bkdata, resource_name)(sql="SELECT 1", bk_tenant_id="query-tenant", **params)

    assert result == {"list": []}
    query.assert_called_once()
    outbound = query.call_args.kwargs
    expected_path = {
        "query_data": "/v3/queryengine/query_sync/",
        "query_profile_data": "/v3/queryengine/profiling/query_sync/",
    }
    assert outbound["url"].endswith(expected_path[resource_name])
    assert outbound["headers"]["X-Bk-Tenant-Id"] == "query-tenant"
    assert json.loads(outbound["headers"]["x-bkapi-authorization"]) == {
        "bk_app_code": "query-app",
        "bk_app_secret": "test-key",
        "bk_username": expected_user,
    }
    assert outbound["json"]["bk_username"] == expected_user
    token_auth = token and not params.get("_user_request")
    assert outbound["json"]["bkdata_authentication_method"] == ("token" if token_auth else "user")
    assert outbound["json"].get("bkdata_data_token") == (token if token_auth else None)
    if lookup_tenant:
        lookup.assert_called_once()
        assert lookup.call_args.kwargs["headers"]["X-Bk-Tenant-Id"] == lookup_tenant
        assert lookup.call_args.kwargs["params"] == {"lookup_field": "login_name", "lookups": "query-service-login"}
    else:
        lookup.assert_not_called()


@pytest.mark.parametrize("login,expected", [(None, "admin"), ("  ", "admin"), ("metric-login", "metric-user")])
def test_statistics_collector_identity(settings, mocker, monkeypatch, login, expected):
    from bkmonitor.utils.local import local
    from bkmonitor.utils.user import _single_tenant_admin_username
    from core.statistics import metric

    settings.ENABLE_MULTI_TENANT_MODE = False
    settings.BK_ADMIN_USERNAME = login
    _single_tenant_admin_username.cache_clear()
    lookup = mocker.patch("bkmonitor.utils.user._lookup_admin_username", return_value="metric-user")
    monkeypatch.setattr(local, "username", None, raising=False)
    monkeypatch.setattr(local, "current_request", None, raising=False)
    mocker.patch.object(metric, "Metric")
    mocker.patch.object(metric.MC, "register")

    @metric.register(documentation="test statistic")
    def collect(_self, metric):
        assert local.username == expected

    collect(None)
    assert lookup.call_count == int(expected == "metric-user")


@pytest.mark.parametrize(
    ("multi", "login", "assignee", "expected_user", "lookup_tenant"),
    [
        (False, "  sops-login  ", None, "virtual-sops-user", "default"),
        (False, None, None, "legacy", None),
        (False, "   ", None, "legacy", None),
        (False, "sops-login", ["explicit-user"], "explicit-user", None),
        (True, "sops-login", None, "virtual-sops-user", "tenant-a"),
    ],
)
def test_sops_outbound_identity(
    settings,
    mocker,
    monkeypatch,
    multi,
    login,
    assignee,
    expected_user,
    lookup_tenant,
):
    from api.sops.default import CreateTaskResource, GetUserProjectDetailResource
    from bkmonitor.utils.local import local
    from bkmonitor.utils.user import _single_tenant_admin_username

    settings.ENABLE_MULTI_TENANT_MODE = multi
    settings.ESB_DISABLED = True
    settings.BK_ADMIN_USERNAME = login
    settings.COMMON_USERNAME = "legacy"
    get_admin_username.cache_clear()
    _single_tenant_admin_username.cache_clear()

    request = mocker.Mock(user=mocker.Mock(username="origin-viewer", tenant_id="tenant-a"))
    monkeypatch.setattr(local, "current_request", request, raising=False)
    monkeypatch.setattr(local, "bk_tenant_id", "tenant-a", raising=False)

    lookup = mocker.patch.object(
        api.bk_login, "batch_lookup_virtual_user", return_value=[{"bk_username": "virtual-sops-user"}]
    )
    mocker.patch("api.sops.default.validate_bk_biz_id", side_effect=lambda biz_id: biz_id)
    mocker.patch("core.drf_resource.contrib.api.SpaceApi.get_space_detail", return_value=None)

    response = mocker.Mock()
    response.json.return_value = {"result": True, "data": {"id": 1}}

    if assignee is None:
        resource = GetUserProjectDetailResource()
        mocker.patch.object(resource, "report_api_request_count_metric")
        send = mocker.patch.object(resource.session, "get", return_value=response)
        resource.request(bk_biz_id=1)
        outbound = send.call_args.kwargs
        assert outbound["params"]["bk_username"] == expected_user
        assert outbound["params"]["_origin_user"] == "origin-viewer"
    else:
        resource = CreateTaskResource()
        mocker.patch.object(resource, "report_api_request_count_metric")
        send = mocker.patch.object(resource.session, "request", return_value=response)
        resource.request(bk_biz_id=1, template_id=10, name="demo", assignee=assignee)
        outbound = send.call_args.kwargs
        assert outbound["json"]["bk_username"] == expected_user
        assert outbound["json"]["_origin_user"] == "origin-viewer"

    assert json.loads(outbound["headers"]["x-bkapi-authorization"])["bk_username"] == expected_user
    if lookup_tenant:
        lookup.assert_called_once_with(bk_tenant_id=lookup_tenant, lookup_field="login_name", lookups=login.strip())
    else:
        lookup.assert_not_called()


@pytest.mark.parametrize(
    ("multi", "login", "assignee", "expected_user", "lookup_tenant"),
    [
        (False, "  job-login  ", None, "virtual-job-user", "default"),
        (False, "", None, "legacy", None),
        (False, "job-login", ["explicit-user"], "explicit-user", None),
        (True, "job-login", None, "virtual-job-user", "tenant-a"),
    ],
)
def test_job_outbound_identity(
    settings,
    mocker,
    monkeypatch,
    multi,
    login,
    assignee,
    expected_user,
    lookup_tenant,
):
    from api.job.default import ExecuteJobPlanResource, GetJobInstanceStatusResource
    from bkmonitor.utils.local import local
    from bkmonitor.utils.user import _single_tenant_admin_username

    settings.ENABLE_MULTI_TENANT_MODE = multi
    settings.ESB_DISABLED = True
    settings.BK_ADMIN_USERNAME = login
    settings.COMMON_USERNAME = "legacy"
    get_admin_username.cache_clear()
    _single_tenant_admin_username.cache_clear()

    request = mocker.Mock(user=mocker.Mock(username="origin-viewer", tenant_id="tenant-a"))
    monkeypatch.setattr(local, "current_request", request, raising=False)
    monkeypatch.setattr(local, "bk_tenant_id", "tenant-a", raising=False)

    lookup = mocker.patch.object(
        api.bk_login, "batch_lookup_virtual_user", return_value=[{"bk_username": "virtual-job-user"}]
    )
    mocker.patch("api.job.default.validate_bk_biz_id", side_effect=lambda biz_id: biz_id)
    mocker.patch("core.drf_resource.contrib.api.SpaceApi.get_space_detail", return_value=None)

    response = mocker.Mock()
    response.json.return_value = {"result": True, "code": 0, "data": {"finished": True}}

    if assignee is None:
        resource = GetJobInstanceStatusResource()
        mocker.patch.object(resource, "report_api_request_count_metric")
        send = mocker.patch.object(resource.session, "get", return_value=response)
        resource.request(bk_biz_id=1, job_instance_id=100)
        outbound = send.call_args.kwargs
        assert outbound["params"]["bk_username"] == expected_user
        assert outbound["params"]["_origin_user"] == "origin-viewer"
    else:
        resource = ExecuteJobPlanResource()
        mocker.patch.object(resource, "report_api_request_count_metric")
        send = mocker.patch.object(resource.session, "request", return_value=response)
        resource.request(bk_biz_id=1, job_plan_id=10, assignee=assignee, global_var_list=[])
        outbound = send.call_args.kwargs
        assert outbound["json"]["bk_username"] == expected_user
        assert outbound["json"]["_origin_user"] == "origin-viewer"

    assert json.loads(outbound["headers"]["x-bkapi-authorization"])["bk_username"] == expected_user
    if lookup_tenant:
        lookup.assert_called_once_with(bk_tenant_id=lookup_tenant, lookup_field="login_name", lookups=login.strip())
    else:
        lookup.assert_not_called()


@pytest.mark.parametrize(
    ("multi", "login", "request_user", "expected_operator", "lookup_tenant"),
    [
        (False, "report-login", None, "virtual-report-user", "default"),
        (False, "", None, "legacy", None),
        (False, "report-login", "caller", "caller", None),
        (True, "report-login", None, "virtual-report-user", "tenant-a"),
    ],
)
def test_custom_report_operator_fallback_identity(
    settings,
    mocker,
    monkeypatch,
    multi,
    login,
    request_user,
    expected_operator,
    lookup_tenant,
):
    from contextlib import nullcontext

    from bkmonitor.utils.local import local
    from bkmonitor.utils.user import _single_tenant_admin_username
    from monitor_web.custom_report.resources import event as event_resources
    from monitor_web.custom_report.resources import metric as metric_resources

    settings.ENABLE_MULTI_TENANT_MODE = multi
    settings.BK_ADMIN_USERNAME = login
    settings.COMMON_USERNAME = "legacy"
    get_admin_username.cache_clear()
    _single_tenant_admin_username.cache_clear()

    request = mocker.Mock(user=mocker.Mock(username=request_user, tenant_id="tenant-a")) if request_user else None
    monkeypatch.setattr(local, "current_request", request, raising=False)
    monkeypatch.delattr(local, "username", raising=False)
    monkeypatch.setattr(local, "bk_tenant_id", "tenant-a", raising=False)

    lookup = mocker.patch.object(
        api.bk_login, "batch_lookup_virtual_user", return_value=[{"bk_username": "virtual-report-user"}]
    )

    # 1. CreateCustomEventGroup
    create_event = event_resources.CreateCustomEventGroup()
    get_data_id = mocker.patch.object(create_event, "get_or_create_custom_event_data_id", return_value=1001)
    create_event_group = mocker.patch.object(
        event_resources.api.metadata,
        "create_event_group",
        return_value={
            "event_group_id": 1,
            "label": "os",
            "event_group_name": "demo",
            "bk_data_id": 1001,
            "table_id": "demo.table",
        },
    )
    mocker.patch.object(event_resources.transaction, "atomic", return_value=nullcontext())
    mocker.patch.object(
        event_resources.CustomEventGroup.objects, "create", return_value=mocker.Mock(bk_event_group_id=1)
    )
    create_event.perform_request(
        {
            "bk_tenant_id": "tenant-a",
            "bk_biz_id": 2,
            "name": "demo",
            "scenario": "os",
            "is_platform": False,
            "data_label": "demo_label",
        }
    )
    assert get_data_id.call_args.kwargs["operator"] == expected_operator
    assert create_event_group.call_args.kwargs["operator"] == expected_operator

    # 保留两个写接口的参数校验，检查切换平台级时实际发出的操作人和数据源配置。
    group = mocker.Mock(bk_data_id=1001, bk_event_group_id=1)
    mocker.patch.object(
        event_resources.CustomEventGroup.objects, "filter", return_value=mocker.Mock(first=lambda: group)
    )
    mocker.patch("core.drf_resource.contrib.nested_api.IS_API_MODE", False)
    mocker.patch("core.drf_resource.contrib.api.APIResource.report_api_request_count_metric")
    event_response = mocker.Mock()
    event_response.json.return_value = {
        "result": True,
        "data": {"label": "os", "event_group_name": "demo", "is_enable": True},
    }
    data_id_response = mocker.Mock()
    data_id_response.json.return_value = {"result": True, "data": {}}
    send = mocker.patch("requests.sessions.Session.request", side_effect=[event_response, data_id_response])
    mocker.patch.object(
        event_resources.api.metadata,
        "get_data_id",
        return_value={"is_platform_data_id": False},
    )
    event_resources.ModifyCustomEventGroup.perform_request.__wrapped__(
        event_resources.ModifyCustomEventGroup(),
        {"bk_biz_id": 2, "bk_event_group_id": 1, "is_platform": True},
    )
    event_call, data_id_call = send.call_args_list
    assert event_call.kwargs["url"].endswith("/modify_event_group/")
    assert event_call.kwargs["json"]["operator"] == expected_operator
    assert data_id_call.kwargs["url"].endswith("/modify_data_id/")
    payload = data_id_call.kwargs["json"]
    assert payload["operator"] == expected_operator
    assert payload["data_id"] == group.bk_data_id
    assert payload["is_platform_data_id"] is True

    # 3. CreateCustomTimeSeries
    create_metric = metric_resources.CreateCustomTimeSeries()
    mocker.patch.object(create_metric, "get_space_uid", return_value="bkcc__2")
    metric_get_data_id = mocker.patch.object(create_metric, "get_data_id", return_value=1002)
    create_ts_group = mocker.patch.object(
        metric_resources.api.metadata,
        "create_time_series_group",
        return_value={
            "time_series_group_id": 10,
            "table_id": "demo.ts",
            "bk_data_id": 1002,
            "label": "os",
            "time_series_group_name": "demo_ts",
            "is_split_measurement": True,
        },
    )
    mocker.patch.object(
        metric_resources.CustomTSTable.objects, "create", return_value=mocker.Mock(time_series_group_id=10)
    )
    metric_resources.CreateCustomTimeSeries.perform_request.__wrapped__(
        create_metric,
        {
            "bk_biz_id": 2,
            "name": "demo_ts",
            "scenario": "os",
            "is_platform": False,
            "data_label": "demo_ts",
            "protocol": "prometheus",
            "desc": "",
            "is_split_measurement": True,
            "table_id": "",
            "metric_info_list": [],
            "auto_discover": True,
        },
    )
    assert metric_get_data_id.call_args.kwargs["operator"] == expected_operator
    assert create_ts_group.call_args.args[0]["operator"] == expected_operator

    if lookup_tenant:
        lookup.assert_called_once_with(bk_tenant_id=lookup_tenant, lookup_field="login_name", lookups=login)
    else:
        lookup.assert_not_called()
