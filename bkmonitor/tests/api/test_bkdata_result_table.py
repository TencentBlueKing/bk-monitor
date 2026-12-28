"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import json

import pytest

from api.bkdata import default as bkdata
from api.bkdata import result_table
from bkmonitor.utils.cache import UsingCache
from core.drf_resource import api


def resource(biz_id, name, *storages):
    return {
        "metadata": {
            "tenant": "alpha",
            "namespace": "example",
            "name": name,
            "labels": {"result_table_id": f"{biz_id}_{name}"},
        },
        "spec": {"bizId": biz_id, "dataType": "log", "fields": []},
        "storages": dict.fromkeys(storages, {}),
    }


@pytest.fixture
def v4(settings):
    settings.ENABLE_BKBASE_RESULT_TABLE_V4 = True
    settings.ENABLE_MULTI_TENANT_MODE = True


@pytest.mark.parametrize("bulk", [False, True])
def test_v4_list(v4, mocker, bulk):
    namespaces = mocker.patch.object(
        bkdata._ResultTableNamespaces,
        "request",
        return_value=[
            {"metadata": {"name": "first"}},
            {"metadata": {"name": "second"}},
        ],
    )
    other = resource(2, "other", "tspider")
    filtered = resource(1, "filtered", "hdfs")
    queryset = resource(1, "hidden", "tspider")
    queryset["metadata"]["labels"]["processing_type"] = "queryset"
    page = mocker.patch.object(
        bkdata._ResultTablePage,
        "request",
        side_effect=[
            [other, filtered],
            [resource(1, "chosen", "tspider", "hdfs"), queryset],
            [],
            [resource(1, "last", "tspider")],
        ],
    )
    query = api.bkdata.bulk_list_result_table if bulk else api.bkdata.list_result_table
    tables = query.request(
        bk_tenant_id="alpha", bk_biz_id=["1"] if bulk else 1, storages=["databus_tspider"], page_size=2
    )
    namespaces.assert_called_once_with(bk_tenant_id="alpha", tenant="alpha")
    assert [(c.kwargs["namespace"], c.kwargs["page"]) for c in page.call_args_list] == [
        ("first", 1),
        ("first", 2),
        ("first", 3),
        ("second", 1),
    ]
    assert [t["result_table_id"] for t in tables] == ["1_chosen", "1_last"]
    assert tables[0]["result_table_name"] == "chosen"
    assert set(tables[0]["storages"]) == {"tspider", "hdfs"}


def test_v4_single_tenant_page(v4, mocker, settings):
    settings.ENABLE_MULTI_TENANT_MODE = False
    mocker.patch.object(bkdata._ResultTablePage, "_need_cache_wrap", return_value=False)
    mocker.patch.object(bkdata._ResultTableNamespaces, "_need_cache_wrap", return_value=False)
    calls = []

    def fetch(self, data):
        calls.append((self.get_request_url(data), data))
        if len(calls) == 1:
            return [{"metadata": {"name": "first"}}]
        return [resource(1, "no_storage")]

    mocker.patch.object(bkdata.APIResource, "perform_request", fetch)
    tables = bkdata.ListResultTableResource().request(bk_biz_id=1, bk_tenant_id="system")
    assert calls[0][0].endswith("/system/v4/tenants/default/namespaces/")
    assert calls[1][0].endswith("/v4/namespaces/first/resulttables/")
    assert calls[1][1]["page_size"] == 500
    assert "mysql" in calls[1][1]["storages"].split(",")
    assert tables[0]["storages"] == {}


@pytest.mark.parametrize("multi_tenant,tenant", [(False, "default"), (True, "alpha")])
def test_namespace_list_can_check_current_ownership(settings, mocker, multi_tenant, tenant):
    settings.ENABLE_MULTI_TENANT_MODE = multi_tenant
    cached = mocker.patch.object(UsingCache, "_cached", return_value=[])
    fetch = mocker.patch.object(bkdata._ResultTableNamespaces, "perform_request", autospec=True, return_value=[])

    bkdata.list_bkbase_namespaces("alpha", use_cache=False)

    cached.assert_not_called()
    fetch.assert_called_once()
    client, data = fetch.call_args.args
    assert client.get_request_url(data).endswith(f"/system/v4/tenants/{tenant}/namespaces/")
    assert client.bk_tenant_id == "alpha"

    bkdata.list_bkbase_namespaces("alpha")
    cached.assert_called_once()
    fetch.assert_called_once()


def test_v4_fields():
    rt = resource(1, "sample")
    rt["spec"]["fields"] = [
        {"field_name": "price", "field_type": "float", "field_alias": "Price"},
        {"field_name": "PRICE", "field_type": "float"},
        {"field_name": "attr", "field_type": "object", "is_dimension": True},
        {"field_name": "thedate", "field_type": "string"},
    ]
    fields = result_table.table_info(rt, "1_sample")["fields"]
    assert [(f["field_name"], f["field_type"], f["is_dimension"]) for f in fields] == [
        ("price", "double", False),
        ("attr", "string", True),
    ]
    assert fields[0]["field_alias"] == "Price"
    rt["spec"] = {"bizId": 1, "dataType": "metric"}
    assert [f["field_name"] for f in result_table.table_info(rt, "1_sample")["fields"]] == [
        "time",
        "value",
        "dimensions",
        "metric",
    ]


def test_v4_detail(v4, mocker):
    rt = resource(1, "sample")
    rt["status"] = {
        "related": [
            {
                "kind": kind,
                "metadata": {},
                "spec": {"storage": {"name": name}, "expires": "2d", "storage_config": {"expires": "5d"}},
                "status": {"related": [{"metadata": {"name": name}, "spec": {"internal": "omit"}}]},
            }
            for kind, name in [("VmStorageBinding", "metrics"), ("DorisBinding", "profiles")]
        ]
    }
    detail_urls = []

    def fetch_detail(self, data):
        detail_urls.append(self.get_request_url(data))
        return rt

    fetch = mocker.patch.object(bkdata.APIResource, "perform_request", side_effect=fetch_detail, autospec=True)
    data = bkdata.GetResultTableResource().request(bk_tenant_id="alpha", result_table_id="1_sample")
    assert detail_urls[0].endswith("/system/v4/result_tables/1_sample/")
    assert fetch.call_args.args[1]["tenant"] == "alpha"
    assert data["storages"]["vm"]["storage_cluster"]["cluster_name"] == "metrics"
    assert data["storages"]["doris"]["expires"] == "5d"
    assert json.loads(data["storages"]["vm"]["storage_cluster"]["expires"])["list_expire"][0]["value"] == "2d"
    assert "internal" not in str(data)
    fields_only = bkdata.GetResultTableResource().request(
        bk_tenant_id="alpha", result_table_id="1_sample", related=["fields"]
    )
    assert "storages" not in fields_only
    assert not bkdata.GetResultTableResource().request(bk_tenant_id="beta", result_table_id="1_sample")


def test_v3_switch(settings, mocker):
    settings.ENABLE_BKBASE_RESULT_TABLE_V4 = False
    fetch = mocker.patch.object(
        bkdata.APIResource,
        "perform_request",
        return_value=[{"storages": {"mysql": {"active": False}}}, {"storages": {"mysql": {"active": True}}}],
    )
    assert len(bkdata.BulkListResultTableResource().perform_request({"page_size": 5, "storages": ["mysql"]})) == 1
    fetch.return_value = {"result_table_id": "1_sample"}
    assert bkdata.GetResultTableResource().request(result_table_id="1_sample") == fetch.return_value
