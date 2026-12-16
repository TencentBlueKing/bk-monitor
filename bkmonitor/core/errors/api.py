# -*- coding: utf-8 -*-
"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""
"""
API请求错误
"""

import logging

from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy as _lazy

from core.errors import Error


class BKAPIError(Error):
    """
    蓝鲸规范接口返回错误
    """

    code = 3301001
    name = _lazy("API请求错误")

    def __init__(self, system_name: str = "", url: str = "", result=None):
        """
        :param result: 错误消息
        """
        message_tpl = _("请求系统'{system_name}'错误，")
        if not isinstance(result, dict):
            result = {"message": result}
        if result.get("code") is not None:
            message_tpl += _("返回错误码: {code}，")
        message_tpl += _("返回消息: {message}，")
        message_tpl += _("请求URL: {url}")

        self.data = result
        self.message = message_tpl.format(
            system_name=system_name, code=result.get("code"), url=url, message=result or _("空")
        )
        # 设置返回错误详情信息，适配新版错误样式
        self.set_details(
            exc_type=type(self).__name__,
            exc_code=result.get("code") or self.code,
            overview=_("请求系统'{system_name}'错误，").format(system_name=system_name),
            detail=result.get('message'),
            popup_message="warning",
        )


class DevopsNotDeployedError(BKAPIError):
    """
    蓝盾环境未部署错误
    """

    code = 3301002
    name = _lazy("蓝盾环境未部署")


class UnifyQueryLimitError(BKAPIError):
    """
    统一查询超出保护上限错误（兼容 BKAPIError 捕获，HTTP 400 语义并提供面向用户的收敛引导）
    """

    status_code = 400
    level = logging.WARNING
    code = 3301003
    name = _lazy("查询超出限制")
    QUERY_LIMIT_EXCEEDED_CODE = "QUERY_LIMIT_EXCEEDED"

    def __init__(self, system_name: str = "unify-query", url: str = "", result=None, guidance: str = ""):
        if not isinstance(result, dict):
            result = {"message": result}
        raw_message = result.get("error") or result.get("message") or ""
        guide = guidance or _(
            "查询条件或目标规模超出平台保护上限，请缩小查询范围（如减少动态分组主机数、缩短时间范围或按拓扑维度筛选）后重试。"
        )
        normalized = {
            **result,
            "code": result.get("code") or self.QUERY_LIMIT_EXCEEDED_CODE,
            "message": f"{guide}（{raw_message}）" if raw_message else guide,
        }
        super().__init__(system_name=system_name, url=url, result=normalized)
        self.message = normalized["message"]
        self.set_details(
            exc_type=type(self).__name__,
            exc_code=normalized["code"],
            overview=guide,
            detail=raw_message or guide,
            popup_message="warning",
        )
