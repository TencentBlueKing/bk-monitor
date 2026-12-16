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
from core.errors.api import BKAPIError
from metadata import models
from metadata.resources.resources import SyncBkBaseRtMetaByBizIdResource
from metadata.task.bkbase import sync_bkbase_rt_meta_info_all


@pytest.mark.django_db(databases="__all__")
def test_sync_v4_pages_by_tenant(settings, mocker):
    settings.ENABLE_MULTI_TENANT_MODE = True
    settings.ENABLE_BKBASE_RESULT_TABLE_V4 = True
    settings.ENABLE_SYNC_BKBASE_META_TASK = True
    settings.SYNC_BKBASE_META_BLACK_BIZ_ID_LIST = ["4"]
    settings.SYNC_BKBASE_META_SUPPORTED_STORAGE_TYPES = ["mysql"]
    for biz_id, tenant in [(1, "alpha"), (2, "alpha"), (3, "beta"), (4, "hidden")]:
        models.Space.objects.create(
            bk_tenant_id=tenant,
            space_type_id="bkcc",
            space_id=str(biz_id),
            space_name=f"space{biz_id}",
            space_code=f"s{biz_id}",
            status="normal",
        )

    namespaces = mocker.patch.object(
        bkdata._ResultTableNamespaces, "request", return_value=[{"metadata": {"name": "example"}}]
    )

    def fetch(bk_tenant_id, **kwargs):
        biz_ids = [1, 2] if bk_tenant_id == "alpha" else [3]
        return [
            {
                "metadata": {
                    "name": "sample",
                    "namespace": "example",
                    "labels": {"result_table_id": f"{biz_id}_sample"},
                },
                "spec": {"bizId": biz_id, "fields": [{"field_name": "value", "field_type": "double"}]},
                "storages": {"mysql": {}, "hdfs": {}},
            }
            for biz_id in biz_ids
        ]

    mocker.patch.object(bkdata._ResultTablePage, "request", side_effect=fetch)
    sync_bkbase_rt_meta_info_all.__wrapped__()
    assert sorted(c.kwargs["tenant"] for c in namespaces.call_args_list) == ["alpha", "beta"]
    SyncBkBaseRtMetaByBizIdResource().perform_request({"bk_biz_id": "1", "bk_tenant_id": "alpha"})
    for biz_id, tenant in [(1, "alpha"), (2, "alpha"), (3, "beta")]:
        key = {"table_id": f"{biz_id}_sample.__default__", "bk_tenant_id": tenant}
        assert models.ResultTable.objects.get(**key).bk_biz_id == biz_id
        assert models.ResultTableField.objects.get(**key, field_name="value").tag == "metric"
        option = models.ResultTableOption.objects.get(**key, name="bkbase_rt_storage_types")
        assert set(json.loads(option.value)) == {"mysql", "hdfs"}


@pytest.mark.django_db(databases="__all__")
def test_sync_v4_continues_after_tenant_page_failure(settings, mocker):
    settings.ENABLE_SYNC_BKBASE_META_TASK = True
    settings.ENABLE_BKBASE_RESULT_TABLE_V4 = True
    settings.ENABLE_MULTI_TENANT_MODE = True
    settings.SYNC_BKBASE_META_SUPPORTED_STORAGE_TYPES = ["mysql"]
    spaces = mocker.patch.object(models.Space.objects, "filter").return_value.exclude.return_value
    spaces.values_list.return_value = [("alpha", "1"), ("beta", "2")]
    mocker.patch.object(bkdata._ResultTableNamespaces, "request", return_value=[{"metadata": {"name": "example"}}])
    page = mocker.patch.object(
        bkdata._ResultTablePage,
        "request",
        side_effect=[
            BKAPIError(result="timeout"),
            [
                {
                    "metadata": {"name": "sample", "namespace": "example", "labels": {"result_table_id": "2_sample"}},
                    "spec": {"bizId": 2},
                    "storages": {"mysql": {}},
                }
            ],
        ],
    )
    log = mocker.patch("metadata.task.bkbase.logger.exception")

    sync_bkbase_rt_meta_info_all.__wrapped__()

    assert [call.kwargs["bk_tenant_id"] for call in page.call_args_list] == ["alpha", "beta"]
    log.assert_called_once_with(mocker.ANY, "alpha")
    assert models.ResultTable.objects.filter(bk_tenant_id="beta", table_id="2_sample.__default__").exists()
