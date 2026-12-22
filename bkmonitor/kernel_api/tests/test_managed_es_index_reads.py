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

import pytest

from kernel_api.resource.query import QueryEsResource
from metadata.models import ESStorage, ResultTable

TABLE_ID = "demo.events"
OWN_INDEX = "v2_demo_events_20260101_0"
OTHER_INDEX = "v2_demo_events_20260101_extra_20260101_0"


@pytest.fixture
def es_storage(mocker, has_own_index):
    storage = ESStorage(table_id=TABLE_ID)
    storage.es_client = mocker.Mock()
    rows = [{"index": OTHER_INDEX}]
    if has_own_index:
        rows.append({"index": OWN_INDEX})
    storage.es_client.cat.indices.return_value = rows
    return storage


@pytest.mark.parametrize("has_own_index", [True, False])
@pytest.mark.parametrize(("version", "window"), [(7, (1, 2)), (6, (1, 2)), (7, (None, None))])
def test_tag_values_searches_only_own_indices(es_storage, has_own_index, version, window, mocker):
    mocker.patch.object(ESStorage, "es_version", new_callable=PropertyMock, return_value=version)
    key = {"value": "own-value"} if version == 7 and window[0] is not None else "own-value"
    es_storage.es_client.search.return_value = {"aggregations": {"field_values": {"buckets": [{"key": key}]}}}

    values = es_storage.get_tag_values("target", *window)

    es_storage.es_client.cat.indices.assert_called_once_with(index="v2_demo_events_*", format="json")
    if has_own_index:
        assert values == ["own-value"]
        es_storage.es_client.search.assert_called_once()
        assert es_storage.es_client.search.call_args.kwargs["index"] == OWN_INDEX
    else:
        assert values == []
        es_storage.es_client.search.assert_not_called()


@pytest.mark.parametrize("has_own_index", [True, False])
@pytest.mark.parametrize("use_full_index_names", [False, True])
def test_query_es_searches_only_own_indices(es_storage, has_own_index, use_full_index_names, mocker):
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
    payload = {"hits": {"total": 1, "hits": []}}
    es_storage.es_client.search.return_value = payload

    result = QueryEsResource().perform_request(
        {
            "bk_tenant_id": "system",
            "table_id": TABLE_ID,
            "query_body": {"size": 0},
            "use_full_index_names": use_full_index_names,
            "is_index_prefix": False,
        }
    )

    es_storage.es_client.cat.indices.assert_called_once_with(index="v2_demo_events_*", format="json")
    if has_own_index:
        assert result == payload
        es_storage.es_client.search.assert_called_once_with(index=OWN_INDEX, doc_type="_doc", body={"size": 0})
    else:
        assert result == {"hits": {"total": 0, "hits": []}}
        es_storage.es_client.search.assert_not_called()
