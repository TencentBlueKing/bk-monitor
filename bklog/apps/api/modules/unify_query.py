"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2021 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

"""
UNIFYQUERY 模块，调用接口汇总
"""

import copy
import json

from django.utils.translation import gettext_lazy as _  # noqa

from apps.api.base import DataAPI  # noqa
from apps.api.modules.utils import add_esb_info_before_request, biz_to_tenant_getter  # noqa
from apps.feature_toggle.handlers.toggle import FeatureToggleObject
from apps.feature_toggle.plugins.constants import DORIS_DIRECT_QUERY
from apps.utils.local import get_request, get_request_tenant_id
from bkm_space.utils import bk_biz_id_to_space_uid, space_uid_to_bk_biz_id
from config.domains import UNIFYQUERY_APIGATEWAY_ROOT  # noqa

QUERY_USERNAME_HEADER = "X-Bk-Query-Username"
QUERY_FLAGS_HEADER = "X-Bk-Query-Flags"
DORIS_DIRECT_QUERY_FLAGS = json.dumps({"doris_direct_query": True}, separators=(",", ":"))


def _resolve_space_biz_id(space_uid: str) -> int | None:
    try:
        return space_uid_to_bk_biz_id(space_uid)
    except Exception:
        # 灰度反查可能回源 metadata，失败时仍按原路径查询。
        return None


def _doris_direct_query_enabled(params: dict) -> bool:
    raw_biz_id = params.get("bk_biz_id")
    space_uid = params.get("space_uid")
    if not raw_biz_id and isinstance(space_uid, str) and space_uid:
        return FeatureToggleObject.switch(DORIS_DIRECT_QUERY, biz_id=lambda: _resolve_space_biz_id(space_uid))
    try:
        biz_id = int(raw_biz_id) if raw_biz_id else None
    except (TypeError, ValueError):
        return False
    return FeatureToggleObject.switch(DORIS_DIRECT_QUERY, biz_id=biz_id)


class ScrollQueryParams(dict):
    """直查标志参与 UQ 滚动会话标识，整次导出沿用首批的灰度结果。"""

    def __init__(self, base_dict: dict):
        super().__init__(copy.deepcopy(base_dict))
        # 仅保存在对象属性上，避免被外部请求体指定或传入 UQ。
        self.doris_direct_query = _doris_direct_query_enabled(self)

    def copy(self):
        return copy.copy(self)


class _UnifyQueryDataAPI(DataAPI):
    def _send_request(self, params, timeout, request_id, request_cookies, bk_tenant_id):
        from apps.log_search.models import Space

        # Web 接口可直接传入请求体，只有本次按业务确定的后台身份可以作为执行账号。
        params = params.copy()
        params.pop(QUERY_USERNAME_HEADER, None)
        params.pop("_use_backend_query_username", None)
        if (
            params.get("bk_biz_id")
            and not bk_tenant_id
            and not params.get("bk_tenant_id")
            and "bk_username" not in params
            and get_request(peaceful=True) is None
        ):
            # 网关鉴权和 UQ 共用同一次空间查询。空间缺失时保留原来的网关租户回退。
            tenant = Space.get_tenant_id(bk_biz_id=params["bk_biz_id"], is_need_default=False)
            params["_use_backend_query_username"] = bool(tenant)
            bk_tenant_id = tenant or get_request_tenant_id()
        elif not bk_tenant_id and "bk_biz_id" not in params and params.get("space_uid"):
            # 场景检索可仅传空间，DataAPI 在 before_request 前就会解析租户。
            bk_tenant_id = Space.get_tenant_id(space_uid=params["space_uid"])
        return super()._send_request(params, timeout, request_id, request_cookies, bk_tenant_id)


def add_unify_query_header_before(params):
    use_backend_username = params.pop("_use_backend_query_username", False) is True
    # 请求体中的同名字段会被 DataAPI 透传为请求头，先清理掉，仅由灰度配置统一注入。
    params.pop(QUERY_FLAGS_HEADER, None)
    direct_query = (
        params.doris_direct_query if isinstance(params, ScrollQueryParams) else _doris_direct_query_enabled(params)
    )
    params = add_esb_info_before_request(params)
    raw_biz_id = params.get("bk_biz_id")
    space_uid = None
    if raw_biz_id:
        space_uid = bk_biz_id_to_space_uid(raw_biz_id)
        if space_uid:
            params["X-Bk-Scope-Space-Uid"] = space_uid
    else:
        params["X-Bk-Scope-Skip-Space"] = "skip"

    if direct_query:
        params[QUERY_FLAGS_HEADER] = DORIS_DIRECT_QUERY_FLAGS

    request = get_request(peaceful=True)
    username = getattr(getattr(request, "user", None), "username", "")
    if use_backend_username and space_uid:
        account = params.get("bk_username")
        if (
            isinstance(account, str)
            and account
            and account.isascii()
            and account.isprintable()
            and account.strip() == account
        ):
            params[QUERY_USERNAME_HEADER] = account

    # 后台分片导出可显式传独立来源 Name，隔离 UQ 的滚动会话；普通查询沿用用户／backend 来源。
    if username:
        params.setdefault("Bk-Query-Source", f"username:{username}")
    else:
        params.setdefault("Bk-Query-Source", "backend")

    return params


def add_data_after_request(response_data):
    result = response_data.pop("result", True)
    data = {"data": response_data, "result": result}
    return data


class _UnifyQueryApi:
    MODULE = _("UNIFYQUERY模块")

    HEADER_KEYS = [
        "X-Bk-Scope-Skip-Space",
        "X-Bk-Scope-Space-Uid",
        "Bk-Query-Source",
        QUERY_USERNAME_HEADER,
        QUERY_FLAGS_HEADER,
    ]

    def __init__(self):
        self.query_ts = _UnifyQueryDataAPI(
            method="POST",
            url=UNIFYQUERY_APIGATEWAY_ROOT + "query/ts/",
            module=self.MODULE,
            description="时序型检索",
            after_request=add_data_after_request,
            header_keys=self.HEADER_KEYS,
            before_request=add_unify_query_header_before,
            bk_tenant_id=biz_to_tenant_getter(),
        )
        self.query_ts_reference = _UnifyQueryDataAPI(
            method="POST",
            url=UNIFYQUERY_APIGATEWAY_ROOT + "query/ts/reference/",
            module=self.MODULE,
            description="非时序型检索",
            after_request=add_data_after_request,
            header_keys=self.HEADER_KEYS,
            before_request=add_unify_query_header_before,
            bk_tenant_id=biz_to_tenant_getter(),
        )
        self.query_ts_raw = _UnifyQueryDataAPI(
            method="POST",
            url=UNIFYQUERY_APIGATEWAY_ROOT + "query/ts/raw/",
            module=self.MODULE,
            description="时序型检索原始日志",
            after_request=add_data_after_request,
            header_keys=self.HEADER_KEYS,
            before_request=add_unify_query_header_before,
            bk_tenant_id=biz_to_tenant_getter(),
        )
        self.query_ts_raw_with_scroll = _UnifyQueryDataAPI(
            method="POST",
            url=UNIFYQUERY_APIGATEWAY_ROOT + "query/ts/raw_with_scroll/",
            module=self.MODULE,
            description="滚动检索原始数据",
            after_request=add_data_after_request,
            header_keys=self.HEADER_KEYS,
            before_request=add_unify_query_header_before,
            bk_tenant_id=biz_to_tenant_getter(),
        )
        self.query_field_map = _UnifyQueryDataAPI(
            method="POST",
            url=UNIFYQUERY_APIGATEWAY_ROOT + "query/ts/info/field_map/",
            module=self.MODULE,
            description="获取字段列表",
            after_request=add_data_after_request,
            header_keys=self.HEADER_KEYS,
            before_request=add_unify_query_header_before,
            bk_tenant_id=biz_to_tenant_getter(),
        )
