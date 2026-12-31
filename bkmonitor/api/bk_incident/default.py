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
import ast
import json
import uuid

from bkapi_client_core.exceptions import ResponseError
from bkoauth.client import oauth_client
from bkoauth.exceptions import TokenNotExist
from django.conf import settings
from django.utils import translation
from django.utils.translation import gettext_lazy as _
from pathlib import Path
from requests.exceptions import HTTPError, ReadTimeout
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied
from urllib3.exceptions import ReadTimeoutError

from api.bk_incident.client import BKFaraClient
from api.bk_incident.denoise import DenoiseReadBaseResource
from api.bk_incident.user_auth import clean_gateway_user_auth, extract_gateway_user_auth
from bkm_space.api import SpaceApi
from bkm_space.scope import MONITOR_SCOPE_QUERY_SENTINELS, bk_biz_id_to_scope_id
from bkmonitor.utils.request import get_request, get_request_tenant_id
from constants.common import DEFAULT_TENANT_ID
from constants.issue import (
    SOURCE_ANALYSIS_AIDEV_ACCESS_TOKEN_PLACEHOLDER,
    SOURCE_ANALYSIS_BKAPI_ACCESS_TOKEN_PLACEHOLDER,
    SOURCE_ANALYSIS_BKFARA_TASK_ID_PLACEHOLDER,
)
from core.drf_resource.contrib.api import APIResource
from core.errors.api import BKAPIError


class ListDenoiseDecisionsResource(DenoiseReadBaseResource):
    action = "/core/v1/incident_denoise/list_decisions/"
    method = "POST"
    client_operation = "list_decisions"


class GetAlertDenoiseDecisionsResource(DenoiseReadBaseResource):
    action = "/core/v1/incident_denoise/get_alert_decisions/"
    method = "POST"
    client_operation = "get_alert_decisions"


class GetDenoiseStatisticsResource(DenoiseReadBaseResource):
    action = "/core/v1/incident_denoise/get_statistics/"
    method = "POST"
    client_operation = "get_statistics"


class GetDenoisePolicyResource(DenoiseReadBaseResource):
    action = "/core/v1/incident_denoise/get_policy/"
    method = "GET"
    client_operation = "get_policy"


class IncidentBaseResource(APIResource, metaclass=abc.ABCMeta):
    module_name = "bk_incident"

    @property
    def base_url(self):
        if settings.BK_INCIDENT_APIGW_URL:
            return settings.BK_INCIDENT_APIGW_URL
        return f"{settings.BK_COMPONENT_API_URL}/api/incident-manager/prod/"

    @staticmethod
    def is_standard_scope_id(value):
        return isinstance(value, str) and value.startswith(("bkcc_", "bcs_", "bkci_", "bksaas_"))

    @classmethod
    def convert_bk_biz_id_to_scope_id(cls, params, bk_biz_id, scope_id_cache=None):
        """将监控 bk_biz_id 转成 BKFara 标准 scope_id。

        每个 ID 按监控协议独立判断，不能复用请求里已被第一个空间改写的 scope_type：
        正数是 BKCC；其它负数按空间自增 ID 反查。-1/-2 查询哨兵必须由调用方先展开。
        """
        if cls.is_standard_scope_id(bk_biz_id):
            return bk_biz_id

        # params 仅保持调用签名兼容；转换不能读取可能已被首个空间改写的请求级 scope_type。
        _ = params

        cache_key = str(bk_biz_id)
        if scope_id_cache is not None and cache_key in scope_id_cache:
            return scope_id_cache[cache_key]

        scope_id = bk_biz_id_to_scope_id(bk_biz_id)

        if scope_id_cache is not None:
            scope_id_cache[cache_key] = scope_id
        return scope_id

    def convert_bk_biz_id_list_to_scope_id_list(self, params, bk_biz_id_list, scope_id_cache=None):
        return [self.convert_bk_biz_id_to_scope_id(params, bk_biz_id, scope_id_cache) for bk_biz_id in bk_biz_id_list]

    def convert_bk_biz_id_to_scope_value(self, params, scope_id_cache=None):
        """
        将 bk_biz_id 转换为 scope_value

        :param params: 请求参数字典
        :return: 转换后的参数字典
        :raises ValueError: 当既没有提供 bk_biz_id 也没有提供 scope_value 时
        """
        # 验证至少提供了一个标识参数
        if "bk_biz_id" not in params and "scope_value" not in params:
            raise ValueError("必须提供 bk_biz_id 或 scope_value 其中之一")

        # 将 bk_biz_id 转换为 scope_value
        if "bk_biz_id" in params and "scope_value" not in params:
            # QueryDict.pop() 返回值列表；先按标量读取，避免单业务 GET 被转换成无效 scope。
            bk_biz_id = params["bk_biz_id"]
            params.pop("bk_biz_id")
            scope_id = self.convert_bk_biz_id_to_scope_id(params, bk_biz_id, scope_id_cache)
            params["scope_type"], params["scope_value"] = scope_id.split("_", 1)
        elif "bk_biz_id" in params and "scope_value" in params:
            params.pop("bk_biz_id")

        # 显式传入 scope_value 但未指定类型时，保持原有的 bkcc 默认值。
        if "scope_value" in params and "scope_type" not in params:
            params["scope_type"] = "bkcc"

        return params

    def convert_scope_id_list(self, params, scope_id_cache=None):
        bk_biz_id_list = params.pop("bk_biz_id_list", [])

        if bk_biz_id_list:
            params["scope_id_list"] = self.convert_bk_biz_id_list_to_scope_id_list(
                params, bk_biz_id_list, scope_id_cache
            )

        # list_configs 的 IncidentConfigSearchSerializer 没有 scope_id_config；
        # 只有 create_list_config 才需要，未传入时不要补空字典，避免多余字段干扰校验。
        bk_biz_id_config = params.pop("bk_biz_id_config", None)

        if bk_biz_id_config:
            if bk_biz_id_config.get("scope_id_list_open", []):
                bk_biz_id_config["scope_id_list_open"] = self.convert_bk_biz_id_list_to_scope_id_list(
                    params,
                    bk_biz_id_config.get("scope_id_list_open", []),
                    scope_id_cache,
                )

            if bk_biz_id_config.get("scope_id_list_close", []):
                bk_biz_id_config["scope_id_list_close"] = self.convert_bk_biz_id_list_to_scope_id_list(
                    params,
                    bk_biz_id_config.get("scope_id_list_close", []),
                    scope_id_cache,
                )
            params["scope_id_config"] = bk_biz_id_config

        return params

    def perform_request(self, validated_request_data):
        """
        重写请求执行方法，在发送请求前转换参数
        """
        scope_id_cache = {}
        # 转换 bk_biz_id 为 scope_value
        validated_request_data = self.convert_bk_biz_id_to_scope_value(validated_request_data, scope_id_cache)
        # 转换 bk_biz_id_list 为 scope_id_list
        validated_request_data = self.convert_scope_id_list(validated_request_data, scope_id_cache)
        return super().perform_request(validated_request_data)


class GetTemplateListResource(IncidentBaseResource):
    """
    拉取业务下的执行流程列表
    """

    action = "/incident/incident_event/list_space_template/"
    method = "GET"

    class RequestSerializer(serializers.Serializer):
        scope_type = serializers.CharField(label="空间类型", required=False, default="bkcc")
        scope_value = serializers.CharField(label="空间ID", required=False)
        bk_biz_id = serializers.IntegerField(label="业务ID", required=False)


class GetTemplateInfoResource(IncidentBaseResource):
    """
    拉取业务下的执行流程模版信息(参数)
    """

    action = "/incident/incident_event/fetch_space_template/"
    method = "GET"

    class RequestSerializer(serializers.Serializer):
        scope_type = serializers.CharField(label="空间类型", required=False, default="bkcc")  # bkci
        scope_value = serializers.CharField(label="空间ID", required=False)
        bk_biz_id = serializers.IntegerField(label="业务ID", required=False)
        template_id = serializers.CharField(label="模版ID", required=True)


class CreateTaskResource(IncidentBaseResource):
    """
    创建故障分析任务
    """

    action = "/incident/incident_event/create_task/"
    method = "POST"

    class RequestSerializer(serializers.Serializer):
        scope_type = serializers.CharField(label="空间类型", required=False, default="bkcc")
        scope_value = serializers.CharField(label="空间ID", required=False)
        bk_biz_id = serializers.IntegerField(label="业务ID", required=False)
        template_id = serializers.IntegerField(label="模版ID", required=True)
        constants = serializers.JSONField(label="创建任务参数", required=False)
        name = serializers.CharField(label="任务名称", required=False)
        source = serializers.CharField(label="任务来源", required=False, default="bk_monitor")


class OperateTaskResource(IncidentBaseResource):
    """
    启动故障分析任务
    """

    action = "/incident/incident_event/operate_task/"
    method = "POST"

    class RequestSerializer(serializers.Serializer):
        task_id = serializers.IntegerField(label="任务ID", required=True)
        scope_type = serializers.CharField(label="空间类型", required=False, default="bkcc")
        scope_value = serializers.CharField(label="空间ID", required=False)
        bk_biz_id = serializers.IntegerField(label="业务ID", required=False)


class GetTaskStatusResource(IncidentBaseResource):
    """
    查询故障分析任务状态
    """

    action = "/incident/incident_event/get_task_stats/"
    method = "GET"

    class RequestSerializer(serializers.Serializer):
        task_id = serializers.IntegerField(label="任务ID", required=True)
        scope_type = serializers.CharField(label="空间类型", required=False, default="bkcc")
        scope_value = serializers.CharField(label="空间ID", required=False)
        bk_biz_id = serializers.IntegerField(label="业务ID", required=False)


class UUIDStringField(serializers.CharField):
    """校验 UUID，同时保留字符串类型供 requests JSON 序列化。"""

    def to_internal_value(self, data):
        value = super().to_internal_value(data)
        try:
            return str(uuid.UUID(value))
        except (AttributeError, TypeError, ValueError) as error:
            raise serializers.ValidationError("Must be a valid UUID.") from error


class SourceAnalysisInputsSerializer(serializers.Serializer):
    # 除运行时占位符外，inputs 由 BKFara 原样透传给蓝盾流水线，因此流水线调用 BKM
    # 所需的业务与租户标识也放在这一层，与顶层同名字段重复是有意的。
    bk_biz_id = serializers.IntegerField(label="业务 ID")
    bk_tenant_id = serializers.CharField(label="租户 ID", max_length=64)
    repository_alias = serializers.CharField(label="蓝盾代码库别名", max_length=255)
    # 为兼容已定稿的 BKFara/蓝盾变量名，key 继续使用 *_id(s)；值语义是
    # AIDEV 稳定英文编码，不是上游数据库数字主键。
    agent_id = serializers.CharField(label="智能体编码", max_length=64, required=False, allow_blank=True, default="")
    # 多值字段以英文逗号分隔而非 JSON 数组：inputs 会原样透传成蓝盾流水线变量，
    # 而流水线变量只能是字符串。直接给出分隔好的字符串，模板可原样转手给下游插件，
    # 既不依赖 BKFara 的数组序列化方式，也免去模板解析后再拼接。
    #
    # 这两个字段不设长度上限。其余字段的 max_length 与对应数据库列宽一致，属于永远不会
    # 触发的兜底；而这里的值由执行快照拼接得到，长度随资源数量增长，是唯一可能真正撞上
    # 限制的字段。出站载荷由 BKM 自己拼装、不是外部输入，一旦校验失败会被
    # _handle_upstream_error 当成可重试的上游故障，导致执行记录无限重试。要限制资源
    # 数量应放在规则配置入口，那里是用户输入且能直接返回错误。
    skill_ids = serializers.CharField(
        label="Skill 编码（英文逗号分隔）",
        required=False,
        default="",
        allow_blank=True,
    )
    knowledge_base_ids = serializers.CharField(
        label="知识库编码（英文逗号分隔）",
        required=False,
        default="",
        allow_blank=True,
    )
    alert_id = serializers.CharField(label="告警 ID", max_length=64)
    # BKFara 将固定占位符替换为 trigger 创建的任务 ID，供流水线回调时关联任务。
    BKFARA_TASK_ID = serializers.ChoiceField(
        label=_("BKFara 任务 ID 运行时占位符"),
        choices=(SOURCE_ANALYSIS_BKFARA_TASK_ID_PLACEHOLDER,),
    )
    # BKM 只传固定占位符。BKFara 在用户态 trigger 请求内将其替换为当前用户的
    # access_token，再注入同名蓝盾变量；真实 Token 不进入 BKM。
    BKAPI_ACCESS_TOKEN = serializers.ChoiceField(
        label=_("蓝鲸 API 访问凭证运行时占位符"),
        choices=(SOURCE_ANALYSIS_BKAPI_ACCESS_TOKEN_PLACEHOLDER,),
    )
    AIDEV_ACCESS_TOKEN = serializers.ChoiceField(
        label=_("AIDEV 访问凭证运行时占位符"),
        choices=(SOURCE_ANALYSIS_AIDEV_ACCESS_TOKEN_PLACEHOLDER,),
    )
    BKAI_MCP_ENV = serializers.CharField(label=_("源码分析监控环境"))

    def to_internal_value(self, data):
        if isinstance(data, dict):
            unknown_fields = set(data) - set(self.fields)
            if unknown_fields:
                raise serializers.ValidationError({field: "Unexpected field." for field in sorted(unknown_fields)})
        return super().to_internal_value(data)


class BkFaraSourceAnalysisBaseResource(APIResource):
    """BKFara Issue 源码分析四接口的公共网关与错误协议适配。"""

    module_name = "bkfara"
    INSERT_BK_USERNAME_TO_REQUEST_DATA = False
    client_operation = ""
    require_user_access_token = False

    @property
    def base_url(self):
        return settings.BKFARA_APIGW_BASE_URL

    @staticmethod
    def _normalize_error_data(error_data):
        """把标准错误 envelope 归一为 data.error，兼容 HTTP 4xx 被序列化为 bytes 文本。"""

        if not isinstance(error_data, dict):
            return error_data
        if isinstance(error_data.get("error"), dict):
            return error_data["error"]

        message = error_data.get("message")
        if not isinstance(message, str):
            return error_data
        try:
            raw_body = ast.literal_eval(message)
            if isinstance(raw_body, bytes):
                raw_body = raw_body.decode()
            response_data = json.loads(raw_body)
        except (SyntaxError, TypeError, ValueError, UnicodeDecodeError, json.JSONDecodeError):
            return error_data
        if isinstance(response_data, dict) and isinstance(response_data.get("error"), dict):
            return response_data["error"]
        return error_data

    @staticmethod
    def _get_user_access_token(username: str = "") -> str:
        """通过 bkoauth 取得用户态 access_token。

        Web 请求使用当前登录态换取并缓存 Token；Celery 没有原始请求，按执行快照中的
        用户名恢复缓存 Token。bkoauth 会根据部署环境适配 bk_ticket / bk_token，业务侧
        不感知具体登录凭证类型。
        """

        if username:
            token = oauth_client.get_access_token_by_user(username)
        else:
            request = get_request(peaceful=True)
            if request is None:
                raise TokenNotExist("current request is unavailable")
            token = oauth_client.get_access_token(request)

        access_token = getattr(token, "access_token", "")
        if not access_token:
            raise TokenNotExist("user access token is empty")
        return access_token

    def _build_client(self, bk_tenant_id: str, username: str = "") -> BKFaraClient:
        """为单次调用创建独立客户端，避免单例 Resource 串用用户凭证。"""

        client = BKFaraClient(endpoint=self.base_url, stage="")
        authorization = {
            "bk_app_code": settings.APP_CODE,
            "bk_app_secret": settings.SECRET_KEY,
        }
        if self.require_user_access_token:
            authorization["access_token"] = self._get_user_access_token(username)
        client.update_bkapi_authorization(**authorization)
        client.disable_ssl_verify()

        headers = {"X-Bk-Tenant-Id": bk_tenant_id}
        language = translation.get_language()
        if language:
            headers["blueking-language"] = language
        client.update_headers(headers)
        return client

    @staticmethod
    def _get_response_error_data(error: ResponseError):
        try:
            return error.response_json()
        except (TypeError, ValueError, json.JSONDecodeError):
            return {"message": error.response_text or str(error)}

    def perform_request(self, validated_request_data):
        validated_request_data = dict(validated_request_data)
        username = validated_request_data.pop("bk_username", "")

        bk_tenant_id = validated_request_data.get("bk_tenant_id", "")
        client = self._build_client(bk_tenant_id, username)
        operation = getattr(client.source_analysis, self.client_operation)

        try:
            if self.method == "GET":
                result = operation(params=validated_request_data, timeout=self.TIMEOUT)
            else:
                result = operation(data=validated_request_data, timeout=self.TIMEOUT)
        except ResponseError as error:
            error_data = self._normalize_error_data(self._get_response_error_data(error))
            self.report_api_failure_metric(
                error_code=error.error_code or error.response_status_code or 0,
                exception_type=type(error).__name__,
            )
            raise BKAPIError(system_name=self.module_name, url=self.action, result=error_data) from error

        if not isinstance(result, dict):
            return result

        ret_code = result.get("code", -1)
        self.report_api_request_count_metric(ret_code)
        if result.get("result") is False:
            error_data = self._normalize_error_data(result)
            self.report_api_failure_metric(error_code=ret_code, exception_type=BKAPIError.__name__)
            raise BKAPIError(system_name=self.module_name, url=self.action, result=error_data)
        return self.render_response_data(validated_request_data, result.get("data"))


class EnsureSourceAnalysisSceneResource(BkFaraSourceAnalysisBaseResource):
    """幂等初始化或对齐业务源码分析场景。"""

    action = "/incident/issue_analysis/ensure_scene/"
    method = "POST"
    client_operation = "ensure_scene"
    require_user_access_token = True

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务 ID")
        bk_tenant_id = serializers.CharField(label="租户 ID", max_length=64)
        devops_project_id = serializers.CharField(label="蓝盾项目 ID", max_length=128)
        client_request_id = UUIDStringField(label="幂等请求 ID", max_length=36)
        bk_username = serializers.CharField(label="操作人", max_length=64, write_only=True, required=False)


class GetSourceAnalysisSceneStatusResource(BkFaraSourceAnalysisBaseResource):
    """查询源码分析场景的异步初始化状态。"""

    action = "/incident/issue_analysis/get_scene_status/"
    method = "GET"
    client_operation = "get_scene_status"

    class RequestSerializer(serializers.Serializer):
        provision_id = serializers.CharField(label="场景初始化 ID", max_length=128)
        bk_tenant_id = serializers.CharField(label="租户 ID", max_length=64)


class TriggerSourceAnalysisResource(BkFaraSourceAnalysisBaseResource):
    """按 client_request_id 幂等触发一次源码分析。"""

    action = "/incident/issue_analysis/trigger/"
    method = "POST"
    client_operation = "trigger"
    require_user_access_token = True

    class RequestSerializer(serializers.Serializer):
        issue_id = serializers.CharField(label="Issue ID", max_length=64)
        bk_biz_id = serializers.IntegerField(label="业务 ID")
        bk_tenant_id = serializers.CharField(label="租户 ID", max_length=64)
        devops_project_id = serializers.CharField(label="蓝盾项目 ID", max_length=128)
        client_request_id = UUIDStringField(label="幂等请求 ID", max_length=36)
        inputs = SourceAnalysisInputsSerializer(label="分析输入")
        bk_username = serializers.CharField(label="操作人", max_length=64, write_only=True, required=False)


class GetSourceAnalysisTaskResource(BkFaraSourceAnalysisBaseResource):
    """查询源码分析任务状态及终态结果。"""

    action = "/incident/issue_analysis/get_task/"
    method = "GET"
    client_operation = "get_task"

    class RequestSerializer(serializers.Serializer):
        analysis_task_id = serializers.CharField(label="BKFara 分析任务 ID", max_length=128)
        bk_tenant_id = serializers.CharField(label="租户 ID", max_length=64)


class GetIncidentDiagnosisResource(IncidentBaseResource):
    """
    获取故障诊断面板数据(incident_diagnosis.sub_panels)

    替代旧的 api.bkdata.get_incident_analysis_results，由 incident_manager 聚合动态编排结果后返回。
    """

    action = "/incident/incident_analysis/get_incident_diagnosis/"
    method = "GET"

    class RequestSerializer(serializers.Serializer):
        scope_type = serializers.CharField(label="空间类型", required=False, default="bkcc")
        scope_value = serializers.CharField(label="空间ID", required=False)
        bk_biz_id = serializers.IntegerField(label="业务ID", required=False)
        incident_id = serializers.IntegerField(label="故障ID", required=True)


class StartAlertAnalysisResource(IncidentBaseResource):
    """用户明确要求重新分析时创建或复用手动任务。"""

    action = "/incident/incident_analysis/start_alert_analysis/"
    method = "POST"

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        alert_id = serializers.RegexField(r"^[0-9]{1,32}\Z")
        request_key = serializers.CharField(max_length=128)
        bk_username = serializers.CharField(max_length=64)

        def validate_bk_biz_id(self, value):
            if not value or value in MONITOR_SCOPE_QUERY_SENTINELS:
                raise serializers.ValidationError("请指定单个有效的业务或空间")
            return value


class GetAlertAnalysisResultResource(IncidentBaseResource):
    """按空间和告警 ID 读取独立分析，可在缺少结果时请求关联故障摘要。"""

    action = "/incident/incident_analysis/get_alert_analysis_result/"
    method = "GET"

    class RequestSerializer(serializers.Serializer):
        scope_type = serializers.CharField(label="空间类型", required=False, default="bkcc")
        scope_value = serializers.CharField(label="空间ID", required=False)
        bk_biz_id = serializers.IntegerField(label="业务ID", required=False)
        alert_id = serializers.CharField(label="告警ID", required=True, max_length=255)
        analysis_id = serializers.CharField(label="分析ID", required=False, allow_blank=True, max_length=128)
        include_incident = serializers.BooleanField(label="独立报告缺失时复用关联故障", required=False)
        include_incident_context = serializers.BooleanField(label="无独立分析时返回关联故障摘要", required=False)
        mock = serializers.BooleanField(label="是否启用联调测试数据", required=False, default=False)
        mock_scenario = serializers.CharField(label="联调测试场景", required=False, allow_blank=True, max_length=64)
        bk_username = serializers.CharField(label="操作人", required=False, allow_blank=True, max_length=64)

        def validate(self, attrs):
            # 指定任务的轮询和历史回放只读该任务，联调请求也不能引用真实故障。
            for option in ("include_incident", "include_incident_context"):
                if attrs.get("analysis_id") or attrs["mock"] or not attrs.get(option):
                    attrs.pop(option, None)
            return attrs


class IncidentWorkspaceEvidenceBaseResource(IncidentBaseResource):
    """Workspace 只读证据查询公共基类：携带应用与当前用户双凭证，单例线程安全，不在 Query 注入 bk_username。"""

    INSERT_BK_USERNAME_TO_REQUEST_DATA = False
    USE_IMPLICIT_USER_AUTH = False
    TIMEOUT = 8

    @staticmethod
    def _clean_user_auth(raw_auth) -> dict[str, str]:
        return clean_gateway_user_auth(raw_auth)

    @staticmethod
    def _resolve_tenant_id(params: dict) -> str:
        explicit = str(params.pop("bk_tenant_id", "") or "").strip()
        if explicit:
            return explicit
        biz_id = params.get("bk_biz_id")
        if isinstance(biz_id, int) and not isinstance(biz_id, bool) and biz_id != 0:
            try:
                space = SpaceApi.get_space_detail(bk_biz_id=biz_id)
                if space and getattr(space, "bk_tenant_id", None):
                    return str(space.bk_tenant_id)
            except Exception:  # pylint: disable=broad-except
                pass
        req_tenant = get_request_tenant_id(peaceful=True)
        return str(req_tenant).strip() if req_tenant else DEFAULT_TENANT_ID

    def _build_gateway_headers(self, *, bk_tenant_id: str, user_auth: dict[str, str]) -> dict[str, str]:
        headers = {
            "x-bkapi-authorization": json.dumps(
                {
                    "bk_app_code": settings.APP_CODE,
                    "bk_app_secret": settings.SECRET_KEY,
                    **user_auth,
                }
            ),
            "X-Bk-Tenant-Id": bk_tenant_id,
        }
        language = translation.get_language()
        if language:
            headers["blueking-language"] = language
        return headers

    def perform_request(self, validated_request_data):
        params = dict(validated_request_data)
        raw_user_auth = params.pop("_user_auth", None)
        user_auth = self._clean_user_auth(raw_user_auth if raw_user_auth is not None else extract_gateway_user_auth())
        if not user_auth:
            raise PermissionDenied("缺少可用于网关验签的当前用户登录凭证")

        bk_tenant_id = self._resolve_tenant_id(params)
        params = self.convert_bk_biz_id_to_scope_value(params, {})
        if params.get("scope_type") != "bkcc":
            raise PermissionDenied("Workspace 只读证据当前仅支持 bkcc 业务空间")

        request_url = self.get_request_url(params)
        ca_bundle = getattr(settings, "BKFARA_CA_BUNDLE", "")
        if ca_bundle and (not isinstance(ca_bundle, str) or not Path(ca_bundle).is_file()):
            raise BKAPIError(
                system_name=self.module_name,
                url=self.action,
                result={"message": "BKFARA_CA_BUNDLE must reference a trusted CA file"},
            )
        verify_tls: str | bool = ca_bundle or True
        headers = self._build_gateway_headers(bk_tenant_id=bk_tenant_id, user_auth=user_auth)
        try:
            response = self.session.get(
                url=request_url,
                params=params,
                headers=headers,
                verify=verify_tls,
                timeout=self.TIMEOUT,
            )
            try:
                response.raise_for_status()
            except HTTPError as err:
                self.report_api_failure_metric(
                    error_code=getattr(response, "status_code", 0), exception_type="HTTPError"
                )
                raise BKAPIError(system_name=self.module_name, url=self.action, result=str(response.text)) from err
            result_json = response.json()
        except (ReadTimeout, ReadTimeoutError) as err:
            self.report_api_failure_metric(error_code=0, exception_type=type(err).__name__)
            raise BKAPIError(system_name=self.module_name, url=self.action, result=_("接口返回结果超时")) from err

        if not isinstance(result_json, dict):
            return result_json
        ret_code = result_json.get("code", -1)
        self.report_api_request_count_metric(code=ret_code)
        if result_json.get("result") is False or (not result_json.get("result", True) and ret_code != 0):
            self.report_api_failure_metric(error_code=ret_code, exception_type=BKAPIError.__name__)
            raise BKAPIError(system_name=self.module_name, url=self.action, result=result_json)
        return self.render_response_data(params, result_json.get("data"))


class _WorkspaceEvidenceSubjectSerializer(serializers.Serializer):
    scope_type = serializers.CharField(label="空间类型", required=False, default="bkcc")
    scope_value = serializers.CharField(label="空间ID", required=False)
    bk_biz_id = serializers.IntegerField(label="业务ID", required=False)
    alert_id = serializers.CharField(label="告警ID", required=False, allow_blank=True, max_length=255)
    incident_id = serializers.CharField(label="故障ID", required=False, allow_blank=True, max_length=64)
    bk_tenant_id = serializers.CharField(label="租户ID", required=False, allow_blank=True, max_length=64)
    _user_auth = serializers.DictField(label="用户网关凭证", required=False, write_only=True)

    def validate(self, attrs):
        for field in ("alert_id", "incident_id", "bk_tenant_id"):
            val = str(attrs.get(field) or "").strip()
            if val:
                attrs[field] = val
            else:
                attrs.pop(field, None)
        if ("alert_id" in attrs) == ("incident_id" in attrs):
            raise serializers.ValidationError("必须且仅能指定 alert_id 或 incident_id 之一")
        return attrs


class FindAnalysisEvidenceResource(IncidentWorkspaceEvidenceBaseResource):
    """按告警或故障只读发现 Workspace 已发布证据与判断。"""

    action = "/incident/incident_analysis/find_analysis_evidence/"
    method = "GET"

    class RequestSerializer(_WorkspaceEvidenceSubjectSerializer):
        before = serializers.IntegerField(label="分页游标", required=False, min_value=1, max_value=2**63 - 1)


class ReadAnalysisEvidenceResource(IncidentWorkspaceEvidenceBaseResource):
    """按固定版本引用三元组只读回读 Workspace 证据摘要。"""

    action = "/incident/incident_analysis/read_analysis_evidence/"
    method = "GET"

    class RequestSerializer(_WorkspaceEvidenceSubjectSerializer):
        workspace_id = UUIDStringField(label="协作空间ID", required=True)
        record_id = UUIDStringField(label="记录ID", required=True)
        record_version = serializers.IntegerField(label="记录版本", required=True, min_value=1, max_value=2**31 - 1)


class GetPanelDetailResource(IncidentBaseResource):
    """获取故障诊断记录的侧滑详情数据。"""

    action = "/incident/incident_analysis/get_panel_detail/"
    method = "POST"

    class RequestSerializer(serializers.Serializer):
        scope_type = serializers.CharField(label="空间类型", required=False, default="bkcc")
        scope_value = serializers.CharField(label="空间ID", required=False)
        bk_biz_id = serializers.IntegerField(label="业务ID", required=False)
        incident_id = serializers.IntegerField(label="故障ID", required=True)
        incident_task_id = serializers.IntegerField(label="故障分析任务ID", required=False, allow_null=True)
        drawer_type = serializers.ChoiceField(label="侧滑类型", choices=("event", "log", "trace"), required=True)
        detail_ref = serializers.DictField(label="详情引用", required=True)
        page = serializers.IntegerField(label="页码", required=False, default=1, min_value=1)
        page_size = serializers.IntegerField(label="每页数量", required=False, default=30, min_value=1, max_value=1000)
        sort_list = serializers.ListField(
            required=False,
            max_length=10,
            child=serializers.ListField(child=serializers.CharField(), min_length=2, max_length=2),
        )


class GetIncidentDetailResource(IncidentBaseResource):
    """获取 incident_manager 故障详情。"""

    action = "/incident/incident/get_incident_detail/"
    method = "GET"

    class RequestSerializer(serializers.Serializer):
        incident_id = serializers.IntegerField(label="故障ID", required=True)

    def perform_request(self, validated_request_data):
        return APIResource.perform_request(self, validated_request_data)


class UpdateIncidentDetailResource(IncidentBaseResource):
    """更新 incident_manager 故障详情。"""

    action = "/incident/bkmonitor_api/update_incident_detail/"
    method = "POST"

    class RequestSerializer(serializers.Serializer):
        incident_id = serializers.IntegerField(label="故障ID", required=True)
        bk_biz_id = serializers.IntegerField(label="业务ID", required=False)
        incident_name = serializers.CharField(label="故障名称", required=False)
        incident_reason = serializers.CharField(label="故障原因", required=False, allow_null=True, allow_blank=True)
        level = serializers.CharField(label="故障级别", required=False)
        status = serializers.CharField(label="故障状态", required=False)
        assignees = serializers.ListField(label="故障负责人", required=False)
        handlers = serializers.ListField(label="故障处理人", required=False)
        labels = serializers.ListField(label="故障标签", required=False)
        feedback = serializers.DictField(label="故障反馈内容", required=False)
        end_time = serializers.IntegerField(label="故障结束时间", required=False, allow_null=True)
        bkmonitor_received_time = serializers.IntegerField(label="监控接收故障事件时间", required=False)

    def perform_request(self, validated_request_data):
        return APIResource.perform_request(self, validated_request_data)


class GetIncidentSnapshotResource(IncidentBaseResource):
    """获取 incident_manager 故障快照。"""

    action = "/incident/bkmonitor_api/get_incident_snapshot/"
    method = "GET"

    class RequestSerializer(serializers.Serializer):
        snapshot_id = serializers.CharField(label="快照ID", required=True)

    def perform_request(self, validated_request_data):
        return APIResource.perform_request(self, validated_request_data)


class GetConfigResource(IncidentBaseResource):
    action = "/incident/incident_config/list_configs/"
    method = "POST"

    class RequestSerializer(serializers.Serializer):
        config_type = serializers.CharField(label="配置类型", default="data_source")
        scope_type = serializers.CharField(label="空间类型", required=False, default="bkcc")
        scope_value = serializers.CharField(label="空间ID", required=False)
        bk_biz_id = serializers.IntegerField(label="业务ID", required=False)
        bk_biz_id_list = serializers.ListField(label="业务ID列表", required=False)
        scope_id_list = serializers.ListField(child=serializers.CharField(), label="作用域ID列表", required=False)
        page = serializers.IntegerField(label="页码", required=False, default=1)
        page_size = serializers.IntegerField(label="每页大小", required=False, default=1000)


class CreateListConfigResource(IncidentBaseResource):
    action = "/incident/incident_config/create_list_config/"
    method = "POST"

    class RequestSerializer(serializers.Serializer):
        config_type = serializers.CharField(label="配置类型", required=True)
        scope_type = serializers.CharField(label="空间类型", required=False, default="bkcc")
        scope_value = serializers.CharField(label="空间ID", required=False)
        bk_biz_id = serializers.IntegerField(label="业务ID", required=False)
        content_list = serializers.ListField(label="配置内容", required=False)
        bk_biz_id_config = serializers.JSONField(label="scope_id配置", required=False)


class FetchGlobalVariablesResource(IncidentBaseResource):
    action = "/incident/incident_config/fetch_global_variables/"
    method = "GET"
