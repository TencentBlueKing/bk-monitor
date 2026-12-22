# -*- coding: utf-8 -*-
import copy
from unittest import mock

import pytest
from iam.exceptions import AuthAPIError

from apps.iam.handlers.compatible import CompatibleIAM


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


def test_bklog_do_policy_query_by_actions_skips_when_v1_returns_none():
    iam_client = _build_compatible_iam()
    v2_policies = [
        {"action": {"id": "manage_dashboard_v2"}, "condition": {"op": "eq", "field": "space.id", "value": "2"}},
    ]
    iam_client._client.policy_query_by_actions.side_effect = [
        (True, "ok", v2_policies),
        (False, "action not exist", None),
    ]
    req = _DummyRequest({"actions": [{"id": "manage_dashboard_v2"}], "resources": []})

    result = iam_client._do_policy_query_by_actions(req, with_resources=False)

    assert result == v2_policies
    assert iam_client._client.policy_query_by_actions.call_count == 2


def test_bklog_do_policy_query_by_actions_raises_immediately_when_primary_fails():
    iam_client = _build_compatible_iam()
    iam_client._client.policy_query_by_actions.return_value = (False, "iam api error", None)
    req = _DummyRequest({"actions": [{"id": "view_collection_v2"}], "resources": []})

    with pytest.raises(AuthAPIError, match="iam api error"):
        iam_client._do_policy_query_by_actions(req, with_resources=False)

    assert iam_client._client.policy_query_by_actions.call_count == 1


def test_bklog_do_policy_query_by_actions_merges_v1_and_patches_expression():
    iam_client = _build_compatible_iam()
    v2_policies = [{"action": {"id": "view_collection_v2"}, "condition": {}}]
    v1_policies = [
        {
            "action": {"id": "view_collection"},
            "condition": {
                "op": "AND",
                "content": [
                    {"op": "in", "field": "biz.id", "value": ["/biz,2/", 3]},
                    {"op": "any"},
                ],
            },
        }
    ]
    iam_client._client.policy_query_by_actions.side_effect = [
        (True, "ok", v2_policies),
        (True, "ok", v1_policies),
    ]
    req = _DummyRequest(
        {
            "actions": [{"id": "view_collection_v2"}],
            "resources": [
                {
                    "system": "bk_log_search",
                    "type": "space",
                    "id": "2",
                    "attribute": {"_bk_iam_path_": "/space,2/"},
                }
            ],
        }
    )

    result = iam_client._do_policy_query_by_actions(req, with_resources=True)

    v1_call_data = iam_client._client.policy_query_by_actions.call_args_list[1][0][0]
    assert v1_call_data["resources"][0]["system"] == "bk_cmdb"
    assert v1_call_data["resources"][0]["type"] == "biz"
    assert v1_call_data["resources"][0]["attribute"]["_bk_iam_path_"] == "/biz,2/"
    assert result[0]["condition"] == {
        "op": "AND",
        "content": [
            {"op": "in", "field": "space.id", "value": ["/space,2/", 3]},
            {"op": "any"},
        ],
    }
