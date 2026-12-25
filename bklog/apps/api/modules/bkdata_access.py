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

import json

from django.conf import settings

"""
Access 部署 + 采集模块
"""

from django.utils.translation import gettext_lazy as _  # noqa

from apps.api.base import DataAPI  # noqa
from apps.api.modules.utils import (
    add_esb_info_before_request_for_bkdata_user,
    biz_to_tenant_getter,
    build_bkdata_gateway_url,
)  # noqa
from apps.utils import build_auth_args
from apps.utils.local import get_request
from config.domains import ACCESS_APIGATEWAY_ROOT


class _NamespaceListAPI(DataAPI):
    EXCLUDE_URL_KEYS = True
    VERIFY_TLS = True

    def _send(self, params, timeout, request_id, request_cookies, bk_tenant_id):
        request = get_request()
        auth = build_auth_args(request)
        if ticket := request.COOKIES.get("bk_ticket"):
            auth["bk_ticket"] = ticket
        # 仅在发送时附加用户登录态，避免其进入查询串、缓存键和请求参数日志。
        params = {**params, "X-Bkapi-Authorization": json.dumps(auth)}
        return super()._send(params, timeout, request_id, request_cookies, bk_tenant_id)


class _BkDataAccessApi:
    MODULE = _("数据平台接入模块")

    @property
    def use_apigw(self):
        return settings.USE_APIGW

    def _build_url(self, new_path, old_path=None):
        if old_path is None:
            return build_bkdata_gateway_url(new_path)
        if not self.use_apigw:
            return f"{ACCESS_APIGATEWAY_ROOT}{old_path}"
        return f"{settings.PAAS_API_HOST}/api/bk-base/{settings.ENVIRONMENT}/{new_path}"

    def __init__(self):
        self.list_namespaces = _NamespaceListAPI(
            method="GET",
            url=self._build_url("v4/tenants/{tenant}/namespaces"),
            no_query_params=True,
            use_implicit_user_auth=False,
            url_keys=["tenant"],
            header_keys=["X-Bkapi-Authorization"],
            module=self.MODULE,
            description=_("查询数据平台命名空间"),
        )
        resource_path = (
            "tenants/{tenant}/namespaces/{namespace}/{kind}/{name}/"
            if settings.ENABLE_MULTI_TENANT_MODE
            else "namespaces/{namespace}/{kind}/{name}/"
        )
        self.get_datalink_resource = DataAPI(
            method="GET",
            url=self._build_url(f"v4/{resource_path}"),
            module=self.MODULE,
            description="查询数据链路资源",
            before_request=add_esb_info_before_request_for_bkdata_user,
            url_keys=["tenant", "namespace", "kind", "name"]
            if settings.ENABLE_MULTI_TENANT_MODE
            else ["namespace", "kind", "name"],
        )
        self.apply_datalink = DataAPI(
            method="POST",
            url=self._build_url("v4/apply/"),
            module=self.MODULE,
            description=_("更新数据平台链路配置"),
            before_request=add_esb_info_before_request_for_bkdata_user,
        )
        self.list_raw_data = DataAPI(
            method="GET",
            url=self._build_url("v3/access/rawdata/", "rawdata/"),
            module=self.MODULE,
            description="源数据列表",
            before_request=add_esb_info_before_request_for_bkdata_user,
            after_request=None,
        )
        self.get_deploy_summary = DataAPI(
            method="GET",
            url=self._build_url("v3/access/deploy_plan/{raw_data_id}/", "deploy_plan/{raw_data_id}/"),
            module=self.MODULE,
            description="查询部署计划",
            before_request=add_esb_info_before_request_for_bkdata_user,
            after_request=None,
            url_keys=["raw_data_id"],
            cache_time=60,
            bk_tenant_id=biz_to_tenant_getter(),
        )
        self.stop_collectorhub = DataAPI(
            method="POST",
            url=self._build_url("v3/access/collectorhub/{raw_data_id}/stop/", "collectorhub/{raw_data_id}/stop/"),
            module=self.MODULE,
            description="停止单个采集器",
            before_request=add_esb_info_before_request_for_bkdata_user,
            url_keys=["raw_data_id"],
            after_request=None,
        )
        self.deploy_plan_post = DataAPI(
            method="POST",
            url=self._build_url("v3/access/deploy_plan/", "deploy_plan/"),
            module=self.MODULE,
            description="创建部署计划",
            before_request=add_esb_info_before_request_for_bkdata_user,
            after_request=None,
            bk_tenant_id=biz_to_tenant_getter(),
        )
        self.deploy_plan_put = DataAPI(
            method="PUT",
            url=self._build_url("v3/access/deploy_plan/{raw_data_id}/", "deploy_plan/{raw_data_id}/"),
            module=self.MODULE,
            description="更新部署计划",
            before_request=add_esb_info_before_request_for_bkdata_user,
            after_request=None,
            url_keys=["raw_data_id"],
            bk_tenant_id=biz_to_tenant_getter(),
        )


BkDataAccessApi = _BkDataAccessApi()
