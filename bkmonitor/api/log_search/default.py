"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import abc
import re

import requests
import six
from django.conf import settings
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied
from urllib3.exceptions import ReadTimeoutError

from bkmonitor.utils.cache import CacheType
from constants.log_collection import (
    ETL_CONFIG_DELIMITER,
    ETL_CONFIG_JSON,
    ETL_CONFIG_REGEXP,
    ETL_CONFIG_TEXT,
    ETL_PREVIEW_MAX_EXPRESSION_LENGTH,
    ETL_PREVIEW_MAX_FIELDS,
    ETL_PREVIEW_MAX_SAMPLE_LENGTH,
    ETL_PREVIEW_MAX_SEPARATOR_LENGTH,
    SUPPORTED_ETL_PREVIEW_CONFIGS,
)
from core.drf_resource import APIResource
from core.errors import Error
from core.errors.api import BKAPIError


class EtlPreviewParamsSerializer(serializers.Serializer):
    """MCP 清洗预览允许透传给 BKLOG 的最小参数集。"""

    separator = serializers.CharField(
        required=False,
        allow_blank=False,
        trim_whitespace=False,
        max_length=ETL_PREVIEW_MAX_SEPARATOR_LENGTH,
    )
    separator_regexp = serializers.CharField(
        required=False,
        allow_blank=False,
        trim_whitespace=False,
        max_length=ETL_PREVIEW_MAX_EXPRESSION_LENGTH,
    )
    is_grok = serializers.BooleanField(required=False)

    def to_internal_value(self, data):
        if isinstance(data, dict):
            unknown_fields = sorted(set(data) - set(self.fields))
            if unknown_fields:
                raise serializers.ValidationError(f"Unsupported etl_params fields: {', '.join(unknown_fields)}.")
        return super().to_internal_value(data)


class EtlPreviewRequestSerializer(serializers.Serializer):
    """通用 ETL Preview 请求；APIResource 与 Kernel Resource 共用。"""

    bk_biz_id = serializers.IntegerField(required=True)
    etl_config = serializers.ChoiceField(choices=SUPPORTED_ETL_PREVIEW_CONFIGS)
    etl_params = EtlPreviewParamsSerializer(required=False, default=dict)
    data = serializers.CharField(
        required=True,
        allow_blank=False,
        trim_whitespace=False,
        max_length=ETL_PREVIEW_MAX_SAMPLE_LENGTH,
    )

    def to_internal_value(self, data):
        if isinstance(data, dict):
            unknown_fields = sorted(set(data) - set(self.fields))
            if unknown_fields:
                # 顶层序列化器的 errors 需要字段映射，字符串错误会在构造 ReturnDict 时抛出异常。
                raise serializers.ValidationError({field: ["Unsupported request field."] for field in unknown_fields})
        return super().to_internal_value(data)

    def validate(self, attrs):
        etl_config = attrs["etl_config"]
        etl_params = attrs["etl_params"]
        provided_params = set(etl_params)
        allowed_params = {
            ETL_CONFIG_TEXT: set(),
            ETL_CONFIG_JSON: set(),
            ETL_CONFIG_DELIMITER: {"separator"},
            ETL_CONFIG_REGEXP: {"separator_regexp", "is_grok"},
        }[etl_config]
        unsupported_params = sorted(provided_params - allowed_params)
        if unsupported_params:
            raise serializers.ValidationError(
                {"etl_params": f"{etl_config} does not accept: {', '.join(unsupported_params)}."}
            )
        if etl_config == ETL_CONFIG_DELIMITER and "separator" not in etl_params:
            raise serializers.ValidationError({"etl_params": "separator is required for bk_log_delimiter."})
        if etl_config == ETL_CONFIG_REGEXP and "separator_regexp" not in etl_params:
            raise serializers.ValidationError({"etl_params": "separator_regexp is required for bk_log_regexp."})
        if etl_config == ETL_CONFIG_REGEXP and not etl_params.get("is_grok"):
            try:
                pattern = re.compile(etl_params["separator_regexp"])
            except re.error as error:
                raise serializers.ValidationError({"etl_params": f"Invalid regular expression: {error}."})
            if len(pattern.groupindex) > ETL_PREVIEW_MAX_FIELDS:
                raise serializers.ValidationError(
                    {"etl_params": f"Regular expression supports at most {ETL_PREVIEW_MAX_FIELDS} named fields."}
                )
        return attrs


class LogSearchAPIGWResource(six.with_metaclass(abc.ABCMeta, APIResource)):
    base_url_statement = None

    @property
    def base_url(self) -> str:
        # 单独配置了bk-log-search的apigw地址
        if settings.BKLOGSEARCH_API_BASE_URL or settings.BKLOGSEARCH_API_GW_BASE_URL:
            return settings.BKLOGSEARCH_API_BASE_URL or settings.BKLOGSEARCH_API_GW_BASE_URL

        # 多租户模式下，使用bk-log-search的apigw地址
        if settings.ESB_DISABLED or settings.ENABLE_MULTI_TENANT_MODE:
            return f"{settings.BK_COMPONENT_API_URL}/api/bk-log-search/prod/"
        else:
            return f"{settings.BK_COMPONENT_API_URL}/api/c/compapi/v2/bk_log/"

    # 模块名
    module_name = "bk_log"

    @property
    def label(self):
        return self.__doc__


class IndexSetResource(LogSearchAPIGWResource):
    def get_request_url(self, validated_request_data):
        """
        获取最终请求的url，也可以由子类进行重写
        """
        url = self.base_url.rstrip("/") + "/" + self.action.lstrip("/")
        return url.format(index_set_id=validated_request_data.pop("index_set_id"))


class ESQueryDslResource(LogSearchAPIGWResource):
    """
    日志查询接口（DSL）
    """

    action = "esquery_dsl/"
    method = "POST"


class ESQuerySearchResource(LogSearchAPIGWResource):
    """
    日志查询接口
    """

    action = "esquery_search/"
    method = "POST"

    class RequestSerializer(serializers.Serializer):
        # 下面字段，二选一
        # index_set_id 和 indices,scenario_id,storage_cluster_id,time_field 任选一种
        index_set_id = serializers.IntegerField(required=False, label="索引集ID")

        indices = serializers.CharField(required=False, label="索引列表")
        # ES接入场景(非必填） 默认为log，蓝鲸计算平台：bkdata 原生ES：es 日志采集：log
        scenario_id = serializers.CharField(required=False, label="ES接入场景")
        # 当scenario_id为es或log时候需要传入
        storage_cluster_id = serializers.IntegerField(required=False, label="存储集群")
        time_field = serializers.CharField(required=False, label="时间字段")

        start_time = serializers.CharField(required=False, label="开始时间")
        end_time = serializers.CharField(required=False, label="结束时间")

        #  时间标识符符["15m", "30m", "1h", "4h", "12h", "1d", "customized"]
        # （非必填，默认15m）
        time_range = serializers.CharField(required=False, label="时间标识符")

        # 搜索语句query_string(非必填，默认为*)
        query_string = serializers.CharField(required=False, label="搜索语句")

        # 搜索过滤条件（非必填，默认为没有过滤，默认的操作符是is） 操作符支持 is、is one of、is not、is not one of
        filter = serializers.ListField(required=False, label="搜索过滤条件")

        # 起始位置（非必填，类似数组切片，默认为0）
        start = serializers.IntegerField(required=False, label="起始位置")

        # 条数（非必填，控制返回条目，默认为500）
        size = serializers.IntegerField(required=False, label="条数")
        aggs = serializers.DictField(required=False, label="ES的聚合条件")
        highlight = serializers.DictField(required=False, label="高亮参数")
        sort_list = serializers.ListField(required=False, label="排序")

        # 默认所有的日志检索查询均不包含end_time那一时刻，避免窗口数据不准
        include_end_time = serializers.BooleanField(required=False, label="end_time__gt or gte", default=False)


class GetClusteringConfigResource(IndexSetResource):
    action = "/clustering_config/{index_set_id}/config/"
    method = "GET"

    class RequestSerializer(serializers.Serializer):
        index_set_id = serializers.IntegerField(required=True, label="索引集ID")


class SearchIndexFieldsResource(LogSearchAPIGWResource):
    """
    索引集field
    """

    method = "GET"
    action = ""

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        index_set_id = serializers.IntegerField(required=True, label="索引集ID")

    def get_request_url(self, validated_request_data):
        """
        重写父类方法,获取最终请求的url
        """
        index_set_id = validated_request_data["index_set_id"]
        return self.base_url.rstrip("/") + "/search_index_set/" + str(index_set_id) + "/fields"


class SearchIndexSetResource(LogSearchAPIGWResource):
    """
    索引集列表
    """

    action = "/search_index_set/"
    method = "GET"
    backend_cache_type = CacheType.LOG_SEARCH

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        is_group = serializers.BooleanField(required=False, default=False, label="是否按索引组展示")


class ListIndexGroupsResource(LogSearchAPIGWResource):
    """索引组列表。"""

    action = "/index_group/"
    method = "GET"

    class RequestSerializer(serializers.Serializer):
        space_uid = serializers.CharField(required=True, label="空间唯一标识")


class GetIndexSetResource(IndexSetResource):
    """获取单个索引集详情，包括归属索引组。"""

    action = "/index_set/{index_set_id}/"
    method = "GET"

    class RequestSerializer(serializers.Serializer):
        index_set_id = serializers.IntegerField(required=True, min_value=1, label="索引集ID")


class ListScenesResource(LogSearchAPIGWResource):
    """场景化日志检索场景列表。"""

    action = "/scene/scenes/"
    method = "GET"

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")


class SceneDimensionValuesResource(LogSearchAPIGWResource):
    """场景化日志检索动态维度值列表。"""

    action = "/scene/dimension_values/"
    method = "POST"

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        scene = serializers.CharField(label="场景标识")
        dimension_key = serializers.CharField(label="维度字段名")
        filters = serializers.ListField(required=False, default=list, label="级联筛选条件")


class SceneFieldsResource(LogSearchAPIGWResource):
    """场景化日志检索字段列表。"""

    action = "/scene/fields/"
    method = "POST"

    class RequestSerializer(serializers.Serializer):
        space_uid = serializers.CharField(label="空间UID")
        bk_biz_id = serializers.IntegerField(label="业务ID")
        table_id_conditions = serializers.ListField(label="结果表路由条件")
        start_time = serializers.CharField(required=False, default="", allow_blank=True, label="开始时间")
        end_time = serializers.CharField(required=False, default="", allow_blank=True, label="结束时间")
        scope = serializers.CharField(required=False, default="default", label="字段配置范围")


class SceneSearchResource(LogSearchAPIGWResource):
    """场景化日志检索。"""

    action = "/scene/search/"
    method = "POST"

    class RequestSerializer(serializers.Serializer):
        space_uid = serializers.CharField(label="空间UID")
        bk_biz_id = serializers.IntegerField(label="业务ID")
        table_id_conditions = serializers.ListField(label="结果表路由条件")
        scene_filter_values = serializers.ListField(required=False, default=list, label="场景维度过滤条件")
        keyword = serializers.CharField(required=False, default="*", allow_blank=True, label="查询字符串")
        addition = serializers.ListField(required=False, default=list, label="日志字段过滤条件")
        start_time = serializers.CharField(label="开始时间")
        end_time = serializers.CharField(label="结束时间")
        begin = serializers.IntegerField(required=False, default=0, min_value=0, label="偏移量")
        size = serializers.IntegerField(required=False, default=10, min_value=1, max_value=10000, label="返回条数")
        sort_list = serializers.ListField(required=False, default=list, label="排序字段")
        is_desensitize = serializers.BooleanField(required=False, default=True, label="是否脱敏")
        record_history = serializers.BooleanField(required=False, default=True, label="是否记录搜索历史")


class SceneFieldAnalyzeResource(LogSearchAPIGWResource):
    """场景化字段分析。"""

    action = "/scene/field/analyze/"
    method = "POST"

    class RequestSerializer(serializers.Serializer):
        space_uid = serializers.CharField(label="空间UID")
        bk_biz_id = serializers.IntegerField(label="业务ID")
        table_id_conditions = serializers.ListField(label="结果表路由条件")
        field_name = serializers.CharField(label="字段名称")
        keyword = serializers.CharField(required=False, default="*", allow_blank=True, label="查询字符串")
        group_by = serializers.BooleanField(required=False, default=True, label="是否按字段分组")
        order_by = serializers.ChoiceField(choices=["value", "time"], required=False, default="time", label="排序方式")
        limit = serializers.IntegerField(
            required=False, allow_null=True, min_value=1, max_value=1000, label="限制返回条数"
        )
        step = serializers.CharField(required=False, default="1h", label="时间步长")
        start_time = serializers.CharField(label="开始时间")
        end_time = serializers.CharField(label="结束时间")


class SearchIndexSetLogResource(IndexSetResource):
    """
    搜索索引集日志内容
    """

    action = "/search/index_set/{index_set_id}/search/"
    method = "POST"

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID", required=False, default=None)
        ip_chooser = serializers.DictField(default={}, required=False)
        addition = serializers.ListField(allow_empty=True, required=False, default="")
        start_time = serializers.CharField(required=False)
        end_time = serializers.CharField(required=False)
        time_range = serializers.CharField(required=False, default=None)
        keyword = serializers.CharField(required=False, allow_null=True, allow_blank=True)
        begin = serializers.IntegerField(required=False, default=0)
        size = serializers.IntegerField(required=False, default=10)
        aggs = serializers.DictField(required=False, default=dict)
        # 支持用户自定义排序
        sort_list = serializers.ListField(
            required=False, allow_null=True, allow_empty=True, child=serializers.ListField()
        )
        is_scroll_search = serializers.BooleanField(label="是否scroll查询", required=False, default=False)
        scroll_id = serializers.CharField(required=False, allow_null=True, allow_blank=True)
        is_return_doc_id = serializers.BooleanField(label="是否返回文档ID", required=False, default=False)
        is_desensitize = serializers.BooleanField(label="是否脱敏", required=False, default=True)


class OperatorsResource(LogSearchAPIGWResource):
    """
    获取可支持查询方法
    """

    action = "/search_index_set/operators/"
    method = "GET"

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")


class ReplaceIndexSetResource(LogSearchAPIGWResource):
    """
    索引集替换
    """

    action = "/index_set/replace/"
    method = "POST"

    class RequestSerializer(serializers.Serializer):
        index_set_name = serializers.CharField(required=True)
        result_table_id = serializers.CharField(required=False)
        storage_cluster_id = serializers.IntegerField(required=False)
        scenario_id = serializers.CharField(required=True)
        project_id = serializers.CharField(required=False)
        bk_biz_id = serializers.IntegerField(required=False)
        category_id = serializers.CharField(required=False)
        indexes = serializers.ListField(allow_empty=True)
        time_field = serializers.CharField(required=False)
        time_field_type = serializers.CharField(required=False)
        time_field_unit = serializers.CharField(required=False)
        view_roles = serializers.ListField(default=[])


class ListCollectorsByHost(LogSearchAPIGWResource):
    """
    获取主机采集项列表
    """

    action = "/databus_collectors/list_collectors_by_host/"
    method = "GET"

    class RequestSerializer(serializers.Serializer):
        bk_host_innerip = serializers.CharField(required=False, label="主机IP")
        bk_cloud_id = serializers.IntegerField(required=False, label="云区域ID", default=0, allow_null=True)
        bk_host_id = serializers.IntegerField(required=False, label="主机id")
        bk_biz_id = serializers.IntegerField(required=True, help_text="业务ID")


class BkLogSearchGetVariableFieldResource(LogSearchAPIGWResource):
    """
    获取变量名列表
    """

    action = "/grafana/get_variable_field/"
    method = "GET"


class BkLogSearchGetVariableValueResource(LogSearchAPIGWResource):
    """
    获取变量取值列表
    """

    action = "/grafana/get_variable_value/"
    method = "POST"


class BkLogSearchQueryResource(LogSearchAPIGWResource):
    """
    指标数据查询
    """

    action = "/grafana/query/"
    method = "POST"


class BkLogSearchMetricResource(LogSearchAPIGWResource):
    """
    获取指标列表
    """

    action = "/grafana/metric/"
    method = "GET"


class BkLogSearchDimensionResource(LogSearchAPIGWResource):
    """
    获取维度取值列表
    """

    action = "/grafana/dimension/"
    method = "GET"


class BkLogSearchTargetTreeResource(LogSearchAPIGWResource):
    """
    获取拓扑树
    """

    action = "/grafana/target_tree/"
    method = "GET"


class BkLogSearchQueryLogResource(LogSearchAPIGWResource):
    """
    日志数据查询
    """

    action = "/grafana/query_log/"
    method = "POST"


class BkLogSearchClusterGroupsResource(LogSearchAPIGWResource):
    """
    存储集群列表查询
    """

    action = "/databus_storage/cluster_groups/"
    method = "GET"

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        bk_username = serializers.CharField(required=False, allow_blank=True, label="用户名")
        cluster_type = serializers.CharField(required=False, label="集群类型")


class ListResultTablesResource(LogSearchAPIGWResource):
    """结果表/索引列表。"""

    action = "/result_table/"
    method = "GET"

    class RequestSerializer(serializers.Serializer):
        scenario_id = serializers.CharField(required=True, label="接入场景")
        bk_biz_id = serializers.IntegerField(required=False, label="业务ID")
        storage_cluster_id = serializers.IntegerField(required=False, label="存储集群ID")
        result_table_id = serializers.CharField(required=False, allow_blank=True, label="索引")


class ListLogClusterResource(LogSearchAPIGWResource):
    """第三方 ES 存储集群列表。"""

    action = "/databus_storage/log_cluster/"
    method = "GET"

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(required=True, label="业务ID")
        enable_archive = serializers.BooleanField(required=False, default=False, label="是否启用归档")


class CreateIndexSetResource(LogSearchAPIGWResource):
    """
    创建索引集
    """

    action = "/create_index_set/"
    method = "POST"


class UpdateIndexSetResource(IndexSetResource):
    """
    更新索引集
    """

    action = "/update_index_set/{index_set_id}/"
    method = "PUT"

    def get_request_url(self, validated_request_data):
        """
        获取最终请求的url，也可以由子类进行重写
        """
        url = self.base_url.rstrip("/") + "/" + self.action.lstrip("/")
        return url.format(index_set_id=validated_request_data.pop("index_set_id"))


class DeleteIndexSetResource(IndexSetResource):
    """
    删除索引集
    """

    action = "/delete_index_set/{index_set_id}/"
    method = "DELETE"


class SearchPatternResource(IndexSetResource):
    """
    查询索引集模型
    """

    action = "/pattern/{index_set_id}/search/"
    method = "POST"


class ClusteringRemarkConnectionError(Error):
    status_code = 502
    code = 3300502
    name = "ClusteringRemarkConnectionError"
    message_tpl = (
        "日志聚类备注写入时连接中断，结果未知。请先调用 search_log_clustering_pattern 核实目标分组的本人备注，"
        "无法确认结果时不要自动重试。"
    )


class ClusteringRemarkTimeoutError(Error):
    """备注写入读超时：结果未知，明确指引调用方先回读核实且禁止自动重试。"""

    status_code = 504
    code = 3300504
    name = "ClusteringRemarkTimeoutError"
    message_tpl = (
        "日志聚类备注写入超时，结果未知。请先调用 search_log_clustering_pattern 核实目标分组的本人备注，"
        "无法确认结果时不要自动重试。"
    )


class _PatternRemarkResource(IndexSetResource):
    """写请求只使用显式网关身份，正文及下游错误回显不进入调用链。"""

    USE_IMPLICIT_USER_AUTH = False
    INSERT_BK_USERNAME_TO_REQUEST_DATA = False
    cache_type = None
    backend_cache_type = None
    support_data_collect = False
    # APIResource 按子串过滤错误日志，避免记录下游回显的原文。
    ignore_error_msg_list = ("",)

    @staticmethod
    def _is_timeout_exception(exc) -> bool:
        """递归识别客户端超时、HTTP 504 及响应体读取超时包装异常（如 ConnectionError/ChunkedEncodingError）。"""
        stack = [exc]
        seen = set()
        while stack:
            current = stack.pop()
            if current is None or id(current) in seen:
                continue
            seen.add(id(current))
            if isinstance(current, requests.Timeout | ReadTimeoutError | TimeoutError):
                return True
            if getattr(getattr(current, "response", None), "status_code", None) == 504:
                return True
            for attr in ("__cause__", "__context__", "reason"):
                nested = getattr(current, attr, None)
                if isinstance(nested, BaseException):
                    stack.append(nested)
            for arg in getattr(current, "args", ()):
                if isinstance(arg, BaseException):
                    stack.append(arg)
        return False

    def perform_request(self, validated_request_data):
        data = dict(validated_request_data)
        identity = (data.pop("bk_username", None), data.pop("bk_tenant_id", None))
        if not all(isinstance(value, str) and value.strip() for value in identity):
            raise serializers.ValidationError("Clustering remarks require an explicit user and tenant.")
        try:
            return super().perform_request(data)
        except (BKAPIError, requests.RequestException, ReadTimeoutError, TimeoutError) as exc:
            if isinstance(exc, BKAPIError) and isinstance(exc.data, dict):
                code = str(exc.data.get("code") or "")
                if code == "3600403":
                    raise PermissionDenied("当前空间不能写入该聚类备注。") from None
                if code in {"36102005", "36102001"}:
                    raise serializers.ValidationError("目标索引集未开启日志聚类，无法写入聚类备注。") from None
            if self._is_timeout_exception(exc):
                raise ClusteringRemarkTimeoutError() from None
            if isinstance(exc, requests.ConnectionError):
                raise ClusteringRemarkConnectionError() from None
            raise BKAPIError(
                system_name=self.module_name, url=self.action, result="Clustering remark request failed."
            ) from None

    @staticmethod
    def record_request_data_to_span(attribute, request_data):
        # 请求体包含备注原文与日志模板。
        return


class SetPatternRemarkResource(_PatternRemarkResource):
    """新增聚类备注。"""

    method = "POST"
    action = "/internal/pattern/{index_set_id}/remark/"


class UpdatePatternRemarkResource(_PatternRemarkResource):
    """修改聚类备注。"""

    method = "PUT"
    action = "/internal/pattern/{index_set_id}/update_remark/"


class DeletePatternRemarkResource(_PatternRemarkResource):
    """删除聚类备注。"""

    method = "DELETE"
    action = "/internal/pattern/{index_set_id}/delete_remark/"


class ListEsRouterResource(LogSearchAPIGWResource):
    """获取Es的结果表"""

    action = "/index_set/list_es_router/"
    method = "GET"

    class RequestSerializer(serializers.Serializer):
        page = serializers.IntegerField(required=False, default=1)
        pagesize = serializers.IntegerField(required=False, default=10)
        space_uid = serializers.CharField(required=False, allow_null=True, allow_blank=True)


class DataBusCollectorsResource(LogSearchAPIGWResource):
    """
    采集项列表
    """

    action = "/databus_collectors/{collector_config_id}/"
    method = "GET"

    class RequestSerializer(serializers.Serializer):
        collector_config_id = serializers.IntegerField(required=True, label="采集器ID")
        enforce_permission = serializers.BooleanField(required=False, default=False, label="是否强制用户权限校验")

    def get_request_url(self, validated_request_data):
        """
        获取最终请求的url，也可以由子类进行重写
        """
        url = self.base_url.rstrip("/") + "/" + self.action.lstrip("/")
        return url.format(collector_config_id=validated_request_data.pop("collector_config_id"))


class LogAccessCollectorResource(LogSearchAPIGWResource):
    """通过新版日志接入列表接口获取采集项和独立索引集。"""

    action = "/databus/log_access/collector/"
    method = "POST"

    class RequestSerializer(serializers.Serializer):
        space_uid = serializers.CharField(required=True, label="空间唯一标识")
        page = serializers.IntegerField(required=True, min_value=1, label="页码")
        pagesize = serializers.IntegerField(required=True, min_value=1, label="分页大小")
        conditions = serializers.ListField(child=serializers.DictField(), required=False, default=list)
        keyword = serializers.CharField(required=False, allow_blank=True, allow_null=True)
        ordering = serializers.CharField(required=False, default="-updated_at")
        parent_index_set_id = serializers.IntegerField(required=False, allow_null=True)
        exclude_parent_index_set_id = serializers.IntegerField(required=False, allow_null=True)
        exclude_not_completed = serializers.BooleanField(required=False, default=False)
        exclude_not_data = serializers.BooleanField(required=False, default=False)
        include_related_spaces = serializers.BooleanField(required=False, default=False)
        visible_collectors_only = serializers.BooleanField(required=False)


class LogCollectorTaskStatusResource(LogSearchAPIGWResource):
    """获取单个日志采集项的任务执行状态。"""

    action = "/databus_collectors/{collector_config_id}/task_status/"
    method = "GET"

    class RequestSerializer(serializers.Serializer):
        collector_config_id = serializers.IntegerField(required=True, label="采集项ID")
        task_id_list = serializers.CharField(required=False, default="", allow_blank=True, label="任务ID列表")
        read_only = serializers.BooleanField(required=False, default=True, label="是否仅查询状态")

    def get_request_url(self, validated_request_data):
        url = self.base_url.rstrip("/") + "/" + self.action.lstrip("/")
        return url.format(collector_config_id=validated_request_data.pop("collector_config_id"))


class LogCollectorSubscriptionStatusResource(LogSearchAPIGWResource):
    """获取单个日志采集项的订阅运行状态。"""

    action = "/databus_collectors/{collector_config_id}/subscription_status/"
    method = "GET"

    class RequestSerializer(serializers.Serializer):
        collector_config_id = serializers.IntegerField(required=True, label="采集项ID")
        include_plugin_status = serializers.BooleanField(required=False, default=True, label="是否查询插件版本信息")

    def get_request_url(self, validated_request_data):
        url = self.base_url.rstrip("/") + "/" + self.action.lstrip("/")
        return url.format(collector_config_id=validated_request_data.pop("collector_config_id"))


class DataBusCollectorsIndicesResource(LogSearchAPIGWResource):
    """
    采集项索引列表
    """

    action = "/databus_collectors/{collector_config_id}/indices_info/"
    method = "GET"

    class RequestSerializer(serializers.Serializer):
        collector_config_id = serializers.IntegerField(required=True, label="采集器ID")

    def get_request_url(self, validated_request_data):
        """
        获取最终请求的url，也可以由子类进行重写
        """
        url = self.base_url.rstrip("/") + "/" + self.action.lstrip("/")
        return url.format(collector_config_id=validated_request_data.pop("collector_config_id"))


class LogCollectorUpdateContextResource(LogSearchAPIGWResource):
    """获取采集项 Fast Update 最小上下文。"""

    action = "/databus_collectors/{collector_config_id}/update_context/"
    method = "GET"

    class RequestSerializer(serializers.Serializer):
        collector_config_id = serializers.IntegerField(required=True, label="采集项ID")
        enforce_permission = serializers.BooleanField(required=False, default=False, label="是否强制用户权限校验")

    def get_request_url(self, validated_request_data):
        url = self.base_url.rstrip("/") + "/" + self.action.lstrip("/")
        return url.format(collector_config_id=validated_request_data.pop("collector_config_id"))


class FastUpdateLogCollectorResource(LogSearchAPIGWResource):
    """快速更新单个日志采集项。"""

    action = "/databus_collectors/{collector_config_id}/fast_update/"
    method = "POST"

    class RequestSerializer(serializers.Serializer):
        collector_config_id = serializers.IntegerField(required=True, label="采集项ID")
        update_clean_config = serializers.BooleanField(required=False, default=True, label="是否同步更新清洗配置")
        enforce_permission = serializers.BooleanField(required=False, default=False, label="是否强制用户权限校验")
        collector_config_name = serializers.CharField(required=False, max_length=50, label="采集项名称")
        description = serializers.CharField(
            required=False, allow_blank=True, allow_null=True, max_length=100, label="描述"
        )
        target_object_type = serializers.CharField(required=False, label="目标类型")
        target_node_type = serializers.CharField(required=False, label="节点类型")
        target_nodes = serializers.ListField(child=serializers.DictField(), required=False, label="目标节点")
        params = serializers.DictField(required=False, label="采集参数")
        data_encoding = serializers.CharField(required=False, label="日志字符集")
        collector_scenario_id = serializers.CharField(required=False, label="日志类型")
        configs = serializers.ListField(child=serializers.DictField(), required=False, label="容器日志配置")
        add_pod_label = serializers.BooleanField(required=False, label="是否添加 Pod 标签")
        add_pod_annotation = serializers.BooleanField(required=False, label="是否添加 Pod 注解")
        extra_labels = serializers.ListField(child=serializers.DictField(), required=False, label="额外标签")
        yaml_config_enabled = serializers.BooleanField(required=False, label="是否使用 YAML 配置")
        yaml_config = serializers.CharField(required=False, allow_blank=True, label="YAML 配置内容")
        parent_index_set_ids = serializers.ListField(
            child=serializers.IntegerField(min_value=1), required=False, allow_null=True, label="归属索引组ID列表"
        )

    def get_request_url(self, validated_request_data):
        url = self.base_url.rstrip("/") + "/" + self.action.lstrip("/")
        return url.format(collector_config_id=validated_request_data.pop("collector_config_id"))


class LogSearchIndexSetResource(IndexSetResource):
    """
    索引集列表
    """

    action = "/search_index_set/{index_set_id}/fields/"
    method = "GET"

    class RequestSerializer(serializers.Serializer):
        index_set_id = serializers.IntegerField(required=False, label="索引集ID")


class CreateCustomReportResource(LogSearchAPIGWResource):
    """
    创建自定义上报
    """

    action = "/databus_custom_create/"
    method = "POST"


class UpdateCustomReportResource(LogSearchAPIGWResource):
    """
    更新自定义上报
    """

    action = "/{collector_config_id}/databus_custom_update/"
    method = "POST"

    def get_request_url(self, validated_request_data):
        """
        获取最终请求的url，也可以由子类进行重写
        """
        url = self.base_url.rstrip("/") + "/" + self.action.lstrip("/")
        return url.format(collector_config_id=validated_request_data.pop("collector_config_id"))


class FastCreateLogCollectorResource(LogSearchAPIGWResource):
    """快速创建 Linux、Windows 或容器日志采集项。"""

    action = "/databus_collectors/fast_create/"
    method = "POST"

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(required=True, label="业务ID")
        environment = serializers.ChoiceField(
            required=True,
            choices=["linux", "windows", "container"],
            label="采集环境",
        )
        collector_config_name = serializers.CharField(required=True, max_length=50, label="采集项名称")
        collector_config_name_en = serializers.CharField(
            required=True,
            min_length=5,
            max_length=50,
            label="采集项英文名",
        )
        collector_scenario_id = serializers.CharField(required=True, label="日志类型")
        category_id = serializers.CharField(required=False, label="分类ID")
        storage_cluster_id = serializers.IntegerField(required=False, min_value=1, label="存储集群ID")
        retention = serializers.IntegerField(required=False, min_value=1, label="保留天数")
        es_shards = serializers.IntegerField(required=False, min_value=1, label="ES分片数量")
        storage_replies = serializers.IntegerField(required=False, min_value=0, label="ES副本数量")
        description = serializers.CharField(
            required=False,
            allow_blank=True,
            allow_null=True,
            max_length=100,
            label="描述",
        )
        target_object_type = serializers.CharField(required=False, label="主机目标类型")
        target_node_type = serializers.CharField(required=False, label="主机节点类型")
        target_nodes = serializers.ListField(
            child=serializers.DictField(),
            required=False,
            label="主机目标节点",
        )
        params = serializers.DictField(required=False, label="主机采集参数")
        data_encoding = serializers.CharField(required=False, label="日志字符集")
        bcs_cluster_id = serializers.CharField(required=False, label="BCS集群ID")
        configs = serializers.ListField(
            child=serializers.DictField(),
            required=False,
            allow_empty=False,
            label="容器日志配置",
        )
        add_pod_label = serializers.BooleanField(required=False, label="是否添加Pod标签")
        add_pod_annotation = serializers.BooleanField(required=False, label="是否添加Pod注解")
        extra_labels = serializers.ListField(
            child=serializers.DictField(),
            required=False,
            label="额外标签",
        )
        yaml_config_enabled = serializers.BooleanField(required=False, label="是否使用YAML配置")
        yaml_config = serializers.CharField(required=False, allow_blank=True, label="YAML配置内容")
        parent_index_set_ids = serializers.ListField(
            child=serializers.IntegerField(min_value=1), required=False, allow_null=True, label="归属索引组ID列表"
        )
        enforce_permission = serializers.BooleanField(required=False, default=False, label="是否强制用户权限校验")


class StartCollectorsResource(LogSearchAPIGWResource):
    """
    开启自定义上报
    """

    action = "/databus_collectors/{collector_config_id}/start/"
    method = "POST"

    def get_request_url(self, validated_request_data):
        """
        获取最终请求的url，也可以由子类进行重写
        """
        url = self.base_url.rstrip("/") + "/" + self.action.lstrip("/")
        return url.format(collector_config_id=validated_request_data.pop("collector_config_id"))


class StopCollectorsResource(LogSearchAPIGWResource):
    """
    关闭自定义上报
    """

    action = "/databus_collectors/{collector_config_id}/stop/"
    method = "POST"

    def get_request_url(self, validated_request_data):
        """
        获取最终请求的url，也可以由子类进行重写
        """
        url = self.base_url.rstrip("/") + "/" + self.action.lstrip("/")
        return url.format(collector_config_id=validated_request_data.pop("collector_config_id"))


class UpdateLogCollectorCleanConfigResource(LogSearchAPIGWResource):
    """更新或创建日志采集项清洗、存储与索引集配置。"""

    action = "/databus_collectors/{collector_config_id}/update_or_create_clean_config/"
    method = "POST"

    class RequestSerializer(serializers.Serializer):
        sync_result_table = serializers.BooleanField(required=False, label="是否同步更新结果表")
        require_unbound_template = serializers.BooleanField(required=False, label="要求未关联清洗模板")
        storage_only = serializers.BooleanField(required=False, label="是否仅更新存储配置")
        collector_config_id = serializers.IntegerField(required=True, label="采集项ID")
        table_id = serializers.CharField(required=False, label="结果表ID")
        etl_config = serializers.CharField(required=False, label="清洗类型")
        etl_params = serializers.DictField(required=False, label="清洗参数")
        fields = serializers.ListField(child=serializers.DictField(), required=False, label="清洗字段")
        storage_cluster_id = serializers.IntegerField(required=True, min_value=1, label="存储集群ID")
        retention = serializers.IntegerField(required=True, min_value=1, label="保留天数")
        allocation_min_days = serializers.IntegerField(required=True, min_value=0, label="冷热数据生效天数")
        storage_replies = serializers.IntegerField(required=True, min_value=0, label="ES副本数量")
        es_shards = serializers.IntegerField(required=True, min_value=1, label="ES分片数量")
        enforce_permission = serializers.BooleanField(required=False, default=False, label="是否强制用户权限校验")

        def validate(self, attrs):
            if not attrs.get("storage_only"):
                missing = {
                    key: ["This field is required."]
                    for key in ("table_id", "etl_config", "etl_params", "fields")
                    if key not in attrs
                }
                if missing:
                    raise serializers.ValidationError(missing)
            return attrs

    def get_request_url(self, validated_request_data):
        url = self.base_url.rstrip("/") + "/" + self.action.lstrip("/")
        return url.format(collector_config_id=validated_request_data.pop("collector_config_id"))


class ListCollectorsResource(LogSearchAPIGWResource):
    """
    获取采集项列表(全量)
    """

    action = "/databus_list_collectors/"
    method = "GET"


class PagedCollectorConfigsResource(LogSearchAPIGWResource):
    """
    分页获取采集项列表
    """

    action = "/databus_collectors/"
    method = "GET"

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(required=True, label="业务ID")
        page = serializers.IntegerField(required=False, default=1, min_value=1, label="页码")
        pagesize = serializers.IntegerField(required=False, default=20, min_value=1, max_value=100, label="每页数量")
        keyword = serializers.CharField(
            required=False, default="", allow_blank=True, allow_null=True, label="搜索关键字"
        )
        collector_scenario_id = serializers.CharField(required=False, label="采集场景")
        is_active = serializers.BooleanField(required=False, label="是否启用")
        ordering = serializers.ChoiceField(
            required=False,
            default="-updated_at,-collector_config_id",
            choices=[
                "updated_at,collector_config_id",
                "-updated_at,-collector_config_id",
            ],
            label="排序方式",
        )
        enforce_permission = serializers.BooleanField(required=False, default=False, label="是否强制用户权限校验")


class LogEtlPreviewResource(LogSearchAPIGWResource):
    """调用 BKLOG 无持久化副作用的通用 ETL Preview。"""

    action = "/databus/clean_template/etl_preview/"
    method = "POST"
    RequestSerializer = EtlPreviewRequestSerializer


class GetUserFavoriteIndexSetResource(LogSearchAPIGWResource):
    """
    获取用户收藏的索引集
    """

    action = "/index_set/user_favorite/"
    method = "POST"

    class RequestSerializer(serializers.Serializer):
        space_uid = serializers.CharField(required=False, label="空间ID")
        username = serializers.CharField(required=True, label="用户名")
        limit = serializers.IntegerField(required=False, label="限制条数", default=10)


class GetUserRecentIndexSetResource(LogSearchAPIGWResource):
    """
    获取用户最近访问的索引集
    """

    action = "/index_set/user_search/"
    method = "POST"

    class RequestSerializer(serializers.Serializer):
        space_uid = serializers.CharField(required=False, label="空间ID")
        username = serializers.CharField(required=True, label="用户名")
        limit = serializers.IntegerField(required=False, label="限制条数", default=10)


class SearchIndexSetContext(LogSearchAPIGWResource):
    """
    查询索引集上下文
    """

    action = "/search_index_set/{index_set_id}/context/"
    method = "POST"

    def get_request_url(self, validated_request_data):
        """
        获取最终请求的url，也可以由子类进行重写
        """
        url = self.base_url.rstrip("/") + "/" + self.action.lstrip("/")
        return url.format(index_set_id=validated_request_data.pop("index_set_id"))


class QueryLogExtractHostsResource(LogSearchAPIGWResource):
    action = "/log_extract/explorer/query_hosts/"
    method = "POST"


class ListLogExtractTopologyResource(LogSearchAPIGWResource):
    action = "/log_extract/explorer/trees/"
    method = "POST"


class ListLogExtractAllowedPathsResource(LogSearchAPIGWResource):
    action = "/log_extract/explorer/strategies/"
    method = "POST"


class ListLogExtractFilesResource(LogSearchAPIGWResource):
    action = "/log_extract/explorer/list_file/"
    method = "POST"


class CreateLogExtractTaskResource(LogSearchAPIGWResource):
    action = "/log_extract/tasks/"
    method = "POST"


class GetLogExtractTaskResource(LogSearchAPIGWResource):
    action = "/log_extract/tasks/{task_id}/"
    method = "GET"

    class RequestSerializer(serializers.Serializer):
        task_id = serializers.IntegerField(required=True, min_value=1)
        bk_biz_id = serializers.IntegerField(required=True)

    def get_request_url(self, validated_request_data):
        url = self.base_url.rstrip("/") + "/" + self.action.lstrip("/")
        return url.format(task_id=validated_request_data.pop("task_id"))


class GetLogExtractDownloadUrlResource(LogSearchAPIGWResource):
    action = "/log_extract/tasks/download/"
    method = "GET"
