"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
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
from monitor_web.collecting.deploy.node_man import NodeManInstaller
from monitor_web.commons.cc.resources import backend_resources as cc_backend_resources
from monitor_web.commons.cc.resources.backend_resources import GetHostInstanceByIpResource


class TestWebCMDBSupplierAccountCompat(TestCase):
    @override_settings(OS_TYPE_NAME_DICT={1: "linux", 2: "windows"})
    def test_get_host_instance_by_ip_defaults_supplier_id_when_missing(self):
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
                with (
                    mock.patch.object(cc_backend_resources, "api", fake_api),
                    mock.patch.object(cc_backend_resources, "resource", fake_resource),
                ):
                    result = resource.perform_request(
                        {"bk_biz_id": 2, "ip_list": [{"ip": "127.0.0.1", "bk_cloud_id": 0}]}
                    )

            self.assertEqual(len(result), 1)
            self.assertEqual(result[0]["bk_supplier_id"], expected)

    def test_nodeman_installer_defaults_supplier_id_when_missing_or_empty(self):
        installer = object.__new__(NodeManInstaller)
        installer.collect_config = SimpleNamespace(
            last_operation="INSTALL",
            deployment_config=SimpleNamespace(plugin_version=SimpleNamespace(version="1.0.0")),
        )
        task_result = [
            {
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
                    "service": {},
                },
            },
            {
                "instance_id": "host|instance|host|2",
                "status": "SUCCESS",
                "task_id": 101,
                "steps": [],
                "instance_info": {
                    "host": {
                        "bk_host_id": 2,
                        "bk_host_innerip": "127.0.0.2",
                        "bk_host_name": "host-2",
                        "bk_cloud_id": 0,
                        "bk_supplier_account": "",
                    },
                    "service": {},
                },
            },
            {
                "instance_id": "host|instance|host|3",
                "status": "SUCCESS",
                "task_id": 102,
                "steps": [],
                "instance_info": {
                    "host": {
                        "bk_host_id": 3,
                        "bk_host_innerip": "127.0.0.3",
                        "bk_host_name": "host-3",
                        "bk_cloud_id": 0,
                        "bk_supplier_account": "explicit_vendor",
                    },
                    "service": {},
                },
            },
        ]
        with override_settings(BK_SUPPLIER_ACCOUNT=""):
            instances = installer._process_nodeman_task_result(task_result)
        self.assertEqual([item["bk_supplier_id"] for item in instances], ["0", "0", "explicit_vendor"])

        with override_settings(BK_SUPPLIER_ACCOUNT="custom_vendor"):
            custom_instances = installer._process_nodeman_task_result(task_result)
        self.assertEqual(
            [item["bk_supplier_id"] for item in custom_instances],
            ["custom_vendor", "custom_vendor", "explicit_vendor"],
        )
