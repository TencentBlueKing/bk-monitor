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


def _normalize_bk_biz_id(raw_bk_biz_id) -> int | None:
    if isinstance(raw_bk_biz_id, bool) or raw_bk_biz_id is None:
        return None
    if isinstance(raw_bk_biz_id, int):
        return raw_bk_biz_id or None
    if isinstance(raw_bk_biz_id, str):
        value = raw_bk_biz_id.strip()
        if not value:
            return None
        try:
            return int(value) or None
        except ValueError:
            return None
    return None


def _parse_biz_id_set(raw_list) -> set[int]:
    if not isinstance(raw_list, list | tuple | set):
        return set()
    result = set()
    for item in raw_list:
        biz_id = _normalize_bk_biz_id(item)
        if biz_id is not None:
            result.add(biz_id)
    return result


def _resolve_query_bk_biz_id(params: dict) -> int | None:
    bk_biz_id = _normalize_bk_biz_id(params.get("bk_biz_id"))
    if bk_biz_id is not None:
        return bk_biz_id
    space_uid = params.get("space_uid")
    if isinstance(space_uid, str) and space_uid:
        try:
            return _normalize_bk_biz_id(space_uid_to_bk_biz_id(space_uid))
        except Exception:  # pylint: disable=broad-except
            return None
    return None


def is_doris_direct_query_enabled(bk_biz_id: int | None) -> bool:
    toggle = FeatureToggleObject.toggle(DORIS_DIRECT_QUERY)
    if not toggle or toggle.status == "off":
        return False
    if toggle.status == "on":
        return True
    if toggle.status != "debug":
        return False

    # debug 模式仅按显式白名单/黑名单控制灰度，避免 dev/stag 下清空白名单意外全量放行。
    white_list = _parse_biz_id_set(toggle.biz_id_white_list)
    if white_list:
        return bk_biz_id is not None and bk_biz_id in white_list

    black_list = _parse_biz_id_set(toggle.biz_id_black_list)
    if black_list:
        return bk_biz_id is not None and bk_biz_id not in black_list

    return False


class _UnifyQueryDataAPI(DataAPI):
    def _send_request(self, params, timeout, request_id, request_cookies, bk_tenant_id):
        # Web 接口可直接传入请求体，只有本次按业务确定的后台身份可以作为执行账号。
        params = params.copy()
        params.pop(QUERY_USERNAME_HEADER, None)
        params.pop(QUERY_FLAGS_HEADER, None)
        params.pop("_use_backend_query_username", None)
        if (
            params.get("bk_biz_id")
            and not bk_tenant_id
            and not params.get("bk_tenant_id")
            and "bk_username" not in params
            and get_request(peaceful=True) is None
        ):
            from apps.log_search.models import Space

            # 网关鉴权和 UQ 共用同一次空间查询。空间缺失时保留原来的网关租户回退。
            tenant = Space.get_tenant_id(bk_biz_id=params["bk_biz_id"], is_need_default=False)
            params["_use_backend_query_username"] = bool(tenant)
            bk_tenant_id = tenant or get_request_tenant_id()
        return super()._send_request(params, timeout, request_id, request_cookies, bk_tenant_id)


def add_unify_query_header_before(params):
    use_backend_username = params.pop("_use_backend_query_username", False) is True
    params.pop(QUERY_FLAGS_HEADER, None)
    params = add_esb_info_before_request(params)
    space_uid = None
    if params.get("bk_biz_id"):
        space_uid = bk_biz_id_to_space_uid(params["bk_biz_id"])
        if space_uid:
            params["X-Bk-Scope-Space-Uid"] = space_uid
    else:
        params["X-Bk-Scope-Skip-Space"] = "skip"

    if is_doris_direct_query_enabled(_resolve_query_bk_biz_id(params)):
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
