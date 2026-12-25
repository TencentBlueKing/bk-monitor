"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from unittest.mock import PropertyMock

import elasticsearch
import elasticsearch5
import elasticsearch6
import pytest

from kernel_api.resource.query import QueryEsResource
from metadata.models import ESStorage, ResultTable
from query_api.resources import GetEsDataResource

TABLE_ID = "demo.events"
OWN_INDICES = ["v2_demo_events_20260101_0", "v2_demo_events_20260101_1", "v2_demo_events_20260102_0"]
DAY_PATTERNS = ["v2_demo_events_20260101_*", "v2_demo_events_20260102_*"]
OTHER_INDEX = "v2_demo_events_extra_20260101_0"
SAME_DAY_COLLISION = "v2_demo_events_20260101_extra_20260101_0"


@pytest.fixture
def es_storage(mocker):
    storage = ESStorage(table_id=TABLE_ID)
    storage.es_client = mocker.Mock()
    return storage


@pytest.fixture(params=["no_own_indices", "no_date_conflict", "same_day_conflict"])
def expected_targets(es_storage, request):
    names = [OTHER_INDEX]
    if request.param == "same_day_conflict":
        names.append(SAME_DAY_COLLISION)
    if request.param != "no_own_indices":
        names.extend(OWN_INDICES)
    es_storage.es_client.cat.indices.return_value = [{"index": name} for name in names]
    return {
        "no_own_indices": [],
        "no_date_conflict": DAY_PATTERNS,
        "same_day_conflict": [*OWN_INDICES[:2], DAY_PATTERNS[1]],
    }[request.param]


@pytest.mark.parametrize(("version", "window"), [(7, (1, 2)), (6, (1, 2)), (7, (None, None))])
def test_tag_values_uses_safe_daily_targets_for_composite(es_storage, expected_targets, version, window, mocker):
    mocker.patch.object(ESStorage, "es_version", new_callable=PropertyMock, return_value=version)
    use_composite = version == 7 and window[0] is not None
    key = {"value": "own-value"} if use_composite else "own-value"
    es_storage.es_client.search.return_value = {"aggregations": {"field_values": {"buckets": [{"key": key}]}}}

    values = es_storage.get_tag_values("target", *window)

    es_storage.es_client.cat.indices.assert_called_once_with(index="v2_demo_events_*", format="json")
    if not expected_targets:
        assert values == []
        es_storage.es_client.search.assert_not_called()
    elif use_composite:
        assert values == ["own-value"]
        es_storage.es_client.search.assert_called_once()
        assert es_storage.es_client.search.call_args.kwargs["index"] == ",".join(expected_targets)
    else:
        assert values == ["own-value"] * len(OWN_INDICES)
        assert [call.kwargs["index"] for call in es_storage.es_client.search.call_args_list] == OWN_INDICES


@pytest.fixture
def query_es(es_storage, mocker):
    cluster_config = {"domain_name": "es.test", "port": 9200, "is_ssl_verify": True, "schema": "https", "version": "7"}
    mocker.patch.object(
        ESStorage,
        "consul_config",
        new_callable=PropertyMock,
        return_value={"cluster_config": cluster_config, "auth_info": {}},
    )
    mocker.patch.object(ResultTable, "get_result_table")
    mocker.patch.object(QueryEsResource, "get_storage", return_value=es_storage)
    mocker.patch("query_api.resources.get_client_by_datasource_info", return_value=es_storage.es_client)
    es_storage.es_client.search.return_value = {"hits": {"total": 1, "hits": []}}

    def perform_query(use_full_index_names=False):
        return QueryEsResource().perform_request(
            {
                "bk_tenant_id": "system",
                "table_id": TABLE_ID,
                "query_body": {"size": 0},
                "use_full_index_names": use_full_index_names,
                "is_index_prefix": False,
            }
        )

    return perform_query


@pytest.mark.parametrize("use_full_index_names", [False, True])
def test_query_es_merges_days_without_conflicts(es_storage, query_es, expected_targets, use_full_index_names):
    result = query_es(use_full_index_names)

    es_storage.es_client.cat.indices.assert_called_once_with(index="v2_demo_events_*", format="json")
    if expected_targets:
        assert result == {"hits": {"total": 1, "hits": []}}
        es_storage.es_client.search.assert_called_once_with(index=",".join(expected_targets), body={"size": 0})
    else:
        assert result == {"hits": {"total": 0, "hits": []}}
        es_storage.es_client.search.assert_not_called()


def test_default_external_query_keeps_original_target(es_storage, query_es):
    es_storage.need_create_index = False

    query_es()

    es_storage.es_client.cat.indices.assert_not_called()
    es_storage.es_client.search.assert_called_once_with(index=f"{TABLE_ID}*", body={"size": 0})


@pytest.mark.parametrize(
    ("version", "client"), [("5.4.0", elasticsearch5), ("6.8.0", elasticsearch6), ("9.0.0", elasticsearch)]
)
def test_search_path_has_no_document_type(version, client, mocker):
    # ES 8 起 /<索引>/_doc/_search 是写入 ID 为 _search 的文档，查询只能走 /<索引>/_search
    send = mocker.patch.object(client.Transport, "perform_request", return_value={"hits": {"total": 0, "hits": []}})

    GetEsDataResource().request(
        index_name="v2_demo_events",
        index_names=OWN_INDICES[:1],
        query_body={"size": 0},
        datasource_info={"domain_name": "es.test", "port": 9200, "version": version, "auth_info": {}},
    )

    assert send.call_args.args[1] == f"/{OWN_INDICES[0]}/_search"
