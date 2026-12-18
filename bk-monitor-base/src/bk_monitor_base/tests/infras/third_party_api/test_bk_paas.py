"""蓝鲸应用集群命名空间接口：调用失败必须抛出，不能与"没有集群资源"的空列表混淆。"""

from typing import Any

import pytest

from bk_monitor_base.infras.third_party_api.bk_paas import api
from bk_monitor_base.infras.third_party_api.errors import BkApiError


def _answer_with(monkeypatch: pytest.MonkeyPatch, answer: Any) -> None:
    """让底层客户端返回给定结果；结果为异常时抛出。"""

    def fake_client(bk_tenant_id: str, params: dict[str, Any]) -> Any:
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(api, "get_app_cluster_namespace_client", fake_client)


@pytest.mark.parametrize(
    "error",
    [
        BkApiError(module="bk_paas", action="get_app_cluster_namespace", method="GET", url="", message="timeout"),
        ConnectionError("refused"),
    ],
)
def test_call_failure_is_raised(monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    """网关错误、超时、鉴权失败、应用不存在等调用失败原样抛出，不返回任何列表。"""
    _answer_with(monkeypatch, error)

    with pytest.raises(type(error)):
        api.get_app_cluster_namespace(bk_tenant_id="tenant-a", app_code="demo-app")


@pytest.mark.parametrize(
    "answer",
    [None, {"data": []}, [{"namespace": "bkapp-demo-app-prod"}], ["bkapp-demo-app-prod"]],
)
def test_unrecognized_response_is_rejected(monkeypatch: pytest.MonkeyPatch, answer: Any) -> None:
    """不是集群命名空间列表的返回不能当作结果使用。"""
    _answer_with(monkeypatch, answer)

    with pytest.raises(ValueError):
        api.get_app_cluster_namespace(bk_tenant_id="tenant-a", app_code="demo-app")


@pytest.fixture
def namespace_gateway(monkeypatch: pytest.MonkeyPatch) -> str:
    """让命名空间查询直连测试网关，保留客户端的请求及响应处理。"""
    root = "https://bkpaas3.example.test/prod"
    config = api.get_app_cluster_namespace_client.config.blueking
    monkeypatch.setattr(config, "esb_enabled", False)
    monkeypatch.setattr(config, "paasv3_apigw_base_url", root)
    monkeypatch.setattr(config, "api_configs", {})
    return f"{root}/system/bkapps/applications/demo-app/cluster_namespaces/"


@pytest.mark.parametrize("wrapped", [False, True])
@pytest.mark.parametrize(
    "answer",
    [[], [{"bcs_cluster_id": "BCS-K8S-00001", "namespace": "bkapp-demo-app-prod", "environment": "prod"}]],
)
def test_explicit_answer_is_returned(
    requests_mock: Any, namespace_gateway: str, wrapped: bool, answer: list[dict[str, Any]]
) -> None:
    """直连网关的裸数组和标准包装都保留空列表与非空列表的语义。"""
    requests_mock.get(namespace_gateway, json={"result": True, "data": answer} if wrapped else answer)

    assert api.get_app_cluster_namespace(bk_tenant_id="tenant-a", app_code="demo-app") == answer


@pytest.mark.parametrize("status", [200, 502])
def test_namespace_gateway_failure_is_raised(requests_mock: Any, namespace_gateway: str, status: int) -> None:
    """HTTP 或业务失败时，即使响应携带空列表，也不能清除空间已有的命名空间。"""
    requests_mock.get(namespace_gateway, status_code=status, json={"result": False, "message": "error", "data": []})

    with pytest.raises(BkApiError):
        api.get_app_cluster_namespace(bk_tenant_id="tenant-a", app_code="demo-app")


@pytest.mark.parametrize("multi", [False, True])
@pytest.mark.parametrize(
    ("switch", "template", "override", "expected"),
    [
        (None, "", "", None),
        ("true", "", "", None),
        ("false", "", "", "https://api.example.test/api/bkpaas3/prod"),
        ("false", "https://{api_name}.example.test/", "", "https://bkpaas3.example.test/prod"),
        ("false", "", "https://custom.example.test/", "https://custom.example.test"),
    ],
)
def test_namespace_gateway(
    monkeypatch: pytest.MonkeyPatch,
    requests_mock: Any,
    multi: bool,
    switch: str | None,
    template: str,
    override: str,
    expected: str | None,
) -> None:
    """显式禁用时向网关发送完整路径，未设置时保留两种租户原有的行为。"""
    from bk_monitor_base.config import get_config
    from bk_monitor_base.config.blueking import BlueKingConfig
    from bk_monitor_base.infras.third_party_api.bk_paas.client import GetAppClusterNamespace

    monkeypatch.delenv("BKPAAS_ESB_ENABLED", raising=False)
    if switch is not None:
        monkeypatch.setenv("BKPAAS_ESB_ENABLED", switch)
    monkeypatch.setenv("BK_COMPONENT_API_URL", "https://api.example.test")
    monkeypatch.setenv("BKAPP_PAASV3_APIGW_BASE_URL", override)
    monkeypatch.setenv("BK_API_URL_TMPL", template)
    config = get_config().model_copy(update={"blueking": BlueKingConfig(enable_multi_tenancy=multi, api_configs={})})
    params = {"app_code": "demo"}
    client = GetAppClusterNamespace(config=config)
    if expected is None and multi:
        url = "https://api.example.test"
    else:
        root = expected or "https://api.example.test/api/c/compapi/v2/bk_paas"
        url = root + "/system/bkapps/applications/demo/cluster_namespaces/"
    requests_mock.get(url, json={"result": True, "data": []})

    assert client.request(bk_tenant_id="tenant-a", user_params={}, params=params) == []
    if expected is not None or not multi:
        assert "app_code" not in requests_mock.last_request.qs
