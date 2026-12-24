# -*- coding: utf-8 -*-
"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2021 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""
from types import SimpleNamespace
from unittest import TestCase, mock

from django.test import override_settings

from alarm_backends.core.api_cache.library import cmdb_api_list
from api.cmdb import client as cmdb_client
from api.cmdb.default import _get_topo_tree
from api.cmdb.define import Host
from bkm_ipchooser.query.resource import ResourceQueryHelper
from monitor_web.collecting.resources.backend_resources import (
    BaseCollectTargetStatusResource,
    BatchRetryConfigResource,
)
from monitor_web.commons.cc.resources.backend_resources import (
    GetHostInstanceByIpResource,
)


class TestCMDBSupplierAccountCompat(TestCase):
    def test_cmdb_base_resource_does_not_inject_default_supplier_account(self):
        resource = cmdb_client.SearchObjectAttribute()
        with mock.patch("api.cmdb.client.get_backend_username", return_value="admin"), mock.patch(
            "api.cmdb.client.validate_bk_biz_id", side_effect=lambda x: x
        ):
            for value in ("", "0"):
                with override_settings(BK_SUPPLIER_ACCOUNT=value):
                    data = resource.full_request_data({"bk_obj_id": "host", "bk_biz_id": 2})
                self.assertNotIn("bk_supplier_account", data)
                self.assertEqual(data["bk_biz_id"], 2)

    def test_cmdb_base_resource_preserves_custom_supplier_account(self):
        resource = cmdb_client.SearchBusiness()
        with mock.patch("api.cmdb.client.get_backend_username", return_value="admin"), override_settings(
            BK_SUPPLIER_ACCOUNT="custom_vendor"
        ):
            data = resource.full_request_data({})

        self.assertEqual(data.get("bk_supplier_account"), "custom_vendor")

    def test_get_topo_tree_does_not_pass_supplier_account(self):
        captured = {}

        def _fake_internal_module(**kwargs):
            captured["kwargs"] = kwargs
            return {"bk_set_id": 10, "bk_set_name": "free", "module": []}

        with mock.patch(
            "api.cmdb.default.client.search_biz_inst_topo", return_value=[{"bk_inst_name": "biz-2", "child": []}]
        ), mock.patch("api.cmdb.default.client.get_biz_internal_module", side_effect=_fake_internal_module):
            _get_topo_tree(2)

        self.assertEqual(captured["kwargs"], {"bk_biz_id": 2})

    def test_api_cache_cmdb_api_list_excludes_supplier_account(self):
        tasks = cmdb_api_list(2)
        internal_tasks = [t for t in tasks if t["api"] is cmdb_client.get_biz_internal_module]
        self.assertEqual(len(internal_tasks), 1)
        self.assertNotIn("bk_supplier_account", internal_tasks[0]["kwargs"])

    def test_host_fields_and_ipchooser_exclude_supplier_account(self):
        self.assertNotIn("bk_supplier_account", Host.Fields)

        captured = {}

        def _fake_batch_request(func, params):
            captured["params"] = params
            return []

        with mock.patch("bkm_ipchooser.query.resource.batch_request", side_effect=_fake_batch_request):
            ResourceQueryHelper.fetch_biz_hosts(bk_biz_id=2)

        self.assertNotIn("bk_supplier_account", captured["params"]["fields"])

    @override_settings(OS_TYPE_NAME_DICT={1: "linux", 2: "windows"})
    def test_host_without_supplier_account_does_not_raise_attribute_error(self):
        host = Host(
            {
                "bk_host_id": 1,
                "bk_host_innerip": "127.0.0.1",
                "bk_cloud_id": 0,
                "bk_cloud_name": "default",
                "bk_os_type": "1",
            }
        )
        self.assertEqual(getattr(host, "bk_supplier_account", ""), "")

        resource = GetHostInstanceByIpResource()
        with mock.patch(
            "monitor_web.commons.cc.resources.backend_resources.api.cmdb.get_host_by_ip", return_value=[host]
        ), mock.patch(
            "monitor_web.commons.cc.resources.backend_resources.resource.cc.get_agent_status", return_value={1: 0}
        ):
            result = resource.perform_request({"bk_biz_id": 2, "ip_list": [{"ip": "127.0.0.1", "bk_cloud_id": 0}]})

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["bk_supplier_id"], "0")

    def test_collecting_resources_tolerate_missing_supplier_account(self):
        instance = {
            "instance_id": "host|instance|host|1",
            "status": "SUCCESS",
            "task_id": 100,
            "steps": [],
            "instance_info": {
                "host": {
                    "bk_host_id": 1,
                    "bk_host_innerip": "127.0.0.1",
                    "bk_host_name": "host-1",
                    "bk_cloud_id": 0,
                },
                "service": {
                    "id": 99,
                    "name": "svc-1",
                    "bk_module_id": 5,
                },
            },
        }

        retry_resource = BatchRetryConfigResource()
        retry_resource.config = SimpleNamespace(target_object_type="HOST")
        node = retry_resource.get_node(instance)
        self.assertEqual(node["bk_supplier_id"], "0")

        status_resource = object.__new__(BaseCollectTargetStatusResource)
        status_resource._host_collect_status = None
        status_resource._service_collect_status = None
        status_resource.config = SimpleNamespace(
            deployment_config=SimpleNamespace(plugin_version=SimpleNamespace(version="1.0.0"))
        )
        status_resource.get_target_status = lambda: [instance]
        status_resource.get_instance_log = lambda _: ""
        status_resource.get_instance_action = lambda _: "INSTALL"

        host_statuses = status_resource.host_instance_status
        self.assertEqual(host_statuses[0]["bk_supplier_id"], "0")

        service_statuses = status_resource.service_instance_status
        self.assertEqual(service_statuses[0]["bk_supplier_id"], "0")
