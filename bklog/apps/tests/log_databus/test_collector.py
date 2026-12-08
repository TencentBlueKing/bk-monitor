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
We undertake not to change the open source license (MIT license) applicable to the current version of
the project delivered to anyone in the future.
"""

import copy
import datetime
from types import SimpleNamespace
from unittest.mock import patch

from django.conf import settings
from django.test import TestCase, override_settings
from rest_framework.exceptions import PermissionDenied
from rest_framework.test import APIRequestFactory

from apps.exceptions import ApiResultError
from apps.log_databus.constants import (
    CollectStatus,
    Environment,
    LogPluginInfo,
    RunStatus,
    TargetNodeTypeEnum,
    WorkLoadType,
)
from apps.log_databus.exceptions import CollectorConfigNotExistException
from apps.log_databus.handlers.collector import CollectorHandler
from apps.log_databus.handlers.collector import HostCollectorHandler
from apps.log_databus.handlers.collector import K8sCollectorHandler
from apps.log_databus.models import BcsRule, CollectorConfig, ContainerCollectorConfig, DataLinkConfig
from apps.log_databus.views.collector_views import CollectorViewSet
from apps.log_search.models import Space
from bkm_space.define import SpaceTypeEnum

from ...log_databus.serializers import CollectorCreateSerializer, CollectorUpdateSerializer
from ...utils.drf import custom_params_valid
from .test_collectorhandler import TestCollectorHandler, get_data_id

BK_DATA_ID = 1
BK_DATA_NAME = "2_log_test_collector"
TABLE_ID = "2_log.test_collector"
SUBSCRIPTION_ID = 2
TASK_ID = 3
NEW_TASK_ID = 4
LAST_TASK_ID = 5
CLUSTER_INFO = [{"cluster_config": {"cluster_id": 1, "cluster_name": "", "port": 123, "domain_name": ""}}]
CREATE_CONFIG_PARAMS = {
    "id": 6,
    "created_at": "2025-05-22 06:09:46.622208",
    "created_by": "",
    "updated_at": "2025-05-22 06:09:47.446807",
    "updated_by": "admin",
    "is_deleted": "0",
    "deleted_at": None,
    "deleted_by": None,
    "collector_config_id": "1",
    "namespaces": [],
    "any_namespace": "1",
    "data_encoding": "UTF-8",
    "params": {
        "paths": ["/var"],
        "max_bytes": 204800,
        "conditions": {"type": "none", "separator": None, "match_content": None},
        "tail_files": "true",
        "kafka_hosts": [],
        "redis_hosts": [],
        "winlog_name": [],
        "extra_labels": [],
        "ignore_older": 86400,
        "kafka_topics": [],
        "winlog_level": [],
        "exclude_files": [],
        "kafka_group_id": "",
        "winlog_event_id": [],
        "kafka_ssl_params": {},
        "syslog_conditions": [],
        "kafka_initial_offset": "newest",
    },
    "workload_type": "",
    "workload_name": "",
    "container_name": "",
    "match_labels": [],
    "match_expressions": [],
    "all_container": "1",
    "status": "PENDING",
    "collector_type": "container_log_config",
    "raw_config": None,
    "parent_container_config_id": "0",
    "rule_id": "0",
    "status_detail": "等待配置下发",
    "container_name_exclude": "",
    "namespaces_exclude": [],
    "match_annotations": [],
}

PARAMS = {
    "bk_biz_id": 706,
    "collector_config_name": "采集项名称",
    "collector_config_name_en": "test_collector",
    "collector_scenario_id": "row",
    "category_id": "application",
    "target_object_type": "HOST",
    "target_node_type": "TOPO",
    "target_nodes": [{"bk_inst_id": 33, "bk_obj_id": "module"}],
    "data_encoding": "UTF-8",
    "bk_data_name": "abc",
    "description": "这是一个描述",
    "params": {
        "paths": ["/log/abc"],
        "exclude_files": [],
        "conditions": {
            "type": "match",
            "match_type": "include",
            "match_content": "delete",
            "separator": "|",
            "separator_filters": [
                {"fieldindex": 1, "word": "val1", "op": "eq", "logic_op": "or"},
                {"fieldindex": 2, "word": "val2", "op": "eq", "logic_op": "or"},
            ],
        },
        "tail_files": True,
        "ignore_older": 1,
        "max_bytes": 1,
    },
    "storage_cluster_id": "default",
    "storage_expires": 1,
}
DELETE_MSG = {"result": True}

TASK_RESULT_DATA = [
    {
        "task_id": 7878,
        "record_id": 1362,
        "instance_id": "host|instance|host|127.0.0.1-0-0",
        "create_time": "2019-09-19T20:32:19.957883",
        "pipeline_id": "5e5a6fe5b1864393803adf",
        "instance_info": {
            "host": {
                "bk_biz_id": 2,
                "bk_host_id": 1,
                "bk_biz_name": "",
                "bk_cloud_id": 0,
                "bk_host_name": "rbtnode1",
                "bk_cloud_name": "",
                "bk_host_innerip": "127.0.0.1",
                "bk_host_innerip_v6": "",
                "bk_supplier_account": "0",
            },
            "service": {},
        },
        "status": "FAILED",
    },
    {
        "task_id": 7878,
        "record_id": 1362,
        "instance_id": "host|instance|host|127.0.0.1-0-0",
        "create_time": "2019-09-19T20:32:19.957883",
        "pipeline_id": "5e5a6fe5b1864393803adf",
        "instance_info": {
            "host": {
                "bk_biz_id": 2,
                "bk_host_id": 1,
                "bk_biz_name": "",
                "bk_cloud_id": 0,
                "bk_host_name": "rbtnode1",
                "bk_cloud_name": "",
                "bk_host_innerip": "127.0.0.1",
                "bk_host_innerip_v6": "",
                "bk_supplier_account": "0",
            },
            "service": {},
        },
        "status": "SUCCESS",
    },
]

PLUGIN_RESULT_DATA = [
    {
        "status": "FAILED",
        "node_from": "NODE_MAN",
        "ap_id": 2,
        "bk_host_id": 1,
        "bk_agent_id": "0200000000525400fbd53",
        "bk_host_name": "rbtnode1",
        "plugin_status": [
            {"name": "bkunifylogbeat", "status": "UNKNOWN", "version": "3.0.10", "host_id": 1},
            {"name": "unifytlogc", "status": "UNKNOWN", "version": "3.0.10", "host_id": 1},
        ],
        "operate_permission": True,
        "setup_path": "/usr/local/abc_paas",
    },
    {
        "status": "SUCCESS",
        "node_from": "NODE_MAN",
        "ap_id": 2,
        "bk_host_id": 1,
        "bk_agent_id": "0200000000525400fbd53",
        "bk_host_name": "rbtnode1",
        "plugin_status": [
            {"name": "bkunifylogbeat", "status": "RUNNING", "version": "3.0.10", "host_id": 1},
            {"name": "unifytlogc", "status": "RUNNING", "version": "3.0.10", "host_id": 1},
        ],
        "operate_permission": True,
        "setup_path": "/usr/local/abc_paas",
    },
]


PART_FAILED_INSTANCE_DATA = {
    "instances": [
        {
            "status": "FAILED",
            "host_statuses": [
                {"status": "UNKNOWN", "version": "3.0.10", "name": "unifytlogc"},
                {"status": "UNKNOWN", "version": "3.0.10", "name": "unifytlogc"},
            ],
            "running_task": None,
            "instance_id": "host|instance|host|127.0.0.1-0-0",
            "create_time": "2019-09-19T20:32:19.957883",
            "instance_info": {
                "host": {
                    "bk_host_name": "rbtnode1",
                    "bk_supplier_account": "0",
                    "bk_cloud_id": [
                        {
                            "bk_obj_name": "",
                            "id": "0",
                            "bk_obj_id": "plat",
                            "bk_obj_icon": "",
                            "bk_inst_id": 0,
                            "bk_inst_name": "default area",
                        }
                    ],
                    "bk_host_innerip": "127.0.0.1",
                    "bk_host_id": 1,
                },
                "service": {},
            },
        },
        {
            "status": "SUCCESS",
            "host_statuses": [
                {"status": "RUNNING", "version": "3.0.10", "name": "unifytlogc"},
                {"status": "RUNNING", "version": "3.0.10", "name": "unifytlogc"},
            ],
            "running_task": None,
            "instance_id": "host|instance|host|127.0.0.1-0-0",
            "create_time": "2019-09-19T20:32:19.957883",
            "instance_info": {
                "host": {
                    "bk_host_name": "rbtnode1",
                    "bk_supplier_account": "0",
                    "bk_cloud_id": [
                        {
                            "bk_obj_name": "",
                            "id": "0",
                            "bk_obj_id": "plat",
                            "bk_obj_icon": "",
                            "bk_inst_id": 0,
                            "bk_inst_name": "default area",
                        }
                    ],
                    "bk_host_innerip": "127.0.0.1",
                    "bk_host_id": 1,
                },
                "service": {},
            },
        },
    ],
    "subscription_id": SUBSCRIPTION_ID,
}

FAILED_INSTANCE_DATA = {
    "instances": [
        {
            "status": "FAILED",
            "host_statuses": [
                {"status": "UNKNOWN", "version": "3.0.10", "name": "unifytlogc"},
                {"status": "UNKNOWN", "version": "3.0.10", "name": "unifytlogc"},
            ],
            "running_task": None,
            "instance_id": "host|instance|host|127.0.0.1-0-0",
            "create_time": "2019-09-19T20:32:19.957883",
            "instance_info": {
                "host": {
                    "bk_host_name": "rbtnode1",
                    "bk_supplier_account": "0",
                    "bk_cloud_id": [
                        {
                            "bk_obj_name": "",
                            "id": "0",
                            "bk_obj_id": "plat",
                            "bk_obj_icon": "",
                            "bk_inst_id": 0,
                            "bk_inst_name": "default area",
                        }
                    ],
                    "bk_host_innerip": "127.0.0.1",
                },
                "service": {},
            },
        }
    ],
    "subscription_id": SUBSCRIPTION_ID,
}

SUCCESS_INSTANCE_DATA = {
    "instances": [
        {
            "status": "SUCCESS",
            "host_statuses": [
                {"status": "RUNNING", "version": "3.0.10", "name": "unifytlogc"},
                {"status": "RUNNING", "version": "3.0.10", "name": "unifytlogc"},
            ],
            "running_task": None,
            "instance_id": "host|instance|host|127.0.0.1-0-0",
            "create_time": "2019-09-19T20:32:19.957883",
            "instance_info": {
                "host": {
                    "bk_host_name": "rbtnode1",
                    "bk_supplier_account": "0",
                    "bk_cloud_id": [
                        {
                            "bk_obj_name": "",
                            "id": "0",
                            "bk_obj_id": "plat",
                            "bk_obj_icon": "",
                            "bk_inst_id": 0,
                            "bk_inst_name": "default area",
                        }
                    ],
                    "bk_host_innerip": "127.0.0.1",
                },
                "service": {},
            },
        }
    ],
    "subscription_id": SUBSCRIPTION_ID,
}

RUNNING_INSTANCE_DATA = {
    "instances": [
        {
            "status": "RUNNING",
            "host_statuses": [
                {"status": "PENDING", "version": "3.0.10", "name": "unifytlogc"},
                {"status": "PENDING", "version": "3.0.10", "name": "unifytlogc"},
            ],
            "running_task": None,
            "instance_id": "host|instance|host|127.0.0.1-0-0",
            "create_time": "2019-09-19T20:32:19.957883",
            "instance_info": {
                "host": {
                    "bk_host_name": "rbtnode1",
                    "bk_supplier_account": "0",
                    "bk_cloud_id": [
                        {
                            "bk_obj_name": "",
                            "id": "0",
                            "bk_obj_id": "plat",
                            "bk_obj_icon": "",
                            "bk_inst_id": 0,
                            "bk_inst_name": "default area",
                        }
                    ],
                    "bk_host_innerip": "127.0.0.1",
                },
                "service": {},
            },
        }
    ],
    "subscription_id": SUBSCRIPTION_ID,
}

INSTANCE_DATA_RETURN = {
    "FAILED": [
        {
            "status": "FAILED",
            "ip": "127.0.0.1",
            "bk_cloud_id": 0,
            "instance_id": "host|instance|host|127.0.0.1-0-0",
            "instance_name": "127.0.0.1",
            "plugin_version": "3.0.10",
            "bk_supplier_id": "0",
            "create_time": "2019-09-19T20:32:19.957883",
        }
    ],
    "SUCCESS": [
        {
            "status": "SUCCESS",
            "ip": "127.0.0.1",
            "bk_cloud_id": 0,
            "instance_id": "host|instance|host|127.0.0.1-0-0",
            "instance_name": "127.0.0.1",
            "plugin_version": "3.0.10",
            "bk_supplier_id": "0",
            "create_time": "2019-09-19T20:32:19.957883",
        }
    ],
}
STATUS_DATA = [PART_FAILED_INSTANCE_DATA]
STATUS_DATA_RETURN = [
    {
        "status": "FAILED",
        "status_name": "失败",
        "ip": "127.0.0.1",
        "cloud_id": 0,
        "instance_id": "host|instance|host|127.0.0.1-0-0",
        "instance_name": "127.0.0.1",
        "plugin_name": "bkunifylogbeat",
        "plugin_version": "3.0.10",
        "bk_supplier_id": "0",
        "create_time": "2019-09-19T20:32:19.957883",
        "host_id": 1,
        "ipv6": "",
        "host_name": "rbtnode1",
    },
    {
        "status": "SUCCESS",
        "status_name": "正常",
        "ip": "127.0.0.1",
        "cloud_id": 0,
        "ipv6": "",
        "host_name": "rbtnode1",
        "instance_id": "host|instance|host|127.0.0.1-0-0",
        "instance_name": "127.0.0.1",
        "plugin_name": "bkunifylogbeat",
        "plugin_version": "3.0.10",
        "bk_supplier_id": "0",
        "create_time": "2019-09-19T20:32:19.957883",
        "host_id": 1,
    },
]
TOPO_TREE = [
    {
        "host_count": 0,
        "default": 0,
        "bk_obj_name": "业务",
        "bk_obj_id": "biz",
        "service_instance_count": 0,
        "child": [
            {
                "host_count": 0,
                "default": 0,
                "bk_obj_name": "test",
                "bk_obj_id": "test",
                "service_instance_count": 0,
                "child": [],
                "service_template_id": 0,
                "bk_inst_id": 4,
                "bk_inst_name": "test",
            }
        ],
        "service_template_id": 0,
        "bk_inst_id": 4,
        "bk_inst_name": "日志平台-测试1",
    }
]
TOPO_TREE_RETURN = {
    "biz|4": {
        "host_count": 0,
        "default": 0,
        "bk_obj_name": "业务",
        "bk_obj_id": "biz",
        "service_instance_count": 0,
        "child": [
            {
                "host_count": 0,
                "default": 0,
                "bk_obj_name": "test",
                "bk_obj_id": "test",
                "service_instance_count": 0,
                "child": [],
                "service_template_id": 0,
                "bk_inst_id": 4,
                "bk_inst_name": "test",
                "node_link": ["biz|4", "test|4"],
            }
        ],
        "service_template_id": 0,
        "bk_inst_id": 4,
        "bk_inst_name": "日志平台-测试1",
        "node_link": ["biz|4"],
    },
    "test|4": {
        "host_count": 0,
        "default": 0,
        "bk_obj_name": "test",
        "bk_obj_id": "test",
        "service_instance_count": 0,
        "child": [],
        "service_template_id": 0,
        "bk_inst_id": 4,
        "bk_inst_name": "test",
        "node_link": ["biz|4", "test|4"],
    },
}
SEARCH_HOST_DATA = {
    "count": 3,
    "info": [
        {
            "host": {
                "bk_cpu": 8,
                "bk_isp_name": "1",
                "bk_os_name": "linux centos",
                "bk_province_name": "440000",
                "bk_host_id": 1,
                "import_from": "2",
                "bk_os_version": "7.4.1708",
                "bk_disk": 639,
                "operator": "",
                "docker_server_version": "1.12.4",
                "create_time": "2019-05-17T12:40:29.212+08:00",
                "bk_mem": 32012,
                "bk_host_name": "VM_1_10_centos",
                "last_time": "2019-09-11T11:27:37.318+08:00",
                "bk_host_innerip": "127.0.0.1",
                "bk_comment": "",
                "docker_client_version": "1.12.4",
                "bk_os_bit": "64-bit",
                "bk_outer_mac": "",
                "bk_asset_id": "",
                "bk_service_term": "null",
                "bk_cloud_id": [
                    {
                        "bk_obj_name": "",
                        "id": "0",
                        "bk_obj_id": "plat",
                        "bk_obj_icon": "",
                        "bk_inst_id": 0,
                        "bk_inst_name": "default area",
                    }
                ],
                "bk_sla": "null",
                "bk_cpu_mhz": 2499,
                "bk_host_outerip": "",
                "bk_state_name": "CN",
                "bk_os_type": "1",
                "bk_mac": "52:54:00:0a:ac:26",
                "bk_bak_operator": "",
                "bk_supplier_account": "0",
                "bk_sn": "",
                "bk_cpu_module": "Intel(R) Xeon(R) Gold 61xx CPU",
            },
            "set": [],
            "biz": [
                {
                    "bk_biz_id": 2,
                    "language": "1",
                    "life_cycle": "2",
                    "bk_biz_developer": "",
                    "bk_biz_maintainer": "admin,jx",
                    "bk_biz_tester": "",
                    "time_zone": "Asia/Shanghai",
                    "default": 0,
                    "create_time": "2019-05-17T12:38:29.549+08:00",
                    "bk_biz_productor": "admin",
                    "bk_supplier_account": "0",
                    "operator": "",
                    "bk_biz_name": "蓝鲸",
                    "last_time": "2019-09-29T10:28:37.748+08:00",
                    "bk_supplier_id": 0,
                }
            ],
            "module": [],
        },
        {
            "host": {
                "bk_cpu": 8,
                "bk_isp_name": "2",
                "bk_os_name": "linux centos",
                "bk_province_name": "440000",
                "bk_host_id": 2,
                "import_from": "2",
                "bk_os_version": "7.4.1708",
                "bk_disk": 147,
                "operator": "",
                "docker_server_version": "",
                "create_time": "2019-05-17T12:40:33.671+08:00",
                "bk_mem": 32012,
                "bk_host_name": "VM_1_11_centos",
                "last_time": "2019-05-17T15:53:41.676+08:00",
                "bk_host_innerip": "127.0.0.1",
                "bk_comment": "",
                "docker_client_version": "",
                "bk_os_bit": "64-bit",
                "bk_outer_mac": "",
                "bk_asset_id": "",
                "bk_service_term": "null",
                "bk_cloud_id": [
                    {
                        "bk_obj_name": "",
                        "id": "0",
                        "bk_obj_id": "plat",
                        "bk_obj_icon": "",
                        "bk_inst_id": 0,
                        "bk_inst_name": "default area",
                    }
                ],
                "bk_sla": "null",
                "bk_cpu_mhz": 1999,
                "bk_host_outerip": "",
                "bk_state_name": "CN",
                "bk_os_type": "1",
                "bk_mac": "52:54:00:f8:42:96",
                "bk_bak_operator": "",
                "bk_supplier_account": "0",
                "bk_sn": "",
                "bk_cpu_module": "AMD EPYC Processor",
            },
            "set": [],
            "biz": [
                {
                    "bk_biz_id": 2,
                    "language": "1",
                    "life_cycle": "2",
                    "bk_biz_developer": "",
                    "bk_biz_maintainer": "admin,jx",
                    "bk_biz_tester": "",
                    "time_zone": "Asia/Shanghai",
                    "default": 0,
                    "create_time": "2019-05-17T12:38:29.549+08:00",
                    "bk_biz_productor": "admin",
                    "bk_supplier_account": "0",
                    "operator": "",
                    "bk_biz_name": "蓝鲸",
                    "last_time": "2019-09-29T10:28:37.748+08:00",
                    "bk_supplier_id": 0,
                }
            ],
            "module": [],
        },
        {
            "host": {
                "bk_cpu": 8,
                "bk_isp_name": "3",
                "bk_os_name": "linux centos",
                "bk_province_name": "440000",
                "bk_host_id": 3,
                "import_from": "2",
                "bk_os_version": "7.4.1708",
                "bk_disk": 639,
                "operator": "",
                "docker_server_version": "1.12.4",
                "create_time": "2019-05-17T12:40:37.473+08:00",
                "bk_mem": 32012,
                "bk_host_name": "rbtnode1",
                "last_time": "2019-09-11T11:26:43.887+08:00",
                "bk_host_innerip": "127.0.0.1",
                "bk_comment": "",
                "docker_client_version": "1.12.4",
                "bk_os_bit": "64-bit",
                "bk_outer_mac": "",
                "bk_asset_id": "",
                "bk_service_term": "null",
                "bk_cloud_id": [
                    {
                        "bk_obj_name": "",
                        "id": "0",
                        "bk_obj_id": "plat",
                        "bk_obj_icon": "",
                        "bk_inst_id": 0,
                        "bk_inst_name": "default area",
                    }
                ],
                "bk_sla": "null",
                "bk_cpu_mhz": 1999,
                "bk_host_outerip": "",
                "bk_state_name": "CN",
                "bk_os_type": "1",
                "bk_mac": "52:54:00:f2:b3:a6",
                "bk_bak_operator": "",
                "bk_supplier_account": "0",
                "bk_sn": "",
                "bk_cpu_module": "AMD EPYC Processor",
            },
            "set": [],
            "biz": [
                {
                    "bk_biz_id": 2,
                    "language": "1",
                    "life_cycle": "2",
                    "bk_biz_developer": "",
                    "bk_biz_maintainer": "admin,jx",
                    "bk_biz_tester": "",
                    "time_zone": "Asia/Shanghai",
                    "default": 0,
                    "create_time": "2019-05-17T12:38:29.549+08:00",
                    "bk_biz_productor": "admin",
                    "bk_supplier_account": "0",
                    "operator": "",
                    "bk_biz_name": "蓝鲸",
                    "last_time": "2019-09-29T10:28:37.748+08:00",
                    "bk_supplier_id": 0,
                }
            ],
            "module": [],
        },
    ],
}
TASK_DETAIL_DATA = {
    "status": "FAILED",
    "task_id": 24626,
    "finish_time": "null",
    "start_time": "2019-09-19 15:07:13",
    "instance_id": "host|instance|host|127.0.0.1-0-0",
    "pipeline_id": "0242b9eebb0b355aa4f9d6e41acd8d68",
    "create_time": "2019-09-19 15:07:13",
    "steps": [
        {
            "status": "FAILED",
            "target_hosts": [
                {
                    "status": "FAILED",
                    "pipeline_id": "cf9b9eb54bf33e1799294e9ce2e2d3ba",
                    "create_time": "2019-09-19 15:07:13",
                    "finish_time": "null",
                    "start_time": "2019-09-19 15:07:14",
                    "node_name": "[unifytlogc] 下发插件配置 0:127.0.0.1",
                    "sub_steps": [
                        {
                            "status": "SUCCESS",
                            "inputs": {"status": "UNKNOWN", "host_status_id": 105981, "_loop": 0},
                            "log": "",
                            "index": 0,
                            "finish_time": "2019-09-19 15:07:14",
                            "start_time": "2019-09-19 15:07:14",
                            "node_name": "更新插件部署状态",
                            "pipeline_id": "efe41658ac4d3c0b99dafa134f8e6549",
                            "create_time": "2019-09-19 15:07:13",
                            "ex_data": "null",
                        },
                        {
                            "status": "SUCCESS",
                            "inputs": {
                                "file_params": [],
                                "host_status_id": 105981,
                                "_loop": 0,
                                "ip_list": [{"ip": "127.0.0.1", "bk_supplier_id": "0", "bk_cloud_id": "0"}],
                                "config_instance_ids": [],
                                "job_client": {"username": "admin", "bk_biz_id": "2", "os_type": "linux"},
                                "subscription_step_id": 46813,
                            },
                            "log": "[2019-09-19 15:07:14 INFO] JobPushMultipleConfigFileService called with params",
                            "index": 1,
                            "finish_time": "2019-09-19 15:07:17",
                            "start_time": "2019-09-19 15:07:14",
                            "node_name": "渲染并下发配置",
                            "pipeline_id": "327b1793e3c3300ba683bbfe57985aa6",
                            "create_time": "2019-09-19 15:07:13",
                            "ex_data": "null",
                        },
                        {
                            "status": "FAILED",
                            "inputs": {
                                "control": {
                                    "stop_cmd": "./stop.sh unifytlogc",
                                    "health_cmd": "./unifytlogc -z",
                                    "reload_cmd": "./reload.sh unifytlogc",
                                    "start_cmd": "./start.sh unifytlogc",
                                    "version_cmd": "./unifytlogc -v",
                                    "kill_cmd": "./stop.sh unifytlogc",
                                    "restart_cmd": "./restart.sh unifytlogc",
                                },
                                "exe_name": "null",
                                "_loop": 0,
                                "setup_path": "/usr/local/gse/plugins/bin",
                                "pid_path": "/var/run/gse/unifytlogc.pid",
                                "proc_name": "unifytlogc",
                                "hosts": [{"ip": "127.0.0.1", "bk_cloud_id": 0, "bk_supplier_id": 0}],
                                "gse_client": {"username": "admin", "os_type": "linux"},
                            },
                            "log": "[2019-09-19 15:07:17 INFO] GSE register process success",
                            "index": 2,
                            "finish_time": "2019-09-19 15:07:25",
                            "start_time": "2019-09-19 15:07:17",
                            "node_name": "重载插件进程",
                            "pipeline_id": "ecb56b3d98473b7f858919d776c2d58e",
                            "create_time": "2019-09-19 15:07:13",
                            "ex_data": "以下主机操作进程失败：127.0.0.1",
                        },
                        {
                            "status": "PENDING",
                            "inputs": "null",
                            "log": "",
                            "index": 3,
                            "finish_time": "null",
                            "outputs": "null",
                            "start_time": "null",
                            "node_name": "更新插件部署状态",
                            "pipeline_id": "aaf49227ba8736169ff8fafa5e7cfe42",
                            "create_time": "null",
                            "ex_data": "null",
                        },
                    ],
                }
            ],
            "finish_time": "null",
            "start_time": "2019-09-19 15:07:13",
            "node_name": "[unifytlogc] 下发插件配置",
            "pipeline_id": "1c5278d835503842b2270e7554b145e0",
            "create_time": "2019-09-19 15:07:13",
            "action": "INSTALL",
            "type": "PLUGIN",
            "id": "unifytlogc",
            "extra_info": {},
        }
    ],
    "instance_info": {
        "host": {
            "bk_host_name": "rbtnode1",
            "bk_supplier_account": "0",
            "bk_cloud_id": [
                {
                    "bk_obj_name": "",
                    "id": "0",
                    "bk_obj_id": "plat",
                    "bk_obj_icon": "",
                    "bk_inst_id": 0,
                    "bk_inst_name": "default area",
                }
            ],
            "bk_host_innerip": "127.0.0.1",
            "bk_host_id": 1,
        },
        "service": {},
    },
}

TASK_STATUS_DATA = [
    {
        "status": "FAILED",
        "task_id": 24516,
        "finish_time": None,
        "start_time": "2019-09-17 19:23:03",
        "instance_id": "host|instance|host|127.0.0.1-0-0",
        "pipeline_id": "b087abf3072b3a85a4b00e7a1c3d90c2",
        "create_time": "2019-09-17 19:23:02",
        "steps": [
            {
                "status": "FAILED",
                "target_hosts": [
                    {
                        "status": "FAILED",
                        "pipeline_id": "ca20fc59e7a138258f4e22beff18aaec",
                        "create_time": "2019-09-17 19:23:02",
                        "finish_time": None,
                        "start_time": "2019-09-17 19:23:04",
                        "node_name": "[unifytlogc] 下发插件配置 0:127.0.0.1",
                        "sub_steps": [
                            {
                                "status": "SUCCESS",
                                "pipeline_id": "82fbf2706772353b8f59aa61f9084022",
                                "create_time": "2019-09-17 19:23:02",
                                "index": 0,
                                "finish_time": "2019-09-17 19:23:04",
                                "start_time": "2019-09-17 19:23:04",
                                "node_name": "更新插件部署状态",
                            },
                            {
                                "status": "SUCCESS",
                                "pipeline_id": "5d42f91ef09438729c67fa3add82778a",
                                "create_time": "2019-09-17 19:23:02",
                                "index": 1,
                                "finish_time": "2019-09-17 19:23:07",
                                "start_time": "2019-09-17 19:23:04",
                                "node_name": "渲染并下发配置",
                            },
                            {
                                "status": "FAILED",
                                "pipeline_id": "da862b51b1c43a2f8876f6c3e311d779",
                                "create_time": "2019-09-17 19:23:02",
                                "index": 2,
                                "finish_time": "2019-09-17 19:23:16",
                                "start_time": "2019-09-17 19:23:07",
                                "node_name": "重载插件进程",
                            },
                            {
                                "status": "PENDING",
                                "pipeline_id": "9ac0acd362ac388cb1e1cf34635c5991",
                                "create_time": None,
                                "index": 3,
                                "finish_time": None,
                                "start_time": None,
                                "node_name": "更新插件部署状态",
                            },
                        ],
                    }
                ],
                "finish_time": None,
                "start_time": "2019-09-17 19:23:03",
                "node_name": "[unifytlogc] 下发插件配置",
                "pipeline_id": "874164bdd0a7355fb939533d34d063e3",
                "create_time": "2019-09-17 19:23:02",
                "action": "INSTALL",
                "type": "PLUGIN",
                "id": "unifytlogc",
                "extra_info": {},
            }
        ],
        "instance_info": {
            "host": {
                "bk_host_name": "rbtnode1",
                "bk_supplier_account": "0",
                "bk_cloud_id": [
                    {
                        "bk_obj_name": "",
                        "id": "0",
                        "bk_obj_id": "plat",
                        "bk_obj_icon": "",
                        "bk_inst_id": 0,
                        "bk_inst_name": "default area",
                    }
                ],
                "bk_host_innerip": "127.0.0.1",
                "bk_host_id": 1,
            },
            "service": {},
        },
    }
]
CONFIG_DATA = {
    "data_id_config": {"option": {"encoding": "encoding data"}, "data_name": "data name"},
    "result_table_config": "",
    "subscription_config": [
        {
            "steps": [
                {
                    "config": {"plugin_name": LogPluginInfo.NAME, "plugin_version": LogPluginInfo.VERSION},
                    "type": "PLUGIN",
                    "id": LogPluginInfo.NAME,
                    "params": {
                        "context": {
                            "dataid": BK_DATA_ID,
                            "local": [
                                {
                                    "paths": ["testlogic_op"],
                                    "delimiter": "|",
                                    "filters": [
                                        {"conditions": [{"index": 1, "key": "val1", "op": "eq"}]},
                                        {"conditions": [{"index": 1, "key": "val1", "op": "eq"}]},
                                    ],
                                    "encoding": "UTF-8",
                                }
                            ],
                        }
                    },
                }
            ]
        }
    ],
}
FAILED_SUBSCRIPTION_STATUS = [{"instance_id": "xxx", "status": "FAILED"}]


class CCModuleTest:
    """
    mock CCApi.search_module
    """

    def bulk_request(self, params=None):
        return []


class CCBizHostsTest:
    """
    mock CCApi.list_biz_hosts
    """

    def bulk_request(self, params=None):
        return []


class CCSetTest:
    """
    mock CCApi.list_biz_hosts
    """

    def bulk_request(self, params=None):
        return []


BK_BIZ_ID = -200
SPACE_ID = "1ce0ae294d63478ea46a2a1772acd8a7"
SPACE_UID = f"bcs__{SPACE_ID}"
BCS_CLUSTER_ID = "BCS-K8S-10000"
PROJECTS = [
    {
        "approval_status": 2,
        "approval_time": "2021-01-01T00:00:00+08:00",
        "approver": "",
        "bg_id": 1,
        "bg_name": "test-bg",
        "cc_app_id": 0,
        "center_id": 1,
        "center_name": "test-center-name",
        "created_at": "2021-01-01T00:00:00+08:00",
        "creator": "admin",
        "data_id": 0,
        "deploy_type": "[0]",
        "dept_id": 1,
        "dept_name": "test-dept-name",
        "description": "testproject",
        "english_name": "testproject",
        "extra": {},
        "is_offlined": False,
        "is_secrecy": False,
        "kind": 0,
        "logo_addr": "",
        "project_id": "1ce0ae294d63478ea46a2a1772acd8a7",
        "project_name": "testproject",
        "project_type": 1,
        "remark": "",
        "updated_at": "2021-01-01T00:00:00+08:00",
        "updater": "",
        "use_bk": False,
    }
]


PROJECT_CLUSTER_LIST = [
    {
        "clusterID": BCS_CLUSTER_ID,
        "clusterName": "公共集群测试",
        "federationClusterID": "",
        "provider": "provider",
        "region": "ap-region",
        "vpcID": "vpc-123",
        "projectID": "1ce0ae294d63478ea46a2a1772acd8a7",
        "businessID": "2",
        "environment": "stag",
        "engineType": "k8s",
        "isExclusive": True,
        "clusterType": "single",
        "labels": {},
        "creator": "admin",
        "createTime": "2021-01-01T00:00:00+08:00",
        "updateTime": "2021-01-01T00:00:00+08:00",
        "bcsAddons": {},
        "extraAddons": {},
        "systemID": "cls-system-id",
        "manageType": "INDEPENDENT_CLUSTER",
        "status": "RUNNING",
        "is_shared": True,
    }
]


LIST_NAMESPACES = [
    {
        "cluster_id": BCS_CLUSTER_ID,
        "created_at": "2021-01-01T00:00:00+08:00",
        "creator": "admin",
        "description": "",
        "env_type": "dev",
        "has_image_secret": False,
        "id": 2,
        "name": "test-cluster-share-test1",
        "projectID": "1ce0ae294d63478ea46a2a1772acd8a7",
        "status": "",
        "updated_at": "2021-01-01T00:00:00+08:00",
    },
    {
        "cluster_id": BCS_CLUSTER_ID,
        "created_at": "2021-01-01T00:00:00+08:00",
        "creator": "admin",
        "description": "",
        "env_type": "dev",
        "has_image_secret": False,
        "id": 3,
        "name": "test-cluster-share-test2",
        "projectID": "1ce0ae294d63478ea46a2a1772acd8a7",
        "status": "",
        "updated_at": "2021-01-01T00:00:00+08:00",
    },
]


def subscription_statistic(params):
    return [
        {
            "subscription_id": SUBSCRIPTION_ID,
            "status": [
                {"status": "SUCCESS", "count": 0},
                {"status": "PENDING", "count": 0},
                {"status": "FAILED", "count": 0},
                {"status": "RUNNING", "count": 0},
            ],
            "versions": [],
            "instances": 0,
        }
    ]


@patch("apps.log_databus.tasks.bkdata.async_create_bkdata_data_id.delay", return_value=None)
class TestCollector(TestCase):
    def setUp(self) -> None:
        Space.objects.create(
            space_uid=SPACE_UID,
            bk_biz_id=BK_BIZ_ID,
            space_type_id=SpaceTypeEnum.BCS.value,
            space_type_name="容器项目",
            space_id=SPACE_ID,
            space_name="测试容器日志项目",
            space_code="testproject",
        )

    @patch(
        "apps.api.TransferApi.get_data_id",
        get_data_id,
    )
    @patch(
        "apps.api.TransferApi.get_result_table",
        lambda x: {"result_table_id": TABLE_ID} if x["table_id"] == TABLE_ID else {},
    )
    @patch("apps.api.TransferApi.create_data_id", lambda _: {"bk_data_id": BK_DATA_ID})
    @patch("apps.api.TransferApi.create_result_table", lambda _: {"table_id": TABLE_ID})
    @patch("apps.api.NodeApi.create_subscription", lambda _: {"subscription_id": SUBSCRIPTION_ID})
    @patch("apps.api.NodeApi.subscription_statistic", subscription_statistic)
    @patch("apps.api.NodeApi.run_subscription_task", lambda _: {"task_id": TASK_ID})
    @patch("apps.api.NodeApi.switch_subscription", lambda _: {})
    @patch("apps.api.NodeApi.check_subscription_task_ready", lambda _: True)
    @patch("apps.api.TransferApi.modify_data_id", lambda _: {"bk_data_id": BK_DATA_ID})
    @patch("apps.api.CCApi.search_module", CCModuleTest())
    @patch("apps.api.CCApi.list_biz_hosts", CCBizHostsTest())
    @patch("apps.decorators.user_operation_record.delay", return_value=None)
    @patch("apps.log_databus.tasks.bkdata.async_create_bkdata_data_id.delay", return_value=None)
    @override_settings(CACHES={"default": {"BACKEND": "django.core.cache.backends.dummy.DummyCache"}})
    def test_create(self, *args, **kwargs):
        params = copy.deepcopy(PARAMS)
        params = custom_params_valid(serializer=CollectorCreateSerializer, params=params)

        params["params"]["conditions"]["type"] = "separator"
        result = HostCollectorHandler().update_or_create(params)
        self.assertEqual(result["bk_data_id"], BK_DATA_ID)
        self.assertEqual(result["collector_config_name"], params["collector_config_name"])
        self.assertEqual(result["subscription_id"], SUBSCRIPTION_ID)
        self.assertEqual(result["task_id_list"], [str(TASK_ID)])
        self._test_retrieve(result["collector_config_id"])
        self._test_update(result["collector_config_id"])
        self._test_run_subscription_task(result["collector_config_id"])
        self._test_start(result["collector_config_id"])
        self._test_retry_target_nodes(result["collector_config_id"])
        self._test_get_target_mapping(result["collector_config_id"])
        self._test_get_subscription_status(result["collector_config_id"])
        self._test_get_subscription_task_detail(result["collector_config_id"])
        self._test_get_subscription_task_status(result["collector_config_id"])
        self._test_stop(result["collector_config_id"])
        self._test_destroy(result["collector_config_id"])

    @patch(
        "apps.api.TransferApi.get_data_id",
        get_data_id,
    )
    @patch(
        "apps.api.TransferApi.get_result_table",
        lambda x: {"result_table_id": TABLE_ID} if x["table_id"] == TABLE_ID else {},
    )
    @patch("apps.api.TransferApi.modify_data_id", lambda _: {"bk_data_id": BK_DATA_ID})
    @patch("apps.api.TransferApi.modify_result_table", lambda _: {"table_id": TABLE_ID})
    @patch("apps.api.NodeApi.update_subscription_info", lambda _: {"subscription_id": SUBSCRIPTION_ID})
    @patch("apps.api.NodeApi.run_subscription_task", lambda _: {"task_id": NEW_TASK_ID})
    def _test_update(self, collector_config_id, *args, **kwargs):
        params = copy.deepcopy(PARAMS)
        params["collector_config_id"] = collector_config_id

        new_collector_config_name = "新的名字"
        params["collector_config_name"] = new_collector_config_name

        params["target_nodes"] = [{"bk_inst_id": 34, "bk_obj_id": "module", "ip": "127.0.0.1", "bk_cloud_id": 1}]
        with self.assertRaises(CollectorConfigNotExistException):
            CollectorHandler(collector_config_id=9999)

        collector = HostCollectorHandler(collector_config_id=collector_config_id)
        result = collector.update_or_create(params)
        self.assertEqual(result["collector_config_name"], new_collector_config_name)

        self.assertListEqual(
            collector.data.target_subscription_diff,
            [
                {"type": "add", "bk_inst_id": 34, "bk_obj_id": "module"},
                {"type": "delete", "bk_inst_id": 33, "bk_obj_id": "module"},
            ],
        )

    @patch("apps.api.TransferApi.get_cluster_info")
    @patch("apps.utils.thread.MultiExecuteFunc.append")
    @patch("apps.utils.thread.MultiExecuteFunc.run")
    @patch("apps.api.CCApi.search_biz_inst_topo", lambda _: [])
    @patch("apps.api.CCApi.search_set", CCSetTest())
    def _test_retrieve(self, collector_config_id, mock_run, mock_append, mock_get_cluster_info):
        collector = HostCollectorHandler(collector_config_id=collector_config_id)
        mock_append.return_value = ""
        mock_run.return_value = CONFIG_DATA
        mock_get_cluster_info.return_value = CLUSTER_INFO
        result = collector.retrieve()

        self.assertEqual(result.get("data_encoding"), "UTF-8")
        self.assertIsNone(result.get("storage_cluster_id"))
        self.assertIsNone(result.get("retention"))
        self.assertEqual(result.get("collector_config_id"), collector_config_id)
        self.assertEqual(result.get("collector_scenario_id"), "row")

        collector = K8sCollectorHandler(collector_config_id=collector_config_id)
        mock_append.return_value = ""
        mock_run.return_value = CONFIG_DATA
        mock_get_cluster_info.return_value = CLUSTER_INFO
        result = collector.retrieve()

        self.assertEqual(result.get("data_encoding"), "UTF-8")
        self.assertIsNone(result.get("storage_cluster_id"))
        self.assertIsNone(result.get("retention"))
        self.assertEqual(result.get("collector_config_id"), collector_config_id)
        self.assertEqual(result.get("collector_scenario_id"), "row")

    @patch("apps.api.NodeApi.run_subscription_task", lambda _: {"task_id": LAST_TASK_ID})
    def _test_run_subscription_task(self, collector_config_id):
        scope = {"nodes": [{"ip": "127.0.0.1", "bk_cloud_id": 0}], "node_type": TargetNodeTypeEnum.INSTANCE.value}

        # 指定订阅节点
        collector1 = HostCollectorHandler(collector_config_id=collector_config_id)
        result1 = collector1._run_subscription_task(scope=scope)
        self.assertEqual(result1, collector1.data.task_id_list)

    @patch("apps.api.NodeApi.run_subscription_task", lambda _: {"task_id": 6})
    def _test_start(self, collector_config_id):
        collector = HostCollectorHandler(collector_config_id=collector_config_id)
        result = collector.start()
        self.assertEqual(result, ["6"])

        collector = K8sCollectorHandler(collector_config_id=collector_config_id)
        result = collector.start()
        self.assertEqual(result, True)

    @patch("apps.api.NodeApi.run_subscription_task", lambda _: {"task_id": 7})
    def _test_stop(self, collector_config_id):
        collector = HostCollectorHandler(collector_config_id=collector_config_id)
        result = collector.stop()
        self.assertEqual(result, ["7"])

        collector = K8sCollectorHandler(collector_config_id=collector_config_id)
        result = collector.stop()
        self.assertEqual(result, True)

    @patch("apps.api.NodeApi.retry_subscription", lambda _: {"task_id": 8})
    def _test_retry_target_nodes(self, collector_config_id):
        collector = HostCollectorHandler(collector_config_id=collector_config_id)
        task_id_list = copy.deepcopy(collector.data.task_id_list)
        task_id_list.append("8")
        params = {"instance_id_list": [{"instance_id": "xxx"}]}
        result = collector.retry_instances(params)
        self.assertEqual(result, task_id_list)

    @patch("apps.api.NodeApi.run_subscription_task", lambda _: {"task_id": 8})
    @patch("apps.api.NodeApi.delete_subscription", lambda _: DELETE_MSG)
    def _test_destroy(self, collector_config_id):
        collector = HostCollectorHandler(collector_config_id=collector_config_id)
        collector.destroy()

        with self.assertRaises(CollectorConfigNotExistException):
            CollectorHandler(collector_config_id=collector_config_id)

    def test_format_subscription_instance_status(self, *args, **kwargs):
        result = HostCollectorHandler.format_subscription_instance_status(TASK_RESULT_DATA, PLUGIN_RESULT_DATA)
        self.assertEqual(result, STATUS_DATA_RETURN)

    @patch("apps.api.CCApi.search_biz_inst_topo", lambda _: TOPO_TREE)
    @patch("apps.api.base.DataAPI.bulk_request", return_value=TASK_RESULT_DATA)
    @patch("apps.api.base.DataAPI.batch_request", return_value=PLUGIN_RESULT_DATA)
    def _test_get_subscription_status(self, collector_config_id, mock_bulk_request, mock_batch_request):
        collector = HostCollectorHandler(collector_config_id=collector_config_id)

        # 采集目标是HOST-INSTANCE
        collector.data.target_node_type = "INSTANCE"
        result = collector.get_subscription_status()
        self.assertFalse(result["contents"][0]["is_label"])
        self.assertEqual(result["contents"][0]["bk_obj_name"], "主机")
        self.assertEqual(result["contents"][0]["node_path"], "主机")
        self.assertEqual(result["contents"][0]["bk_obj_id"], "host")

        # 如果采集目标是HOST-TOPO
        collector.data.target_node_type = "TOPO"
        result2 = collector.get_subscription_status()
        self.assertFalse(result2["contents"][0]["is_label"])
        self.assertEqual(result2["contents"][0]["bk_obj_id"], "module")
        self.assertEqual(result2["contents"][0]["bk_inst_id"], 34)

    def test_get_node_mapping(self, *args, **kwargs):
        result = HostCollectorHandler().get_node_mapping(TOPO_TREE)
        self.assertEqual(result, TOPO_TREE_RETURN)

    def _test_get_target_mapping(self, collector_config_id):
        collector = HostCollectorHandler(collector_config_id=collector_config_id)
        collector.data.target_subscription_diff = [
            {"type": "add", "bk_inst_id": 2, "bk_obj_id": "biz"},
            {"type": "add", "bk_inst_id": 3, "bk_obj_id": "module"},
            {"type": "delete", "bk_inst_id": 4, "bk_obj_id": "set"},
            {"type": "modify", "bk_inst_id": 5, "bk_obj_id": "module"},
        ]
        result = collector.get_target_mapping()
        self.assertEqual({"module|5": "modify", "set|4": "delete", "module|3": "add", "biz|2": "add"}, result)

    @patch("apps.api.NodeApi.get_subscription_instance_status", lambda _: [PART_FAILED_INSTANCE_DATA])
    def _test_get_part_failed_subscription_status(self, collector_config_id):
        result = CollectorHandler().get_subscription_status_by_list([collector_config_id])
        self.assertEqual(
            result,
            [
                {
                    "collector_id": collector_config_id,
                    "subscription_id": SUBSCRIPTION_ID,
                    "status": "",
                    "status_name": "",
                    "total": 0,
                    "success": 0,
                    "failed": 0,
                    "pending": 0,
                }
            ],
        )

    @patch("apps.api.NodeApi.get_subscription_instance_status", lambda _: [FAILED_INSTANCE_DATA])
    def _test_get_failed_subscription_status(self, collector_config_id):
        result = CollectorHandler().get_subscription_status_by_list([collector_config_id])
        self.assertEqual(
            result,
            [
                {
                    "collector_id": collector_config_id,
                    "subscription_id": 2,
                    "status": "",
                    "status_name": "",
                    "total": 0,
                    "success": 0,
                    "failed": 0,
                    "pending": 0,
                }
            ],
        )

    @patch("apps.api.NodeApi.get_subscription_instance_status", lambda _: [SUCCESS_INSTANCE_DATA])
    def _test_get_success_subscription_status(self, collector_config_id):
        result = CollectorHandler().get_subscription_status_by_list([collector_config_id])
        self.assertEqual(
            result,
            [
                {
                    "collector_id": collector_config_id,
                    "subscription_id": 2,
                    "status": "",
                    "status_name": "正常",
                    "total": 1,
                    "success": 1,
                    "failed": 0,
                    "pending": 0,
                }
            ],
        )

    @patch("apps.api.NodeApi.get_subscription_instance_status", lambda _: [RUNNING_INSTANCE_DATA])
    def _test_get_running_subscription_status(self, collector_config_id):
        result = CollectorHandler().get_subscription_status_by_list([collector_config_id])
        self.assertEqual(
            result,
            [
                {
                    "collector_id": collector_config_id,
                    "subscription_id": 2,
                    "status": "RUNNING",
                    "status_name": "部署中",
                    "total": 1,
                    "success": 0,
                    "failed": 0,
                    "pending": 1,
                }
            ],
        )

    @patch("apps.api.NodeApi.get_subscription_task_detail", lambda _: TASK_DETAIL_DATA)
    def _test_get_subscription_task_detail(self, collector_config_id):
        collector = HostCollectorHandler(collector_config_id=collector_config_id)
        result = collector.get_subscription_task_detail("host|instance|host|127.0.0.1-0-0", task_id="24626")
        for i in ["unifytlogc", "下发插件配置", "更新插件部署状态", "渲染并下发配置", "重载插件进程"]:
            self.assertIn(i, result["log_detail"])
        self.assertEqual(result.get("log_result").get("status"), "FAILED")
        self.assertEqual(result.get("log_result").get("task_id"), 24626)
        self.assertEqual(result.get("log_result").get("instance_id"), "host|instance|host|127.0.0.1-0-0")

    def test_get_instance_log(self, *args, **kwargs):
        result = HostCollectorHandler.get_instance_log(TASK_DETAIL_DATA)
        result2 = HostCollectorHandler.get_instance_log({"steps": []})

        self.assertEqual(result, "[unifytlogc] 下发插件配置-重载插件进程")
        self.assertEqual(result2, "")

    @patch("apps.decorators.user_operation_record.delay", return_value=True)
    @patch("apps.api.NodeApi.switch_subscription", lambda _: {})
    @patch("apps.api.NodeApi.subscription_statistic", subscription_statistic)
    def test_format_task_instance_status(self, *args, **kwargs):
        _, create_result = TestCollectorHandler.create()
        collector_config_id = create_result["collector_config_id"]
        result = HostCollectorHandler(collector_config_id=collector_config_id).format_task_instance_status(
            [TASK_DETAIL_DATA]
        )
        self.assertEqual(result[0]["status"], "FAILED")
        self.assertEqual(result[0]["ip"], "127.0.0.1")
        self.assertEqual(result[0]["log"], "[unifytlogc] 下发插件配置-重载插件进程")
        self.assertEqual(result[0]["instance_id"], "host|instance|host|127.0.0.1-0-0")
        self.assertEqual(result[0]["instance_name"], "127.0.0.1")
        self.assertEqual(result[0]["task_id"], 24626)

    @patch("apps.api.CCApi.search_biz_inst_topo", lambda _: TOPO_TREE)
    @patch("apps.api.base.DataAPI.bulk_request", return_value=TASK_RESULT_DATA)
    def _test_get_subscription_task_status(self, collector_config_id, mock_bulk_request):
        collector = HostCollectorHandler(collector_config_id=collector_config_id)

        # 采集目标是HOST-TOPO
        result = collector.get_task_status(collector.data.task_id_list)
        self.assertTrue(result["contents"][0]["is_label"])
        self.assertEqual(result["contents"][0]["label_name"], "add")
        self.assertEqual(result["contents"][0]["bk_obj_id"], "module")
        self.assertEqual(result["contents"][0]["bk_inst_id"], 34)

        # 采集目标是HOST-INSTANCE
        collector.data.target_node_type = "INSTANCE"
        result2 = collector.get_task_status(collector.data.task_id_list)
        self.assertFalse(result2["contents"][0]["is_label"])
        self.assertEqual(result2["contents"][0]["bk_obj_name"], "主机")
        self.assertEqual(result2["contents"][0]["node_path"], "主机")
        self.assertEqual(result2["contents"][0]["bk_obj_id"], "host")

    @patch("apps.api.TransferApi.create_data_id", lambda _: {"bk_data_id": BK_DATA_ID})
    @patch(
        "apps.api.TransferApi.get_data_id",
        get_data_id,
    )
    @patch(
        "apps.api.TransferApi.get_result_table",
        lambda x: {"result_table_id": TABLE_ID} if x["table_id"] == TABLE_ID else {},
    )
    @patch("apps.api.TransferApi.create_result_table", lambda _: {"table_id": TABLE_ID})
    @patch("apps.api.NodeApi.create_subscription", lambda _: {"subscription_id": SUBSCRIPTION_ID})
    @patch("apps.api.NodeApi.subscription_statistic", subscription_statistic)
    @patch("apps.api.NodeApi.run_subscription_task", lambda _: {"task_id": TASK_ID})
    @patch("apps.api.NodeApi.switch_subscription", lambda _: {})
    @patch("apps.api.NodeApi.check_subscription_task_ready", lambda _: True)
    @patch("apps.api.TransferApi.modify_data_id", lambda _: {"bk_data_id": BK_DATA_ID})
    @patch("apps.api.CCApi.search_module", CCModuleTest())
    @patch("apps.api.CCApi.list_biz_hosts", CCBizHostsTest())
    @patch("apps.decorators.user_operation_record.delay", return_value=None)
    @patch("apps.log_databus.tasks.bkdata.async_create_bkdata_data_id.delay", return_value=None)
    @override_settings(CACHES={"default": {"BACKEND": "django.core.cache.backends.dummy.DummyCache"}})
    def test_pre_check(self, *args, **kwargs):
        params = copy.deepcopy(PARAMS)
        result = CollectorHandler().pre_check(
            params={"bk_biz_id": params["bk_biz_id"], "collector_config_name_en": params["collector_config_name_en"]}
        )
        self.assertEqual(result["allowed"], True)

        params = custom_params_valid(serializer=CollectorCreateSerializer, params=params)
        params["params"]["conditions"]["type"] = "separator"
        HostCollectorHandler().update_or_create(params)

        # 测试collector_config_name_en同名
        params = copy.deepcopy(PARAMS)
        result = CollectorHandler().pre_check(
            params={"bk_biz_id": params["bk_biz_id"], "collector_config_name_en": params["collector_config_name_en"]}
        )
        self.assertEqual(result["allowed"], False)

        result = CollectorHandler().pre_check(
            params={"bk_biz_id": params["bk_biz_id"], "collector_config_name_en": "1"}
        )
        self.assertEqual(result["allowed"], True)

    @patch(
        "apps.api.TransferApi.get_data_id",
        get_data_id,
    )
    @patch(
        "apps.api.TransferApi.get_result_table",
        lambda x: {"result_table_id": TABLE_ID} if x["table_id"] == TABLE_ID else {},
    )
    @patch("apps.api.TransferApi.create_data_id", lambda _: {"bk_data_id": BK_DATA_ID})
    @patch("apps.api.TransferApi.create_result_table", lambda _: {"table_id": TABLE_ID})
    @patch("apps.api.NodeApi.create_subscription", lambda _: {"subscription_id": SUBSCRIPTION_ID})
    @patch("apps.api.NodeApi.subscription_statistic", subscription_statistic)
    @patch("apps.api.NodeApi.run_subscription_task", lambda _: {"task_id": TASK_ID})
    @patch("apps.api.NodeApi.switch_subscription", lambda _: {})
    @patch("apps.api.NodeApi.check_subscription_task_ready", lambda _: True)
    @patch("apps.api.TransferApi.modify_data_id", lambda _: {"bk_data_id": BK_DATA_ID})
    @patch("apps.api.CCApi.search_module", CCModuleTest())
    @patch("apps.api.CCApi.list_biz_hosts", CCBizHostsTest())
    @patch("apps.decorators.user_operation_record.delay", return_value=None)
    @patch("apps.log_databus.tasks.bkdata.async_create_bkdata_data_id.delay", return_value=None)
    @override_settings(CACHES={"default": {"BACKEND": "django.core.cache.backends.dummy.DummyCache"}})
    def test_only_create_resolves_default_data_link(self, *args, **kwargs):
        data_link = DataLinkConfig.objects.create(
            link_group_name="public link",
            bk_biz_id=0,
            bk_tenant_id=settings.BK_APP_TENANT_ID,
            kafka_cluster_id=162858,
            transfer_cluster_id="bkte-bklog-gz-1",
            es_cluster_ids=[3],
            is_active=True,
        )
        params = custom_params_valid(serializer=CollectorCreateSerializer, params=copy.deepcopy(PARAMS))
        params["params"]["conditions"]["type"] = "separator"
        params["data_link_id"] = 0

        result = HostCollectorHandler().only_create_or_update_model(params)

        collector = CollectorConfig.objects.get(collector_config_id=result["collector_config_id"])
        self.assertEqual(collector.data_link_id, data_link.data_link_id)

    @patch("apps.api.BcsApi.list_cluster_by_project_id", lambda _, bk_tenant_id: PROJECT_CLUSTER_LIST)
    @patch("apps.api.BcsApi.list_project", lambda _: PROJECTS)
    @patch("apps.api.BcsApi.list_namespaces", lambda _, bk_tenant_id: LIST_NAMESPACES)
    def test_validate_container_config_yaml(self, *args, **kwargs):
        yaml_config = """
---
encoding: UTF-8
labelSelector:
  matchLabels:
    app.kubernetes.io/component: api-support
    app.kubernetes.io/instance: bk-apigateway
    app.kubernetes.io/name: bk-apigateway
logConfigType: std_log_config
namespaceSelector:
  any: false
  matchNames:
  - test-cluster-share-test1
  - test-cluster-share-test2
---
encoding: UTF-8
labelSelector:
  matchLabels:
    app.kubernetes.io/instance: bkmonitor
    app.kubernetes.io/name: influxdb-proxy
logConfigType: container_log_config
path:
  - /var/log/influxdb-proxy.log
  - /var/log/influxdb.log
namespaceSelector:
  any: false
  matchNames:
  - test-cluster-share-test1
  - test-cluster-share-test2
        """
        result = K8sCollectorHandler().validate_container_config_yaml(
            bk_biz_id=BK_BIZ_ID, bcs_cluster_id=BCS_CLUSTER_ID, yaml_config=yaml_config
        )
        self.assertTrue(result["parse_status"])

    @patch("apps.api.BcsApi.list_cluster_by_project_id", lambda _, bk_tenant_id: PROJECT_CLUSTER_LIST)
    @patch("apps.api.BcsApi.list_project", lambda _: PROJECTS)
    def test_list_bcs_clusters(self, *args, **kwargs):
        clusters = K8sCollectorHandler().list_bcs_clusters(BK_BIZ_ID)
        self.assertEqual(len(clusters), 1)
        self.assertEqual(BCS_CLUSTER_ID, clusters[0]["id"])

    def test_list_workload_type(self, *args, **kwargs):
        workload_type_list = K8sCollectorHandler().list_workload_type()
        self.assertEqual(
            workload_type_list,
            [WorkLoadType.DEPLOYMENT, WorkLoadType.JOB, WorkLoadType.DAEMON_SET, WorkLoadType.STATEFUL_SET],
        )

    @patch("apps.api.BcsApi.list_cluster_by_project_id", lambda _, bk_tenant_id: PROJECT_CLUSTER_LIST)
    @patch("apps.api.BcsApi.list_project", lambda _: PROJECTS)
    @patch("apps.api.BcsApi.list_namespaces", lambda _, bk_tenant_id: LIST_NAMESPACES)
    def test_list_namespace(self, *args, **kwargs):
        expect_namespace_list = {"test-cluster-share-test1", "test-cluster-share-test2"}

        result = K8sCollectorHandler().list_namespace(bk_biz_id=BK_BIZ_ID, bcs_cluster_id=BCS_CLUSTER_ID)
        result_ns = {r["id"] for r in result}
        self.assertSetEqual(expect_namespace_list, result_ns)


class TestCollectorDeleteAndStatus(TestCase):
    def create_collector(self, name="collector", **kwargs):
        return CollectorConfig.objects.create(
            bk_biz_id=1,
            collector_config_name=name,
            collector_scenario_id="row",
            category_id="application",
            **kwargs,
        )

    @patch("apps.decorators.user_operation_record.delay")
    @patch("apps.api.TransferApi.modify_data_id")
    @patch("apps.api.NodeApi.delete_subscription")
    @patch("apps.api.NodeApi.run_subscription_task", return_value={"task_id": 1})
    @patch("apps.api.NodeApi.switch_subscription")
    def test_destroy_preserves_full_name_and_suffix(self, switch, run, delete, modify, audit):
        names = ["a" * 42, "codex-bklog-20261021-141406-mlir-segment-r1", "a" * 50, "中文" * 25, "a" * 64]
        deletion_time = datetime.datetime(2026, 10, 26, 12, 34, 56)
        for name in names:
            with self.subTest(name=name):
                collector = self.create_collector(name, subscription_id=8, bk_data_id=123)
                with patch("apps.log_databus.handlers.collector.base.datetime") as clock:
                    clock.datetime.now.return_value = deletion_time
                    self.assertTrue(HostCollectorHandler(collector.collector_config_id).destroy())

                deleted = CollectorConfig.origin_objects.get(pk=collector.pk)
                self.assertTrue(deleted.is_deleted)
                self.assertEqual(deleted.collector_config_name, name + "_delete_20261026123456")
                self.assertEqual(len(deleted.collector_config_name), len(name) + 22)
                self.assertLessEqual(
                    len(deleted.collector_config_name),
                    CollectorConfig._meta.get_field("collector_config_name").max_length,
                )
                modify.assert_called_with(
                    {
                        "data_id": 123,
                        "data_name": deleted.collector_config_name,
                        "option": {"is_log_data": True},
                        "is_enable": False,
                    }
                )
        self.assertEqual(delete.call_count, len(names))

    def test_create_and_update_keep_api_name_limit(self):
        for serializer_class in (CollectorCreateSerializer, CollectorUpdateSerializer):
            for length in (50, 51):
                with self.subTest(serializer=serializer_class.__name__, length=length):
                    data = copy.deepcopy(PARAMS)
                    data["collector_config_name"] = "采" * length
                    serializer = serializer_class(data=data)
                    if length == 50:
                        self.assertTrue(serializer.is_valid(), serializer.errors)
                        self.assertEqual(
                            serializer.validated_data["collector_config_name"], data["collector_config_name"]
                        )
                    else:
                        self.assertFalse(serializer.is_valid())
                        self.assertEqual(serializer.errors["collector_config_name"][0].code, "max_length")

    @patch("apps.api.NodeApi.subscription_statistic")
    def test_batch_isolates_errors_and_preserves_running_stop(self, statistic):
        healthy = self.create_collector("healthy", subscription_id=10)
        inactive = self.create_collector("inactive", subscription_id=8, is_active=False)
        active = self.create_collector("active", subscription_id=9)
        stopping = self.create_collector("stopping", subscription_id=11, is_active=False)
        container = self.create_collector("container", environment=Environment.CONTAINER)
        ContainerCollectorConfig.objects.create(collector_config_id=container.pk, status="SUCCESS")

        def get_statistic(params):
            subscription_id = params["subscription_id_list"][0]
            if subscription_id in (8, 9):
                raise ApiResultError("subscription statistic failed", code=3800001)
            status = CollectStatus.RUNNING if subscription_id == 11 else CollectStatus.SUCCESS
            return [{"subscription_id": subscription_id, "instances": 2, "status": [{"status": status, "count": 2}]}]

        statistic.side_effect = get_statistic
        before = list(CollectorConfig.objects.order_by("pk").values())
        with patch("apps.log_databus.handlers.collector.base.logger.exception") as error:
            statuses = CollectorHandler().get_subscription_status_by_list(
                [healthy.pk, inactive.pk, active.pk, stopping.pk, container.pk]
            )
        result = {item["collector_id"]: item for item in statuses}
        self.assertEqual(len(result), 5)
        self.assertEqual(result[healthy.pk]["status"], CollectStatus.SUCCESS)
        self.assertEqual(result[healthy.pk]["success"], 2)
        self.assertEqual(result[inactive.pk]["status"], CollectStatus.TERMINATED)
        self.assertEqual(result[inactive.pk]["status_name"], RunStatus.TERMINATED)
        self.assertEqual(result[active.pk]["status"], CollectStatus.FAILED)
        self.assertEqual(result[active.pk]["total"], 0)
        self.assertEqual(result[stopping.pk]["status"], CollectStatus.RUNNING)
        self.assertEqual(result[stopping.pk]["pending"], 2)
        self.assertEqual(result[container.pk]["status"], CollectStatus.SUCCESS)
        self.assertEqual(result[container.pk]["success"], 1)
        self.assertEqual(statistic.call_count, 4)
        self.assertEqual(error.call_count, 2)
        for entry in error.call_args_list:
            self.assertIn(entry.args[1], [8, 9])
            self.assertIsInstance(entry.args[2], ApiResultError)
        self.assertEqual(list(CollectorConfig.objects.order_by("pk").values()), before)

    @patch("apps.log_databus.handlers.collector.base.logger.exception")
    @patch("apps.api.NodeApi.subscription_statistic")
    def test_query_errors_and_missing_statistics_use_existing_fallback(self, statistic, error):
        active = self.create_collector(subscription_id=8)
        for failure in [
            ApiResultError("invalid params", code=3800001),
            PermissionError("denied"),
            TimeoutError("timeout"),
        ]:
            with self.subTest(failure=failure):
                statistic.side_effect = failure
                result = CollectorHandler().get_subscription_status_by_list([active.pk])
                self.assertEqual(result[0]["status"], CollectStatus.FAILED)
                active.refresh_from_db()
                self.assertTrue(active.is_active)
                self.assertEqual(active.subscription_id, 8)
        self.assertEqual(error.call_count, 3)
        statistic.side_effect = None
        statistic.return_value = []
        result = CollectorHandler().get_subscription_status_by_list([active.pk])
        self.assertEqual(result[0]["status"], CollectStatus.FAILED)
        self.assertEqual(result[0]["total"], 0)


class TestBcsRuleScope(TestCase):
    def test_parent_stores_owner_even_without_children(self):
        rule = BcsRule.objects.create(
            rule_name="synthetic",
            bcs_project_id="example-project",
            bk_app_code="example-app",
            bk_biz_id=42,
            bcs_cluster_id="example-cluster",
        )
        request = SimpleNamespace(app=SimpleNamespace(verified=True, bk_app_code="example-app"))
        target = {"bk_biz_id": 42, "bcs_cluster_id": "example-cluster", "project_id": "example-project"}

        self.assertEqual(CollectorViewSet()._check_bcs_rule_access(request, rule.pk, target), "example-app")
        with self.assertRaises(PermissionDenied):
            CollectorViewSet()._check_bcs_rule_access(request, rule.pk, {**target, "project_id": "other-project"})

    def test_legacy_owner_is_recovered_from_duplicate_child_scopes(self):
        rule = BcsRule.objects.create(rule_name="synthetic", bcs_project_id="example-project")
        for name in ("first", "second"):
            CollectorConfig.objects.create(
                collector_config_name=name,
                bk_app_code="example-app",
                bk_biz_id=42,
                bcs_cluster_id="example-cluster",
                rule_id=rule.pk,
            )
        request = SimpleNamespace(app=SimpleNamespace(verified=True, bk_app_code="example-app"))
        self.assertEqual(CollectorViewSet()._check_bcs_rule_access(request, rule.pk), "example-app")

    def test_legacy_rule_without_owner_evidence_cannot_be_changed(self):
        rule = BcsRule.objects.create(rule_name="synthetic", bcs_project_id="example-project")
        request = SimpleNamespace(app=SimpleNamespace(verified=True, bk_app_code="example-app"))
        with self.assertRaises(PermissionDenied):
            CollectorViewSet()._check_bcs_rule_access(request, rule.pk)

    def test_archived_legacy_child_preserves_rule_retry(self):
        rule = BcsRule.objects.create(rule_name="synthetic", bcs_project_id="example-project")
        CollectorConfig.objects.create(
            collector_config_name="historical",
            bk_app_code="example-app",
            bk_biz_id=42,
            bcs_cluster_id="example-cluster",
            rule_id=rule.pk,
        ).delete()
        request = APIRequestFactory().post("/", {}, format="json")
        request.app = SimpleNamespace(verified=True, bk_app_code="example-app")

        response = CollectorViewSet.as_view({"post": "retry_bcs_collector"})(request, collector_config_id=rule.pk)

        self.assertTrue(response.data["result"])
        self.assertEqual(response.data["data"], {"rule_id": rule.pk})

    def test_earlier_rule_use_is_not_ownership_evidence(self):
        rule = BcsRule.objects.create(rule_name="synthetic", bcs_project_id="example-project")
        collector = CollectorConfig.objects.create(
            collector_config_name="historical",
            bk_app_code="example-app",
            bk_biz_id=42,
            bcs_cluster_id="example-cluster",
            rule_id=rule.pk,
        )
        CollectorConfig.origin_objects.filter(pk=collector.pk).update(
            created_at=rule.created_at - datetime.timedelta(days=1)
        )
        request = SimpleNamespace(app=SimpleNamespace(verified=True, bk_app_code="example-app"))

        with self.assertRaises(PermissionDenied):
            CollectorViewSet()._check_bcs_rule_access(request, rule.pk)
        collector.refresh_from_db()
        collector.delete()
        with self.assertRaises(PermissionDenied):
            CollectorViewSet()._check_bcs_rule_access(request, rule.pk)
