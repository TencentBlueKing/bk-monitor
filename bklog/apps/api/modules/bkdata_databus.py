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

from django.conf import settings
from django.utils.translation import gettext_lazy as _

from apps.api.base import DataAPI
from apps.api.modules.utils import add_esb_info_before_request_for_bkdata_user, biz_to_tenant_getter
from apps.exceptions import BaseTenantInfoException
from apps.utils import build_auth_args
from apps.utils.local import get_request, get_request_tenant_id
from config.domains import DATABUS_APIGATEWAY_ROOT, DATABUS_APIGATEWAY_ROOT_V4


def _get_clean_debug_tenant_id(params):
    request = get_request(peaceful=True)
    if params.get("no_request") or not build_auth_args(request).get("bk_token"):
        return get_request_tenant_id()
    if not settings.ENABLE_MULTI_TENANT_MODE:
        return "default"
    tenant_id = getattr(getattr(request, "user", None), "tenant_id", "")
    if not tenant_id:
        raise BaseTenantInfoException(_("清洗预览无法获取当前用户的租户 ID"))
    return tenant_id


class _BkDataDatabusApi:
    MODULE = _("计算平台总线模块")

    @property
    def use_apigw(self):
        return settings.USE_APIGW

    def _build_url(self, new_path, old_path):
        return (
            f"{settings.PAAS_API_HOST}/api/bk-base/{settings.ENVIRONMENT}/v3/databus/{new_path}"
            if self.use_apigw
            else f"{DATABUS_APIGATEWAY_ROOT}{old_path}"
        )

    def _build_v4_url(self, new_path, old_path):
        return (
            f"{settings.PAAS_API_HOST}/api/bk-base/{settings.ENVIRONMENT}/v4/databus/{new_path}"
            if self.use_apigw
            else f"{DATABUS_APIGATEWAY_ROOT_V4 or DATABUS_APIGATEWAY_ROOT}{old_path}"
        )

    def __init__(self):
        self.get_config_db_list = DataAPI(
            method="GET",
            url=self._build_url("data_storages/", "data_storages/"),
            module=self.MODULE,
            description="获取数据入库列表",
            default_return_value=None,
            before_request=add_esb_info_before_request_for_bkdata_user,
            cache_time=60,
            bk_tenant_id=biz_to_tenant_getter(),
        )
        self.databus_data_storages_post = DataAPI(
            method="POST",
            url=self._build_url("data_storages/", "data_storages/"),
            module=self.MODULE,
            description="创建入库",
            default_return_value=None,
            before_request=add_esb_info_before_request_for_bkdata_user,
            cache_time=60,
            bk_tenant_id=biz_to_tenant_getter(),
        )
        self.databus_data_storages_put = DataAPI(
            method="PUT",
            url=self._build_url("data_storages/{result_table_id}/", "data_storages/{result_table_id}/"),
            module=self.MODULE,
            description="更新入库",
            url_keys=["result_table_id"],
            default_return_value=None,
            before_request=add_esb_info_before_request_for_bkdata_user,
            cache_time=60,
            bk_tenant_id=biz_to_tenant_getter(),
        )

        self.get_cleans = DataAPI(
            method="GET",
            url=self._build_url("cleans/", "cleans/"),
            module=self.MODULE,
            description="获取清洗配置列表",
            default_return_value=None,
            before_request=add_esb_info_before_request_for_bkdata_user,
            bk_tenant_id=biz_to_tenant_getter(),
        )
        self.get_clean = DataAPI(
            method="GET",
            url=self._build_url("cleans/{processing_id}/", "cleans/{processing_id}/"),
            module=self.MODULE,
            url_keys=["processing_id"],
            description="获取清洗配置详情",
            default_return_value=None,
            before_request=add_esb_info_before_request_for_bkdata_user,
            bk_tenant_id=biz_to_tenant_getter(),
        )
        self.databus_cleans_post = DataAPI(
            method="POST",
            url=self._build_url("cleans/", "cleans/"),
            module=self.MODULE,
            description="创建清洗配置",
            default_return_value=None,
            before_request=add_esb_info_before_request_for_bkdata_user,
            bk_tenant_id=biz_to_tenant_getter(),
        )
        self.databus_cleans_put = DataAPI(
            method="PUT",
            url=self._build_url("cleans/{processing_id}/", "cleans/{processing_id}/"),
            module=self.MODULE,
            url_keys=["processing_id"],
            description="更新清洗配置",
            default_return_value=None,
            before_request=add_esb_info_before_request_for_bkdata_user,
            bk_tenant_id=biz_to_tenant_getter(),
        )
        self.databus_clean_debug = DataAPI(
            method="POST",
            url=self._build_v4_url("clean/debug/", "clean/debug/"),
            module=self.MODULE,
            description="清洗配置调试",
            default_return_value=None,
            before_request=add_esb_info_before_request_for_bkdata_user,
            bk_tenant_id=_get_clean_debug_tenant_id,
        )
        self.post_tasks = DataAPI(
            method="POST",
            url=self._build_url("tasks/", "tasks/"),
            module=self.MODULE,
            description="创建清洗分发任务",
            default_return_value=None,
            before_request=add_esb_info_before_request_for_bkdata_user,
            bk_tenant_id=biz_to_tenant_getter(lambda p: p["result_table_id"].split("_", 1)[0]),
        )
        self.get_tasks = DataAPI(
            method="GET",
            url=self._build_url("tasks/{result_table_id}/", "tasks/{result_table_id}/"),
            module=self.MODULE,
            url_keys=["result_table_id"],
            description="获取清洗分发任务",
            default_return_value=None,
            before_request=add_esb_info_before_request_for_bkdata_user,
            bk_tenant_id=biz_to_tenant_getter(lambda p: p["result_table_id"].split("_", 1)[0]),
        )
        self.delete_tasks = DataAPI(
            method="DELETE",
            url=self._build_url("tasks/{result_table_id}/", "tasks/{result_table_id}/"),
            module=self.MODULE,
            url_keys=["result_table_id"],
            description="停止清洗，分发任务",
            default_return_value=None,
            before_request=add_esb_info_before_request_for_bkdata_user,
            bk_tenant_id=biz_to_tenant_getter(lambda p: p["result_table_id"].split("_", 1)[0]),
        )
        self.get_raw_data_tail = DataAPI(
            method="GET",
            url=self._build_url("rawdatas/{raw_data_id}/tail/", "rawdatas/{raw_data_id}/tail/"),
            module=self.MODULE,
            url_keys=["raw_data_id"],
            description="获取源数据最新采样",
            default_return_value=None,
            before_request=add_esb_info_before_request_for_bkdata_user,
            bk_tenant_id=biz_to_tenant_getter(),
        )
        self.get_raw_data_badmsg = DataAPI(
            method="GET",
            url=self._build_url("rawdatas/{raw_data_id}/badmsg/", "rawdatas/{raw_data_id}/badmsg/"),
            module=self.MODULE,
            url_keys=["raw_data_id"],
            description="获取源数据最近清洗异常样本",
            default_return_value=None,
            before_request=add_esb_info_before_request_for_bkdata_user,
            bk_tenant_id=biz_to_tenant_getter(),
        )
        self.get_result_table = DataAPI(
            method="GET",
            url=self._build_url("result_tables/{result_table_id}/", "result_tables/{result_table_id}/"),
            module=self.MODULE,
            url_keys=["result_table_id"],
            description="获取结果表详情",
            default_return_value=None,
            before_request=add_esb_info_before_request_for_bkdata_user,
            bk_tenant_id=biz_to_tenant_getter(lambda p: p["result_table_id"].split("_", 1)[0]),
        )
        self.get_result_table_tail = DataAPI(
            method="GET",
            url=self._build_url("result_tables/{result_table_id}/tail/", "result_tables/{result_table_id}/tail/"),
            module=self.MODULE,
            url_keys=["result_table_id"],
            description="获取结果表最新采样",
            default_return_value=None,
            before_request=add_esb_info_before_request_for_bkdata_user,
            bk_tenant_id=biz_to_tenant_getter(lambda p: p["result_table_id"].split("_", 1)[0]),
        )


BkDataDatabusApi = _BkDataDatabusApi()
