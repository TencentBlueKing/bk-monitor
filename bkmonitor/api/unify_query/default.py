"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import json
import logging
import time
from urllib.parse import urljoin

import requests
from django.conf import settings
from rest_framework import serializers

from api.unify_query.query_user import (
    QUERY_USERNAME_HEADER,
    backend_query_batch,
    get_backend_query_username,
    get_query_username,
    in_backend_query_batch,
    strip_query_user_on_redirect,
)
from api.unify_query.relation_routing import (
    RELATION_MULTI_RESOURCE_PATH,
    RELATION_MULTI_RESOURCE_RANGE_PATH,
    RELATION_MULTI_RESOURCE_RANGE_V1BETA3_PATH,
    RELATION_MULTI_RESOURCE_V1BETA3_PATH,
    resolve_relation_query_path,
)
from bkm_space.api import SpaceApi
from bkm_space.utils import bk_biz_id_to_space_uid, parse_space_uid
from bkmonitor.utils.local import local
from bkmonitor.utils.request import get_request, get_request_tenant_id
from bkmonitor.utils.serializers import TenantIdField
from bkmonitor.utils.tenant import space_uid_to_bk_tenant_id
from core.drf_resource import Resource
from core.errors import api as api_errors
from core.errors.api import BKAPIError

logger = logging.getLogger("bkmonitor")


def get_unify_query_url(space_uid: str, query_source: str = ""):
    """
    根据空间ID与查询来源（如 strategy / username / backend）获取统一查询的URL
    """
    if not space_uid and not query_source:
        return settings.UNIFY_QUERY_URL

    space_type, space_id = parse_space_uid(space_uid) if space_uid else ("", "")
    source_type = query_source.split(":", 1)[0] if query_source else ""
    for routing_rule in settings.UNIFY_QUERY_ROUTING_RULES:
        url = routing_rule.get("url")
        if not url:
            continue

        match_keys = {
            "space_type": space_type,
            "space_id": space_id,
            "space_uid": space_uid,
            "source": source_type,
            "query_source": query_source,
        }

        # 至少存在一个匹配条件
        if not (set(match_keys.keys()) & set(routing_rule.keys())):
            continue

        # 匹配条件
        for key, value in match_keys.items():
            match_values = routing_rule.get(key)
            if match_values:
                if isinstance(match_values, int | str):
                    # 匹配条件是数字或者字符串，转换成列表
                    match_values = [str(match_values)]
                elif not isinstance(match_values, list):
                    # 匹配条件不是列表或者字符串，跳过
                    break

                if value not in match_values:
                    break
        else:
            return url

    return settings.UNIFY_QUERY_URL


class UnifyQueryAPIResource(Resource):
    """
    统一查询模块
    """

    method = ""
    path = ""
    v1beta3_path = ""

    def perform_request(self, params):
        request = get_request(peaceful=True)
        if request and hasattr(request, "user"):
            username = request.user.username
        else:
            username = getattr(local, "uq_source_username", "")

        bk_biz_id = None
        space_uid = ""
        if "space_uid" in params:
            space_uid = params["space_uid"]
        elif params.get("bk_biz_ids"):
            bk_biz_id = params.pop("bk_biz_ids")[0]
            space_uid = bk_biz_id_to_space_uid(bk_biz_id)
        elif request and request.biz_id:
            bk_biz_id = request.biz_id
            space_uid = bk_biz_id_to_space_uid(bk_biz_id)

        space = None
        is_global = False
        if space_uid:
            space = SpaceApi.get_space_detail(space_uid=space_uid)
            is_global = space.is_global if space else is_global
            if bk_biz_id is None and space:
                bk_biz_id = space.bk_biz_id

        # 设置租户ID
        bk_tenant_id = None
        if params.get("bk_tenant_id"):
            bk_tenant_id = params["bk_tenant_id"]
        elif space_uid:
            try:
                bk_tenant_id = space_uid_to_bk_tenant_id(space_uid)
            except ValueError:
                pass

        resource_tenant_id = bk_tenant_id
        if params.get("bk_tenant_id") and space_uid and settings.ENABLE_MULTI_TENANT_MODE:
            # 同时指定空间和租户时，仅在空间属于该租户时传递执行账号。
            if getattr(space, "bk_tenant_id", None) != bk_tenant_id:
                resource_tenant_id = None
        # 如果租户ID不存在，则使用请求的租户ID
        if not bk_tenant_id:
            bk_tenant_id = get_request_tenant_id(peaceful=True)

        request_path = resolve_relation_query_path(
            self.path,
            self.v1beta3_path,
            bk_biz_id,
        )

        headers = {}
        if space_uid is None or is_global:
            # 跨业务查询
            headers["X-Bk-Scope-Skip-Space"] = settings.APP_CODE
        elif space_uid:
            headers["X-Bk-Scope-Space-Uid"] = space_uid

        # 查询来源与执行账号独立。后台取数由任务上下文开启。
        query_tenant_id = params.pop("_query_tenant_id", None)
        headers["Bk-Query-Source"] = "backend"
        query_username = None
        if username:
            headers["Bk-Query-Source"] = f"username:{username}"
            # 后台仪表盘渲染按资源租户取执行账号，页面用户名只标识来源。
            if (
                resource_tenant_id
                and resource_tenant_id == getattr(request, "grafana_query_tenant_id", None)
                and resource_tenant_id == getattr(request.user, "tenant_id", None)
            ):
                if not hasattr(request, "grafana_query_username"):
                    with backend_query_batch():
                        request.grafana_query_username = get_backend_query_username(resource_tenant_id)
                query_username = request.grafana_query_username
        elif getattr(local, "strategy_id", None):
            headers["Bk-Query-Source"] = f"strategy:{local.strategy_id}"
            if resource_tenant_id and resource_tenant_id == getattr(local, "strategy_tenant_id", None):
                query_username = get_query_username(resource_tenant_id)
        elif in_backend_query_batch():
            # 跨业务统计按租户取数，既有租户头和实际空间归属优先。
            if query_tenant_id:
                if bk_tenant_id and query_tenant_id != bk_tenant_id:
                    resource_tenant_id = None
                elif (
                    space
                    and settings.ENABLE_MULTI_TENANT_MODE
                    and getattr(space, "bk_tenant_id", None) != query_tenant_id
                ):
                    resource_tenant_id = None
                elif space_uid is None or space_uid == bk_biz_id_to_space_uid(0):
                    bk_tenant_id = resource_tenant_id = query_tenant_id
            if resource_tenant_id:
                query_username = get_backend_query_username(resource_tenant_id)

        try:
            unify_query_base_url = get_unify_query_url(space_uid, query_source=headers["Bk-Query-Source"])
        except TypeError:
            # 兼容仅接受 space_uid 单参数的外部替换/测试桩。
            unify_query_base_url = get_unify_query_url(space_uid)
        url = urljoin(unify_query_base_url, request_path.format(**params))
        requests_params = {"method": self.method, "url": url, "headers": headers}

        if bk_tenant_id:
            headers["X-Bk-Tenant-Id"] = bk_tenant_id
        if query_username:
            headers[QUERY_USERNAME_HEADER] = query_username
            requests_params["hooks"] = {"response": strip_query_user_on_redirect}

        if self.method in ["PUT", "POST", "PATCH"]:
            requests_params["json"] = params
        elif self.method in ["GET", "HEAD", "DELETE"]:
            requests_params["params"] = params

        r = requests.request(timeout=60, **requests_params)

        result = r.status_code in [200, 204]
        if not result:
            try:
                err_data = json.loads(r.text)
            except (TypeError, ValueError):
                err_data = None
            limit_error_cls = getattr(api_errors, "UnifyQueryLimitError", None)
            if (
                limit_error_cls is not None
                and isinstance(err_data, dict)
                and err_data.get("code") == limit_error_cls.QUERY_LIMIT_EXCEEDED_CODE
            ):
                raise limit_error_cls(system_name="unify-query", url=url, result=err_data)
            raise BKAPIError(system_name="unify-query", url=url, result=r.text)

        data = r.json()
        if isinstance(data, dict) and self.path in ("/query/ts", "/query/ts/promql", "/query/ts/reference"):
            # 命名输出各自携带状态，顶层状态仅汇总其中一项。
            outputs = data.get("outputs")
            if not isinstance(outputs, list) or not outputs:
                outputs = [data]
            for output in outputs:
                if not isinstance(output, dict):
                    continue
                status = output.get("status")
                if isinstance(status, dict) and status.get("code") == "QUERY_TS_PARTIAL":
                    logger.warning(
                        "unify-query partial result: path=%s trace_id=%s reference=%s reason=%s",
                        self.path,
                        data.get("trace_id", ""),
                        output.get("reference_name", ""),
                        status.get("message", ""),
                    )
        return data


class QueryDataResource(UnifyQueryAPIResource):
    """
    查询数据

    返回示例：
    {
      "series": [
        {
          "name": "_result0",
          "metric_name": "system.cpu_summary.usage",
          "columns": ["_time", "_value", "bk_target_ip"],
          "types": ["time", "double", "string"],
          "group_keys": ["bk_target_ip"],
          "group_values": ["127.0.1.10"],
          "values": [
            [1657848000, 12.5, "127.0.1.11"],
            [1657848060, 13.1, "127.0.1.12"]
          ],
          "stat": {"avg": 12.8, "max": 13.1, "min": 12.5, "count": 2}
        }
      ],
      "status": {"series_limit_reached": false, "is_partial": false},
      "trace_id": "a1b2c3d4",
      "is_partial": false,
      "result_table_id": ["system.cpu_summary"]
    }

    """

    method = "POST"
    path = "/query/ts"

    def validate_request_data(self, request_data):
        params = super().validate_request_data(request_data)
        # 仅在后台批次保留内部查询对象的租户，避免把它写入 TS 请求正文。
        if in_backend_query_batch() and request_data.get("bk_tenant_id"):
            params["_query_tenant_id"] = request_data["bk_tenant_id"]
        return params

    class RequestSerializer(serializers.Serializer):
        query_list = serializers.ListField()
        metric_merge = serializers.CharField()
        start_time = serializers.CharField()
        end_time = serializers.CharField()
        step = serializers.CharField()
        space_uid = serializers.CharField(allow_null=True)
        down_sample_range = serializers.CharField(allow_blank=True)
        timezone = serializers.CharField(required=False)
        instant = serializers.BooleanField(required=False)
        not_time_align = serializers.BooleanField(label="是否不对齐时间窗口", required=False, default=False)
        response_contract = serializers.CharField(required=False)
        legacy_output_ref = serializers.CharField(required=False)
        output_list = serializers.ListField(child=serializers.DictField(), required=False)


class QueryRawResource(UnifyQueryAPIResource):
    """
    查询原始数据
    """

    method = "POST"
    path = "/query/ts/raw"

    class RequestSerializer(serializers.Serializer):
        query_list = serializers.ListField()
        metric_merge = serializers.CharField(required=False)
        start_time = serializers.CharField()
        end_time = serializers.CharField()
        step = serializers.CharField()
        limit = serializers.IntegerField(required=False, default=1)
        # from 是 Python 关键字，此处加下划线，真正请求时转回 _from
        _from = serializers.IntegerField(required=False, default=0)
        space_uid = serializers.CharField(allow_null=True)
        timezone = serializers.CharField(required=False)
        instant = serializers.BooleanField(required=False)
        order_by = serializers.ListField(allow_null=True, required=False, allow_empty=True)
        is_es_batch = serializers.BooleanField(required=False)
        allow_partial_es_results = serializers.BooleanField(required=False)

    def perform_request(self, params):
        params["from"] = params.pop("_from", 0)
        return super().perform_request(params)


class QueryRawWithScrollResource(QueryRawResource):
    """
    滚动查询原始数据
    """

    path = "/query/ts/raw_with_scroll"

    class RequestSerializer(QueryRawResource.RequestSerializer):
        clear_cache = serializers.BooleanField(required=False)


class QueryReferenceResource(UnifyQueryAPIResource):
    """
    查询原始数据
    """

    method = "POST"
    path = "/query/ts/reference"

    class RequestSerializer(serializers.Serializer):
        query_list = serializers.ListField()
        metric_merge = serializers.CharField()
        start_time = serializers.CharField()
        end_time = serializers.CharField()
        step = serializers.CharField()
        space_uid = serializers.CharField(allow_null=True)
        timezone = serializers.CharField(required=False)
        instant = serializers.BooleanField(required=False)
        order_by = serializers.ListField(allow_null=True, required=False, allow_empty=True)
        look_back_delta = serializers.CharField(required=False, default="1m")
        allow_partial_es_results = serializers.BooleanField(required=False)


class QueryClusterMetricsDataResource(UnifyQueryAPIResource):
    """
    查询数据
    """

    method = "POST"
    path = "/query/ts/cluster_metrics"

    class RequestSerializer(serializers.Serializer):
        query_list = serializers.ListField()
        metric_merge = serializers.CharField()
        start_time = serializers.CharField(required=False)
        end_time = serializers.CharField()
        step = serializers.CharField(required=False)
        timezone = serializers.CharField(required=False)
        instant = serializers.BooleanField(required=False)

        def validate(self, attrs):
            payload = json.dumps(attrs)
            if len(payload) > 16384:
                payload = f"{payload[:16384]}...(truncated, total={len(payload)} chars)"
            logger.info(f"ClusterMetrics Query: {payload}")
            return attrs


class QueryDataByPromqlResource(UnifyQueryAPIResource):
    """
    使用PromQL查询数据
    """

    method = "POST"
    path = "/query/ts/promql"

    class RequestSerializer(serializers.Serializer):
        bk_tenant_id = serializers.CharField(required=False)
        promql = serializers.CharField()
        match = serializers.CharField(default="", allow_blank=True, required=False)
        is_verify_dimensions = serializers.BooleanField(default=False)
        start = serializers.CharField()
        end = serializers.CharField()
        bk_biz_ids = serializers.ListField(child=serializers.CharField(), allow_empty=True, required=False)
        step = serializers.RegexField(required=False, regex=r"^\d+(ms|s|m|h|d|w|y)$")
        timezone = serializers.CharField(required=False)
        not_time_align = serializers.BooleanField(required=False)
        down_sample_range = serializers.CharField(allow_blank=True, required=False)
        # 背景：默认情况下，unify-query 会对查询结果进行时序对齐，叠加上 SaaS 默认 drop 最后一个数据点逻辑，会导致数据不准确，
        # 该默认行为对基于一段时间配置汇总数据的视图非常不友好，会出现较大的误差，或者直接无数据。
        #
        # e.g. 按流水线统计一段时间（近 3h）内（2025-07-14 18:48:39 ～ 2025-07-14 21:48:39）的运行次数：
        # 1）queryTs：
        # - ES 过滤时间范围：2025-07-14 17:59:59 ～ 2025-07-15 00:48:38
        # - 按 3h 进行分桶
        #
        # 返回数据点：
        # - 1752487200000（2025-07-14 18:00:00）, 130
        # - 1752498000000（2025-07-14 21:00:00）, 0（❌不完整周期，对齐后无数据。）
        #
        # 2）queryReference
        # - ES 过滤时间范围：2025-07-14 18:48:39 ～ 2025-07-14 21:48:39
        #
        # 返回数据点：
        # - 1752487200000（2025-07-14 18:00:00）, 130
        # - 1752498000000（2025-07-14 21:00:00）, 31（✅不完整周期，也能得到当前数量。）
        #
        # 在日志场景，如果希望保证数据准确性，且保留最新数据点，设置 reference=True 取消对数据的时序对齐，配合 SaaS 侧提供的
        # time_alignment=False 参数。
        reference = serializers.BooleanField(default=False, required=False)
        # 命名输出契约（UQ /query/ts/promql 支持后透传）：
        # response_contract / legacy_output_ref / output_list，与 /query/ts 的命名输出契约一致。
        response_contract = serializers.CharField(required=False)
        legacy_output_ref = serializers.CharField(required=False)
        output_list = serializers.ListField(child=serializers.DictField(), required=False)

        def validate(self, attrs):
            # 保持自包含，避免隔离 AST 加载 RequestSerializer 时依赖模块级辅助函数。
            payload = json.dumps(attrs)
            if len(payload) > 16384:
                payload = f"{payload[:16384]}...(truncated, total={len(payload)} chars)"
            logger.info(f"PROMQL_QUERY: {payload}")
            return attrs


class CheckQueryTsResource(UnifyQueryAPIResource):
    """
    结构化 QueryTs 解析预览
    """

    method = "POST"
    path = "/check/query/ts"

    class RequestSerializer(serializers.Serializer):
        query_list = serializers.ListField()
        start_time = serializers.CharField()
        end_time = serializers.CharField()
        metric_merge = serializers.CharField(required=False)
        step = serializers.CharField(required=False)
        order_by = serializers.ListField(child=serializers.CharField(), required=False, default=list)
        space_uid = serializers.CharField(allow_blank=True, allow_null=True, required=False)
        bk_tenant_id = TenantIdField(label="租户ID", prefer_request_tenant=False)
        timezone = serializers.CharField(required=False)
        instant = serializers.BooleanField(required=False, default=False)
        reference = serializers.BooleanField(required=False, default=False)
        not_time_align = serializers.BooleanField(required=False, default=False)
        limit = serializers.IntegerField(required=False, default=0)


class CheckQueryTsByPromqlResource(UnifyQueryAPIResource):
    """
    PromQL 解析预览
    """

    method = "POST"
    path = "/check/query/ts/promql"

    class RequestSerializer(serializers.Serializer):
        promql = serializers.CharField()
        start = serializers.CharField()
        end = serializers.CharField()
        step = serializers.CharField(required=False)
        instant = serializers.BooleanField(required=False, default=False)
        timezone = serializers.CharField(required=False)
        look_back_delta = serializers.CharField(allow_blank=True, required=False)
        reference = serializers.BooleanField(required=False, default=False)
        not_time_align = serializers.BooleanField(required=False, default=False)
        down_sample_range = serializers.CharField(allow_blank=True, required=False)
        space_uid = serializers.CharField(allow_blank=True, allow_null=True, required=False)
        bk_tenant_id = TenantIdField(label="租户ID", prefer_request_tenant=False)
        bk_biz_ids = serializers.ListField(child=serializers.CharField(), allow_empty=True, required=False)
        limit = serializers.IntegerField(required=False, default=0)
        slimit = serializers.IntegerField(required=False, default=0)
        match = serializers.CharField(allow_blank=True, required=False)
        is_verify_dimensions = serializers.BooleanField(required=False, default=False)
        add_dimensions = serializers.ListField(required=False, default=list)


class PromqlToStructResource(UnifyQueryAPIResource):
    """
    PromQL转结构化查询参数
    """

    method = "POST"
    path = "/query/ts/promql_to_struct"

    class RequestSerializer(serializers.Serializer):
        promql = serializers.CharField()


class StructToPromqlResource(UnifyQueryAPIResource):
    """
    结构化查询参数转PromQL
    """

    method = "POST"
    path = "/query/ts/struct_to_promql"

    class RequestSerializer(serializers.Serializer):
        query_list = serializers.ListField()
        metric_merge = serializers.CharField(allow_blank=True, required=False)
        order_by = serializers.ListField(allow_null=True, required=False, allow_empty=True)
        step = serializers.CharField(allow_blank=True, required=False, allow_null=True)
        space_uid = serializers.CharField(allow_blank=True, required=False, allow_null=True)


class GetDimensionDataResource(UnifyQueryAPIResource):
    """
    获取维度数据
    """

    method = "POST"
    path = "/query/ts/info/{info_type}"

    class RequestSerializer(serializers.Serializer):
        space_uid = serializers.CharField(allow_blank=True, required=False, allow_null=True)
        info_type = serializers.CharField(required=True, label="请求资源类型")
        data_source = serializers.CharField(required=False, allow_blank=True)
        table_id = serializers.CharField(required=False, allow_blank=True)
        conditions = serializers.DictField(required=False, label="查询参数")
        keys = serializers.ListField(required=False)
        limit = serializers.IntegerField(required=False, default=1000)
        metric_name = serializers.CharField(required=False, allow_null=True)
        start_time = serializers.CharField(required=False)
        end_time = serializers.CharField(required=False)
        bk_tenant_id = serializers.CharField(label="租户ID", required=False, allow_blank=True, allow_null=True)


class GetPromqlLabelValuesResource(UnifyQueryAPIResource):
    """
    获取promql label values
    """

    method = "GET"
    path = "/query/ts/label/{label}/values"

    class RequestSerializer(serializers.Serializer):
        match = serializers.ListField(child=serializers.CharField())
        label = serializers.CharField()
        bk_biz_ids = serializers.ListField(child=serializers.IntegerField(), allow_empty=True)
        start = serializers.CharField(required=False)
        end = serializers.CharField(required=False)

        def validate(self, attrs):
            attrs["match[]"] = attrs.pop("match")
            return attrs


class GetTagKeysResource(UnifyQueryAPIResource):
    """
    获取tag keys
    """

    method = "POST"
    path = "/query/ts/info/tag_keys"

    class RequestSerializer(serializers.Serializer):
        data_source = serializers.CharField(default="bkmonitor")
        table_id = serializers.CharField(allow_blank=True)
        metric_name = serializers.CharField()
        bk_biz_ids = serializers.ListField(child=serializers.IntegerField(), allow_empty=True)


class QueryDataByExemplarResource(QueryDataResource):
    method = "POST"
    path = "/query/ts/exemplar"

    class RequestSerializer(serializers.Serializer):
        query_list = serializers.ListField()
        start_time = serializers.CharField()
        end_time = serializers.CharField()
        down_sample_range = serializers.CharField(allow_blank=True)
        space_uid = serializers.CharField()


class QueryDataByTableResource(UnifyQueryAPIResource):
    method = "POST"
    path = "query/ts/info/time_series"

    class RequestSerializer(serializers.Serializer):
        limit = serializers.IntegerField()
        slimit = serializers.IntegerField()
        metric_name = serializers.CharField(default="")
        table_id = serializers.CharField()
        keys = serializers.ListField(child=serializers.CharField())
        start_time = serializers.CharField()
        end_time = serializers.CharField()
        conditions = serializers.DictField(default={"field_list": [], "condition_list": []})


class QuerySeriesResource(UnifyQueryAPIResource):
    method = "POST"
    path = "query/ts/info/series"

    class RequestSerializer(serializers.Serializer):
        metric_name = serializers.CharField(default="")
        is_regexp = serializers.BooleanField(default=True)
        table_id = serializers.CharField()
        keys = serializers.ListField(child=serializers.CharField())
        start_time = serializers.CharField()
        end_time = serializers.CharField()
        conditions = serializers.DictField(default={"field_list": [], "condition_list": []})
        bk_biz_ids = serializers.ListField(child=serializers.IntegerField(), allow_empty=True, default=list)


class GetKubernetesRelationResource(UnifyQueryAPIResource):
    method = "POST"
    path = RELATION_MULTI_RESOURCE_PATH
    v1beta3_path = RELATION_MULTI_RESOURCE_V1BETA3_PATH

    class RequestSerializer(serializers.Serializer):
        bk_biz_ids = serializers.ListField(child=serializers.IntegerField(), required=True)
        source_info_list = serializers.ListField(child=serializers.DictField(), required=True)

    def validate_request_data(self, request_data):
        request_data = super().validate_request_data(request_data)
        query_list = []
        for source_info in request_data.pop("source_info_list", []):
            data_timestamp = source_info.pop("data_timestamp", int(time.time()))
            target_type = source_info.pop("target_type", "system")
            path_resource = source_info.pop("path_resource", ["node"])
            query_list.append(
                {
                    "target_type": target_type,
                    "path_resource": path_resource,
                    "timestamp": data_timestamp,
                    "source_info": source_info,
                }
            )
        request_data["query_list"] = query_list
        return request_data


class QueryMultiResourceRange(UnifyQueryAPIResource):
    """查询时间范围内的关联资源实体"""

    method = "POST"
    path = RELATION_MULTI_RESOURCE_RANGE_PATH
    v1beta3_path = RELATION_MULTI_RESOURCE_RANGE_V1BETA3_PATH

    class RequestSerializer(serializers.Serializer):
        class QueryListSerializer(serializers.Serializer):
            start_time = serializers.IntegerField()
            end_time = serializers.IntegerField()
            step = serializers.CharField()
            target_type = serializers.CharField()
            source_type = serializers.CharField(required=False)
            source_info = serializers.DictField()
            path_resource = serializers.ListField(child=serializers.CharField(), required=False, allow_empty=True)
            target_info_show = serializers.BooleanField(required=False, label="是否展示目标资源扩展信息")
            look_back_delta = serializers.CharField(
                required=False, allow_blank=True, label="instant 回看窗口，如 1440m"
            )

        bk_biz_ids = serializers.ListField(child=serializers.CharField(), allow_empty=True, required=False)
        query_list = serializers.ListField(child=QueryListSerializer(), min_length=1)


class QueryMultiResource(UnifyQueryAPIResource):
    """查询某时间点的关联资源实体（query_list 风格，与 QueryMultiResourceRange 对称）"""

    method = "POST"
    path = RELATION_MULTI_RESOURCE_PATH
    v1beta3_path = RELATION_MULTI_RESOURCE_V1BETA3_PATH

    class RequestSerializer(serializers.Serializer):
        class QueryListSerializer(serializers.Serializer):
            timestamp = serializers.IntegerField()
            target_type = serializers.CharField()
            source_type = serializers.CharField(required=False)
            source_info = serializers.DictField()
            path_resource = serializers.ListField(child=serializers.CharField(), required=False, allow_empty=True)
            target_info_show = serializers.BooleanField(required=False, label="是否展示目标资源扩展信息")
            look_back_delta = serializers.CharField(
                required=False, allow_blank=True, label="instant 回看窗口，如 1440m"
            )

        bk_biz_ids = serializers.ListField(child=serializers.CharField(), allow_empty=True, required=False)
        query_list = serializers.ListField(child=QueryListSerializer(), min_length=1)


class QueryMultiResourceV1Beta3(QueryMultiResource):
    """Explicit v1beta3 probe, independent of the business rollout switch."""

    path = RELATION_MULTI_RESOURCE_V1BETA3_PATH
    v1beta3_path = ""


class QueryMultiResourceRangeV1Beta3(QueryMultiResourceRange):
    """Explicit v1beta3 range probe, independent of the business rollout switch."""

    path = RELATION_MULTI_RESOURCE_RANGE_V1BETA3_PATH
    v1beta3_path = ""


class GetRelationSchemaResource(UnifyQueryAPIResource):
    """
    查询关联关系定义在 namespace 下的生效结果、每条定义的来源与 Redis 覆盖层状态（只读）
    """

    method = "GET"
    path = "/relation_schema_print"

    class RequestSerializer(serializers.Serializer):
        space_uid = serializers.CharField(required=False, allow_blank=True, help_text="用于选择 UQ 集群与请求头")
        namespace = serializers.CharField(default="__all__", help_text="__all__ 或空间 UID")
        content = serializers.BooleanField(default=False, help_text="为 true 时附带每条定义的内容")

        def validate(self, attrs):
            attrs["content"] = "true" if attrs["content"] else "false"
            attrs["format"] = "json"
            return attrs


class QueryInfoFieldMapResource(UnifyQueryAPIResource):
    method = "POST"
    path = "/query/ts/info/field_map"

    class RequestSerializer(serializers.Serializer):
        data_source = serializers.CharField(default="bkmonitor")
        table_id = serializers.CharField(allow_blank=True)
        start_time = serializers.CharField()
        end_time = serializers.CharField()
        space_uid = serializers.CharField(allow_blank=True, allow_null=True, required=False)
