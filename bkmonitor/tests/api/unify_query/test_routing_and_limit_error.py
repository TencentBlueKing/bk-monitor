from types import SimpleNamespace

import pytest

from api.unify_query.default import get_unify_query_url
from bkmonitor.data_source.unify_query.query import _truncate_query_statement
from bkmonitor.utils.local import local
from core.drf_resource import api
from core.errors.api import BKAPIError, UnifyQueryLimitError


def test_get_unify_query_url_supports_source_and_space_routing(settings):
    settings.UNIFY_QUERY_URL = "https://default.example.test/"
    settings.UNIFY_QUERY_ROUTING_RULES = [
        {"space_uid": "bkcc__2", "source": "strategy", "url": "https://biz2-alert.example.test/"},
        {"source": ["strategy"], "url": "https://alert.example.test/"},
        {"query_source": "username:tester", "url": "https://tester-explore.example.test/"},
        {"space_type": "bkcc", "space_id": "3", "url": "https://biz3.example.test/"},
    ]

    assert get_unify_query_url("bkcc__2", "strategy:101") == "https://biz2-alert.example.test/"
    assert get_unify_query_url("bkcc__9", "strategy:101") == "https://alert.example.test/"
    assert get_unify_query_url("", "strategy:101") == "https://alert.example.test/"
    assert get_unify_query_url("bkcc__9", "username:tester") == "https://tester-explore.example.test/"
    # 兼容仅传 space_uid 的旧调用签名
    assert get_unify_query_url("bkcc__3") == "https://biz3.example.test/"
    assert get_unify_query_url("bkcc__9", "username:other") == "https://default.example.test/"


def test_unify_query_api_routes_by_query_source_and_parses_limit_error(settings, mocker):
    settings.UNIFY_QUERY_URL = "https://default.example.test/"
    settings.UNIFY_QUERY_ROUTING_RULES = [
        {"source": "strategy", "url": "https://alert.example.test/"},
        {"source": "username", "url": "https://explore.example.test/"},
    ]
    mocker.patch("api.unify_query.default.SpaceApi.get_space_detail", return_value=SimpleNamespace(is_global=False))
    mocker.patch("api.unify_query.default.space_uid_to_bk_tenant_id", return_value="default")
    transport = mocker.patch("api.unify_query.default.requests.request")
    transport.return_value.status_code = 200
    transport.return_value.json.return_value = {"series": []}

    # 策略来源路由到告警集群
    mocker.patch("api.unify_query.default.get_request", return_value=None)
    local.strategy_id = 42
    try:
        api.unify_query.query_data_by_promql(
            bk_biz_ids=[2], promql="up", start="100", end="200", step="60s"
        )
    finally:
        del local.strategy_id
    assert transport.call_args.kwargs["url"] == "https://alert.example.test/query/ts/promql"
    assert transport.call_args.kwargs["headers"]["Bk-Query-Source"] == "strategy:42"

    # 用户来源路由到探索集群，并验证 QUERY_LIMIT_EXCEEDED 映射为 UnifyQueryLimitError（兼容 BKAPIError）
    mocker.patch(
        "api.unify_query.default.get_request",
        return_value=SimpleNamespace(user=SimpleNamespace(username="alice"), biz_id=2),
    )
    transport.return_value.status_code = 400
    transport.return_value.text = (
        '{"trace_id":"t-1","code":"QUERY_LIMIT_EXCEEDED","error":"condition has 20000 values, exceeding limit 10000"}'
    )
    with pytest.raises(UnifyQueryLimitError) as exc_info:
        api.unify_query.query_data_by_promql(
            bk_biz_ids=[2], promql="up", start="100", end="200", step="60s"
        )
    assert transport.call_args.kwargs["url"] == "https://explore.example.test/query/ts/promql"
    assert isinstance(exc_info.value, BKAPIError)
    assert exc_info.value.code == 3301003
    assert exc_info.value.status_code == 400
    assert "超出" in exc_info.value.message

    # 普通 400 错误仍抛普通 BKAPIError，不误判为 UnifyQueryLimitError
    transport.return_value.text = '{"trace_id":"t-2","error":"parse promql error"}'
    with pytest.raises(BKAPIError) as plain_exc:
        api.unify_query.query_data_by_promql(
            bk_biz_ids=[2], promql="up", start="100", end="200", step="60s"
        )
    assert not isinstance(plain_exc.value, UnifyQueryLimitError)


def test_truncate_query_statement():
    assert _truncate_query_statement("short", max_chars=10) == "short"
    assert _truncate_query_statement("0123456789abcdef", max_chars=10) == "0123456789...(truncated, total=16 chars)"
