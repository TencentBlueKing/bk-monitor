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

from api.cmdb.define import Host
from monitor_web.collecting.resources.backend_resources import (
    BaseCollectTargetStatusResource,
    BatchRetryConfigResource,
)
from monitor_web.commons.cc.resources import backend_resources as cc_backend_resources
from monitor_web.commons.cc.resources.backend_resources import (
    GetHostInstanceByIpResource,
)


class TestWebCMDBSupplierAccountCompat(TestCase):
    @override_settings(OS_TYPE_NAME_DICT={1: "linux", 2: "windows"})
    def test_host_without_supplier_account_does_not_raise_attribute_error(self):
        raw_host = {
            "bk_host_id": 1,
            "bk_host_innerip": "127.0.0.1",
            "bk_cloud_id": 0,
            "bk_cloud_name": "default",
            "bk_os_type": "1",
        }
        resource = GetHostInstanceByIpResource()

        for configured, expected in (("", "0"), ("0", "0"), ("custom_vendor", "custom_vendor")):
            with override_settings(BK_SUPPLIER_ACCOUNT=configured):
                host = Host(dict(raw_host))
                fake_api = SimpleNamespace(cmdb=SimpleNamespace(get_host_by_ip=mock.Mock(return_value=[host])))
                fake_resource = SimpleNamespace(cc=SimpleNamespace(get_agent_status=mock.Mock(return_value={1: 0})))
                with mock.patch.object(cc_backend_resources, "api", fake_api), mock.patch.object(
                    cc_backend_resources, "resource", fake_resource
                ):
                    result = resource.perform_request(
                        {"bk_biz_id": 2, "ip_list": [{"ip": "127.0.0.1", "bk_cloud_id": 0}]}
                    )

            self.assertEqual(len(result), 1)
            self.assertEqual(result[0]["bk_supplier_id"], expected)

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

        status_resource = object.__new__(BaseCollectTargetStatusResource)
        status_resource.config = SimpleNamespace(
            deployment_config=SimpleNamespace(plugin_version=SimpleNamespace(version="1.0.0"))
        )
        status_resource.get_target_status = lambda: [instance]
        status_resource.get_instance_log = lambda _: ""
        status_resource.get_instance_action = lambda _: "INSTALL"

        for configured, expected in (("", "0"), ("custom_vendor", "custom_vendor")):
            with override_settings(BK_SUPPLIER_ACCOUNT=configured):
                node = retry_resource.get_node(instance)
                self.assertEqual(node["bk_supplier_id"], expected)

                status_resource._host_collect_status = None
                status_resource._service_collect_status = None
                self.assertEqual(status_resource.host_instance_status[0]["bk_supplier_id"], expected)
                self.assertEqual(status_resource.service_instance_status[0]["bk_supplier_id"], expected)
