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
from unittest import TestCase

from alarm_backends.core.api_cache.library import cmdb_api_list
from api.cmdb import client as cmdb_client


class TestApiCacheSupplierAccountCompat(TestCase):
    def test_api_cache_cmdb_api_list_excludes_supplier_account(self):
        tasks = cmdb_api_list(2)
        internal_tasks = [t for t in tasks if t["api"] is cmdb_client.get_biz_internal_module]
        self.assertEqual(len(internal_tasks), 1)
        self.assertNotIn("bk_supplier_account", internal_tasks[0]["kwargs"])
