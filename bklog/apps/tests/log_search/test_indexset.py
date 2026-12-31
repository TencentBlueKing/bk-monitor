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
import json
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import MagicMock, call, patch

import arrow
from blueapps.account.models import User
from django.conf import settings
from django.db import transaction
from django.test import TestCase, override_settings
from rest_framework.test import APIRequestFactory

from apps.feature_toggle.models import FeatureToggle
from apps.log_clustering.constants import StorageTypeEnum
from apps.log_clustering.handlers.group import sync_group_clustering_routes
from apps.log_clustering.models import ClusteringConfig
from apps.log_databus.constants import DORIS_CLUSTER_TYPE, STORAGE_CLUSTER_TYPE
from apps.log_databus.exceptions import StorageNotExistException
from apps.log_databus.models import CollectorConfig, DataLinkConfig
from apps.log_search.constants import IndexSetDataType, IndexSetType
from apps.log_search.exceptions import IndexSetDorisQueryException, PlatformIndexRouterSyncException
from apps.log_search.handlers.index_group import IndexGroupHandler
from apps.log_search.handlers.index_set import BaseIndexSetHandler, IndexSetHandler
from apps.log_search.handlers.search.chart_handlers import ChartHandler
from apps.log_search.handlers.search.mapping_handlers import MappingHandlers
from apps.log_search.models import (
    BizProperty,
    IndexSetFieldsConfig,
    IndexSetTag,
    LogIndexSet,
    LogIndexSetData,
    Scenario,
    TAG_TYPE_INNER,
    UserIndexSetFieldsConfig,
)
from apps.log_unifyquery.handler.chart import UnifyQueryChartHandler
from apps.tests.utils import FakeRedis
from bkm_space.define import Space

BK_BIZ_ID = 1
SPACE_UID = "bkcc__2"
STORAGE_CLUSTER_ID = 1
SUCCESS_STATUS_CODE = 200
SOURCE_APP_CODE = "log-search-4"
SCENARIO_ID_ES = "es"
SCENARIO_ID_BKDATA = "bkdata"

OVERRIDE_MIDDLEWARE = "apps.tests.middlewares.OverrideMiddleware"

CLUSTER_INFO = [
    {
        "cluster_config": {
            "cluster_id": 1,
            "cluster_name": "",
            "display_name": "",
            "port": 123,
            "domain_name": "",
            "version": "7.x",
        }
    }
]
CLUSTER_INFO_WITH_AUTH = [
    {
        "cluster_config": {"cluster_id": 1, "cluster_name": "", "display_name": "", "version": "7.x"},
        "auth_info": {"username": "", "password": ""},
        "cluster_type": "elasticsearch",
    }
]
CLUSTER_INFOS = {"2_bklog.test3333": {"cluster_config": {"cluster_id": 1, "cluster_name": ""}}}

MAPPING_LIST = [
    {"properties": {"date": {"type": "timestamp"}, "log": {"type": "string"}, "server_id": {"type": "long"}}}
]

QUERY_ALIAS_SETTINGS = {
    "alias_settings": [
        {
            "field_name": "a",
            "query_alias": "a_alias",
            "path_type": "string",
        }
    ]
}

ALIAS_SETTINGS_RESULT = {"result": True, "data": {"index_set_id": "1"}, "code": 0, "message": ""}

CREATE_SUCCESS = {
    "result": True,
    "data": {
        "bcs_project_id": "",
        "index_set_id": 5,
        "view_roles": [],
        "bkdata_project_id": None,
        "indexes": [],
        "is_trace_log": False,
        "time_field": "abc",
        "time_field_type": "date",
        "time_field_unit": "millisecond",
        "index_set_name": "登陆日志",
        "storage_cluster_id": 1,
        "category_id": "other_rt",
        "scenario_id": "es",
        "project_id": 0,
        "query_alias_settings": None,
        "space_uid": "bkcc__2",
        "bkdata_auth_url": "",
        "created_at": "2021-06-26 16:06:18+0800",
        "created_by": "admin",
        "updated_at": "2021-06-26 16:06:18+0800",
        "updated_by": "admin",
        "is_deleted": False,
        "deleted_at": None,
        "deleted_by": None,
        "collector_config_id": None,
        "source_id": None,
        "orders": 0,
        "pre_check_tag": True,
        "pre_check_msg": None,
        "is_active": True,
        "fields_snapshot": None,
        "source_app_code": settings.APP_CODE,
        "tag_ids": [],
        "is_editable": True,
        "is_group": False,
        "parent_index_set_ids": None,
        "parent_index_set_names": None,
        "sort_fields": [],
        "target_fields": [],
        "result_window": 10000,
        "max_analyzed_offset": 0,
        "max_async_count": 0,
        "doris_table_id": None,
        "support_doris": False,
        "is_platform_index": False,
        "platform_index_filter": None,
        "platform_index_visibility": None,
    },
    "code": 0,
    "message": "",
}

DELETE_SUCCESS = {"message": "", "code": 0, "data": None, "result": True}

UPDATE_INDEX_SET = {
    "bcs_project_id": "",
    "index_set_id": 102,
    "view_roles": [],
    "bkdata_project_id": None,
    "indexes": [
        {
            "index_id": 204,
            "index_set_id": 102,
            "bk_biz_id": None,
            "source_id": None,
            "source_name": "--",
            "result_table_id": "log_xxx",
            "scenario_id": "es",
            "storage_cluster_id": 3,
            "time_field": "timestamp",
            "result_table_name": None,
            "apply_status": "normal",
            "apply_status_name": "正常",
        },
        {
            "index_id": 203,
            "index_set_id": 102,
            "bk_biz_id": 1,
            "source_id": None,
            "source_name": "--",
            "result_table_id": "591_xx",
            "scenario_id": "log",
            "storage_cluster_id": 6,
            "time_field": "timestamp",
            "result_table_name": None,
            "apply_status": "normal",
            "apply_status_name": "正常",
        },
    ],
    "is_trace_log": False,
    "time_field": "abc",
    "time_field_type": "date",
    "time_field_unit": "millisecond",
    "created_at": "2021-06-26 16:19:32+0800",
    "created_by": "admin",
    "updated_at": "2021-06-26 16:19:32+0800",
    "updated_by": "admin",
    "is_deleted": False,
    "deleted_at": None,
    "deleted_by": None,
    "index_set_name": "登陆日志",
    "project_id": 0,
    "query_alias_settings": None,
    "space_uid": "bkcc__2",
    "category_id": "host",
    "collector_config_id": None,
    "scenario_id": "es",
    "storage_cluster_id": 1,
    "source_id": None,
    "orders": 0,
    "pre_check_tag": True,
    "pre_check_msg": None,
    "is_active": True,
    "fields_snapshot": "{}",
    "source_app_code": settings.APP_CODE,
    "tag_ids": [],
    "is_editable": True,
    "is_group": False,
    "sort_fields": [],
    "target_fields": [],
    "result_window": 10000,
    "max_analyzed_offset": 0,
    "max_async_count": 0,
    "doris_table_id": None,
    "support_doris": False,
    "is_platform_index": False,
    "platform_index_filter": None,
    "platform_index_visibility": None,
}

NOT_EDITABLE_RETURN = {
    "result": False,
    "code": "3600001",
    "data": None,
    "message": "索引集登陆日志禁止编辑（3600001）",
    "errors": None,
}

INDEX_SET_LISTS = {
    "total": 1,
    "list": [
        {
            "index_set_id": 31,
            "view_roles": [],
            "bkdata_project_id": None,
            "bcs_project_id": "",
            "indexes": [
                {
                    "index_id": 62,
                    "index_set_id": 31,
                    "bk_biz_id": None,
                    "source_id": None,
                    "source_name": "--",
                    "result_table_id": "log_xxx",
                    "scenario_id": "es",
                    "storage_cluster_id": 3,
                    "time_field": "timestamp",
                    "result_table_name": None,
                    "apply_status": "normal",
                    "apply_status_name": "正常",
                },
                {
                    "index_id": 61,
                    "index_set_id": 31,
                    "bk_biz_id": 1,
                    "source_id": None,
                    "source_name": "--",
                    "result_table_id": "591_xx",
                    "scenario_id": "log",
                    "storage_cluster_id": 6,
                    "time_field": "timestamp",
                    "result_table_name": None,
                    "apply_status": "normal",
                    "apply_status_name": "正常",
                },
            ],
            "is_trace_log": False,
            "time_field": "abc",
            "time_field_type": "date",
            "time_field_unit": "millisecond",
            "created_at": "2021-06-26 16:11:58+0800",
            "created_by": "admin",
            "updated_at": "2021-06-26 16:11:58+0800",
            "updated_by": "admin",
            "is_deleted": False,
            "deleted_at": None,
            "deleted_by": None,
            "index_set_name": "登陆日志",
            "project_id": 0,
            "query_alias_settings": None,
            "space_uid": "bkcc__2",
            "category_id": "other_rt",
            "collector_config_id": None,
            "scenario_id": "es",
            "storage_cluster_id": 1,
            "source_id": None,
            "orders": 0,
            "pre_check_tag": True,
            "pre_check_msg": None,
            "is_active": True,
            "fields_snapshot": "{}",
            "source_app_code": settings.APP_CODE,
            "tags": [],
            "category_name": "其他",
            "scenario_name": "第三方ES",
            "storage_cluster_name": "",
            "apply_status": "normal",
            "apply_status_name": "正常",
            "bk_biz_id": 2,
            "permission": {},
            "is_editable": True,
            "is_group": False,
            "sort_fields": [],
            "target_fields": [],
            "result_window": 10000,
            "storage_cluster_domain_name": "",
            "storage_cluster_port": 123,
            "max_analyzed_offset": 0,
            "max_async_count": 0,
            "doris_table_id": None,
            "support_doris": False,
            "is_platform_index": False,
            "platform_index_filter": None,
            "platform_index_visibility": None,
        }
    ],
}

TOKEN_PERMISSIONS = {
    "permissions": [
        {
            "status": "active",
            "data_token_id": 592,
            "scope_id_key": "result_table_id",
            "updated_by": "admin",
            "created_at": "2020-04-26 17:35:50",
            "description": None,
            "scope_name_key": "result_table_name",
            "updated_at": "2020-04-26 17:35:50",
            "created_by": "admin",
            "scope_display": {"result_table_name": "2_test_table_1"},
            "scope": {
                "result_table_name": "2_test_table_1",
                "result_table_id": "2_test_table_1",
                "description": "测试表1",
            },
            "object_class": "result_table",
            "id": 4297,
            "scope_object_class": "result_table",
            "action_id": "result_table.query_data",
        }
    ]
}

SYSC_AUTH_STATUS_RESULT = [
    {
        "index_id": 154,
        "index_set_id": 135,
        "bk_biz_id": None,
        "source_id": None,
        "source_name": "--",
        "result_table_id": "log_xxx",
        "scenario_id": "es",
        "storage_cluster_id": 6,
        "time_field": "timestamp",
        "result_table_name": None,
        "apply_status": "normal",
        "apply_status_name": "正常",
    },
    {
        "index_id": 153,
        "index_set_id": 135,
        "bk_biz_id": 1,
        "source_id": None,
        "source_name": "--",
        "result_table_id": "591_xx",
        "scenario_id": "log",
        "storage_cluster_id": 6,
        "time_field": "timestamp",
        "result_table_name": None,
        "apply_status": "normal",
        "apply_status_name": "正常",
    },
]

RETRIEVE_LIST = {
    "bcs_project_id": "",
    "index_set_id": 63,
    "view_roles": [],
    "bkdata_project_id": None,
    "bk_biz_id": 2,
    "apply_status": "normal",
    "apply_status_name": "正常",
    "storage_cluster_name": "",
    "tags": [],
    "storage_cluster_domain_name": "",
    "storage_cluster_port": 123,
    "scenario_name": "第三方ES",
    "category_name": "其他",
    "indexes": [
        {
            "index_id": 126,
            "index_set_id": 63,
            "bk_biz_id": None,
            "source_id": None,
            "source_name": "--",
            "result_table_id": "log_xxx",
            "scenario_id": "es",
            "storage_cluster_id": 3,
            "time_field": "timestamp",
            "result_table_name": None,
            "apply_status": "normal",
            "apply_status_name": "正常",
        },
        {
            "index_id": 125,
            "index_set_id": 63,
            "bk_biz_id": 1,
            "source_id": None,
            "source_name": "--",
            "result_table_id": "591_xx",
            "scenario_id": "log",
            "storage_cluster_id": 6,
            "time_field": "timestamp",
            "result_table_name": None,
            "apply_status": "normal",
            "apply_status_name": "正常",
        },
    ],
    "is_trace_log": False,
    "time_field": "abc",
    "time_field_type": "date",
    "time_field_unit": "millisecond",
    "source_name": "--",
    "created_at": "2021-06-26 16:15:41+0800",
    "created_by": "admin",
    "updated_at": "2021-06-26 16:15:41+0800",
    "updated_by": "admin",
    "is_deleted": False,
    "deleted_at": None,
    "deleted_by": None,
    "index_set_name": "登陆日志",
    "project_id": 0,
    "query_alias_settings": None,
    "space_uid": "bkcc__2",
    "category_id": "other_rt",
    "collector_config_id": None,
    "scenario_id": "es",
    "storage_cluster_id": 1,
    "source_id": None,
    "orders": 0,
    "parent_index_set_ids": [],
    "pre_check_tag": True,
    "pre_check_msg": None,
    "is_active": True,
    "fields_snapshot": "{}",
    "source_app_code": settings.APP_CODE,
    "is_editable": True,
    "is_group": False,
    "sort_fields": [],
    "target_fields": [],
    "result_window": 10000,
    "max_analyzed_offset": 0,
    "max_async_count": 0,
    "doris_table_id": None,
    "support_doris": False,
    "is_platform_index": False,
    "platform_index_filter": None,
    "platform_index_visibility": None,
}
MULTI_RESULT = {}
FIELDS_LIST = [
    {
        "field_type": "keyword",
        "field_name": "a",
        "field_alias": "",
        "is_display": False,
        "is_editable": True,
        "tag": "dimension",
        "origin_field": "",
        "es_doc_values": True,
        "is_analyzed": False,
        "field_operator": [
            {"operator": "=", "label": "=", "placeholder": "请选择或直接输入，Enter分隔", "wildcard_operator": "=~"},
        ],
        "is_built_in": False,
        "is_case_sensitive": False,
        "tokenize_on_chars": "",
        "description": "",
    }
]


class Dummy(dict):
    def __getitem__(self, item):
        return {}


@patch("apps.iam.handlers.drf.BusinessActionPermission.has_permission", return_value=True)
@patch("apps.log_search.tasks.mapping.sync_single_index_set_mapping_snapshot.delay", return_value=None)
@patch("apps.log_databus.tasks.bkdata.async_create_bkdata_data_id", return_value=None)
@patch("apps.iam.handlers.drf.InstanceActionPermission.has_permission", return_value=True)
@patch("apps.iam.handlers.drf.ViewBusinessPermission.has_permission", return_value=True)
@patch("apps.iam.handlers.permission.Permission.batch_is_allowed", return_value=Dummy())
@patch("apps.decorators.user_operation_record.delay", return_value=None)
class TestIndexSet(TestCase):
    def setUp(self) -> None:
        if User.objects.filter(username="admin").exists():
            return
        User.objects.create_superuser(username="admin")

    @staticmethod
    def sync_index_id(index_sets, ids):
        for index, i_s in enumerate(index_sets["indexes"]):
            i_s["index_id"] = ids[index]

    @staticmethod
    def sync_indexes(index_sets, **kwargs):
        for i_s in index_sets["indexes"]:
            for key, value in kwargs.items():
                i_s[key] = value

    @staticmethod
    def sync_params(index_set, **kwargs):
        for key, value in kwargs.items():
            index_set[key] = value

    @patch("apps.log_search.tasks.mapping.sync_index_set_mapping_snapshot.delay", return_value=None)
    @patch("apps.utils.bk_data_auth.BkDataAuthHandler.filter_unauthorized_rt_by_user", return_value=[])
    @patch(
        "apps.utils.bk_data_auth.BkDataAuthHandler.list_authorized_rt_by_token",
        return_value=["591_xx", "log_xxx"],
    )
    @patch("apps.api.TransferApi.get_cluster_info", return_value=CLUSTER_INFO_WITH_AUTH)
    @patch("apps.api.BkLogApi.mapping", return_value=MAPPING_LIST)
    @patch("apps.api.TransferApi.get_result_table_storage", lambda _: CLUSTER_INFOS)
    @patch("apps.api.BkDataAuthApi.get_auth_token", return_value=TOKEN_PERMISSIONS)
    @override_settings(MIDDLEWARE=(OVERRIDE_MIDDLEWARE,))
    def test_sync_auth_status(self, *args, **kwargs):
        """
        测试API [POST] sync_auth_status
        """
        data = {
            "index_set_name": "登陆日志",
            "space_uid": SPACE_UID,
            "storage_cluster_id": STORAGE_CLUSTER_ID,
            "result_table_id": "591_xx",
            "category_id": "other_rt",
            "scenario_id": SCENARIO_ID_BKDATA,
            "view_roles": [],
            "indexes": [
                {
                    "bk_biz_id": BK_BIZ_ID,
                    "result_table_id": "591_xx",
                    "time_field": "timestamp",
                    "scenario_id": "log",
                    "storage_cluster_id": 6,
                },
                {
                    "bk_biz_id": None,
                    "result_table_id": "log_xxx",
                    "time_field": "timestamp",
                    "scenario_id": "es",
                    "storage_cluster_id": 6,
                },
            ],
            "is_trace_log": "0",
            "time_field": "abc",
            "time_field_type": "date",
            "time_field_unit": "millisecond",
        }

        path = "/api/v1/index_set/"

        self.client.post(path=path, data=json.dumps(data), content_type="application/json")

        index_set = LogIndexSet.objects.all().first()
        index_set_id = index_set.index_set_id
        index_ids = [i["index_id"] for i in index_set.indexes]

        path = "/api/v1/index_set/" + str(index_set_id) + "/sync_auth_status/"

        response = self.client.post(path=path)
        content = json.loads(response.content)

        for index, item in enumerate(SYSC_AUTH_STATUS_RESULT):
            item["index_set_id"] = index_set_id
            item["index_id"] = index_ids[index]

        self.assertEqual(response.status_code, SUCCESS_STATUS_CODE)
        self.assertEqual(content["data"], SYSC_AUTH_STATUS_RESULT)

    @patch("apps.api.TransferApi.get_cluster_info", return_value=CLUSTER_INFO)
    @override_settings(MIDDLEWARE=(OVERRIDE_MIDDLEWARE,))
    def test_list_index_set(self, *args, **kwargs):
        """
        测试 索引集-列表 api.v1.index_set
        """
        # 插入一条索引集记录
        self.do_create_index_set(self)

        # 取到插入数据的一些字段
        index_set = LogIndexSet.objects.all().first()

        index_set_id = index_set.index_set_id
        created_at = arrow.get(index_set.created_at).to(settings.TIME_ZONE).strftime(settings.BKDATA_DATETIME_FORMAT)
        updated_at = arrow.get(index_set.updated_at).to(settings.TIME_ZONE).strftime(settings.BKDATA_DATETIME_FORMAT)
        index_ids = [i["index_id"] for i in index_set.indexes]

        path = "/api/v1/index_set/"
        data = {"space_uid": SPACE_UID, "page": 1, "pagesize": 2}
        response = self.client.get(path=path, data=data)
        content = json.loads(response.content)

        # 同步测试数据库中一些实时和自增的字段
        self.sync_index_id(INDEX_SET_LISTS["list"][0], index_ids)
        self.sync_indexes(INDEX_SET_LISTS["list"][0], index_set_id=index_set_id)
        self.sync_params(
            INDEX_SET_LISTS["list"][0],
            index_set_id=index_set_id,
            created_at=created_at,
            updated_at=updated_at,
        )

        self.assertEqual(response.status_code, SUCCESS_STATUS_CODE)
        data = content["data"]
        self.maxDiff = 100000

        self.assertEqual(data, INDEX_SET_LISTS)

    @patch("apps.log_search.tasks.mapping.sync_index_set_mapping_snapshot.delay", return_value=None)
    # @patch("apps.log_search.handlers.index_set.LogIndexSetDataHandler.post_add_log.delay", return_value=True)
    @patch("apps.api.TransferApi.get_cluster_info", return_value=CLUSTER_INFO_WITH_AUTH)
    @patch("apps.log_search.models.LogIndexSetData.objects.filter", return_value=LogIndexSetData.objects.none())
    @patch("apps.api.BkLogApi.mapping", return_value=MAPPING_LIST)
    @patch("apps.api.TransferApi.get_result_table_storage", lambda _: CLUSTER_INFOS)
    @patch("apps.api.TransferApi.create_or_update_log_router", return_value=None)
    @override_settings(MIDDLEWARE=(OVERRIDE_MIDDLEWARE,))
    def do_create_index_set(self, *args, **kwargs):
        """
        添加一条索引集数据
        """
        data = {
            "index_set_name": "登陆日志",
            "space_uid": SPACE_UID,
            "storage_cluster_id": STORAGE_CLUSTER_ID,
            "result_table_id": "591_xx",
            "category_id": "other_rt",
            "scenario_id": SCENARIO_ID_ES,
            "view_roles": [],
            "indexes": [
                {
                    "bk_biz_id": BK_BIZ_ID,
                    "result_table_id": "591_xx",
                    "time_field": "timestamp",
                    "scenario_id": "log",
                    "storage_cluster_id": 6,
                },
                {
                    "bk_biz_id": None,
                    "result_table_id": "log_xxx",
                    "time_field": "timestamp",
                    "scenario_id": "es",
                    "storage_cluster_id": 3,
                },
            ],
            "is_trace_log": "0",
            "time_field": "abc",
            "time_field_type": "date",
            "time_field_unit": "millisecond",
        }

        path = "/api/v1/index_set/"

        response = self.client.post(path=path, data=json.dumps(data), content_type="application/json")
        return response

    @patch(
        "apps.log_search.handlers.index_set.UnifyQueryMappingHandler.get_fields_by_result_tables",
        return_value=MULTI_RESULT,
    )
    @patch("apps.api.BkLogApi.mapping", return_value=[])
    @patch("apps.api.TransferApi.create_or_update_log_router", return_value=None)
    @override_settings(MIDDLEWARE=(OVERRIDE_MIDDLEWARE,))
    @FakeRedis("apps.utils.cache.cache")
    def do_update_alias_settings(self, *args, **kwargs):
        """
        更新别名配置
        """
        path = f"/api/v1/search/index_set/{kwargs['index_set_id']}/alias_settings/"
        response = self.client.post(path=path, data=json.dumps(QUERY_ALIAS_SETTINGS), content_type="application/json")
        return response

    @override_settings(MIDDLEWARE=(OVERRIDE_MIDDLEWARE,))
    def test_create_index_set(self, *args, **kwargs):
        """
        测试API [POST] create_index_set
        """

        response = self.do_create_index_set(self)

        content = json.loads(response.content)

        index_set_id = content["data"]["index_set_id"]
        created_at = content["data"]["created_at"]
        updated_at = content["data"]["updated_at"]

        CREATE_SUCCESS["data"].update(
            {"index_set_id": index_set_id, "created_at": created_at, "updated_at": updated_at}
        )
        self.maxDiff = 100000
        self.assertEqual(response.status_code, SUCCESS_STATUS_CODE)
        self.assertEqual(content, CREATE_SUCCESS)

        # 验证别名配置
        MULTI_RESULT.update({index_set_id: (FIELDS_LIST, [])})
        response = self.do_update_alias_settings(index_set_id=index_set_id)
        self.assertEqual(response.status_code, SUCCESS_STATUS_CODE)
        ALIAS_SETTINGS_RESULT["data"].update({"index_set_id": str(index_set_id)})
        content = json.loads(response.content)
        index_set = LogIndexSet.objects.get(index_set_id=index_set_id)
        self.assertEqual(index_set.query_alias_settings, QUERY_ALIAS_SETTINGS["alias_settings"])
        self.assertEqual(content, ALIAS_SETTINGS_RESULT)

    @patch("apps.log_search.tasks.mapping.sync_index_set_mapping_snapshot.delay", return_value=None)
    @patch("apps.api.BkLogApi.mapping", return_value=MAPPING_LIST)
    @patch("apps.log_search.handlers.index_set.sync_index_set_archive.delay", return_value=None)
    @patch("apps.api.TransferApi.create_or_update_log_router", return_value=None)
    @override_settings(MIDDLEWARE=(OVERRIDE_MIDDLEWARE,))
    def test_update_index_set(self, *args, **kwargs):
        """
        测试API [POST] update_index_set
        """
        # 插入一条索引集记录
        self.do_create_index_set(self)

        # 获取插入索引集的一些信息
        index_set = LogIndexSet.objects.all().first()
        index_set_id = index_set.index_set_id
        space_uid = index_set.space_uid
        storage_cluster_id = index_set.storage_cluster_id
        scenario_id = index_set.scenario_id
        index_ids = [i["index_id"] for i in index_set.indexes]

        data = {
            "space_uid": space_uid,
            "scenario_id": scenario_id,
            "index_set_name": "登陆日志",
            "view_roles": [],
            "storage_cluster_id": storage_cluster_id,
            "category_id": "host",
            "indexes": [
                {"bk_biz_id": BK_BIZ_ID, "result_table_id": "591_xx", "time_field": "timestamp"},
                {"bk_biz_id": None, "result_table_id": "log_xxx", "time_field": "timestamp"},
            ],
            "time_field": "abc",
            "time_field_type": "date",
            "time_field_unit": "millisecond",
        }

        path = "/api/v1/index_set/" + str(index_set_id) + "/"

        response = self.client.patch(path=path, data=json.dumps(data), content_type="application/json")

        content = json.loads(response.content)

        created_at = content["data"]["created_at"]
        updated_at = content["data"]["updated_at"]

        # 同步测试数据库中一些实时和自增的字段
        self.sync_indexes(UPDATE_INDEX_SET, index_set_id=index_set_id)
        self.sync_index_id(UPDATE_INDEX_SET, index_ids)
        self.sync_params(UPDATE_INDEX_SET, index_set_id=index_set_id, created_at=created_at, updated_at=updated_at)

        self.assertEqual(response.status_code, SUCCESS_STATUS_CODE)
        self.maxDiff = 1000000
        self.assertEqual(content["data"], UPDATE_INDEX_SET)

        # 测试不可编辑字段 为True下仍可以编辑
        index_set.is_editable = False
        index_set.save()
        response = self.client.patch(path=path, data=json.dumps(data), content_type="application/json")
        content = json.loads(response.content)
        created_at = content["data"]["created_at"]
        updated_at = content["data"]["updated_at"]

        check_data = copy.deepcopy(UPDATE_INDEX_SET)
        self.sync_params(
            check_data, index_set_id=index_set_id, created_at=created_at, updated_at=updated_at, is_editable=False
        )
        self.assertEqual(json.loads(response.content)["data"], check_data)

    @override_settings(MIDDLEWARE=(OVERRIDE_MIDDLEWARE,))
    def test_delete_index_set(self, *args):
        """
        测试API [DELETE] delete_index_set
        """

        # 插入一条索引集记录
        self.do_create_index_set(self)

        # 获取插入索引集的id
        index_set = LogIndexSet.objects.all().first()
        index_set_id = index_set.index_set_id

        path = "/api/v1/index_set/"
        path += str(index_set_id) + "/"

        response = self.client.delete(path=path)
        content = json.loads(response.content)

        self.assertEqual(response.status_code, SUCCESS_STATUS_CODE)
        self.assertEqual(content, DELETE_SUCCESS)

    @patch("apps.api.TransferApi.get_cluster_info", return_value=CLUSTER_INFO)
    @override_settings(MIDDLEWARE=(OVERRIDE_MIDDLEWARE,))
    def test_retrieve_index_set(self, *args):
        """
        测试API [GET] retrieve_index_set
        """
        # 插入一条索引集记录
        self.do_create_index_set(self)

        # 获取一些自增的字段，以更新到验证数据中
        index_set = LogIndexSet.objects.all().first()
        index_set_id = index_set.index_set_id
        index_ids = [i["index_id"] for i in index_set.indexes]
        created_at = arrow.get(index_set.created_at).to(settings.TIME_ZONE).strftime(settings.BKDATA_DATETIME_FORMAT)
        updated_at = arrow.get(index_set.updated_at).to(settings.TIME_ZONE).strftime(settings.BKDATA_DATETIME_FORMAT)

        path = "/api/v1/index_set/" + str(index_set_id) + "/"

        response = self.client.get(path=path)
        content = json.loads(response.content)

        # 同步测试数据库中一些实时和自增的字段
        self.sync_index_id(RETRIEVE_LIST, index_ids)
        self.sync_indexes(RETRIEVE_LIST, index_set_id=index_set_id)
        self.sync_params(RETRIEVE_LIST, index_set_id=index_set_id, created_at=created_at, updated_at=updated_at)

        self.assertEqual(response.status_code, SUCCESS_STATUS_CODE)
        self.maxDiff = 100000
        self.assertEqual(content["data"], RETRIEVE_LIST)


@patch("apps.iam.handlers.drf.BusinessActionPermission.has_permission", return_value=True)
@patch("apps.iam.handlers.drf.InstanceActionPermission.has_permission", return_value=True)
@patch("apps.iam.handlers.drf.ViewBusinessPermission.has_permission", return_value=True)
@patch("apps.iam.handlers.permission.Permission.batch_is_allowed", return_value=Dummy())
class IndexGroupViewSetTestCase(TestCase):
    def setUp(self):
        self.do_create_index_group()

    @override_settings(MIDDLEWARE=(OVERRIDE_MIDDLEWARE,))
    def do_create_index_group(self, *args, **kwargs):
        path = "/api/v1/index_group/"
        data = {"space_uid": SPACE_UID, "index_set_name": "new_group"}
        response = self.client.post(path, data)
        content = json.loads(response.content)

        self.assertEqual(response.status_code, SUCCESS_STATUS_CODE)
        self.assertIn("index_set_id", content["data"])

        # 验证数据库
        new_group = LogIndexSet.objects.get(index_set_id=content["data"]["index_set_id"])
        self.assertEqual(new_group.index_set_name, "new_group")
        self.assertEqual(new_group.space_uid, SPACE_UID)
        self.assertTrue(new_group.is_group)
        self.index_group = new_group

    @override_settings(MIDDLEWARE=(OVERRIDE_MIDDLEWARE,))
    @patch("apps.log_search.models.SpaceApi.get_space_detail")
    def test_list_index_groups(self, mock_get_space_detail, *args, **kwargs):
        mock_space = Space(
            id=2,
            space_type_id="bkcc",
            space_id="2",
            space_name="蓝鲸",
            status="normal",
            space_code="2",
            space_uid="bkcc__2",
            type_name="业务",
            bk_biz_id=2,
            extend={
                "status": "normal",
                "language": "zh-hans",
                "resources": [{"resource_id": "blueking", "resource_type": "bkci"}],
                "time_zone": "Asia/Shanghai",
                "display_name": "[业务] 蓝鲸",
                "is_bcs_valid": False,
            },
            bk_tenant_id="system",
        )

        mock_get_space_detail.return_value = mock_space

        path = "/api/v1/index_group/"
        data = {"space_uid": SPACE_UID}

        response = self.client.get(path, data)
        content = json.loads(response.content)

        self.assertEqual(response.status_code, SUCCESS_STATUS_CODE)
        index_groups = content["data"]["list"]
        self.assertEqual(len(index_groups), 1)
        self.assertEqual(index_groups[0]["index_set_id"], self.index_group.index_set_id)
        self.assertEqual(index_groups[0]["index_set_name"], "new_group")
        self.assertEqual(index_groups[0]["index_count"], 0)

    @override_settings(MIDDLEWARE=(OVERRIDE_MIDDLEWARE,))
    def test_update_index_group(self, *args, **kwargs):
        path = f"/api/v1/index_group/{self.index_group.index_set_id}/"
        data = {"index_set_name": "updated_group"}
        response = self.client.put(path, data, content_type="application/json")

        self.assertEqual(response.status_code, SUCCESS_STATUS_CODE)

        # 验证数据库
        updated_group = LogIndexSet.objects.get(index_set_id=self.index_group.index_set_id)
        self.assertEqual(updated_group.index_set_name, "updated_group")

    @override_settings(MIDDLEWARE=(OVERRIDE_MIDDLEWARE,))
    def test_delete_index_group(self, *args, **kwargs):
        path = f"/api/v1/index_group/{self.index_group.index_set_id}/"
        response = self.client.delete(path)

        self.assertEqual(response.status_code, SUCCESS_STATUS_CODE)
        # 验证数据库
        self.assertFalse(LogIndexSet.objects.filter(index_set_id=self.index_group.index_set_id).exists())


class TestPlatformIndexSerializer(TestCase):
    """
    测试平台级索引集有关序列化器的校验行为
    """

    def test_is_platform_index_true_but_visibility_and_filter_empty(self):
        """
        is_platform_index=True 但 visibility/filter 为空 → 拒绝
        """
        from apps.log_databus.serializers import PlatformIndexFieldsSerializer

        ser = PlatformIndexFieldsSerializer(data={"is_platform_index": True})
        self.assertFalse(ser.is_valid())

        ser = PlatformIndexFieldsSerializer(
            data={
                "is_platform_index": True,
                "platform_index_visibility": {"type": "multi_biz", "bk_biz_ids": [1, 2]},
                # 缺 platform_index_filter
            }
        )
        self.assertFalse(ser.is_valid())

        ser = PlatformIndexFieldsSerializer(
            data={
                "is_platform_index": True,
                # 缺 platform_index_visibility
                "platform_index_filter": {"field": "bk_biz_id", "value_ref": "bk_biz_id"},
            }
        )
        self.assertFalse(ser.is_valid())

    def test_is_platform_index_true_with_full_fields(self):
        """
        is_platform_index=True 且 visibility/filter 完整 → 通过
        """
        from apps.log_databus.serializers import PlatformIndexFieldsSerializer

        ser = PlatformIndexFieldsSerializer(
            data={
                "is_platform_index": True,
                "platform_index_visibility": {"type": "multi_biz", "bk_biz_ids": [1, 2]},
                "platform_index_filter": {"field": "bk_biz_id", "value_ref": "bk_biz_id"},
            }
        )
        self.assertTrue(ser.is_valid(), msg=ser.errors)

    def test_is_platform_index_false_or_missing_does_not_require_others(self):
        """
        is_platform_index=False/未传 → 即使 visibility/filter 缺失也通过
        """
        from apps.log_databus.serializers import PlatformIndexFieldsSerializer

        ser = PlatformIndexFieldsSerializer(data={"is_platform_index": False})
        self.assertTrue(ser.is_valid(), msg=ser.errors)

        ser = PlatformIndexFieldsSerializer(data={})
        self.assertTrue(ser.is_valid(), msg=ser.errors)

    def test_visibility_multi_biz_without_bk_biz_ids(self):
        """
        multi_biz 模式下 bk_biz_ids 为空 → 拒绝
        """
        from apps.log_databus.serializers import PlatformIndexVisibilitySerializer

        ser = PlatformIndexVisibilitySerializer(data={"type": "multi_biz"})
        self.assertFalse(ser.is_valid())

        ser = PlatformIndexVisibilitySerializer(data={"type": "multi_biz", "bk_biz_ids": []})
        self.assertFalse(ser.is_valid())

    def test_visibility_biz_attr_without_bk_biz_labels(self):
        """
        biz_attr 模式下 bk_biz_labels 为空 → 拒绝
        """
        from apps.log_databus.serializers import PlatformIndexVisibilitySerializer

        ser = PlatformIndexVisibilitySerializer(data={"type": "biz_attr"})
        self.assertFalse(ser.is_valid())

        ser = PlatformIndexVisibilitySerializer(data={"type": "biz_attr", "bk_biz_labels": {}})
        self.assertFalse(ser.is_valid())

    def test_visibility_valid_cases(self):
        """
        visibility 正确填充 → 通过
        """
        from apps.log_databus.serializers import PlatformIndexVisibilitySerializer

        ser = PlatformIndexVisibilitySerializer(data={"type": "multi_biz", "bk_biz_ids": [1, 2, 3]})
        self.assertTrue(ser.is_valid(), msg=ser.errors)

        ser = PlatformIndexVisibilitySerializer(data={"type": "biz_attr", "bk_biz_labels": {"env": ["prod"]}})
        self.assertTrue(ser.is_valid(), msg=ser.errors)

    def test_visibility_biz_attr_rejects_empty_label_values(self):
        from apps.log_databus.serializers import PlatformIndexVisibilitySerializer

        ser = PlatformIndexVisibilitySerializer(data={"type": "biz_attr", "bk_biz_labels": {"env": []}})
        self.assertFalse(ser.is_valid())


PLATFORM_VISIBILITY = {"type": "multi_biz", "bk_biz_ids": [1, 2]}
PLATFORM_FILTER = {"field": "bk_biz_id", "value_ref": "bk_biz_id"}


@patch("apps.iam.handlers.drf.BusinessActionPermission.has_permission", return_value=True)
@patch("apps.log_search.tasks.mapping.sync_single_index_set_mapping_snapshot.delay", return_value=None)
@patch("apps.log_databus.tasks.bkdata.async_create_bkdata_data_id", return_value=None)
@patch("apps.iam.handlers.drf.InstanceActionPermission.has_permission", return_value=True)
@patch("apps.iam.handlers.drf.ViewBusinessPermission.has_permission", return_value=True)
@patch("apps.iam.handlers.permission.Permission.batch_is_allowed", return_value=Dummy())
@patch("apps.decorators.user_operation_record.delay", return_value=None)
class TestPlatformIndexHandler(TestCase):
    """
    通过 HTTP 接口走 IndexSetHandler.create / update，
    端到端验证 is_platform_index / platform_index_visibility / platform_index_filter
    三个字段的落库行为
    """

    def setUp(self) -> None:
        if not User.objects.filter(username="admin").exists():
            User.objects.create_superuser(username="admin")

    @staticmethod
    def _build_create_payload(**overrides):
        data = {
            "index_set_name": "平台日志",
            "space_uid": SPACE_UID,
            "storage_cluster_id": STORAGE_CLUSTER_ID,
            "category_id": "other_rt",
            "scenario_id": SCENARIO_ID_ES,
            "view_roles": [],
            "indexes": [
                {
                    "bk_biz_id": BK_BIZ_ID,
                    "result_table_id": "591_xx",
                    "time_field": "timestamp",
                    "scenario_id": "log",
                    "storage_cluster_id": 6,
                },
                {
                    "bk_biz_id": None,
                    "result_table_id": "log_xxx",
                    "time_field": "timestamp",
                    "scenario_id": "es",
                    "storage_cluster_id": 3,
                },
            ],
            "is_trace_log": "0",
            "time_field": "abc",
            "time_field_type": "date",
            "time_field_unit": "millisecond",
        }
        data.update(overrides)
        return data

    @patch("apps.log_search.tasks.mapping.sync_index_set_mapping_snapshot.delay", return_value=None)
    @patch("apps.api.TransferApi.get_cluster_info", return_value=CLUSTER_INFO_WITH_AUTH)
    @patch("apps.log_search.models.LogIndexSetData.objects.filter", return_value=LogIndexSetData.objects.none())
    @patch("apps.api.BkLogApi.mapping", return_value=MAPPING_LIST)
    @patch("apps.api.TransferApi.get_result_table_storage", lambda _: CLUSTER_INFOS)
    @patch("apps.api.TransferApi.create_or_update_log_router", return_value=None)
    @override_settings(MIDDLEWARE=(OVERRIDE_MIDDLEWARE,))
    def test_create_with_platform_fields(self, *args, **kwargs):
        """
        IndexSetHandler.create + 平台字段 → LogIndexSet 正确写入 3 个字段
        """
        payload = self._build_create_payload(
            is_platform_index=True,
            platform_index_visibility=PLATFORM_VISIBILITY,
            platform_index_filter=PLATFORM_FILTER,
        )
        response = self.client.post(
            path="/api/v1/index_set/",
            data=json.dumps(payload),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, SUCCESS_STATUS_CODE)

        index_set = LogIndexSet.objects.all().order_by("-index_set_id").first()
        self.assertTrue(index_set.is_platform_index)
        self.assertEqual(index_set.platform_index_visibility, PLATFORM_VISIBILITY)
        self.assertEqual(index_set.platform_index_filter, PLATFORM_FILTER)

    @patch("apps.log_search.tasks.mapping.sync_index_set_mapping_snapshot.delay", return_value=None)
    @patch("apps.api.TransferApi.get_cluster_info", return_value=CLUSTER_INFO_WITH_AUTH)
    @patch("apps.log_search.models.LogIndexSetData.objects.filter", return_value=LogIndexSetData.objects.none())
    @patch("apps.api.BkLogApi.mapping", return_value=MAPPING_LIST)
    @patch("apps.api.TransferApi.get_result_table_storage", lambda _: CLUSTER_INFOS)
    @patch("apps.api.TransferApi.create_or_update_log_router", return_value=None)
    @patch("apps.log_search.handlers.index_set.sync_index_set_archive.delay", return_value=None)
    @override_settings(MIDDLEWARE=(OVERRIDE_MIDDLEWARE,))
    def test_update_switch_off_platform_index_clears_related_fields(self, *args, **kwargs):
        """
        IndexSetHandler.update 从 is_platform_index=True 切回 False → visibility/filter 被清空
        """
        # 先创建一个开启平台级的索引集
        create_payload = self._build_create_payload(
            is_platform_index=True,
            platform_index_visibility=PLATFORM_VISIBILITY,
            platform_index_filter=PLATFORM_FILTER,
        )
        response = self.client.post(
            path="/api/v1/index_set/",
            data=json.dumps(create_payload),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, SUCCESS_STATUS_CODE)

        index_set = LogIndexSet.objects.all().order_by("-index_set_id").first()
        index_set_id = index_set.index_set_id
        # 确认初始状态
        self.assertTrue(index_set.is_platform_index)
        self.assertEqual(index_set.platform_index_visibility, PLATFORM_VISIBILITY)
        self.assertEqual(index_set.platform_index_filter, PLATFORM_FILTER)

        # 切回 False
        update_payload = {
            "space_uid": index_set.space_uid,
            "scenario_id": index_set.scenario_id,
            "index_set_name": index_set.index_set_name,
            "view_roles": [],
            "storage_cluster_id": index_set.storage_cluster_id,
            "category_id": "host",
            "indexes": [
                {"bk_biz_id": BK_BIZ_ID, "result_table_id": "591_xx", "time_field": "timestamp"},
                {"bk_biz_id": None, "result_table_id": "log_xxx", "time_field": "timestamp"},
            ],
            "time_field": "abc",
            "time_field_type": "date",
            "time_field_unit": "millisecond",
            "is_platform_index": False,
            # visibility 与 filter 即使还传着，切回 False 后也应被清空
            "platform_index_visibility": PLATFORM_VISIBILITY,
            "platform_index_filter": PLATFORM_FILTER,
        }
        with (
            patch.object(LogIndexSet, "get_parent_index_set_ids", return_value=[1, 2]),
            patch("apps.log_search.handlers.index_set.schedule_group_clustering_route_sync") as sync,
        ):
            response = self.client.patch(
                path=f"/api/v1/index_set/{index_set_id}/",
                data=json.dumps(update_payload),
                content_type="application/json",
            )
        self.assertEqual(response.status_code, SUCCESS_STATUS_CODE)
        sync.assert_called_once_with([1, 2])

        index_set.refresh_from_db()
        self.assertFalse(index_set.is_platform_index)
        self.assertIsNone(index_set.platform_index_visibility)
        self.assertIsNone(index_set.platform_index_filter)

    @patch("apps.log_search.tasks.mapping.sync_index_set_mapping_snapshot.delay", return_value=None)
    @patch("apps.api.TransferApi.get_cluster_info", return_value=CLUSTER_INFO_WITH_AUTH)
    @patch("apps.log_search.models.LogIndexSetData.objects.filter", return_value=LogIndexSetData.objects.none())
    @patch("apps.api.BkLogApi.mapping", return_value=MAPPING_LIST)
    @patch("apps.api.TransferApi.get_result_table_storage", lambda _: CLUSTER_INFOS)
    @patch("apps.api.TransferApi.create_or_update_log_router", return_value=None)
    @patch("apps.log_search.handlers.index_set.sync_index_set_archive.delay", return_value=None)
    @override_settings(MIDDLEWARE=(OVERRIDE_MIDDLEWARE,))
    def test_update_rolls_back_platform_fields_when_router_sync_fails(self, *args, **kwargs):
        """
        普通索引集切换为平台级时，路由下发失败必须连同 is_platform_index 一起回滚，
        否则跨空间列表和 IAM 入口已开放、过滤却没生效，形成越权窗口。
        """
        from apps.log_search.exceptions import PlatformIndexRouterSyncException

        create_payload = self._build_create_payload()
        response = self.client.post(
            path="/api/v1/index_set/",
            data=json.dumps(create_payload),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, SUCCESS_STATUS_CODE)

        index_set = LogIndexSet.objects.all().order_by("-index_set_id").first()
        index_set_id = index_set.index_set_id
        self.assertFalse(index_set.is_platform_index)

        update_payload = {
            "space_uid": index_set.space_uid,
            "scenario_id": index_set.scenario_id,
            "index_set_name": index_set.index_set_name,
            "view_roles": [],
            "storage_cluster_id": index_set.storage_cluster_id,
            "category_id": "host",
            "indexes": [
                {"bk_biz_id": BK_BIZ_ID, "result_table_id": "591_xx", "time_field": "timestamp"},
                {"bk_biz_id": None, "result_table_id": "log_xxx", "time_field": "timestamp"},
            ],
            "time_field": "abc",
            "time_field_type": "date",
            "time_field_unit": "millisecond",
            "is_platform_index": True,
            "platform_index_visibility": PLATFORM_VISIBILITY,
            "platform_index_filter": PLATFORM_FILTER,
        }
        with patch.object(
            BaseIndexSetHandler,
            "sync_router",
            side_effect=PlatformIndexRouterSyncException("router sync failed"),
        ):
            self.client.patch(
                path=f"/api/v1/index_set/{index_set_id}/",
                data=json.dumps(update_payload),
                content_type="application/json",
            )

        index_set.refresh_from_db()
        self.assertFalse(index_set.is_platform_index)
        self.assertIsNone(index_set.platform_index_visibility)
        self.assertIsNone(index_set.platform_index_filter)

    @patch("apps.log_search.tasks.mapping.sync_index_set_mapping_snapshot.delay", return_value=None)
    @patch("apps.api.TransferApi.get_cluster_info", return_value=CLUSTER_INFO_WITH_AUTH)
    @patch("apps.log_search.models.LogIndexSetData.objects.filter", return_value=LogIndexSetData.objects.none())
    @patch("apps.api.BkLogApi.mapping", return_value=MAPPING_LIST)
    @patch("apps.api.TransferApi.get_result_table_storage", lambda _: CLUSTER_INFOS)
    @patch("apps.api.TransferApi.create_or_update_log_router", return_value=None)
    @patch("apps.log_search.handlers.index_set.sync_index_set_archive.delay", return_value=None)
    @override_settings(MIDDLEWARE=(OVERRIDE_MIDDLEWARE,))
    def test_update_without_is_platform_index_keeps_existing_fields(self, *args, **kwargs):
        """
        IndexSetHandler.update 不传 is_platform_index (None) → 保留现有 visibility/filter 不被清空
        """
        # 先创建一个开启平台级的索引集
        create_payload = self._build_create_payload(
            is_platform_index=True,
            platform_index_visibility=PLATFORM_VISIBILITY,
            platform_index_filter=PLATFORM_FILTER,
        )
        response = self.client.post(
            path="/api/v1/index_set/",
            data=json.dumps(create_payload),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, SUCCESS_STATUS_CODE)

        index_set = LogIndexSet.objects.all().order_by("-index_set_id").first()
        index_set_id = index_set.index_set_id

        # 更新时不传 is_platform_index（走 None 分支），仅改其他字段
        update_payload = {
            "space_uid": index_set.space_uid,
            "scenario_id": index_set.scenario_id,
            "index_set_name": "平台日志-改名",
            "view_roles": [],
            "storage_cluster_id": index_set.storage_cluster_id,
            "category_id": "host",
            "indexes": [
                {"bk_biz_id": BK_BIZ_ID, "result_table_id": "591_xx", "time_field": "timestamp"},
                {"bk_biz_id": None, "result_table_id": "log_xxx", "time_field": "timestamp"},
            ],
            "time_field": "abc",
            "time_field_type": "date",
            "time_field_unit": "millisecond",
        }
        response = self.client.patch(
            path=f"/api/v1/index_set/{index_set_id}/",
            data=json.dumps(update_payload),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, SUCCESS_STATUS_CODE)

        index_set.refresh_from_db()
        # 未传 is_platform_index 时，三个字段应保持原有值
        self.assertEqual(index_set.index_set_name, "平台日志-改名")
        self.assertTrue(index_set.is_platform_index)
        self.assertEqual(index_set.platform_index_visibility, PLATFORM_VISIBILITY)
        self.assertEqual(index_set.platform_index_filter, PLATFORM_FILTER)

    @patch("apps.log_search.tasks.mapping.sync_index_set_mapping_snapshot.delay", return_value=None)
    @patch("apps.api.TransferApi.get_cluster_info", return_value=CLUSTER_INFO_WITH_AUTH)
    @patch("apps.log_search.models.LogIndexSetData.objects.filter", return_value=LogIndexSetData.objects.none())
    @patch("apps.api.BkLogApi.mapping", return_value=MAPPING_LIST)
    @patch("apps.api.TransferApi.get_result_table_storage", lambda _: CLUSTER_INFOS)
    @patch("apps.api.TransferApi.create_or_update_log_router", return_value=None)
    @patch("apps.log_search.handlers.index_set.sync_index_set_archive.delay", return_value=None)
    @override_settings(MIDDLEWARE=(OVERRIDE_MIDDLEWARE,))
    def test_update_only_visibility_without_touching_is_platform_index(self, *args, **kwargs):
        """
        IndexSetHandler.update 仅改 visibility（is_platform_index 保持原值）
        → visibility 更新成功
        """
        # 先创建一个开启平台级的索引集（初始 visibility = multi_biz）
        create_payload = self._build_create_payload(
            is_platform_index=True,
            platform_index_visibility=PLATFORM_VISIBILITY,
            platform_index_filter=PLATFORM_FILTER,
        )
        response = self.client.post(
            path="/api/v1/index_set/",
            data=json.dumps(create_payload),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, SUCCESS_STATUS_CODE)

        index_set = LogIndexSet.objects.all().order_by("-index_set_id").first()
        index_set_id = index_set.index_set_id
        original_storage_cluster_id = index_set.storage_cluster_id

        new_visibility = {"type": "biz_attr", "bk_biz_labels": {"env": ["prod"]}}
        update_payload = {
            "space_uid": index_set.space_uid,
            "scenario_id": index_set.scenario_id,
            "index_set_name": index_set.index_set_name,
            "view_roles": [],
            "storage_cluster_id": original_storage_cluster_id,
            "category_id": "host",
            "indexes": [
                {"bk_biz_id": BK_BIZ_ID, "result_table_id": "591_xx", "time_field": "timestamp"},
                {"bk_biz_id": None, "result_table_id": "log_xxx", "time_field": "timestamp"},
            ],
            "time_field": "abc",
            "time_field_type": "date",
            "time_field_unit": "millisecond",
            "is_platform_index": True,
            # 仅仅改动 visibility
            "platform_index_visibility": new_visibility,
            "platform_index_filter": PLATFORM_FILTER,
        }
        response = self.client.patch(
            path=f"/api/v1/index_set/{index_set_id}/",
            data=json.dumps(update_payload),
            content_type="application/json",
        )
        # 不报错
        self.assertEqual(response.status_code, SUCCESS_STATUS_CODE)

        index_set.refresh_from_db()
        # storage 保持不变
        self.assertEqual(index_set.storage_cluster_id, original_storage_cluster_id)
        self.assertTrue(index_set.is_platform_index)
        # 验证更新
        self.assertEqual(index_set.platform_index_visibility, new_visibility)
        self.assertEqual(index_set.platform_index_filter, PLATFORM_FILTER)


class TestCustomCreateIdempotent(TestCase):
    """
    验证 CollectorHandler.custom_create 在命中已存在 EN 名时的两条分支：
    - ignore_exists=True  → 返回已有记录信息且 created=False
    - ignore_exists=False → 抛 CollectorConfigNameENDuplicateException
    """

    def _build_params(self, **overrides):
        params = {
            "bk_biz_id": 2,
            "collector_config_name": "自定义采集",
            "collector_config_name_en": "custom_collector_en",
            "custom_type": "log",
            "category_id": "other_rt",
            "description": "desc",
            "etl_config": "",
            "etl_params": {},
            "fields": [],
        }
        params.update(overrides)
        return params

    @patch(
        "apps.log_databus.handlers.collector.base.CollectorHandler.get_random_public_cluster_id",
        return_value=0,
    )
    @patch("apps.log_databus.handlers.collector.base.CollectorConfig.objects.create")
    def test_custom_create_auto_storage_requires_available_public_cluster(self, mock_create, mock_get_cluster):
        from apps.log_databus.exceptions import PublicESClusterNotExistException
        from apps.log_databus.handlers.collector.base import CollectorHandler

        with self.assertRaises(PublicESClusterNotExistException):
            CollectorHandler().custom_create(auto_select_storage_cluster=True, **self._build_params())

        mock_get_cluster.assert_called_once_with(bk_biz_id=2)
        mock_create.assert_not_called()

    @patch("apps.log_databus.handlers.collector.base.CollectorHandler.get_random_public_cluster_id")
    @patch(
        "apps.log_databus.handlers.collector.base.CollectorHandler._pre_check_collector_config_en",
        return_value=True,
    )
    @patch("apps.log_databus.handlers.collector.base.CollectorConfig.objects.get")
    def test_custom_create_ignore_exists_true_returns_existing(self, mock_get, mock_pre_check, mock_get_cluster):
        """
        ignore_exists=True 命中已存在 → 返回 created=False 且 ids 正确
        """
        from apps.log_databus.handlers.collector.base import CollectorHandler

        existing = MagicMock()
        existing.collector_config_id = 100
        existing.index_set_id = 200
        existing.bk_data_id = 300
        mock_get.return_value = existing

        result = CollectorHandler().custom_create(ignore_exists=True, **self._build_params())

        self.assertEqual(
            result,
            {
                "collector_config_id": 100,
                "index_set_id": 200,
                "bk_data_id": 300,
                "created": False,
            },
        )
        # 确认短路：没有进入实际创建流程
        mock_pre_check.assert_called_once()
        mock_get.assert_called_once()
        mock_get_cluster.assert_not_called()

    @patch(
        "apps.log_databus.handlers.collector.base.CollectorHandler.get_random_public_cluster_id",
        return_value=0,
    )
    @patch(
        "apps.log_databus.handlers.collector.base.CollectorHandler._pre_check_collector_config_en",
        return_value=True,
    )
    @patch("apps.log_databus.handlers.collector.base.CollectorConfig.objects.get")
    def test_custom_create_idempotent_retry_skips_auto_storage_selection(
        self, mock_get, mock_pre_check, mock_get_cluster
    ):
        from apps.log_databus.handlers.collector.base import CollectorHandler

        existing = MagicMock()
        existing.collector_config_id = 100
        existing.index_set_id = 200
        existing.bk_data_id = 300
        mock_get.return_value = existing

        result = CollectorHandler().custom_create(
            auto_select_storage_cluster=True,
            ignore_exists=True,
            **self._build_params(),
        )

        self.assertFalse(result["created"])
        mock_pre_check.assert_called_once()
        mock_get.assert_called_once()
        mock_get_cluster.assert_not_called()

    @patch(
        "apps.log_databus.handlers.collector.base.CollectorHandler._pre_check_collector_config_en",
        return_value=True,
    )
    def test_custom_create_ignore_exists_false_raises(self, mock_pre_check):
        """
        ignore_exists=False 命中已存在 → 抛 CollectorConfigNameENDuplicateException
        """
        from apps.log_databus.exceptions import CollectorConfigNameENDuplicateException
        from apps.log_databus.handlers.collector.base import CollectorHandler

        with self.assertRaises(CollectorConfigNameENDuplicateException):
            CollectorHandler().custom_create(ignore_exists=False, **self._build_params())

        mock_pre_check.assert_called_once()

    @patch("apps.log_databus.tasks.bkdata.async_create_bkdata_data_id.delay", return_value=None)
    @patch("apps.api.TransferApi.get_result_table", return_value={})
    @patch("apps.api.TransferApi.get_data_id", return_value={})
    @patch("apps.api.TransferApi.create_result_table", return_value={"table_id": "test_table_id"})
    @patch("apps.api.TransferApi.get_cluster_info", return_value=CLUSTER_INFO_WITH_AUTH)
    @patch("apps.utils.thread.MultiExecuteFunc.append", return_value="")
    @patch("apps.utils.thread.MultiExecuteFunc.run", return_value={})
    @patch("apps.log_databus.handlers.collector.base.CollectorHandler._send_create_notify", return_value=None)
    @patch("apps.log_databus.handlers.collector.base.CollectorHandler._authorization_collector", return_value=None)
    @patch(
        "apps.log_databus.handlers.collector_scenario.base.CollectorScenario.update_or_create_data_id",
        return_value=300,
    )
    @patch("apps.log_search.handlers.index_set.sync_index_set_archive.delay", return_value=None)
    @patch("apps.log_search.tasks.mapping.sync_single_index_set_mapping_snapshot.delay", return_value=None)
    @patch("apps.decorators.user_operation_record.delay", return_value=None)
    def test_custom_create_resolves_default_data_link(self, *args):
        from apps.log_databus.handlers.collector.base import CollectorHandler

        data_link = DataLinkConfig.objects.create(
            link_group_name="public link",
            bk_biz_id=0,
            bk_tenant_id=settings.BK_APP_TENANT_ID,
            kafka_cluster_id=162858,
            transfer_cluster_id="bkte-bklog-gz-1",
            es_cluster_ids=[3],
            is_active=True,
        )

        result = CollectorHandler().custom_create(data_link_id=0, **self._build_params())

        collector = CollectorConfig.objects.get(collector_config_id=result["collector_config_id"])
        self.assertEqual(collector.data_link_id, data_link.data_link_id)


class TestSyncRouter(TestCase):
    """
    回归测试：sync_router / get_index_set_table_info_list 的路由创建逻辑。

    三种采集项类型：
      1. 原生 Doris 采集项
         —— ES 一样的接入流程，storage_cluster_type="doris"，没有 Doris 标签
         —— doris_table_id 为空（在采集项创建阶段不设置）
         —— 默认路由走 ES（__default__），analysis 路由不创建（__default__ 已支持 sql/grep）
      2. 存量 ES + Doris 采集项（更新后启用 Doris）
         —— 无 Doris 标签，但 doris_table_id 有值
         —— 默认路由走 ES（__default__），analysis 路由走 Doris（__analysis__）
      3. 手动接入 Doris 集群的采集项
         —— 有 Doris 标签，doris_table_id 有值
         —— 默认路由走 Doris（__doris__），analysis 路由走 Doris（__analysis__）
    """

    DORIS_CLUSTER_ID = 77
    # 聚类结果表在 ES 上的真实字段，注意不含 missingField
    CLUSTERED_ES_FIELD_NAMES = {"log", "level", "__dist_05"}

    def setUp(self):
        super().setUp()
        # Doris 路由要带上结果表实际所在的存储集群，单测里固定返回，不依赖 BkBase 与 metadata 接口
        patcher = patch(
            "apps.log_search.handlers.index_set.DorisClusterHandler.get_cluster_id",
            return_value=self.DORIS_CLUSTER_ID,
        )
        self.mock_get_doris_cluster_id = patcher.start()
        self.addCleanup(patcher.stop)

    def _ensure_doris_tag(self) -> str:
        """确保 Doris 标签存在，返回其 tag_id 字符串。
        Doris 标签的 tag_type 默认为 TAG_TYPE_USER。
        """
        return str(IndexSetTag.get_tag_id("Doris", tag_type=TAG_TYPE_INNER))

    def _build_native_doris_index_set(self, **extra) -> LogIndexSet:
        """创建一个原生 Doris 采集项：
        - 无 Doris 标签
        - doris_table_id 为空，support_doris=False（原生 Doris 自带 sql/grep，不需要额外标识）
        - storage_cluster_type="doris"（原生 Doris 采集项标识）
        - 有 LogIndexSetData（走 ES 接入流程）
        """
        params = dict(
            index_set_name="native_doris",
            space_uid="bkcc__2",
            scenario_id=Scenario.LOG,
            doris_table_id=None,
            support_doris=False,
        )
        params.update(extra)

        # 先创建 CollectorConfig 记录，再创建 LogIndexSet 并双向关联
        collector_config = CollectorConfig.objects.create(
            table_id="591_native",
            bk_biz_id=2,
            collector_config_name="native_doris_cc",
            collector_scenario_id="log",
            category_id="other_rt",
            storage_cluster_type=DORIS_CLUSTER_TYPE,
        )
        params["collector_config_id"] = collector_config.collector_config_id
        index_set = LogIndexSet.objects.create(**params)

        collector_config.index_set_id = index_set.index_set_id
        collector_config.save(update_fields=["index_set_id"])

        # 原生 Doris 同样有 ES 层面的 LogIndexSetData
        LogIndexSetData.objects.create(
            index_set_id=index_set.index_set_id,
            result_table_id="591_native",
            scenario_id=Scenario.LOG,
            bk_biz_id=2,
        )
        return index_set

    def _build_es_doris_index_set(self, collector_is_nanos=False, **extra) -> LogIndexSet:
        """创建一个存量 ES + Doris 采集项（开启了 sql/grep）：
        - 无 Doris 标签
        - doris_table_id 有值，support_doris=True（开启了 sql/grep 能力）
        - storage_cluster_type="elasticsearch"（普通采集项标识）
        - 有 LogIndexSetData（ES 历史数据）
        """
        params = dict(
            index_set_name="es_doris",
            space_uid="bkcc__2",
            scenario_id=Scenario.LOG,
            doris_table_id="db.doris_table_1",
            support_doris=True,
        )
        params.update(extra)

        collector_config = CollectorConfig.objects.create(
            table_id="591_xx",
            bk_biz_id=2,
            collector_config_name="es_doris_cc",
            collector_scenario_id="log",
            category_id="other_rt",
            storage_cluster_type=STORAGE_CLUSTER_TYPE,
            is_nanos=collector_is_nanos,
        )
        params["collector_config_id"] = collector_config.collector_config_id
        index_set = LogIndexSet.objects.create(**params)

        collector_config.index_set_id = index_set.index_set_id
        collector_config.save(update_fields=["index_set_id"])

        LogIndexSetData.objects.create(
            index_set_id=index_set.index_set_id,
            result_table_id="591_xx",
            scenario_id=Scenario.LOG,
            bk_biz_id=2,
            apply_status=LogIndexSetData.Status.NORMAL,
        )
        return index_set

    def _build_manual_doris_index_set(self, **extra) -> LogIndexSet:
        """创建一个手动接入 Doris 集群的采集项（开启了 sql/grep）：
        - 有 Doris 标签
        - doris_table_id 有值，support_doris=True（开启了 sql/grep 能力）
        - storage_cluster_type="elasticsearch"（跟 ES 采集项一样，手动接入 Doris 集群）
        - 有 CollectorConfig 记录（采集项）

        注意：tag_ids 必须传列表而非字符串，防止 tag_id 值拼接导致的匹配失败。
        """
        doris_tag_id = self._ensure_doris_tag()
        # 手动接入 Doris 也有采集项，storage_cluster_type 为 elasticsearch
        collector_config_obj = CollectorConfig.objects.create(
            table_id="591_manual",
            bk_biz_id=2,
            collector_config_name="manual_doris_cc",
            collector_scenario_id="log",
            category_id="other_rt",
            storage_cluster_type=STORAGE_CLUSTER_TYPE,
        )
        params = dict(
            index_set_name="manual_doris",
            space_uid="bkcc__2",
            scenario_id=Scenario.BKDATA,
            tag_ids=[doris_tag_id],
            doris_table_id="db.doris_table_1,db.doris_table_2",
            support_doris=True,
            collector_config_id=collector_config_obj.collector_config_id,
        )
        params.update(extra)
        index_set_obj = LogIndexSet.objects.create(**params)
        # refresh_from_db 确保 tag_ids 经过 from_db_value 转换（避免 list("14") 拆字问题）
        index_set_obj.refresh_from_db()

        collector_config_obj.index_set_id = index_set_obj.index_set_id
        collector_config_obj.save()

        return index_set_obj

    # ==================================================================
    # 场景 1：原生 Doris 采集项
    # ==================================================================

    def _assert_native_doris_identity(self, index_set: LogIndexSet):
        """断言索引集被正确识别为原生 Doris 采集项"""
        self.assertTrue(index_set.is_native_doris())
        # 原生 Doris 不依赖 Doris 标签，而是通过 storage_cluster_type 识别
        doris_tag_id = self._ensure_doris_tag()
        self.assertNotIn(doris_tag_id, [str(t) for t in (index_set.tag_ids or [])])

    def test_native_doris_default(self):
        """
        原生 Doris —— get_index_set_table_info_list(is_analysis=False)
        期望：走 ES 路由分支，返回 __default__ 后缀条目
        """
        index_set = self._build_native_doris_index_set()
        self._assert_native_doris_identity(index_set)
        result = BaseIndexSetHandler.get_index_set_table_info_list(index_set, is_analysis=False)
        self.assertEqual(len(result), 1)
        info = result[0]
        self.assertEqual(
            info["table_id"],
            f"bklog_index_set_{index_set.index_set_id}_591_native.__default__",
        )
        self.assertEqual(info["source_type"], Scenario.LOG)

    def test_native_doris_analysis_empty(self):
        """
        原生 Doris —— get_index_set_table_info_list(is_analysis=True)
        期望：doris_table_id 为空 → 返回空列表（不创建 analysis 路由）
        """
        index_set = self._build_native_doris_index_set()
        self._assert_native_doris_identity(index_set)
        result = BaseIndexSetHandler.get_index_set_table_info_list(index_set, is_analysis=True)
        self.assertEqual(result, [])

    def test_native_doris_sync_router_only_default(self):
        """
        原生 Doris —— sync_router 只注册一次（默认路由），不注册 analysis 路由
        """
        index_set = self._build_native_doris_index_set()
        self._assert_native_doris_identity(index_set)
        append_calls = []

        def _capture_append(result_key, func, params=None, use_request=True, multi_func_params=False):
            append_calls.append((result_key, func, params))

        with patch("apps.utils.thread.MultiExecuteFunc.append", side_effect=_capture_append):
            with patch("apps.utils.thread.MultiExecuteFunc.run", return_value={}):
                BaseIndexSetHandler.sync_router(index_set)

        self.assertEqual(len(append_calls), 1)
        key, func, params = append_calls[0]
        self.assertEqual(key, f"bklog_index_set_{index_set.index_set_id}")
        self.assertTrue(callable(func))
        self.assertEqual(params["data_label"], f"bklog_index_set_{index_set.index_set_id}")
        for info in params["table_info"]:
            self.assertTrue(info["table_id"].endswith(".__default__"))
            self.assertTrue(info["is_enable"])

    # ==================================================================
    # 场景 2：存量 ES + Doris 采集项
    # ==================================================================

    def _assert_legacy_es_doris_identity(self, index_set: LogIndexSet):
        """断言索引集被正确识别为存量 ES（非原生 Doris）采集项"""
        self.assertFalse(index_set.is_native_doris())
        # 存量 ES 采集项有 doris_table_id 但 storage_cluster_type 不是 doris
        self.assertIsNotNone(index_set.doris_table_id)

    def test_es_doris_default(self):
        """
        存量 ES + Doris —— get_index_set_table_info_list(is_analysis=False)
        期望：走 ES 路由分支，返回 __default__ 后缀条目
        """
        index_set = self._build_es_doris_index_set()
        self._assert_legacy_es_doris_identity(index_set)
        result = BaseIndexSetHandler.get_index_set_table_info_list(index_set, is_analysis=False)
        self.assertEqual(len(result), 1)
        info = result[0]
        self.assertEqual(
            info["table_id"],
            f"bklog_index_set_{index_set.index_set_id}_591_xx.__default__",
        )
        self.assertEqual(info["source_type"], Scenario.LOG)

    def test_route_sync_sends_empty_alias_settings_to_clear_stale_aliases(self):
        """路由同步必须用空数组通知 metadata 清理已删除的别名。"""
        index_set = self._build_es_doris_index_set(query_alias_settings=[])

        result = BaseIndexSetHandler.get_index_set_table_info_list(index_set, is_analysis=False)

        self.assertEqual(result[0]["query_alias_settings"], [])

    def test_route_sync_clears_auto_nanos_alias_after_switching_to_non_nanos(self):
        """纳秒时间切换为普通时间后，最终路由 payload 不应保留自动纳秒别名。"""
        index_set = self._build_es_doris_index_set(collector_is_nanos=True)

        nanos_result = BaseIndexSetHandler.get_index_set_table_info_list(index_set, is_analysis=False)
        self.assertEqual(
            nanos_result[0]["query_alias_settings"],
            [{"field_name": "dtEventTimeStampNanos", "query_alias": "dtEventTimeStamp"}],
        )

        collector_config = CollectorConfig.objects.get(table_id="591_xx")
        collector_config.is_nanos = False
        collector_config.save(update_fields=["is_nanos"])

        non_nanos_result = BaseIndexSetHandler.get_index_set_table_info_list(index_set, is_analysis=False)
        self.assertEqual(non_nanos_result[0]["query_alias_settings"], [])

    def test_route_sync_adds_signature_alias_only_when_clustering_writes_source(self):
        """轻量化聚类默认回写原表时，普通检索通过 signature 查询回写字段；独立表模式不变。"""
        from apps.log_clustering.models import LogClusteringRuntime

        index_set = self._build_es_doris_index_set(query_alias_settings=[])
        self.assertEqual(BaseIndexSetHandler.get_index_set_table_info_list(index_set)[0]["query_alias_settings"], [])
        runtime = LogClusteringRuntime.objects.create(
            index_set_id=index_set.index_set_id,
            bk_biz_id=2,
            collector_config_id=index_set.collector_config_id,
            table_id="591_xx",
            bk_data_id=1,
            phase="enabling",
            pending_config={"result_mode": "update_original"},
        )
        signature_alias = {"field_name": "__log_signature", "query_alias": "signature"}
        self.assertEqual(
            BaseIndexSetHandler.get_index_set_table_info_list(index_set)[0]["query_alias_settings"],
            [signature_alias],
        )
        runtime.pending_config = {"result_mode": "append"}
        runtime.save(update_fields=["pending_config"])
        self.assertEqual(BaseIndexSetHandler.get_index_set_table_info_list(index_set)[0]["query_alias_settings"], [])

    def test_route_sync_keeps_user_alias_with_auto_nanos_alias(self):
        """纳秒时间字段应同时保留用户别名和自动纳秒别名。"""
        user_alias = {"field_name": "log", "query_alias": "message"}
        index_set = self._build_es_doris_index_set(
            query_alias_settings=[user_alias],
            collector_is_nanos=True,
        )

        result = BaseIndexSetHandler.get_index_set_table_info_list(
            index_set,
            is_analysis=False,
            rt_alias_mappings={"591_xx": [user_alias]},
        )

        self.assertEqual(
            result[0]["query_alias_settings"],
            [user_alias, {"field_name": "dtEventTimeStampNanos", "query_alias": "dtEventTimeStamp"}],
        )

    def test_doris_route_sync_clears_unconfigured_alias_settings(self):
        """Doris 路由未配置查询别名时下发空数组，清理 metadata 中的历史别名。"""
        index_set = self._build_manual_doris_index_set()

        result = BaseIndexSetHandler.get_index_set_table_info_list(index_set, is_analysis=False)

        self.assertEqual(result[0]["query_alias_settings"], [])

    def test_route_sync_sends_empty_rt_alias_settings(self):
        """RT 粒度别名配置为空时也必须传空数组，而不是省略参数。"""
        index_set = self._build_es_doris_index_set(
            query_alias_settings=[{"field_name": "missing_field", "query_alias": "stale_alias"}]
        )

        result = BaseIndexSetHandler.get_index_set_table_info_list(
            index_set,
            is_analysis=False,
            rt_alias_mappings={"591_xx": []},
        )

        self.assertEqual(result[0]["query_alias_settings"], [])

    @patch(
        "apps.log_search.handlers.index_set.UnifyQueryMappingHandler.get_fields_by_result_tables",
        return_value={
            "591_xx": ([{"field_name": "log"}], []),
            "empty_fields": ([], []),
        },
    )
    def test_sync_router_skips_aliases_for_rt_with_failed_field_query(self, mock_get_all_fields):
        """部分 RT 字段查询失败时，不应给失败 RT 下发空数组覆盖已有别名。"""
        user_alias = {"field_name": "log", "query_alias": "message"}
        index_set = self._build_es_doris_index_set(query_alias_settings=[user_alias])
        self.assertEqual(index_set.query_alias_settings, [user_alias])
        LogIndexSetData.objects.create(
            index_set_id=index_set.index_set_id,
            result_table_id="log_failed",
            scenario_id=Scenario.LOG,
            apply_status=LogIndexSetData.Status.NORMAL,
        )
        LogIndexSetData.objects.create(
            index_set_id=index_set.index_set_id,
            result_table_id="empty_fields",
            scenario_id=Scenario.LOG,
            apply_status=LogIndexSetData.Status.NORMAL,
        )
        append_calls = []

        def _capture_append(result_key, func, params=None, use_request=True, multi_func_params=False):
            append_calls.append((result_key, func, params))

        with patch("apps.utils.thread.MultiExecuteFunc.append", side_effect=_capture_append):
            with patch("apps.utils.thread.MultiExecuteFunc.run", return_value={}):
                BaseIndexSetHandler.sync_router(index_set)

        mock_get_all_fields.assert_called_once()
        default_router = next(
            params for key, _, params in append_calls if key == f"bklog_index_set_{index_set.index_set_id}"
        )
        success_info = next(info for info in default_router["table_info"] if info["index_set"].startswith("591_xx"))
        failed_info = next(info for info in default_router["table_info"] if info["index_set"].startswith("log_failed"))
        empty_info = next(info for info in default_router["table_info"] if info["index_set"].startswith("empty_fields"))
        self.assertEqual(success_info["query_alias_settings"], [user_alias])
        self.assertNotIn("query_alias_settings", failed_info)
        self.assertNotIn("query_alias_settings", empty_info)

    @patch(
        "apps.log_search.handlers.index_set.UnifyQueryMappingHandler.get_fields_by_result_tables",
        side_effect=RuntimeError("mapping unavailable"),
    )
    def test_sync_router_skips_aliases_when_all_rt_field_queries_fail(self, mock_get_all_fields):
        """所有 RT 字段查询失败时，不应把完整别名配置下发到任一 RT。"""
        user_alias = {"field_name": "log", "query_alias": "message"}
        index_set = self._build_es_doris_index_set(query_alias_settings=[user_alias])
        append_calls = []

        def _capture_append(result_key, func, params=None, use_request=True, multi_func_params=False):
            append_calls.append((result_key, func, params))

        with patch("apps.utils.thread.MultiExecuteFunc.append", side_effect=_capture_append):
            with patch("apps.utils.thread.MultiExecuteFunc.run", return_value={}):
                BaseIndexSetHandler.sync_router(index_set)

        mock_get_all_fields.assert_called_once()
        default_router = next(
            params for key, _, params in append_calls if key == f"bklog_index_set_{index_set.index_set_id}"
        )
        for info in default_router["table_info"]:
            self.assertNotIn("query_alias_settings", info)

    def test_es_doris_analysis(self):
        """
        存量 ES + Doris —— get_index_set_table_info_list(is_analysis=True)
        期望：is_analysis=True 且 doris_table_id 有值 → 返回 Doris 条目，后缀 __analysis__
        """
        index_set = self._build_es_doris_index_set()
        result = BaseIndexSetHandler.get_index_set_table_info_list(index_set, is_analysis=True)
        self.assertEqual(len(result), 1)
        info = result[0]
        self.assertEqual(info["storage_type"], "doris")
        self.assertEqual(info["source_type"], "bkdata")
        self.assertEqual(info["cluster_id"], self.DORIS_CLUSTER_ID)
        self.assertTrue(info["table_id"].endswith(".__analysis__"))

    def test_es_doris_sync_router_both(self):
        """
        存量 ES + Doris —— sync_router 注册两次路由：
          - data_label=bklog_index_set_{id}           → ES 条目（__default__）
          - data_label=bklog_index_set_{id}_analysis   → Doris 条目（__analysis__）
        """
        index_set = self._build_es_doris_index_set()
        append_calls = []

        def _capture_append(result_key, func, params=None, use_request=True, multi_func_params=False):
            append_calls.append((result_key, func, params))

        with patch("apps.utils.thread.MultiExecuteFunc.append", side_effect=_capture_append):
            with patch("apps.utils.thread.MultiExecuteFunc.run", return_value={}):
                BaseIndexSetHandler.sync_router(index_set)

        self.assertEqual(len(append_calls), 2)

        # 默认路由 → ES
        key0, _, params0 = append_calls[0]
        self.assertEqual(key0, f"bklog_index_set_{index_set.index_set_id}")
        for info in params0["table_info"]:
            self.assertTrue(info["table_id"].endswith(".__default__"))
            self.assertEqual(info["source_type"], Scenario.LOG)
            self.assertTrue(info["is_enable"])

        # Analysis 路由 → Doris
        key1, _, params1 = append_calls[1]
        self.assertEqual(key1, f"bklog_index_set_{index_set.index_set_id}_analysis")
        for info in params1["table_info"]:
            self.assertTrue(info["table_id"].endswith(".__analysis__"))
            self.assertEqual(info["storage_type"], "doris")
            self.assertEqual(info["source_type"], "bkdata")
            self.assertTrue(info["is_enable"])

    # ==================================================================
    # 场景 3：手动接入 Doris 集群的采集项
    # ==================================================================

    def _assert_manual_doris_identity(self, index_set: LogIndexSet):
        """断言索引集被正确识别为手动接入 Doris（非原生 Doris）采集项"""
        self.assertFalse(index_set.is_native_doris())
        # 手动接入 Doris 应有 Doris 标签和 doris_table_id
        doris_tag_id = self._ensure_doris_tag()
        self.assertIn(doris_tag_id, [str(t) for t in (index_set.tag_ids or [])])
        self.assertIsNotNone(index_set.doris_table_id)

    def test_manual_doris_default(self):
        """
        手动接入 Doris —— get_index_set_table_info_list(is_analysis=False)
        期望：返回 Doris 条目，后缀 __doris__
        """
        index_set = self._build_manual_doris_index_set()
        self._assert_manual_doris_identity(index_set)
        result = BaseIndexSetHandler.get_index_set_table_info_list(index_set, is_analysis=False)
        self.assertEqual(len(result), 2)
        for info in result:
            self.assertEqual(info["storage_type"], "doris")
            self.assertEqual(info["source_type"], "bkdata")
            self.assertEqual(info["cluster_id"], self.DORIS_CLUSTER_ID)
            self.assertTrue(info["table_id"].endswith(".__doris__"))
        # 每个 BkBase 结果表单独解析集群
        self.assertEqual(self.mock_get_doris_cluster_id.call_count, 2)

    def test_manual_doris_analysis(self):
        """
        手动接入 Doris —— get_index_set_table_info_list(is_analysis=True)
        期望：is_doris=True + doris_table_id 有值 → 返回 Doris 条目，后缀 __analysis__
        """
        index_set = self._build_manual_doris_index_set()
        result = BaseIndexSetHandler.get_index_set_table_info_list(index_set, is_analysis=True)
        self.assertEqual(len(result), 2)
        for info in result:
            self.assertEqual(info["storage_type"], "doris")
            self.assertEqual(info["source_type"], "bkdata")
            self.assertEqual(info["cluster_id"], self.DORIS_CLUSTER_ID)
            self.assertTrue(info["table_id"].endswith(".__analysis__"))

    def test_manual_doris_sync_router_both(self):
        """
        手动接入 Doris —— sync_router 注册两次路由：
          - data_label=bklog_index_set_{id}           → Doris 条目（__doris__）
          - data_label=bklog_index_set_{id}_analysis   → Doris 条目（__analysis__）
        """
        index_set = self._build_manual_doris_index_set()
        append_calls = []

        def _capture_append(result_key, func, params=None, use_request=True, multi_func_params=False):
            append_calls.append((result_key, func, params))

        with patch("apps.utils.thread.MultiExecuteFunc.append", side_effect=_capture_append):
            with patch("apps.utils.thread.MultiExecuteFunc.run", return_value={}):
                BaseIndexSetHandler.sync_router(index_set)

        self.assertEqual(len(append_calls), 2)

        # 默认路由 → Doris（__doris__）
        key0, _, params0 = append_calls[0]
        self.assertEqual(key0, f"bklog_index_set_{index_set.index_set_id}")
        for info in params0["table_info"]:
            self.assertTrue(info["table_id"].endswith(".__doris__"))
            self.assertEqual(info["storage_type"], "doris")
            self.assertEqual(info["cluster_id"], self.DORIS_CLUSTER_ID)
            self.assertTrue(info["is_enable"])

        # Analysis 路由 → Doris（__analysis__）
        key1, _, params1 = append_calls[1]
        self.assertEqual(key1, f"bklog_index_set_{index_set.index_set_id}_analysis")
        for info in params1["table_info"]:
            self.assertTrue(info["table_id"].endswith(".__analysis__"))
            self.assertEqual(info["storage_type"], "doris")
            self.assertEqual(info["source_type"], "bkdata")
            self.assertTrue(info["is_enable"])

    # ==================================================================
    # 更新别名配置时的 Doris 路由
    # ==================================================================

    def _capture_alias_settings_routers(self, index_set: LogIndexSet) -> list:
        append_calls = []

        def _capture_append(result_key, func, params=None, use_request=True, multi_func_params=False):
            append_calls.append(params)

        with patch("apps.utils.thread.MultiExecuteFunc.append", side_effect=_capture_append):
            with patch("apps.utils.thread.MultiExecuteFunc.run", return_value={}):
                IndexSetHandler(index_set.index_set_id).update_alias_settings([])

        return append_calls

    def test_update_alias_settings_doris_router_with_cluster_id(self):
        """更新别名配置时下发的 Doris 路由同样要带上真实集群"""
        index_set = self._build_manual_doris_index_set()

        routers = self._capture_alias_settings_routers(index_set)

        # 两个结果表分别下发图表分析路由和 Doris 存储路由
        self.assertEqual(len(routers), 4)
        for params in routers:
            self.assertEqual(params["cluster_id"], self.DORIS_CLUSTER_ID)

    def test_update_alias_settings_doris_router_without_cluster_id(self):
        """
        解析不出集群时仍要下发别名配置
        期望：不带 cluster_id，metadata 会沿用路由上已有的集群，别名更新不受影响
        """
        index_set = self._build_manual_doris_index_set()
        self.mock_get_doris_cluster_id.return_value = None

        routers = self._capture_alias_settings_routers(index_set)

        self.assertEqual(len(routers), 4)
        for params in routers:
            self.assertNotIn("cluster_id", params)

    @patch(
        "apps.log_search.handlers.index_set.UnifyQueryMappingHandler.get_fields_by_table_id",
        return_value=[{"field_name": "message", "field_type": "keyword"}],
    )
    def test_native_doris_alias_mapping_uses_unifyquery(self, mock_uq_fields):
        """原生 Doris 无 Doris 标签时也不能请求 ES mapping。"""
        index_set = self._build_native_doris_index_set(storage_cluster_id=162877)
        LogIndexSetData.objects.filter(index_set_id=index_set.index_set_id).update(
            apply_status=LogIndexSetData.Status.NORMAL,
            storage_cluster_id=162877,
        )
        aliases = [{"field_name": "message", "query_alias": "msg"}]

        rt_alias_mappings, alias_field_map = IndexSetHandler.get_rt_alias_settings(index_set.index_set_id, aliases)

        self.assertEqual(rt_alias_mappings["591_native"], aliases)
        self.assertEqual(alias_field_map["msg"][0]["rt_list"], ["591_native"])
        mock_uq_fields.assert_called_once_with(
            bk_biz_id=2,
            table_id=BaseIndexSetHandler.get_rt_id(index_set.index_set_id, "591_native"),
        )

    @patch(
        "apps.log_search.handlers.index_set.UnifyQueryMappingHandler.get_fields_by_table_id",
        return_value=[{"field_name": "message", "field_type": "keyword"}],
    )
    def test_es_alias_mapping_uses_unifyquery(self, mock_uq_fields):
        """普通索引集统一走 UQ。"""
        index_set = self._build_es_doris_index_set(storage_cluster_id=1, doris_table_id=None, support_doris=False)
        LogIndexSetData.objects.filter(index_set_id=index_set.index_set_id).update(
            apply_status=LogIndexSetData.Status.NORMAL,
            storage_cluster_id=1,
        )
        aliases = [{"field_name": "message", "query_alias": "msg"}]

        rt_alias_mappings, _ = IndexSetHandler.get_rt_alias_settings(index_set.index_set_id, aliases)

        self.assertEqual(rt_alias_mappings["591_xx"], aliases)
        mock_uq_fields.assert_called_once_with(
            bk_biz_id=2,
            table_id=BaseIndexSetHandler.get_rt_id(index_set.index_set_id, "591_xx"),
        )

    # ==================================================================
    # 更新别名配置时的聚类结果表路由
    # ==================================================================

    def _build_plain_es_index_set(self, **extra) -> LogIndexSet:
        """创建一个普通 ES 采集项：无 Doris 标签、无 doris_table_id，走非 Doris 的别名更新分支"""
        collector_config = CollectorConfig.objects.create(
            table_id="591_es",
            bk_biz_id=2,
            collector_config_name="plain_es_cc",
            collector_scenario_id="log",
            category_id="other_rt",
            storage_cluster_type=STORAGE_CLUSTER_TYPE,
        )
        params = dict(
            index_set_name="plain_es",
            space_uid="bkcc__2",
            scenario_id=Scenario.LOG,
            storage_cluster_id=STORAGE_CLUSTER_ID,
            collector_config_id=collector_config.collector_config_id,
            doris_table_id=None,
            support_doris=False,
        )
        params.update(extra)
        index_set = LogIndexSet.objects.create(**params)
        collector_config.index_set_id = index_set.index_set_id
        collector_config.save(update_fields=["index_set_id"])
        LogIndexSetData.objects.create(
            index_set_id=index_set.index_set_id,
            result_table_id="591_es",
            scenario_id=Scenario.LOG,
            bk_biz_id=2,
            apply_status=LogIndexSetData.Status.NORMAL,
        )
        return index_set

    def _create_clustering_config(self, index_set: LogIndexSet) -> ClusteringConfig:
        """给索引集挂一个 ES 存储的聚类配置"""
        return ClusteringConfig.objects.create(
            index_set_id=index_set.index_set_id,
            bk_biz_id=2,
            min_members=1,
            max_dist_list="0.5",
            predefined_varibles="",
            delimeter="",
            max_log_length=1000,
            clustering_fields="log",
            signature_enable=True,
            storage_type=StorageTypeEnum.ELASTICSEARCH.value,
            clustered_rt=f"2_bklog_{index_set.index_set_id}_clustered",
        )

    def _capture_clustered_route(self, index_set: LogIndexSet, alias_settings: list) -> dict:
        """跑一次别名更新，返回聚类路由实际下发的 table_info"""
        with (
            patch.object(IndexSetHandler, "get_rt_alias_settings", return_value=({}, {})),
            patch.object(MappingHandlers, "get_mapping_field_names", return_value=self.CLUSTERED_ES_FIELD_NAMES),
            patch("apps.utils.thread.MultiExecuteFunc.append"),
            patch("apps.utils.thread.MultiExecuteFunc.run", return_value={}),
            patch(
                "apps.log_clustering.handlers.dataflow.dataflow_handler.TransferApi.bulk_create_or_update_log_router"
            ) as mock_bulk_router,
        ):
            IndexSetHandler(index_set.index_set_id).update_alias_settings(alias_settings)

        mock_bulk_router.assert_called_once()
        return mock_bulk_router.call_args.args[0]["table_info"][0]

    def test_update_alias_settings_syncs_clustered_route_for_es_index_set(self):
        """
        聚类结果表是独立的一条路由，不会随源表路由一起刷新
        期望：别名变更时下发聚类路由，内容是本次生效的别名，并按聚类结果表真实字段裁剪
        """
        index_set = self._build_plain_es_index_set()
        self._create_clustering_config(index_set)

        table_info = self._capture_clustered_route(
            index_set,
            [
                {"field_name": "log", "query_alias": "message", "path_type": "text"},
                # 聚类结果表没有 missingField，这条继承下去改写后必然查不到数据
                {"field_name": "missingField", "query_alias": "ignored", "path_type": "string"},
            ],
        )

        self.assertEqual(
            table_info["query_alias_settings"],
            [
                {"field_name": "__dist_05", "query_alias": "signature"},
                {"field_name": "log", "query_alias": "message", "path_type": "text"},
            ],
        )
        self.assertEqual(
            table_info["table_id"],
            f"bklog_index_set_{index_set.index_set_id}_2_bklog_{index_set.index_set_id}_clustered.__default__",
        )

    def test_update_alias_settings_syncs_clustered_route_for_doris_tagged_index_set(self):
        """
        带 Doris 标签的索引集不会把别名落到 LogIndexSet.query_alias_settings
        期望：聚类路由用本次生效的别名，而不是回读数据库拿到的旧值
        """
        index_set = self._build_manual_doris_index_set(
            query_alias_settings=[{"field_name": "log", "query_alias": "stale_alias", "path_type": "text"}]
        )
        self._create_clustering_config(index_set)

        table_info = self._capture_clustered_route(
            index_set, [{"field_name": "log", "query_alias": "message", "path_type": "text"}]
        )

        # stale_alias 指向的 log 字段在聚类结果表里同样存在，出现在路由上只能说明读了数据库旧值
        self.assertEqual(
            table_info["query_alias_settings"],
            [
                {"field_name": "__dist_05", "query_alias": "signature"},
                {"field_name": "log", "query_alias": "message", "path_type": "text"},
            ],
        )
        self.assertEqual(
            LogIndexSet.objects.get(index_set_id=index_set.index_set_id).query_alias_settings,
            [{"field_name": "log", "query_alias": "stale_alias", "path_type": "text"}],
        )

    # ==================================================================
    # 边界情况
    # ==================================================================

    def test_doris_table_info_no_doris_table_id(self):
        """
        有 Doris 标签但 doris_table_id 为空 —— 无论是否 analysis
        期望：返回空列表（不创建路由）
        """
        doris_tag_id = self._ensure_doris_tag()
        index_set = LogIndexSet.objects.create(
            index_set_name="doris_no_table",
            space_uid="bkcc__2",
            scenario_id=Scenario.BKDATA,
            tag_ids=[doris_tag_id],
            doris_table_id=None,
        )

        self.assertEqual(BaseIndexSetHandler.get_index_set_table_info_list(index_set, is_analysis=False), [])
        self.assertEqual(BaseIndexSetHandler.get_index_set_table_info_list(index_set, is_analysis=True), [])

    def test_doris_table_info_without_cluster_id(self):
        """
        解析不出结果表所在的存储集群
        期望：仍然下发路由，只是不带 cluster_id，由 metadata 沿用路由上已有的集群
        """
        index_set = self._build_manual_doris_index_set()
        self.mock_get_doris_cluster_id.return_value = None

        for is_analysis in (False, True):
            result = BaseIndexSetHandler.get_index_set_table_info_list(index_set, is_analysis=is_analysis)
            self.assertEqual(len(result), 2)
            for info in result:
                self.assertNotIn("cluster_id", info)

    def test_doris_table_info_partially_without_cluster_id(self):
        """
        多个结果表中只有一部分能解析出存储集群
        期望：两条都要下发，否则 metadata 会清掉被摘掉那张表的 data_label，已建好的路由反而失效
        """
        index_set = self._build_manual_doris_index_set()
        self.mock_get_doris_cluster_id.side_effect = [self.DORIS_CLUSTER_ID, None]

        result = BaseIndexSetHandler.get_index_set_table_info_list(index_set, is_analysis=False)

        self.assertEqual(len(result), 2)
        self.assertEqual(result[0]["cluster_id"], self.DORIS_CLUSTER_ID)
        self.assertNotIn("cluster_id", result[1])


class TestRouterStorageClusterFallback(TestCase):
    """索引集路由同步在存储集群失效时的回退、跳过与保留路由，以及索引集删除的级联软删行为。"""

    def setUp(self):
        super().setUp()
        group_sync_patcher = patch(
            "apps.log_search.handlers.index_set.schedule_group_clustering_route_sync"
        )
        self.mock_group_sync = group_sync_patcher.start()
        self.addCleanup(group_sync_patcher.stop)

    FALLBACK_CLUSTER_ID = 7101
    NORMAL_CLUSTER_ID = 7102
    INVALID_CLUSTER_ID = 7103
    INVALID_FALLBACK_CLUSTER_ID = 7104

    @staticmethod
    def _fake_cluster_info(valid_cluster_ids):
        def _get_cluster_info(params):
            if params["cluster_id"] in valid_cluster_ids:
                return [{"cluster_type": STORAGE_CLUSTER_TYPE}]
            return []

        return _get_cluster_info

    def _create_index_set(self, name, **kwargs):
        params = {
            "index_set_name": name,
            "space_uid": SPACE_UID,
            "scenario_id": Scenario.ES,
            "is_active": True,
        }
        params.update(kwargs)
        return LogIndexSet.objects.create(**params)

    def _create_index_set_data(self, index_set, result_table_id, storage_cluster_id, **kwargs):
        params = {
            "index_set_id": index_set.index_set_id,
            "result_table_id": result_table_id,
            "scenario_id": Scenario.ES,
            "bk_biz_id": 2,
            "storage_cluster_id": storage_cluster_id,
            "apply_status": LogIndexSetData.Status.NORMAL,
        }
        params.update(kwargs)
        return LogIndexSetData.objects.create(**params)

    def _create_group(self, child_index_sets):
        group = self._create_index_set("fallback_group", is_group=True)
        for child in child_index_sets:
            self._create_index_set_data(
                group,
                str(child.index_set_id),
                None,
                type=IndexSetDataType.INDEX_SET.value,
            )
        return group

    def test_sync_router_falls_back_to_index_set_storage_cluster(self):
        """子表集群失效时回退主表集群、记录 WARNING 并推送整组路由。"""
        fallback_child = self._create_index_set("fallback_child", storage_cluster_id=self.FALLBACK_CLUSTER_ID)
        normal_child = self._create_index_set("normal_child", storage_cluster_id=self.NORMAL_CLUSTER_ID)
        group = self._create_group([fallback_child, normal_child])
        stale_data = self._create_index_set_data(fallback_child, "es_fallback_rt", self.INVALID_CLUSTER_ID)
        self._create_index_set_data(normal_child, "es_normal_rt", self.NORMAL_CLUSTER_ID)
        expected_warning = (
            "storage cluster fallback for result table: "
            f"index_group_id={group.index_set_id}, index_set_id={fallback_child.index_set_id}, "
            f"result_table_id=es_fallback_rt, storage_cluster_id={self.INVALID_CLUSTER_ID}, "
            f"fallback_storage_cluster_id={self.FALLBACK_CLUSTER_ID}, "
            "action=fallback_to_index_set_storage_cluster"
        )
        with (
            patch(
                "apps.log_databus.handlers.storage.TransferApi.get_cluster_info",
                side_effect=self._fake_cluster_info({self.FALLBACK_CLUSTER_ID, self.NORMAL_CLUSTER_ID}),
            ) as mock_get_cluster_info,
            patch(
                "apps.log_search.handlers.index_set.TransferApi.bulk_create_or_update_log_router",
                return_value={},
            ) as mock_bulk_router,
            patch(
                "apps.log_search.handlers.index_set.TransferApi.clean_log_router", return_value={}
            ) as mock_clean_router,
            self.assertLogs("root", level="WARNING") as captured,
        ):
            with self.captureOnCommitCallbacks(execute=True):
                BaseIndexSetHandler.sync_router(group)

        self.assertEqual(captured.output[0].split(" | ", 1)[-1], expected_warning)
        mock_get_cluster_info.assert_has_calls(
            [
                call({"cluster_id": self.INVALID_CLUSTER_ID}),
                call({"cluster_id": self.FALLBACK_CLUSTER_ID}),
                call({"cluster_id": self.NORMAL_CLUSTER_ID}),
            ],
            any_order=True,
        )
        self.assertEqual(mock_get_cluster_info.call_count, 3)
        mock_bulk_router.assert_called_once()
        request_params = mock_bulk_router.call_args.args[0]
        self.assertEqual(request_params["data_label"], f"bklog_index_set_{group.index_set_id}")
        self.assertEqual(
            sorted(
                (item["index_set"], item["cluster_id"], item["storage_type"])
                for item in request_params["table_info"]
            ),
            [
                ("es_fallback_rt", self.FALLBACK_CLUSTER_ID, STORAGE_CLUSTER_TYPE),
                ("es_normal_rt", self.NORMAL_CLUSTER_ID, STORAGE_CLUSTER_TYPE),
            ],
        )
        self.assertEqual(
            mock_clean_router.call_args_list,
            [
                call(
                    {
                        "data_label": f"bklog_index_set_{group.index_set_id}_analysis",
                        "space_type": "bkcc",
                        "space_id": "2",
                    }
                )
            ],
        )
        self.assertEqual(
            LogIndexSetData.origin_objects.get(index_id=stale_data.index_id).storage_cluster_id,
            self.INVALID_CLUSTER_ID,
        )
        self.mock_group_sync.assert_called_once_with([group.index_set_id])

    def test_sync_router_skips_invalid_child_table_and_syncs_other_children(self):
        """主子表集群均失效时记录 ERROR、跳过失效子表并同步其余有效成员。"""
        invalid_child = self._create_index_set(
            "invalid_child",
            storage_cluster_id=self.INVALID_FALLBACK_CLUSTER_ID,
        )
        normal_child = self._create_index_set("normal_child", storage_cluster_id=self.NORMAL_CLUSTER_ID)
        group = self._create_group([invalid_child, normal_child])
        self._create_index_set_data(invalid_child, "es_invalid_rt", self.INVALID_CLUSTER_ID)
        self._create_index_set_data(normal_child, "es_normal_rt", self.NORMAL_CLUSTER_ID)
        FeatureToggle.objects.create(
            name="nano_migrate_list",
            feature_config={"nano_migrate_map": {"es_invalid_rt": "es_invalid_old_rt"}},
        )
        expected_error = (
            "storage cluster unavailable for result table: "
            f"index_group_id={group.index_set_id}, index_set_id={invalid_child.index_set_id}, "
            f"result_table_id=es_invalid_rt, storage_cluster_id={self.INVALID_CLUSTER_ID}, "
            f"index_set_storage_cluster_id={self.INVALID_FALLBACK_CLUSTER_ID}, action=skip_result_table"
        )
        with (
            patch(
                "apps.log_databus.handlers.storage.TransferApi.get_cluster_info",
                side_effect=self._fake_cluster_info({self.NORMAL_CLUSTER_ID}),
            ) as mock_get_cluster_info,
            patch(
                "apps.log_search.handlers.index_set.TransferApi.bulk_create_or_update_log_router",
                return_value={},
            ) as mock_bulk_router,
            patch(
                "apps.log_search.handlers.index_set.TransferApi.clean_log_router", return_value={}
            ) as mock_clean_router,
            self.assertLogs("root", level="ERROR") as captured,
        ):
            with self.captureOnCommitCallbacks(execute=True):
                BaseIndexSetHandler.sync_router(group)

        self.assertEqual(captured.output[0].split(" | ", 1)[-1], expected_error)
        mock_get_cluster_info.assert_has_calls(
            [
                call({"cluster_id": self.INVALID_CLUSTER_ID}),
                call({"cluster_id": self.INVALID_FALLBACK_CLUSTER_ID}),
                call({"cluster_id": self.NORMAL_CLUSTER_ID}),
            ],
            any_order=True,
        )
        self.assertEqual(mock_get_cluster_info.call_count, 3)
        mock_bulk_router.assert_called_once()
        table_info = mock_bulk_router.call_args.args[0]["table_info"]
        self.assertEqual(
            [(item["index_set"], item["cluster_id"], item["storage_type"]) for item in table_info],
            [("es_normal_rt", self.NORMAL_CLUSTER_ID, STORAGE_CLUSTER_TYPE)],
        )
        self.assertEqual(
            mock_clean_router.call_args_list,
            [
                call(
                    {
                        "data_label": f"bklog_index_set_{group.index_set_id}_analysis",
                        "space_type": "bkcc",
                        "space_id": "2",
                    }
                )
            ],
        )
        self.mock_group_sync.assert_called_once_with([group.index_set_id])

    def test_sync_router_keeps_existing_router_when_all_tables_skipped(self):
        """全部成员因集群失效被跳过时保留已有路由，只记录 ERROR，不触发空路由清理。"""
        invalid_child = self._create_index_set(
            "all_invalid_child",
            storage_cluster_id=self.INVALID_FALLBACK_CLUSTER_ID,
        )
        group = self._create_group([invalid_child])
        self._create_index_set_data(invalid_child, "es_all_invalid_rt", self.INVALID_CLUSTER_ID)
        expected_skip_error = (
            "storage cluster unavailable for result table: "
            f"index_group_id={group.index_set_id}, index_set_id={invalid_child.index_set_id}, "
            f"result_table_id=es_all_invalid_rt, storage_cluster_id={self.INVALID_CLUSTER_ID}, "
            f"index_set_storage_cluster_id={self.INVALID_FALLBACK_CLUSTER_ID}, action=skip_result_table"
        )
        expected_keep_error = (
            "all result tables skipped due to unavailable storage clusters, keep existing router: "
            f"index_group_id={group.index_set_id}, index_set_id={group.index_set_id}, "
            f"result_table_ids=['es_all_invalid_rt'], storage_cluster_ids=[{self.INVALID_CLUSTER_ID}], "
            "action=keep_existing_router"
        )
        with (
            patch(
                "apps.log_databus.handlers.storage.TransferApi.get_cluster_info",
                side_effect=self._fake_cluster_info(set()),
            ),
            patch(
                "apps.log_search.handlers.index_set.TransferApi.bulk_create_or_update_log_router",
                return_value={},
            ) as mock_bulk_router,
            patch(
                "apps.log_search.handlers.index_set.TransferApi.clean_log_router", return_value={}
            ) as mock_clean_router,
            self.assertLogs("root", level="ERROR") as captured,
        ):
            with self.captureOnCommitCallbacks(execute=True):
                BaseIndexSetHandler.sync_router(group)

        self.assertEqual(
            [item.split(" | ", 1)[-1] for item in captured.output],
            [expected_skip_error, expected_keep_error],
        )
        mock_bulk_router.assert_not_called()
        mock_clean_router.assert_not_called()
        self.mock_group_sync.assert_called_once_with([group.index_set_id])

    def test_platform_router_sync_raises_when_all_clusters_invalid(self):
        """平台级索引集主子表集群均失效时保持严格失败语义。"""
        platform = self._create_index_set(
            "platform_invalid",
            is_platform_index=True,
            platform_index_visibility={"type": "multi_biz", "bk_biz_ids": [7]},
            platform_index_filter={"field": "app_code", "value_ref": "space_id"},
            storage_cluster_id=self.INVALID_FALLBACK_CLUSTER_ID,
        )
        self._create_index_set_data(platform, "es_platform_rt", self.INVALID_CLUSTER_ID)
        expected_error = (
            "storage cluster unavailable for result table: "
            f"index_group_id=None, index_set_id={platform.index_set_id}, "
            f"result_table_id=es_platform_rt, storage_cluster_id={self.INVALID_CLUSTER_ID}, "
            f"index_set_storage_cluster_id={self.INVALID_FALLBACK_CLUSTER_ID}, action=raise"
        )
        with (
            patch(
                "apps.log_databus.handlers.storage.TransferApi.get_cluster_info",
                side_effect=self._fake_cluster_info(set()),
            ),
            patch(
                "apps.log_search.handlers.index_set.TransferApi.bulk_create_or_update_log_router",
                return_value={},
            ) as mock_bulk_router,
            patch(
                "apps.log_search.handlers.index_set.TransferApi.clean_log_router", return_value={}
            ) as mock_clean_router,
            self.assertLogs("root", level="ERROR") as captured,
        ):
            with self.assertRaises(PlatformIndexRouterSyncException):
                BaseIndexSetHandler.sync_router(platform)
        self.assertEqual(captured.output[0].split(" | ", 1)[-1], expected_error)
        mock_bulk_router.assert_not_called()
        mock_clean_router.assert_not_called()

    def test_raise_exception_router_sync_raises_when_all_clusters_invalid(self):
        """raise_exception=True 时主子表集群均失效仍按严格失败语义抛出。"""
        index_set = self._create_index_set(
            "strict_invalid",
            storage_cluster_id=self.INVALID_FALLBACK_CLUSTER_ID,
        )
        self._create_index_set_data(index_set, "es_strict_rt", self.INVALID_CLUSTER_ID)
        with (
            patch(
                "apps.log_databus.handlers.storage.TransferApi.get_cluster_info",
                side_effect=self._fake_cluster_info(set()),
            ),
            patch(
                "apps.log_search.handlers.index_set.TransferApi.bulk_create_or_update_log_router",
                return_value={},
            ) as mock_bulk_router,
            patch(
                "apps.log_search.handlers.index_set.TransferApi.clean_log_router", return_value={}
            ) as mock_clean_router,
        ):
            with self.assertRaises(PlatformIndexRouterSyncException):
                BaseIndexSetHandler.sync_router(index_set, raise_exception=True)
        mock_bulk_router.assert_not_called()
        mock_clean_router.assert_not_called()

    def test_get_table_info_list_default_raises_and_skip_flag_skips_invalid_table(self):
        """主子表均失效时直接调用默认抛错，显式关闭严格模式时跳过失效子表。"""
        index_set = self._create_index_set(
            "direct_strict",
            storage_cluster_id=self.INVALID_FALLBACK_CLUSTER_ID,
        )
        self._create_index_set_data(index_set, "es_direct_rt", self.INVALID_CLUSTER_ID)
        with (
            patch(
                "apps.log_databus.handlers.storage.TransferApi.get_cluster_info",
                side_effect=self._fake_cluster_info(set()),
            ) as mock_get_cluster_info,
            self.assertLogs("root", level="ERROR"),
        ):
            with self.assertRaises(StorageNotExistException):
                BaseIndexSetHandler.get_index_set_table_info_list(index_set)
            result = BaseIndexSetHandler.get_index_set_table_info_list(
                index_set, raise_on_invalid_storage=False
            )
        self.assertEqual(result, [])
        mock_get_cluster_info.assert_has_calls(
            [
                call({"cluster_id": self.INVALID_CLUSTER_ID}),
                call({"cluster_id": self.INVALID_FALLBACK_CLUSTER_ID}),
                call({"cluster_id": self.INVALID_CLUSTER_ID}),
                call({"cluster_id": self.INVALID_FALLBACK_CLUSTER_ID}),
            ]
        )
        self.assertEqual(mock_get_cluster_info.call_count, 4)

    def test_get_table_info_list_default_falls_back_for_child_only_invalid_cluster(self):
        """直接调用默认参数时，仅子表集群失效仍回退主表集群并记录 WARNING。"""
        index_set = self._create_index_set("direct_fallback", storage_cluster_id=self.FALLBACK_CLUSTER_ID)
        self._create_index_set_data(index_set, "es_direct_fallback_rt", self.INVALID_CLUSTER_ID)
        expected_warning = (
            "storage cluster fallback for result table: "
            f"index_group_id=None, index_set_id={index_set.index_set_id}, "
            f"result_table_id=es_direct_fallback_rt, storage_cluster_id={self.INVALID_CLUSTER_ID}, "
            f"fallback_storage_cluster_id={self.FALLBACK_CLUSTER_ID}, "
            "action=fallback_to_index_set_storage_cluster"
        )
        with (
            patch(
                "apps.log_databus.handlers.storage.TransferApi.get_cluster_info",
                side_effect=self._fake_cluster_info({self.FALLBACK_CLUSTER_ID}),
            ) as mock_get_cluster_info,
            self.assertLogs("root", level="WARNING") as captured,
        ):
            result = BaseIndexSetHandler.get_index_set_table_info_list(index_set)
        self.assertEqual(captured.output[0].split(" | ", 1)[-1], expected_warning)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["cluster_id"], self.FALLBACK_CLUSTER_ID)
        self.assertEqual(result[0]["storage_type"], STORAGE_CLUSTER_TYPE)
        mock_get_cluster_info.assert_has_calls(
            [
                call({"cluster_id": self.INVALID_CLUSTER_ID}),
                call({"cluster_id": self.FALLBACK_CLUSTER_ID}),
            ]
        )
        self.assertEqual(mock_get_cluster_info.call_count, 2)

    def test_expected_routes_admin_uses_fallback_for_child_only_invalid_cluster(self):
        """只读路由对账默认调用同样按子表失效回退主表集群并记录 WARNING。"""
        from apps.log_admin_resource.handlers.index_set_route import _build_expected_routes

        index_set = self._create_index_set("admin_fallback", storage_cluster_id=self.FALLBACK_CLUSTER_ID)
        self._create_index_set_data(index_set, "es_admin_fallback_rt", self.INVALID_CLUSTER_ID)
        expected_warning = (
            "storage cluster fallback for result table: "
            f"index_group_id=None, index_set_id={index_set.index_set_id}, "
            f"result_table_id=es_admin_fallback_rt, storage_cluster_id={self.INVALID_CLUSTER_ID}, "
            f"fallback_storage_cluster_id={self.FALLBACK_CLUSTER_ID}, "
            "action=fallback_to_index_set_storage_cluster"
        )
        with (
            patch(
                "apps.log_databus.handlers.storage.TransferApi.get_cluster_info",
                side_effect=self._fake_cluster_info({self.FALLBACK_CLUSTER_ID}),
            ),
            self.assertLogs("root", level="WARNING") as captured,
        ):
            routes = _build_expected_routes(index_set)
        self.assertEqual(captured.output[0].split(" | ", 1)[-1], expected_warning)
        self.assertEqual(len(captured.output), 1)
        self.assertEqual(len(routes), 1)
        self.assertEqual(routes[0]["data_label"], f"bklog_index_set_{index_set.index_set_id}")
        self.assertEqual(routes[0]["table_info"][0]["cluster_id"], self.FALLBACK_CLUSTER_ID)
        self.assertEqual(routes[0]["table_info"][0]["storage_type"], STORAGE_CLUSTER_TYPE)

    def test_delete_index_set_soft_deletes_only_result_table_data_and_skips_archive_sync(self):
        """删除索引集时仅软删除 type=result_table 明细、共用 deleted_at，且不调度归档同步。"""
        index_set = self._create_index_set("delete_cascade", storage_cluster_id=self.NORMAL_CLUSTER_ID)
        result_table_data = self._create_index_set_data(index_set, "es_delete_rt", self.NORMAL_CLUSTER_ID)
        relation_data = self._create_index_set_data(
            index_set,
            f"child_{index_set.index_set_id}",
            None,
            type=IndexSetDataType.INDEX_SET.value,
        )
        with (
            patch(
                "apps.log_search.handlers.index_set.TransferApi.clean_log_router", return_value={}
            ) as mock_clean_router,
            patch("apps.log_search.handlers.index_set.sync_index_set_archive.delay") as mock_archive_sync,
            self.captureOnCommitCallbacks(execute=True),
        ):
            BaseIndexSetHandler(
                index_set_name=index_set.index_set_name,
                space_uid=index_set.space_uid,
                storage_cluster_id=index_set.storage_cluster_id,
                view_roles=index_set.view_roles,
                action="delete",
            ).delete_index_set(index_set)

        self.assertEqual(
            LogIndexSet.origin_objects.filter(index_set_id=index_set.index_set_id, is_deleted=True).count(),
            1,
        )
        deleted_index_set = LogIndexSet.origin_objects.get(index_set_id=index_set.index_set_id)
        deleted_row = LogIndexSetData.origin_objects.get(index_id=result_table_data.index_id)
        self.assertEqual(deleted_row.is_deleted, True)
        self.assertEqual(deleted_row.deleted_at, deleted_index_set.deleted_at)
        self.assertEqual(
            LogIndexSetData.origin_objects.get(index_id=relation_data.index_id).is_deleted,
            False,
        )
        self.assertEqual(mock_clean_router.call_count, 4)
        mock_archive_sync.assert_not_called()

    def test_delete_index_set_rollback_keeps_data_and_skips_callbacks(self):
        """删除事务回滚时不残留软删，且不调度归档同步与路由清理。"""
        index_set = self._create_index_set("delete_rollback", storage_cluster_id=self.NORMAL_CLUSTER_ID)
        data = self._create_index_set_data(index_set, "es_rollback_rt", self.NORMAL_CLUSTER_ID)
        with (
            patch(
                "apps.log_search.handlers.index_set.TransferApi.clean_log_router", return_value={}
            ) as mock_clean_router,
            patch("apps.log_search.handlers.index_set.sync_index_set_archive.delay") as mock_archive_sync,
            self.captureOnCommitCallbacks(execute=True),
        ):
            with self.assertRaises(RuntimeError):
                with transaction.atomic():
                    BaseIndexSetHandler(
                        index_set_name=index_set.index_set_name,
                        space_uid=index_set.space_uid,
                        storage_cluster_id=index_set.storage_cluster_id,
                        view_roles=index_set.view_roles,
                        action="delete",
                    ).delete_index_set(index_set)
                    raise RuntimeError("simulate rollback")
        self.assertEqual(LogIndexSetData.origin_objects.get(index_id=data.index_id).is_deleted, False)
        self.assertEqual(LogIndexSet.origin_objects.get(index_set_id=index_set.index_set_id).is_deleted, False)
        mock_clean_router.assert_not_called()
        mock_archive_sync.assert_not_called()

    def test_bkdata_clean_delete_index_set_shares_deleted_at_and_skips_archive_sync(self):
        """BKDataCleanUtils 删除索引集链路复用 BaseIndexSetHandler.delete，共用 deleted_at 且不调度归档同步。"""
        from apps.log_databus.utils.bkdata_clean import BKDataCleanUtils

        index_set = self._create_index_set(
            "bkdata_delete_cascade",
            scenario_id=Scenario.BKDATA,
            storage_cluster_id=self.NORMAL_CLUSTER_ID,
        )
        data = self._create_index_set_data(
            index_set,
            "bkdata_delete_rt",
            self.NORMAL_CLUSTER_ID,
            scenario_id=Scenario.BKDATA,
        )
        with (
            patch(
                "apps.log_search.handlers.index_set.TransferApi.clean_log_router", return_value={}
            ) as mock_clean_router,
            patch("apps.log_search.handlers.index_set.sync_index_set_archive.delay") as mock_archive_sync,
            patch("apps.decorators.user_operation_record.delay"),
            self.captureOnCommitCallbacks(execute=True),
        ):
            BKDataCleanUtils.delete_index_set([SimpleNamespace(log_index_set_id=index_set.index_set_id)])
        deleted_row = LogIndexSetData.origin_objects.get(index_id=data.index_id)
        deleted_index_set = LogIndexSet.origin_objects.get(index_set_id=index_set.index_set_id)
        self.assertEqual(deleted_row.is_deleted, True)
        self.assertEqual(deleted_index_set.is_deleted, True)
        self.assertEqual(deleted_row.deleted_at, deleted_index_set.deleted_at)
        self.assertEqual(mock_clean_router.call_count, 4)
        mock_archive_sync.assert_not_called()

    def test_sync_router_keeps_non_storage_not_exist_error_on_original_path(self):
        """非 StorageNotExistException 异常不进入回退/跳过，普通索引集按原路径记录失败。"""
        index_set = self._create_index_set(
            "other_error",
            storage_cluster_id=self.FALLBACK_CLUSTER_ID,
        )
        self._create_index_set_data(index_set, "es_other_error_rt", self.INVALID_CLUSTER_ID)
        with (
            patch(
                "apps.log_databus.handlers.storage.TransferApi.get_cluster_info",
                side_effect=RuntimeError("metadata unavailable"),
            ),
            patch(
                "apps.log_search.handlers.index_set.TransferApi.bulk_create_or_update_log_router",
                return_value={},
            ) as mock_bulk_router,
            patch(
                "apps.log_search.handlers.index_set.TransferApi.clean_log_router", return_value={}
            ) as mock_clean_router,
            self.assertLogs("root", level="ERROR") as captured,
        ):
            BaseIndexSetHandler.sync_router(index_set)
        output = "\\n".join(captured.output)
        self.assertIn("create or update index set", output)
        self.assertNotIn("action=fallback_to_index_set_storage_cluster", output)
        self.assertNotIn("action=skip_result_table", output)
        mock_bulk_router.assert_not_called()
        mock_clean_router.assert_not_called()

    def test_sync_router_non_storage_not_exist_error_keeps_strict_semantics(self):
        """非 StorageNotExistException 异常在 raise_exception=True 时仍抛 PlatformIndexRouterSyncException。"""
        index_set = self._create_index_set(
            "other_error_strict",
            storage_cluster_id=self.FALLBACK_CLUSTER_ID,
        )
        self._create_index_set_data(index_set, "es_other_error_strict_rt", self.INVALID_CLUSTER_ID)
        with (
            patch(
                "apps.log_databus.handlers.storage.TransferApi.get_cluster_info",
                side_effect=RuntimeError("metadata unavailable"),
            ),
            patch(
                "apps.log_search.handlers.index_set.TransferApi.bulk_create_or_update_log_router",
                return_value={},
            ) as mock_bulk_router,
            patch(
                "apps.log_search.handlers.index_set.TransferApi.clean_log_router", return_value={}
            ) as mock_clean_router,
            self.assertLogs("root", level="ERROR"),
        ):
            with self.assertRaises(PlatformIndexRouterSyncException):
                BaseIndexSetHandler.sync_router(index_set, raise_exception=True)
        mock_bulk_router.assert_not_called()
        mock_clean_router.assert_not_called()


class TestSqlAndGrepApi(TestCase):
    """
    验证五个图表分析入口（Chart / Generate SQL / Export / Grep / Grep Total）
    在四种存储场景下的能力校验、data label 选择和 UQ 执行路径。
    """

    # ==================================================================
    # Fixtures
    # ==================================================================

    def _build_native_doris_index_set(self) -> LogIndexSet:
        """原生 Doris：storage_cluster_type=doris，support_doris=False"""
        collector_config = CollectorConfig.objects.create(
            table_id="591_native",
            bk_biz_id=2,
            collector_config_name="native_doris_cc",
            collector_scenario_id="log",
            category_id="other_rt",
            storage_cluster_type=DORIS_CLUSTER_TYPE,
        )
        index_set = LogIndexSet.objects.create(
            index_set_name="native_doris",
            space_uid="bkcc__2",
            scenario_id=Scenario.LOG,
            collector_config_id=collector_config.collector_config_id,
            doris_table_id=None,
            support_doris=False,
        )
        collector_config.index_set_id = index_set.index_set_id
        collector_config.save(update_fields=["index_set_id"])
        LogIndexSetData.objects.create(
            index_set_id=index_set.index_set_id,
            result_table_id="591_native",
            scenario_id=Scenario.LOG,
            bk_biz_id=2,
            apply_status=LogIndexSetData.Status.NORMAL,
        )
        return index_set

    def _build_es_doris_index_set(self) -> LogIndexSet:
        """存量 ES+Doris：storage_cluster_type=elasticsearch，support_doris=True"""
        collector_config = CollectorConfig.objects.create(
            table_id="591_xx",
            bk_biz_id=2,
            collector_config_name="es_doris_cc",
            collector_scenario_id="log",
            category_id="other_rt",
            storage_cluster_type=STORAGE_CLUSTER_TYPE,
        )
        index_set = LogIndexSet.objects.create(
            index_set_name="es_doris",
            space_uid="bkcc__2",
            scenario_id=Scenario.LOG,
            collector_config_id=collector_config.collector_config_id,
            doris_table_id="db.doris_table_1",
            support_doris=True,
        )
        collector_config.index_set_id = index_set.index_set_id
        collector_config.save(update_fields=["index_set_id"])
        LogIndexSetData.objects.create(
            index_set_id=index_set.index_set_id,
            result_table_id="591_xx",
            scenario_id=Scenario.LOG,
            bk_biz_id=2,
            apply_status=LogIndexSetData.Status.NORMAL,
        )
        return index_set

    def _build_manual_doris_index_set(self) -> LogIndexSet:
        """手动接入 Doris：有 Doris 标签，storage_cluster_type=elasticsearch"""
        doris_tag_id = str(IndexSetTag.get_tag_id("Doris", tag_type=TAG_TYPE_INNER))
        collector_config = CollectorConfig.objects.create(
            table_id="591_manual",
            bk_biz_id=2,
            collector_config_name="manual_doris_cc",
            collector_scenario_id="log",
            category_id="other_rt",
            storage_cluster_type=STORAGE_CLUSTER_TYPE,
        )
        index_set = LogIndexSet.objects.create(
            index_set_name="manual_doris",
            space_uid="bkcc__2",
            scenario_id=Scenario.BKDATA,
            tag_ids=[doris_tag_id],
            doris_table_id="db.doris_table_1,db.doris_table_2",
            support_doris=True,
            collector_config_id=collector_config.collector_config_id,
        )
        index_set.refresh_from_db()
        collector_config.index_set_id = index_set.index_set_id
        collector_config.save()
        return index_set

    def _build_plain_es_index_set(self) -> LogIndexSet:
        """普通 ES：无 doris_table_id，support_doris=False，storage_cluster_type=elasticsearch"""
        collector_config = CollectorConfig.objects.create(
            table_id="591_es",
            bk_biz_id=2,
            collector_config_name="plain_es_cc",
            collector_scenario_id="log",
            category_id="other_rt",
            storage_cluster_type=STORAGE_CLUSTER_TYPE,
        )
        index_set = LogIndexSet.objects.create(
            index_set_name="plain_es",
            space_uid="bkcc__2",
            scenario_id=Scenario.LOG,
            collector_config_id=collector_config.collector_config_id,
            doris_table_id=None,
            support_doris=False,
        )
        collector_config.index_set_id = index_set.index_set_id
        collector_config.save(update_fields=["index_set_id"])
        LogIndexSetData.objects.create(
            index_set_id=index_set.index_set_id,
            result_table_id="591_es",
            scenario_id=Scenario.LOG,
            bk_biz_id=2,
            apply_status=LogIndexSetData.Status.NORMAL,
        )
        return index_set

    # ==================================================================
    # Helpers
    # ==================================================================

    def _base_params(self, index_set: LogIndexSet) -> dict:
        return {
            "alias_mappings": {},
            "addition": [],
            "start_time": 1732220441,
            "end_time": 1732820443,
            "keyword": "",
            "size": 10,
            "begin": 0,
            "sort_list": [],
            "sql": "SELECT * LIMIT 10",
            "index_set_ids": [index_set.index_set_id],
            "bk_biz_id": 2,
        }

    def _build_grep_snapshot_index_set(
        self,
        fields_snapshot,
        name="grep_snapshot",
        scenario_id=Scenario.LOG,
        route_snapshot=None,
        **extra,
    ) -> LogIndexSet:
        """构造支持 Grep 的索引集，并按实际路由写入逐表确认的字段快照。"""
        index_set = LogIndexSet.objects.create(
            index_set_name=name,
            space_uid="bkcc__2",
            scenario_id=scenario_id,
            support_doris=True,
            doris_table_id="db.doris_table_1",
            fields_snapshot=fields_snapshot,
            **extra,
        )
        if route_snapshot is None:
            snapshot_fields = fields_snapshot.get("fields", []) if isinstance(fields_snapshot, dict) else []
            time_field = fields_snapshot.get("time_field", "") if isinstance(fields_snapshot, dict) else ""
            route_snapshot = {
                "route_data_label": LogIndexSet.get_analysis_data_label(index_set.index_set_id),
                "route_signature": index_set.get_grep_route_signature(),
                "table_ids_hash": LogIndexSet._stable_sha256([]),
                "table_count": 1,
                "time_field": time_field,
                "fields": snapshot_fields,
            }
        base_snapshot = dict(fields_snapshot) if isinstance(fields_snapshot, dict) else {}
        base_snapshot[LogIndexSet.GREP_ROUTE_FIELDS_SNAPSHOT_KEY] = route_snapshot
        index_set.fields_snapshot = base_snapshot
        index_set.save(update_fields=["fields_snapshot"])
        return index_set

    def _grep_params(self, index_set: LogIndexSet, sort_list=None, begin=0, size=100) -> dict:
        params = self._base_params(index_set)
        params.update(
            {
                "grep_query": "error",
                "grep_field": "log",
                "sort_list": [["level", "asc"]] if sort_list is None else sort_list,
                "size": size,
                "begin": begin,
            }
        )
        return params

    @staticmethod
    def _grep_fields_snapshot() -> dict:
        return {
            "time_field": "dtEventTimeStamp",
            "fields": [
                {"field_name": "dtEventTimeStamp", "field_type": "date", "es_doc_values": True},
                {"field_name": "gseIndex", "field_type": "long", "es_doc_values": True},
                {"field_name": "iterationIndex", "field_type": "integer", "es_doc_values": True},
                {"field_name": "serverIp", "field_type": "keyword", "es_doc_values": True},
                {"field_name": "path", "field_type": "keyword", "es_doc_values": True},
                {"field_name": "log", "field_type": "text", "es_doc_values": False},
            ],
        }

    def _build_uq_handler(self, index_set: LogIndexSet, **overrides) -> UnifyQueryChartHandler:
        """构造 UnifyQueryChartHandler 并 patch 掉网络调用。

        UnifyQueryChartHandler.__init__ 链路深，会调用 UnifyQueryApi，
        需要 patch 掉 _init_index_info_list 和 _transform_additions 以避免外部依赖。
        """
        params = self._base_params(index_set)
        params.update(overrides)
        with (
            patch.object(UnifyQueryChartHandler, "_transform_additions", return_value=[]),
            patch.object(
                UnifyQueryChartHandler,
                "_init_index_info_list",
                return_value=[
                    {
                        "index_set_id": index_set.index_set_id,
                        "index_set_obj": index_set,
                        "scenario_id": index_set.scenario_id,
                        "storage_cluster_id": index_set.storage_cluster_id or 1,
                        "indices": "591_native",
                        "origin_indices": "591_native",
                        "origin_scenario_id": index_set.scenario_id,
                    }
                ],
            ),
        ):
            return UnifyQueryChartHandler(params)

    def _assert_can_chart(self, index_set: LogIndexSet, expect_table_id_suffix: str):
        """验证 chart 入口走 UQ 且 data label 符合预期。"""
        handler = self._build_uq_handler(index_set)
        # 构造阶段应成功（不会抛 IndexSetDorisQueryException）
        self.assertIsNotNone(handler)
        self.assertTrue(handler.is_support_sql_and_grep)
        # data label 验证
        self.assertTrue(
            handler.table_id.endswith(expect_table_id_suffix),
            f"期望 table_id 以 '{expect_table_id_suffix}' 结尾，实际: {handler.table_id}",
        )

    def _assert_can_generate_sql(self, index_set: LogIndexSet):
        """验证 generate_sql 入口走 UQ（构造成功即通过）。"""
        handler = self._build_uq_handler(index_set)
        self.assertIsNotNone(handler)
        self.assertTrue(handler.is_support_sql_and_grep)

    def _assert_can_export(self, index_set: LogIndexSet):
        """验证 export_chart_data 入口走 UQ（构造成功即通过）。"""
        handler = self._build_uq_handler(index_set)
        self.assertIsNotNone(handler)
        self.assertTrue(handler.is_support_sql_and_grep)

    def _assert_can_grep(self, index_set: LogIndexSet):
        """验证 grep_query 入口走 UQ（构造 + fetch 阶段通过）。"""
        params = self._base_params(index_set)
        params.update({"grep_query": "error", "grep_field": "log"})
        handler = ChartHandler.get_instance(index_set_id=index_set.index_set_id, mode="sql")

        # 前提：Handler 层面的能力校验通过
        self.assertTrue(handler.is_support_sql_and_grep)

        # 验证 SQL 生成不含 FROM None
        sql = handler.generate_grep_query_sql(params)
        self.assertIn("SELECT *", sql)
        self.assertNotIn("FROM", sql)

    def _assert_can_grep_total(self, index_set: LogIndexSet):
        """验证 grep_query_total 入口走 UQ（构造 + fetch 阶段通过）。"""
        params = self._base_params(index_set)
        params.update({"grep_query": "error", "grep_field": "log"})
        handler = ChartHandler.get_instance(index_set_id=index_set.index_set_id, mode="sql")
        self.assertTrue(handler.is_support_sql_and_grep)

        sql = handler.generate_grep_query_sql(
            params,
            select_clause="COUNT(*) AS total",
            with_order_by=False,
            with_pagination=False,
        )
        self.assertIn("SELECT COUNT(*) AS total", sql)
        self.assertNotIn("FROM", sql)

    def _assert_rejected(self, index_set: LogIndexSet):
        """验证普通 ES 入口被明确拒绝。"""
        # UQ Handler 构造应成功（构造阶段不抛），但 get_chart_data() 应抛
        handler = self._build_uq_handler(index_set)
        self.assertFalse(handler.is_support_sql_and_grep)
        with self.assertRaises(IndexSetDorisQueryException):
            handler.get_chart_data()

        # generate_sql 同样应抛
        with self.assertRaises(IndexSetDorisQueryException):
            handler.generate_sql()

        # export_chart_data 校验在 View 层完成，generator 内部不再抛 IndexSetDorisQueryException
        # 但直接迭代会导致网络请求失败，验证构造 generator 不抛即可
        gen = handler.export_chart_data()
        self.assertTrue(hasattr(gen, "__next__"), "export_chart_data 应返回生成器")

        # grep 入口：ChartHandler 层面的能力校验应拒绝
        handler = ChartHandler.get_instance(index_set_id=index_set.index_set_id, mode="sql")
        self.assertFalse(handler.is_support_sql_and_grep)
        with self.assertRaises(IndexSetDorisQueryException):
            handler.fetch_grep_query_data(self._base_params(index_set))
        with self.assertRaises(IndexSetDorisQueryException):
            handler.fetch_grep_query_total(self._base_params(index_set))

    # ==================================================================
    # Tests
    # ==================================================================

    def _run_capability_matrix(self, index_set, scenario_name, is_rejected, expect_table_id_suffix=None):
        """执行单个场景的完整能力矩阵。"""
        if is_rejected:
            with self.subTest(scenario=scenario_name, entrance="普通 ES"):
                self._assert_rejected(index_set)
            return

        with self.subTest(scenario=scenario_name, entrance="chart"):
            self._assert_can_chart(index_set, expect_table_id_suffix)
        with self.subTest(scenario=scenario_name, entrance="generate_sql"):
            self._assert_can_generate_sql(index_set)
        with self.subTest(scenario=scenario_name, entrance="export"):
            self._assert_can_export(index_set)
        with self.subTest(scenario=scenario_name, entrance="grep"):
            self._assert_can_grep(index_set)
        with self.subTest(scenario=scenario_name, entrance="grep_total"):
            self._assert_can_grep_total(index_set)

    def test_native_doris_capability(self):
        """原生 Doris：五个入口全部允许，data label 使用默认路由（无 _analysis 后缀）"""
        index_set = self._build_native_doris_index_set()
        self._run_capability_matrix(
            index_set,
            scenario_name="原生 Doris",
            is_rejected=False,
            expect_table_id_suffix=f"bklog_index_set_{index_set.index_set_id}",
        )

    def test_es_doris_capability(self):
        """存量 ES+Doris：五个入口全部允许，data label 使用 _analysis 后缀"""
        index_set = self._build_es_doris_index_set()
        self._run_capability_matrix(
            index_set,
            scenario_name="存量 ES+Doris",
            is_rejected=False,
            expect_table_id_suffix="_analysis",
        )

    def test_manual_doris_capability(self):
        """手动接入 Doris：五个入口全部允许，走 _analysis 路由（非原生 Doris）"""
        index_set = self._build_manual_doris_index_set()
        self._run_capability_matrix(
            index_set,
            scenario_name="手动接入 Doris",
            is_rejected=False,
            expect_table_id_suffix="_analysis",
        )

    def test_plain_es_rejected(self):
        """普通 ES：五个入口全部被明确拒绝（IndexSetDorisQueryException）"""
        index_set = self._build_plain_es_index_set()
        self._run_capability_matrix(
            index_set,
            scenario_name="普通 ES",
            is_rejected=True,
        )

    # ==================================================================
    # 排序兜底
    # ==================================================================

    def _assert_default_sort_after_fallback(self, index_set: LogIndexSet):
        """验证空 sort_list 能回退到默认排序（不抛异常，且包含 ORDER BY）。"""
        params = self._base_params(index_set)
        params["sort_list"] = []
        handler = ChartHandler.get_instance(index_set_id=index_set.index_set_id, mode="sql")

        order_by_clause = handler.get_order_by_clause(
            index_set_id=index_set.index_set_id,
            sort_list=[],
            alias_mappings={},
        )
        self.assertTrue(order_by_clause.startswith(" ORDER BY"), f"应生成 ORDER BY，实际: {order_by_clause}")
        # 默认排序应包含时间字段
        self.assertIn("dtEventTimeStamp", order_by_clause)
        self.assertIn("DESC", order_by_clause)

    def test_default_sort_native_doris(self):
        """原生 Doris：空 sort_list 回退到默认时间倒序"""
        index_set = self._build_native_doris_index_set()
        self._assert_default_sort_after_fallback(index_set)

    def test_default_sort_es_doris(self):
        """存量 ES+Doris：空 sort_list 回退到默认时间倒序"""
        index_set = self._build_es_doris_index_set()
        self._assert_default_sort_after_fallback(index_set)

    def test_default_sort_plain_es(self):
        """普通 ES：空 sort_list 回退到默认时间倒序"""
        index_set = self._build_plain_es_index_set()
        self._assert_default_sort_after_fallback(index_set)

    # ==================================================================
    # Grep 分页稳定排序
    # ==================================================================

    def test_grep_pagination_sql_exact_and_consistent_across_begin(self):
        """分页 Grep SQL 精确包含稳定次级排序，且跨实例不同 begin 的 ORDER BY 一致。"""
        index_set = self._build_grep_snapshot_index_set(self._grep_fields_snapshot())
        expected_template = (
            "SELECT * WHERE log LIKE '%error%' ORDER BY level ASC, dtEventTimeStamp DESC, "
            "gseIndex DESC, iterationIndex DESC, serverIp DESC, path DESC LIMIT 100 OFFSET {begin}"
        )
        first_handler = ChartHandler.get_instance(index_set_id=index_set.index_set_id, mode="sql")
        second_handler = ChartHandler.get_instance(
            index_set_id=LogIndexSet.objects.get(index_set_id=index_set.index_set_id).index_set_id,
            mode="sql",
        )

        first_sql = first_handler.generate_grep_query_sql(self._grep_params(index_set, begin=0))
        second_sql = second_handler.generate_grep_query_sql(self._grep_params(index_set, begin=100))

        self.assertEqual(first_sql, expected_template.format(begin=0))
        self.assertEqual(second_sql, expected_template.format(begin=100))
        self.assertEqual(first_sql.split(" LIMIT ")[0], second_sql.split(" LIMIT ")[0])

    def test_grep_pagination_sql_filters_unsortable_snapshot_fields(self):
        """text / es_doc_values=False 的字段不会进入次级排序。"""
        fields_snapshot = {
            "time_field": "dtEventTimeStamp",
            "fields": [
                {"field_name": "dtEventTimeStamp", "field_type": "date", "es_doc_values": True},
                {"field_name": "gseIndex", "field_type": "long", "es_doc_values": True},
                {"field_name": "iterationIndex", "field_type": "integer", "es_doc_values": False},
                {"field_name": "serverIp", "field_type": "keyword", "es_doc_values": True},
                {"field_name": "path", "field_type": "text", "es_doc_values": False},
            ],
        }
        index_set = self._build_grep_snapshot_index_set(fields_snapshot, name="grep_filter_fields")
        handler = ChartHandler.get_instance(index_set_id=index_set.index_set_id, mode="sql")

        sql = handler.generate_grep_query_sql(self._grep_params(index_set))

        self.assertEqual(
            sql,
            "SELECT * WHERE log LIKE '%error%' ORDER BY level ASC, dtEventTimeStamp DESC, "
            "gseIndex DESC, serverIp DESC LIMIT 100 OFFSET 0",
        )

    def test_grep_pagination_sql_excludes_missing_sort_metadata(self):
        """field_type 缺失或 es_doc_values 非明确 True 的字段不进入次级排序。"""
        fields_snapshot = {
            "time_field": "dtEventTimeStamp",
            "fields": [
                {"field_name": "dtEventTimeStamp", "field_type": "date", "es_doc_values": True},
                {"field_name": "gseIndex", "field_type": "", "es_doc_values": True},
                {"field_name": "iterationIndex", "field_type": "integer"},
                {"field_name": "serverIp", "field_type": "keyword", "es_doc_values": False},
                {"field_name": "path", "field_type": "keyword", "es_doc_values": True},
            ],
        }
        index_set = self._build_grep_snapshot_index_set(fields_snapshot, name="grep_missing_sort_metadata")
        handler = ChartHandler.get_instance(index_set_id=index_set.index_set_id, mode="sql")

        sql = handler.generate_grep_query_sql(self._grep_params(index_set))

        self.assertEqual(
            sql,
            "SELECT * WHERE log LIKE '%error%' ORDER BY level ASC, dtEventTimeStamp DESC, path DESC LIMIT 100 OFFSET 0",
        )

    def test_grep_pagination_sql_uses_actual_snapshot_field_names(self):
        """BKDATA 小写命名场景使用快照中的真实字段名拼 SQL。"""
        fields_snapshot = {
            "time_field": "dtEventTimeStamp",
            "fields": [
                {"field_name": "dtEventTimeStamp", "field_type": "date", "es_doc_values": True},
                {"field_name": "gseindex", "field_type": "long", "es_doc_values": True},
                {"field_name": "_iteration_idx", "field_type": "integer", "es_doc_values": True},
                {"field_name": "ip", "field_type": "keyword", "es_doc_values": True},
                {"field_name": "logfile", "field_type": "keyword", "es_doc_values": True},
            ],
        }
        index_set = self._build_grep_snapshot_index_set(fields_snapshot, name="grep_bkdata_fields")
        handler = ChartHandler.get_instance(index_set_id=index_set.index_set_id, mode="sql")

        sql = handler.generate_grep_query_sql(self._grep_params(index_set))

        self.assertEqual(
            sql,
            "SELECT * WHERE log LIKE '%error%' ORDER BY level ASC, dtEventTimeStamp DESC, "
            "gseindex DESC, _iteration_idx DESC, ip DESC, logfile DESC LIMIT 100 OFFSET 0",
        )

    def test_grep_pagination_sql_route_snapshot_missing_does_not_append(self):
        """路由快照缺失/为空时不追加任何次级字段。"""
        expected_sql = "SELECT * WHERE log LIKE '%error%' ORDER BY level ASC LIMIT 100 OFFSET 0"
        cases = (
            ("grep_no_snapshot", None),
            ("grep_empty_snapshot", {}),
            ("grep_empty_fields", {"fields": []}),
        )
        for name, fields_snapshot in cases:
            with self.subTest(fields_snapshot=fields_snapshot):
                index_set = self._build_grep_snapshot_index_set(fields_snapshot, name=name)
                handler = ChartHandler.get_instance(index_set_id=index_set.index_set_id, mode="sql")

                sql = handler.generate_grep_query_sql(self._grep_params(index_set))

                self.assertEqual(sql, expected_sql)

    def test_grep_pagination_sql_snapshot_without_candidates_does_not_append(self):
        """快照存在但无候选字段命中时不追加次级字段。"""
        fields_snapshot = {
            "time_field": "custom_time",
            "fields": [
                {"field_name": "log", "field_type": "text", "es_doc_values": False},
                {"field_name": "other_field", "field_type": "keyword", "es_doc_values": True},
            ],
        }
        index_set = self._build_grep_snapshot_index_set(fields_snapshot, name="grep_no_candidates")
        handler = ChartHandler.get_instance(index_set_id=index_set.index_set_id, mode="sql")

        sql = handler.generate_grep_query_sql(self._grep_params(index_set))

        self.assertEqual(sql, "SELECT * WHERE log LIKE '%error%' ORDER BY level ASC LIMIT 100 OFFSET 0")

    def test_grep_pagination_sql_no_time_field_fallback_no_append(self):
        """快照缺失且索引集取不到时间字段时不追加未经验证字段。"""
        index_set = self._build_grep_snapshot_index_set(
            None,
            name="grep_no_time_field",
            scenario_id=Scenario.ES,
        )
        handler = ChartHandler.get_instance(index_set_id=index_set.index_set_id, mode="sql")

        sql = handler.generate_grep_query_sql(self._grep_params(index_set))

        self.assertEqual(sql, "SELECT * WHERE log LIKE '%error%' ORDER BY level ASC LIMIT 100 OFFSET 0")

    def test_grep_pagination_sql_empty_sort_list_uses_default_sort_plus_tiebreakers(self):
        """空 sort_list 回退默认排序后追加未覆盖的次级排序字段。"""
        index_set = self._build_grep_snapshot_index_set(self._grep_fields_snapshot(), name="grep_default_sort_sql")
        handler = ChartHandler.get_instance(index_set_id=index_set.index_set_id, mode="sql")

        sql = handler.generate_grep_query_sql(self._grep_params(index_set, sort_list=[]))

        self.assertEqual(
            sql,
            "SELECT * WHERE log LIKE '%error%' ORDER BY dtEventTimeStamp DESC, gseIndex DESC, "
            "iterationIndex DESC, serverIp DESC, path DESC LIMIT 100 OFFSET 0",
        )

    def test_grep_pagination_sql_preserves_user_alias_and_direction(self):
        """用户别名映射和排序方向保持不变。"""
        index_set = self._build_grep_snapshot_index_set(self._grep_fields_snapshot(), name="grep_alias_sort")
        handler = ChartHandler.get_instance(index_set_id=index_set.index_set_id, mode="sql")
        params = self._grep_params(index_set, sort_list=[["alias_level", "desc"]])
        params["alias_mappings"] = {"alias_level": "level"}

        sql = handler.generate_grep_query_sql(params)

        self.assertEqual(
            sql,
            "SELECT * WHERE log LIKE '%error%' ORDER BY level DESC, dtEventTimeStamp DESC, "
            "gseIndex DESC, iterationIndex DESC, serverIp DESC, path DESC LIMIT 100 OFFSET 0",
        )

    def test_grep_total_sql_unchanged(self):
        """总数查询不含 ORDER BY / LIMIT / OFFSET 与次级排序字段。"""
        index_set = self._build_grep_snapshot_index_set(self._grep_fields_snapshot(), name="grep_total_sql")
        handler = ChartHandler.get_instance(index_set_id=index_set.index_set_id, mode="sql")

        sql = handler.generate_grep_query_sql(
            self._grep_params(index_set),
            select_clause="COUNT(*) AS total",
            with_order_by=False,
            with_pagination=False,
        )

        self.assertEqual(sql, "SELECT COUNT(*) AS total WHERE log LIKE '%error%'")

    def test_grep_non_pagination_sql_does_not_append_order_fields(self):
        """非分页路径保持原 ORDER BY，不追加次级排序字段。"""
        index_set = self._build_grep_snapshot_index_set(self._grep_fields_snapshot(), name="grep_non_pagination")
        handler = ChartHandler.get_instance(index_set_id=index_set.index_set_id, mode="sql")

        sql = handler.generate_grep_query_sql(
            self._grep_params(index_set),
            with_order_by=True,
            with_pagination=False,
        )

        self.assertEqual(sql, "SELECT * WHERE log LIKE '%error%' ORDER BY level ASC")

    def test_grep_pagination_sql_does_not_fetch_field_metadata(self):
        """分页 SQL 生成不调用 UQ 字段元数据接口，覆盖快照与兜底两条路径。"""
        snapshot_sql = (
            "SELECT * WHERE log LIKE '%error%' ORDER BY level ASC, dtEventTimeStamp DESC, "
            "gseIndex DESC, iterationIndex DESC, serverIp DESC, path DESC LIMIT 100 OFFSET 0"
        )
        fallback_sql = "SELECT * WHERE log LIKE '%error%' ORDER BY level ASC LIMIT 100 OFFSET 0"
        cases = (
            ("grep_no_metadata_snapshot", self._grep_fields_snapshot(), snapshot_sql),
            ("grep_no_metadata_fallback", None, fallback_sql),
        )
        for name, fields_snapshot, expected_sql in cases:
            with self.subTest(fields_snapshot=fields_snapshot):
                index_set = self._build_grep_snapshot_index_set(fields_snapshot, name=name)
                handler = ChartHandler.get_instance(index_set_id=index_set.index_set_id, mode="sql")
                with (
                    patch(
                        "apps.log_unifyquery.handler.mapping.UnifyQueryApi.query_field_map",
                        side_effect=AssertionError("分页 SQL 生成不应调用 UQ 字段元数据接口"),
                    ) as mock_query_field_map,
                    patch(
                        "apps.log_unifyquery.handler.mapping.UnifyQueryMappingHandler.get_all_fields_by_index_id",
                        side_effect=AssertionError("分页 SQL 生成不应拉取字段列表"),
                    ) as mock_get_all_fields,
                ):
                    sql = handler.generate_grep_query_sql(self._grep_params(index_set))

                mock_query_field_map.assert_not_called()
                mock_get_all_fields.assert_not_called()
                self.assertEqual(sql, expected_sql)

    def test_grep_pagination_sql_query_count(self):
        """路由快照与快照缺失路径在 SQL 生成阶段均不额外查库。"""
        snapshot_index_set = self._build_grep_snapshot_index_set(
            self._grep_fields_snapshot(),
            name="grep_query_count_snapshot",
        )
        snapshot_handler = ChartHandler.get_instance(index_set_id=snapshot_index_set.index_set_id, mode="sql")
        with self.assertNumQueries(0):
            snapshot_handler.generate_grep_query_sql(self._grep_params(snapshot_index_set))

        log_index_set = self._build_grep_snapshot_index_set(None, name="grep_query_count_log_fallback")
        log_handler = ChartHandler.get_instance(index_set_id=log_index_set.index_set_id, mode="sql")
        with self.assertNumQueries(0):
            log_handler.generate_grep_query_sql(self._grep_params(log_index_set))

        es_index_set = self._build_grep_snapshot_index_set(
            None,
            name="grep_query_count_es_fallback",
            scenario_id=Scenario.ES,
        )
        es_handler = ChartHandler.get_instance(index_set_id=es_index_set.index_set_id, mode="sql")
        with self.assertNumQueries(0):
            es_handler.generate_grep_query_sql(self._grep_params(es_index_set))

    def test_fetch_grep_query_data_sends_paginated_sql(self):
        """fetch_grep_query_data 实际下发的 SQL 包含分页稳定次级排序。"""
        index_set = self._build_grep_snapshot_index_set(self._grep_fields_snapshot(), name="grep_fetch_data_sql")
        LogIndexSetData.objects.create(
            index_set_id=index_set.index_set_id,
            result_table_id="591_grep_fetch_data",
            scenario_id=Scenario.LOG,
            bk_biz_id=2,
            apply_status=LogIndexSetData.Status.NORMAL,
        )
        handler = ChartHandler.get_instance(index_set_id=index_set.index_set_id, mode="sql")

        with (
            patch(
                "apps.log_unifyquery.handler.mapping.UnifyQueryApi.query_field_map",
                return_value={
                    "data": [
                        {"field_name": "dtEventTimeStamp", "field_type": "date", "is_agg": True},
                        {"field_name": "serverIp", "field_type": "keyword", "is_agg": True},
                    ]
                },
            ),
            patch(
                "apps.log_unifyquery.handler.mapping.UnifyQueryMappingHandler.get_meta_schema",
                return_value=[],
            ),
            patch(
                "apps.log_unifyquery.handler.chart.UnifyQueryApi.query_ts_raw",
                return_value={"list": [], "total": 0},
            ) as mock_query_ts_raw,
        ):
            result = handler.fetch_grep_query_data(self._grep_params(index_set))

        mock_query_ts_raw.assert_called_once()
        request_body = mock_query_ts_raw.call_args[0][0]
        self.assertEqual(
            request_body["query_list"][0]["sql"],
            "SELECT * WHERE log LIKE '%error%' ORDER BY level ASC, dtEventTimeStamp DESC, "
            "gseIndex DESC, iterationIndex DESC, serverIp DESC, path DESC LIMIT 100 OFFSET 0",
        )
        self.assertEqual(result["list"], [])
        self.assertEqual(result["total"], 0)
        self.assertIsInstance(result["took"], float)

    def test_fetch_grep_query_data_route_mismatch_fallback(self):
        """路由不一致时重生成无次级排序 SQL、同步 trace，并用重建 handler 执行。"""
        index_set = self._build_grep_snapshot_index_set(self._grep_fields_snapshot(), name="grep_fetch_route_mismatch")
        LogIndexSetData.objects.create(
            index_set_id=index_set.index_set_id,
            result_table_id="591_grep_fetch_route_mismatch",
            scenario_id=Scenario.LOG,
            bk_biz_id=2,
            apply_status=LogIndexSetData.Status.NORMAL,
        )
        handler = ChartHandler.get_instance(index_set_id=index_set.index_set_id, mode="sql")
        params = self._grep_params(index_set)
        fallback_sql = "SELECT * WHERE log LIKE '%error%' ORDER BY level ASC LIMIT 100 OFFSET 0"

        with (
            patch(
                "apps.log_search.models.LogIndexSet.resolve_sql_query_data_label",
                return_value="wrong_route_label",
            ) as mock_resolve,
            patch(
                "apps.log_unifyquery.handler.mapping.UnifyQueryApi.query_field_map",
                return_value={"data": [{"field_name": "dtEventTimeStamp", "field_type": "date", "is_agg": True}]},
            ),
            patch("apps.log_unifyquery.handler.mapping.UnifyQueryMappingHandler.get_meta_schema", return_value=[]),
            patch(
                "apps.log_unifyquery.handler.chart.UnifyQueryApi.query_ts_raw",
                return_value={"list": [], "total": 0},
            ) as mock_query_ts_raw,
            patch.object(handler, "add_unify_doris_query_trace") as mock_trace,
            patch("apps.log_search.handlers.search.chart_handlers.logger") as mock_logger,
        ):
            result = handler.fetch_grep_query_data(params)

        self.assertEqual(mock_resolve.call_count, 2)
        mock_logger.warning.assert_called_once()
        mock_logger.debug.assert_not_called()
        mock_logger.error.assert_not_called()
        mock_query_ts_raw.assert_called_once()
        request_body = mock_query_ts_raw.call_args[0][0]
        self.assertEqual(request_body["query_list"][0]["sql"], fallback_sql)
        self.assertEqual(request_body["query_list"][0]["table_id"], "wrong_route_label")
        self.assertEqual(params["sql"], fallback_sql)
        self.assertEqual(result["list"], [])
        self.assertEqual(result["total"], 0)
        self.assertIsInstance(result["took"], float)
        mock_trace.assert_called_once()
        trace_kwargs = mock_trace.call_args.kwargs
        self.assertEqual(trace_kwargs["sql"], fallback_sql)
        self.assertEqual(trace_kwargs["data_label"], "wrong_route_label")

    def test_fetch_grep_query_total_sends_count_sql_without_order_or_pagination(self):
        """fetch_grep_query_total 实际下发的 SQL 不含 ORDER BY / LIMIT / OFFSET 与次级字段。"""
        index_set = self._build_grep_snapshot_index_set(self._grep_fields_snapshot(), name="grep_fetch_total_sql")
        LogIndexSetData.objects.create(
            index_set_id=index_set.index_set_id,
            result_table_id="591_grep_fetch_total",
            scenario_id=Scenario.LOG,
            bk_biz_id=2,
            apply_status=LogIndexSetData.Status.NORMAL,
        )
        handler = ChartHandler.get_instance(index_set_id=index_set.index_set_id, mode="sql")

        with (
            patch(
                "apps.log_unifyquery.handler.mapping.UnifyQueryApi.query_field_map",
                return_value={
                    "data": [
                        {"field_name": "dtEventTimeStamp", "field_type": "date", "is_agg": True},
                        {"field_name": "serverIp", "field_type": "keyword", "is_agg": True},
                    ]
                },
            ),
            patch(
                "apps.log_unifyquery.handler.mapping.UnifyQueryMappingHandler.get_meta_schema",
                return_value=[],
            ),
            patch(
                "apps.log_unifyquery.handler.chart.UnifyQueryApi.query_ts_raw",
                return_value={"list": [{"total": 7}], "total": 1},
            ) as mock_query_ts_raw,
        ):
            result = handler.fetch_grep_query_total(self._grep_params(index_set))

        mock_query_ts_raw.assert_called_once()
        request_body = mock_query_ts_raw.call_args[0][0]
        self.assertEqual(
            request_body["query_list"][0]["sql"],
            "SELECT COUNT(*) AS total WHERE log LIKE '%error%'",
        )
        self.assertEqual(result["total"], 7)
        self.assertIsInstance(result["took"], float)

    # ==================================================================
    # 生成 SQL 不含 FROM
    # ==================================================================

    def test_grep_sql_no_from_for_native_doris(self):
        """原生 Doris generate_grep_query_sql 不会生成 FROM None"""
        index_set = self._build_native_doris_index_set()
        params = self._base_params(index_set)
        params.update({"grep_query": "error", "grep_field": "log"})
        handler = ChartHandler.get_instance(index_set_id=index_set.index_set_id, mode="sql")
        sql = handler.generate_grep_query_sql(params)
        self.assertNotIn("FROM", sql, "UQ 查询 SQL 不应包含 FROM")

    def test_grep_sql_no_from_for_es_doris(self):
        """存量 ES+Doris generate_grep_query_sql 不会生成 FROM"""
        index_set = self._build_es_doris_index_set()
        params = self._base_params(index_set)
        params.update({"grep_query": "error", "grep_field": "log"})
        handler = ChartHandler.get_instance(index_set_id=index_set.index_set_id, mode="sql")
        sql = handler.generate_grep_query_sql(params)
        self.assertNotIn("FROM", sql, "UQ 查询 SQL 不应包含 FROM")

    # ==================================================================
    # UQ data label 选择
    # ==================================================================

    def test_native_doris_uq_table_id_is_default_route(self):
        """原生 Doris 走默认路由（无 _analysis 后缀）"""
        index_set = self._build_native_doris_index_set()
        handler = self._build_uq_handler(index_set)
        self.assertEqual(handler.table_id, f"bklog_index_set_{index_set.index_set_id}")

    def test_es_doris_uq_table_id_is_analysis(self):
        """存量 ES+Doris 走 _analysis 路由"""
        index_set = self._build_es_doris_index_set()
        handler = self._build_uq_handler(index_set)
        self.assertEqual(handler.table_id, f"bklog_index_set_{index_set.index_set_id}_analysis")

    # ==================================================================
    # 索引组分析模式优先级
    # ==================================================================

    def _build_legacy_doris_group(self) -> LogIndexSet:
        """场景1（legacy Doris 索引组）：父组 support_doris=True + doris_table_id 非空，
        子索引为普通 ES（无 Doris 能力）。组级分析应开启，走 _analysis 路由。"""
        # 创建一个 ES 子索引
        child_cc = CollectorConfig.objects.create(
            table_id="591_child",
            bk_biz_id=2,
            collector_config_name="child_es_cc",
            collector_scenario_id="log",
            category_id="other_rt",
            storage_cluster_type=STORAGE_CLUSTER_TYPE,
        )
        child_index_set = LogIndexSet.objects.create(
            index_set_name="child_es",
            space_uid="bkcc__2",
            scenario_id=Scenario.LOG,
            collector_config_id=child_cc.collector_config_id,
            doris_table_id=None,
            support_doris=False,
        )
        child_cc.index_set_id = child_index_set.index_set_id
        child_cc.save(update_fields=["index_set_id"])
        LogIndexSetData.objects.create(
            index_set_id=child_index_set.index_set_id,
            result_table_id="591_child",
            scenario_id=Scenario.LOG,
            bk_biz_id=2,
            apply_status=LogIndexSetData.Status.NORMAL,
        )

        # 创建父组（legacy Doris）
        parent = LogIndexSet.objects.create(
            index_set_name="legacy_doris_group",
            space_uid="bkcc__2",
            scenario_id=Scenario.LOG,
            is_group=True,
            support_doris=True,
            doris_table_id="db.legacy_doris_table",
            collector_config_id=None,
        )
        # 关联子索引到父组
        LogIndexSetData.objects.create(
            index_set_id=parent.index_set_id,
            result_table_id=str(child_index_set.index_set_id),
            scenario_id=Scenario.LOG,
            bk_biz_id=2,
            type=IndexSetDataType.INDEX_SET.value,
        )
        return parent

    def _build_all_native_doris_group(self) -> LogIndexSet:
        """场景2（全原生 Doris 索引组）：所有子索引 storage_cluster_type 均为 doris，
        组级分析应开启，走默认路由（无 _analysis）。"""
        child_cc = CollectorConfig.objects.create(
            table_id="591_native_child",
            bk_biz_id=2,
            collector_config_name="child_native_cc",
            collector_scenario_id="log",
            category_id="other_rt",
            storage_cluster_type=DORIS_CLUSTER_TYPE,
        )
        child_index_set = LogIndexSet.objects.create(
            index_set_name="child_native",
            space_uid="bkcc__2",
            scenario_id=Scenario.LOG,
            collector_config_id=child_cc.collector_config_id,
            doris_table_id=None,
            support_doris=False,
        )
        child_cc.index_set_id = child_index_set.index_set_id
        child_cc.save(update_fields=["index_set_id"])
        LogIndexSetData.objects.create(
            index_set_id=child_index_set.index_set_id,
            result_table_id="591_native_child",
            scenario_id=Scenario.LOG,
            bk_biz_id=2,
            apply_status=LogIndexSetData.Status.NORMAL,
        )

        parent = LogIndexSet.objects.create(
            index_set_name="all_native_doris_group",
            space_uid="bkcc__2",
            scenario_id=Scenario.LOG,
            is_group=True,
            support_doris=False,
            doris_table_id=None,
            collector_config_id=None,
        )
        LogIndexSetData.objects.create(
            index_set_id=parent.index_set_id,
            result_table_id=str(child_index_set.index_set_id),
            scenario_id=Scenario.LOG,
            bk_biz_id=2,
            type=IndexSetDataType.INDEX_SET.value,
        )
        return parent

    def _build_mixed_group(self) -> LogIndexSet:
        """场景3（混合索引组）：部分子索引为原生 Doris、部分为 ES。
        组级分析应关闭（is_support_sql_and_grep=False）。"""
        # Doris 子索引
        doris_cc = CollectorConfig.objects.create(
            table_id="591_mix_doris",
            bk_biz_id=2,
            collector_config_name="mix_doris_cc",
            collector_scenario_id="log",
            category_id="other_rt",
            storage_cluster_type=DORIS_CLUSTER_TYPE,
        )
        child_doris = LogIndexSet.objects.create(
            index_set_name="child_mix_doris",
            space_uid="bkcc__2",
            scenario_id=Scenario.LOG,
            collector_config_id=doris_cc.collector_config_id,
            doris_table_id=None,
            support_doris=False,
        )
        doris_cc.index_set_id = child_doris.index_set_id
        doris_cc.save(update_fields=["index_set_id"])
        LogIndexSetData.objects.create(
            index_set_id=child_doris.index_set_id,
            result_table_id="591_mix_doris",
            scenario_id=Scenario.LOG,
            bk_biz_id=2,
            apply_status=LogIndexSetData.Status.NORMAL,
        )

        # ES 子索引
        es_cc = CollectorConfig.objects.create(
            table_id="591_mix_es",
            bk_biz_id=2,
            collector_config_name="mix_es_cc",
            collector_scenario_id="log",
            category_id="other_rt",
            storage_cluster_type=STORAGE_CLUSTER_TYPE,
        )
        child_es = LogIndexSet.objects.create(
            index_set_name="child_mix_es",
            space_uid="bkcc__2",
            scenario_id=Scenario.LOG,
            collector_config_id=es_cc.collector_config_id,
            doris_table_id=None,
            support_doris=False,
        )
        es_cc.index_set_id = child_es.index_set_id
        es_cc.save(update_fields=["index_set_id"])
        LogIndexSetData.objects.create(
            index_set_id=child_es.index_set_id,
            result_table_id="591_mix_es",
            scenario_id=Scenario.LOG,
            bk_biz_id=2,
            apply_status=LogIndexSetData.Status.NORMAL,
        )

        parent = LogIndexSet.objects.create(
            index_set_name="mixed_group",
            space_uid="bkcc__2",
            scenario_id=Scenario.LOG,
            is_group=True,
            support_doris=False,
            doris_table_id=None,
            collector_config_id=None,
        )
        LogIndexSetData.objects.create(
            index_set_id=parent.index_set_id,
            result_table_id=str(child_doris.index_set_id),
            scenario_id=Scenario.LOG,
            bk_biz_id=2,
            type=IndexSetDataType.INDEX_SET.value,
        )
        LogIndexSetData.objects.create(
            index_set_id=parent.index_set_id,
            result_table_id=str(child_es.index_set_id),
            scenario_id=Scenario.LOG,
            bk_biz_id=2,
            type=IndexSetDataType.INDEX_SET.value,
        )
        return parent

    def test_legacy_doris_group_support(self):
        """Legacy Doris 索引组：support_doris=True + doris_table_id 非空 → 分析开启，走 _analysis"""
        group = self._build_legacy_doris_group()
        handler = self._build_uq_handler(group)
        self.assertTrue(handler.is_support_sql_and_grep)
        self.assertTrue(
            handler.table_id.endswith("_analysis"), f"Legacy Doris 组应走 _analysis，实际: {handler.table_id}"
        )

    def test_all_native_doris_group_support(self):
        """全原生 Doris 索引组：所有子索引均为原生 Doris → 分析开启，走默认路由"""
        group = self._build_all_native_doris_group()
        handler = self._build_uq_handler(group)
        self.assertTrue(handler.is_support_sql_and_grep)
        self.assertFalse(
            handler.table_id.endswith("_analysis"), f"全原生 Doris 组应走默认路由，实际: {handler.table_id}"
        )

    def test_mixed_group_not_supported(self):
        """混合索引组：部分 Doris + 部分 ES → 分析关闭"""
        group = self._build_mixed_group()
        handler = self._build_uq_handler(group)
        self.assertFalse(handler.is_support_sql_and_grep)

    # ==================================================================
    # 回归场景：索引组扩展（场景4-6）
    # ==================================================================

    def _build_legacy_doris_group_with_all_native_children(self) -> LogIndexSet:
        """场景2b：Legacy Doris 父组 + 全原生子项。
        期望：父组有 support_doris=True + doris_table_id，即使子项全原生也优先走 legacy _analysis。"""
        child_cc = CollectorConfig.objects.create(
            table_id="591_legacy_native_child",
            bk_biz_id=2,
            collector_config_name="legacy_native_child_cc",
            collector_scenario_id="log",
            category_id="other_rt",
            storage_cluster_type=DORIS_CLUSTER_TYPE,
        )
        child = LogIndexSet.objects.create(
            index_set_name="legacy_native_child",
            space_uid="bkcc__2",
            scenario_id=Scenario.LOG,
            collector_config_id=child_cc.collector_config_id,
            doris_table_id=None,
            support_doris=False,
        )
        child_cc.index_set_id = child.index_set_id
        child_cc.save(update_fields=["index_set_id"])
        LogIndexSetData.objects.create(
            index_set_id=child.index_set_id,
            result_table_id="591_legacy_native_child",
            scenario_id=Scenario.LOG,
            bk_biz_id=2,
            apply_status=LogIndexSetData.Status.NORMAL,
        )

        parent = LogIndexSet.objects.create(
            index_set_name="legacy_doris_with_native_children",
            space_uid="bkcc__2",
            scenario_id=Scenario.LOG,
            is_group=True,
            support_doris=True,
            doris_table_id="db.legacy_doris_table",
            collector_config_id=None,
        )
        LogIndexSetData.objects.create(
            index_set_id=parent.index_set_id,
            result_table_id=str(child.index_set_id),
            scenario_id=Scenario.LOG,
            bk_biz_id=2,
            type=IndexSetDataType.INDEX_SET.value,
        )
        return parent

    def _build_support_doris_no_table_group(self) -> LogIndexSet:
        """场景5：support_doris=True 但父组 doris_table_id 为空。无 legacy 能力，
        仅子项全原生 Doris 时才支持走默认路由。"""
        child_cc = CollectorConfig.objects.create(
            table_id="591_sdt_child",
            bk_biz_id=2,
            collector_config_name="sdt_child_cc",
            collector_scenario_id="log",
            category_id="other_rt",
            storage_cluster_type=DORIS_CLUSTER_TYPE,
        )
        child = LogIndexSet.objects.create(
            index_set_name="sdt_child",
            space_uid="bkcc__2",
            scenario_id=Scenario.LOG,
            collector_config_id=child_cc.collector_config_id,
            doris_table_id=None,
            support_doris=False,
        )
        child_cc.index_set_id = child.index_set_id
        child_cc.save(update_fields=["index_set_id"])
        LogIndexSetData.objects.create(
            index_set_id=child.index_set_id,
            result_table_id="591_sdt_child",
            scenario_id=Scenario.LOG,
            bk_biz_id=2,
            apply_status=LogIndexSetData.Status.NORMAL,
        )

        parent = LogIndexSet.objects.create(
            index_set_name="support_doris_no_table_group",
            space_uid="bkcc__2",
            scenario_id=Scenario.LOG,
            is_group=True,
            support_doris=True,
            doris_table_id=None,
            collector_config_id=None,
        )
        LogIndexSetData.objects.create(
            index_set_id=parent.index_set_id,
            result_table_id=str(child.index_set_id),
            scenario_id=Scenario.LOG,
            bk_biz_id=2,
            type=IndexSetDataType.INDEX_SET.value,
        )
        return parent

    def test_legacy_doris_with_all_native_children(self):
        """Legacy Doris 父组 + 全原生子项：仍优先查询父组 _analysis"""
        group = self._build_legacy_doris_group_with_all_native_children()
        handler = self._build_uq_handler(group)
        self.assertTrue(handler.is_support_sql_and_grep)
        self.assertTrue(
            handler.table_id.endswith("_analysis"),
            f"Legacy Doris 有父组表，子项全原生仍应走 _analysis，实际: {handler.table_id}",
        )

    def test_support_doris_no_table_all_native_children(self):
        """support_doris=True 但父组表为空 + 全原生子项：仅全原生时允许走默认路由"""
        group = self._build_support_doris_no_table_group()
        handler = self._build_uq_handler(group)
        # 父组没有 doris_table_id，不满足 legacy 条件；但子项全原生 Doris
        self.assertTrue(handler.is_support_sql_and_grep)
        self.assertFalse(
            handler.table_id.endswith("_analysis"),
            f"全原生 Doris 组（父组表为空）应走默认路由，实际: {handler.table_id}",
        )

    def _build_support_doris_no_table_mixed_children(self) -> LogIndexSet:
        """support_doris=True 但父组表为空 + 混合子项：关闭分析"""
        # 构造一个全原生子索引和一个 ES 子索引
        child1_cc = CollectorConfig.objects.create(
            table_id="591_sdt_mix_doris",
            bk_biz_id=2,
            collector_config_name="sdt_mix_doris_cc",
            collector_scenario_id="log",
            category_id="other_rt",
            storage_cluster_type=DORIS_CLUSTER_TYPE,
        )
        child1 = LogIndexSet.objects.create(
            index_set_name="sdt_mix_doris_child",
            space_uid="bkcc__2",
            scenario_id=Scenario.LOG,
            collector_config_id=child1_cc.collector_config_id,
            doris_table_id=None,
            support_doris=False,
        )
        child1_cc.index_set_id = child1.index_set_id
        child1_cc.save(update_fields=["index_set_id"])
        LogIndexSetData.objects.create(
            index_set_id=child1.index_set_id,
            result_table_id="591_sdt_mix_doris",
            scenario_id=Scenario.LOG,
            bk_biz_id=2,
            apply_status=LogIndexSetData.Status.NORMAL,
        )

        child2_cc = CollectorConfig.objects.create(
            table_id="591_sdt_mix_es",
            bk_biz_id=2,
            collector_config_name="sdt_mix_es_cc",
            collector_scenario_id="log",
            category_id="other_rt",
            storage_cluster_type=STORAGE_CLUSTER_TYPE,
        )
        child2 = LogIndexSet.objects.create(
            index_set_name="sdt_mix_es_child",
            space_uid="bkcc__2",
            scenario_id=Scenario.LOG,
            collector_config_id=child2_cc.collector_config_id,
            doris_table_id=None,
            support_doris=False,
        )
        child2_cc.index_set_id = child2.index_set_id
        child2_cc.save(update_fields=["index_set_id"])
        LogIndexSetData.objects.create(
            index_set_id=child2.index_set_id,
            result_table_id="591_sdt_mix_es",
            scenario_id=Scenario.LOG,
            bk_biz_id=2,
            apply_status=LogIndexSetData.Status.NORMAL,
        )

        parent = LogIndexSet.objects.create(
            index_set_name="support_doris_no_table_mixed",
            space_uid="bkcc__2",
            scenario_id=Scenario.LOG,
            is_group=True,
            support_doris=True,
            doris_table_id=None,
            collector_config_id=None,
        )
        LogIndexSetData.objects.create(
            index_set_id=parent.index_set_id,
            result_table_id=str(child1.index_set_id),
            scenario_id=Scenario.LOG,
            bk_biz_id=2,
            type=IndexSetDataType.INDEX_SET.value,
        )
        LogIndexSetData.objects.create(
            index_set_id=parent.index_set_id,
            result_table_id=str(child2.index_set_id),
            scenario_id=Scenario.LOG,
            bk_biz_id=2,
            type=IndexSetDataType.INDEX_SET.value,
        )
        return parent

    def test_support_doris_no_table_mixed_children_not_supported(self):
        """support_doris=True + 父组表为空 + 混合子项：分析关闭"""
        group = self._build_support_doris_no_table_mixed_children()
        self._assert_rejected(group)

    # ==================================================================
    # 回归场景：sort_fields 配置 + 缺少辅助排序字段
    # ==================================================================

    def _assert_default_sort_uses_sort_fields(self, index_set: LogIndexSet):
        """验证配置了 sort_fields 时，默认排序优先使用 sort_fields 而非 gseIndex/iterationIndex。"""
        handler = ChartHandler.get_instance(index_set_id=index_set.index_set_id, mode="sql")
        order_by_clause = handler.get_order_by_clause(
            index_set_id=index_set.index_set_id,
            sort_list=[],
            alias_mappings={},
        )
        self.assertTrue(order_by_clause.startswith(" ORDER BY"), f"应生成 ORDER BY，实际: {order_by_clause}")
        # 验证使用的是 sort_fields 中的自定义字段，而非默认的时间+辅助排序
        for field in index_set.sort_fields:
            self.assertIn(field, order_by_clause, f"默认排序应包含 sort_fields 配置的字段 {field}")
        # 不包含 gseIndex/iterationIndex 辅助排序
        self.assertNotIn("gseIndex", order_by_clause)
        self.assertNotIn("iterationIndex", order_by_clause)
        self.assertNotIn("gseindex", order_by_clause)
        self.assertNotIn("_iteration_idx", order_by_clause)

    def test_default_sort_with_sort_fields(self):
        """配置了 sort_fields 时：默认排序直接用 sort_fields，不追加辅助排序字段"""
        index_set = self._build_es_doris_index_set()
        # 配置自定义 sort_fields
        index_set.sort_fields = ["log", "serverIp"]
        index_set.save(update_fields=["sort_fields"])
        self._assert_default_sort_uses_sort_fields(index_set)

    def test_default_sort_es_doris_no_auxiliary_fields(self):
        """存量 ES+Doris 缺少 gseIndex/iterationIndex 字段时：回退 dtEventTimeStamp DESC，
        不会为不存在的字段生成 ORDER BY。"""
        index_set = self._build_es_doris_index_set()
        handler = ChartHandler.get_instance(index_set_id=index_set.index_set_id, mode="sql")
        order_by_clause = handler.get_order_by_clause(
            index_set_id=index_set.index_set_id,
            sort_list=[],
            alias_mappings={},
        )
        self.assertTrue(order_by_clause.startswith(" ORDER BY"))
        # 只包含 dtEventTimeStamp，不包含 gseIndex/iterationIndex
        self.assertIn("dtEventTimeStamp", order_by_clause)
        self.assertNotIn("gseIndex", order_by_clause)
        self.assertNotIn("iterationIndex", order_by_clause)

    # ==================================================================
    # 回归场景：导出请求在构造流式响应前完成校验
    # ==================================================================

    def test_export_rejected_for_plain_es(self):
        """普通 ES 的导出请求：is_support_sql_and_grep=False 验证。"""
        index_set = self._build_plain_es_index_set()
        handler = self._build_uq_handler(index_set)
        self.assertFalse(handler.is_support_sql_and_grep)
        # 校验在 View 层处理，generator 构造应不抛
        gen = handler.export_chart_data()
        self.assertTrue(hasattr(gen, "__next__"), "export_chart_data 应返回生成器")

    # ==================================================================
    # 回归场景：Grep 分页只使用实际路由逐表确认的字段
    # ==================================================================

    @staticmethod
    def _set_route_snapshot(index_set, fields, **overrides):
        snapshot = {
            "route_data_label": LogIndexSet.get_analysis_data_label(index_set.index_set_id),
            "route_signature": index_set.get_grep_route_signature(),
            "table_ids_hash": LogIndexSet._stable_sha256([]),
            "table_count": 1,
            "time_field": "dtEventTimeStamp",
            "fields": fields,
        }
        snapshot.update(overrides)
        base_snapshot = dict(index_set.fields_snapshot) if isinstance(index_set.fields_snapshot, dict) else {}
        base_snapshot[LogIndexSet.GREP_ROUTE_FIELDS_SNAPSHOT_KEY] = snapshot
        index_set.fields_snapshot = base_snapshot
        index_set.save(update_fields=["fields_snapshot"])

    def test_grep_pagination_sql_excludes_es_only_fields(self):
        """ES 默认快照有字段但分析表缺失时，分页 SQL 不追加这些字段。"""
        es_fields = [
            {"field_name": "dtEventTimeStamp", "field_type": "date", "es_doc_values": True},
            {"field_name": "serverIp", "field_type": "keyword", "es_doc_values": True},
            {"field_name": "path", "field_type": "keyword", "es_doc_values": True},
        ]
        index_set = self._build_grep_snapshot_index_set(
            {"time_field": "dtEventTimeStamp", "fields": es_fields},
            name="grep_es_only_fields",
        )
        route_fields = [
            {"field_name": "dtEventTimeStamp", "field_type": "date", "es_doc_values": True},
            {"field_name": "gseIndex", "field_type": "long", "es_doc_values": True},
            {"field_name": "iterationIndex", "field_type": "integer", "es_doc_values": True},
        ]
        self._set_route_snapshot(index_set, route_fields)
        handler = ChartHandler.get_instance(index_set_id=index_set.index_set_id, mode="sql")

        sql = handler.generate_grep_query_sql(self._grep_params(index_set))

        self.assertEqual(
            sql,
            "SELECT * WHERE log LIKE '%error%' ORDER BY level ASC, dtEventTimeStamp DESC, "
            "gseIndex DESC, iterationIndex DESC LIMIT 100 OFFSET 0",
        )

    def test_grep_pagination_sql_route_signature_mismatch_does_not_append(self):
        """快照签名与当前内存配置不一致时不追加任何次级字段。"""
        index_set = self._build_grep_snapshot_index_set(self._grep_fields_snapshot(), name="grep_bad_signature")
        self._set_route_snapshot(index_set, self._grep_fields_snapshot()["fields"], route_signature="invalid")
        handler = ChartHandler.get_instance(index_set_id=index_set.index_set_id, mode="sql")

        sql = handler.generate_grep_query_sql(self._grep_params(index_set))

        self.assertEqual(sql, "SELECT * WHERE log LIKE '%error%' ORDER BY level ASC LIMIT 100 OFFSET 0")

    def test_grep_pagination_sql_container_id_candidate(self):
        """容器日志在目标路由确认可排序时追加 container_id，且位于路径字段之后。"""
        fields = [
            {"field_name": "dtEventTimeStamp", "field_type": "date", "es_doc_values": True},
            {"field_name": "gseindex", "field_type": "long", "es_doc_values": True},
            {"field_name": "_iteration_idx", "field_type": "integer", "es_doc_values": True},
            {"field_name": "logfile", "field_type": "keyword", "es_doc_values": True},
            {"field_name": "container_id", "field_type": "keyword", "es_doc_values": True},
        ]
        index_set = self._build_grep_snapshot_index_set(None, name="grep_container_fields")
        self._set_route_snapshot(index_set, fields)
        handler = ChartHandler.get_instance(index_set_id=index_set.index_set_id, mode="sql")

        sql = handler.generate_grep_query_sql(self._grep_params(index_set))

        self.assertEqual(
            sql,
            "SELECT * WHERE log LIKE '%error%' ORDER BY level ASC, dtEventTimeStamp DESC, "
            "gseindex DESC, _iteration_idx DESC, logfile DESC, container_id DESC LIMIT 100 OFFSET 0",
        )

    def test_grep_pagination_sql_without_order_fields_keeps_pagination(self):
        """路由不一致兜底只关闭次级排序字段，保留 LIMIT/OFFSET。"""
        index_set = self._build_grep_snapshot_index_set(self._grep_fields_snapshot(), name="grep_no_order_fields")
        handler = ChartHandler.get_instance(index_set_id=index_set.index_set_id, mode="sql")

        sql = handler.generate_grep_query_sql(
            self._grep_params(index_set),
            include_pagination_order_fields=False,
        )

        self.assertEqual(sql, "SELECT * WHERE log LIKE '%error%' ORDER BY level ASC LIMIT 100 OFFSET 0")

    def test_light_field_enum_matches_full_mode_table_ids(self):
        """轻量枚举与完整模式的 table_id 集合一致，且不触发集群解析。"""
        from apps.log_search.handlers.index_set import BaseIndexSetHandler

        index_set = self._build_es_doris_index_set()
        full = BaseIndexSetHandler.get_index_set_table_info_list(index_set, is_analysis=True)
        with patch(
            "apps.log_search.handlers.index_set.DorisClusterHandler.get_cluster_id",
            side_effect=AssertionError("轻量枚举不应查询 Doris 集群"),
        ) as mock_get_cluster_id:
            light = BaseIndexSetHandler.get_index_set_table_info_list(index_set, is_analysis=True, for_field_enum=True)

        self.assertEqual({info["table_id"] for info in full}, {info["table_id"] for info in light})
        self.assertEqual(len(full), len(light))
        mock_get_cluster_id.assert_not_called()


class TestPlatformIndexListAndRouter(TestCase):
    """平台级索引集：列表入口、query_router_config、检索 bk_biz_id。"""

    OWNER_SPACE = "bkcc__2"
    TARGET_SPACE = "bkcc__7"
    OTHER_SPACE = "bkcc__8"
    PLATFORM_VISIBILITY = {"type": "multi_biz", "bk_biz_ids": [7]}
    PLATFORM_FILTER = {"field": "app_code", "value_ref": "space_id"}

    def setUp(self):
        cache_patcher = patch("apps.log_search.models.cache.get", return_value=None)
        cache_patcher.start()
        self.addCleanup(cache_patcher.stop)
        group_sync = patch("apps.log_clustering.tasks.group.sync_group_routes.delay")
        self.sync_group_routes = group_sync.start()
        self.addCleanup(group_sync.stop)
        space_detail = MagicMock()
        space_detail.space_type_id = "bkcc"
        space_detail.extend = {}
        space_detail_patcher = patch(
            "apps.log_search.handlers.index_set.SpaceApi.get_space_detail", return_value=space_detail
        )
        space_detail_patcher.start()
        self.addCleanup(space_detail_patcher.stop)
        batch_space_detail_patcher = patch(
            "bkm_space.api.SpaceApi.batch_get_space_detail",
            side_effect=lambda space_uids: dict.fromkeys(space_uids, space_detail),
        )
        batch_space_detail_patcher.start()
        self.addCleanup(batch_space_detail_patcher.stop)

    def _create_index_set(self, space_uid, **extra):
        result_table_id = extra.pop("result_table_id", None)
        params = {
            "index_set_name": extra.pop("index_set_name", f"idx_{space_uid}"),
            "space_uid": space_uid,
            "scenario_id": Scenario.LOG,
            "is_active": True,
        }
        params.update(extra)
        index_set = LogIndexSet.objects.create(**params)
        LogIndexSetData.objects.create(
            index_set_id=index_set.index_set_id,
            result_table_id=result_table_id or f"rt_{index_set.index_set_id}",
            scenario_id=Scenario.LOG,
            bk_biz_id=2,
            apply_status=LogIndexSetData.Status.NORMAL,
        )
        return index_set

    @patch("bkm_space.api.SpaceApi.get_related_space", return_value=None)
    def test_false_flag_ignores_dirty_visibility(self, _mock_related):
        dirty = self._create_index_set(
            self.OWNER_SPACE,
            index_set_name="dirty",
            is_platform_index=False,
            platform_index_visibility=self.PLATFORM_VISIBILITY,
            platform_index_filter=self.PLATFORM_FILTER,
        )
        result = LogIndexSet.get_index_set(space_uids=[self.TARGET_SPACE], current_space_uid=self.TARGET_SPACE)
        self.assertNotIn(dirty.index_set_id, [item["index_set_id"] for item in result])
        self.assertIsNone(BaseIndexSetHandler.build_query_router_config_option(dirty))

    @patch("bkm_space.api.SpaceApi.get_related_space", return_value=None)
    def test_true_multi_biz_hit_and_miss(self, _mock_related):
        platform = self._create_index_set(
            self.OWNER_SPACE,
            index_set_name="platform",
            is_platform_index=True,
            platform_index_visibility=self.PLATFORM_VISIBILITY,
            platform_index_filter=self.PLATFORM_FILTER,
        )
        hit = LogIndexSet.get_index_set(space_uids=[self.TARGET_SPACE], current_space_uid=self.TARGET_SPACE)
        hit_ids = [item["index_set_id"] for item in hit]
        self.assertIn(platform.index_set_id, hit_ids)
        item = next(x for x in hit if x["index_set_id"] == platform.index_set_id)
        self.assertEqual(item["space_uid"], self.TARGET_SPACE)
        self.assertEqual(item["bk_biz_id"], 7)
        self.assertEqual(item["platform_index_owner_space_uid"], self.OWNER_SPACE)

        miss = LogIndexSet.get_index_set(space_uids=[self.OTHER_SPACE], current_space_uid=self.OTHER_SPACE)
        self.assertNotIn(platform.index_set_id, [x["index_set_id"] for x in miss])

        owner = LogIndexSet.get_index_set(space_uids=[self.OWNER_SPACE], current_space_uid=self.OWNER_SPACE)
        owner_item = next(x for x in owner if x["index_set_id"] == platform.index_set_id)
        self.assertEqual(owner_item["space_uid"], self.OWNER_SPACE)
        self.assertNotIn("platform_index_owner_space_uid", owner_item)

    @patch("bkm_space.api.SpaceApi.get_related_space")
    def test_bksaas_hits_via_related_bkcc_biz(self, mock_related):
        mock_related.return_value = MagicMock(bk_biz_id=7)
        platform = self._create_index_set(
            self.OWNER_SPACE,
            index_set_name="paas_platform",
            is_platform_index=True,
            platform_index_visibility=self.PLATFORM_VISIBILITY,
            platform_index_filter=self.PLATFORM_FILTER,
        )
        target_space = "bksaas__myapp"
        result = LogIndexSet.get_index_set(space_uids=[target_space], current_space_uid=target_space)
        self.assertIn(platform.index_set_id, [item["index_set_id"] for item in result])

    @patch("bkm_space.api.SpaceApi.get_related_space", return_value=None)
    def test_space_type_only_matches_current_space(self, _mock_related):
        platform = self._create_index_set(
            self.OWNER_SPACE,
            index_set_name="bksaas_only",
            is_platform_index=True,
            platform_index_visibility={"type": "biz_attr", "bk_biz_labels": {"space_type": ["bksaas"]}},
            platform_index_filter=self.PLATFORM_FILTER,
        )
        related_space = "bksaas__myapp"

        # 当前空间是 BKCC 时，关联的 bksaas 空间不能放大 SPACE_TYPE 可见范围
        miss = LogIndexSet.get_index_set(
            space_uids=[self.TARGET_SPACE, related_space], current_space_uid=self.TARGET_SPACE
        )
        self.assertNotIn(platform.index_set_id, [item["index_set_id"] for item in miss])

        hit = LogIndexSet.get_index_set(space_uids=[related_space], current_space_uid=related_space)
        self.assertIn(platform.index_set_id, [item["index_set_id"] for item in hit])

    def test_empty_biz_attr_values_are_not_visible(self):
        context = {"bk_biz_ids": {"7"}, "current_space_type": "bkcc", "cmdb_biz_ids": {7}}
        visibility = {"type": "biz_attr", "bk_biz_labels": {"env": []}}
        self.assertFalse(LogIndexSet.is_platform_index_visible(visibility, context))

    def test_multiple_biz_attr_keys_require_all_of_them(self):
        """每条 BizProperty 只有一个 biz_property_id，多个属性 key 必须按业务取交集而不是 AND 同一行。"""
        context = {"bk_biz_ids": {"7"}, "current_space_type": "bkcc", "cmdb_biz_ids": {7}}
        visibility = {"type": "biz_attr", "bk_biz_labels": {"environment": ["prod"], "region": ["apac"]}}

        BizProperty.objects.create(bk_biz_id=7, biz_property_id="environment", biz_property_value="prod")
        BizProperty.objects.create(bk_biz_id=7, biz_property_id="region", biz_property_value="apac")
        self.assertTrue(LogIndexSet.is_platform_index_visible(visibility, context))

        # 同 key 多取值之间是「或」
        multi_value = {"type": "biz_attr", "bk_biz_labels": {"environment": ["prod", "gray"], "region": ["apac"]}}
        self.assertTrue(LogIndexSet.is_platform_index_visible(multi_value, context))

        # 缺少任一属性就不可见，不能因为命中了另一个 key 就放行
        BizProperty.objects.filter(bk_biz_id=7, biz_property_id="region").delete()
        self.assertFalse(LogIndexSet.is_platform_index_visible(visibility, context))

    def test_multiple_biz_attr_keys_reject_partial_match_across_biz(self):
        """两个 key 分别由不同业务命中时不能算命中，交集必须落在同一个业务上。"""
        context = {"bk_biz_ids": {"7", "8"}, "current_space_type": "bkcc", "cmdb_biz_ids": {7, 8}}
        visibility = {"type": "biz_attr", "bk_biz_labels": {"environment": ["prod"], "region": ["apac"]}}

        BizProperty.objects.create(bk_biz_id=7, biz_property_id="environment", biz_property_value="prod")
        BizProperty.objects.create(bk_biz_id=8, biz_property_id="region", biz_property_value="apac")
        self.assertFalse(LogIndexSet.is_platform_index_visible(visibility, context))

        BizProperty.objects.create(bk_biz_id=7, biz_property_id="region", biz_property_value="apac")
        self.assertTrue(LogIndexSet.is_platform_index_visible(visibility, context))

    @patch("bkm_space.api.SpaceApi.get_related_space", return_value=None)
    def test_cross_space_scroll_falls_back_to_unify_query(self, _mock_related):
        """scroll 是 ESQuery 独有能力，跨空间时退回普通 UnifyQuery 检索而不是报错。"""
        from apps.log_search.views.search_views import _apply_index_set_search_bk_biz_id

        platform = LogIndexSet(
            is_platform_index=True,
            space_uid=self.OWNER_SPACE,
            platform_index_visibility=self.PLATFORM_VISIBILITY,
        )
        data = {"bk_biz_id": 7, "is_scroll_search": True}
        _apply_index_set_search_bk_biz_id(platform, data)
        self.assertEqual(data["bk_biz_id"], 7)
        self.assertFalse(data["is_scroll_search"])

        # 非 scroll 的跨空间检索照常放行
        plain_data = {"bk_biz_id": 7, "is_scroll_search": False}
        _apply_index_set_search_bk_biz_id(platform, plain_data)
        self.assertEqual(plain_data["bk_biz_id"], 7)

        # 归属空间不加过滤，走哪条链路都是全量，scroll 保持可用
        owner_data = {"bk_biz_id": 2, "is_scroll_search": True}
        _apply_index_set_search_bk_biz_id(platform, owner_data)
        self.assertEqual(owner_data["bk_biz_id"], 2)
        self.assertTrue(owner_data["is_scroll_search"])

        # 普通索引集的 scroll 不受影响
        plain_index_set = LogIndexSet(is_platform_index=False, space_uid=self.OWNER_SPACE)
        plain_index_set_data = {"is_scroll_search": True}
        _apply_index_set_search_bk_biz_id(plain_index_set, plain_index_set_data)
        self.assertTrue(plain_index_set_data["is_scroll_search"])

    def test_query_router_config_option_reads_effective_index_set(self):
        platform_group = LogIndexSet.objects.create(
            index_set_name="group",
            space_uid=self.OWNER_SPACE,
            scenario_id=Scenario.LOG,
            is_platform_index=True,
            is_group=True,
            platform_index_visibility=self.PLATFORM_VISIBILITY,
            platform_index_filter=self.PLATFORM_FILTER,
        )
        child = LogIndexSet.objects.create(
            index_set_name="child",
            space_uid=self.OWNER_SPACE,
            scenario_id=Scenario.LOG,
            is_platform_index=False,
        )
        option = BaseIndexSetHandler.build_query_router_config_option(platform_group)
        self.assertIsNotNone(option)
        self.assertEqual(option["name"], "query_router_config")
        self.assertIn("app_code", option["value"])

        self.assertIsNone(BaseIndexSetHandler.build_query_router_config_option(child))
        # 组场景必须以组（table_id 主体）为准，不能被子索引集带着走
        LogIndexSetData.objects.create(
            index_set_id=child.index_set_id,
            result_table_id="591_child",
            scenario_id=Scenario.ES,
            bk_biz_id=2,
            apply_status=LogIndexSetData.Status.NORMAL,
        )
        table_infos = BaseIndexSetHandler.get_index_set_table_info_list(
            index_set=child, parent_index_set=platform_group
        )
        option_names = [opt["name"] for item in table_infos for opt in item.get("options") or []]
        self.assertIn("query_router_config", option_names)

        platform_child = LogIndexSet.objects.create(
            index_set_name="platform_child",
            space_uid=self.OWNER_SPACE,
            scenario_id=Scenario.LOG,
            is_platform_index=True,
            platform_index_visibility=self.PLATFORM_VISIBILITY,
            platform_index_filter=self.PLATFORM_FILTER,
        )
        plain_group = LogIndexSet.objects.create(
            index_set_name="plain_group",
            space_uid=self.OWNER_SPACE,
            scenario_id=Scenario.LOG,
            is_platform_index=False,
            is_group=True,
        )
        LogIndexSetData.objects.create(
            index_set_id=platform_child.index_set_id,
            result_table_id="591_platform_child",
            scenario_id=Scenario.ES,
            bk_biz_id=2,
            apply_status=LogIndexSetData.Status.NORMAL,
        )
        child_as_member = BaseIndexSetHandler.get_index_set_table_info_list(
            index_set=platform_child, parent_index_set=plain_group
        )
        option_names = [opt["name"] for item in child_as_member for opt in item.get("options") or []]
        self.assertNotIn("query_router_config", option_names)

    def _index_set_with_rt(self, **extra):
        index_set = LogIndexSet.objects.create(
            index_set_name=extra.pop("index_set_name", "router_sync"),
            space_uid=extra.pop("space_uid", self.OWNER_SPACE),
            scenario_id=Scenario.ES,
            **extra,
        )
        LogIndexSetData.objects.create(
            index_set_id=index_set.index_set_id,
            result_table_id=f"rt_{index_set.index_set_id}",
            scenario_id=Scenario.ES,
            bk_biz_id=2,
            apply_status=LogIndexSetData.Status.NORMAL,
        )
        return index_set

    def test_platform_router_sync_failure_raises(self):
        """跨空间隔离全靠 query_router_config，下发失败必须抛出，不能静默放行已开放的入口。"""
        from apps.log_search.exceptions import PlatformIndexRouterSyncException

        platform = self._index_set_with_rt(
            index_set_name="router_platform",
            is_platform_index=True,
            platform_index_visibility=self.PLATFORM_VISIBILITY,
            platform_index_filter=self.PLATFORM_FILTER,
        )
        with patch(
            "apps.log_search.handlers.index_set.TransferApi.bulk_create_or_update_log_router",
            side_effect=Exception("metadata unavailable"),
        ):
            with self.assertRaises(PlatformIndexRouterSyncException):
                BaseIndexSetHandler.sync_router(platform)

    def test_plain_index_set_router_sync_failure_stays_silent(self):
        """普通索引集没有跨空间入口，保持原有「记日志并继续」的行为，避免 metadata 抖动打挂全部更新。"""
        plain = self._index_set_with_rt(index_set_name="router_plain", is_platform_index=False)
        with patch(
            "apps.log_search.handlers.index_set.TransferApi.bulk_create_or_update_log_router",
            side_effect=Exception("metadata unavailable"),
        ):
            BaseIndexSetHandler.sync_router(plain)

    def test_platform_router_sync_failure_during_build_also_raises(self):
        """失败发生在组装阶段（进不到并发写入）时同样要抛出。"""
        from apps.log_search.exceptions import PlatformIndexRouterSyncException

        platform = self._index_set_with_rt(
            index_set_name="router_platform_build",
            is_platform_index=True,
            platform_index_visibility=self.PLATFORM_VISIBILITY,
            platform_index_filter=self.PLATFORM_FILTER,
        )
        with patch.object(BaseIndexSetHandler, "get_index_set_table_info_list", side_effect=Exception("build failed")):
            with self.assertRaises(PlatformIndexRouterSyncException):
                BaseIndexSetHandler.sync_router(platform)

    def test_platform_router_sync_success_does_not_raise(self):
        platform = self._index_set_with_rt(
            index_set_name="router_platform_ok",
            is_platform_index=True,
            platform_index_visibility=self.PLATFORM_VISIBILITY,
            platform_index_filter=self.PLATFORM_FILTER,
        )
        with patch(
            "apps.log_search.handlers.index_set.TransferApi.bulk_create_or_update_log_router", return_value={}
        ) as mock_router:
            BaseIndexSetHandler.sync_router(platform)
        self.assertTrue(mock_router.called)

    def test_delete_index_set_cleans_log_routers(self):
        """删除索引集并在事务提交后联动清理默认、分析、聚类、Pattern 四类 Metadata 路由。"""
        index_set = self._index_set_with_rt(index_set_name="router_delete_clean")
        index_set_id = index_set.index_set_id
        space_type, space_id = self.OWNER_SPACE.split("__", 1)

        with patch(
            "apps.log_search.handlers.index_set.TransferApi.clean_log_router", return_value={}
        ) as mock_clean_router:
            with self.captureOnCommitCallbacks(execute=True):
                handler = BaseIndexSetHandler(
                    index_set_name=index_set.index_set_name,
                    space_uid=index_set.space_uid,
                    storage_cluster_id=index_set.storage_cluster_id,
                    view_roles=index_set.view_roles,
                    action="delete",
                )
                handler.delete_index_set(index_set)

        expected_calls = [
            (
                {
                    "data_label": f"bklog_index_set_{index_set_id}",
                    "space_type": space_type,
                    "space_id": space_id,
                },
            ),
            (
                {
                    "data_label": f"bklog_index_set_{index_set_id}_analysis",
                    "space_type": space_type,
                    "space_id": space_id,
                },
            ),
            (
                {
                    "data_label": f"bklog_index_set_{index_set_id}_clustered",
                    "space_type": space_type,
                    "space_id": space_id,
                },
            ),
            (
                {
                    "data_label": f"bklog_index_set_{index_set_id}_pattern",
                    "space_type": space_type,
                    "space_id": space_id,
                },
            ),
        ]
        self.assertCountEqual([c.args for c in mock_clean_router.call_args_list], expected_calls)
        self.assertFalse(LogIndexSet.objects.filter(index_set_id=index_set_id).exists())

    def test_delete_index_set_rollback_does_not_clean_log_routers(self):
        """外层事务回滚时不应触发远端 Metadata 路由清理，避免恢复的索引集丢失路由。"""
        index_set = self._index_set_with_rt(index_set_name="router_delete_rollback")
        index_set_id = index_set.index_set_id

        with patch(
            "apps.log_search.handlers.index_set.TransferApi.clean_log_router", return_value={}
        ) as mock_clean_router:
            with self.captureOnCommitCallbacks(execute=True):
                with self.assertRaises(RuntimeError):
                    with transaction.atomic():
                        handler = BaseIndexSetHandler(
                            index_set_name=index_set.index_set_name,
                            space_uid=index_set.space_uid,
                            storage_cluster_id=index_set.storage_cluster_id,
                            view_roles=index_set.view_roles,
                            action="delete",
                        )
                        handler.delete_index_set(index_set)
                        raise RuntimeError("simulate downstream failure")

        mock_clean_router.assert_not_called()
        self.assertTrue(LogIndexSet.objects.filter(index_set_id=index_set_id).exists())

    def test_delete_index_set_clean_router_failure_does_not_block_delete(self):
        """清理路由调用失败时记录异常日志但不阻塞索引集删除，且依次尝试全部四类路由。"""
        index_set = self._index_set_with_rt(index_set_name="router_delete_clean_fail")
        index_set_id = index_set.index_set_id

        with patch(
            "apps.log_search.handlers.index_set.TransferApi.clean_log_router",
            side_effect=Exception("metadata unavailable"),
        ) as mock_clean_router:
            with self.captureOnCommitCallbacks(execute=True):
                handler = BaseIndexSetHandler(
                    index_set_name=index_set.index_set_name,
                    space_uid=index_set.space_uid,
                    storage_cluster_id=index_set.storage_cluster_id,
                    view_roles=index_set.view_roles,
                    action="delete",
                )
                handler.delete_index_set(index_set)

        self.assertEqual(mock_clean_router.call_count, 4)
        self.assertFalse(LogIndexSet.objects.filter(index_set_id=index_set_id).exists())

    def test_sync_router_cleans_when_all_tables_removed(self):
        """索引组或索引集清空全部子表后，sync_router 应触发 clean_log_router 清理全部残留路由。"""
        empty_group = LogIndexSet.objects.create(
            index_set_name="router_empty_group",
            space_uid=self.OWNER_SPACE,
            scenario_id=Scenario.ES,
            is_group=True,
        )
        self.sync_group_routes.side_effect = sync_group_clustering_routes
        space_type, space_id = self.OWNER_SPACE.split("__", 1)

        with (
            patch(
                "apps.log_search.handlers.index_set.TransferApi.bulk_create_or_update_log_router", return_value={}
            ) as mock_bulk_router,
            patch(
                "apps.log_search.handlers.index_set.TransferApi.clean_log_router", return_value={}
            ) as mock_clean_router,
        ):
            with self.captureOnCommitCallbacks(execute=True):
                BaseIndexSetHandler.sync_router(empty_group)

        mock_bulk_router.assert_not_called()
        self.assertCountEqual(
            [c.args for c in mock_clean_router.call_args_list],
            [
                (
                    {
                        "data_label": f"bklog_index_set_{empty_group.index_set_id}",
                        "space_type": space_type,
                        "space_id": space_id,
                    },
                ),
                (
                    {
                        "data_label": f"bklog_index_set_{empty_group.index_set_id}_analysis",
                        "space_type": space_type,
                        "space_id": space_id,
                    },
                ),
                (
                    {
                        "data_label": f"bklog_index_set_{empty_group.index_set_id}_clustered",
                        "space_type": space_type,
                        "space_id": space_id,
                    },
                ),
                (
                    {
                        "data_label": f"bklog_index_set_{empty_group.index_set_id}_pattern",
                        "space_type": space_type,
                        "space_id": space_id,
                    },
                ),
            ],
        )

    def test_sync_router_mixed_group_cleans_only_empty_analysis(self):
        """混合索引组移除 Doris 子表后仅剩 ES 子表：保留默认路由并单独清理已为空的 _analysis 路由。"""
        es_only_child = self._index_set_with_rt(index_set_name="router_es_only_child")
        group = LogIndexSet.objects.create(
            index_set_name="router_mixed_group",
            space_uid=self.OWNER_SPACE,
            scenario_id=Scenario.ES,
            is_group=True,
        )
        LogIndexSetData.objects.create(
            index_set_id=group.index_set_id,
            result_table_id=str(es_only_child.index_set_id),
            scenario_id=Scenario.ES,
            bk_biz_id=2,
            type=IndexSetDataType.INDEX_SET.value,
            apply_status=LogIndexSetData.Status.NORMAL,
        )
        space_type, space_id = self.OWNER_SPACE.split("__", 1)

        with (
            patch(
                "apps.log_search.handlers.index_set.TransferApi.bulk_create_or_update_log_router", return_value={}
            ) as mock_bulk_router,
            patch(
                "apps.log_search.handlers.index_set.TransferApi.clean_log_router", return_value={}
            ) as mock_clean_router,
        ):
            with self.captureOnCommitCallbacks(execute=True):
                BaseIndexSetHandler.sync_router(group)

        mock_bulk_router.assert_called_once()
        self.assertEqual(
            mock_bulk_router.call_args.args[0]["data_label"],
            f"bklog_index_set_{group.index_set_id}",
        )
        self.assertEqual(
            [c.args for c in mock_clean_router.call_args_list],
            [
                (
                    {
                        "data_label": f"bklog_index_set_{group.index_set_id}_analysis",
                        "space_type": space_type,
                        "space_id": space_id,
                    },
                )
            ],
        )

    def test_delete_index_group_cleans_only_group_routers(self):
        """直接删除非空索引组：事务提交后只清理组路由，保留子索引集及其路由。"""
        child = self._index_set_with_rt(index_set_name="router_group_child")
        group = LogIndexSet.objects.create(
            index_set_name="router_direct_delete_group",
            space_uid=self.OWNER_SPACE,
            scenario_id=Scenario.ES,
            is_group=True,
        )
        LogIndexSetData.objects.create(
            index_set_id=group.index_set_id,
            result_table_id=str(child.index_set_id),
            scenario_id=Scenario.ES,
            bk_biz_id=2,
            type=IndexSetDataType.INDEX_SET.value,
            apply_status=LogIndexSetData.Status.NORMAL,
        )
        self.sync_group_routes.side_effect = sync_group_clustering_routes
        space_type, space_id = self.OWNER_SPACE.split("__", 1)

        with patch(
            "apps.log_search.handlers.index_set.TransferApi.clean_log_router", return_value={}
        ) as mock_clean_router:
            with self.captureOnCommitCallbacks(execute=True):
                IndexGroupHandler(index_set_id=group.index_set_id).delete_index_group()

        self.assertCountEqual(
            [c.args for c in mock_clean_router.call_args_list],
            [
                (
                    {
                        "data_label": f"bklog_index_set_{group.index_set_id}",
                        "space_type": space_type,
                        "space_id": space_id,
                    },
                ),
                (
                    {
                        "data_label": f"bklog_index_set_{group.index_set_id}_analysis",
                        "space_type": space_type,
                        "space_id": space_id,
                    },
                ),
                (
                    {
                        "data_label": f"bklog_index_set_{group.index_set_id}_clustered",
                        "space_type": space_type,
                        "space_id": space_id,
                    },
                ),
                (
                    {
                        "data_label": f"bklog_index_set_{group.index_set_id}_pattern",
                        "space_type": space_type,
                        "space_id": space_id,
                    },
                ),
            ],
        )
        self.assertFalse(LogIndexSet.objects.filter(index_set_id=group.index_set_id).exists())
        self.assertTrue(LogIndexSet.objects.filter(index_set_id=child.index_set_id).exists())

    def test_delete_stopped_child_index_set_cleans_emptied_parent_group(self):
        """采集项先停用（is_active=False）再删除且为父组唯一成员：提交后应同时清理子索引集与父组路由。"""
        child = self._index_set_with_rt(index_set_name="router_stopped_sole_child", is_active=False)
        group = LogIndexSet.objects.create(
            index_set_name="router_emptied_parent_group",
            space_uid=self.OWNER_SPACE,
            scenario_id=Scenario.ES,
            is_group=True,
        )
        LogIndexSetData.objects.create(
            index_set_id=group.index_set_id,
            result_table_id=str(child.index_set_id),
            scenario_id=Scenario.ES,
            bk_biz_id=2,
            type=IndexSetDataType.INDEX_SET.value,
            apply_status=LogIndexSetData.Status.NORMAL,
        )

        self.sync_group_routes.side_effect = sync_group_clustering_routes
        with patch(
            "apps.log_search.handlers.index_set.TransferApi.clean_log_router", return_value={}
        ) as mock_clean_router:
            with self.captureOnCommitCallbacks(execute=True):
                handler = BaseIndexSetHandler(
                    index_set_name=child.index_set_name,
                    space_uid=child.space_uid,
                    storage_cluster_id=child.storage_cluster_id,
                    view_roles=child.view_roles,
                    action="delete",
                )
                handler.delete_index_set(child)

        cleaned_labels = [c.args[0]["data_label"] for c in mock_clean_router.call_args_list]
        self.assertEqual(
            set(cleaned_labels),
            {
                f"bklog_index_set_{child.index_set_id}",
                f"bklog_index_set_{child.index_set_id}_analysis",
                f"bklog_index_set_{child.index_set_id}_clustered",
                f"bklog_index_set_{child.index_set_id}_pattern",
                f"bklog_index_set_{group.index_set_id}",
                f"bklog_index_set_{group.index_set_id}_analysis",
                f"bklog_index_set_{group.index_set_id}_clustered",
                f"bklog_index_set_{group.index_set_id}_pattern",
            },
        )
        self.assertEqual(len(cleaned_labels), 8)

    def test_delete_stopped_child_index_set_syncs_parent_group_with_remaining_member(self):
        """父组有 A、B 两成员，A 先停用再删除：提交后清理 A 路由，且父组仅同步剩余成员 B。"""
        child_a = self._index_set_with_rt(index_set_name="router_stopped_child_a", is_active=False)
        child_b = self._index_set_with_rt(index_set_name="router_remaining_child_b", is_active=True)
        group = LogIndexSet.objects.create(
            index_set_name="router_two_member_parent_group",
            space_uid=self.OWNER_SPACE,
            scenario_id=Scenario.ES,
            is_group=True,
        )
        for child in (child_a, child_b):
            LogIndexSetData.objects.create(
                index_set_id=group.index_set_id,
                result_table_id=str(child.index_set_id),
                scenario_id=Scenario.ES,
                bk_biz_id=2,
                type=IndexSetDataType.INDEX_SET.value,
                apply_status=LogIndexSetData.Status.NORMAL,
            )

        with (
            patch(
                "apps.log_search.handlers.index_set.TransferApi.bulk_create_or_update_log_router", return_value={}
            ) as mock_bulk_router,
            patch(
                "apps.log_search.handlers.index_set.TransferApi.clean_log_router", return_value={}
            ) as mock_clean_router,
        ):
            with self.captureOnCommitCallbacks(execute=True):
                handler = BaseIndexSetHandler(
                    index_set_name=child_a.index_set_name,
                    space_uid=child_a.space_uid,
                    storage_cluster_id=child_a.storage_cluster_id,
                    view_roles=child_a.view_roles,
                    action="delete",
                )
                handler.delete_index_set(child_a)

        mock_bulk_router.assert_called_once()
        bulk_params = mock_bulk_router.call_args.args[0]
        self.assertEqual(bulk_params["data_label"], f"bklog_index_set_{group.index_set_id}")
        synced_table_ids = [item["table_id"] for item in bulk_params["table_info"]]
        self.assertEqual(
            synced_table_ids,
            [BaseIndexSetHandler.get_rt_id(group.index_set_id, f"rt_{child_b.index_set_id}")],
        )

        cleaned_labels = [c.args[0]["data_label"] for c in mock_clean_router.call_args_list]
        self.assertEqual(
            set(cleaned_labels),
            {
                f"bklog_index_set_{child_a.index_set_id}",
                f"bklog_index_set_{child_a.index_set_id}_analysis",
                f"bklog_index_set_{child_a.index_set_id}_clustered",
                f"bklog_index_set_{child_a.index_set_id}_pattern",
                f"bklog_index_set_{group.index_set_id}_analysis",
            },
        )
        self.assertEqual(len(cleaned_labels), 5)

    def test_delete_child_from_multi_member_group_rollback_does_not_sync_parent(self):
        """父组含 A、B 时，事务内删除 A 后回滚：不下发只含 B 的批量更新，也不调用清理接口。"""
        child_a = self._index_set_with_rt(index_set_name="router_rollback_child_a", is_active=True)
        child_b = self._index_set_with_rt(index_set_name="router_rollback_child_b", is_active=True)
        group = LogIndexSet.objects.create(
            index_set_name="router_rollback_parent_group",
            space_uid=self.OWNER_SPACE,
            scenario_id=Scenario.ES,
            is_group=True,
        )
        for child in (child_a, child_b):
            LogIndexSetData.objects.create(
                index_set_id=group.index_set_id,
                result_table_id=str(child.index_set_id),
                scenario_id=Scenario.ES,
                bk_biz_id=2,
                type=IndexSetDataType.INDEX_SET.value,
                apply_status=LogIndexSetData.Status.NORMAL,
            )

        with (
            patch(
                "apps.log_search.handlers.index_set.TransferApi.bulk_create_or_update_log_router", return_value={}
            ) as mock_bulk_router,
            patch(
                "apps.log_search.handlers.index_set.TransferApi.clean_log_router", return_value={}
            ) as mock_clean_router,
        ):
            with self.captureOnCommitCallbacks(execute=True):
                with self.assertRaises(RuntimeError):
                    with transaction.atomic():
                        handler = BaseIndexSetHandler(
                            index_set_name=child_a.index_set_name,
                            space_uid=child_a.space_uid,
                            storage_cluster_id=child_a.storage_cluster_id,
                            view_roles=child_a.view_roles,
                            action="delete",
                        )
                        handler.delete_index_set(child_a)
                        raise RuntimeError("simulate collector delete failure")

        mock_bulk_router.assert_not_called()
        mock_clean_router.assert_not_called()
        self.assertEqual(set(group.get_child_index_set_ids()), {child_a.index_set_id, child_b.index_set_id})

    def test_remove_child_index_sets_rollback_does_not_sync_group(self):
        """索引组移除部分子成员后事务回滚，不应提前下发批量路由更新。"""
        child_a = self._index_set_with_rt(index_set_name="router_rm_rollback_a", is_active=True)
        child_b = self._index_set_with_rt(index_set_name="router_rm_rollback_b", is_active=True)
        group = LogIndexSet.objects.create(
            index_set_name="router_rm_rollback_group",
            space_uid=self.OWNER_SPACE,
            scenario_id=Scenario.ES,
            is_group=True,
        )
        for child in (child_a, child_b):
            LogIndexSetData.objects.create(
                index_set_id=group.index_set_id,
                result_table_id=str(child.index_set_id),
                scenario_id=Scenario.ES,
                bk_biz_id=2,
                type=IndexSetDataType.INDEX_SET.value,
                apply_status=LogIndexSetData.Status.NORMAL,
            )

        with (
            patch(
                "apps.log_search.handlers.index_set.TransferApi.bulk_create_or_update_log_router", return_value={}
            ) as mock_bulk_router,
            patch(
                "apps.log_search.handlers.index_set.TransferApi.clean_log_router", return_value={}
            ) as mock_clean_router,
        ):
            with self.captureOnCommitCallbacks(execute=True):
                with self.assertRaises(RuntimeError):
                    with transaction.atomic():
                        IndexGroupHandler(index_set_id=group.index_set_id).remove_child_index_sets(
                            [child_a.index_set_id]
                        )
                        raise RuntimeError("simulate rollback")

        mock_bulk_router.assert_not_called()
        mock_clean_router.assert_not_called()
        self.assertEqual(set(group.get_child_index_set_ids()), {child_a.index_set_id, child_b.index_set_id})

    def test_unbind_child_serializes_nonempty_parent_routes_in_same_space(self):
        self._assert_serial_parent_refresh(self.OWNER_SPACE)

    def test_unbind_child_serializes_bkci_and_related_bkcc_parent_routes(self):
        """项目父组的刷新也会覆盖关联业务父组的空间快照。"""
        self._assert_serial_parent_refresh("bkci__demo")

    def _assert_serial_parent_refresh(self, child_space):
        child = self._index_set_with_rt(index_set_name="router_shared_child", space_uid=child_space)
        parent_ids = []
        expected = {}
        for suffix, space_uid in (("a", child_space), ("b", self.OWNER_SPACE)):
            remaining = self._index_set_with_rt(index_set_name=f"router_remaining_{suffix}", space_uid=space_uid)
            group = LogIndexSet.objects.create(
                index_set_name=f"router_parent_{suffix}",
                space_uid=space_uid,
                scenario_id=Scenario.ES,
                is_group=True,
            )
            parent_ids.append(group.index_set_id)
            for member in (child, remaining):
                LogIndexSetData.objects.create(
                    index_set_id=group.index_set_id,
                    result_table_id=str(member.index_set_id),
                    scenario_id=Scenario.ES,
                    bk_biz_id=2,
                    type=IndexSetDataType.INDEX_SET.value,
                    apply_status=LogIndexSetData.Status.NORMAL,
                )
            expected[f"bklog_index_set_{group.index_set_id}"] = [
                BaseIndexSetHandler.get_rt_id(group.index_set_id, f"rt_{remaining.index_set_id}")
            ]

        with (
            patch("apps.utils.thread.ThreadPoolExecutor", wraps=ThreadPoolExecutor) as pool,
            patch("apps.log_search.handlers.index_set.TransferApi.clean_log_router", return_value={}),
            patch(
                "apps.log_search.handlers.index_set.TransferApi.bulk_create_or_update_log_router", return_value={}
            ) as bulk,
            self.captureOnCommitCallbacks(execute=True),
        ):
            IndexSetHandler(index_set_id=child.index_set_id).remove_from_parent_index_sets(parent_ids)
            bulk.assert_not_called()

        self.assertEqual(bulk.call_count, 2)
        self.assertEqual(
            {
                call.args[0]["data_label"]: [row["table_id"] for row in call.args[0]["table_info"]]
                for call in bulk.call_args_list
            },
            expected,
        )
        pool.assert_called_once_with(max_workers=1)

    def test_update_parent_index_sets_removes_stopped_child_and_syncs_parent_group(self):
        """停用子索引集（is_active=False）经由 update_parent_index_sets 移出父组时，仍应在提交后重算父组路由。"""
        child = self._index_set_with_rt(index_set_name="router_stopped_unbind_child", is_active=False)
        group = LogIndexSet.objects.create(
            index_set_name="router_stopped_unbind_group",
            space_uid=self.OWNER_SPACE,
            scenario_id=Scenario.ES,
            is_group=True,
        )
        LogIndexSetData.objects.create(
            index_set_id=group.index_set_id,
            result_table_id=str(child.index_set_id),
            scenario_id=Scenario.ES,
            bk_biz_id=2,
            type=IndexSetDataType.INDEX_SET.value,
            apply_status=LogIndexSetData.Status.NORMAL,
        )

        self.sync_group_routes.side_effect = sync_group_clustering_routes
        with patch(
            "apps.log_search.handlers.index_set.TransferApi.clean_log_router", return_value={}
        ) as mock_clean_router:
            with self.captureOnCommitCallbacks(execute=True):
                IndexSetHandler(index_set_id=child.index_set_id).update_parent_index_sets([])

        cleaned_labels = [c.args[0]["data_label"] for c in mock_clean_router.call_args_list]
        self.assertEqual(
            set(cleaned_labels),
            {
                f"bklog_index_set_{group.index_set_id}",
                f"bklog_index_set_{group.index_set_id}_analysis",
                f"bklog_index_set_{group.index_set_id}_clustered",
                f"bklog_index_set_{group.index_set_id}_pattern",
            },
        )
        self.assertEqual(len(cleaned_labels), 4)

    def test_remove_child_from_platform_parent_group_rollback_does_not_sync(self):
        """平台级父索引组移除子成员后事务回滚，同样不应提前同步或清理父组路由。"""
        child_a = self._index_set_with_rt(index_set_name="router_plat_rm_a", is_active=True)
        child_b = self._index_set_with_rt(index_set_name="router_plat_rm_b", is_active=True)
        platform_group = LogIndexSet.objects.create(
            index_set_name="router_plat_rm_group",
            space_uid=self.OWNER_SPACE,
            scenario_id=Scenario.ES,
            is_group=True,
            is_platform_index=True,
            platform_index_visibility=self.PLATFORM_VISIBILITY,
            platform_index_filter=self.PLATFORM_FILTER,
        )
        for child in (child_a, child_b):
            LogIndexSetData.objects.create(
                index_set_id=platform_group.index_set_id,
                result_table_id=str(child.index_set_id),
                scenario_id=Scenario.ES,
                bk_biz_id=2,
                type=IndexSetDataType.INDEX_SET.value,
                apply_status=LogIndexSetData.Status.NORMAL,
            )

        with (
            patch(
                "apps.log_search.handlers.index_set.TransferApi.bulk_create_or_update_log_router", return_value={}
            ) as mock_bulk_router,
            patch(
                "apps.log_search.handlers.index_set.TransferApi.clean_log_router", return_value={}
            ) as mock_clean_router,
        ):
            with self.captureOnCommitCallbacks(execute=True):
                with self.assertRaises(RuntimeError):
                    with transaction.atomic():
                        IndexGroupHandler(index_set_id=platform_group.index_set_id).remove_child_index_sets(
                            [child_a.index_set_id]
                        )
                        raise RuntimeError("simulate rollback")

        mock_bulk_router.assert_not_called()
        mock_clean_router.assert_not_called()
        self.assertEqual(set(platform_group.get_child_index_set_ids()), {child_a.index_set_id, child_b.index_set_id})

    def test_sync_router_preserves_analysis_when_only_default_is_empty(self):
        """若默认路由无表但 _analysis 路由仍有有效表，仅清理默认/聚类/Pattern，不得误清 _analysis。"""
        index_set = LogIndexSet.objects.create(
            index_set_name="router_analysis_only",
            space_uid=self.OWNER_SPACE,
            scenario_id=Scenario.ES,
            is_group=False,
        )

        def _fake_table_infos(*, is_analysis=False, **kwargs):
            if is_analysis:
                return [{"table_id": f"bklog_index_set_{index_set.index_set_id}_doris.__default__", "is_enable": True}]
            return []

        with (
            patch.object(BaseIndexSetHandler, "get_index_set_table_info_list", side_effect=_fake_table_infos),
            patch(
                "apps.log_search.handlers.index_set.TransferApi.bulk_create_or_update_log_router", return_value={}
            ) as mock_bulk_router,
            patch(
                "apps.log_search.handlers.index_set.TransferApi.clean_log_router", return_value={}
            ) as mock_clean_router,
        ):
            with self.captureOnCommitCallbacks(execute=True):
                BaseIndexSetHandler.sync_router(index_set)

        mock_bulk_router.assert_called_once()
        self.assertEqual(
            mock_bulk_router.call_args.args[0]["data_label"],
            f"bklog_index_set_{index_set.index_set_id}_analysis",
        )
        cleaned_labels = [c.args[0]["data_label"] for c in mock_clean_router.call_args_list]
        self.assertEqual(
            set(cleaned_labels),
            {
                f"bklog_index_set_{index_set.index_set_id}",
                f"bklog_index_set_{index_set.index_set_id}_clustered",
                f"bklog_index_set_{index_set.index_set_id}_pattern",
            },
        )
        self.assertEqual(len(cleaned_labels), 3)

    def test_delete_index_group_rollback_does_not_clean_router(self):
        """索引组删除外层事务回滚时，不应触发 Metadata 路由清理。"""
        group = LogIndexSet.objects.create(
            index_set_name="router_delete_group_rollback",
            space_uid=self.OWNER_SPACE,
            scenario_id=Scenario.ES,
            is_group=True,
        )
        with patch(
            "apps.log_search.handlers.index_set.TransferApi.clean_log_router", return_value={}
        ) as mock_clean_router:
            with self.captureOnCommitCallbacks(execute=True):
                with self.assertRaises(RuntimeError):
                    with transaction.atomic():
                        IndexGroupHandler(index_set_id=group.index_set_id).delete_index_group()
                        raise RuntimeError("simulate rollback")

        mock_clean_router.assert_not_called()
        self.assertTrue(LogIndexSet.objects.filter(index_set_id=group.index_set_id).exists())

    def test_schedule_clean_router_skips_malformed_space_uid(self):
        """space_uid 缺少分隔符或为空段时，schedule_clean_router 应安全跳过。"""
        for bad_space_uid in ("", "invalid_no_sep", "__2", "bkcc__"):
            orphan = LogIndexSet(index_set_id=98765, space_uid=bad_space_uid)
            with patch(
                "apps.log_search.handlers.index_set.TransferApi.clean_log_router", return_value={}
            ) as mock_clean_router:
                with self.captureOnCommitCallbacks(execute=True):
                    BaseIndexSetHandler.schedule_clean_router(orphan)
            mock_clean_router.assert_not_called()

    def test_resolve_search_bk_biz_id(self):
        platform = LogIndexSet(
            is_platform_index=True,
            space_uid=self.OWNER_SPACE,
        )
        self.assertEqual(LogIndexSet.resolve_search_bk_biz_id(platform, 7), 7)
        self.assertEqual(LogIndexSet.resolve_search_bk_biz_id(platform, request_space_uid=self.TARGET_SPACE), 7)
        self.assertIsNone(LogIndexSet.resolve_search_bk_biz_id(platform, None))
        plain = LogIndexSet(is_platform_index=False, space_uid=self.OWNER_SPACE)
        self.assertEqual(LogIndexSet.resolve_search_bk_biz_id(plain, 7), 2)

    @patch("bkm_space.api.SpaceApi.get_related_space", return_value=None)
    def test_get_user_index_set_does_not_merge_platform_by_rt(self, _mock_related):
        shared_rt = "2_bklog_shared"
        platform = self._create_index_set(
            self.OWNER_SPACE,
            index_set_name="platform_shared",
            is_platform_index=True,
            platform_index_visibility=self.PLATFORM_VISIBILITY,
            platform_index_filter=self.PLATFORM_FILTER,
            collector_config_id=101,
        )
        LogIndexSetData.objects.filter(index_set_id=platform.index_set_id).update(result_table_id=shared_rt)
        local = self._create_index_set(
            self.TARGET_SPACE,
            index_set_name="local_shared",
            collector_config_id=None,
        )
        LogIndexSetData.objects.filter(index_set_id=local.index_set_id).update(result_table_id=shared_rt)

        result = IndexSetHandler.get_user_index_set(self.TARGET_SPACE, is_group=True)
        result_ids = {item["index_set_id"] for item in result}
        self.assertIn(platform.index_set_id, result_ids)
        self.assertIn(local.index_set_id, result_ids)
        local_item = next(item for item in result if item["index_set_id"] == local.index_set_id)
        child_ids = [child["index_set_id"] for child in local_item.get("children") or []]
        self.assertNotIn(platform.index_set_id, child_ids)

    @patch("bkm_space.api.SpaceApi.get_related_space", return_value=None)
    def test_true_to_false_drops_list_entry(self, _mock_related):
        platform = self._create_index_set(
            self.OWNER_SPACE,
            index_set_name="toggle_off",
            is_platform_index=True,
            platform_index_visibility=self.PLATFORM_VISIBILITY,
            platform_index_filter=self.PLATFORM_FILTER,
        )
        hit = LogIndexSet.get_index_set(space_uids=[self.TARGET_SPACE], current_space_uid=self.TARGET_SPACE)
        self.assertIn(platform.index_set_id, [item["index_set_id"] for item in hit])

        platform.is_platform_index = False
        platform.save(update_fields=["is_platform_index"])
        miss = LogIndexSet.get_index_set(space_uids=[self.TARGET_SPACE], current_space_uid=self.TARGET_SPACE)
        self.assertNotIn(platform.index_set_id, [item["index_set_id"] for item in miss])

    def test_es_table_info_appends_query_router_config(self):
        platform = LogIndexSet.objects.create(
            index_set_name="es_platform",
            space_uid=self.OWNER_SPACE,
            scenario_id=Scenario.ES,
            is_platform_index=True,
            platform_index_visibility=self.PLATFORM_VISIBILITY,
            platform_index_filter=self.PLATFORM_FILTER,
        )
        LogIndexSetData.objects.create(
            index_set_id=platform.index_set_id,
            result_table_id="es_rt",
            scenario_id=Scenario.ES,
            bk_biz_id=2,
            apply_status=LogIndexSetData.Status.NORMAL,
        )
        table_infos = BaseIndexSetHandler.get_index_set_table_info_list(index_set=platform)
        option_names = [opt["name"] for item in table_infos for opt in item.get("options") or []]
        self.assertIn("query_router_config", option_names)

        plain = LogIndexSet.objects.create(
            index_set_name="es_plain",
            space_uid=self.OWNER_SPACE,
            scenario_id=Scenario.ES,
            is_platform_index=False,
        )
        LogIndexSetData.objects.create(
            index_set_id=plain.index_set_id,
            result_table_id="es_plain_rt",
            scenario_id=Scenario.ES,
            bk_biz_id=2,
            apply_status=LogIndexSetData.Status.NORMAL,
        )
        plain_infos = BaseIndexSetHandler.get_index_set_table_info_list(index_set=plain)
        option_names = [opt["name"] for item in plain_infos for opt in item.get("options") or []]
        self.assertNotIn("query_router_config", option_names)

    @patch("bkm_space.api.SpaceApi.get_related_space", return_value=None)
    def test_apply_search_bk_biz_id(self, _mock_related):
        from rest_framework import serializers as drf_serializers
        from rest_framework.exceptions import PermissionDenied

        from apps.log_search.views.search_views import _apply_index_set_search_bk_biz_id

        platform = LogIndexSet(
            is_platform_index=True,
            space_uid=self.OWNER_SPACE,
            platform_index_visibility=self.PLATFORM_VISIBILITY,
        )
        data = {"bk_biz_id": 7}
        _apply_index_set_search_bk_biz_id(platform, data)
        self.assertEqual(data["bk_biz_id"], 7)

        request = MagicMock()
        request.data = {}
        request.query_params = {}
        request.headers = {"X-Bk-Space-Uid": self.TARGET_SPACE}
        request.META = {}
        data = {}
        _apply_index_set_search_bk_biz_id(platform, data, request)
        self.assertEqual(data["bk_biz_id"], 7)

        with self.assertRaises(drf_serializers.ValidationError):
            _apply_index_set_search_bk_biz_id(platform, {})
        with self.assertRaises(PermissionDenied):
            _apply_index_set_search_bk_biz_id(platform, {"bk_biz_id": 8})
        self.assertIsNone(LogIndexSet.resolve_search_bk_biz_id(platform, "not-a-biz"))

        plain = LogIndexSet(is_platform_index=False, space_uid=self.OWNER_SPACE)
        data = {}
        _apply_index_set_search_bk_biz_id(plain, data)
        self.assertEqual(data["bk_biz_id"], 2)

    @override_settings(IGNORE_IAM_PERMISSION=False)
    @patch("bkm_space.api.SpaceApi.get_related_space", return_value=None)
    @patch("apps.iam.handlers.drf.Permission")
    def test_iam_uses_request_biz_only_for_platform(self, mock_perm_cls, _mock_related):
        from apps.iam.handlers.actions import ActionEnum
        from apps.iam.handlers.drf import PlatformAwareIndexSearchPermission
        from apps.iam.handlers.resources import Business, ResourceEnum
        from rest_framework.exceptions import PermissionDenied

        mock_perm_cls.return_value.is_allowed.return_value = True
        platform = self._create_index_set(
            self.OWNER_SPACE,
            index_set_name="iam_platform",
            is_platform_index=True,
            platform_index_visibility=self.PLATFORM_VISIBILITY,
            platform_index_filter=self.PLATFORM_FILTER,
        )
        view = MagicMock()
        view.kwargs = {"index_set_id": platform.index_set_id}
        view.lookup_url_kwarg = None
        view.lookup_field = "index_set_id"
        request = MagicMock()
        request.method = "POST"
        request.data = {"bk_biz_id": 7}
        request.query_params = {}
        request.headers = {}
        request.META = {}
        perm = PlatformAwareIndexSearchPermission([ActionEnum.SEARCH_LOG], ResourceEnum.INDICES)
        self.assertTrue(perm.has_permission(request, view))
        self.assertEqual(perm.resources[0].attribute["_bk_iam_path_"], f"/{Business.id},7/")

        request.data = {}
        request.headers = {"X-Bk-Space-Uid": self.OWNER_SPACE}
        perm = PlatformAwareIndexSearchPermission([ActionEnum.SEARCH_LOG], ResourceEnum.INDICES)
        perm.has_permission(request, view)
        self.assertEqual(perm.resources[0].attribute["_bk_iam_path_"], f"/{Business.id},2/")

        request.headers = {}
        perm = PlatformAwareIndexSearchPermission([ActionEnum.SEARCH_LOG], ResourceEnum.INDICES)
        with self.assertRaises(PermissionDenied):
            perm.has_permission(request, view)

        request.data = {"bk_biz_id": 8}
        perm = PlatformAwareIndexSearchPermission([ActionEnum.SEARCH_LOG], ResourceEnum.INDICES)
        with self.assertRaises(PermissionDenied):
            perm.has_permission(request, view)

        plain = self._create_index_set(self.OWNER_SPACE, index_set_name="iam_plain")
        view.kwargs = {"index_set_id": plain.index_set_id}
        request.data = {"bk_biz_id": 7}
        perm = PlatformAwareIndexSearchPermission([ActionEnum.SEARCH_LOG], ResourceEnum.INDICES)
        perm.has_permission(request, view)
        self.assertEqual(perm.resources[0].attribute["_bk_iam_path_"], f"/{Business.id},2/")

    @override_settings(IGNORE_IAM_PERMISSION=True)
    @patch("bkm_space.api.SpaceApi.get_related_space", return_value=None)
    @patch("apps.log_search.views.search_views.IndexSetCustomConfigHandler.get_index_set_config", return_value={})
    @patch("apps.log_search.views.search_views.UserIndexSetConfigHandler.get_index_set_config", return_value={})
    @patch.object(LogIndexSet, "get_fields", return_value={})
    def test_fields_endpoint_falls_back_to_space_header(self, *_mocks):
        from apps.log_search.views.search_views import SearchViewSet

        platform = self._create_index_set(
            self.OWNER_SPACE,
            index_set_name="fields_platform",
            is_platform_index=True,
            platform_index_visibility=self.PLATFORM_VISIBILITY,
            platform_index_filter=self.PLATFORM_FILTER,
        )
        view = SearchViewSet.as_view({"get": "fields"})
        request = APIRequestFactory().get(
            f"/api/v1/search/index_set/{platform.index_set_id}/fields/",
            HTTP_X_BK_SPACE_UID=self.TARGET_SPACE,
        )
        response = view(request, index_set_id=platform.index_set_id)
        self.assertEqual(response.status_code, 200)

        request_without_scope = APIRequestFactory().get(f"/api/v1/search/index_set/{platform.index_set_id}/fields/")
        response = view(request_without_scope, index_set_id=platform.index_set_id)
        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertFalse(payload["result"])
        self.assertIn("必须传入 bk_biz_id 或请求空间", payload["message"])

    def test_union_search_rejects_platform_index_sets(self):
        from rest_framework import serializers as drf_serializers

        from apps.log_search.views.search_views import _reject_platform_index_sets

        platform = self._create_index_set(
            self.OWNER_SPACE,
            index_set_name="union_platform",
            is_platform_index=True,
            platform_index_visibility=self.PLATFORM_VISIBILITY,
            platform_index_filter=self.PLATFORM_FILTER,
        )
        with self.assertRaises(drf_serializers.ValidationError):
            _reject_platform_index_sets([platform.index_set_id])

    def test_single_index_search_actions_use_platform_aware_permission(self):
        from apps.iam.handlers.drf import PlatformAwareIndexSearchPermission
        from apps.log_search.views.search_views import SearchViewSet

        view = SearchViewSet()
        view.request = MagicMock()
        for action in ["original_search", "quick_export", "async_export", "fields", "context", "tailf"]:
            view.action = action
            self.assertIsInstance(view.get_permissions()[0], PlatformAwareIndexSearchPermission)

        view.action = "config"
        view.request.data = {"index_set_type": IndexSetType.SINGLE.value, "index_set_id": 1}
        permission = view.get_permissions()[0]
        self.assertIsInstance(permission, PlatformAwareIndexSearchPermission)
        self.assertEqual(permission.iam_instance_id_key, "index_set_id")

    # ==================================================================
    # query_router_config.space_type 跟随可见范围里的空间类型
    # ==================================================================

    def _platform_index_set(self, visibility):
        return LogIndexSet(
            is_platform_index=True,
            space_uid=self.OWNER_SPACE,
            platform_index_visibility=visibility,
            platform_index_filter=self.PLATFORM_FILTER,
        )

    def test_router_space_type_follows_single_space_type_label(self):
        index_set = self._platform_index_set({"type": "biz_attr", "bk_biz_labels": {"space_type": ["bksaas"]}})
        self.assertEqual(BaseIndexSetHandler.resolve_router_space_type(index_set), "bksaas")
        option = BaseIndexSetHandler.build_query_router_config_option(index_set)
        self.assertEqual(json.loads(option["value"])["space_type"], "bksaas")

    def test_router_space_type_falls_back_to_all(self):
        cases = {
            "多值映射不成单值": {"type": "biz_attr", "bk_biz_labels": {"space_type": ["bksaas", "bkci"]}},
            "metadata 不认识 bcs，下发会让整张表在所有空间都没路由": {
                "type": "biz_attr",
                "bk_biz_labels": {"space_type": ["bcs"]},
            },
            "按业务属性而非空间类型配置": {"type": "biz_attr", "bk_biz_labels": {"env": ["prod"]}},
            "指定业务模式": self.PLATFORM_VISIBILITY,
            "可见范围为空": {},
        }
        for reason, visibility in cases.items():
            with self.subTest(reason=reason):
                index_set = self._platform_index_set(visibility)
                self.assertEqual(BaseIndexSetHandler.resolve_router_space_type(index_set), "all")
                option = BaseIndexSetHandler.build_query_router_config_option(index_set)
                self.assertEqual(json.loads(option["value"])["space_type"], "all")

    # ==================================================================
    # 平台级索引集检索：额外要求请求空间下的不限实例授权
    # ==================================================================

    @override_settings(IGNORE_IAM_PERMISSION=False)
    @patch("bkm_space.api.SpaceApi.get_related_space", return_value=None)
    @patch("apps.iam.handlers.drf.Permission")
    def test_platform_search_requires_unlimited_action(self, mock_perm_cls, _mock_related):
        from rest_framework.exceptions import PermissionDenied

        from apps.iam.handlers.actions import ActionEnum
        from apps.iam.handlers.drf import PlatformAwareIndexSearchPermission
        from apps.iam.handlers.resources import ResourceEnum

        client = mock_perm_cls.return_value
        client.is_allowed.return_value = True
        platform = self._create_index_set(
            self.OWNER_SPACE,
            index_set_name="iam_unlimited",
            is_platform_index=True,
            platform_index_visibility=self.PLATFORM_VISIBILITY,
            platform_index_filter=self.PLATFORM_FILTER,
        )
        view = MagicMock(lookup_url_kwarg=None, lookup_field="index_set_id")
        view.kwargs = {"index_set_id": platform.index_set_id}
        request = MagicMock(method="POST", data={"bk_biz_id": 7}, query_params={}, headers={}, META={})

        # 空间级不限实例授权：放行，且判定用的是请求方业务而不是归属业务
        client.has_unlimited_action_in_space.return_value = True
        perm = PlatformAwareIndexSearchPermission([ActionEnum.SEARCH_LOG], ResourceEnum.INDICES)
        self.assertTrue(perm.has_permission(request, view))
        client.has_unlimited_action_in_space.assert_called_once_with(ActionEnum.SEARCH_LOG, 7, ResourceEnum.INDICES)

        # 只单独授权了这一个索引集：标准鉴权能过，但平台级索引集不认实例级授权
        client.has_unlimited_action_in_space.return_value = False
        perm = PlatformAwareIndexSearchPermission([ActionEnum.SEARCH_LOG], ResourceEnum.INDICES)
        with self.assertRaises(PermissionDenied):
            perm.has_permission(request, view)

        # 归属空间自己检索不受影响：索引集在自己空间的权限中心能正常选到，实例级授权是正当的
        client.has_unlimited_action_in_space.reset_mock()
        client.has_unlimited_action_in_space.return_value = False
        owner_request = MagicMock(method="POST", data={"bk_biz_id": 2}, query_params={}, headers={}, META={})
        perm = PlatformAwareIndexSearchPermission([ActionEnum.SEARCH_LOG], ResourceEnum.INDICES)
        self.assertTrue(perm.has_permission(owner_request, view))
        client.has_unlimited_action_in_space.assert_not_called()

    @override_settings(IGNORE_IAM_PERMISSION=False)
    @patch("bkm_space.api.SpaceApi.get_related_space", return_value=None)
    @patch("apps.iam.handlers.drf.Permission")
    def test_plain_index_set_keeps_instance_level_grant(self, mock_perm_cls, _mock_related):
        from apps.iam.handlers.actions import ActionEnum
        from apps.iam.handlers.drf import PlatformAwareIndexSearchPermission
        from apps.iam.handlers.resources import ResourceEnum

        client = mock_perm_cls.return_value
        client.is_allowed.return_value = True
        client.has_unlimited_action_in_space.return_value = False
        plain = self._create_index_set(self.OWNER_SPACE, index_set_name="iam_plain_unlimited")
        view = MagicMock(lookup_url_kwarg=None, lookup_field="index_set_id")
        view.kwargs = {"index_set_id": plain.index_set_id}
        request = MagicMock(method="POST", data={"bk_biz_id": 7}, query_params={}, headers={}, META={})

        perm = PlatformAwareIndexSearchPermission([ActionEnum.SEARCH_LOG], ResourceEnum.INDICES)
        self.assertTrue(perm.has_permission(request, view))
        client.has_unlimited_action_in_space.assert_not_called()


class TestSyncFieldsSnapshot(TestCase):
    """原生 Doris 索引集没有 ES mapping，字段快照必须改走 unify-query。

    背景：sync_fields_snapshot 原先无条件走 esquery，会用 ES 客户端连 Doris 的
    9030（MySQL 协议）端口，报 BadStatusLine 后整条索引集在监控指标缓存里被跳过。
    """

    ESQUERY_PATH = "apps.log_search.handlers.search.search_handlers_esquery.SearchHandler"
    UNIFY_QUERY_PATH = "apps.log_unifyquery.handler.base.UnifyQueryHandler"

    def _build_index_set(self, storage_cluster_type: str) -> LogIndexSet:
        collector_config = CollectorConfig.objects.create(
            table_id="591_snapshot",
            bk_biz_id=2,
            collector_config_name=f"snapshot_{storage_cluster_type}",
            collector_scenario_id="log",
            category_id="other_rt",
            storage_cluster_type=storage_cluster_type,
        )
        index_set = LogIndexSet.objects.create(
            index_set_name=f"snapshot_{storage_cluster_type}",
            space_uid=SPACE_UID,
            scenario_id=Scenario.LOG,
            collector_config_id=collector_config.collector_config_id,
        )
        collector_config.index_set_id = index_set.index_set_id
        collector_config.save(update_fields=["index_set_id"])
        return index_set

    def test_native_doris_uses_unify_query(self):
        """原生 Doris：走 unify-query 且完全不碰 esquery。"""
        index_set = self._build_index_set(DORIS_CLUSTER_TYPE)
        self.assertTrue(index_set.is_native_doris())

        with patch(self.UNIFY_QUERY_PATH) as mock_unify_query, patch(self.ESQUERY_PATH) as mock_esquery:
            mock_unify_query.return_value.fields.return_value = {"fields": [{"field_name": "log"}]}
            fields = index_set.sync_fields_snapshot()

        mock_esquery.assert_not_called()
        mock_unify_query.assert_called_once()
        # 构造参数需满足 UnifyQueryHandler 的必填项，且时间为毫秒整型
        params = mock_unify_query.call_args[0][0]
        self.assertEqual(params["index_set_ids"], [index_set.index_set_id])
        self.assertEqual(params["bk_biz_id"], 2)
        self.assertIsInstance(params["start_time"], int)
        self.assertIsInstance(params["end_time"], int)
        self.assertLess(params["start_time"], params["end_time"])

        self.assertEqual(fields["fields"], [{"field_name": "log"}])
        index_set.refresh_from_db()
        self.assertEqual(index_set.fields_snapshot["fields"], [{"field_name": "log"}])

    def test_non_doris_uses_unify_query(self):
        """非 Doris：字段快照同样走 unify-query。"""
        index_set = self._build_index_set(STORAGE_CLUSTER_TYPE)
        self.assertFalse(index_set.is_native_doris())

        with patch(self.UNIFY_QUERY_PATH) as mock_unify_query, patch(self.ESQUERY_PATH) as mock_esquery:
            mock_unify_query.return_value.fields.return_value = {"fields": [{"field_name": "log"}]}
            fields = index_set.sync_fields_snapshot()

        mock_esquery.assert_not_called()
        mock_unify_query.assert_called_once()
        self.assertEqual(fields["fields"], [{"field_name": "log"}])

    def test_unify_query_failure_keeps_old_snapshot(self):
        """unify-query 失败时保留旧快照并抛出，与 esquery 分支的兜底行为一致。"""
        index_set = self._build_index_set(DORIS_CLUSTER_TYPE)
        index_set.fields_snapshot = {"fields": [{"field_name": "old"}]}
        index_set.save(update_fields=["fields_snapshot"])

        with patch(self.UNIFY_QUERY_PATH) as mock_unify_query:
            mock_unify_query.return_value.fields.side_effect = ValueError("unify-query down")
            with self.assertRaises(ValueError):
                index_set.sync_fields_snapshot()

        index_set.refresh_from_db()
        self.assertEqual(index_set.fields_snapshot["fields"], [{"field_name": "old"}])

    def test_unify_query_empty_fields_keeps_old_snapshot(self):
        """UQ 成功但 fields=[] 不能当有效快照，否则后续 get_fields 不再回源。"""
        from apps.log_search.exceptions import GetAllFieldsException

        index_set = self._build_index_set(DORIS_CLUSTER_TYPE)
        index_set.fields_snapshot = {"fields": [{"field_name": "old"}]}
        index_set.save(update_fields=["fields_snapshot"])

        with patch(self.UNIFY_QUERY_PATH) as mock_unify_query:
            mock_unify_query.return_value.fields.return_value = {
                "fields": [],
                "time_field": "dtEventTimeStamp",
                "config": [],
            }
            with self.assertRaises(GetAllFieldsException):
                index_set.sync_fields_snapshot()

        index_set.refresh_from_db()
        self.assertEqual(index_set.fields_snapshot["fields"], [{"field_name": "old"}])

    @patch("apps.log_unifyquery.handler.mapping.UnifyQueryApi.query_field_map")
    def test_empty_query_field_map_not_saved_as_snapshot(self, mock_query_field_map):
        """真实 UnifyQueryHandler：首次同步遇到 UQ 200 且 data=[] 时，不把空字段落成有效快照。"""
        from apps.log_search.exceptions import GetAllFieldsException

        mock_query_field_map.return_value = {"data": []}
        index_set = self._build_index_set(DORIS_CLUSTER_TYPE)
        LogIndexSetData.objects.create(
            index_set_id=index_set.index_set_id,
            result_table_id="591_snapshot",
            scenario_id=Scenario.LOG,
            bk_biz_id=2,
            apply_status=LogIndexSetData.Status.NORMAL,
        )

        with self.assertRaises(GetAllFieldsException):
            index_set.sync_fields_snapshot()

        mock_query_field_map.assert_called()
        index_set.refresh_from_db()
        self.assertFalse(index_set.fields_snapshot)
        # 快照仍为空，后续 get_fields 会继续回源而不是锁死在空字段上
        with self.assertRaises(GetAllFieldsException):
            index_set.get_fields(use_snapshot=True)

    @patch("apps.log_unifyquery.handler.mapping.UnifyQueryApi.query_field_map")
    @patch("apps.log_unifyquery.handler.mapping.UnifyQueryMappingHandler.get_meta_schema")
    def test_snapshot_generation_chain_to_grep_sql(self, mock_get_meta_schema, mock_query_field_map):
        """真实生成链路：sync_fields_snapshot -> UnifyQueryHandler.fields -> Grep SQL 使用快照真实字段名。"""
        mock_get_meta_schema.return_value = []
        mock_query_field_map.return_value = {
            "data": [
                {"field_name": "dtEventTimeStamp", "field_type": "date", "is_agg": True},
                {"field_name": "gseIndex", "field_type": "long", "is_agg": True},
                {"field_name": "iterationIndex", "field_type": "integer", "is_agg": True},
                {"field_name": "serverIp", "field_type": "keyword", "is_agg": True},
                {"field_name": "path", "field_type": "keyword", "is_agg": True},
                {"field_name": "log", "field_type": "text", "is_agg": False, "is_analyzed": True},
            ]
        }
        index_set = self._build_index_set(DORIS_CLUSTER_TYPE)
        LogIndexSetData.objects.create(
            index_set_id=index_set.index_set_id,
            result_table_id="591_snapshot",
            scenario_id=Scenario.LOG,
            bk_biz_id=2,
            apply_status=LogIndexSetData.Status.NORMAL,
        )

        fields = index_set.sync_fields_snapshot()

        snapshot_fields = {field["field_name"]: field for field in fields["fields"]}
        self.assertEqual(snapshot_fields["dtEventTimeStamp"]["field_type"], "date")
        self.assertTrue(snapshot_fields["dtEventTimeStamp"]["es_doc_values"])
        self.assertTrue(snapshot_fields["gseIndex"]["es_doc_values"])
        self.assertFalse(snapshot_fields["log"]["es_doc_values"])
        index_set.refresh_from_db()
        self.assertEqual(index_set.fields_snapshot["fields"], fields["fields"])

        route_snapshot = index_set.sync_grep_route_fields_snapshot()
        self.assertEqual(route_snapshot["route_data_label"], f"bklog_index_set_{index_set.index_set_id}")
        self.assertEqual(route_snapshot["table_count"], 1)
        self.assertEqual(
            {field["field_name"] for field in route_snapshot["fields"]},
            {"dtEventTimeStamp", "gseIndex", "iterationIndex", "serverIp", "path"},
        )
        self.assertIn(
            LogIndexSet.GREP_ROUTE_FIELDS_SNAPSHOT_KEY,
            index_set.fields_snapshot,
        )
        public_fields_snapshot = index_set.get_fields(use_snapshot=True)
        self.assertNotIn(LogIndexSet.GREP_ROUTE_FIELDS_SNAPSHOT_KEY, public_fields_snapshot)
        preserved_route_snapshot = index_set.fields_snapshot[LogIndexSet.GREP_ROUTE_FIELDS_SNAPSHOT_KEY]
        index_set.sync_fields_snapshot()
        index_set.refresh_from_db()
        self.assertEqual(
            index_set.fields_snapshot[LogIndexSet.GREP_ROUTE_FIELDS_SNAPSHOT_KEY],
            preserved_route_snapshot,
        )

        handler = ChartHandler.get_instance(index_set_id=index_set.index_set_id, mode="sql")
        params = {
            "alias_mappings": {},
            "addition": [],
            "sort_list": [["level", "asc"]],
            "size": 100,
            "begin": 0,
            "grep_query": "",
            "grep_field": "log",
        }
        sql = handler.generate_grep_query_sql(params)
        self.assertEqual(
            sql,
            "SELECT * ORDER BY level ASC, dtEventTimeStamp DESC, gseIndex DESC, iterationIndex DESC, "
            "serverIp DESC, path DESC LIMIT 100 OFFSET 0",
        )

    @patch("apps.log_unifyquery.handler.mapping.UnifyQueryApi.query_field_map")
    def test_route_snapshot_intersects_multi_tables_and_handles_failures(self, mock_query_field_map):
        """多表只保留类型一致的交集字段；同表失败保留旧快照，表集合变化后失败清空旧快照。"""
        from apps.log_search.handlers.index_set import BaseIndexSetHandler

        index_set = self._build_index_set(DORIS_CLUSTER_TYPE)
        LogIndexSetData.objects.create(
            index_set_id=index_set.index_set_id,
            result_table_id="591_a",
            scenario_id=Scenario.LOG,
            bk_biz_id=2,
            apply_status=LogIndexSetData.Status.NORMAL,
        )
        LogIndexSetData.objects.create(
            index_set_id=index_set.index_set_id,
            result_table_id="591_b",
            scenario_id=Scenario.LOG,
            bk_biz_id=2,
            apply_status=LogIndexSetData.Status.NORMAL,
        )
        table_a = BaseIndexSetHandler.get_rt_id(index_set.index_set_id, "591_a")
        table_b = BaseIndexSetHandler.get_rt_id(index_set.index_set_id, "591_b")
        field_map = {
            table_a: [
                {"field_name": "dtEventTimeStamp", "field_type": "bigint", "is_agg": False},
                {"field_name": "shared", "field_type": "varchar(64)", "is_agg": False},
                {"field_name": "only_a", "field_type": "long", "is_agg": False},
                {"field_name": "mismatch", "field_type": "bigint", "is_agg": False},
                {"field_name": "plain_text", "field_type": "text", "is_agg": False},
            ],
            table_b: [
                {"field_name": "dtEventTimeStamp", "field_type": "bigint", "is_agg": False},
                {"field_name": "shared", "field_type": "varchar(32)", "is_agg": False},
                {"field_name": "only_b", "field_type": "keyword", "is_agg": False},
                {"field_name": "mismatch", "field_type": "keyword", "is_agg": False},
                {"field_name": "plain_text", "field_type": "text", "is_agg": False},
            ],
        }
        mock_query_field_map.side_effect = lambda params: {"data": field_map[params["table_id"]]}

        snapshot = index_set.sync_grep_route_fields_snapshot()

        self.assertEqual(mock_query_field_map.call_count, 2)
        self.assertEqual(
            {call.args[0]["table_id"] for call in mock_query_field_map.call_args_list},
            {table_a, table_b},
        )
        self.assertEqual(snapshot["route_data_label"], f"bklog_index_set_{index_set.index_set_id}")
        self.assertEqual(snapshot["table_count"], 2)
        self.assertEqual(snapshot["time_field"], "dtEventTimeStamp")
        self.assertEqual(
            snapshot["fields"],
            [
                {"field_name": "dtEventTimeStamp", "field_type": "date", "es_doc_values": True},
                {"field_name": "plain_text", "field_type": "keyword", "es_doc_values": True},
                {"field_name": "shared", "field_type": "keyword", "es_doc_values": True},
            ],
        )

        mock_query_field_map.side_effect = lambda params: {"data": []}
        with self.assertRaises(ValueError):
            index_set.sync_grep_route_fields_snapshot()
        index_set.refresh_from_db()
        self.assertEqual(
            index_set.fields_snapshot[LogIndexSet.GREP_ROUTE_FIELDS_SNAPSHOT_KEY]["fields"],
            snapshot["fields"],
        )

        LogIndexSetData.objects.create(
            index_set_id=index_set.index_set_id,
            result_table_id="591_c",
            scenario_id=Scenario.LOG,
            bk_biz_id=2,
            apply_status=LogIndexSetData.Status.NORMAL,
        )
        with self.assertRaises(ValueError):
            index_set.sync_grep_route_fields_snapshot()
        index_set.refresh_from_db()
        self.assertNotIn(LogIndexSet.GREP_ROUTE_FIELDS_SNAPSHOT_KEY, index_set.fields_snapshot or {})

    @patch("apps.log_unifyquery.handler.mapping.UnifyQueryApi.query_field_map")
    @patch("apps.log_search.handlers.index_set.DorisClusterHandler.get_cluster_id", return_value=77)
    def test_route_snapshot_uses_analysis_table_id_for_legacy_es_doris(self, mock_cluster_id, mock_query_field_map):
        """存量 ES+Doris 必须按分析路由逐表确认，不能使用默认路由字段快照。"""
        from apps.log_search.handlers.index_set import BaseIndexSetHandler

        index_set = self._build_index_set(STORAGE_CLUSTER_TYPE)
        index_set.support_doris = True
        index_set.doris_table_id = "db.tbl"
        index_set.save(update_fields=["support_doris", "doris_table_id"])
        LogIndexSetData.objects.create(
            index_set_id=index_set.index_set_id,
            result_table_id="591_legacy",
            scenario_id=Scenario.LOG,
            bk_biz_id=2,
            apply_status=LogIndexSetData.Status.NORMAL,
        )
        mock_query_field_map.return_value = {
            "data": [
                {"field_name": "dtEventTimeStamp", "field_type": "datetime", "is_agg": False},
                {"field_name": "container_id", "field_type": "varchar(64)", "is_agg": False},
            ]
        }

        snapshot = index_set.sync_grep_route_fields_snapshot()

        expected_table_id = BaseIndexSetHandler.get_index_set_table_info_list(index_set, is_analysis=True)[0][
            "table_id"
        ]
        self.assertEqual(snapshot["route_data_label"], f"bklog_index_set_{index_set.index_set_id}_analysis")
        self.assertTrue(expected_table_id.endswith(".__analysis__"))
        mock_query_field_map.assert_called_once()
        request_params = mock_query_field_map.call_args[0][0]
        self.assertEqual(request_params["table_id"], expected_table_id)
        self.assertEqual(request_params["bk_biz_id"], 2)
        self.assertEqual(
            snapshot["fields"],
            [
                {"field_name": "container_id", "field_type": "keyword", "es_doc_values": True},
                {"field_name": "dtEventTimeStamp", "field_type": "date", "es_doc_values": True},
            ],
        )

    @patch("apps.log_unifyquery.handler.mapping.UnifyQueryApi.query_field_map")
    def test_route_snapshot_group_uses_parent_space_for_field_map(self, mock_query_field_map):
        """跨空间索引组逐表查字段时应使用路由注册空间（父索引组 space_uid）。"""
        from bkm_space.utils import space_uid_to_bk_biz_id

        group = LogIndexSet.objects.create(
            index_set_name="cross_space_group",
            space_uid="bkcc__10",
            scenario_id=Scenario.LOG,
            is_group=True,
            support_doris=True,
            doris_table_id="db.group_tbl",
        )
        child = LogIndexSet.objects.create(
            index_set_name="cross_space_child",
            space_uid="bkcc__2",
            scenario_id=Scenario.LOG,
            support_doris=True,
            doris_table_id="db.child_tbl",
        )
        LogIndexSetData.objects.create(
            index_set_id=group.index_set_id,
            result_table_id=str(child.index_set_id),
            type=IndexSetDataType.INDEX_SET.value,
            scenario_id=Scenario.LOG,
            bk_biz_id=space_uid_to_bk_biz_id(group.space_uid),
            apply_status=LogIndexSetData.Status.NORMAL,
        )
        mock_query_field_map.return_value = {
            "data": [
                {"field_name": "dtEventTimeStamp", "field_type": "bigint", "is_agg": False},
                {"field_name": "container_id", "field_type": "varchar(64)", "is_agg": False},
            ]
        }

        snapshot = group.sync_grep_route_fields_snapshot()

        expected_parent_biz_id = space_uid_to_bk_biz_id(group.space_uid)
        self.assertNotEqual(expected_parent_biz_id, space_uid_to_bk_biz_id(child.space_uid))
        self.assertEqual(snapshot["route_data_label"], f"bklog_index_set_{group.index_set_id}_analysis")
        mock_query_field_map.assert_called_once()
        request_params = mock_query_field_map.call_args[0][0]
        self.assertEqual(request_params["bk_biz_id"], expected_parent_biz_id)
        self.assertEqual(
            request_params["table_id"],
            f"bklog_index_set_{group.index_set_id}_db.__analysis__",
        )
        self.assertEqual(
            snapshot["fields"],
            [
                {"field_name": "container_id", "field_type": "keyword", "es_doc_values": True},
                {"field_name": "dtEventTimeStamp", "field_type": "date", "es_doc_values": True},
            ],
        )

    @patch("apps.log_unifyquery.handler.mapping.UnifyQueryApi.query_field_map")
    def test_route_snapshot_cross_space_group_default_uses_parent_space(self, mock_query_field_map):
        """跨空间索引组默认路由逐表查字段时同样使用父索引组 space_uid。"""
        from bkm_space.utils import space_uid_to_bk_biz_id

        group = LogIndexSet.objects.create(
            index_set_name="cross_space_default_group",
            space_uid="bkcc__10",
            scenario_id=Scenario.LOG,
            is_group=True,
        )
        child = self._build_index_set(DORIS_CLUSTER_TYPE)
        child.space_uid = "bkcc__2"
        child.save(update_fields=["space_uid"])
        LogIndexSetData.objects.create(
            index_set_id=group.index_set_id,
            result_table_id=str(child.index_set_id),
            type=IndexSetDataType.INDEX_SET.value,
            scenario_id=Scenario.LOG,
            bk_biz_id=space_uid_to_bk_biz_id(group.space_uid),
            apply_status=LogIndexSetData.Status.NORMAL,
        )
        LogIndexSetData.objects.create(
            index_set_id=child.index_set_id,
            result_table_id="591_cross_child",
            scenario_id=Scenario.LOG,
            bk_biz_id=space_uid_to_bk_biz_id(child.space_uid),
            storage_cluster_id=STORAGE_CLUSTER_ID,
            apply_status=LogIndexSetData.Status.NORMAL,
        )
        mock_query_field_map.return_value = {
            "data": [{"field_name": "dtEventTimeStamp", "field_type": "bigint", "is_agg": False}]
        }

        snapshot = group.sync_grep_route_fields_snapshot()

        expected_parent_biz_id = space_uid_to_bk_biz_id(group.space_uid)
        self.assertNotEqual(expected_parent_biz_id, space_uid_to_bk_biz_id(child.space_uid))
        self.assertEqual(snapshot["route_data_label"], f"bklog_index_set_{group.index_set_id}")
        mock_query_field_map.assert_called_once()
        request_params = mock_query_field_map.call_args[0][0]
        self.assertEqual(request_params["bk_biz_id"], expected_parent_biz_id)
        self.assertEqual(
            request_params["table_id"],
            f"bklog_index_set_{group.index_set_id}_591_cross_child.__default__",
        )
        self.assertEqual(
            snapshot["fields"],
            [{"field_name": "dtEventTimeStamp", "field_type": "date", "es_doc_values": True}],
        )

    def test_update_index_invalidates_route_snapshot(self):
        """结果表更新后清空旧路由快照，避免 SQL 阶段继续使用旧交集。"""
        from apps.log_search.handlers.index_set import IndexSetHandler

        index_set = self._build_index_set(DORIS_CLUSTER_TYPE)
        LogIndexSetData.objects.create(
            index_set_id=index_set.index_set_id,
            result_table_id="591_a",
            scenario_id=Scenario.LOG,
            bk_biz_id=2,
            apply_status=LogIndexSetData.Status.NORMAL,
        )
        index_set.fields_snapshot = {
            LogIndexSet.GREP_ROUTE_FIELDS_SNAPSHOT_KEY: {
                "route_data_label": f"bklog_index_set_{index_set.index_set_id}",
                "route_signature": index_set.get_grep_route_signature(),
                "table_ids_hash": LogIndexSet._stable_sha256([]),
                "table_count": 1,
                "time_field": "dtEventTimeStamp",
                "fields": [{"field_name": "dtEventTimeStamp", "field_type": "date", "es_doc_values": True}],
            }
        }
        index_set.save(update_fields=["fields_snapshot"])

        IndexSetHandler(index_set_id=index_set.index_set_id).update_index(
            2, "591_a", {"time_field": "dtEventTimeStamp"}
        )

        index_set.refresh_from_db()
        self.assertNotIn(LogIndexSet.GREP_ROUTE_FIELDS_SNAPSHOT_KEY, index_set.fields_snapshot or {})

    @patch("apps.log_unifyquery.handler.mapping.UnifyQueryApi.query_field_map")
    def test_route_snapshot_does_not_touch_field_configs(self, mock_query_field_map):
        """路由快照刷新不得创建/改写 IndexSetFieldsConfig 或 UserIndexSetFieldsConfig。"""
        index_set = self._build_index_set(DORIS_CLUSTER_TYPE)
        LogIndexSetData.objects.create(
            index_set_id=index_set.index_set_id,
            result_table_id="591_a",
            scenario_id=Scenario.LOG,
            bk_biz_id=2,
            apply_status=LogIndexSetData.Status.NORMAL,
        )
        config = IndexSetFieldsConfig.objects.create(
            name="custom_config",
            index_set_id=index_set.index_set_id,
            display_fields=["dtEventTimeStamp", "log"],
            sort_list=[["dtEventTimeStamp", "desc"]],
        )
        user_config = UserIndexSetFieldsConfig.objects.create(
            index_set_id=index_set.index_set_id,
            config_id=config.id,
            username="tester",
        )
        mock_query_field_map.return_value = {
            "data": [{"field_name": "dtEventTimeStamp", "field_type": "bigint", "is_agg": False}]
        }

        with patch(
            "apps.log_unifyquery.handler.mapping.UnifyQueryMappingHandler.get_all_fields_by_index_id",
            side_effect=AssertionError("路由快照刷新不应走 UI 字段配置链路"),
        ) as mock_get_all_fields:
            snapshot = index_set.sync_grep_route_fields_snapshot()

        mock_get_all_fields.assert_not_called()
        self.assertEqual(
            snapshot["fields"], [{"field_name": "dtEventTimeStamp", "field_type": "date", "es_doc_values": True}]
        )
        config.refresh_from_db()
        self.assertEqual(config.display_fields, ["dtEventTimeStamp", "log"])
        self.assertEqual(config.sort_list, [["dtEventTimeStamp", "desc"]])
        self.assertEqual(IndexSetFieldsConfig.objects.filter(index_set_id=index_set.index_set_id).count(), 1)
        self.assertEqual(UserIndexSetFieldsConfig.objects.filter(index_set_id=index_set.index_set_id).count(), 1)
        self.assertEqual(
            UserIndexSetFieldsConfig.objects.get(pk=user_config.pk).config_id,
            config.id,
        )

    def test_light_field_enum_includes_nano_migrate_tables_same_as_full(self):
        """轻量枚举必须保留 FeatureToggle 驱动的纳秒迁移补表，与完整模式 table_id 一致。"""
        from apps.feature_toggle.models import FeatureToggle

        FeatureToggle.objects.create(
            name="nano_migrate_list",
            status="debug",
            feature_config={"nano_migrate_map": {"591_a": "2_bklog.old_nano"}},
        )
        index_set = self._build_index_set(DORIS_CLUSTER_TYPE)
        LogIndexSetData.objects.create(
            index_set_id=index_set.index_set_id,
            result_table_id="591_a",
            scenario_id=Scenario.LOG,
            bk_biz_id=2,
            apply_status=LogIndexSetData.Status.NORMAL,
        )

        full = BaseIndexSetHandler.get_index_set_table_info_list(index_set, is_analysis=False)
        light = BaseIndexSetHandler.get_index_set_table_info_list(index_set, is_analysis=False, for_field_enum=True)

        expected_new = f"bklog_index_set_{index_set.index_set_id}_591_a.__default__"
        expected_old = f"bklog_index_set_{index_set.index_set_id}_2_bklog_old_nano.__default__"
        self.assertEqual([info["table_id"] for info in full], [expected_new, expected_old])
        self.assertEqual([info["table_id"] for info in light], [expected_new, expected_old])

    def test_pagination_order_disabled_when_native_check_and_batch_disagree(self):
        """能力判定与 batch native 判定分歧时，能力判定不变但次级排序 fail-closed。"""
        index_set = self._build_index_set(DORIS_CLUSTER_TYPE)
        index_set.fields_snapshot = {
            LogIndexSet.GREP_ROUTE_FIELDS_SNAPSHOT_KEY: {
                "route_data_label": LogIndexSet.get_analysis_data_label(index_set.index_set_id),
                "route_signature": index_set.get_grep_route_signature(),
                "table_ids_hash": LogIndexSet._stable_sha256([]),
                "table_count": 1,
                "time_field": "dtEventTimeStamp",
                "fields": [
                    {"field_name": "dtEventTimeStamp", "field_type": "date", "es_doc_values": True},
                    {"field_name": "gseIndex", "field_type": "long", "es_doc_values": True},
                ],
            }
        }
        index_set.save(update_fields=["fields_snapshot"])

        with patch(
            "apps.log_search.models.LogIndexSet.batch_get_is_native_doris",
            return_value={index_set.index_set_id: False},
        ):
            handler = ChartHandler.get_instance(index_set_id=index_set.index_set_id, mode="sql")

        self.assertTrue(handler.is_support_sql_and_grep)
        self.assertTrue(handler.pagination_order_disabled)
        self.assertEqual(handler.grep_query_data_label, LogIndexSet.get_analysis_data_label(index_set.index_set_id))
        sql = handler.generate_grep_query_sql(
            {
                "alias_mappings": {},
                "sort_list": [["level", "asc"]],
                "size": 100,
                "begin": 0,
            }
        )
        self.assertEqual(sql, "SELECT * ORDER BY level ASC LIMIT 100 OFFSET 0")

    def test_missing_route_snapshot_logs_debug_not_warning_per_page(self):
        """路由快照缺失时逐页只产生 debug 日志，不逐页打 warning/error。"""
        index_set = self._build_index_set(DORIS_CLUSTER_TYPE)
        handler = ChartHandler.get_instance(index_set_id=index_set.index_set_id, mode="sql")
        params = {
            "alias_mappings": {},
            "sort_list": [["level", "asc"]],
            "size": 100,
            "begin": 0,
        }

        with patch("apps.log_search.handlers.search.chart_handlers.logger") as mock_logger:
            for __ in range(3):
                sql = handler.generate_grep_query_sql(params)
                self.assertEqual(sql, "SELECT * ORDER BY level ASC LIMIT 100 OFFSET 0")

        self.assertEqual(mock_logger.debug.call_count, 3)
        mock_logger.warning.assert_not_called()
        mock_logger.error.assert_not_called()

    def test_for_field_enum_false_preserves_full_output_and_admin_routes(self):
        """for_field_enum=False 与不传参数输出一致，且管理端预期路由展示完整信息。"""
        from apps.log_admin_resource.handlers.index_set_route import _build_expected_routes

        index_set = self._build_index_set(STORAGE_CLUSTER_TYPE)
        alias = {"field_name": "log", "query_alias": "message"}
        index_set.query_alias_settings = [alias]
        index_set.save(update_fields=["query_alias_settings"])
        LogIndexSetData.objects.create(
            index_set_id=index_set.index_set_id,
            result_table_id="591_xx",
            scenario_id=Scenario.LOG,
            bk_biz_id=2,
            storage_cluster_id=STORAGE_CLUSTER_ID,
            apply_status=LogIndexSetData.Status.NORMAL,
        )

        with (
            patch("apps.log_search.handlers.index_set.StorageHandler") as mock_storage,
            patch(
                "apps.log_admin_resource.handlers.index_set_route.IndexSetHandler.get_rt_alias_settings",
                return_value=({"591_xx": [alias]}, {}),
            ) as mock_alias_settings,
        ):
            mock_storage.return_value.get_cluster_info_by_id.return_value = {"cluster_type": "elasticsearch"}
            default_full = BaseIndexSetHandler.get_index_set_table_info_list(index_set, is_analysis=False)
            explicit_false = BaseIndexSetHandler.get_index_set_table_info_list(
                index_set, is_analysis=False, for_field_enum=False
            )
            routes = _build_expected_routes(index_set)

        self.assertEqual(default_full, explicit_false)
        info = explicit_false[0]
        self.assertEqual(info["storage_type"], "elasticsearch")
        self.assertEqual(info["query_alias_settings"], [alias])
        self.assertEqual([option["name"] for option in info["options"]], ["time_field", "need_add_time"])
        self.assertEqual(len(routes), 1)
        self.assertEqual(routes[0]["data_label"], f"bklog_index_set_{index_set.index_set_id}")
        route_info = routes[0]["table_info"][0]
        self.assertEqual(route_info["table_id"], info["table_id"])
        self.assertEqual(route_info["storage_type"], info["storage_type"])
        self.assertEqual(route_info["query_alias_settings"], info["query_alias_settings"])
        self.assertEqual(route_info["options"], info["options"])
        mock_alias_settings.assert_called_once_with(index_set.index_set_id, [alias])


class TestReviewRouteSnapshotFixes(TestCase):
    """路由重建、成员移除与构造阶段的快照失效行为。"""

    def _build_group_and_child(self):
        group = LogIndexSet.objects.create(
            index_set_name="review_snapshot_group",
            space_uid=SPACE_UID,
            scenario_id=Scenario.ES,
            is_group=True,
        )
        child = LogIndexSet.objects.create(
            index_set_name="review_snapshot_child",
            space_uid=SPACE_UID,
            scenario_id=Scenario.ES,
        )
        LogIndexSetData.objects.create(
            index_set_id=group.index_set_id,
            result_table_id=str(child.index_set_id),
            scenario_id=Scenario.ES,
            bk_biz_id=2,
            type=IndexSetDataType.INDEX_SET.value,
            apply_status=LogIndexSetData.Status.NORMAL,
        )
        LogIndexSetData.objects.create(
            index_set_id=child.index_set_id,
            result_table_id=f"rt_{child.index_set_id}",
            scenario_id=Scenario.ES,
            bk_biz_id=2,
            apply_status=LogIndexSetData.Status.NORMAL,
        )
        return group, child

    @staticmethod
    def _set_route_snapshot(index_set):
        index_set.fields_snapshot = {
            LogIndexSet.GREP_ROUTE_FIELDS_SNAPSHOT_KEY: {
                "route_data_label": f"bklog_index_set_{index_set.index_set_id}",
                "route_signature": index_set.get_grep_route_signature(),
                "table_ids_hash": "review",
                "table_count": 1,
                "time_field": "dtEventTimeStamp",
                "fields": [{"field_name": "gseIndex", "field_type": "long", "es_doc_values": True}],
            }
        }
        index_set.save(update_fields=["fields_snapshot"])

    @staticmethod
    def _has_route_snapshot(index_set):
        index_set.refresh_from_db()
        return LogIndexSet.GREP_ROUTE_FIELDS_SNAPSHOT_KEY in (index_set.fields_snapshot or {})

    @staticmethod
    def _sync_router(index_set):
        with (
            patch("apps.log_search.handlers.index_set.TransferApi.bulk_create_or_update_log_router", return_value={}),
            patch("apps.log_search.handlers.index_set.TransferApi.clean_log_router", return_value={}),
        ):
            BaseIndexSetHandler.sync_router(index_set)

    def test_sync_router_group_rebuild_keeps_child_route_snapshot(self):
        group, child = self._build_group_and_child()
        self._set_route_snapshot(group)
        self._set_route_snapshot(child)

        self._sync_router(group)

        self.assertFalse(self._has_route_snapshot(group))
        self.assertTrue(self._has_route_snapshot(child))
        self.assertIsNone(group.get_grep_route_fields_snapshot(f"bklog_index_set_{group.index_set_id}"))
        self.assertEqual(
            child.get_grep_route_fields_snapshot(f"bklog_index_set_{child.index_set_id}")["fields"],
            [{"field_name": "gseIndex", "field_type": "long", "es_doc_values": True}],
        )

    def test_sync_router_child_rebuild_invalidates_parent_route_snapshot(self):
        group, child = self._build_group_and_child()
        self._set_route_snapshot(group)
        self._set_route_snapshot(child)

        self._sync_router(child)

        self.assertFalse(self._has_route_snapshot(group))
        self.assertFalse(self._has_route_snapshot(child))
        self.assertIsNone(group.get_grep_route_fields_snapshot(f"bklog_index_set_{group.index_set_id}"))
        self.assertIsNone(child.get_grep_route_fields_snapshot(f"bklog_index_set_{child.index_set_id}"))

    def test_sync_router_child_without_parent_keeps_other_snapshots(self):
        group, child = self._build_group_and_child()
        self._set_route_snapshot(group)
        self._set_route_snapshot(child)
        other = LogIndexSet.objects.create(
            index_set_name="review_snapshot_other", space_uid=SPACE_UID, scenario_id=Scenario.ES
        )
        self._set_route_snapshot(other)

        LogIndexSetData.objects.filter(index_set_id=group.index_set_id).delete()
        self._sync_router(child)

        self.assertFalse(self._has_route_snapshot(child))
        self.assertIsNone(child.get_grep_route_fields_snapshot(f"bklog_index_set_{child.index_set_id}"))
        self.assertTrue(self._has_route_snapshot(other))
        self.assertEqual(
            other.get_grep_route_fields_snapshot(f"bklog_index_set_{other.index_set_id}")["fields"],
            [{"field_name": "gseIndex", "field_type": "long", "es_doc_values": True}],
        )

    def test_remove_child_index_sets_clears_parent_snapshot_before_commit(self):
        from apps.log_search.handlers.index_group import IndexGroupHandler

        group, child = self._build_group_and_child()
        self._set_route_snapshot(group)

        with (
            patch("apps.log_search.handlers.index_set.TransferApi.bulk_create_or_update_log_router", return_value={}),
            patch("apps.log_search.handlers.index_set.TransferApi.clean_log_router", return_value={}),
            patch.object(
                BaseIndexSetHandler,
                "sync_router",
                side_effect=AssertionError("on_commit callback should not run before commit"),
            ),
        ):
            IndexGroupHandler(index_set_id=group.index_set_id).remove_child_index_sets([child.index_set_id])

        group.refresh_from_db()
        self.assertNotIn(LogIndexSet.GREP_ROUTE_FIELDS_SNAPSHOT_KEY, group.fields_snapshot)
        self.assertIsNone(group.get_grep_route_fields_snapshot(f"bklog_index_set_{group.index_set_id}"))

    def test_remove_child_index_sets_on_commit_callback_is_idempotent(self):
        from apps.log_search.handlers.index_group import IndexGroupHandler

        group, child = self._build_group_and_child()
        self._set_route_snapshot(group)
        original_bulk_update = LogIndexSet.objects.bulk_update

        with (
            patch("apps.log_search.handlers.index_set.TransferApi.bulk_create_or_update_log_router", return_value={}),
            patch("apps.log_search.handlers.index_set.TransferApi.clean_log_router", return_value={}),
            patch.object(LogIndexSet.objects, "bulk_update", wraps=original_bulk_update) as mock_bulk_update,
            patch.object(
                LogIndexSet,
                "invalidate_grep_route_fields_snapshots",
                wraps=LogIndexSet.invalidate_grep_route_fields_snapshots,
            ) as mock_invalidate,
        ):
            with self.captureOnCommitCallbacks(execute=True):
                IndexGroupHandler(index_set_id=group.index_set_id).remove_child_index_sets([child.index_set_id])

        group.refresh_from_db()
        self.assertNotIn(LogIndexSet.GREP_ROUTE_FIELDS_SNAPSHOT_KEY, group.fields_snapshot)
        self.assertEqual(mock_bulk_update.call_count, 1)
        self.assertEqual(mock_invalidate.call_count, 2)
        self.assertEqual(
            [call_item.args[0] for call_item in mock_invalidate.call_args_list],
            [[group.index_set_id], {group.index_set_id}],
        )

    def _build_native_doris_index_set(self):
        collector_config = CollectorConfig.objects.create(
            table_id="591_review_native",
            bk_biz_id=2,
            collector_config_name="review_native",
            collector_scenario_id="log",
            category_id="other_rt",
            storage_cluster_type=DORIS_CLUSTER_TYPE,
        )
        index_set = LogIndexSet.objects.create(
            index_set_name="review_native",
            space_uid=SPACE_UID,
            scenario_id=Scenario.LOG,
            collector_config_id=collector_config.collector_config_id,
        )
        collector_config.index_set_id = index_set.index_set_id
        collector_config.save(update_fields=["index_set_id"])
        return index_set

    def test_chart_handler_skips_native_doris_batch_when_manual_doris(self):
        index_set = LogIndexSet.objects.create(
            index_set_name="review_manual_doris",
            space_uid=SPACE_UID,
            scenario_id=Scenario.ES,
            support_doris=True,
            doris_table_id="591_review.__doris__",
        )

        with patch(
            "apps.log_search.models.LogIndexSet.batch_get_is_native_doris", side_effect=AssertionError("unexpected")
        ):
            handler = ChartHandler.get_instance(index_set_id=index_set.index_set_id, mode="sql")

        self.assertEqual(handler.grep_query_data_label, LogIndexSet.get_analysis_data_label(index_set.index_set_id))
        self.assertIs(handler.pagination_order_disabled, False)

    def test_chart_handler_skips_native_doris_batch_when_unsupported(self):
        index_set = LogIndexSet.objects.create(
            index_set_name="review_plain_es", space_uid=SPACE_UID, scenario_id=Scenario.ES
        )

        with patch(
            "apps.log_search.models.LogIndexSet.batch_get_is_native_doris", side_effect=AssertionError("unexpected")
        ):
            handler = ChartHandler.get_instance(index_set_id=index_set.index_set_id, mode="sql")

        self.assertIs(handler.is_support_sql_and_grep, False)
        self.assertIs(handler.pagination_order_disabled, False)
        with self.assertRaises(IndexSetDorisQueryException):
            handler.fetch_grep_query_data({})
        with self.assertRaises(IndexSetDorisQueryException):
            handler.fetch_grep_query_total({})

    def test_chart_handler_keeps_native_doris_batch_for_supported_index_set(self):
        index_set = self._build_native_doris_index_set()

        with patch(
            "apps.log_search.models.LogIndexSet.batch_get_is_native_doris",
            return_value={index_set.index_set_id: True},
        ) as mock_native:
            handler = ChartHandler.get_instance(index_set_id=index_set.index_set_id, mode="sql")

        mock_native.assert_called_once_with([index_set.index_set_id])
        self.assertEqual(handler.grep_query_data_label, f"bklog_index_set_{index_set.index_set_id}")
        self.assertIs(handler.pagination_order_disabled, False)
