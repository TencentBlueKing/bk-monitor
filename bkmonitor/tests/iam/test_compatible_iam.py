# -*- coding: utf-8 -*-
import copy
from unittest import mock

import pytest
from iam import Action, MultiActionRequest, Resource, Subject
from iam.exceptions import AuthAPIError

from bkmonitor.iam import compatible as compatible_module
from bkmonitor.iam.compatible import CompatibleIAM
from bkmonitor.iam.drf import batch_create_instance


class _SingleArgLogger:
    """Match common.log.logger_traceback single-message signature."""

    def __init__(self):
        self.warnings = []
        self.debugs = []

    def debug(self, message=""):
        self.debugs.append(message)

    def warning(self, message=""):
        self.warnings.append(message)


class _DummyRequest:
    def __init__(self, payload):
        self._payload = payload

    def to_dict(self):
        return copy.deepcopy(self._payload)


def _build_compatible_iam():
    iam_client = CompatibleIAM("app_code", "app_secret", "http://iam.example.test", "http://paas.example.test")
    iam_client.in_compatibility_mode = mock.Mock(return_value=True)
    iam_client._client = mock.Mock()
    return iam_client


def test_do_policy_query_by_actions_skips_when_v1_returns_none(monkeypatch):
    strict_logger = _SingleArgLogger()
    monkeypatch.setattr(compatible_module, "logger", strict_logger)
    iam_client = _build_compatible_iam()
    v2_policies = [
        {
            "action": {"id": "manage_apm_application_v2"},
            "condition": {"op": "eq", "field": "apm_application.id", "value": "1"},
        },
        {
            "action": {"id": "view_apm_application_v2"},
            "condition": {"op": "in", "field": "apm_application.id", "value": ["1", "2"]},
        },
    ]
    iam_client._client.policy_query_by_actions.side_effect = [
        (True, "ok", v2_policies),
        (False, "action not exist", None),
    ]
    req = MultiActionRequest(
        system="bk_monitorv3",
        subject=Subject("user", "tester"),
        actions=[Action("manage_apm_application_v2"), Action("view_apm_application_v2")],
        resources=[],
        environment=None,
    )
    resources = [
        [Resource("bk_monitorv3", "apm_application", "1", {})],
        [Resource("bk_monitorv3", "apm_application", "2", {})],
        [Resource("bk_monitorv3", "apm_application", "3", {})],
    ]

    result = iam_client.batch_resource_multi_actions_allowed(req, resources)

    assert result == {
        "1": {"manage_apm_application_v2": True, "view_apm_application_v2": True},
        "2": {"manage_apm_application_v2": False, "view_apm_application_v2": True},
        "3": {"manage_apm_application_v2": False, "view_apm_application_v2": False},
    }
    assert iam_client._client.policy_query_by_actions.call_count == 2
    v1_call_data = iam_client._client.policy_query_by_actions.call_args_list[1][0][0]
    assert v1_call_data["actions"] == [{"id": "manage_apm_application"}, {"id": "view_apm_application"}]
    assert len(strict_logger.warnings) == 1
    assert "action not exist" in strict_logger.warnings[0]


def test_do_policy_query_by_actions_empty_v1_ok_does_not_warn(monkeypatch):
    strict_logger = _SingleArgLogger()
    monkeypatch.setattr(compatible_module, "logger", strict_logger)
    iam_client = _build_compatible_iam()
    v2_policies = [
        {"action": {"id": "view_business_v2"}, "condition": {"op": "eq", "field": "space.id", "value": "2"}},
    ]
    iam_client._client.policy_query_by_actions.side_effect = [
        (True, "ok", v2_policies),
        (True, "ok", []),
    ]
    req = _DummyRequest({"actions": [{"id": "view_business_v2"}], "resources": []})

    result = iam_client._do_policy_query_by_actions(req, with_resources=False)

    assert result == v2_policies
    assert strict_logger.warnings == []


def test_do_policy_query_by_actions_raises_immediately_when_primary_fails():
    iam_client = _build_compatible_iam()
    iam_client._client.policy_query_by_actions.return_value = (False, "iam api error", None)
    req = _DummyRequest({"actions": [{"id": "view_apm_application_v2"}], "resources": []})

    with pytest.raises(AuthAPIError, match="iam api error"):
        iam_client._do_policy_query_by_actions(req, with_resources=False)

    assert iam_client._client.policy_query_by_actions.call_count == 1


def test_do_policy_query_by_actions_merges_v1_and_evaluates_end_to_end():
    iam_client = _build_compatible_iam()
    v2_policies = [
        {
            "action": {"id": "view_business_v2"},
            "condition": {"op": "eq", "field": "space.id", "value": "2"},
        },
        {
            "action": {"id": "view_host_v2"},
            "condition": {},
        },
    ]
    v1_policies = [
        {
            "action": {"id": "view_business"},
            "condition": {"op": "eq", "field": "biz.id", "value": "3"},
        },
        {
            "action": {"id": "view_host"},
            "condition": {
                "op": "AND",
                "content": [
                    {"op": "in", "field": "biz.id", "value": ["2", "3"]},
                    {"op": "any", "field": "biz.id", "value": []},
                ],
            },
        },
    ]
    iam_client._client.policy_query_by_actions.side_effect = [
        (True, "ok", v2_policies),
        (True, "ok", v1_policies),
    ]
    req = MultiActionRequest(
        system="bk_monitorv3",
        subject=Subject("user", "tester"),
        actions=[Action("view_business_v2"), Action("view_host_v2")],
        resources=[],
        environment=None,
    )
    resources = [
        [Resource("bk_monitorv3", "space", "2", {})],
        [Resource("bk_monitorv3", "space", "3", {})],
        [Resource("bk_monitorv3", "space", "99", {})],
    ]

    result = iam_client.batch_resource_multi_actions_allowed(req, resources)

    assert result == {
        "2": {"view_business_v2": True, "view_host_v2": True},
        "3": {"view_business_v2": True, "view_host_v2": True},
        "99": {"view_business_v2": False, "view_host_v2": False},
    }


def test_do_policy_query_by_actions_patches_v1_resources_when_with_resources_true():
    iam_client = _build_compatible_iam()
    v2_policies = [{"action": {"id": "view_business_v2"}, "condition": {}}]
    iam_client._client.policy_query_by_actions.side_effect = [
        (True, "ok", v2_policies),
        (True, "ok", []),
    ]
    req = _DummyRequest(
        {
            "actions": [{"id": "view_business_v2"}],
            "resources": [
                {
                    "system": "bk_monitorv3",
                    "type": "space",
                    "id": "2",
                    "attribute": {"_bk_iam_path_": "/space,2/"},
                }
            ],
        }
    )

    iam_client._do_policy_query_by_actions(req, with_resources=True)

    v1_call_data = iam_client._client.policy_query_by_actions.call_args_list[1][0][0]
    assert v1_call_data["resources"][0]["system"] == "bk_cmdb"
    assert v1_call_data["resources"][0]["type"] == "biz"
    assert v1_call_data["resources"][0]["attribute"]["_bk_iam_path_"] == "/biz,2/"


def test_do_policy_query_skips_failed_v1_query(monkeypatch):
    strict_logger = _SingleArgLogger()
    monkeypatch.setattr(compatible_module, "logger", strict_logger)
    iam_client = _build_compatible_iam()
    v2_policy = {"op": "eq", "field": "apm_application.id", "value": "1"}
    iam_client._client.policy_query.side_effect = [
        (True, "ok", v2_policy),
        (False, "action not exist", {"unexpected": "ignored"}),
    ]
    req = _DummyRequest({"action": {"id": "view_apm_application_v2"}, "resources": []})

    result = iam_client._do_policy_query(req, with_resources=False)

    assert result == v2_policy
    assert len(strict_logger.warnings) == 1
    assert "view_apm_application" in strict_logger.warnings[0]


def test_patch_policy_expression_handles_and_list_any_and_non_string():
    iam_client = _build_compatible_iam()
    expr = {
        "op": "AND",
        "content": [
            {"op": "eq", "field": "biz.id", "value": 2},
            {"op": "in", "field": "host._bk_iam_path_", "value": ["/biz,2/", 99]},
            {"op": "any", "field": "biz.id", "value": []},
            {"op": "any"},
        ],
    }

    iam_client._patch_policy_expression(expr)

    assert expr == {
        "op": "AND",
        "content": [
            {"op": "eq", "field": "space.id", "value": 2},
            {"op": "in", "field": "host._bk_iam_path_", "value": ["/space,2/", 99]},
            {"op": "any", "field": "space.id", "value": []},
            {"op": "any"},
        ],
    }


class _DummyFuture:
    def __init__(self, value):
        self._value = value

    def get(self):
        return self._value


class _DummyPool:
    def __init__(self):
        self.closed = False
        self.joined = False

    def apply_async(self, func, kwds=None):
        return _DummyFuture(func(**(kwds or {})))

    def close(self):
        self.closed = True

    def join(self):
        self.joined = True


@mock.patch("bkmonitor.iam.drf.logger")
@mock.patch("bkmonitor.iam.drf.ThreadPool")
def test_batch_create_instance_without_none_futures_and_closes_pool(pool_cls, logger_mock):
    dummy_pool = _DummyPool()
    pool_cls.return_value = dummy_pool
    resource_meta = mock.Mock()
    resource_meta.create_simple_instance.side_effect = lambda instance_id, attribute: (instance_id, attribute)

    resources = batch_create_instance(
        [{"id": 1, "bk_biz_id": 2}, {"id": 0, "bk_biz_id": 2}, {"id": 2, "space_uid": "bkcc__2"}],
        resource_meta,
    )

    assert resources == [[(1, {"bk_biz_id": 2})], [(2, {"space_uid": "bkcc__2"})]]
    logger_mock.error.assert_not_called()
    assert dummy_pool.closed is True
    assert dummy_pool.joined is True


@mock.patch("bkmonitor.iam.drf.logger")
@mock.patch("bkmonitor.iam.drf.ThreadPool")
def test_batch_create_instance_with_custom_func_and_closes_pool(pool_cls, logger_mock):
    dummy_pool = _DummyPool()
    pool_cls.return_value = dummy_pool

    resources = batch_create_instance(
        [{"id": 10, "name": "demo"}],
        mock.Mock(),
        instance_create_func=lambda id, name: (id, name),
    )

    assert resources == [[(10, "demo")]]
    logger_mock.error.assert_not_called()
    assert dummy_pool.closed is True
    assert dummy_pool.joined is True


@mock.patch("bkmonitor.iam.drf.ThreadPool")
def test_batch_create_instance_empty_list_skips_pool(pool_cls):
    assert batch_create_instance([], mock.Mock()) == []
    pool_cls.assert_not_called()
