"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from unittest import TestCase, mock

from django.test import override_settings

from api.cmdb import client as cmdb_client
from api.cmdb.define import Host
from bkm_ipchooser.query.resource import ResourceQueryHelper


class TestCMDBSupplierAccountCompat(TestCase):
    def test_cmdb_base_resource_does_not_inject_default_supplier_account(self):
        resource = cmdb_client.SearchBusiness()
        with mock.patch("api.cmdb.client.get_backend_username", return_value="admin"):
            for value in ("", "0"):
                with override_settings(BK_SUPPLIER_ACCOUNT=value):
                    data = resource.full_request_data({})
                self.assertNotIn("bk_supplier_account", data)

    def test_cmdb_base_resource_preserves_custom_supplier_account(self):
        resource = cmdb_client.SearchBusiness()
        with (
            mock.patch("api.cmdb.client.get_backend_username", return_value="admin"),
            override_settings(BK_SUPPLIER_ACCOUNT="custom_vendor"),
        ):
            data = resource.full_request_data({})

        self.assertEqual(data.get("bk_supplier_account"), "custom_vendor")

    def test_search_object_attribute_always_strips_supplier_account(self):
        resource = cmdb_client.SearchObjectAttribute()
        with (
            mock.patch("api.cmdb.client.get_backend_username", return_value="admin"),
            mock.patch("api.cmdb.client.validate_bk_biz_id", side_effect=lambda x: x),
            override_settings(BK_SUPPLIER_ACCOUNT="custom_vendor"),
        ):
            data = resource.full_request_data({"bk_obj_id": "host", "bk_biz_id": 2})

        self.assertNotIn("bk_supplier_account", data)
        self.assertEqual(data["bk_biz_id"], 2)

    @override_settings(
        CMDB_USE_APIGW=True,
        CMDB_API_BASE_URL="http://localhost/api/bk-cmdb/prod/",
        BK_SUPPLIER_ACCOUNT="",
    )
    def test_apigw_request_url_falls_back_to_default_supplier_account_without_mutating_params(self):
        resource = cmdb_client.GetBizInternalModule()
        params = {"bk_biz_id": 2}
        url = resource.get_request_url(params)
        self.assertTrue(url.endswith("/api/v3/topo/internal/0/2"))
        self.assertNotIn("bk_supplier_account", params)

    def test_host_fields_and_ipchooser_exclude_supplier_account(self):
        self.assertNotIn("bk_supplier_account", Host.Fields)

        captured = {}

        def _fake_batch_request(func, params):
            captured["params"] = params
            return []

        with mock.patch("bkm_ipchooser.query.resource.batch_request", side_effect=_fake_batch_request):
            ResourceQueryHelper.fetch_biz_hosts(bk_biz_id=2)

        self.assertNotIn("bk_supplier_account", captured["params"]["fields"])
