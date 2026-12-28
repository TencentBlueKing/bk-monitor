"""
Tencent is pleased to support the open source community by making BK-LOG 蓝鲸日志平台 available.
Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
BK-LOG 蓝鲸日志平台 is licensed under the MIT License.
License for BK-LOG 蓝鲸日志平台:
--------------------------------------------------------------------
Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
documentation files (the "Software"), to deal in the Software without restriction, including without limitation
the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software,
and to permit persons to whom the Software is furnished to do so, subject to the following conditions:
The above copyright notice and this permission notice shall be included in all copies or substantial
portions of the Software.
THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT
LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN
NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY,
WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE
SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
"""

from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from django.test import override_settings

from apps.api.modules.cc import CCDataAPI, filter_bk_field_prefix_before, get_supplier_account_before
from apps.log_databus.handlers.collector.host import HostCollectorHandler
from apps.log_search.constants import CMDB_HOST_SEARCH_FIELDS
from bkm_ipchooser.query.resource import ResourceQueryHelper


class TestBkSupplierAccountCompat(TestCase):
    def test_get_supplier_account_before_does_not_inject_default_supplier_account(self):
        with (
            patch("apps.api.modules.cc.add_esb_info_before_request", side_effect=lambda p: dict(p)),
            patch("apps.api.modules.cc.adapt_non_bkcc", side_effect=lambda p: dict(p)),
        ):
            for value in ("", "0"):
                with override_settings(BK_SUPPLIER_ACCOUNT=value):
                    params = get_supplier_account_before({"bk_biz_id": 2})
                self.assertNotIn("bk_supplier_account", params)

    def test_get_supplier_account_before_preserves_custom_supplier_account(self):
        with (
            patch("apps.api.modules.cc.add_esb_info_before_request", side_effect=lambda p: dict(p)),
            patch("apps.api.modules.cc.adapt_non_bkcc", side_effect=lambda p: dict(p)),
            override_settings(BK_SUPPLIER_ACCOUNT="custom_vendor"),
        ):
            params = get_supplier_account_before({"bk_biz_id": 2})

        self.assertEqual(params.get("bk_supplier_account"), "custom_vendor")

    def test_filter_bk_field_prefix_before_strips_supplier_account(self):
        with (
            patch("apps.api.modules.cc.add_esb_info_before_request", side_effect=lambda p: dict(p)),
            patch("apps.api.modules.cc.adapt_non_bkcc", side_effect=lambda p: dict(p)),
            override_settings(BK_SUPPLIER_ACCOUNT="custom_vendor"),
        ):
            params = filter_bk_field_prefix_before({"bk_obj_id": "host", "extra": 1})

        self.assertEqual(params, {"bk_obj_id": "host"})

    def test_cc_data_api_build_actual_url_handles_missing_supplier_account(self):
        apigw_api = CCDataAPI(
            method="GET",
            url="http://localhost/api/bk-cmdb/prod/api/v3/topo/internal/{bk_supplier_account}/{bk_biz_id}",
            module="cc",
            url_keys=["bk_supplier_account", "bk_biz_id"],
        )
        esb_api = CCDataAPI(
            method="GET",
            url="http://localhost/api/c/compapi/v2/cc/get_biz_internal_module",
            module="cc",
            url_keys=["bk_supplier_account", "bk_biz_id"],
        )
        for params in ({"bk_biz_id": 2}, {"bk_biz_id": 2, "bk_supplier_account": ""}):
            original = dict(params)
            with override_settings(BK_SUPPLIER_ACCOUNT=""):
                self.assertEqual(
                    apigw_api.build_actual_url(params),
                    "http://localhost/api/bk-cmdb/prod/api/v3/topo/internal/0/2",
                )
                self.assertEqual(
                    esb_api.build_actual_url(params),
                    "http://localhost/api/c/compapi/v2/cc/get_biz_internal_module",
                )
            self.assertEqual(params, original)

    def test_cmdb_host_search_fields_exclude_supplier_account(self):
        self.assertNotIn("bk_supplier_account", CMDB_HOST_SEARCH_FIELDS)

    def test_ipchooser_fetch_biz_hosts_excludes_supplier_account(self):
        captured = {}

        def _fake_batch_request(func, params):
            captured["params"] = params
            return []

        with patch("bkm_ipchooser.query.resource.batch_request", side_effect=_fake_batch_request):
            ResourceQueryHelper.fetch_biz_hosts(bk_biz_id=2)

        self.assertNotIn("bk_supplier_account", captured["params"]["fields"])

    def test_collector_get_biz_internal_module_excludes_supplier_account(self):
        handler = object.__new__(HostCollectorHandler)
        handler.data = SimpleNamespace(bk_biz_id=2)
        captured = {}

        def _fake_get_biz_internal_module(params):
            captured["params"] = params
            return {"bk_set_id": 10, "bk_set_name": "free", "module": []}

        with patch(
            "apps.log_databus.handlers.collector.host.CCApi.get_biz_internal_module",
            side_effect=_fake_get_biz_internal_module,
        ):
            handler.get_biz_internal_module()

        self.assertEqual(captured["params"], {"bk_biz_id": 2})

    def test_collector_status_defaults_supplier_id_when_missing(self):
        handler = object.__new__(HostCollectorHandler)
        handler.data = SimpleNamespace(
            bk_biz_id=2,
            target_node_type="INSTANCE",
            target_nodes=[{"ip": "127.0.0.1", "bk_cloud_id": 0}],
            task_id_list=["1"],
            subscription_id=100,
        )
        instance_result = [
            {
                "instance_id": "host|instance|host|1",
                "status": "SUCCESS",
                "task_id": 1,
                "create_time": "2026-12-24 00:00:00",
                "steps": [],
                "instance_info": {
                    "host": {
                        "bk_host_id": 1,
                        "bk_host_innerip": "127.0.0.1",
                        "bk_host_name": "host-1",
                        "bk_cloud_id": 0,
                    }
                },
            }
        ]
        with (
            override_settings(BK_SUPPLIER_ACCOUNT=""),
            patch.object(HostCollectorHandler, "get_instance_log", return_value=""),
        ):
            task_instances = handler.format_task_instance_status(instance_result)
            sub_instances = HostCollectorHandler.format_subscription_instance_status(instance_result, plugin_data=[])

        self.assertEqual(len(task_instances), 1)
        self.assertEqual(task_instances[0]["bk_supplier_id"], "0")
        self.assertEqual(len(sub_instances), 1)
        self.assertEqual(sub_instances[0]["bk_supplier_id"], "0")

        with (
            override_settings(BK_SUPPLIER_ACCOUNT="custom_vendor"),
            patch.object(HostCollectorHandler, "get_instance_log", return_value=""),
        ):
            custom_task_instances = handler.format_task_instance_status(instance_result)
            custom_sub_instances = HostCollectorHandler.format_subscription_instance_status(
                instance_result, plugin_data=[]
            )

        self.assertEqual(custom_task_instances[0]["bk_supplier_id"], "custom_vendor")
        self.assertEqual(custom_sub_instances[0]["bk_supplier_id"], "custom_vendor")
