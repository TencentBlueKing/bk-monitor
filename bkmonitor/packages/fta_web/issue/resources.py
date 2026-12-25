"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import logging
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed, wait
from datetime import timedelta
import hashlib
import json
import re
from threading import BoundedSemaphore
import time
from urllib.parse import quote
import uuid

from bkapi_client_core.exceptions import ResponseError
from django.conf import settings
from django.db import IntegrityError, transaction
from django.http import HttpResponseRedirect
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.csrf import csrf_exempt
from rest_framework import serializers, exceptions
from rest_framework.decorators import api_view

from bkoauth.client import oauth_client
from bkoauth.exceptions import TokenException, TokenNotExist
from bkm_space.utils import bk_biz_id_to_space_uid
from bkmonitor.action.alert_assign import AlertAssignMatchManager, AssignRuleMatch
from bkmonitor.documents.alert import AlertDocument
from bkmonitor.documents.base import BulkActionType
from bkmonitor.documents.issue import (
    IssueActivityDocument,
    IssueDocument,
    IssueDocumentWriteError,
    IssueNotFoundError,
)
from bkmonitor.issue_merge import IssueFrozenError, IssueMergeResolver, MergeResolverContext
from bkmonitor.models import (
    IssueSourceAnalysisConfig,
    IssueSourceAnalysisExecution,
    IssueSourceAnalysisRule,
    QueryConfigModel,
    TapdWorkspaceBinding,
    TapdWorkspaceManualUnbind,
)
from bkmonitor.models.issue import IssueMergeRelation, IssueTapdRelation
from bkmonitor.utils.cache import CacheType, using_cache
from bkmonitor.utils.event_related_info import get_alert_relation_info
from bkmonitor.utils.request import get_request, get_request_username
from bkmonitor.utils.tenant import space_uid_to_bk_tenant_id, bk_biz_id_to_bk_tenant_id
from bkmonitor.utils.thread_backend import ThreadPool
from bkmonitor.utils.user import set_local_username
from constants.issue import (
    IssueActivityType,
    IssuePriority,
    IssueStatus,
    SOURCE_ANALYSIS_AIDEV_ACCESS_TOKEN_PLACEHOLDER,
    SourceAnalysisFailureMessage,
    SourceAnalysisFailureStage,
    SOURCE_ANALYSIS_BKAPI_ACCESS_TOKEN_PLACEHOLDER,
    SOURCE_ANALYSIS_BKFARA_TASK_ID_PLACEHOLDER,
    SourceAnalysisResultType,
    SourceAnalysisStage,
    SourceAnalysisStatus,
    SourceAnalysisTriggerType,
)
from core.drf_resource import Resource, api, resource
from core.drf_resource.exceptions import CustomException
from core.errors.api import BKAPIError
from core.errors.common import HTTP404Error
from core.errors.issue import (
    IssueAIAnalysisNotEnabledError,
    IssueRenameConflictError,
    SourceAnalysisConfigNotFoundError,
    SourceAnalysisDefaultRuleCannotDeleteError,
    SourceAnalysisDefaultRuleConditionsInvalidError,
    SourceAnalysisDefaultRulePriorityImmutableError,
    SourceAnalysisExecutionCredentialUnavailableError,
    SourceAnalysisInvalidStatusTransitionError,
    SourceAnalysisOperationConflictError,
    SourceAnalysisRepositoryInvalidError,
    SourceAnalysisRuleIncompleteError,
    SourceAnalysisRulePriorityConflictError,
    SourceAnalysisUpstreamUnavailableError,
)
from fta_web.alert.handlers.alert import AlertQueryHandler
from fta_web.alert.utils import slice_time_interval
from fta_web.issue.handlers.issue import (
    IssueQueryHandler,
)
from fta_web.issue.serializers import IssueSearchSerializer
from fta_web.issue.source_analysis import is_issue_ai_analysis_enabled_for_biz
from fta_web.issue.source_analysis_failure import build_bkfara_failure_message
from fta_web.issue.source_analysis_notice import send_source_analysis_notice
from fta_web.issue.source_analysis_result import (
    SOURCE_ANALYSIS_RESULT_SCHEMA_VERSION,
    SourceAnalysisResultValidationError,
    SourceAnalysisResultValidator,
)
from fta_web.tasks import run_source_analysis_execution
from fta_web.constants import TapdWorkspaceBindStatus
from fta_web.issue.utils.tapd import (
    save_tapd_token,
    verify_signed_state,
    generate_install_url,
    try_bind_importable,
    normalize_redirect_url,
    get_tapd_token,
    delete_tapd_token,
    generate_auth_url,
)

logger = logging.getLogger("root")


def _sanitize_for_log(value) -> str:
    return str(value).replace("\r", "").replace("\n", "")


def build_bkfara_client_request_id(purpose: str, *parts) -> str:
    """从本地稳定标识派生 BKFara UUID 幂等键，网络重试时不会生成新请求。"""

    identity = ":".join(map(str, ("bkmonitor", "source-analysis", purpose, *parts)))
    return str(uuid.uuid5(uuid.NAMESPACE_URL, identity))


class IssueAIAnalysisWhitelistMixin:
    """统一保护 Issue AI 分析的用户态 Resource 入口。"""

    def validate_request_data(self, request_data):
        validated_request_data = super().validate_request_data(request_data)
        if not is_issue_ai_analysis_enabled_for_biz(validated_request_data.get("bk_biz_id")):
            raise IssueAIAnalysisNotEnabledError()
        return validated_request_data


class SourceAnalysisBaseResource(IssueAIAnalysisWhitelistMixin, Resource):
    """源码分析选项、配置与规则接口的公共基类。

    集中承载上游异常收敛、快照序列化、代码库与 AI 资源校验、规则执行身份准备等逻辑，
    子类只实现各自的 perform_request。本类不实现 perform_request，因此是抽象类，
    resource 适配器会跳过它，不会注册成接口。
    """

    CONDITION_METHODS = ("eq", "neq", "include", "exclude", "reg", "nreg", "issuperset")
    CONDITION_CONNECTORS = ("and", "or")

    # 校验 AI 资源权限需要遍历当前用户可见的全部资源，这里约定分页大小与翻页安全上限。
    # AIDEV 侧 page_size 的上限也是 200，无法靠调大分页来减少请求次数。
    AIDEV_PAGE_SIZE = 200
    AIDEV_MAX_PAGES = 100

    # AIDEV 用户态资源类型到列表接口名的映射。带缓存的查询入口只接收类型标识，
    # 因为缓存键由入参 md5 生成，直接传 api 方法对象会让键随对象变化而失效。
    AIDEV_LIST_APIS = {"agents": "list_agents", "skills": "list_skills"}

    # BKFara 的错误详情会展示给前端，只保留协议中用于排障的字段，避免把上游响应中的
    # 其它内容（例如运行参数或鉴权信息）透传给用户。
    BKFARA_ERROR_DETAIL_FIELDS = ("code", "message", "retryable", "request_id", "details")

    @staticmethod
    def db_alias() -> str:
        """源码分析模型由数据库路由放在 monitor_api，事务必须绑定到同一连接。"""

        return IssueSourceAnalysisRule.objects.db

    @staticmethod
    def raise_upstream_unavailable(error: Exception) -> None:
        # ValueError 由本模块对上游响应结构的断言抛出，message 是代码内常量，可安全落日志；
        # 其余异常（如 BKAPIError）可能携带上游响应与鉴权信息，只记录类型名。
        if isinstance(error, ValueError):
            logger.warning("Source analysis option upstream unavailable: ValueError: %s", error)
        else:
            logger.warning("Source analysis option upstream unavailable: %s", type(error).__name__)
        raise SourceAnalysisUpstreamUnavailableError() from error

    @classmethod
    def serialize_bkfara_error_detail(cls, error_data) -> str | None:
        """序列化允许向前端展示的 BKFara 错误字段。"""

        if not isinstance(error_data, dict):
            return None
        if isinstance(error_data.get("error"), dict):
            error_data = error_data["error"]
        # 标准 BKFara error 对象必须带 code；拒绝透传仅含 message 的非协议响应，
        # 因为 API 客户端可能把无法解析的整段 HTTP body 放进 message。
        if error_data.get("code") is None:
            return None

        safe_error = {field: error_data[field] for field in cls.BKFARA_ERROR_DETAIL_FIELDS if field in error_data}
        if not safe_error:
            return None
        return json.dumps(safe_error, ensure_ascii=False, default=str)

    @staticmethod
    def to_timestamp(value) -> int | None:
        return int(value.timestamp()) if value else None

    @staticmethod
    def unique_resource_ids(resource_ids: list[str]) -> list[str]:
        """AI 资源按无序集合持久化，排序后返回可重复序列化的稳定结果。"""

        return sorted(set(resource_ids))

    @classmethod
    def serialize_config(cls, config: IssueSourceAnalysisConfig | None, bk_biz_id: int) -> dict:
        if config is None:
            return {
                "bk_biz_id": bk_biz_id,
                "bkci_project_id": None,
                "repository_alias": None,
                "updated_by": None,
                "updated_at": None,
            }
        return {
            "bk_biz_id": config.bk_biz_id,
            "bkci_project_id": config.bkci_project_id,
            "repository_alias": config.repository_alias,
            "updated_by": config.update_user,
            "updated_at": cls.to_timestamp(config.update_time),
        }

    @classmethod
    def serialize_rule(cls, rule: IssueSourceAnalysisRule) -> dict:
        return {
            "id": rule.id,
            "bk_biz_id": rule.bk_biz_id,
            "priority": rule.priority,
            "is_enabled": rule.is_enabled,
            "is_default": rule.is_default,
            "conditions": rule.conditions,
            "bkci_project_id": rule.bkci_project_id,
            "repository_alias": rule.repository_alias,
            "agent_id": rule.agent_id,
            "skill_ids": rule.skill_ids,
            "knowledge_base_ids": rule.knowledge_base_ids,
            "run_as_user": rule.run_as_user,
            "created_by": rule.create_user,
            "created_at": cls.to_timestamp(rule.create_time),
            "updated_by": rule.update_user,
            "updated_at": cls.to_timestamp(rule.update_time),
        }

    @classmethod
    def validate_repository(cls, bk_biz_id: int, bkci_project_id: str, repository_alias: str) -> None:
        """校验代码库别名属于该蓝盾项目，选项口径与前端下拉列表保持一致。"""

        repositories = resource.issue.list_source_analysis_bkci_repositories(
            bk_biz_id=bk_biz_id, bkci_project_id=bkci_project_id
        )
        if not any(repository["id"] == repository_alias for repository in repositories["list"]):
            raise SourceAnalysisRepositoryInvalidError()

    @staticmethod
    def parse_aidev_page(upstream_data) -> tuple[list[dict], int]:
        """归一化 AIDEV 列表响应，兼容裸数组与 {count, results} 两种形态。"""

        if isinstance(upstream_data, list):
            items = upstream_data
            total = len(items)
        elif isinstance(upstream_data, dict):
            items = upstream_data.get("results")
            total = upstream_data.get("count")
        else:
            raise ValueError("invalid AIDEV resource response")

        if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
            raise ValueError("invalid AIDEV resource list")
        if total is None:
            total = len(items)
        try:
            return items, int(total)
        except (TypeError, ValueError) as error:
            raise ValueError("invalid AIDEV resource total") from error

    @classmethod
    def list_visible_aidev_items(
        cls,
        list_resources: Callable,
        id_field: str,
        **request_params,
    ) -> list[dict]:
        """遍历 AIDEV 全部分页，返回当前用户可见资源的上游原始条目。

        选项接口和启用校验共用这一次遍历：前者取名称与空间做展示，后者只取稳定英文编码做校验。
        AIDEV 分页只是上游实现细节，不透给前端，因此这里按指定编码字段去重后返回全量条目。
        """

        request_params = {"space_id": "all", **request_params}
        items_by_identifier: dict[str, dict] = {}
        page = 1
        while page <= cls.AIDEV_MAX_PAGES:
            items, total = cls.parse_aidev_page(
                list_resources(page=page, page_size=cls.AIDEV_PAGE_SIZE, **request_params)
            )
            try:
                for item in items:
                    items_by_identifier[str(item[id_field])] = item
            except (KeyError, TypeError) as error:
                raise ValueError("invalid AIDEV resource item") from error
            if len(items_by_identifier) >= total or not items:
                return list(items_by_identifier.values())
            page += 1
        raise ValueError("AIDEV resource pagination exceeds safety limit")

    @staticmethod
    @using_cache(CacheType.AIDEV)
    def query_visible_aidev_items(resource_type: str, id_field: str, bk_username: str = "") -> list[dict]:
        """选项接口专用的带缓存全量查询。

        一次下拉展开就要遍历上游全部分页，千级资源约 5 次请求，Agent 与 Skill 两个选择器
        叠加后单次打开规则编辑侧弹的开销可观，因此按登录用户短期缓存整份列表。
        缓存键同时带请求用户和实际执行人；仓库配置人变化后不会命中旧身份的资源列表。
        """

        base = SourceAnalysisBaseResource
        list_resources = getattr(api.aidev, base.AIDEV_LIST_APIS[resource_type])
        request_params = {"bk_username": bk_username} if bk_username else {}
        return base.list_visible_aidev_items(list_resources, id_field, **request_params)

    @staticmethod
    def list_visible_aidev_space_name_map(bk_username: str = "") -> dict[str, str]:
        """实时查询当前用户可见空间，并转换成 ID 到名称的映射。"""

        request_params = {"bk_username": bk_username} if bk_username else {}
        spaces = api.aidev.list_spaces(**request_params)
        if not isinstance(spaces, list) or any(not isinstance(space, dict) for space in spaces):
            raise ValueError("invalid AIDEV space list")

        space_name_map = {}
        for space in spaces:
            space_id = space.get("space_id")
            space_name = space.get("space_name")
            if space_id is None or not space_name:
                raise ValueError("AIDEV space misses id or name")
            space_name_map[str(space_id)] = str(space_name)
        return space_name_map

    @classmethod
    def load_visible_aidev_knowledge_bases(cls) -> tuple[list[dict], dict[str, str]]:
        """按当前用户可见空间逐一拉取知识库。

        AIDEV 知识库列表要求具体 space_id，省略或传 all 都会返回 400。因此这里先查询
        可见空间，再逐空间遍历全部知识库分页，并按知识库稳定英文编码汇总去重。
        """

        space_name_map = cls.list_visible_aidev_space_name_map()
        items_by_code: dict[str, dict] = {}
        for space_id in space_name_map:
            items = cls.list_visible_aidev_items(
                api.aidev.list_knowledge_bases,
                "knowledgebase_code",
                space_id=space_id,
                order_by="name",
                with_private=True,
            )
            for item in items:
                normalized_item = dict(item)
                # 实际接口会返回 space_id；缺失时用本次查询空间补全，避免展示信息丢失。
                normalized_item.setdefault("space_id", space_id)
                items_by_code.setdefault(str(normalized_item["knowledgebase_code"]), normalized_item)
        return list(items_by_code.values()), space_name_map

    @staticmethod
    @using_cache(CacheType.AIDEV)
    def query_visible_aidev_knowledge_bases() -> tuple[list[dict], dict[str, str]]:
        """知识库选择器专用的用户维度缓存。"""

        return SourceAnalysisBaseResource.load_visible_aidev_knowledge_bases()

    @staticmethod
    def is_rule_complete(rule: IssueSourceAnalysisRule) -> bool:
        # 智能体、知识库、Skill 都不是启用前提；禁用规则也不要求提前持久化执行身份。
        return bool(rule.is_default or rule.conditions)

    @staticmethod
    def get_aidev_run_as_user(bk_biz_id: int) -> str:
        """选择器使用实际执行身份；固定跨环境 Token 不从本地用户恢复凭证。"""

        if settings.AIDEV_ACCESS_TOKEN:
            return ""
        config = IssueSourceAnalysisConfig.objects.filter(bk_biz_id=bk_biz_id).first()
        if config is None or config.update_user in {"", "unknown"}:
            raise SourceAnalysisExecutionCredentialUnavailableError()
        return config.update_user

    @classmethod
    def validate_rule_definition(cls, rule: IssueSourceAnalysisRule, config: IssueSourceAnalysisConfig | None) -> None:
        """校验不依赖用户凭证的规则结构，避免鉴权错误覆盖更直接的配置错误。"""

        if config is None:
            raise SourceAnalysisConfigNotFoundError()
        if not (rule.is_default or rule.conditions):
            raise SourceAnalysisRuleIncompleteError()

    @classmethod
    def validate_rule_local(cls, rule: IssueSourceAnalysisRule, config: IssueSourceAnalysisConfig | None) -> None:
        """只依赖本地数据的启用前校验，可以安全地放在事务内复核。"""

        cls.validate_rule_definition(rule, config)
        if not rule.run_as_user:
            raise SourceAnalysisExecutionCredentialUnavailableError()

    @classmethod
    def prepare_config_run_as_user(cls) -> str:
        """保存仓库绑定前持久化配置人的 Token，供该业务全部规则执行。"""

        request = get_request(peaceful=True)
        username = get_request_username()
        if request is None or not username:
            raise SourceAnalysisExecutionCredentialUnavailableError()

        try:
            token = oauth_client.get_access_token(request)
            if not getattr(token, "access_token", ""):
                raise TokenNotExist("current user access token is empty")

            persisted_token = oauth_client.get_access_token_by_user(username)
            if not getattr(persisted_token, "access_token", ""):
                raise TokenNotExist("persisted user access token is empty")
        except TokenException as error:
            logger.warning("Source analysis config run-as token unavailable: username=%s", username)
            raise SourceAnalysisExecutionCredentialUnavailableError() from error
        return username

    @classmethod
    def apply_rule_patch(
        cls,
        rule: IssueSourceAnalysisRule,
        patch: dict,
        config: IssueSourceAnalysisConfig | None,
    ) -> IssueSourceAnalysisRule:
        """把 PATCH 字段套用到规则上，并继承仓库绑定及配置人身份。"""

        if rule.is_default:
            if "priority" in patch:
                raise SourceAnalysisDefaultRulePriorityImmutableError()
            if patch.get("conditions"):
                raise SourceAnalysisDefaultRuleConditionsInvalidError()

        for field, value in patch.items():
            setattr(rule, field, value)
        if rule.is_default:
            rule.conditions = []
        rule.bkci_project_id = config.bkci_project_id if config else None
        rule.repository_alias = config.repository_alias if config else None
        rule.run_as_user = config.update_user if config and config.update_user not in {"", "unknown"} else ""
        return rule


class SourceAnalysisExecutionBaseResource(IssueAIAnalysisWhitelistMixin, Resource):
    """Issue 源码分析执行入口的公共业务逻辑。

    首次触发负责选择当前输入并落执行记录；异步任务随后复用本类完成 BKFara 创建、执行、
    轮询与异常恢复。Celery task 只负责调度，避免把业务状态机散落到任务入口。
    """

    ISSUE_QUERY_FALLBACK_BUFFER = 7 * 86400
    RECOVERY_STALE_SECONDS = 60
    RECOVERY_BATCH_SIZE = 200

    DEFAULT_POLL_INTERVAL = 10
    UPSTREAM_RETRY_TIMEOUT = timedelta(minutes=15)
    BKFARA_SCENE_ACTIVE_STATUSES = {"pending", "provisioning"}
    BKFARA_TASK_ACTIVE_STATUSES = {"queued", "running"}
    BKFARA_TASK_PHASE_STAGES = {
        "bkflow_starting": SourceAnalysisStage.SOURCE_PREPARING,
        "devops_queued": SourceAnalysisStage.SOURCE_PREPARING,
        "start_unknown": SourceAnalysisStage.SOURCE_PREPARING,
        "devops_running": SourceAnalysisStage.ANALYZING,
        "result_collecting": SourceAnalysisStage.ANALYZING,
    }
    BKCI_EXECUTION_PROVIDER = "bkci"
    BKCI_TRACE_IDENTIFIER_FIELDS = {
        "project_id": "devops_project_id",
        "pipeline_id": "pipeline_id",
        "build_id": "build_id",
    }

    SOURCE_ANALYSIS_FAILURE_STAGES = {value for value, _label in SourceAnalysisFailureStage.CHOICES}

    NO_MATCHED_RULE = "no_matched_rule"
    RULE_DISABLED = "rule_disabled"
    UNAVAILABLE_REASON_DISPLAYS = {
        NO_MATCHED_RULE: _("当前 Issue 未匹配到可用的源码分析规则。"),
        RULE_DISABLED: _("当前 Issue 匹配的源码分析规则已停用。"),
    }

    OVERVIEW_EXECUTION_FIELDS = (
        "analysis_id",
        "status",
        "status_display",
        "stage",
        "stage_display",
        "updated_at",
        "failure",
    )

    @staticmethod
    def db_alias() -> str:
        return IssueSourceAnalysisExecution.objects.db

    @staticmethod
    def resolve_issue_scope(bk_biz_id: int, issue_id: str) -> tuple[str, list[str]]:
        """严格解析执行记录归属 Issue 与参与最新告警查询的物理 Issue。

        展示链路允许合并关系查询失败时 fail-open，但执行链路不能在关系未知时按 member
        创建活动记录，否则 main 与 member 可能分别占用活动位。这里复用同一个已加载上下文
        同时确定 canonical Issue 和完整告警范围；加载降级时终止触发，让用户稍后重试。
        """

        context = MergeResolverContext(bk_biz_id)
        context.load()
        if context.degraded:
            logger.warning("Source analysis issue merge scope unavailable: bk_biz_id=%s", bk_biz_id)
            raise SourceAnalysisUpstreamUnavailableError()

        canonical_issue_id = context.main_of(issue_id) or issue_id
        alert_issue_ids = [canonical_issue_id]
        alert_issue_ids.extend(member["member_issue_id"] for member in context.members_of(canonical_issue_id))
        return canonical_issue_id, list(dict.fromkeys(alert_issue_ids))

    @staticmethod
    def resolve_display_scope(bk_biz_id: int, issue_id: str) -> tuple[str, list[str]]:
        """解析查询接口的展示作用域，关系服务异常时沿用 Issue 展示链路的 fail-open 语义。"""

        context = MergeResolverContext(bk_biz_id)
        context.load()
        canonical_issue_id = IssueMergeResolver.resolve_display_id(issue_id, context)
        issue_ids = IssueMergeResolver.expand_to_full_ids([canonical_issue_id], context)
        return canonical_issue_id, list(dict.fromkeys(issue_ids))

    @staticmethod
    def get_active_execution(bk_biz_id: int, issue_ids: list[str]) -> IssueSourceAnalysisExecution | None:
        """查询当前合并组内已有的活动执行。

        活动记录创建后 Issue 仍可能被合并，记录上的 ``active_key`` 不会随关系迁移。
        因此必须覆盖主 Issue 和全部活动 member，避免合并后以主 Issue 再创建一条活动记录。
        """

        return IssueSourceAnalysisExecution.objects.filter(
            bk_biz_id=bk_biz_id,
            active_key__in=issue_ids,
        ).first()

    @staticmethod
    def get_latest_execution(bk_biz_id: int, issue_ids: list[str]) -> IssueSourceAnalysisExecution | None:
        """返回合并作用域中的最新执行；前端不回退展示更早的成功结果。"""

        return (
            IssueSourceAnalysisExecution.objects.filter(bk_biz_id=bk_biz_id, issue_id__in=issue_ids)
            .order_by("-id")
            .first()
        )

    @staticmethod
    def raise_operation_conflict(reason: str, message: str) -> None:
        raise SourceAnalysisOperationConflictError(
            {"message": message},
            data={"reason": reason},
        )

    @classmethod
    def _mark_user_access_token_unavailable(cls, execution: IssueSourceAnalysisExecution) -> None:
        logger.warning(
            "Source analysis user access token unavailable, analysis_id=%s",
            execution.analysis_id,
        )
        cls._mark_failed(
            execution,
            failure_stage=SourceAnalysisFailureStage.TASK_CREATE,
            failure_code="USER_ACCESS_TOKEN_UNAVAILABLE",
            failure_message=SourceAnalysisFailureMessage.USER_ACCESS_TOKEN_UNAVAILABLE,
            failure_retryable=True,
        )

    @classmethod
    def dispatch_execution(cls, execution: IssueSourceAnalysisExecution) -> None:
        """确认规则执行用户凭证并推进一次，后续轮询交给 Celery。"""

        try:
            request = get_request(peaceful=True)
            if request is not None and get_request_username() == execution.run_as_user:
                # 配置人自己发起时可用当前登录态补票；他人触发和 Celery 只恢复快照用户。
                token = oauth_client.get_access_token(request)
                if not getattr(token, "access_token", ""):
                    raise TokenNotExist("current execution user access token is empty")
            persisted_token = oauth_client.get_access_token_by_user(execution.run_as_user)
            if not getattr(persisted_token, "access_token", ""):
                raise TokenNotExist("persisted user access token is empty")
        except TokenException:
            cls._mark_user_access_token_unavailable(execution)
            return

        # 首次推进和 Celery 恢复必须使用同一个规则执行身份，不能退回点击人的 request Token。
        next_poll_after_seconds = cls.advance_bkfara_task(execution.analysis_id)
        if next_poll_after_seconds is None:
            return

        try:
            run_source_analysis_execution.apply_async(
                args=(execution.analysis_id,),
                countdown=next_poll_after_seconds,
            )
        except Exception:
            logger.exception(
                "Failed to dispatch source analysis execution, analysis_id=%s",
                execution.analysis_id,
            )

    @classmethod
    def serialize_result(cls, execution: IssueSourceAnalysisExecution) -> dict | None:
        """按定稿协议返回结论卡片和 Markdown 正文，不透传 BKFara 内部字段。"""

        if execution.status != SourceAnalysisStatus.SUCCESS or not isinstance(execution.result_payload, dict):
            return None
        result_card = cls._serialize_result_card(execution.result_payload.get("result_card"))
        result = {
            "schema_version": execution.result_schema_version or execution.result_payload.get("schema_version"),
            "result_type": execution.result_type or execution.result_payload.get("result_type"),
            "result_card": result_card,
            "content_type": execution.result_payload.get("content_type"),
            "content": execution.result_payload.get("content"),
        }
        return result

    @classmethod
    def serialize_execution(cls, execution: IssueSourceAnalysisExecution) -> dict:
        status_display = SourceAnalysisStatus.LABELS.get(execution.status, execution.status)
        if execution.status == SourceAnalysisStatus.SUCCESS:
            status_display = SourceAnalysisResultType.STATUS_LABELS.get(execution.result_type, status_display)

        is_active = execution.status in SourceAnalysisStatus.ACTIVE_STATUSES
        is_failed = execution.status == SourceAnalysisStatus.FAILED
        execution_reference = cls.serialize_execution_reference(execution.execution_reference)
        failure = None
        if is_failed:
            failure_message = execution.failure_message
            if failure_message in SourceAnalysisFailureMessage.LOCALIZED_MESSAGES:
                failure_message = _(failure_message)
            failure = {
                "code": execution.failure_code,
                "message": failure_message,
                "retryable": bool(execution.failure_retryable),
                "request_id": execution.failure_request_id,
                "execution_reference": execution_reference,
            }

        return {
            "analysis_id": execution.analysis_id,
            "status": execution.status,
            "status_display": str(status_display),
            "stage": execution.stage if is_active else None,
            "stage_display": str(SourceAnalysisStage.LABELS.get(execution.stage, execution.stage))
            if is_active and execution.stage
            else None,
            "trigger_type": execution.trigger_type,
            "alert_id": execution.alert_id,
            "attempt": execution.attempt,
            "retry_of_analysis_id": execution.retry_of_analysis_id,
            "triggered_by": execution.create_user or "",
            "run_as_user": execution.run_as_user or "",
            "triggered_at": SourceAnalysisBaseResource.to_timestamp(execution.create_time),
            "started_at": SourceAnalysisBaseResource.to_timestamp(execution.started_at),
            "finished_at": SourceAnalysisBaseResource.to_timestamp(execution.finished_at),
            "updated_at": SourceAnalysisBaseResource.to_timestamp(execution.update_time),
            "execution_reference": execution_reference,
            "failure_stage": execution.failure_stage if is_failed else None,
            "failure": failure,
            "result": cls.serialize_result(execution),
        }

    @classmethod
    def normalize_execution_reference(cls, task_state: dict) -> dict | None:
        """从 BKFara trace 中提取允许持久化的执行定位信息。"""

        trace = task_state.get("trace")
        if not isinstance(trace, dict):
            return None

        identifiers = {}
        for identifier, trace_field in cls.BKCI_TRACE_IDENTIFIER_FIELDS.items():
            value = trace.get(trace_field)
            if not isinstance(value, str) or not value.strip():
                return None
            identifiers[identifier] = value.strip()

        return {
            "provider": cls.BKCI_EXECUTION_PROVIDER,
            "identifiers": identifiers,
        }

    @classmethod
    def serialize_execution_reference(cls, execution_reference) -> dict | None:
        """序列化通用执行定位信息，并由 provider 适配器生成当前环境入口。"""

        if not isinstance(execution_reference, dict):
            return None
        provider = execution_reference.get("provider")
        identifiers = execution_reference.get("identifiers")
        if not isinstance(provider, str) or not isinstance(identifiers, dict):
            return None

        result = {
            "provider": provider,
            "identifiers": identifiers,
            "url": None,
        }
        if provider != cls.BKCI_EXECUTION_PROVIDER or not settings.BK_CI_URL:
            return result

        values = {field: identifiers.get(field) for field in cls.BKCI_TRACE_IDENTIFIER_FIELDS}
        if any(not isinstance(value, str) or not value for value in values.values()):
            return result
        result["url"] = (
            f"{settings.BK_CI_URL.rstrip('/')}/console/pipeline/"
            f"{quote(values['project_id'], safe='')}/{quote(values['pipeline_id'], safe='')}/detail/"
            f"{quote(values['build_id'], safe='')}/executeDetail"
        )
        return result

    @staticmethod
    def _project_fields(value, fields: tuple[str, ...]) -> dict | None:
        if not isinstance(value, dict):
            return None
        return {field: value.get(field) for field in fields}

    @classmethod
    def _serialize_result_card(cls, result_card) -> dict | None:
        if not isinstance(result_card, dict):
            return None
        return {
            "description": result_card.get("description"),
            "responsibility": cls._project_fields(
                result_card.get("responsibility"),
                ("commit_id", "commit_message", "author_name", "bk_username"),
            ),
        }

    @classmethod
    def serialize_overview_result(cls, result: dict | None) -> dict | None:
        """裁剪右侧快览结果，只保留结论分类、说明和可选责任提交。"""

        if result is None:
            return None

        result_card = cls._serialize_result_card(result.get("result_card"))
        if result_card is None:
            return None

        return {
            "result_type": result["result_type"],
            "result_card": result_card,
        }

    @classmethod
    def build_source_analysis_overview(cls, source_analysis_view: dict) -> dict:
        """把完整 SourceAnalysisView 转成常驻快览所需的轻量结构。"""

        latest = source_analysis_view["latest"]
        if latest is None:
            return source_analysis_view

        overview_latest = {field: latest[field] for field in cls.OVERVIEW_EXECUTION_FIELDS}
        overview_latest["result"] = cls.serialize_overview_result(latest["result"])
        return {**source_analysis_view, "latest": overview_latest}

    @staticmethod
    def build_next_execution_context(
        parameters: IssueSourceAnalysisRule | IssueSourceAnalysisExecution,
        *,
        trigger_type: str,
        source: str,
    ) -> dict:
        """构造下一次执行的关联参数预览，不请求上游解析名称。"""

        return {
            "trigger_type": trigger_type,
            "source": source,
            "bkci_project_id": str(parameters.bkci_project_id),
            "repository_alias": str(parameters.repository_alias),
            "agent_id": str(parameters.agent_id),
            "knowledge_base_ids": list(map(str, parameters.knowledge_base_ids)),
            "skill_ids": list(map(str, parameters.skill_ids)),
        }

    @classmethod
    def build_reanalysis_context_preview(
        cls,
        bk_biz_id: int,
        issue_id: str,
        issue_ids: list[str],
        *,
        trigger_type: str = SourceAnalysisTriggerType.REANALYZE,
    ) -> dict | None:
        """按当前规则构造重新分析参数预览；实时依赖异常时不阻断已持久化结果展示。"""

        try:
            alert = cls.get_latest_alert(bk_biz_id, issue_id, issue_ids)
            rule = cls.get_matched_rule(bk_biz_id, alert) if alert is not None else None
            if rule is None:
                return None
            return cls.build_next_execution_context(
                rule,
                trigger_type=trigger_type,
                source="matched_rule_preview",
            )
        except Exception:  # NOCC:broad-except(参数预览是可降级的辅助信息)
            logger.exception(
                "Failed to build source analysis reanalysis preview: bk_biz_id=%s, issue_id=%s",
                bk_biz_id,
                _sanitize_for_log(issue_id),
            )
            return None

    @classmethod
    def build_source_analysis_view(
        cls,
        bk_biz_id: int,
        issue_id: str,
        *,
        include_next_execution_context: bool = True,
    ) -> dict:
        """构造前端统一消费的最新状态视图。"""

        config = IssueSourceAnalysisConfig.objects.filter(bk_biz_id=bk_biz_id).first()
        is_repository_configured = bool(config and config.bkci_project_id and config.repository_alias)
        canonical_issue_id, issue_ids = cls.resolve_display_scope(bk_biz_id, issue_id)
        latest = cls.get_latest_execution(bk_biz_id, issue_ids)
        if latest is not None:
            # 已有执行记录时应持续可见；重试和重新分析都会在写入口重新匹配当前规则。
            result = {
                "is_repository_configured": is_repository_configured,
                "is_configured": True,
                "unavailable_reason": None,
                "unavailable_reason_display": None,
                "latest": cls.serialize_execution(latest),
            }
            if include_next_execution_context:
                next_execution_context = None
                if latest.status == SourceAnalysisStatus.FAILED:
                    # 手动重试始终创建新的执行并重新发起 BKFara trigger；上游
                    # retryable 只描述原任务是否适合自动重试，不限制用户操作。
                    next_execution_context = cls.build_reanalysis_context_preview(
                        bk_biz_id,
                        canonical_issue_id,
                        issue_ids,
                        trigger_type=SourceAnalysisTriggerType.RETRY,
                    )
                elif latest.status == SourceAnalysisStatus.SUCCESS:
                    # 重新分析会重新选择最新告警并匹配当前规则；这里返回同口径的确认前预览。
                    next_execution_context = cls.build_reanalysis_context_preview(
                        bk_biz_id,
                        canonical_issue_id,
                        issue_ids,
                    )
                result["next_execution_context"] = next_execution_context
            return result

        alert = cls.get_latest_alert(bk_biz_id, canonical_issue_id, issue_ids)
        rule, unavailable_reason = cls.get_rule_availability(bk_biz_id, alert)
        result = {
            "is_repository_configured": is_repository_configured,
            "is_configured": rule is not None,
            "unavailable_reason": unavailable_reason,
            "unavailable_reason_display": (
                str(cls.UNAVAILABLE_REASON_DISPLAYS[unavailable_reason]) if unavailable_reason else None
            ),
            "latest": None,
        }
        if include_next_execution_context:
            result["next_execution_context"] = (
                cls.build_next_execution_context(
                    rule,
                    trigger_type=SourceAnalysisTriggerType.INITIAL,
                    source="matched_rule_preview",
                )
                if rule is not None
                else None
            )
        return result

    @classmethod
    def get_latest_alert(cls, bk_biz_id: int, issue_id: str, alert_issue_ids: list[str]) -> AlertDocument | None:
        """查询主 Issue（含活动 member）在触发时刻的最新告警。"""

        issue = IssueDocument.get_issue_or_raise(issue_id, bk_biz_id=bk_biz_id)
        if issue.first_alert_time:
            start_time = int(issue.first_alert_time)
        else:
            # Issue 创建通常晚于首个告警，缺少 first_alert_time 时向前放宽索引范围。
            start_time = int(issue.create_time) - cls.ISSUE_QUERY_FALLBACK_BUFFER

        handler = AlertQueryHandler(
            bk_biz_ids=[bk_biz_id],
            start_time=start_time,
            end_time=int(time.time()),
            # 提前传入严格解析出的完整物理 ID；即使 AlertQueryHandler 的展示层扩展随后
            # fail-open，也不会把已知 member 从本次触发的告警范围中丢失。
            conditions=[{"key": "issue_id", "value": alert_issue_ids, "method": "eq"}],
            ordering=["-create_time", "-seq_id"],
            page=1,
            page_size=1,
            allow_partial=False,
        )
        search_result, _ = handler.search_raw()
        # search_raw 保留 AlertDocument 供运行时匹配；完整性检查与公开 search() 路径保持一致。
        handler._check_search_response_completeness(search_result)
        return next(iter(search_result), None)

    @staticmethod
    def get_alert_cmdb_attributes(alert: AlertDocument) -> dict | None:
        """通过公共 CMDB API 加载匹配需要的主机、集群和模块属性。"""

        event = alert.event
        bk_biz_id = event.bk_biz_id
        bk_host_id = getattr(event, "bk_host_id", None)
        if bk_host_id:
            hosts = api.cmdb.get_host_by_id(bk_biz_id=bk_biz_id, bk_host_ids=[bk_host_id])
        else:
            ip = getattr(event, "ip", None)
            if not ip:
                return None
            host_query = {"ip": ip}
            bk_cloud_id = getattr(event, "bk_cloud_id", None)
            if bk_cloud_id is not None:
                host_query["bk_cloud_id"] = bk_cloud_id
            hosts = api.cmdb.get_host_by_ip(bk_biz_id=bk_biz_id, ips=[host_query])

        if not hosts:
            return None

        host = hosts[0]
        sets = api.cmdb.get_set(bk_biz_id=bk_biz_id, bk_set_ids=list(host.bk_set_ids)) if host.bk_set_ids else []
        modules = (
            api.cmdb.get_module(bk_biz_id=bk_biz_id, bk_module_ids=list(host.bk_module_ids))
            if host.bk_module_ids
            else []
        )
        return {"host": host, "sets": sets, "modules": modules}

    @staticmethod
    def get_alert_match_dimensions(alert: AlertDocument) -> dict:
        """沿用后台告警分派的 CMDB 补全及运行时维度构造口径。"""

        manager = AlertAssignMatchManager(
            alert,
            notice_users=list(getattr(alert, "assignee", []) or []),
            cmdb_attrs=SourceAnalysisExecutionBaseResource.get_alert_cmdb_attributes(alert),
        )
        return manager.dimensions

    @classmethod
    def get_rule_availability(
        cls,
        bk_biz_id: int,
        alert: AlertDocument | None,
    ) -> tuple[IssueSourceAnalysisRule | None, str | None]:
        """返回首条命中的启用规则，并区分“未匹配”与“规则已停用”。"""

        if alert is None:
            return None, cls.NO_MATCHED_RULE

        config = IssueSourceAnalysisConfig.objects.filter(bk_biz_id=bk_biz_id).first()
        rules = list(IssueSourceAnalysisRule.objects.filter(bk_biz_id=bk_biz_id).order_by("-priority", "id"))
        complete_rules = []
        for rule in rules:
            # 兼容旧规则的不同执行人快照，新任务一律继承业务仓库配置；不改写历史执行。
            SourceAnalysisBaseResource.apply_rule_patch(rule, {}, config)
            if not (
                SourceAnalysisBaseResource.is_rule_complete(rule) and rule.bkci_project_id and rule.repository_alias
            ):
                if rule.is_enabled:
                    logger.warning(
                        "Skip incomplete enabled source analysis rule: bk_biz_id=%s, rule_id=%s",
                        bk_biz_id,
                        rule.id,
                    )
                continue
            if rule.is_enabled and not rule.run_as_user:
                logger.warning(
                    "Skip enabled source analysis rule without run-as user: bk_biz_id=%s, rule_id=%s",
                    bk_biz_id,
                    rule.id,
                )
                continue
            complete_rules.append(rule)

        if not complete_rules:
            return None, cls.NO_MATCHED_RULE

        dimensions = cls.get_alert_match_dimensions(alert)

        def first_matched(candidates: list[IssueSourceAnalysisRule]) -> IssueSourceAnalysisRule | None:
            for rule in candidates:
                rule_match = AssignRuleMatch({"id": rule.id, "conditions": rule.conditions}, alert=alert)
                if rule_match.is_matched(dimensions):
                    return rule
            return None

        matched_rule = first_matched([rule for rule in complete_rules if rule.is_enabled])
        if matched_rule is not None:
            return matched_rule, None
        if first_matched([rule for rule in complete_rules if not rule.is_enabled]) is not None:
            return None, cls.RULE_DISABLED
        return None, cls.NO_MATCHED_RULE

    @classmethod
    def get_matched_rule(cls, bk_biz_id: int, alert: AlertDocument) -> IssueSourceAnalysisRule | None:
        """按优先级降序返回首条命中的完整启用规则。"""

        rule, _unavailable_reason = cls.get_rule_availability(bk_biz_id, alert)
        return rule

    @classmethod
    def create_initial_execution(
        cls, bk_biz_id: int, issue_id: str, operator: str
    ) -> tuple[IssueSourceAnalysisExecution | None, bool]:
        """创建首次执行记录；返回 ``(记录, 是否本次新建)``。

        无最新告警或无命中规则时不创建记录。并发请求由数据库唯一约束裁决，落败方返回
        已存在的活动记录，避免把一次并发竞争误报成触发失败。
        """

        canonical_issue_id, alert_issue_ids = cls.resolve_issue_scope(bk_biz_id, issue_id)
        active_execution = cls.get_active_execution(bk_biz_id, alert_issue_ids)
        if active_execution:
            return active_execution, False

        alert = cls.get_latest_alert(bk_biz_id, canonical_issue_id, alert_issue_ids)
        if alert is None:
            return None, False
        rule = cls.get_matched_rule(bk_biz_id, alert)
        if rule is None:
            return None, False

        try:
            with transaction.atomic(using=cls.db_alias()):
                execution = IssueSourceAnalysisExecution.objects.create(
                    bk_biz_id=bk_biz_id,
                    issue_id=canonical_issue_id,
                    status=SourceAnalysisStatus.PENDING,
                    stage=SourceAnalysisStage.WAITING,
                    trigger_type=SourceAnalysisTriggerType.INITIAL,
                    attempt=1,
                    alert_id=alert.id,
                    rule_id=rule.id,
                    rule_priority=rule.priority,
                    bkci_project_id=rule.bkci_project_id,
                    repository_alias=rule.repository_alias,
                    agent_id=rule.agent_id,
                    skill_ids=list(rule.skill_ids),
                    knowledge_base_ids=list(rule.knowledge_base_ids),
                    run_as_user=rule.run_as_user,
                    # 每次执行都重新 ensure 场景，避免直接复用已被删除或失效的流水线绑定。
                    # ensure 返回的 provision_id 会在第一次推进状态机时写入本执行记录。
                    bkfara_provision_id=None,
                    create_user=operator,
                    update_user=operator,
                )
            return execution, True
        except IntegrityError:
            active_execution = cls.get_active_execution(bk_biz_id, alert_issue_ids)
            if active_execution:
                return active_execution, False
            raise

    @classmethod
    def create_retry_execution(
        cls,
        bk_biz_id: int,
        issue_id: str,
        analysis_id: str,
        operator: str,
    ) -> tuple[IssueSourceAnalysisExecution | None, bool]:
        """为当前最新的失败记录创建新执行，使用最新告警与当前匹配规则。"""

        canonical_issue_id, issue_ids = cls.resolve_issue_scope(bk_biz_id, issue_id)
        target = IssueSourceAnalysisExecution.objects.filter(
            bk_biz_id=bk_biz_id,
            issue_id__in=issue_ids,
            analysis_id=analysis_id,
        ).first()
        if target is None or target.status != SourceAnalysisStatus.FAILED:
            cls.raise_operation_conflict(
                "source_analysis_target_not_failed",
                _("仅支持重试当前最新的失败记录。"),
            )

        latest = cls.get_latest_execution(bk_biz_id, issue_ids)
        existing_retry = (
            IssueSourceAnalysisExecution.objects.filter(retry_of_analysis_id=target.analysis_id).order_by("-id").first()
        )
        if existing_retry is not None and latest is not None and existing_retry.pk == latest.pk:
            return existing_retry, False
        if latest is None or latest.pk != target.pk:
            cls.raise_operation_conflict(
                "source_analysis_target_not_failed",
                _("仅支持重试当前最新的失败记录。"),
            )
        active_execution = cls.get_active_execution(bk_biz_id, issue_ids)
        if active_execution is not None:
            return active_execution, False

        alert = cls.get_latest_alert(bk_biz_id, canonical_issue_id, issue_ids)
        rule = cls.get_matched_rule(bk_biz_id, alert) if alert is not None else None
        if rule is None:
            return None, False

        try:
            with transaction.atomic(using=cls.db_alias()):
                target = IssueSourceAnalysisExecution.objects.select_for_update().get(pk=target.pk)
                existing_retry = (
                    IssueSourceAnalysisExecution.objects.filter(retry_of_analysis_id=target.analysis_id)
                    .order_by("-id")
                    .first()
                )
                if existing_retry is not None:
                    return existing_retry, False

                execution = IssueSourceAnalysisExecution.objects.create(
                    bk_biz_id=bk_biz_id,
                    issue_id=canonical_issue_id,
                    status=SourceAnalysisStatus.PENDING,
                    stage=SourceAnalysisStage.WAITING,
                    trigger_type=SourceAnalysisTriggerType.RETRY,
                    attempt=target.attempt + 1,
                    retry_of_analysis_id=target.analysis_id,
                    alert_id=alert.id,
                    rule_id=rule.id,
                    rule_priority=rule.priority,
                    bkci_project_id=rule.bkci_project_id,
                    repository_alias=rule.repository_alias,
                    agent_id=rule.agent_id,
                    skill_ids=list(rule.skill_ids),
                    knowledge_base_ids=list(rule.knowledge_base_ids),
                    run_as_user=rule.run_as_user,
                    # 重试使用当前配置且不复用旧场景绑定；执行前重新 ensure。
                    bkfara_provision_id=None,
                    create_user=operator,
                    update_user=operator,
                )
            return execution, True
        except IntegrityError:
            existing_retry = (
                IssueSourceAnalysisExecution.objects.filter(retry_of_analysis_id=target.analysis_id)
                .order_by("-id")
                .first()
            )
            if existing_retry is not None:
                return existing_retry, False
            active_execution = cls.get_active_execution(bk_biz_id, issue_ids)
            if active_execution is not None:
                return active_execution, False
            raise

    @classmethod
    def create_reanalysis_execution(
        cls,
        bk_biz_id: int,
        issue_id: str,
        operator: str,
    ) -> tuple[IssueSourceAnalysisExecution | None, bool]:
        """从成功终态重新选择当前最新告警和匹配规则，创建一次独立分析。"""

        canonical_issue_id, issue_ids = cls.resolve_issue_scope(bk_biz_id, issue_id)
        active_execution = cls.get_active_execution(bk_biz_id, issue_ids)
        if active_execution is not None:
            return active_execution, False

        latest = cls.get_latest_execution(bk_biz_id, issue_ids)
        if latest is None or latest.status != SourceAnalysisStatus.SUCCESS:
            cls.raise_operation_conflict(
                "source_analysis_target_not_success",
                _("仅支持对当前最新的成功记录重新分析。"),
            )

        alert = cls.get_latest_alert(bk_biz_id, canonical_issue_id, issue_ids)
        rule = cls.get_matched_rule(bk_biz_id, alert) if alert is not None else None
        if rule is None:
            return None, False

        try:
            with transaction.atomic(using=cls.db_alias()):
                execution = IssueSourceAnalysisExecution.objects.create(
                    bk_biz_id=bk_biz_id,
                    issue_id=canonical_issue_id,
                    status=SourceAnalysisStatus.PENDING,
                    stage=SourceAnalysisStage.WAITING,
                    trigger_type=SourceAnalysisTriggerType.REANALYZE,
                    attempt=1,
                    alert_id=alert.id,
                    rule_id=rule.id,
                    rule_priority=rule.priority,
                    bkci_project_id=rule.bkci_project_id,
                    repository_alias=rule.repository_alias,
                    agent_id=rule.agent_id,
                    skill_ids=list(rule.skill_ids),
                    knowledge_base_ids=list(rule.knowledge_base_ids),
                    run_as_user=rule.run_as_user,
                    # 重新分析同样先 ensure 场景，不继承旧执行的 provision_id。
                    bkfara_provision_id=None,
                    create_user=operator,
                    update_user=operator,
                )
            return execution, True
        except IntegrityError:
            active_execution = cls.get_active_execution(bk_biz_id, issue_ids)
            if active_execution is not None:
                return active_execution, False
            raise

    @classmethod
    def build_ensure_scene_params(
        cls,
        execution: IssueSourceAnalysisExecution,
    ) -> dict:
        """从执行快照构造场景初始化参数；每次新执行都会生成独立的幂等键。"""

        bk_tenant_id = bk_biz_id_to_bk_tenant_id(execution.bk_biz_id)
        params = {
            "bk_biz_id": execution.bk_biz_id,
            "bk_tenant_id": bk_tenant_id,
            "devops_project_id": execution.bkci_project_id,
            "client_request_id": build_bkfara_client_request_id(
                "ensure-scene",
                bk_tenant_id,
                execution.bk_biz_id,
                execution.bkci_project_id,
                execution.analysis_id,
            ),
        }
        params["bk_username"] = execution.run_as_user
        return params

    @classmethod
    def build_trigger_params(
        cls,
        execution: IssueSourceAnalysisExecution,
    ) -> dict:
        """从执行快照和部署环境配置构造 trigger.inputs，规则变更不影响已发起任务。"""

        bk_tenant_id = bk_biz_id_to_bk_tenant_id(execution.bk_biz_id)
        params = {
            "issue_id": execution.issue_id,
            "bk_biz_id": execution.bk_biz_id,
            "bk_tenant_id": bk_tenant_id,
            "devops_project_id": execution.bkci_project_id,
            "client_request_id": build_bkfara_client_request_id("trigger", execution.analysis_id),
            "inputs": {
                # 除运行时占位符外，BKFara 将 inputs 透传给蓝盾流水线。业务与租户标识和
                # 顶层重复是有意的：
                # 顶层供 BKFara 做场景绑定，这里供流水线调用 BKM 反查 Pod 与代码版本的关联关系。
                "bk_biz_id": execution.bk_biz_id,
                "bk_tenant_id": bk_tenant_id,
                "repository_alias": execution.repository_alias,
                # 历史字段名保持不变以兼容 BKFara 与蓝盾变量协议，实际承载
                # AIDEV 稳定英文编码，不是上游数据库数字主键。
                "agent_id": execution.agent_id,
                # 多值以英文逗号分隔而非 JSON 数组：inputs 原样透传成蓝盾流水线变量，
                # 变量只能是字符串，分隔好的字符串可由模板直接转手给下游插件。
                # 空列表落成空串，与插件"留空即不传递"的语义一致。
                "skill_ids": ",".join(execution.skill_ids),
                "knowledge_base_ids": ",".join(execution.knowledge_base_ids),
                "alert_id": execution.alert_id,
                # BKFara 在创建任务后将该占位符渲染为 analysis_task_id，供流水线回调结果。
                "BKFARA_TASK_ID": SOURCE_ANALYSIS_BKFARA_TASK_ID_PLACEHOLDER,
                # BKFara 识别固定值后注入当前用户 access_token；BKM 不读取真实 Token。
                "BKAPI_ACCESS_TOKEN": SOURCE_ANALYSIS_BKAPI_ACCESS_TOKEN_PLACEHOLDER,
                # 参数由监控完整声明，BKFara 仅渲染凭证占位符并透传环境。
                "AIDEV_ACCESS_TOKEN": SOURCE_ANALYSIS_AIDEV_ACCESS_TOKEN_PLACEHOLDER,
                "BKAI_MCP_ENV": settings.BKAI_MCP_ENV,
            },
        }
        params["bk_username"] = execution.run_as_user
        return params

    @classmethod
    def build_get_task_params(cls, execution: IssueSourceAnalysisExecution) -> dict:
        return {
            "analysis_task_id": execution.bkfara_task_id,
            "bk_tenant_id": bk_biz_id_to_bk_tenant_id(execution.bk_biz_id),
        }

    @classmethod
    def get_poll_interval(cls, response_data: dict) -> int:
        interval = response_data.get("next_poll_after_seconds")
        if isinstance(interval, int) and not isinstance(interval, bool) and interval > 0:
            return interval
        return cls.DEFAULT_POLL_INTERVAL

    @classmethod
    def get_recoverable_analysis_ids(cls) -> list[str]:
        """返回长时间没有推进的活动记录，供周期任务补偿进程退出或消息丢失。"""

        stale_before = timezone.now() - timedelta(seconds=cls.RECOVERY_STALE_SECONDS)
        return list(
            IssueSourceAnalysisExecution.objects.filter(
                status__in=SourceAnalysisStatus.ACTIVE_STATUSES,
                update_time__lte=stale_before,
            )
            .order_by("update_time")
            .values_list("analysis_id", flat=True)[: cls.RECOVERY_BATCH_SIZE]
        )

    @classmethod
    def advance_bkfara_task(cls, analysis_id: str) -> int | None:
        """把活动记录向前推进一次；返回服务端建议的下次轮询秒数，终态返回 None。"""

        execution = IssueSourceAnalysisExecution.objects.filter(analysis_id=analysis_id).first()
        if execution is None or execution.status in SourceAnalysisStatus.TERMINAL_STATUSES:
            return None

        # update_time 同时作为版本号。记录在读取后已被推进或已进入终态时，条件更新失败，
        # 当前 Worker 立即停止，避免继续使用过期快照调用 BKFara。
        lease_time = timezone.now()
        claimed = IssueSourceAnalysisExecution.objects.filter(
            pk=execution.pk,
            status__in=SourceAnalysisStatus.ACTIVE_STATUSES,
            update_time=execution.update_time,
        ).update(update_time=lease_time)
        if not claimed:
            return None
        execution.update_time = lease_time

        if not execution.bkfara_task_id:
            scene_ready, poll_interval = cls._advance_bkfara_scene(execution)
            if not scene_ready:
                return poll_interval
            return cls._trigger_bkfara_task(execution)

        task_params = cls.build_get_task_params(execution)
        try:
            task_state = api.bk_incident.get_source_analysis_task(**task_params)
        except Exception as error:
            return cls._handle_upstream_error(execution, SourceAnalysisFailureStage.TASK_EXECUTE, error)
        return cls._apply_bkfara_task_state(execution, task_state)

    @classmethod
    def _advance_bkfara_scene(
        cls,
        execution: IssueSourceAnalysisExecution,
    ) -> tuple[bool, int | None]:
        if execution.bkfara_provision_id:
            bk_tenant_id = bk_biz_id_to_bk_tenant_id(execution.bk_biz_id)
            try:
                scene_state = api.bk_incident.get_source_analysis_scene_status(
                    provision_id=execution.bkfara_provision_id,
                    bk_tenant_id=bk_tenant_id,
                )
            except Exception as error:
                return False, cls._handle_upstream_error(
                    execution,
                    SourceAnalysisFailureStage.TASK_CREATE,
                    error,
                )
            return cls._apply_bkfara_scene_state(execution, scene_state)

        ensure_params = cls.build_ensure_scene_params(execution)
        try:
            scene_state = api.bk_incident.ensure_source_analysis_scene(**ensure_params)
        except TokenException:
            cls._mark_user_access_token_unavailable(execution)
            return False, None
        except Exception as error:
            return False, cls._handle_upstream_error(execution, SourceAnalysisFailureStage.TASK_CREATE, error)

        provision_id = str(scene_state.get("provision_id") or "") if isinstance(scene_state, dict) else ""
        if not provision_id:
            cls._mark_failed(
                execution,
                failure_stage=SourceAnalysisFailureStage.TASK_CREATE,
                failure_code="BKFARA_INVALID_RESPONSE",
                failure_message=SourceAnalysisFailureMessage.BKFARA_ENSURE_MISSING_PROVISION_ID,
                failure_retryable=False,
            )
            return False, None

        IssueSourceAnalysisExecution.objects.filter(
            pk=execution.pk,
            status__in=SourceAnalysisStatus.ACTIVE_STATUSES,
            bkfara_provision_id__isnull=True,
        ).update(bkfara_provision_id=provision_id, update_time=timezone.now())
        execution.refresh_from_db()
        if execution.status in SourceAnalysisStatus.TERMINAL_STATUSES:
            return False, None
        if execution.bkfara_provision_id != provision_id:
            cls._mark_failed(
                execution,
                failure_stage=SourceAnalysisFailureStage.TASK_CREATE,
                failure_code="BKFARA_PROVISION_ID_CONFLICT",
                failure_message=SourceAnalysisFailureMessage.BKFARA_PROVISION_ID_CONFLICT,
                failure_retryable=False,
            )
            return False, None
        return cls._apply_bkfara_scene_state(execution, scene_state)

    @classmethod
    def _apply_bkfara_scene_state(
        cls,
        execution: IssueSourceAnalysisExecution,
        scene_state: dict,
    ) -> tuple[bool, int | None]:
        if not isinstance(scene_state, dict) or not isinstance(scene_state.get("terminal"), bool):
            cls._mark_failed(
                execution,
                failure_stage=SourceAnalysisFailureStage.TASK_CREATE,
                failure_code="BKFARA_INVALID_RESPONSE",
                failure_message=SourceAnalysisFailureMessage.BKFARA_SCENE_STATE_INVALID,
                failure_retryable=False,
            )
            return False, None

        status = scene_state.get("status")
        terminal = scene_state["terminal"]
        if not terminal and status in cls.BKFARA_SCENE_ACTIVE_STATUSES:
            return False, cls.get_poll_interval(scene_state)
        if terminal and status == "ready":
            return True, None
        if not terminal or status != "failed":
            cls._mark_failed(
                execution,
                failure_stage=SourceAnalysisFailureStage.TASK_CREATE,
                failure_code="BKFARA_INVALID_RESPONSE",
                failure_message=SourceAnalysisFailureMessage.BKFARA_SCENE_STATE_INVALID,
                failure_retryable=False,
            )
            return False, None

        error = scene_state.get("error") or {}
        if not isinstance(error, dict):
            error = {}
        cls._mark_failed(
            execution,
            failure_stage=SourceAnalysisFailureStage.TASK_CREATE,
            failure_code=str(error.get("code") or "BKFARA_SCENE_FAILED"),
            failure_message=str(error.get("message") or SourceAnalysisFailureMessage.BKFARA_SCENE_FAILED),
            # 本期“失败重试”只创建新的分析 attempt；终态 provision_id 没有重建协议，
            # 继续复用只会重复得到同一场景失败，因此不由系统自动重试。
            failure_retryable=False,
            failure_request_id=error.get("request_id"),
        )
        return False, None

    @classmethod
    def _trigger_bkfara_task(
        cls,
        execution: IssueSourceAnalysisExecution,
    ) -> int | None:
        trigger_params = cls.build_trigger_params(execution)
        try:
            task_state = api.bk_incident.trigger_source_analysis(**trigger_params)
        except TokenException:
            cls._mark_user_access_token_unavailable(execution)
            return None
        except Exception as error:
            # 请求结果未知时，下一次会使用相同 client_request_id 重试 trigger。
            return cls._handle_upstream_error(execution, SourceAnalysisFailureStage.TASK_CREATE, error)

        task_id = str(task_state.get("analysis_task_id") or "") if isinstance(task_state, dict) else ""
        if not task_id:
            cls._mark_failed(
                execution,
                failure_stage=SourceAnalysisFailureStage.TASK_CREATE,
                failure_code="BKFARA_INVALID_RESPONSE",
                failure_message=SourceAnalysisFailureMessage.BKFARA_TRIGGER_MISSING_TASK_ID,
                failure_retryable=False,
            )
            return None

        IssueSourceAnalysisExecution.objects.filter(
            pk=execution.pk,
            status__in=SourceAnalysisStatus.ACTIVE_STATUSES,
            bkfara_task_id__isnull=True,
        ).update(bkfara_task_id=task_id, update_time=timezone.now())
        execution.refresh_from_db()
        if execution.status in SourceAnalysisStatus.TERMINAL_STATUSES:
            return None
        if execution.bkfara_task_id != task_id:
            cls._mark_failed(
                execution,
                failure_stage=SourceAnalysisFailureStage.TASK_CREATE,
                failure_code="BKFARA_TASK_ID_CONFLICT",
                failure_message=SourceAnalysisFailureMessage.BKFARA_TASK_ID_CONFLICT,
                failure_retryable=False,
            )
            return None

        # analysis_task_id 已写库；从此只查询该任务，不再调用 trigger。
        return cls._apply_bkfara_task_state(execution, task_state)

    @classmethod
    def _apply_bkfara_task_state(
        cls,
        execution: IssueSourceAnalysisExecution,
        task_state: dict,
    ) -> int | None:
        if not isinstance(task_state, dict) or not isinstance(task_state.get("terminal"), bool):
            logger.warning(
                "Invalid BKFara source analysis task state: analysis_id=%s",
                execution.analysis_id,
            )
            cls._mark_failed(
                execution,
                failure_stage=SourceAnalysisFailureStage.TASK_EXECUTE,
                failure_code="BKFARA_INVALID_RESPONSE",
                failure_message=SourceAnalysisFailureMessage.BKFARA_TASK_STATE_INVALID,
                failure_retryable=False,
            )
            return None

        status = task_state.get("status")
        terminal = task_state["terminal"]
        if not terminal and status in cls.BKFARA_TASK_ACTIVE_STATUSES:
            stage = cls.BKFARA_TASK_PHASE_STAGES.get(task_state.get("phase"))
            if stage is None:
                stage = SourceAnalysisStage.SOURCE_PREPARING if status == "queued" else SourceAnalysisStage.ANALYZING
            if not cls._mark_running(execution, stage):
                return None
            return cls.get_poll_interval(task_state)
        if terminal and status == "succeeded":
            if not cls._mark_running(execution, SourceAnalysisStage.VALIDATING):
                return None
            return cls._validate_and_persist_result(
                execution,
                task_state.get("result"),
                execution_reference=cls.normalize_execution_reference(task_state),
            )
        if not terminal or status != "failed":
            cls._mark_failed(
                execution,
                failure_stage=SourceAnalysisFailureStage.TASK_EXECUTE,
                failure_code="BKFARA_INVALID_RESPONSE",
                failure_message=SourceAnalysisFailureMessage.BKFARA_TASK_STATE_INVALID,
                failure_retryable=False,
            )
            return None

        failure = task_state.get("error") or {}
        if not isinstance(failure, dict):
            failure = {}
        details = failure.get("details") if isinstance(failure.get("details"), dict) else {}
        failure_stage = details.get("stage")
        if failure_stage not in cls.SOURCE_ANALYSIS_FAILURE_STAGES:
            failure_stage = SourceAnalysisFailureStage.TASK_EXECUTE
        cls._mark_failed(
            execution,
            failure_stage=failure_stage,
            failure_code=str(failure.get("code") or "BKFARA_TASK_FAILED"),
            failure_message=build_bkfara_failure_message(failure),
            failure_retryable=bool(failure.get("retryable", False)),
            failure_request_id=failure.get("request_id"),
            execution_reference=cls.normalize_execution_reference(task_state),
        )
        return None

    @classmethod
    def _validate_and_persist_result(
        cls,
        execution: IssueSourceAnalysisExecution,
        raw_result,
        execution_reference: dict | None = None,
    ) -> None:
        """get_task 成功终态只持久化通过 v1.0.0 Schema 与业务语义校验的结果。"""

        try:
            result = SourceAnalysisResultValidator.validate(raw_result)
        except SourceAnalysisResultValidationError as error:
            logger.warning(
                "Invalid BKFara source analysis result: analysis_id=%s, code=%s, path=%s",
                execution.analysis_id,
                error.code,
                error.path,
            )
            cls._mark_failed(
                execution,
                failure_stage=SourceAnalysisFailureStage.RESULT_VALIDATE,
                failure_code=error.code,
                failure_message=error.safe_message,
                failure_retryable=True,
            )
            return None

        try:
            execution.mark_success(
                result_type=result["result_type"],
                result_payload=result,
                result_schema_version=SOURCE_ANALYSIS_RESULT_SCHEMA_VERSION,
                execution_reference=execution_reference,
            )
        except SourceAnalysisInvalidStatusTransitionError:
            execution.refresh_from_db()
        else:
            transaction.on_commit(lambda: send_source_analysis_notice(execution), using=cls.db_alias())
        return None

    @classmethod
    def _handle_upstream_error(
        cls,
        execution: IssueSourceAnalysisExecution,
        failure_stage: str,
        error: Exception,
    ) -> int | None:
        """明确拒绝立即失败；临时错误按已有执行时间限制自动重试。"""

        error_data = getattr(error, "data", None)
        if isinstance(error_data, dict) and isinstance(error_data.get("error"), dict):
            error_data = error_data["error"]
        if not isinstance(error_data, dict):
            error_data = {}
        if error_data.get("retryable") is False:
            cls._mark_failed(
                execution,
                failure_stage=failure_stage,
                failure_code=str(error_data.get("code") or type(error).__name__),
                failure_message=str(error_data.get("message") or SourceAnalysisFailureMessage.BKFARA_REQUEST_FAILED),
                failure_retryable=False,
                failure_request_id=error_data.get("request_id"),
            )
            return None

        # SDK 的 HTTP 状态保留在异常链中，不解析或展示可能含敏感内容的 HTML body。
        response_error = error if isinstance(error, ResponseError) else error.__cause__
        http_status = response_error.response_status_code if isinstance(response_error, ResponseError) else None
        request_id = error_data.get("request_id") or (
            response_error.request_id if isinstance(response_error, ResponseError) else None
        )
        request_rejected = (
            http_status is not None and 400 <= http_status < 500 and http_status not in {408, 429}
        ) or str(error_data.get("code")) in {"1640001", "1640301"}
        if error_data.get("retryable") is not True and request_rejected:
            cls._mark_failed(
                execution,
                failure_stage=failure_stage,
                failure_code=str(error_data.get("code") or f"BKFARA_HTTP_{http_status}"),
                failure_message=SourceAnalysisFailureMessage.BKFARA_REQUEST_REJECTED,
                failure_retryable=False,
                failure_request_id=request_id,
            )
            return None

        # 只在请求异常时检查时限；正常轮询不限制任务总时长。
        # update_time 会被调度租约刷新，不能用来计算这个上限。
        retry_started_at = execution.started_at or execution.create_time
        if timezone.now() - retry_started_at >= cls.UPSTREAM_RETRY_TIMEOUT:
            cls._mark_failed(
                execution,
                failure_stage=failure_stage,
                failure_code="BKFARA_UPSTREAM_RETRY_TIMEOUT",
                failure_message=SourceAnalysisFailureMessage.BKFARA_UPSTREAM_RETRY_TIMEOUT,
                failure_retryable=True,
                failure_request_id=request_id,
            )
            return None

        logger.warning(
            "BKFara source analysis request failed and will retry: analysis_id=%s, error=%s",
            execution.analysis_id,
            type(error).__name__,
        )
        return cls.DEFAULT_POLL_INTERVAL

    @staticmethod
    def _mark_running(execution: IssueSourceAnalysisExecution, stage: str) -> bool:
        try:
            execution.mark_running(stage)
            return True
        except SourceAnalysisInvalidStatusTransitionError:
            execution.refresh_from_db()
            return False

    @classmethod
    def _mark_failed(cls, execution: IssueSourceAnalysisExecution, **failure) -> None:
        try:
            execution.mark_failed(**failure)
        except SourceAnalysisInvalidStatusTransitionError:
            execution.refresh_from_db()
        else:
            transaction.on_commit(lambda: send_source_analysis_notice(execution), using=cls.db_alias())


class SourceAnalysisIssueRequestSerializer(serializers.Serializer):
    bk_biz_id = serializers.IntegerField(label="业务 ID")
    issue_id = serializers.CharField(label="Issue ID", max_length=64)


class SourceAnalysisRetryRequestSerializer(SourceAnalysisIssueRequestSerializer):
    analysis_id = serializers.CharField(label="分析记录 ID", max_length=64)


class AIAnalysisOverviewResource(SourceAnalysisExecutionBaseResource):
    """查询 Issue 右侧 AI 分析快览；当前只聚合源码分析模块。"""

    RequestSerializer = SourceAnalysisIssueRequestSerializer

    def perform_request(self, validated_request_data: dict) -> dict:
        bk_biz_id = validated_request_data["bk_biz_id"]
        source_analysis = self.build_source_analysis_overview(
            self.build_source_analysis_view(
                bk_biz_id,
                validated_request_data["issue_id"],
                include_next_execution_context=False,
            )
        )
        return {"source_analysis": source_analysis}


class SourceAnalysisResource(SourceAnalysisExecutionBaseResource):
    """查询当前 Issue 最新一次源码分析状态与页面展示结果。"""

    RequestSerializer = SourceAnalysisIssueRequestSerializer

    def perform_request(self, validated_request_data: dict) -> dict:
        return self.build_source_analysis_view(
            validated_request_data["bk_biz_id"],
            validated_request_data["issue_id"],
        )


class StartSourceAnalysisResource(SourceAnalysisExecutionBaseResource):
    """首次发起源码分析；重复请求直接返回已有最新执行，不重复创建任务。"""

    RequestSerializer = SourceAnalysisIssueRequestSerializer

    def perform_request(self, validated_request_data: dict) -> dict:
        bk_biz_id = validated_request_data["bk_biz_id"]
        issue_id = validated_request_data["issue_id"]
        _canonical_issue_id, issue_ids = self.resolve_issue_scope(bk_biz_id, issue_id)
        latest = self.get_latest_execution(bk_biz_id, issue_ids)
        if latest is not None:
            return self.build_source_analysis_view(bk_biz_id, issue_id)

        execution, created = self.create_initial_execution(
            bk_biz_id,
            issue_id,
            get_request_username(),
        )
        if execution is None:
            self.raise_operation_conflict(
                "source_analysis_not_configured",
                _("当前 Issue 未匹配到可用的源码分析规则。"),
            )
        if created:
            self.dispatch_execution(execution)
        return self.build_source_analysis_view(bk_biz_id, issue_id)


class RetrySourceAnalysisResource(SourceAnalysisExecutionBaseResource):
    """重试当前最新的失败记录，重新选择最新告警与当前匹配规则。"""

    RequestSerializer = SourceAnalysisRetryRequestSerializer

    def perform_request(self, validated_request_data: dict) -> dict:
        bk_biz_id = validated_request_data["bk_biz_id"]
        issue_id = validated_request_data["issue_id"]
        execution, created = self.create_retry_execution(
            bk_biz_id,
            issue_id,
            validated_request_data["analysis_id"],
            get_request_username(),
        )
        if execution is None:
            self.raise_operation_conflict(
                "source_analysis_not_configured",
                _("当前 Issue 未匹配到可用的源码分析规则。"),
            )
        if created:
            self.dispatch_execution(execution)
        return self.build_source_analysis_view(bk_biz_id, issue_id)


class ReanalyzeSourceAnalysisResource(SourceAnalysisExecutionBaseResource):
    """在成功终态上重新选择当前最新告警与匹配规则，发起新一次分析。"""

    RequestSerializer = SourceAnalysisIssueRequestSerializer

    def perform_request(self, validated_request_data: dict) -> dict:
        bk_biz_id = validated_request_data["bk_biz_id"]
        issue_id = validated_request_data["issue_id"]
        execution, created = self.create_reanalysis_execution(
            bk_biz_id,
            issue_id,
            get_request_username(),
        )
        if execution is None:
            self.raise_operation_conflict(
                "source_analysis_not_configured",
                _("当前 Issue 未匹配到可用的源码分析规则。"),
            )
        if created:
            self.dispatch_execution(execution)
        return self.build_source_analysis_view(bk_biz_id, issue_id)


class SourceAnalysisConditionSerializer(serializers.Serializer):
    field = serializers.CharField(label="条件字段", allow_blank=False)
    value = serializers.ListField(
        label="条件值",
        child=serializers.CharField(allow_blank=False),
        allow_empty=False,
    )
    method = serializers.ChoiceField(label="匹配方法", choices=SourceAnalysisBaseResource.CONDITION_METHODS)
    condition = serializers.ChoiceField(
        label="与上一条件的连接符", choices=SourceAnalysisBaseResource.CONDITION_CONNECTORS
    )


class SourceAnalysisRuleWriteSerializer(serializers.Serializer):
    bk_biz_id = serializers.IntegerField(label="业务 ID")
    priority = serializers.IntegerField(label="优先级", min_value=0)
    is_enabled = serializers.BooleanField(label="是否启用", required=False, default=False)
    conditions = SourceAnalysisConditionSerializer(label="匹配条件", many=True, required=False, default=list)
    agent_id = serializers.CharField(label="智能体编码", max_length=64, required=False, allow_blank=True, default="")
    skill_ids = serializers.ListField(
        label="Skill 编码",
        child=serializers.CharField(allow_blank=False),
        required=False,
        default=list,
    )
    knowledge_base_ids = serializers.ListField(
        label="知识库编码",
        child=serializers.CharField(allow_blank=False),
        required=False,
        default=list,
    )

    def validate_conditions(self, conditions: list[dict]) -> list[dict]:
        if conditions and conditions[0]["condition"] != "and":
            # 告警分派产品形态把 connector 存在当前条件上，表示与上一条件的关系；
            # 第一项没有上一条件，固定为 and 并在展示和匹配时忽略。
            raise serializers.ValidationError(_("第一项条件的连接符必须为 and"))
        return conditions

    def validate(self, attrs: dict) -> dict:
        for field in ("skill_ids", "knowledge_base_ids"):
            attrs[field] = SourceAnalysisBaseResource.unique_resource_ids(attrs[field])
        return attrs


class SourceAnalysisRulePatchSerializer(SourceAnalysisRuleWriteSerializer):
    priority = serializers.IntegerField(label="优先级", min_value=0, required=False)
    is_enabled = serializers.BooleanField(label="是否启用", required=False)
    conditions = SourceAnalysisConditionSerializer(label="匹配条件", many=True, required=False)
    agent_id = serializers.CharField(label="智能体编码", max_length=64, required=False, allow_blank=True)
    skill_ids = serializers.ListField(
        label="Skill 编码", child=serializers.CharField(allow_blank=False), required=False
    )
    knowledge_base_ids = serializers.ListField(
        label="知识库编码", child=serializers.CharField(allow_blank=False), required=False
    )

    def validate(self, attrs: dict) -> dict:
        for field in ("skill_ids", "knowledge_base_ids"):
            if field in attrs:
                attrs[field] = SourceAnalysisBaseResource.unique_resource_ids(attrs[field])
        return attrs


class ListSourceAnalysisBkciProjectsResource(SourceAnalysisBaseResource):
    """查询当前用户可访问且已启用的蓝盾项目选项。"""

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务 ID")

    def perform_request(self, validated_request_data: dict) -> dict:
        try:
            projects = api.devops.list_user_project()
            if not isinstance(projects, list) or any(not isinstance(project, dict) for project in projects):
                raise ValueError("invalid project response")

            options = []
            for project in projects:
                if project.get("enabled") is not True:
                    continue
                # 蓝盾正式字段使用 camelCase；snake_case 仅用于兼容尚未升级的旧版本。
                project_id = project.get("projectCode") or project.get("project_code")
                project_name = project.get("projectName") or project.get("project_name")
                if not project_id or not project_name:
                    raise ValueError("project response misses projectCode or projectName")
                options.append({"id": project_id, "name": project_name})
            return {"total": len(options), "list": options}
        except (BKAPIError, TypeError, ValueError) as error:
            self.raise_upstream_unavailable(error)


class ListSourceAnalysisBkciRepositoriesResource(SourceAnalysisBaseResource):
    """查询当前用户在指定蓝盾项目下可使用的 Git 代码库选项。"""

    GIT_REPOSITORY_TYPES = frozenset({"CODE_GIT", "CODE_GITLAB", "CODE_TGIT", "GITHUB", "SCM_GIT"})

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务 ID")
        bkci_project_id = serializers.CharField(label="蓝盾项目 ID", max_length=128)

    def perform_request(self, validated_request_data: dict) -> dict:
        bkci_project_id = validated_request_data["bkci_project_id"]
        try:
            # 蓝盾接口自身的参数名仍是 project_id，这里只对外统一为 bkci_project_id。
            repository_page = api.devops.list_user_repository(project_id=bkci_project_id)
            if not isinstance(repository_page, dict):
                raise ValueError("invalid repository response")

            repositories = repository_page.get("records")
            if not isinstance(repositories, list) or any(
                not isinstance(repository, dict) for repository in repositories
            ):
                raise ValueError("invalid repository response")

            options = []
            for repository in repositories:
                repository_type = str(repository.get("type") or "").upper()
                if repository_type not in self.GIT_REPOSITORY_TYPES:
                    continue

                alias = repository.get("aliasName")
                if not alias:
                    raise ValueError("repository response misses aliasName")

                # repositoryHashId 仅用于蓝盾内部接口联查；配置和前端选项均以不可变的代码库别名为准。
                options.append({"id": alias, "name": alias, "scm_type": "GIT"})
            return {"total": len(options), "list": options}
        except (BKAPIError, TypeError, ValueError) as error:
            self.raise_upstream_unavailable(error)


class BaseListSourceAnalysisAidevOptionsResource(SourceAnalysisBaseResource):
    """将当前用户可见的 AIDEV 资源转换为源码分析统一选项协议。

    接口不分页：规则只持久化资源 ID，前端要在编辑态用 ID 回填名称与空间，分页会让已选项
    落在未加载的页里而无法回填。资源量级在千级以内，一次返回全量后前端可本地搜索与映射。
    """

    id_field: str
    name_field: str
    # 取值来自 AIDEV_LIST_APIS，同时作为缓存键的一部分
    aidev_resource_type: str

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务 ID")

    @staticmethod
    @using_cache(CacheType.AIDEV)
    def query_aidev_space_name_map(bk_username: str = "") -> dict[str, str]:
        """拉取当前用户可见空间的 ID 到名称映射。

        空间是低频变化的用户态元数据，而 Agent、Skill 选择器每次查询都需要它，
        因此按用户维度短期缓存，避免每个选项请求都额外打一次 AIDEV。
        """

        return SourceAnalysisBaseResource.list_visible_aidev_space_name_map(bk_username)

    @classmethod
    def get_aidev_space_name_map(cls, bk_username: str = "") -> dict[str, str]:
        """空间名称只用于选择器展示，查询失败时返回空映射，由调用方回退到 space_id。

        异常在这里消化而不是交给 query_aidev_space_name_map 缓存，
        既保证 /spaces/ 抖动不会阻断资源列表，也不会把失败结果缓存下来。
        """

        try:
            return cls.query_aidev_space_name_map(bk_username)
        except (BKAPIError, TypeError, ValueError) as error:
            logger.warning("Source analysis AIDEV space name map degraded: %s", type(error).__name__)
            return {}

    @classmethod
    def build_aidev_options(cls, items: list[dict], space_name_map: dict[str, str]) -> dict:
        options = []
        for item in items:
            resource_identifier = item.get(cls.id_field)
            resource_name = item.get(cls.name_field)
            if resource_identifier is None or not resource_name:
                raise ValueError("AIDEV resource misses identifier or name")

            # 空间字段只用于选择器展示，不进入规则保存协议，因此空间信息不完整时一律降级：
            # 上游缺失 space_id，或资源属于当前用户无权限的空间（跨空间公开资源）导致名称补全失败，
            # 都保留该资源并退化展示，不影响整个选择器可用性。
            normalized_space_id = str(item.get("space_id") or "")
            space_name = space_name_map.get(normalized_space_id) or normalized_space_id
            options.append(
                {
                    # 前端选项协议统一使用 id 作为 value key，这里的值是 AIDEV
                    # 稳定英文编码，而非数据库数字主键。
                    "id": str(resource_identifier),
                    "name": str(resource_name),
                    "space_id": normalized_space_id,
                    "space_name": space_name,
                }
            )
        return {"total": len(options), "list": options}

    def perform_request(self, validated_request_data: dict) -> dict:
        # 不接受前端指定执行人，始终从业务仓库配置中解析。
        bk_username = self.get_aidev_run_as_user(validated_request_data["bk_biz_id"])
        try:
            items = self.query_visible_aidev_items(self.aidev_resource_type, self.id_field, bk_username)
            space_name_map = self.get_aidev_space_name_map(bk_username) if items else {}
            return self.build_aidev_options(items, space_name_map)
        except TokenException as error:
            raise SourceAnalysisExecutionCredentialUnavailableError() from error
        except (BKAPIError, TypeError, ValueError) as error:
            self.raise_upstream_unavailable(error)


class ListSourceAnalysisAgentsResource(BaseListSourceAnalysisAidevOptionsResource):
    """查询当前用户有权限的 AIDEV Agent 选项。"""

    id_field = "agent_code"
    name_field = "agent_name"
    aidev_resource_type = "agents"


class ListSourceAnalysisSkillsResource(BaseListSourceAnalysisAidevOptionsResource):
    """查询当前用户有权限的 AIDEV Skill 选项。"""

    id_field = "skill_code"
    name_field = "skill_name"
    aidev_resource_type = "skills"


class ListSourceAnalysisKnowledgeBasesResource(BaseListSourceAnalysisAidevOptionsResource):
    """蓝盾流水线插件暂不支持知识库，保留选项接口但返回空列表。"""

    id_field = "knowledgebase_code"
    name_field = "name"

    def perform_request(self, validated_request_data: dict) -> dict:
        return {"total": 0, "list": []}


class GetSourceAnalysisConfigResource(SourceAnalysisBaseResource):
    """查询业务源码分析代码库配置。"""

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务 ID")

    def perform_request(self, validated_request_data: dict) -> dict:
        bk_biz_id = validated_request_data["bk_biz_id"]
        config = IssueSourceAnalysisConfig.objects.filter(bk_biz_id=bk_biz_id).first()
        return self.serialize_config(config, bk_biz_id)


class SaveSourceAnalysisConfigResource(GetSourceAnalysisConfigResource):
    """保存业务仓库绑定并同步全部规则的仓库和执行身份。"""

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务 ID")
        bkci_project_id = serializers.CharField(label="蓝盾项目 ID", max_length=128)
        repository_alias = serializers.CharField(label="代码库别名", max_length=255)

    def perform_request(self, validated_request_data: dict) -> dict:
        bk_biz_id = validated_request_data["bk_biz_id"]
        bkci_project_id = validated_request_data["bkci_project_id"]
        repository_alias = validated_request_data["repository_alias"]

        def is_unchanged(config):
            return (
                config is not None
                and config.bkci_project_id == bkci_project_id
                and config.repository_alias == repository_alias
                and config.update_user not in {"", "unknown"}
            )

        with transaction.atomic(using=self.db_alias()):
            config = IssueSourceAnalysisConfig.objects.select_for_update().filter(bk_biz_id=bk_biz_id).first()
            if is_unchanged(config):
                return self.serialize_config(config, bk_biz_id)

        # 网络调用放在行锁之外；只有真正修改绑定或补齐旧配置执行人时才准备当前用户凭证。
        self.validate_repository(bk_biz_id, bkci_project_id, repository_alias)
        operator = self.prepare_config_run_as_user()

        with transaction.atomic(using=self.db_alias()):
            config_defaults = {
                "bkci_project_id": bkci_project_id,
                "repository_alias": repository_alias,
                "update_user": operator,
            }
            # get_or_create 处理首次并发创建，所有写入仍按配置、规则的顺序加锁。
            config, config_created = IssueSourceAnalysisConfig.objects.select_for_update().get_or_create(
                bk_biz_id=bk_biz_id,
                defaults=config_defaults,
            )
            if not config_created:
                # 准备凭证期间其他请求可能已完成相同绑定，不能因重复请求接管身份。
                if is_unchanged(config):
                    return self.serialize_config(config, bk_biz_id)
                for field, value in config_defaults.items():
                    setattr(config, field, value)
                config.save()

            rules = list(IssueSourceAnalysisRule.objects.select_for_update().filter(bk_biz_id=bk_biz_id))
            default_rule = next((rule for rule in rules if rule.is_default), None)
            if default_rule is None:
                # priority=-1 有业务级唯一约束，get_or_create 同样覆盖首次并发初始化默认规则。
                default_rule, _default_rule_created = IssueSourceAnalysisRule.objects.get_or_create(
                    bk_biz_id=bk_biz_id,
                    priority=-1,
                    defaults={
                        "is_enabled": False,
                        "is_default": True,
                        "conditions": [],
                        "bkci_project_id": bkci_project_id,
                        "repository_alias": repository_alias,
                        "run_as_user": config.update_user,
                    },
                )

            now = timezone.now()
            IssueSourceAnalysisRule.objects.filter(bk_biz_id=bk_biz_id).update(
                bkci_project_id=bkci_project_id,
                repository_alias=repository_alias,
                run_as_user=config.update_user,
                update_user=operator,
                update_time=now,
            )

        return self.serialize_config(config, bk_biz_id)


class ListSourceAnalysisRulesResource(SourceAnalysisBaseResource):
    """按优先级降序查询业务源码分析规则。"""

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务 ID")

    def perform_request(self, validated_request_data: dict) -> list[dict]:
        bk_biz_id = validated_request_data["bk_biz_id"]
        config = IssueSourceAnalysisConfig.objects.filter(bk_biz_id=bk_biz_id).first()
        rules = IssueSourceAnalysisRule.objects.filter(bk_biz_id=bk_biz_id)
        return [self.serialize_rule(self.apply_rule_patch(rule, {}, config)) for rule in rules]


class CreateSourceAnalysisRuleResource(SourceAnalysisBaseResource):
    """新建自定义源码分析规则。"""

    RequestSerializer = SourceAnalysisRuleWriteSerializer

    def perform_request(self, validated_request_data: dict) -> dict:
        bk_biz_id = validated_request_data.pop("bk_biz_id")
        rule = IssueSourceAnalysisRule(bk_biz_id=bk_biz_id, is_default=False, **validated_request_data)

        try:
            with transaction.atomic(using=self.db_alias()):
                config = IssueSourceAnalysisConfig.objects.select_for_update().filter(bk_biz_id=bk_biz_id).first()
                rule = self.apply_rule_patch(rule, {}, config)
                if rule.is_enabled:
                    self.validate_rule_local(rule, config)
                rule.save()
        except IntegrityError as error:
            raise SourceAnalysisRulePriorityConflictError() from error
        return self.serialize_rule(rule)


class GetSourceAnalysisRuleResource(SourceAnalysisBaseResource):
    """查询单条源码分析规则。"""

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务 ID")
        rule_id = serializers.IntegerField(label="规则 ID")

    @staticmethod
    def get_rule(bk_biz_id: int, rule_id: int, for_update: bool = False) -> IssueSourceAnalysisRule:
        queryset = IssueSourceAnalysisRule.objects
        if for_update:
            queryset = queryset.select_for_update()
        try:
            return queryset.get(bk_biz_id=bk_biz_id, id=rule_id)
        except IssueSourceAnalysisRule.DoesNotExist as error:
            raise HTTP404Error(message=_("源码分析规则不存在")) from error

    def perform_request(self, validated_request_data: dict) -> dict:
        rule = self.get_rule(validated_request_data["bk_biz_id"], validated_request_data["rule_id"])
        config = IssueSourceAnalysisConfig.objects.filter(bk_biz_id=rule.bk_biz_id).first()
        return self.serialize_rule(self.apply_rule_patch(rule, {}, config))


class UpdateSourceAnalysisRuleResource(GetSourceAnalysisRuleResource):
    """局部修改、启停或调整源码分析规则优先级。"""

    class RequestSerializer(SourceAnalysisRulePatchSerializer):
        rule_id = serializers.IntegerField(label="规则 ID")

    def perform_request(self, validated_request_data: dict) -> dict:
        bk_biz_id = validated_request_data.pop("bk_biz_id")
        rule_id = validated_request_data.pop("rule_id")

        try:
            with transaction.atomic(using=self.db_alias()):
                config = IssueSourceAnalysisConfig.objects.select_for_update().filter(bk_biz_id=bk_biz_id).first()
                rule = self.get_rule(bk_biz_id, rule_id, for_update=True)
                rule = self.apply_rule_patch(rule, validated_request_data, config)
                if rule.is_enabled:
                    self.validate_rule_local(rule, config)
                rule.save()
        except IntegrityError as error:
            raise SourceAnalysisRulePriorityConflictError() from error
        return self.serialize_rule(rule)


class DeleteSourceAnalysisRuleResource(GetSourceAnalysisRuleResource):
    """删除自定义源码分析规则。"""

    def perform_request(self, validated_request_data: dict) -> None:
        with transaction.atomic(using=self.db_alias()):
            rule = self.get_rule(
                validated_request_data["bk_biz_id"],
                validated_request_data["rule_id"],
                for_update=True,
            )
            if rule.is_default:
                raise SourceAnalysisDefaultRuleCannotDeleteError()
            # 优先级有数据库唯一约束，物理删除才能允许用户重新使用同一优先级。
            rule.delete(hard=True)
        return None


class IssueIDField(serializers.CharField):
    """Issue ID 合法性校验"""

    def run_validation(self, *args, **kwargs):
        value = super().run_validation(*args, **kwargs)
        try:
            IssueDocument.parse_timestamp_by_id(value)
        except Exception as e:
            logger.error("Invalid Issue ID, issue_id=%s, error: %s", value, e)
            raise serializers.ValidationError(f"'{value}' is not a valid Issue ID")
        return value


def _run_batch(
    issues: list[dict],
    action_fn: Callable[[int, str], dict],
    max_workers: int = 10,
) -> dict:
    """
    批量操作公共执行框架：
    每条 Issue 的操作作为一个完整任务单元，由 ThreadPoolExecutor 并发执行。
    单条失败不影响其他条目，异常统一归入 failed 列表。

    Args:
        issues: Issue 条目列表，每项为 {"bk_biz_id": int, "issue_id": str}，至少 1 条。
                每条携带明确的 bk_biz_id，支持跨业务空间批量操作，同时保证权限校验精确。
        action_fn: 对单条 Issue 执行的业务操作，接收 (bk_biz_id, issue_id)，
                   执行成功时返回该条目的结果 dict，失败时抛出异常。
        max_workers: 线程池最大并发数，默认 10。

    Returns:
        dict，包含两个键：
        - succeeded: list[dict]，成功处理的条目结果列表，内容由 action_fn 返回值决定。
        - failed: list[dict]，失败的条目列表，每项包含 issue_id 和 message 字段。
    """

    def _process_one(bk_biz_id: int, issue_id: str) -> dict:
        """
        处理单条 Issue，返回结果 dict：
        - 成功：{"ok": True, "result": ...}
        - 失败：{"ok": False, "issue_id": ..., "message": ...}

        Args:
            bk_biz_id: 该条目声明的业务 ID。
            issue_id: 要处理的 Issue ID。

        Returns:
            dict，包含 ok 字段标识处理结果：
            - 成功：{"ok": True, "result": action_fn 的返回值}
            - 失败：{"ok": False, "issue_id": issue_id, "message": 错误信息}
        """
        try:
            result = action_fn(bk_biz_id, issue_id)
            return {"ok": True, "result": result}
        except IssueFrozenError as e:
            # 本地直接调用路径（如非中转场景）的合并冻结
            return {
                "ok": False,
                "bk_biz_id": bk_biz_id,
                "issue_id": issue_id,
                "code": e.extra.get("business_code"),
                "detail": e.extra,
                "message": e.message,
            }
        except BKAPIError as e:
            # 状态机操作经 web→api role 中转：冻结在 api role 抛出，过 HTTP 后已不是
            # IssueFrozenError 实例，而是 BKAPIError（e.data 即 api 的 result_json）。
            # custom_exception_handler 把 Error.extra **平铺到响应顶层**（result.update(exc.extra)，
            # 见 core/drf_resource/exceptions.py），故 business_code/conflicting_main_issue_id 在
            # payload 顶层；同时兼容潜在的嵌套 extra 形状（payload["extra"]）。
            payload = e.data if isinstance(e.data, dict) else {}
            fields = payload.get("extra") if isinstance(payload.get("extra"), dict) else payload
            item = {
                "ok": False,
                "bk_biz_id": bk_biz_id,
                "issue_id": issue_id,
                "message": payload.get("message") or str(e),
            }
            if fields.get("business_code") == "MERGE_FREEZE_VIOLATION":
                item["code"] = fields.get("business_code")
                item["detail"] = {
                    "business_code": fields.get("business_code"),
                    "conflicting_main_issue_id": fields.get("conflicting_main_issue_id"),
                    "issue_id": fields.get("issue_id"),
                }
            return item
        except IssueNotFoundError as e:
            return {"ok": False, "bk_biz_id": bk_biz_id, "issue_id": issue_id, "message": str(e)}
        except IssueDocumentWriteError as e:
            return {"ok": False, "bk_biz_id": bk_biz_id, "issue_id": issue_id, "message": f"ES 写入失败：{e}"}
        except Exception as e:
            return {"ok": False, "bk_biz_id": bk_biz_id, "issue_id": issue_id, "message": str(e)}

    succeeded = []
    failed = []
    with ThreadPoolExecutor(max_workers=min(max_workers, len(issues))) as executor:
        futures = [executor.submit(_process_one, item["bk_biz_id"], item["issue_id"]) for item in issues]
        for future in as_completed(futures):
            item = future.result()
            if item["ok"]:
                succeeded.append(item["result"])
            else:
                # 旧错误路径仅含 message；IssueFrozenError 额外带 code + detail（向后兼容）
                failed_item = {
                    "bk_biz_id": item["bk_biz_id"],
                    "issue_id": item["issue_id"],
                    "message": item["message"],
                }
                if "code" in item:
                    failed_item["code"] = item["code"]
                if "detail" in item:
                    failed_item["detail"] = item["detail"]
                failed.append(failed_item)

    return {"succeeded": succeeded, "failed": failed}


class IssueItemSerializer(serializers.Serializer):
    """单条 Issue 条目（bk_biz_id + issue_id 配对）"""

    bk_biz_id = serializers.IntegerField(label="业务ID")
    issue_id = IssueIDField(label="Issue ID")


class IssueTopNResultResource(Resource):
    """Issue TopN 子资源，供 bulk_request 并行调用"""

    class RequestSerializer(IssueSearchSerializer):
        fields = serializers.ListField(label="查询字段列表", child=serializers.CharField(), default=[])
        size = serializers.IntegerField(label="获取的桶数量", default=10)
        is_time_partitioned = serializers.BooleanField(required=False, default=False, label="是否按时间分片")
        is_finally_partition = serializers.BooleanField(required=False, default=False, label="是否是最后一个分片")
        authorized_bizs = serializers.ListField(child=serializers.IntegerField(), default=None)
        unauthorized_bizs = serializers.ListField(child=serializers.IntegerField(), default=None)
        need_bucket_count = serializers.BooleanField(required=False, default=True, label="是否需要进行基数聚合")

    def perform_request(self, validated_request_data: dict) -> dict:
        fields = validated_request_data.pop("fields")
        size = validated_request_data.pop("size")

        handler = IssueQueryHandler(**validated_request_data)
        return handler.top_n(fields=fields, size=size)


class IssueTopNResource(Resource):
    """Issue TopN 统计"""

    handler_cls = IssueQueryHandler

    class RequestSerializer(IssueSearchSerializer):
        fields = serializers.ListField(label="查询字段列表", child=serializers.CharField(), default=[])
        size = serializers.IntegerField(label="获取的桶数量", default=10)
        need_time_partition = serializers.BooleanField(required=False, default=True, label="是否需要按时间分片")

    def perform_request(self, validated_request_data: dict) -> dict:
        """
        执行 Issue TopN 查询，支持按时间分片并行查询以提升大时间跨度下的查询性能

        参数:
            validated_request_data: 已通过 RequestSerializer 校验的请求参数字典，主要包含：
                - bk_biz_ids: 业务ID列表，用于权限过滤
                - fields: 需要做 TopN 聚合的字段列表
                - size: 每个字段返回的桶数量上限
                - start_time / end_time: 查询的时间范围（Unix 时间戳，秒）
                - need_time_partition: 是否启用时间分片并行查询
                - 其他 IssueSearchSerializer 支持的过滤条件（query_string、conditions 等）

        返回值:
            dict: TopN 聚合结果，结构为 {"doc_count": int, "fields": [{...}, ...]}
                - doc_count: 命中的 Issue 总数
                - fields: 每个字段的 TopN 桶列表，含 bucket_count（桶基数）、buckets（桶详情）
        """
        # 步骤1：解析业务权限，把 bk_biz_ids 拆分为当前用户"有权限"与"无权限"两组，
        # 后续用于控制查询范围以及在结果中补齐 0 计数的授权业务
        bk_biz_ids = validated_request_data.get("bk_biz_ids")
        if bk_biz_ids is not None:
            authorized_bizs, unauthorized_bizs = self.handler_cls.parse_biz_item(bk_biz_ids)
            validated_request_data["authorized_bizs"] = authorized_bizs
            validated_request_data["unauthorized_bizs"] = unauthorized_bizs

        # 步骤2：fields 去重，保持传入顺序不变
        # 原因：分片合并时以 field 名作为聚合 key，若 fields 出现重复项，
        # 同一分片返回中该字段会出现多次，进入合并循环后会对同一 (id, name) 桶重复累加，
        # 最终导致 count 成倍虚高（倍数 = 重复次数）。此处在入口统一去重兜底。
        fields = validated_request_data.get("fields") or []
        validated_request_data["fields"] = list(dict.fromkeys(fields))

        need_time_partition = validated_request_data.pop("need_time_partition")
        start_time = validated_request_data.get("start_time")
        end_time = validated_request_data.get("end_time")

        # 步骤3：时间跨度不超过7天时不启用分片，直接单次查询
        # 小时间范围下 ES 单次聚合已足够高效，分片反而带来额外开销
        if need_time_partition and (end_time - start_time) <= 7 * 24 * 3600:
            need_time_partition = False

        if not need_time_partition:
            # 非分片分支：直接交给底层 Resource 完成单次 ES 聚合
            return resource.issue.issue_top_n_result(**validated_request_data)

        # 步骤4：分片分支 —— 并行获取 bucket_count 基数聚合
        # 基数聚合需要跨越完整时间范围，无法通过分片结果简单相加得到准确值，
        # 因此放在子线程中与各分片 TopN 查询并行执行，避免串行等待
        executor = ThreadPool(processes=1)
        try:
            # 必须传副本：下面 pop 时间范围换成分片区间，与子线程共享同一 dict 时，
            # 基数聚合覆盖的区间取决于线程调度，无法保证是上面注释要求的"完整时间范围"。
            future = executor.apply_async(self.get_bucket_count, [dict(validated_request_data)])

            # 切分时间区间：pop 掉原始 start/end，用切片后的区间替代下发到每个分片请求
            validated_request_data.pop("start_time")
            validated_request_data.pop("end_time")
            slice_times = slice_time_interval(start_time, end_time)
            size = validated_request_data.get("size", 10)

            # 步骤5：并行请求各时间分片
            # - is_time_partitioned=True：通知底层按分片语义过滤（resolved_time 区间归属）
            # - is_finally_partition：最后一个分片承接"未解决 Issue"（~exists 仅在此处出现一次）
            # - need_bucket_count=False：分片内部不做基数聚合，由上面的并行线程统一获取
            results = resource.issue.issue_top_n_result.bulk_request(
                [
                    {
                        "start_time": sliced_start_time,
                        "end_time": sliced_end_time,
                        "is_finally_partition": index == len(slice_times) - 1,
                        "is_time_partitioned": True,
                        "need_bucket_count": False,
                        **validated_request_data,
                    }
                    for index, (sliced_start_time, sliced_end_time) in enumerate(slice_times)
                ]
            )

            # 步骤6：合并各分片结果
            # field_buckets_map 结构：{ field_name: {"field", "is_char", "id_buckets_map": {(id, name): {...}}} }
            # 使用 (id, name) 作为桶的唯一键，同键累加 count
            result = {"doc_count": 0, "fields": []}
            field_buckets_map = {}

            for sliced_result in results:
                # doc_count 直接相加（分片间按 resolved_time 不重叠归属，无重复）
                result["doc_count"] += sliced_result["doc_count"]

                for field_info in sliced_result["fields"]:
                    field = field_info["field"]
                    if field not in field_buckets_map:
                        field_buckets_map[field] = {
                            "id_buckets_map": {},
                            "field": field,
                            "is_char": field_info.get("is_char", False),
                        }

                    id_buckets_map = field_buckets_map[field]["id_buckets_map"]

                    # 桶级合并：同 (id, name) 累加 count，不同则新建
                    for bucket in field_info["buckets"]:
                        _id = bucket["id"]
                        name = bucket["name"]
                        if (_id, name) not in id_buckets_map:
                            id_buckets_map[(_id, name)] = {
                                "id": _id,
                                "name": name,
                                "count": bucket["count"],
                            }
                        else:
                            id_buckets_map[(_id, name)]["count"] += bucket["count"]

            # 将合并后的分桶 map 转为最终的字段列表结构
            for field_info in field_buckets_map.values():
                field = {
                    "field": field_info["field"],
                    "is_char": field_info["is_char"],
                    "bucket_count": 0,
                    "buckets": list(field_info["id_buckets_map"].values()),
                }
                result["fields"].append(field)

            # 步骤7：后处理 —— 补充 bucket_count 并将 buckets 截断到 size
            # 阻塞等待并行的基数聚合结果
            field_bucket_count_map = future.get()
        finally:
            executor.close()
            executor.join()

        for field_data in result["fields"]:
            field = field_data["field"]
            field_info = field_bucket_count_map.get(field) or {}
            bucket_count = field_info.get("bucket_count", 0)

            # bk_biz_id 字段特殊处理：把当前用户"有权限但查询结果为 0"的业务也补到桶里
            # 便于前端展示"所有授权业务"的分布情况（含 0 命中业务）
            if field == "bk_biz_id":
                exist_bizs = {int(bucket["id"]) for bucket in field_data["buckets"]}
                authorized_bizs = field_info.get("authorized_bizs", set())
                for biz in authorized_bizs:
                    # 补齐时也不能超过 size，避免桶数膨胀
                    if len(exist_bizs) > size:
                        break
                    if int(biz) not in exist_bizs:
                        field_data["buckets"].append({"id": biz, "name": biz, "count": 0})
                        bucket_count += 1

            # 按 count 倒序取 Top-size
            bucket_length = len(field_data["buckets"])
            field_data["buckets"].sort(key=lambda x: x["count"], reverse=True)
            field_data["buckets"] = field_data["buckets"][:size]

            # bucket_count 优先使用基数聚合结果；若实际桶数 <= size，则直接用当前桶数（更准确）
            field_data["bucket_count"] = bucket_count
            if field_data["bucket_count"] <= size:
                field_data["bucket_count"] = bucket_length

        return result

    def get_bucket_count(self, validated_request_data):
        """获取各字段的桶基数，用于在合并结果中填充准确的 bucket_count

        返回值统一为 dict 结构：{field: {"bucket_count": int, ...额外数据}}
        - 普通字段：{"bucket_count": int}
        - bk_biz_id：{"bucket_count": int, "authorized_bizs": set[int]}
        - impact_dimensions：{"bucket_count": int}
        """
        fields = validated_request_data.get("fields", [])
        handler = self.handler_cls(**validated_request_data)
        search_object = handler.get_search_object()
        search_object = handler.add_conditions(search_object)
        search_object = handler.add_query_string(search_object)
        search_object = search_object.params(track_total_hits=False).extra(size=0)

        bucket_count_suffix = handler.bucket_count_suffix

        for field in fields:
            actual_field = field.lstrip("-+")
            if actual_field == "impact_dimensions":
                handler.add_agg_bucket(search_object.aggs, field)
                continue
            handler.add_cardinality_bucket(search_object.aggs, field, bucket_count_suffix)

        search_result = search_object.execute()
        result = {}

        for field in fields:
            if not search_result.aggs:
                continue
            actual_field = field.lstrip("-+")
            if actual_field == "impact_dimensions":
                # impact_dimensions 使用 filters 聚合，bucket_count 取聚合返回 buckets 的数量
                buckets = handler._parse_impact_dimensions_buckets(search_result)  # noqa
                result[actual_field] = {"bucket_count": len(buckets)}
            elif actual_field == "bk_biz_id" and hasattr(handler, "authorized_bizs"):
                authorized_bizs = set(handler.authorized_bizs)
                result[actual_field] = {"bucket_count": len(authorized_bizs), "authorized_bizs": authorized_bizs}
            elif actual_field.startswith("dimension_values."):
                # dimension_values.{key}：cardinality agg name 经 sanitize（"." → "__"），
                # 与 IssueQueryHandler.add_cardinality_bucket 保持一致
                agg_name = actual_field.replace(".", "__") + bucket_count_suffix
                agg = getattr(search_result.aggs, agg_name, None)
                result[actual_field] = {"bucket_count": agg.value if agg else 0}
            else:
                agg = getattr(search_result.aggs, f"{field}{bucket_count_suffix}", None)
                result[actual_field] = {"bucket_count": agg.value if agg else 0}

        return result


class IssueSearchResource(Resource):
    """查询 Issue 列表"""

    class RequestSerializer(IssueSearchSerializer):
        ordering = serializers.ListField(label="排序", child=serializers.CharField(), default=[])
        page = serializers.IntegerField(label="页数", min_value=1, default=1)
        page_size = serializers.IntegerField(label="每页大小", min_value=0, max_value=500, default=10)
        show_aggs = serializers.BooleanField(label="展示聚合统计信息", default=True)
        show_dsl = serializers.BooleanField(label="返回ES DSL查询语句", default=False)
        show_trend = serializers.BooleanField(label="展示趋势", default=True)
        trend_start_time = serializers.IntegerField(label="趋势图起始时间", required=False)
        trend_end_time = serializers.IntegerField(label="趋势图结束时间", required=False)

    def perform_request(self, validated_request_data: dict) -> dict:
        show_aggs = validated_request_data.pop("show_aggs")
        show_dsl = validated_request_data.pop("show_dsl")
        show_trend = validated_request_data.pop("show_trend")
        handler = IssueQueryHandler(**validated_request_data)
        result = handler.search(show_aggs=show_aggs, show_dsl=show_dsl, show_trend=show_trend)

        return result


# 单次归属校验允许拼接的天索引数量上限。索引名约 25 字节，30 个约 800 字节，
# 远低于 ES 的 http.max_initial_line_length（默认 4KB）；超过则退回全索引通配。
MAX_DAY_INDEXES_PER_QUERY = 30


class IssueTrendResource(Resource):
    """按指定 Issue ID 批量查询趋势。"""

    class RequestSerializer(serializers.Serializer):
        bk_biz_ids = serializers.ListField(
            label="业务ID", child=serializers.IntegerField(), min_length=1, max_length=500
        )
        issue_ids = serializers.ListField(label="Issue ID 列表", child=IssueIDField(), min_length=1, max_length=500)
        trend_start_time = serializers.IntegerField(label="趋势图起始时间", min_value=1)
        trend_end_time = serializers.IntegerField(label="趋势图结束时间", min_value=1)

        def validate(self, attrs):
            if -1 in attrs["bk_biz_ids"]:
                raise serializers.ValidationError({"bk_biz_ids": "不支持全业务哨兵 -1"})
            duration = attrs["trend_end_time"] - attrs["trend_start_time"]
            if duration <= 0:
                raise serializers.ValidationError({"trend_end_time": "必须大于趋势图起始时间"})
            if duration > 7 * 24 * 60 * 60:
                raise serializers.ValidationError({"trend_end_time": "趋势时间范围不能超过 7 天"})
            return attrs

    def perform_request(self, validated_request_data: dict) -> dict:
        bk_biz_ids = list(dict.fromkeys(validated_request_data["bk_biz_ids"]))
        requested_ids = list(dict.fromkeys(validated_request_data["issue_ids"]))
        allowed_ids = self._get_allowed_issue_ids(requested_ids, bk_biz_ids)
        issue_ids = [issue_id for issue_id in requested_ids if issue_id in allowed_ids]
        if not issue_ids:
            return {}

        handler = IssueQueryHandler(
            bk_biz_ids=bk_biz_ids,
            trend_start_time=validated_request_data["trend_start_time"],
            trend_end_time=validated_request_data["trend_end_time"],
        )
        return handler.get_alert_trend(issue_ids)

    @staticmethod
    def _get_allowed_issue_ids(requested_ids: list[str], bk_biz_ids: list[int]) -> set[str]:
        """返回 requested_ids 中确实属于 bk_biz_ids 的 id 集合（Issue 归属校验）。

        性能说明：Issue 索引按天拆分（写索引 `write_YYYYMMDD_bkfta_issue`），写索引由
        `IssueDocument.get_index_time()`（优先 create_time）决定，而 issue_id 内嵌的正是
        create_time，因此可由 id 直接定位到天索引，把查询范围从 `bkfta_issue_*_read`
        的全部历史索引收敛到 1~N 个。

        功能说明：
        1. `terms bk_biz_id` 条件不可省略 —— 它就是归属校验本身。去掉后其他业务的
           Issue 也会通过校验，响应中会多出这些 ID 的全零曲线。
        2. 天索引未命中的 id 会合并成**一次**全索引通配补查。这样以下漏查都能找回：
           文档实际落在别的日期索引（迁移/回填）、该日读别名已被 ILM 清理（保留期
           曾被调小、或轮转时同一物理索引累积了多种日期别名）、以及别名按天 00:00
           过期与 id 精确时间戳之间的边界差。补查同样带 `bk_biz_id`，跨业务的 id
           补查后仍是丢弃；最坏耗时约等于改造前（一次天索引 + 一次通配）。
        """
        day_indexes: list[str] = []
        parseable_ids: list[str] = []
        unparsable_ids: list[str] = []
        for issue_id in requested_ids:
            try:
                timestamp = IssueDocument.parse_timestamp_by_id(issue_id)
            except Exception:
                # 正常请求不会进入该分支：IssueIDField 已在序列化层校验 id 可解析。
                # 保留仅为防御内部调用绕过序列化校验的场景，此时退回全索引查询。
                unparsable_ids.append(issue_id)
                continue
            parseable_ids.append(issue_id)
            day_indexes.append(IssueDocument.build_read_index_name_by_timestamp(timestamp))

        unique_day_indexes = sorted(set(day_indexes))
        allowed_ids: set[str] = set()
        if unique_day_indexes and len(unique_day_indexes) <= MAX_DAY_INDEXES_PER_QUERY:
            allowed_ids = IssueTrendResource._query_allowed_ids(parseable_ids, bk_biz_ids, index=unique_day_indexes)
        elif unique_day_indexes:
            # 极端场景：id 横跨过多天索引，索引名列表会把 URL 撑超 ES 的
            # http.max_initial_line_length（默认 4KB，约 150 个索引名）。
            # 此时直接走一次全索引通配，行为与改造前一致。
            logger.warning(
                "[issue-trend] issue ids span %d day indices, fallback to all indices (bk_biz_ids=%s)",
                len(unique_day_indexes),
                bk_biz_ids,
            )
            return IssueTrendResource._query_allowed_ids(sorted(set(requested_ids)), bk_biz_ids)

        # 未命中不等于"无权限"，见上面功能说明第 2 点；合并成一次补查，每请求最多一次。
        unmatched_ids = [issue_id for issue_id in parseable_ids if issue_id not in allowed_ids]
        unmatched_ids.extend(unparsable_ids)
        if unmatched_ids:
            logger.warning(
                "[issue-trend] %d/%d issue ids unmatched in day indices, fallback to all indices, bk_biz_ids=%s",
                len(unmatched_ids),
                len(requested_ids),
                bk_biz_ids,
            )
            allowed_ids |= IssueTrendResource._query_allowed_ids(sorted(set(unmatched_ids)), bk_biz_ids)
        return allowed_ids

    @staticmethod
    def _query_allowed_ids(ids: list[str], bk_biz_ids: list[int], index: list[str] | None = None) -> set[str]:
        """按 `_id` + `bk_biz_id` 查询命中的 Issue id 集合。

        `bk_biz_id` 条件不可省略 —— 它就是归属校验本身，去掉会让其他业务的 Issue 通过。
        `index` 为空时查全索引通配（`bkfta_issue_*_read`）。
        """
        search = IssueDocument.search(index=index) if index else IssueDocument.search(all_indices=True)
        hits = (
            search.filter("terms", _id=ids)
            .filter("terms", bk_biz_id=bk_biz_ids)
            .source(False)
            .params(size=len(ids))
            .execute()
            .hits
        )
        return {hit.meta.id for hit in hits}


class IssueDetailResource(Resource):
    """获取单个 Issue 的元数据信息（不包含告警动态数据）"""

    class RequestSerializer(serializers.Serializer):
        id = IssueIDField(label="Issue ID")
        bk_biz_id = serializers.IntegerField(label="业务ID", required=True)

    def perform_request(self, validated_request_data: dict) -> dict:
        """获取 Issue 元数据，告警动态数据由前端调用告警中心接口获取。

        合并视图：若请求的 issue_id 是 active member，自动返回主 Issue 数据 +
        ``redirected_from=<原 issue_id>`` 字段；前端据此 URL 静默替换为主 Issue。
        主 Issue 自身则注入 ``merge_status.active_members`` 摘要供详情页展示。
        """
        issue_id = validated_request_data["id"]
        bk_biz_id = validated_request_data["bk_biz_id"]

        # 合并视图：member id → 主 id 重定向（仅 active 关系）
        from bkmonitor.issue_merge import IssueMergeResolver, MergeResolverContext

        ctx = MergeResolverContext(bk_biz_id)
        ctx.load()
        display_id = IssueMergeResolver.resolve_display_id(issue_id, ctx)
        redirected_from = issue_id if display_id != issue_id else None

        issue = IssueDocument.get_issue_or_raise(display_id, bk_biz_id=bk_biz_id)
        result = IssueQueryHandler.clean_document(issue)

        # 注入 merge_status（主 Issue 拼装 active_members；member 拼装 main_issue_id）
        IssueMergeResolver.hydrate_aggregations([result], ctx)

        # hydrate union 改写了主 Issue 的 impact_scope（member 维度的 instance 是 ES 原始字段、
        # 未经 enrich），role='main' 时需重跑 enrich_impact_scope 补 alert_query_fields，
        # 与 IssueQueryHandler.search 同款修复。
        if result.get("merge_status", {}).get("role") == "main" and result.get("impact_scope"):
            IssueQueryHandler.enrich_impact_scope(result["impact_scope"])

        if redirected_from:
            result["redirected_from"] = redirected_from

        # 填充 anomaly_message（查询最新告警的 description）
        # 合并视图：主 Issue 取「自身 + 全部 active member」范围内的最新告警，口径与
        # 告警列表 / 趋势保持一致（未合并时 expand_to_full_ids 透传为 [display_id]）。
        anomaly_issue_ids = IssueMergeResolver.expand_to_full_ids([display_id], ctx)
        self._fill_anomaly_message(issue, result, issue_ids=anomaly_issue_ids)

        # 注入 split_info（独立 Issue 拿到拆分溯源信息）：
        # 仅当 issue 不是 active member 重定向得到的（redirected_from is None）
        # 且自己曾经是别人的 split 产物时，前端可据此展示「来自合并 Issues 拆分」+「拆分依据」标签
        if not redirected_from:
            self._fill_split_info(display_id, bk_biz_id, result)

        # 注入告警跟进与期限提醒扩展信息（向后兼容增量字段）
        from bkmonitor.issue_followup.reminder import is_issue_overdue, serialize_reminder_schedule
        from bkmonitor.models.issue import IssueReminderSchedule
        from constants.issue import IssueFollowUpConstant

        result["followup_api_version"] = IssueFollowUpConstant.FOLLOWUP_API_VERSION
        sched = None
        try:
            sched = IssueReminderSchedule.objects.filter(bk_biz_id=bk_biz_id, issue_id=display_id).first()
        except Exception:
            logger.warning("[issue-followup] load reminder schedule failed (fail-open, issue_id=%s)", display_id)
        if sched is not None:
            result["expected_resolve_time"] = (
                int(sched.expected_resolve_time.timestamp()) if sched.expected_resolve_time is not None else None
            )
        result["is_overdue"] = is_issue_overdue(result.get("status"), result.get("expected_resolve_time"))
        result["reminder"] = serialize_reminder_schedule(sched)

        return result

    @staticmethod
    def _fill_split_info(issue_id: str, bk_biz_id: int, result: dict) -> None:
        """查 IssueMergeRelation 中 status='split' 的最新一条关系，拼装 split_info。

        多次 split 取最新（按 update_time desc）。reasons 优先读关系表（结构化
        source-of-truth），活动日志 SPLIT_FROM.content 为审计副本。
        失败 fail-open：不阻塞主路径，仅 warning。
        """
        try:
            relation = (
                IssueMergeRelation.objects.filter(
                    member_issue_id=issue_id,
                    bk_biz_id=bk_biz_id,
                    status=IssueMergeRelation.STATUS_SPLIT,
                )
                .order_by("-update_time", "-id")
                .first()
            )
        except Exception:
            logger.warning(
                "[issue-merge] fill split_info SQL query failed (fail-open, issue_id=%s)",
                issue_id,
                exc_info=True,
            )
            return

        if not relation:
            return

        # 查主 Issue name（拼装"来自 Issue X (name) 拆分"提示）；ES 异常时 name 留空兜底
        main_name = None
        try:
            main_hits = (
                IssueDocument.search(all_indices=True)
                .filter("term", _id=relation.main_issue_id)
                .source(["name"])
                .params(size=1)
                .execute()
                .hits
            )
            if main_hits:
                main_name = getattr(main_hits[0], "name", None)
        except Exception:
            logger.warning(
                "[issue-merge] fill split_info main name fetch failed (fail-open, main_id=%s)",
                relation.main_issue_id,
                exc_info=True,
            )

        result["split_info"] = {
            "split_from_main_issue_id": relation.main_issue_id,
            "split_from_main_issue_name": main_name or f"{relation.main_issue_id} (已删除)",
            "split_reasons": relation.split_reasons or [],
            "split_kind": relation.split_kind,
            "split_time": int(relation.update_time.timestamp()) if relation.update_time else 0,
            "split_operator": relation.update_user,
        }

    @staticmethod
    def _fill_anomaly_message(issue: "IssueDocument", result: dict, issue_ids: list[str] | None = None) -> None:
        """查询最新告警的 description 作为 anomaly_message。

        ``issue_ids``：参与查询的 Issue id 集合，合并视图下为主 Issue 自身 + 全部 active
        member（由 caller 经 expand_to_full_ids 展开）；为空时退回 ``[issue.id]``。
        """
        from bkmonitor.documents.alert import AlertDocument

        query_issue_ids = issue_ids or [issue.id]
        try:
            # 优先使用 first_alert_time 限定索引范围；
            # 兜底使用 create_time 时提前 7 天，因为 issue.create_time 晚于实际告警时间
            _FALLBACK_BUFFER = 7 * 86400
            if issue.first_alert_time:
                start_time = int(issue.first_alert_time)
            else:
                start_time = int(issue.create_time) - _FALLBACK_BUFFER
            end_time = int(time.time())
            from bkmonitor.issue_followup.alert_relation import build_issue_alert_es_query

            search = (
                AlertDocument.search(start_time=start_time, end_time=end_time)
                .filter("term", **{"event.bk_biz_id": issue.bk_biz_id})
                .filter(build_issue_alert_es_query(query_issue_ids))
                .sort({"create_time": {"order": "desc"}})
                .params(size=1)
                .source(["event.description"])
            )
            hits = search.execute().hits
            if hits:
                source = hits[0].to_dict()
                event_data = source.get("event", {})
                description = event_data.get("description", "") if isinstance(event_data, dict) else ""
                result["anomaly_message"] = description or "--"
            else:
                result["anomaly_message"] = "--"
        except Exception as e:
            logger.exception("IssueDetailResource._fill_anomaly_message failed: %s", e)
            result["anomaly_message"] = "--"


class IssueAlertDateHistogramResultResource(Resource):
    """查询 Issue 关联的告警趋势图（支持 group_by 分组维度）"""

    def perform_request(self, validated_request_data: dict) -> dict:
        interval = validated_request_data.pop("interval", "auto")
        group_by = validated_request_data.pop("group_by", None)
        bucket_size = validated_request_data.pop("bucket_size", 100)
        issue_scope_map = validated_request_data.pop("issue_scope_map", None)
        start_time = validated_request_data.get("start_time")
        end_time = validated_request_data.get("end_time")

        handler = AlertQueryHandler(**validated_request_data)
        results = handler.date_histogram(
            interval=interval,
            group_by=group_by,
            bucket_size=bucket_size,
            issue_scope_map=issue_scope_map,
        )

        if not results:
            return {"default_time_series": {"start_time": start_time, "end_time": end_time, "interval": interval}}

        # 未指定 group_by 时保持与 AlertDateHistogramResultResource 一致的返回格式
        if not group_by:
            return list(results.values())[0]

        return results

    @staticmethod
    def sliced_date_histogram(
        bk_biz_ids: [int],
        start_time: int,
        end_time: int,
        interval: int | str = "auto",
        handler_kwargs: dict = None,
        group_by: list[str] | None = None,
    ) -> dict:
        """
        按时间分片并行查询告警趋势图，合并各分片结果。

        通过 bulk_request 调用自身 perform_request 实现并行，
        根据是否指定 group_by 采用不同的合并策略。

        参数:
            start_time: 起始时间戳（秒）
            end_time: 结束时间戳（秒）
            interval: 聚合间隔，"auto" 表示自动计算
            handler_kwargs: 构造 AlertQueryHandler 的额外参数（如 conditions、bk_biz_ids 等）
            group_by: 分组维度列表，默认 None 表示按 status 分组

        返回值示例:

        1) 无 group_by（默认按 status 分组）—— 两层结构 {状态: {时间戳: 数量}}:
           sliced_date_histogram(start_time=1741334400, end_time=1741348800, ...)
           {
               "ABNORMAL":  {1741334400000: 5, 1741338000000: 8, ...},
               "RECOVERED": {1741334400000: 0, 1741338000000: 2, ...},
               "CLOSED":    {1741334400000: 0, 1741338000000: 1, ...},
           }

        2) 有 group_by —— 三层结构 {维度元组: {状态: {时间戳: 数量}}}:
           sliced_date_histogram(..., group_by=["issue_id"])
           {
               ("issue-abc",): {
                   "ABNORMAL":  {1741334400000: 3, 1741338000000: 5, ...},
                   "RECOVERED": {1741334400000: 0, 1741338000000: 1, ...},
                   "CLOSED":    {1741334400000: 0, 1741338000000: 0, ...},
               },
               ("issue-def",): {
                   "ABNORMAL":  {1741334400000: 2, 1741338000000: 3, ...},
                   "RECOVERED": {1741334400000: 0, 1741338000000: 1, ...},
                   "CLOSED":    {1741334400000: 0, 1741338000000: 1, ...},
               },
           }
        """
        handler_kwargs = handler_kwargs or {}

        # 构造分片请求列表，通过 bulk_request 并行执行
        results = IssueAlertDateHistogramResultResource().bulk_request(
            [
                {
                    "bk_biz_ids": bk_biz_ids,
                    "start_time": sliced_start,
                    "end_time": sliced_end,
                    "interval": interval,
                    "group_by": group_by,
                    **handler_kwargs,
                }
                for sliced_start, sliced_end in slice_time_interval(start_time, end_time)
            ]
        )

        if group_by:
            # 有 group_by：三层结构 {维度元组: {状态: {时间戳: 数量}}}
            merged = {}
            for result in results:
                if isinstance(result, dict) and "default_time_series" in result:
                    continue
                for dimension_tuple, status_series in result.items():
                    if dimension_tuple not in merged:
                        merged[dimension_tuple] = {}
                    for status_key, ts_map in status_series.items():
                        if status_key not in merged[dimension_tuple]:
                            merged[dimension_tuple][status_key] = {}
                        merged[dimension_tuple][status_key].update(ts_map)
            return merged
        else:
            # 无 group_by：两层结构 {状态: {时间戳: 数量}}
            merged = {}
            for result in results:
                for status, series in result.items():
                    if status == "default_time_series":
                        continue
                    if status not in merged:
                        merged[status] = {}
                    merged[status].update(series)
            return merged


class AssignIssueResource(Resource):
    """指派/改派负责人（支持批量）"""

    class RequestSerializer(serializers.Serializer):
        issues = serializers.ListField(label="Issue 列表", child=IssueItemSerializer(), min_length=1)
        assignee = serializers.ListField(label="负责人列表", child=serializers.CharField(min_length=1), min_length=1)

    def perform_request(self, validated_request_data: dict) -> dict:
        assignee = validated_request_data["assignee"]
        operator = get_request_username()

        def _action(bk_biz_id, issue_id):
            """
            指派或改派 Issue 负责人。
            待审核状态执行首次指派（PENDING_REVIEW → UNRESOLVED），其他状态执行改派（不触发状态流转）。

            Args:
                bk_biz_id: 业务 ID。
                issue_id: Issue ID。

            Returns:
                dict，包含 issue_id、status、assignee、update_time 字段。
            """
            return api.issue.assign(
                bk_biz_id=bk_biz_id,
                issue_id=issue_id,
                assignee=assignee,
                operator=operator,
            )

        return _run_batch(validated_request_data["issues"], _action)


class ResolveIssueResource(Resource):
    """批量标记为已解决"""

    class RequestSerializer(serializers.Serializer):
        issues = serializers.ListField(label="Issue 列表", child=IssueItemSerializer(), min_length=1)

    def perform_request(self, validated_request_data: dict) -> dict:
        operator = get_request_username()

        def _action(bk_biz_id, issue_id):
            """
            将 Issue 标记为已解决。

            Args:
                bk_biz_id: 业务 ID。
                issue_id: Issue ID。

            Returns:
                dict，包含 issue_id、status、resolved_time、update_time 字段。
            """
            return api.issue.resolve(
                bk_biz_id=bk_biz_id,
                issue_id=issue_id,
                operator=operator,
            )

        return _run_batch(validated_request_data["issues"], _action)


class ArchiveIssueResource(Resource):
    """批量归档 Issue（实例级）"""

    class RequestSerializer(serializers.Serializer):
        issues = serializers.ListField(label="Issue 列表", child=IssueItemSerializer(), min_length=1)

    def perform_request(self, validated_request_data: dict) -> dict:
        operator = get_request_username()

        def _action(bk_biz_id, issue_id):
            return api.issue.archive(
                bk_biz_id=bk_biz_id,
                issue_id=issue_id,
                operator=operator,
            )

        return _run_batch(validated_request_data["issues"], _action)


class ReopenIssueResource(Resource):
    """批量重新打开 Issue（已解决 → 未解决）"""

    class RequestSerializer(serializers.Serializer):
        issues = serializers.ListField(label="Issue 列表", child=IssueItemSerializer(), min_length=1)

    def perform_request(self, validated_request_data: dict) -> dict:
        operator = get_request_username()

        def _action(bk_biz_id: int, issue_id: str) -> dict:
            # operator 由主线程 get_request_username() 按值捕获，worker 线程内稳定可用
            return api.issue.reopen(
                bk_biz_id=bk_biz_id,
                issue_id=issue_id,
                operator=operator,
            )

        return _run_batch(validated_request_data["issues"], _action)


class RestoreIssueResource(Resource):
    """批量恢复归档 Issue（归档 → 归档前状态）"""

    class RequestSerializer(serializers.Serializer):
        issues = serializers.ListField(label="Issue 列表", child=IssueItemSerializer(), min_length=1)

    def perform_request(self, validated_request_data: dict) -> dict:
        operator = get_request_username()

        def _action(bk_biz_id, issue_id):
            return api.issue.restore(
                bk_biz_id=bk_biz_id,
                issue_id=issue_id,
                operator=operator,
            )

        return _run_batch(validated_request_data["issues"], _action)


class UpdateIssuePriorityResource(Resource):
    """批量修改优先级"""

    class RequestSerializer(serializers.Serializer):
        issues = serializers.ListField(label="Issue 列表", child=IssueItemSerializer(), min_length=1)
        priority = serializers.ChoiceField(
            label="优先级",
            choices=[IssuePriority.P0, IssuePriority.P1, IssuePriority.P2],
        )

    def perform_request(self, validated_request_data: dict) -> dict:
        priority = validated_request_data["priority"]
        operator = get_request_username()

        def _action(bk_biz_id, issue_id):
            return api.issue.update_priority(
                bk_biz_id=bk_biz_id,
                issue_id=issue_id,
                priority=priority,
                operator=operator,
            )

        return _run_batch(validated_request_data["issues"], _action)


class AddIssueFollowUpResource(Resource):
    """添加跟进信息（支持向多个 Issue 写入同一条评论）"""

    class RequestSerializer(serializers.Serializer):
        issues = serializers.ListField(label="Issue 列表", child=IssueItemSerializer(), min_length=1)
        content = serializers.CharField(label="跟进内容", min_length=1)

    def perform_request(self, validated_request_data: dict) -> dict:
        content = validated_request_data["content"]
        operator = get_request_username()

        def _action(bk_biz_id, issue_id):
            return api.issue.add_follow_up(
                bk_biz_id=bk_biz_id,
                issue_id=issue_id,
                content=content,
                operator=operator,
            )

        return _run_batch(validated_request_data["issues"], _action)


class EditIssueFollowUpResource(Resource):
    """编辑跟进评论"""

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        issue_id = IssueIDField(label="Issue ID")
        activity_id = serializers.CharField(label="评论活动 ID", min_length=1)
        content = serializers.CharField(label="编辑后的内容", min_length=1)

    def perform_request(self, validated_request_data: dict) -> dict:
        operator = get_request_username()
        return api.issue.edit_follow_up(
            bk_biz_id=validated_request_data["bk_biz_id"],
            issue_id=validated_request_data["issue_id"],
            activity_id=validated_request_data["activity_id"],
            content=validated_request_data["content"],
            operator=operator,
        )


class RenameIssueResource(Resource):
    """重命名 Issue"""

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        issue_id = IssueIDField(label="Issue ID")
        new_name = serializers.CharField(label="Issue 名称", min_length=1, max_length=256)

    def perform_request(self, validated_request_data: dict) -> dict:
        operator = get_request_username()
        try:
            return api.issue.rename(
                bk_biz_id=validated_request_data["bk_biz_id"],
                issue_id=validated_request_data["issue_id"],
                new_name=validated_request_data["new_name"],
                operator=operator,
            )
        except BKAPIError as e:
            # 重命名冲突（同业务重名）：返回专有错误码（3327001）+ HTTP 409，前端据此转页面信息提示
            if isinstance(e.data, dict) and str(e.data.get("code")) == str(IssueRenameConflictError.code):
                raise IssueRenameConflictError(message=_("已存在同名 Issue，请更换名称"), data=e.data.get("data"))
            raise


class ListIssueActivitiesResource(Resource):
    """查询 Issue 变更记录（活动日志）"""

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        issue_id = IssueIDField(label="Issue ID")

    def perform_request(self, validated_request_data: dict) -> dict:
        issue_id = validated_request_data["issue_id"]
        bk_biz_id = validated_request_data["bk_biz_id"]

        # 校验 Issue 存在且归属当前业务（单条查询，bk_biz_id 为单个值）
        issue = IssueDocument.get_issue_or_raise(issue_id, bk_biz_id=bk_biz_id)

        # 查询该 Issue 的全部活动日志，按时间降序排列（最近发生的在前）
        # 使用 all_indices=True 避免跨天漏查（活动日志与 Issue 可能跨天）
        search = (
            IssueActivityDocument.search(all_indices=True)
            .filter("term", issue_id=issue_id)
            .sort("-time")
            .params(size=500)
        )
        hits = list(search.execute().hits)
        repair_activity = self._repair_missing_resolved_activity(issue, hits)
        if repair_activity:
            hits.append(repair_activity)
            hits.sort(key=lambda activity: int(activity.time) if activity.time else 0, reverse=True)

        return [self._format_activity(hit) for hit in hits]

    @classmethod
    def _format_activity(cls, activity) -> dict:
        activity_id = getattr(getattr(activity, "meta", None), "id", None) or getattr(activity, "id", "")
        return {
            "bk_biz_id": activity.bk_biz_id,
            "activity_id": activity_id,
            "activity_type": activity.activity_type,
            "operator": activity.operator or "",
            "from_value": getattr(activity, "from_value", None) or None,
            "to_value": getattr(activity, "to_value", None) or None,
            "content": getattr(activity, "content", None) or None,
            "time": int(activity.time) if activity.time else 0,
        }

    @classmethod
    def _repair_missing_resolved_activity(cls, issue: IssueDocument, hits: list) -> IssueActivityDocument | None:
        if issue.status != IssueStatus.RESOLVED or not getattr(issue, "resolved_time", None):
            return None

        for hit in hits:
            if (
                hit.activity_type == IssueActivityType.STATUS_CHANGE
                and getattr(hit, "to_value", None) == IssueStatus.RESOLVED
            ):
                return None
        if cls._resolved_activity_exists(issue.id):
            return None

        from_value = None
        for hit in hits:
            if hit.activity_type != IssueActivityType.STATUS_CHANGE:
                continue
            to_value = getattr(hit, "to_value", None)
            if to_value in IssueStatus.ACTIVE_STATUSES:
                from_value = to_value
                break

        now = int(issue.resolved_time)
        activity_id = cls._make_resolved_repair_activity_id(issue)
        activity = IssueActivityDocument(
            id=activity_id,
            issue_id=issue.id,
            bk_biz_id=issue.bk_biz_id,
            activity_type=IssueActivityType.STATUS_CHANGE,
            from_value=from_value,
            to_value=IssueStatus.RESOLVED,
            operator="system",
            content=json.dumps({"repair_source": "list_issue_activities"}, ensure_ascii=False),
            time=now,
            create_time=now,
        )
        try:
            IssueActivityDocument.bulk_create([activity], action=BulkActionType.UPSERT)
        except Exception as e:
            logger.warning(
                "IssueActivityDocument resolved activity repair failed, issue_id=%s: %s",
                issue.id,
                e,
            )
            return None
        return activity

    @classmethod
    def _resolved_activity_exists(cls, issue_id: str) -> bool:
        try:
            hits = (
                IssueActivityDocument.search(all_indices=True)
                .filter("term", issue_id=issue_id)
                .filter("term", activity_type=IssueActivityType.STATUS_CHANGE)
                .filter("term", to_value=IssueStatus.RESOLVED)
                .params(size=1)
                .execute()
                .hits
            )
        except Exception as e:
            logger.warning(
                "IssueActivityDocument resolved activity existence check failed, issue_id=%s: %s",
                issue_id,
                e,
            )
            return True
        return bool(hits)

    @classmethod
    def _make_resolved_repair_activity_id(cls, issue: IssueDocument) -> str:
        resolved_time = int(issue.resolved_time)
        digest = hashlib.sha256(f"{issue.id}:{IssueStatus.RESOLVED}:{resolved_time}".encode()).hexdigest()[:8]
        return f"{resolved_time}{digest}"


class ListIssueHistoryResource(Resource):
    """查询历史 Issue（同策略下已解决的历史 Issue 列表）"""

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        issue_id = IssueIDField(label="当前 Issue ID")

    def perform_request(self, validated_request_data: dict) -> dict:
        issue_id = validated_request_data["issue_id"]
        bk_biz_id = validated_request_data["bk_biz_id"]

        # 校验当前 Issue 存在且归属当前业务
        current_issue = IssueDocument.get_issue_or_raise(issue_id, bk_biz_id=bk_biz_id)

        # fingerprint 为空：legacy 1:1 数据（迁移函数已自动 RESOLVE，但用户仍可能查 RESOLVED 列表里的旧 Issue）
        # 新模型下"同问题历史"按 fingerprint 切分，旧 1:1 数据无法对齐到新模型语义，直接返回空列表。
        # 真正的"同策略相关 Issue"用户可通过列表页 strategy_id 过滤获得。
        # 前端可通过 issue.fingerprint 字段判断是否为 legacy（响应 schema 保持 list 不变以兼容现有前端）
        if not current_issue.fingerprint:
            return []

        # 排除"当前是 active 关系冻结 member"的 Issue：合并后 member 归属主 Issue 展示，
        # 不应再作为独立历史出现在"同问题历史"列表（与 Search/TopN/Export 的 active member
        # 隐藏口径一致；本接口自建查询、未走 get_search_object，需单独排除）。放开"非活跃
        # Issue 可并入活跃主"后，RESOLVED 冻结 member 更易命中同 fingerprint 历史查询，故必须排除。
        # get_active_member_ids 内部 fail-open（SQL 失败返回 []，退化为不排除）。
        from bkmonitor.issue_merge import IssueMergeResolver

        active_member_ids = IssueMergeResolver.get_active_member_ids(bk_biz_id)

        # 按 fingerprint 查"同一具体问题"已解决历史，排除当前 Issue 自身 + active 冻结 member，
        # 按解决时间降序，最多 200 条
        search = (
            IssueDocument.search(all_indices=True)
            .filter("term", bk_biz_id=str(bk_biz_id))
            .filter("term", fingerprint=current_issue.fingerprint)
            .filter("term", status=IssueStatus.RESOLVED)
            .exclude("term", **{"_id": issue_id})
            .sort("-resolved_time")
            .params(size=200)
        )
        if active_member_ids:
            search = search.exclude("terms", _id=active_member_ids)
        hits = search.execute().hits

        return [
            {
                "bk_biz_id": hit.bk_biz_id,
                "issue_id": hit.meta.id,
                "name": hit.name,
                "status": hit.status,
                "priority": hit.priority,
                "assignee": list(hit.assignee) if hit.assignee else [],
                "is_regression": bool(hit.is_regression) if hit.is_regression is not None else False,
                "alert_count": int(hit.alert_count) if hit.alert_count is not None else 0,
                "first_alert_time": int(hit.first_alert_time) if hit.first_alert_time is not None else 0,
                "last_alert_time": int(hit.last_alert_time) if hit.last_alert_time is not None else 0,
                "create_time": int(hit.create_time) if hit.create_time is not None else 0,
                "resolved_time": int(hit.resolved_time) if hit.resolved_time is not None else 0,
            }
            for hit in hits
        ]


class ExportIssueResource(Resource):
    """导出 Issue 列表数据"""

    class RequestSerializer(serializers.Serializer):
        issues = serializers.ListField(label="Issue 列表", child=IssueItemSerializer(), min_length=1, max_length=500)
        trend_start_time = serializers.IntegerField(label="趋势图起始时间", required=False)
        trend_end_time = serializers.IntegerField(label="趋势图结束时间", required=False)

    def perform_request(self, validated_request_data: dict) -> dict:
        issues = validated_request_data["issues"]
        issue_ids = [item["issue_id"] for item in issues]
        bk_biz_ids = [item["bk_biz_id"] for item in issues]

        handler = IssueQueryHandler(
            bk_biz_ids=bk_biz_ids,
            conditions=[{"key": "id", "value": issue_ids, "method": "eq"}],
            page=1,
            page_size=len(issue_ids),
            trend_start_time=validated_request_data.get("trend_start_time"),
            trend_end_time=validated_request_data.get("trend_end_time"),
        )
        result = handler.search(show_aggs=False)
        issue_list = result.get("issues", [])

        if not issue_list:
            raise ValueError("未找到符合条件的 Issue，无法导出")

        return resource.export_import.export_package(json_list_data=issue_list)


class ListRecentAssigneesResource(Resource):
    """获取最近经常指派的负责人列表（基于指派事件聚合）"""

    class RequestSerializer(serializers.Serializer):
        bk_biz_ids = serializers.ListField(
            label="业务ID", default=None, allow_null=True, child=serializers.IntegerField()
        )
        recent_days = serializers.IntegerField(label="最近天数", min_value=1, max_value=30, default=7)

    def perform_request(self, validated_request_data: dict) -> dict:
        bk_biz_ids = validated_request_data.get("bk_biz_ids") or []
        recent_days = validated_request_data["recent_days"]

        # 业务权限校验：仅保留当前用户有权限的业务
        authorized_bizs = IssueQueryHandler.parse_biz_item(bk_biz_ids)[0]
        if not authorized_bizs:
            return []
        authorized_biz_ids = [str(b) for b in authorized_bizs]

        end_time = int(time.time())
        start_time = end_time - recent_days * 86400

        # 基于活动日志查询指派事件
        search = (
            IssueActivityDocument.search(start_time=start_time, end_time=end_time)
            .filter("range", time={"gte": start_time, "lte": end_time})
            .filter("term", activity_type=IssueActivityType.ASSIGNEE_CHANGE)
            .filter("terms", bk_biz_id=authorized_biz_ids)
        )

        # terms 聚合：按 to_value 分组（to_value 存储逗号分隔的负责人列表）
        search.aggs.bucket("assignees", "terms", field="to_value", size=500, order={"_count": "desc"})
        search = search.params(size=0, track_total_hits=False)

        result = search.execute()

        # to_value 是逗号分隔的字符串（如 "user1,user2"），拆分后重新统计频次
        counter = Counter()
        if result.aggs:
            for bucket in result.aggs.assignees.buckets:
                if not bucket.key:
                    continue
                for assignee in bucket.key.split(","):
                    assignee = assignee.strip()
                    if assignee:
                        counter[assignee] += bucket.doc_count

        return [username for username, _ in counter.most_common(100)]


class MergeIssueResource(Resource):
    """合并 Issue：web 端薄壳，转 api role 端 ``api.issue.merge`` 执行。

    与现网其他状态变更 Resource（resolve / archive / reopen 等）保持架构一致：
    cache 写入必须在 api role 执行（web role 缺 ``REDIS_*_CONF``，会被静默吞）。
    校验、关系写入、活动日志、cache invalidate 全部在 ``kernel_api/views/v4/issue.py:MergeResource``。
    """

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        main_issue_id = IssueIDField(label="主 Issue ID")
        members = serializers.ListField(label="并入 Issue ID 列表", child=IssueIDField(), min_length=1, max_length=100)
        # 合并依据非必填：缺省/空列表均合法（与拆分依据对齐；下游 merge_reasons 默认空列表已兜底）
        reasons = serializers.ListField(label="合并依据", child=serializers.CharField(), required=False, default=list)

    def perform_request(self, validated_request_data: dict) -> dict:
        return api.issue.merge(
            bk_biz_id=validated_request_data["bk_biz_id"],
            main_issue_id=validated_request_data["main_issue_id"],
            members=validated_request_data["members"],
            reasons=validated_request_data["reasons"],
            operator=get_request_username(),
        )


class SplitIssueResource(Resource):
    """拆分 member Issue：web 端薄壳，转 api role 端 ``api.issue.split`` 执行。

    入参二选一（由 validate 强制）：
    - ``member_issue_ids``（批量 ≤50，单条拆分传长度 1 的列表）：api role 端原生批量
      执行（逐条独立、部分失败不阻塞），返回逐条结果 ``results``
    - ``member_issue_id``（旧，单条）：原样透传旧单条契约（响应 shape / 失败抛错语义
      均不变），前端未适配新入参期间发布不中断；前端适配完成后移除
    """

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        member_issue_id = IssueIDField(label="并入 Issue ID（旧单条，兼容保留）", required=False)
        member_issue_ids = serializers.ListField(
            label="并入 Issue ID 列表",
            child=IssueIDField(),
            required=False,
            min_length=1,
            max_length=50,
        )
        # 拆分依据非必填：缺省/空列表均合法（下游 bulk_reset_for_split 与 split_info 已按空兜底）；
        # 批量拆分时同一 reasons 应用到全部条目（与需求"每条明细拆分行为与单条一致"对齐）
        reasons = serializers.ListField(label="拆分依据", child=serializers.CharField(), required=False, default=list)

        def validate(self, attrs):
            has_single = attrs.get("member_issue_id") is not None
            has_batch = attrs.get("member_issue_ids") is not None
            if has_single == has_batch:
                raise serializers.ValidationError("member_issue_id 与 member_issue_ids 必须二选一")
            return attrs

    def perform_request(self, validated_request_data: dict) -> dict:
        split_kwargs = {
            "bk_biz_id": validated_request_data["bk_biz_id"],
            "reasons": validated_request_data["reasons"],
            "operator": get_request_username(),
        }
        if validated_request_data.get("member_issue_id") is not None:
            # 旧单条契约：原样透传（响应 shape 与失败抛错语义由 api role 端旧路径保证）
            split_kwargs["member_issue_id"] = validated_request_data["member_issue_id"]
        else:
            split_kwargs["member_issue_ids"] = validated_request_data["member_issue_ids"]
        return api.issue.split(**split_kwargs)


_MERGE_SOURCES_ANOMALY_FALLBACK_BUFFER = 30 * 86400


def _fetch_member_anomaly_messages(member_ids: list[str], first_alert_time_map: dict[str, int]) -> dict[str, str]:
    """批量查 member 最新告警 description。复用 IssueQueryHandler._fill_anomaly_message 范式：
    1 次 AlertDocument terms agg + top_hits(size=1, sort begin_time desc)。

    Args:
        member_ids: 待查询的 member Issue ID 列表（active + split 全集）。
        first_alert_time_map: ``{member_id: first_alert_time}``，用于取 min 作为索引时间窗下界；
            缺失或全空时回退 ``now - 30d``，覆盖 ES 索引典型保留窗口。

    Returns:
        ``{member_id: description}``；未命中或失败的 member 不在返回字典中。
        失败统一 fail-open（warning + 空 dict），由 caller 兜底为 ``"--"``。
    """
    if not member_ids:
        return {}

    from bkmonitor.documents.alert import AlertDocument

    valid_times = [t for t in first_alert_time_map.values() if t]
    end_time = int(time.time())
    start_time = min(valid_times) if valid_times else end_time - _MERGE_SOURCES_ANOMALY_FALLBACK_BUFFER

    try:
        search_object = AlertDocument.search(start_time=start_time, end_time=end_time).filter(
            "terms", issue_id=member_ids
        )
        issue_agg = search_object.aggs.bucket("issues", "terms", field="issue_id", size=len(member_ids))
        issue_agg.metric(
            "latest_alert",
            "top_hits",
            size=1,
            sort=[{"begin_time": {"order": "desc"}}],
            _source=["event.description"],
        )
        result = search_object[:0].execute()
    except Exception as e:
        logger.warning("[issue-merge] list_merge_sources fill anomaly_message failed (fail-open): %s", e)
        return {}

    msg_map: dict[str, str] = {}
    for issue_bucket in result.aggs.issues.buckets:
        if not hasattr(issue_bucket, "latest_alert") or not issue_bucket.latest_alert:
            continue
        hits = issue_bucket.latest_alert.hits
        if not hits or not hits.hits:
            continue
        # top_hits 返回的 hit 是 AttrDict，_source 在 hit["_source"] 中
        source = hits.hits[0].to_dict().get("_source", {})
        event_data = source.get("event", {})
        description = event_data.get("description", "") if isinstance(event_data, dict) else ""
        if description:
            msg_map[issue_bucket.key] = description
    return msg_map


class ListMergeSourcesResource(Resource):
    """列主 Issue 的合并来源（active + split 历史，数据源以 MySQL 关系表为主）。"""

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        main_issue_id = IssueIDField(label="主 Issue ID")

    def perform_request(self, validated_request_data: dict) -> dict:
        bk_biz_id = validated_request_data["bk_biz_id"]
        main_id = validated_request_data["main_issue_id"]

        relations = list(
            IssueMergeRelation.objects.filter(main_issue_id=main_id, bk_biz_id=bk_biz_id).order_by("-create_time")
        )

        result = {"main_issue_id": main_id, "active_members": [], "split_history": []}
        if not relations:
            return result

        member_ids = [r.member_issue_id for r in relations]
        # 同次 ES 查询多 source first_alert_time（后续 anomaly_message 查询的索引时间窗）与 alert_count（成员告警数）
        member_hits = (
            IssueDocument.search(all_indices=True)
            .filter("terms", _id=member_ids)
            .source(["name", "status", "first_alert_time", "last_alert_time", "alert_count"])
            .params(size=len(member_ids))
            .execute()
            .hits
        )
        name_map = {hit.meta.id: getattr(hit, "name", None) for hit in member_hits}
        first_alert_time_map = {hit.meta.id: int(getattr(hit, "first_alert_time", 0) or 0) for hit in member_hits}
        last_alert_time_map = {hit.meta.id: int(getattr(hit, "last_alert_time", 0) or 0) for hit in member_hits}
        alert_count_map = {hit.meta.id: int(getattr(hit, "alert_count", 0) or 0) for hit in member_hits}
        # member 当前 ES status：方案 A cascade follow 落地后 active member 的 status 会跟随主，
        # 前端可据此展示 member 当前真实状态（如"已跟随主 Issue RESOLVED"）
        member_es_status_map = {hit.meta.id: getattr(hit, "status", None) for hit in member_hits}

        # 批量拉 member 最新告警 description（1 次 ES agg；失败 fail-open）
        anomaly_map = _fetch_member_anomaly_messages(member_ids, first_alert_time_map)

        for r in relations:
            item = {
                "member_issue_id": r.member_issue_id,
                "member_name": name_map.get(r.member_issue_id) or f"{r.member_issue_id} (已删除)",
                "anomaly_message": anomaly_map.get(r.member_issue_id, "--"),
                # 成员告警数：active 成员合并后冻结（文档值即合并口径）；
                # split 条目为文档当前值，拆分后可能随新告警推进。ES 缺失时兜底 0
                "alert_count": alert_count_map.get(r.member_issue_id, 0),
                "merge_reasons": r.merge_reasons,
                "merge_operator": r.create_user,
                "merge_time": int(r.create_time.timestamp()) if r.create_time else 0,
                # 成员自身的告警时间线（秒级时间戳）：合并后成员文档冻结，即合并前的真实时间，
                # 供合并明细展示「最早发生时间 / 最后出现时间」。ES 缺失时为 0，前端按占位渲染
                "first_alert_time": first_alert_time_map.get(r.member_issue_id, 0),
                "last_alert_time": last_alert_time_map.get(r.member_issue_id, 0),
                # 关系状态（active / split）。旧字段 `status` 保留一个发布周期向后兼容，
                # 待前端切到 `relation_status` 后下一版移除
                "status": r.status,
                "relation_status": r.status,
                # member 自身的 ES status（PENDING_REVIEW / UNRESOLVED / RESOLVED / ARCHIVED）。
                # ES 缺失时为 None，前端按"已删除"占位渲染
                "member_es_status": member_es_status_map.get(r.member_issue_id),
                # 上一跳主 Issue：该成员是"随着某个已成组的主一起被并入"时非空（扁平化 reparent）。
                # 纯溯源标签，可能指向已不在本组的 Issue（上一跳主随后被拆分），
                # 前端不得据此假设它仍是本组成员。直接合并进来的成员为 None。
                "via_issue_id": r.via_issue_id,
            }
            if r.status == IssueMergeRelation.STATUS_SPLIT:
                item.update(
                    {
                        # split_reasons 模型 default=None，统一 or [] 兜底（与 split_info / resolver /
                        # bkm_cli 三处读取口径一致），避免同一字段在不同接口出现 null vs [] 形状分叉
                        "split_reasons": r.split_reasons or [],
                        "split_operator": r.update_user,
                        "split_time": int(r.update_time.timestamp()) if r.update_time else 0,
                        "split_kind": r.split_kind,
                    }
                )
                result["split_history"].append(item)
            else:
                result["active_members"].append(item)
        return result


class AlertIssueEnrichResource(Resource):
    """alert.issue_id → 主 Issue 展示信息批量 enrich（模块解耦）。

    前端在 alert 列表/详情拿到 alert 后调一次此接口拼装"所属 Issue"列：
    - member id 自动 resolve 为主 id（合并视图）
    - 返回主 Issue name；查不到则展示 ``"{issue_id} (已删除)"``

    模块边界：alert 模块不依赖 issue 内部模型；按需调用，alert search 不增加延迟。
    """

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        issue_ids = serializers.ListField(
            label="alert.issue_id 列表", child=serializers.CharField(), min_length=1, max_length=500
        )

    def perform_request(self, validated_request_data: dict) -> dict:
        from bkmonitor.issue_merge import IssueMergeResolver, MergeResolverContext

        bk_biz_id = validated_request_data["bk_biz_id"]
        issue_ids = list(dict.fromkeys(validated_request_data["issue_ids"]))  # 去重保序

        ctx = MergeResolverContext(bk_biz_id)
        ctx.load()
        display_map = {iid: IssueMergeResolver.resolve_display_id(iid, ctx) for iid in issue_ids}

        # 批量查主 Issue name（去重后查 ES）
        main_ids = list(set(display_map.values()))
        name_map: dict[str, str] = {}
        if main_ids:
            try:
                hits = (
                    IssueDocument.search(all_indices=True)
                    .filter("terms", _id=main_ids)
                    .source(["name"])
                    .params(size=len(main_ids))
                    .execute()
                    .hits
                )
                name_map = {hit.meta.id: getattr(hit, "name", None) for hit in hits}
            except Exception as e:
                logger.warning("[issue-merge] alert enrich name lookup failed: %s", e)

        return {
            iid: {
                "display_issue_id": display_map[iid],
                "display_issue_name": name_map.get(display_map[iid]) or f"{display_map[iid]} (已删除)",
            }
            for iid in issue_ids
        }


class IssueLogContentResource(Resource):
    """批量查询 Issue 关联日志内容（针对日志类别告警）"""

    BATCH_TIMEOUT = 10
    MAX_CONCURRENT_QUERIES = 10
    EXECUTOR = ThreadPoolExecutor(
        max_workers=MAX_CONCURRENT_QUERIES,
        thread_name_prefix="issue-log-content",
    )
    QUERY_SLOTS = BoundedSemaphore(MAX_CONCURRENT_QUERIES)

    class RequestSerializer(serializers.Serializer):
        bk_biz_ids = serializers.ListField(
            label="业务ID", child=serializers.IntegerField(), min_length=1, max_length=500
        )
        issue_ids = serializers.ListField(label="Issue ID 列表", child=IssueIDField(), min_length=1, max_length=10)

    def perform_request(self, validated_request_data: dict) -> dict:
        bk_biz_ids = list(dict.fromkeys(validated_request_data["bk_biz_ids"]))
        issue_ids = list(dict.fromkeys(validated_request_data["issue_ids"]))

        # 初始化结果：所有请求的 issue_id 默认返回空内容，后续按实际查询结果覆盖
        log_contents: dict[str, dict] = {issue_id: {"log_content": ""} for issue_id in issue_ids}

        # 1. 获取 strategy_id
        issue_hits = (
            IssueDocument.search(all_indices=True)
            .filter("terms", _id=issue_ids)
            .filter("terms", bk_biz_id=bk_biz_ids)
            .source(["strategy_id", "first_alert_time"])
            .params(size=len(issue_ids))
            .execute()
            .hits
        )
        if not issue_hits:
            return log_contents

        issue_meta: dict[str, dict] = {}
        strategy_ids: set[str] = set()
        for hit in issue_hits:
            issue_id = hit.meta.id
            strategy_id = str(hit.strategy_id)
            issue_meta[issue_id] = {
                "strategy_id": strategy_id,
                "first_alert_time": int(getattr(hit, "first_alert_time", 0) or 0),
            }
            strategy_ids.add(strategy_id)

        # 2. 批量预取 query_config 供步骤5复用，避免 get_alert_relation_info 内部重复查 DB
        query_configs = QueryConfigModel.objects.filter(strategy_id__in=list(strategy_ids)).values(
            "strategy_id", "data_source_label", "data_type_label"
        )
        strategy_query_config_map: dict[str, dict] = {}
        for qc in query_configs:
            strategy_id = str(qc["strategy_id"])
            strategy_query_config_map[strategy_id] = {
                "data_source_label": qc["data_source_label"],
                "data_type_label": qc["data_type_label"],
            }

        matched_issue_ids = list(issue_meta)

        # 3. 查询每个 issue 最新告警（同时覆盖单值 issue_id 与多值 issue_ids）
        from bkmonitor.issue_followup.alert_relation import build_issue_alert_es_query

        start_time = min(
            issue_meta[issue_id]["first_alert_time"] or IssueDocument.parse_timestamp_by_id(issue_id)
            for issue_id in matched_issue_ids
        )
        search_object = AlertDocument.search(start_time=start_time, end_time=int(time.time())).filter(
            build_issue_alert_es_query(matched_issue_ids)
        )
        issue_agg = search_object.aggs.bucket(
            "issues",
            "filters",
            filters={iid: build_issue_alert_es_query([iid]).to_dict() for iid in matched_issue_ids},
        )
        issue_agg.metric(
            "latest_alert",
            "top_hits",
            size=1,
            sort=[{"begin_time": {"order": "desc"}}],
            _source=["id", "event", "extra_info", "begin_time", "latest_time"],
        )
        try:
            alert_data = search_object[:0].execute()
        except Exception:
            logger.exception("IssueLogContentResource AlertDocument query failed")
            return log_contents

        # 4. 构建 issue_id -> AlertDocument 映射（兼容 filters 聚合 dict/AttrDict 桶与旧单测 list 桶）
        from elasticsearch_dsl.utils import AttrDict

        issue_alert_map: dict[str, AlertDocument] = {}
        raw_buckets = getattr(getattr(alert_data.aggs, "issues", None), "buckets", None)
        if isinstance(raw_buckets, dict | AttrDict):
            bucket_items = [(k, raw_buckets[k]) for k in raw_buckets]
        elif raw_buckets:
            bucket_items = [(getattr(b, "key", None), b) for b in raw_buckets]
        else:
            bucket_items = []
        for bucket_key, issue_bucket in bucket_items:
            if not bucket_key or not hasattr(issue_bucket, "latest_alert") or not issue_bucket.latest_alert:
                continue
            hits = issue_bucket.latest_alert.hits
            if not hits or not hits.hits:
                continue
            hit = hits.hits[0]
            source = hit.to_dict().get("_source", {})
            try:
                issue_alert_map[bucket_key] = AlertDocument(**source)
            except Exception:
                logger.warning(
                    "IssueLogContentResource: failed to construct AlertDocument, issue_id=%s",
                    bucket_key,
                )

        if not issue_alert_map:
            return log_contents

        # 5. 并发获取日志内容（传入步骤2预取的 query_config，避免 get_alert_relation_info 内部重复查 DB）
        deadline = time.monotonic() + self.BATCH_TIMEOUT

        def _fetch_log_content(_issue_id: str, _alert: AlertDocument, _query_config) -> tuple[str, dict]:
            try:
                if time.monotonic() >= deadline:
                    return _issue_id, {"log_content": ""}
                try:
                    full_content = get_alert_relation_info(_alert, length_limit=False, query_config=_query_config) or ""
                except Exception:
                    logger.exception("IssueLogContentResource get_alert_relation_info failed")
                    full_content = ""
                # 日志内容后处理：如果内容是 JSON 字符串且解析后为字典且包含 log 字段，则取 log 字段的值
                content = full_content
                try:
                    parsed = json.loads(full_content)
                    if isinstance(parsed, dict) and "log" in parsed:
                        content = parsed["log"]
                        if not isinstance(content, str):
                            content = json.dumps(content, ensure_ascii=False)
                except (json.JSONDecodeError, TypeError):
                    pass
                return _issue_id, {"log_content": content}
            finally:
                self.QUERY_SLOTS.release()

        fetch_log_content_with_local = ThreadPool.get_func_with_local(_fetch_log_content)
        futures = {}
        skipped_count = 0
        for issue_id, alert in issue_alert_map.items():
            if not self.QUERY_SLOTS.acquire(blocking=False):
                skipped_count += 1
                continue
            try:
                future = self.EXECUTOR.submit(
                    fetch_log_content_with_local,
                    issue_id,
                    alert,
                    strategy_query_config_map.get(issue_meta[issue_id]["strategy_id"]),
                )
            except Exception:
                self.QUERY_SLOTS.release()
                raise
            futures[future] = issue_id

        done, pending = wait(futures, timeout=max(0, deadline - time.monotonic()))
        for future in done:
            try:
                issue_id, log_content = future.result()
            except Exception:
                logger.exception("IssueLogContentResource future.result() failed")
                continue
            log_contents[issue_id] = log_content
        if pending or skipped_count:
            logger.warning(
                "IssueLogContentResource batch limited, pending_count=%s, skipped_count=%s",
                len(pending),
                skipped_count,
            )

        return log_contents


class ListTapdWorkspaceResource(Resource):
    """获取已授权的tapd项目列表"""

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        workspace_id = serializers.IntegerField(label="项目ID", required=False)
        created = serializers.CharField(label="创建时间", required=False, help_text="格式：YYYY-MM-DD，支持范围查询")
        limit = serializers.IntegerField(label="返回数量限制", min_value=1, max_value=200, default=30, required=False)
        page = serializers.IntegerField(label="页码", min_value=1, default=1, required=False)
        order = serializers.CharField(
            label="排序规则",
            required=False,
            default="created desc",
            help_text="格式：字段名 ASC或DESC，如：created desc",
        )
        fields = serializers.CharField(label="获取字段", required=False, help_text="多个字段以逗号分隔，如：id,created")

    def perform_request(self, validated_request_data: dict) -> dict:
        # 第一步：获取已授权的workspace列表
        params = {
            "workspace_id": validated_request_data.get("workspace_id"),
            "created": validated_request_data.get("created"),
            "limit": validated_request_data.get("limit"),
            "page": validated_request_data.get("page"),
            "order": validated_request_data.get("order", "created desc"),
            "fields": validated_request_data.get("fields"),
        }
        params = {k: v for k, v in params.items() if v is not None}
        tapd_workspace_result = api.tapd.get_granted_workspaces(**params)
        workspaces = tapd_workspace_result.get("list", [])

        if not workspaces:
            return []

        # 第二步：并发获取每个workspace的详细信息
        def _get_workspace_info(workspace_item, index):
            """获取单个workspace的详细信息"""
            workspace_data = workspace_item.get("OpenOrganizationApp", {})
            workspace_id = workspace_data.get("workspace_id", "")
            try:
                workspace_id = int(workspace_id)
                workspace_info = api.tapd.get_workspace_info(workspace_id=workspace_id)["Workspace"]
                return {
                    "index": index,  # 记录原始位置
                    "workspace_id": workspace_info["id"],
                    "workspace_name": workspace_info["name"],
                    "pretty_name": workspace_info["pretty_name"],
                    "created": workspace_info["created"],
                    "creator": workspace_info["creator"],
                    "description": workspace_info["description"],
                    "status": workspace_info["status"],
                    "category": workspace_info["category"],
                }
            except Exception as e:
                logger.warning("获取TAPD workspace信息失败, workspace_id=%s: %s", workspace_id, e)
                return {
                    "index": index,  # 记录原始位置
                    "workspace_id": str(workspace_id),
                    "workspace_name": f"{workspace_id}",
                    "pretty_name": "",
                    "created": workspace_data.get("created", ""),
                    "creator": "",
                    "description": "",
                    "status": "",
                    "category": "",
                }

        # 使用线程池并发调用，最大并发数限制为10
        max_workers = min(10, len(workspaces))
        tapd_workspace_info = []

        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            # 提交所有任务，记录每个workspace的原始索引
            future_to_index = {}
            for i, workspace in enumerate(workspaces):
                future = executor.submit(_get_workspace_info, workspace, i)
                future_to_index[future] = i

            for future in as_completed(future_to_index):
                result = future.result()
                if result:
                    tapd_workspace_info.append(result)

        # 第三步：按照原始顺序排序，保持与第一步查询结果一致的排序
        tapd_workspace_info.sort(key=lambda x: x["index"])

        # 移除临时索引字段
        for item in tapd_workspace_info:
            item.pop("index", None)

        return tapd_workspace_info


class GetTapdFieldsResource(Resource):
    """
    获取 Tapd 单据字段
    """

    # 核心字段定义（固定必填、不可取消）
    # Story 核心字段：
    #   - name: 标题
    #   - description: 详细描述
    #   - owner: 处理人
    #   - priority_label: 优先级
    #   - iteration_id: 所属迭代
    STORY_CORE_FIELDS: set[str] = {"name", "description", "owner", "priority_label", "iteration_id"}

    # Bug 核心字段：
    #   - title: 标题
    #   - description: 详细描述
    #   - current_owner: 处理人
    #   - priority_label: 优先级
    #   - iteration_id: 所属迭代
    #   - te: 测试人员
    BUG_CORE_FIELDS: set[str] = {"title", "description", "current_owner", "priority_label", "iteration_id", "te"}

    # 缺陷字段ID的映射（统一返回结构）
    BUG_FIELD_ID_MAPPING: dict[str, str] = {"title": "name", "current_owner": "owner"}

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        workspace_id = serializers.IntegerField(label="项目ID")
        tapd_type = serializers.CharField(label="tapd单据类型")
        template_id = serializers.IntegerField(label="模板ID", default=0)

    @staticmethod
    def _convert_options(options: dict | list) -> list[dict[str, str]]:
        """将选项从字典格式转换为列表格式

        Args:
            options: TAPD API 返回的选项数据，可能是字典、或空列表

        Returns:
            标准化的选项列表，每个元素包含 id 和 name 字段

        Examples:
            >>> _convert_options({"urgent": "紧急", "high": "高"})
            [{"id": "urgent", "name": "紧急"}, {"id": "high", "name": "高"}]
        """
        if isinstance(options, dict):
            return [{"id": key, "name": value} for key, value in options.items()]
        return []

    def _get_core_fields(self, tapd_type: str) -> set[str]:
        """获取指定单据类型的核心字段集合

        Args:
            tapd_type: 单据类型，'story' 或 'bug'

        Returns:
            核心字段 ID 集合
        """
        if tapd_type == "story":
            return self.STORY_CORE_FIELDS
        elif tapd_type == "bug":
            return self.BUG_CORE_FIELDS
        else:
            return set()

    def _map_field_id(self, field_id: str, tapd_type: str) -> str:
        """映射字段 ID

        将缺陷字段 ID 映射为统一的字段 ID

        Args:
            field_id: 原始字段 ID
            tapd_type: 单据类型

        Returns:
            映射后的字段 ID
        """
        if tapd_type == "bug" and field_id in self.BUG_FIELD_ID_MAPPING:
            return self.BUG_FIELD_ID_MAPPING[field_id]
        return field_id

    def perform_request(self, validated_request_data: dict) -> list[dict]:
        bk_biz_id = validated_request_data["bk_biz_id"]
        workspace_id = validated_request_data["workspace_id"]
        tapd_type = validated_request_data["tapd_type"]
        template_id = validated_request_data.get("template_id", 0)

        # 当前仅支持 story 和 bug 单据类型以及 template_id=0（默认模板），不支持自定义模板字段查询，后续再扩展
        if tapd_type not in ("story", "bug"):
            raise serializers.ValidationError(f"不支持的 TAPD 单据类型: {tapd_type}，仅支持 story 和 bug")
        if template_id != 0:
            raise serializers.ValidationError(
                f"当前不支持模板自定义字段查询，请传入 template_id=0（默认模板），当前传入值: {template_id}"
            )

        # 获取 TAPD 字段信息
        if tapd_type == "story":
            fields_info = api.tapd.get_story_fields_info(workspace_id=workspace_id)
        else:  # tapd_type == "bug"
            fields_info = api.tapd.get_bug_fields_info(workspace_id=workspace_id)

        if not fields_info:
            raise serializers.ValidationError(
                f"获取 TAPD 字段信息失败，workspace_id={workspace_id}，tapd_type={tapd_type}，"
                f"请检查 TAPD 项目配置或联系管理员"
            )

        # 获取核心字段集合
        core_fields = self._get_core_fields(tapd_type)

        result = []
        for field_id, detail in fields_info.items():
            # 本期只返回核心字段，下期再完善管理字段功能
            if field_id not in core_fields:
                continue

            mapped_field_id = self._map_field_id(field_id, tapd_type)
            options = self._convert_options(detail["options"])

            result.append(
                {
                    "bk_biz_id": bk_biz_id,
                    "workspace_id": workspace_id,
                    "tapd_type": tapd_type,
                    "template_id": template_id,
                    "field_id": mapped_field_id,
                    "field_name": detail.get("label", field_id),
                    "field_type": detail["html_type"],
                    "options": options,
                    "is_core_field": True,
                    "is_selected": True,
                    "is_required": True,
                }
            )

        return result


class SearchTAPDItemsResource(Resource):
    """查询 TAPD 平台上已有的需求（story）或缺陷（bug）单据列表

    通过 tapd_type 参数指定单据类型，支持按 ID 或标题过滤，支持分页和排序。
    """

    # 字段映射：统一字段名 → TAPD 原始字段名（仅需映射的字段）
    # 查询参数和响应字段共用：查询时 name→title，响应时 title→name
    BUG_FIELD_MAPPING: dict[str, str] = {"name": "title", "owner": "current_owner"}
    # 构建反向映射：TAPD 原始字段名 → 统一字段名
    BUG_FIELD_MAPPING_REVERSE: dict[str, str] = {v: k for k, v in BUG_FIELD_MAPPING.items()}

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        workspace_id = serializers.IntegerField(label="项目ID")
        tapd_type = serializers.ChoiceField(
            label="单据类型",
            choices=["story", "bug"],
            help_text="单据类型：story(需求), bug(缺陷)",
        )
        id = serializers.CharField(
            label="单据ID",
            required=False,
            help_text="支持多ID查询，多个以逗号分隔",
        )
        name = serializers.CharField(
            label="标题",
            required=False,
            help_text="支持模糊匹配",
        )
        limit = serializers.IntegerField(
            label="返回数量限制",
            required=False,
            default=30,
            min_value=1,
            max_value=200,
        )
        page = serializers.IntegerField(
            label="页码",
            required=False,
            default=1,
            min_value=1,
        )
        order = serializers.CharField(
            label="排序规则",
            required=False,
            default="created desc",
            help_text="格式：字段名 ASC 或 字段名 DESC，如：created desc",
        )

        def validate_order(self, value: str) -> str:
            """验证 order 参数格式"""
            # 支持的格式：字段名 ASC 或 字段名 DESC（不区分大小写）
            pattern = r"^[a-zA-Z_][a-zA-Z0-9_]*\s+(ASC|DESC)$"
            if not re.match(pattern, value.strip(), re.IGNORECASE):
                raise serializers.ValidationError(
                    "order 参数格式错误，应为：字段名 ASC 或 字段名 DESC，如：created desc"
                )
            return value.strip()

        fields = serializers.CharField(
            label="返回字段",
            required=False,
            default="id,name,status,created,priority_label",
            help_text="设置返回的字段，多个字段间以逗号隔开。bk_biz_id、workspace_id、tapd_type 固定返回，无需指定。",
        )

    @classmethod
    def _query_tapd_items(
        cls,
        tapd_type: str,
        workspace_id: int,
        limit: int,
        page: int,
        order: str,
        fields: str,
        id: str = "",
        name: str = "",
    ) -> list[dict]:
        """调用 TAPD API 查询单据列表

        Args:
            tapd_type: 单据类型，story 或 bug
            workspace_id: TAPD 项目 ID
            id: 单据 ID，支持逗号分隔多 ID
            name: 标题模糊匹配
            limit: 返回数量限制
            page: 页码
            order: 排序规则
            fields: 返回字段列表

        Returns:
            TAPD 数据列表
        """
        # 处理 fields 参数：将统一字段名映射为 TAPD 原始字段名
        params = {}
        if fields:
            field_list = [f.strip() for f in fields.split(",")]
            if tapd_type == "bug":
                field_list = [cls.BUG_FIELD_MAPPING.get(f, f) for f in field_list]
            params["fields"] = ",".join(field_list)

        params.update(
            {
                "workspace_id": workspace_id,
                "limit": limit,
                "page": page,
                "order": order,
            }
        )
        if id:
            params["id"] = id
        if name:
            params["name"] = name

        if tapd_type == "bug":
            # 查询参数字段重命名（name → title，owner → current_owner）
            params = {cls.BUG_FIELD_MAPPING.get(k, k): v for k, v in params.items()}
            tapd_data = api.tapd.get_bugs(**params)
            field_mapping = cls.BUG_FIELD_MAPPING_REVERSE
        else:
            tapd_data = api.tapd.get_stories(**params)
            field_mapping = {}

        # 解包外层类型 key：{"Story": {...}} → {...}
        # 响应字段重命名（bug 类型：title → name）
        wrapper_key = tapd_type.capitalize()
        results = []
        for tapd in tapd_data:
            item = tapd[wrapper_key]
            if field_mapping:
                item = {field_mapping.get(k, k): v for k, v in item.items()}
            results.append(item)

        # 补充 status_display_name：根据字段元数据的 options 映射状态值
        if any(item.get("status") for item in results):
            try:
                if tapd_type == "bug":
                    fields_info = api.tapd.get_bug_fields_info(workspace_id=workspace_id)
                else:
                    fields_info = api.tapd.get_story_fields_info(workspace_id=workspace_id)
                status_options = (fields_info or {}).get("status", {}).get("options", {})
                for item in results:
                    status = item.get("status")
                    if not status:
                        continue
                    item["status_display_name"] = status_options.get(status, status)
            except Exception:
                logger.warning(
                    "Failed to get status options for tapd_type=%s, workspace_id=%s",
                    tapd_type,
                    workspace_id,
                    exc_info=True,
                )
                for item in results:
                    status = item.get("status")
                    if status:
                        item["status_display_name"] = status

        return results

    def perform_request(self, validated_request_data: dict) -> list[dict]:
        bk_biz_id = validated_request_data["bk_biz_id"]
        workspace_id = validated_request_data["workspace_id"]
        tapd_type = validated_request_data["tapd_type"]

        tapd_items = self._query_tapd_items(
            tapd_type=tapd_type,
            workspace_id=workspace_id,
            id=validated_request_data.get("id", ""),
            name=validated_request_data.get("name", ""),
            limit=validated_request_data["limit"],
            page=validated_request_data["page"],
            order=validated_request_data["order"],
            fields=validated_request_data["fields"],
        )

        for item in tapd_items:
            item["bk_biz_id"] = bk_biz_id
            item["workspace_id"] = str(workspace_id)
            item["tapd_type"] = tapd_type

        return tapd_items


class CreateTapdResource(Resource):
    """创建TAPD单据接口
    支持两种单据类型：
    1. story - 需求单据
    2. bug - 缺陷单据
    """

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        issue_id = IssueIDField(label="Issue ID")

        tapd_type = serializers.ChoiceField(
            label="TAPD单据类型",
            choices=["story", "bug"],
            help_text="单据类型：story(需求), bug(缺陷)",
        )
        workspace_id = serializers.IntegerField(label="项目ID")
        name = serializers.CharField(label="单据标题")
        description = serializers.CharField(label="详细描述")
        owner = serializers.CharField(label="单据处理人", help_text="支持多成员，如：aaa;bbb;")
        priority_label = serializers.CharField(label="优先级")
        iteration_id = serializers.CharField(label="迭代ID")
        te = serializers.CharField(label="测试人员", required=False)
        sync_status = serializers.BooleanField(
            label="同步单据状态",
            help_text="勾选后，TAPD单据完成时自动同步状态到Issue",
        )

        def validate(self, attrs):
            # 创建bug单据时te字段必填
            if attrs.get("tapd_type") == "bug" and not attrs.get("te"):
                raise serializers.ValidationError("The te field is required when tapd_type is bug")
            return attrs

    @staticmethod
    def _read_activities(issue_id: str) -> list:
        """读取当前 Issue 全部活动日志（按时间降序）

        Args:
            issue_id: Issue ID

        Returns:
            活动日志列表，每项包含 bk_biz_id、activity_id、activity_type、
            operator、from_value、to_value、content、time 字段。
            查询失败时返回空列表。
        """
        try:
            search = (
                IssueActivityDocument.search(all_indices=True)
                .filter("term", issue_id=issue_id)
                .sort("-time")
                .extra(size=500)
            )
            hits = search.execute().hits
            return [
                {
                    "bk_biz_id": hit.bk_biz_id,
                    "activity_id": hit.meta.id,
                    "activity_type": hit.activity_type,
                    "operator": hit.operator or "",
                    "from_value": hit.from_value,
                    "to_value": hit.to_value,
                    "content": hit.content,
                    "time": int(hit.time) if hit.time else 0,
                }
                for hit in hits
            ]
        except Exception:
            logger.exception("Failed to read activities, issue_id=%s", issue_id)
            return []

    @staticmethod
    def _create_tapd(
        tapd_type: str,
        workspace_id: int,
        name: str,
        description: str,
        owner: str,
        priority_label: str,
        iteration_id: str,
        te: str = "",
    ) -> dict:
        """调用 TAPD API 创建单据并返回统一结构的单据信息

        Args:
            tapd_type: 单据类型，story 或 bug
            workspace_id: TAPD 项目 ID
            name: 单据标题
            description: 详细描述
            owner: 处理人
            priority_label: 优先级
            iteration_id: 迭代 ID
            te: 测试人员（bug 类型必填）

        Returns:
            统一结构的单据信息 dict，包含 tapd_id、tapd_type、name、
            description、owner、priority_label、iteration_id 等字段。
            bug 类型额外包含 te 字段。
        """
        if tapd_type == "story":
            params = {
                "workspace_id": workspace_id,
                "name": name,
                "description": description,
                "owner": owner,
                "priority_label": priority_label,
                "iteration_id": iteration_id,
            }
            params = {k: v for k, v in params.items() if v is not None}
            rs = api.tapd.add_story(**params)["Story"]
            return {
                "tapd_id": str(rs["id"]),
                "tapd_type": tapd_type,
                "name": rs["name"],
                "description": rs["description"],
                "owner": rs["owner"],
                "priority_label": rs["priority_label"],
                "iteration_id": rs["iteration_id"],
            }
        else:
            params = {
                "workspace_id": workspace_id,
                "title": name,
                "description": description,
                "current_owner": owner,
                "priority_label": priority_label,
                "iteration_id": iteration_id,
                "te": te,
            }
            params = {k: v for k, v in params.items() if v is not None}
            rs = api.tapd.add_bug(**params)["Bug"]
            return {
                "tapd_id": str(rs["id"]),
                "tapd_type": tapd_type,
                "name": rs["title"],
                "description": rs["description"],
                "owner": rs["current_owner"],
                "priority_label": rs["priority_label"],
                "iteration_id": rs["iteration_id"],
                "te": rs["te"],
            }

    @staticmethod
    def _save_relation(tapd_info: dict) -> None:
        """保存 Issue 与 TAPD 单据的关联关系

        如果相同 bk_biz_id + workspace_id + issue_id + tapd_id 的关联记录已存在，则修改。

        Args:
            tapd_info: TAPD 单据信息字典，必须包含以下字段：
                - tapd_id: TAPD 单据 ID（用于关联查询）
                - tapd_type: 单据类型（story/bug）
                - name: 单据标题
                - bk_biz_id: 业务 ID
                - issue_id: Issue ID
                - workspace_id: TAPD 项目 ID
                - sync_status: 是否同步状态
        """
        tapd_id = tapd_info["tapd_id"]
        obj, created = IssueTapdRelation.objects.update_or_create(
            bk_biz_id=tapd_info["bk_biz_id"],
            issue_id=tapd_info["issue_id"],
            workspace_id=tapd_info["workspace_id"],
            tapd_id=tapd_id,
            defaults={
                "tapd_type": tapd_info["tapd_type"],
                "tapd_title": tapd_info["name"],
                "link_mode": "create",
                "sync_status": tapd_info["sync_status"],
            },
        )
        if not created:
            logger.info(
                "IssueTapdRelation already exists, issue_id=%s, tapd_id=%s, skip creating",
                tapd_info["issue_id"],
                tapd_id,
            )

    def _record_activity(
        self,
        issue_id: str,
        bk_biz_id: int,
        tapd_info: dict,
    ) -> list:
        """记录 TAPD 创建活动日志并合并返回完整活动列表

        写入 ES 失败时重试一次，仍失败则仅记录日志，不将失败的活动拼入返回，
        避免返回无效的 activity_id。

        Args:
            issue_id: Issue ID
            bk_biz_id: 业务 ID
            tapd_info: TAPD 单据信息（序列化为 content）

        Returns:
            完整的活动日志列表（新活动在前，历史在后）
        """
        # 读取历史活动日志（先读后写，避免 ES 延迟）
        existing_activities = self._read_activities(issue_id)

        create_time = int(time.time())
        create_username = get_request_username()
        tapd_content = json.dumps(tapd_info, ensure_ascii=False)

        new_activity = IssueActivityDocument(
            issue_id=issue_id,
            bk_biz_id=bk_biz_id,
            activity_type=IssueActivityType.CREATE_TAPD,
            from_value=None,
            to_value=None,
            operator=create_username,
            content=tapd_content,
            time=create_time,
            create_time=create_time,
        )

        write_succeeded = False
        try:
            IssueActivityDocument.bulk_create([new_activity])
            write_succeeded = True
        except Exception as e:
            logger.warning(
                "IssueActivityDocument create_tapd activity write failed, retrying once, issue_id=%s: %s",
                issue_id,
                e,
            )
            try:
                IssueActivityDocument.bulk_create([new_activity])
                write_succeeded = True
            except Exception as e2:
                logger.error(
                    "IssueActivityDocument create_tapd activity write retry failed, issue_id=%s: %s",
                    issue_id,
                    e2,
                )

        if not write_succeeded:
            return existing_activities

        new_activity_item = {
            "bk_biz_id": new_activity.bk_biz_id,
            "activity_id": new_activity.id,
            "activity_type": new_activity.activity_type,
            "operator": new_activity.operator or "",
            "from_value": new_activity.from_value,
            "to_value": new_activity.to_value,
            "content": new_activity.content,
            "time": new_activity.time,
        }
        return [new_activity_item] + existing_activities

    def perform_request(self, validated_request_data):
        bk_biz_id = validated_request_data["bk_biz_id"]
        issue_id = validated_request_data["issue_id"]

        IssueDocument.get_issue_or_raise(issue_id, bk_biz_id=bk_biz_id)

        # 已被合并冻结的 Issue 禁止创建 TAPD（与状态机操作一致）
        IssueMergeResolver.assert_not_frozen(issue_id)

        tapd_type = validated_request_data["tapd_type"]
        workspace_id = validated_request_data["workspace_id"]
        name = validated_request_data["name"]
        description = validated_request_data["description"]
        owner = validated_request_data["owner"]
        sync_status = validated_request_data["sync_status"]
        priority_label = validated_request_data["priority_label"]
        iteration_id = validated_request_data["iteration_id"]
        te = validated_request_data.get("te", "")

        # Step 1: 调用 TAPD API 创建单据
        tapd_info = self._create_tapd(
            tapd_type=tapd_type,
            workspace_id=workspace_id,
            name=name,
            description=description,
            owner=owner,
            priority_label=priority_label,
            iteration_id=iteration_id,
            te=te,
        )

        # 补充公共字段
        tapd_info.update(
            {
                "bk_biz_id": bk_biz_id,
                "issue_id": issue_id,
                "workspace_id": workspace_id,
                "sync_status": sync_status,
            }
        )

        # Step 2: 保存issue与tapd单据的关联记录
        self._save_relation(tapd_info=tapd_info)

        # Step 3: 记录活动日志并返回完整活动列表
        tapd_info["activities"] = self._record_activity(issue_id=issue_id, bk_biz_id=bk_biz_id, tapd_info=tapd_info)

        return tapd_info


class ListIssueTapdRelationsResource(Resource):
    """
    获取指定 Issue 关联的 TAPD 单据信息
    """

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务 ID")
        issue_id = IssueIDField(label="Issue ID")

    def perform_request(self, validated_request_data: dict) -> list:
        bk_biz_id = validated_request_data["bk_biz_id"]
        issue_id = validated_request_data["issue_id"]

        # 校验 Issue 存在且归属当前业务
        IssueDocument.get_issue_or_raise(issue_id, bk_biz_id=bk_biz_id)

        # 查询关联关系
        relations = IssueTapdRelation.objects.filter(
            bk_biz_id=bk_biz_id,
            issue_id=issue_id,
        ).order_by("-create_time")

        # 构建 results
        results = []
        for obj in relations:
            results.append(
                {
                    "relation_id": obj.id,
                    "bk_biz_id": obj.bk_biz_id,
                    "issue_id": obj.issue_id,
                    "workspace_id": obj.workspace_id,
                    "tapd_id": obj.tapd_id,
                    "tapd_type": obj.tapd_type,
                    "tapd_title": obj.tapd_title,
                    "link_mode": obj.link_mode,
                    "sync_status": obj.sync_status,
                }
            )

        return results


class LinkIssueToTapdResource(Resource):
    """
    将指定 Issue 与一个或多个 TAPD 单据建立关联关系
    """

    class RequestSerializer(serializers.Serializer):
        class TapdItem(serializers.Serializer):
            tapd_id = serializers.CharField(label="TAPD 单据 ID")
            tapd_type = serializers.ChoiceField(label="TAPD 单据类型", choices=["story", "bug"])
            tapd_title = serializers.CharField(label="TAPD 单据标题")

        bk_biz_id = serializers.IntegerField(label="业务 ID")
        issue_id = IssueIDField(label="Issue ID")
        workspace_id = serializers.IntegerField(label="TAPD 项目 ID")
        tapd_items = serializers.ListField(
            label="TAPD 单据列表",
            child=TapdItem(),
            min_length=1,
            max_length=200,
        )
        sync_status = serializers.BooleanField(
            label="是否同步单据状态",
            help_text="勾选后，TAPD单据完成时自动同步状态到Issue",
        )

        def validate(self, attrs):
            seen_tapd_ids = set()
            for item in attrs.get("tapd_items", []):
                tapd_id = item["tapd_id"]
                if tapd_id in seen_tapd_ids:
                    raise serializers.ValidationError(f"duplicate TAPD ID: {tapd_id}")
                seen_tapd_ids.add(tapd_id)
            return attrs

    @staticmethod
    def _validate_workspace_binding(bk_biz_id: int, workspace_id: int) -> None:
        """校验当前业务空间已绑定 TAPD 项目。"""
        space_uid = bk_biz_id_to_space_uid(bk_biz_id)
        tenant_id = space_uid_to_bk_tenant_id(space_uid)
        if not TapdWorkspaceBinding.objects.filter(
            bk_tenant_id=tenant_id,
            space_uid=space_uid,
            tapd_workspace_id=str(workspace_id),
        ).exists():
            raise serializers.ValidationError(f"TAPD 项目 {workspace_id} 未与当前业务关联")

    @staticmethod
    def _validate_tapd_items(workspace_id: int, tapd_items: list[dict]) -> list[dict]:
        """校验 TAPD 单据真实存在且归属于指定项目，并用 TAPD 返回标题覆盖前端传值。"""
        items_by_type: dict[str, dict[str, dict]] = {}
        for item in tapd_items:
            items_by_type.setdefault(item["tapd_type"], {})[str(item["tapd_id"])] = item

        for tapd_type, items_by_id in items_by_type.items():
            expected_ids = list(items_by_id.keys())
            queried_items = SearchTAPDItemsResource._query_tapd_items(
                tapd_type=tapd_type,
                workspace_id=workspace_id,
                id=",".join(expected_ids),
                limit=len(expected_ids),
                page=1,
                order="created desc",
                fields="id,name",
            )
            queried_items_by_id = {str(item.get("id")): item for item in queried_items}
            missing_ids = sorted(set(expected_ids) - set(queried_items_by_id.keys()))
            if missing_ids:
                raise serializers.ValidationError(
                    f"TAPD 单据不存在或不属于项目 {workspace_id}: {', '.join(missing_ids)}"
                )

            for tapd_id, item in items_by_id.items():
                item["tapd_title"] = queried_items_by_id[tapd_id].get("name") or item.get("tapd_title", "")

        return tapd_items

    @staticmethod
    def _bulk_check_existing(
        bk_biz_id: int,
        issue_id: str,
        workspace_id: int,
        tapd_ids: list[str],
    ) -> dict[tuple[int, int, str, str], IssueTapdRelation]:
        """批量查重：返回已关联的记录 {(bk_biz_id, issue_id, workspace_id, tapd_id): IssueTapdRelation}"""
        existing = IssueTapdRelation.objects.filter(
            bk_biz_id=bk_biz_id,
            issue_id=issue_id,
            workspace_id=workspace_id,
            tapd_id__in=tapd_ids,
        )
        return {(obj.bk_biz_id, obj.issue_id, obj.workspace_id, obj.tapd_id): obj for obj in existing}

    @staticmethod
    def _bulk_create_relations(
        bk_biz_id: int,
        issue_id: str,
        workspace_id: int,
        sync_status: bool,
        to_create: list[dict],
    ) -> list[IssueTapdRelation]:
        """批量创建关联记录

        注意：MySQL 下 bulk_create 返回的对象不会填充 PK，因此需要重新查询。
        """
        objs = [
            IssueTapdRelation(
                bk_biz_id=bk_biz_id,
                issue_id=issue_id,
                workspace_id=workspace_id,
                tapd_id=item["tapd_id"],
                tapd_type=item["tapd_type"],
                tapd_title=item.get("tapd_title", ""),
                link_mode="link",
                sync_status=sync_status,
            )
            for item in to_create
        ]
        IssueTapdRelation.objects.bulk_create(objs)
        # MySQL 下 bulk_create 返回的对象不会填充 PK，需要重新查询
        return IssueTapdRelation.objects.filter(
            bk_biz_id=bk_biz_id,
            issue_id=issue_id,
            workspace_id=workspace_id,
            tapd_id__in=[item["tapd_id"] for item in to_create],
        )

    @staticmethod
    def _record_link_activities(
        issue_id: str,
        bk_biz_id: int,
        workspace_id: int,
        items: list[dict],
    ) -> list[dict]:
        """记录关联活动日志并返回完整活动列表

        Args:
            issue_id: Issue ID
            bk_biz_id: 业务 ID
            workspace_id: TAPD 项目 ID
            items: 需要记录活动的关联项列表

        Returns:
            完整的活动日志列表（新活动在前，历史在后）
        """
        # 读取历史活动日志
        try:
            search = (
                IssueActivityDocument.search(all_indices=True)
                .filter("term", issue_id=issue_id)
                .sort("-time")
                .extra(size=500)
            )
            existing_activities = [
                {
                    "bk_biz_id": hit.bk_biz_id,
                    "activity_id": hit.meta.id,
                    "activity_type": hit.activity_type,
                    "operator": hit.operator or "",
                    "from_value": getattr(hit, "from_value", None) or None,
                    "to_value": getattr(hit, "to_value", None) or None,
                    "content": getattr(hit, "content", None) or None,
                    "time": int(hit.time) if hit.time else 0,
                }
                for hit in search.execute().hits
            ]
        except Exception:
            logger.exception("Failed to read activities, issue_id=%s", issue_id)
            existing_activities = []

        if not items:
            return existing_activities

        # 批量写入活动日志
        create_time = int(time.time())
        create_username = get_request_username()
        new_activities = []
        for item in items:
            tapd_content = json.dumps(
                {
                    "tapd_id": item["tapd_id"],
                    "tapd_type": item["tapd_type"],
                    "tapd_title": item.get("tapd_title", ""),
                    "workspace_id": workspace_id,
                },
                ensure_ascii=False,
                sort_keys=True,
            )
            new_activities.append(
                IssueActivityDocument(
                    issue_id=issue_id,
                    bk_biz_id=bk_biz_id,
                    activity_type=IssueActivityType.TAPD_LINK,
                    from_value=None,
                    to_value=str(item["tapd_id"]),
                    operator=create_username,
                    content=tapd_content,
                    time=create_time,
                    create_time=create_time,
                )
            )

        try:
            IssueActivityDocument.bulk_create(new_activities)
        except Exception as e:
            logger.warning(
                "IssueActivityDocument tapd_link activity write failed, retrying once, issue_id=%s: %s",
                issue_id,
                e,
            )
            try:
                IssueActivityDocument.bulk_create(new_activities)
            except Exception as e2:
                logger.error(
                    "IssueActivityDocument tapd_link activity write retry failed, issue_id=%s: %s",
                    issue_id,
                    e2,
                )
                return existing_activities

        # 拼装新活动
        new_activity_items = [
            {
                "bk_biz_id": act.bk_biz_id,
                "activity_id": act.id,
                "activity_type": act.activity_type,
                "operator": act.operator or "",
                "from_value": act.from_value,
                "to_value": act.to_value,
                "content": act.content,
                "time": act.time,
            }
            for act in new_activities
        ]
        return new_activity_items + existing_activities

    def perform_request(self, validated_request_data: dict) -> dict:
        bk_biz_id = validated_request_data["bk_biz_id"]
        issue_id = validated_request_data["issue_id"]
        workspace_id = validated_request_data["workspace_id"]
        sync_status = validated_request_data["sync_status"]
        tapd_items = validated_request_data["tapd_items"]

        # 校验 Issue 存在且归属当前业务
        IssueDocument.get_issue_or_raise(issue_id, bk_biz_id=bk_biz_id)
        # 已被合并冻结的 Issue 禁止关联 TAPD
        IssueMergeResolver.assert_not_frozen(issue_id)
        # 校验 TAPD 项目已绑定当前业务空间
        self._validate_workspace_binding(bk_biz_id, workspace_id)
        # 校验 TAPD 单据存在且归属于当前项目
        tapd_items = self._validate_tapd_items(workspace_id, tapd_items)

        # 提取 tapd_id 列表用于批量查重
        tapd_ids = [item["tapd_id"] for item in tapd_items]
        # 批量查重：当前 issue 已关联的记录
        existing_map = self._bulk_check_existing(bk_biz_id, issue_id, workspace_id, tapd_ids)
        # 分离需要新建的关联项
        to_create = [
            item for item in tapd_items if (bk_biz_id, issue_id, workspace_id, item["tapd_id"]) not in existing_map
        ]

        # 批量创建关联记录
        created_objs = []
        if to_create:
            created_objs = self._bulk_create_relations(
                bk_biz_id=bk_biz_id,
                issue_id=issue_id,
                workspace_id=workspace_id,
                sync_status=sync_status,
                to_create=to_create,
            )

        # 更新已存在关联的 sync_status
        if existing_map:
            to_update = []
            for _, obj in existing_map.items():
                if obj.sync_status != sync_status:
                    obj.sync_status = sync_status
                    to_update.append(obj)
            if to_update:
                IssueTapdRelation.objects.bulk_update(to_update, ["sync_status"])

        # 构建 results（包含所有关联项，已存在 + 新建）
        results = []
        # 新建的关联项
        for obj in created_objs:
            results.append(
                {
                    "relation_id": obj.id,
                    "bk_biz_id": obj.bk_biz_id,
                    "issue_id": obj.issue_id,
                    "workspace_id": obj.workspace_id,
                    "tapd_id": obj.tapd_id,
                    "tapd_type": obj.tapd_type,
                    "tapd_title": obj.tapd_title,
                    "sync_status": obj.sync_status,
                }
            )
        # 已存在的关联项
        for _, obj in existing_map.items():
            results.append(
                {
                    "relation_id": obj.id,
                    "bk_biz_id": obj.bk_biz_id,
                    "issue_id": obj.issue_id,
                    "workspace_id": obj.workspace_id,
                    "tapd_id": obj.tapd_id,
                    "tapd_type": obj.tapd_type,
                    "tapd_title": obj.tapd_title,
                    "sync_status": obj.sync_status,
                }
            )

        # 记录活动日志
        activities = self._record_link_activities(
            issue_id=issue_id,
            bk_biz_id=bk_biz_id,
            workspace_id=workspace_id,
            items=to_create,
        )

        # 注意：不能直接返回 {"results": ..., "activities": ...} 结构
        # 因为 MonitorJSONRenderer 会自动将 results 提取为 data，其他字段放到 _meta
        return {
            "info": results,
            "activities": activities,
        }


class GetUserWorkspaceResource(Resource):
    """查询当前用户有权限的 TAPD 项目列表（冷启动去关联用）

    端点：POST /fta/issue/tapd/user_workspace/
    Body: { bk_biz_id, success_url, error_url }
    数据源：TAPD 用户态 API（Bearer Token，从 Redis 解密获取）。

    success_url: 成功/失败回调后 302 重定向的前端页面地址（含 #）。
    error_url: 授权失败时重定向的前端错误页面地址（含 #）。
        若未传则回退到 success_url（同一页面，前端根据 URL 参数区分成功/失败）。

    四态判定（以用户级已授权项目为基准全集，项目级×本地为二维标记）：
    - bound      用户级✓ + 项目级✓ + 本地✓
    - importable 用户级✓ + 项目级✓ + 本地✗（静默尝试建 binding，成功转 bound）
    - stale      用户级✓ + 项目级✗ + 本地✓
    - unbound    用户级✓ + 项目级✗ + 本地✗

    注：用户级无权限但本地有 binding 的项目不展示（用户已无权限，不应再操作）。
    """

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="蓝鲸业务ID")
        success_url = serializers.CharField(label="成功回调重定向地址（含#）", max_length=512)
        error_url = serializers.CharField(label="失败回调重定向地址（含#）", max_length=512, required=False)

    def perform_request(self, validated_request_data: dict) -> dict:
        bk_biz_id = validated_request_data["bk_biz_id"]
        success_url = validated_request_data["success_url"]
        # 未传 error_url 时回退到 success_url
        error_url = validated_request_data.get("error_url") or success_url

        # URL 补全：前端可传路径或全 URL，路径自动补 / 前缀和域名
        request = get_request()
        success_url = normalize_redirect_url(success_url, request)
        error_url = normalize_redirect_url(error_url, request)

        space_uid = bk_biz_id_to_space_uid(bk_biz_id)
        tenant_id = space_uid_to_bk_tenant_id(space_uid)
        username = get_request_username()

        # 查本地 binding（用于四态标记的【本地存在】侧）
        local_bindings = {
            str(b["tapd_workspace_id"]): b
            for b in TapdWorkspaceBinding.objects.filter(bk_tenant_id=tenant_id, space_uid=space_uid).values(
                "tapd_workspace_id", "tapd_workspace_name", "create_user"
            )
        }

        token_payload = get_tapd_token(bk_tenant_id=tenant_id, username=username)
        access_token = token_payload.get("access_token", "")

        # 1. 获取用户级已授权 workspace 列表（Bearer Token）
        #    无 token / token 失效 → raise 403 + auth_url 引导重新授权
        #    get_participant_projects 已返回完整详情，无需额外查询
        workspace_details = self._fetch_user_workspaces(
            tenant_id, username, bk_biz_id, success_url, error_url, access_token
        )

        # 3. 五态标记（项目级×本地 二维判定 + tombstone 检查）
        app_granted_ids = self._fetch_app_granted_ids(bk_biz_id)
        # 批量查询 tombstone，避免 N+1（§ 2.8 非功能性需求）
        space_uid = bk_biz_id_to_space_uid(bk_biz_id)
        tombstone_ids = set(
            TapdWorkspaceManualUnbind.objects.filter(bk_tenant_id=tenant_id, space_uid=space_uid).values_list(
                "tapd_workspace_id", flat=True
            )
        )
        items, any_unbound_or_stale = self._mark_bind_status(
            workspace_details, app_granted_ids, local_bindings, bk_biz_id, tenant_id, username, tombstone_ids
        )

        # install_url 仅在存在 unbound 或 stale 时按需构建（涉及签名生成，避免无用开销）
        install_url = ""
        if any_unbound_or_stale:
            request = get_request()
            backend_callback = request.build_absolute_uri(reverse("fta_web:tapd_app_install_callback"))
            install_url = generate_install_url(
                bk_biz_id=bk_biz_id,
                bk_tenant_id=tenant_id,
                space_uid=space_uid,
                initiator=username,
                success_url=success_url,
                error_url=error_url,
                backend_callback=backend_callback,
            )

        return {
            "total": len(items),
            "items": items,
            "install_url": install_url,
            "method": "GET",
        }

    @classmethod
    def _is_tapd_token_invalid_422(cls, error: BKAPIError) -> bool:
        """判断 BKAPIError 是否为 TAPD access_token 无效/过期导致的 422 错误。

        TAPD 返回 HTTP 422 时，APIResource.raise_for_status 先抛 HTTPError → BKAPIError，
        此时 e.data 可能是 response.content 字符串（非 dict），e.message 含 "422"。
        """
        error_code = ""
        if isinstance(error.data, dict):
            error_code = str(error.data.get("code", ""))
        elif isinstance(error.data, str) and "422" in error.data:
            error_code = "422"
        return error_code == "422" or "422" in str(error.message)

    @classmethod
    def _raise_reauth_required(
        cls, bk_biz_id: int, tenant_id: str, username: str, success_url: str, error_url: str
    ) -> None:
        """构造 403 + auth_url 响应，引导前端跳转 TAPD 用户态授权页。
        与 view 层 TAPDAuthPermission 同模式（views.py:126-142）。
        """
        req = get_request()
        oauth_callback = req.build_absolute_uri(reverse("fta_web:tapd_user_oauth_callback"))
        auth_url = generate_auth_url(
            bk_biz_id=bk_biz_id,
            bk_tenant_id=tenant_id,
            initiator=username,
            success_url=success_url,
            error_url=error_url,
            backend_callback=oauth_callback,
        )
        exc = CustomException(
            message="TAPD 用户态授权未生效",
            data={"auth_url": auth_url},
            code=403,
        )
        exc.status_code = 200
        raise exc

    def _fetch_user_workspaces(
        self,
        tenant_id: str,
        username: str,
        bk_biz_id: int,
        success_url: str,
        error_url: str,
        access_token: str,
    ) -> list[dict]:
        """获取用户级已授权的 workspace 列表（Bearer Token）。

        无 token → raise 403；token 失效（422）→ 清理 token + raise 403。
        :return: [{workspace_id, workspace_name, ...}, ...] 列表
        """
        if not access_token:
            self._raise_reauth_required(bk_biz_id, tenant_id, username, success_url, error_url)

        try:
            user_granted_resp = api.tapd.get_participant_projects(access_token=access_token)
        except BKAPIError as e:
            # 422 = access_token 无效/过期，清理失效 token，统一转 403 + auth_url 引导重新授权
            if self._is_tapd_token_invalid_422(e):
                logger.info("TAPD user token invalid (422), clearing token for reauth: %s", e)
                delete_tapd_token(tenant_id=tenant_id, username=username)
                self._raise_reauth_required(bk_biz_id, tenant_id, username, success_url, error_url)
            # 其他 API 错误直接抛出
            raise

        user_granted_list = (
            user_granted_resp.get("list", []) if isinstance(user_granted_resp, dict) else (user_granted_resp or [])
        )
        # 提取 workspace 详情（get_participant_projects 已返回完整信息）
        workspace_details = []
        for ws in user_granted_list:
            ws_inner = ws.get("Workspace", {}) if isinstance(ws, dict) else {}
            ws_id = str(ws_inner.get("id", ""))
            if ws_id:
                workspace_details.append(
                    {
                        "workspace_id": ws_id,
                        "workspace_name": ws_inner.get("name", ws_id),
                        "pretty_name": ws_inner.get("pretty_name", ""),
                        "category": ws_inner.get("category", ""),
                        "status": ws_inner.get("status", ""),
                        "description": ws_inner.get("description", ""),
                        "creator": ws_inner.get("creator", ""),
                        "created": ws_inner.get("created", ""),
                    }
                )
        return workspace_details

    @classmethod
    def _fetch_app_granted_ids(cls, bk_biz_id: int) -> set[str]:
        """获取项目级（应用级，Basic Auth）已授权的 workspace_id 集合。"""
        try:
            app_granted_resp = api.tapd.get_granted_workspaces(bk_biz_id=bk_biz_id)
        except Exception as e:
            logger.warning("GetGrantedWorkspaces failed for B-01: %s", e)
            app_granted_resp = {}

        app_granted_list = (
            app_granted_resp.get("list", []) if isinstance(app_granted_resp, dict) else (app_granted_resp or [])
        )
        app_granted_ids = set()
        for ws in app_granted_list:
            ws_inner = ws.get("OpenOrganizationApp", {}) if isinstance(ws, dict) else {}
            ws_id = str(ws_inner.get("workspace_id", ""))
            if ws_id:
                app_granted_ids.add(ws_id)
        return app_granted_ids

    @classmethod
    def _mark_bind_status(
        cls,
        workspace_details: list[dict],
        app_granted_ids: set[str],
        local_bindings: dict[str, dict],
        bk_biz_id: int,
        tenant_id: str,
        username: str,
        tombstone_ids: set[str],
    ) -> tuple[list[dict], bool]:
        """五态标记：以用户级为基准全集，按 项目级×本地 二维判定。

        新增状态 manually_unbound：当项目是 importable（in_app && !in_local）
        但 tombstone（手动解绑记录）存在时，标记为此状态。

        :param tombstone_ids: 当前业务空间下已手动解绑的 workspace_id 集合（避免 N+1 查询）
        :return: (items, any_unbound_or_stale)
        """
        items = []
        any_unbound_or_stale = False
        # 统一获取 space_uid，供循环内 try_bind_importable 使用（避免重复转换）
        space_uid = bk_biz_id_to_space_uid(bk_biz_id)

        for ws in workspace_details:
            ws_id = ws["workspace_id"]
            workspace_name = ws["workspace_name"]
            in_app = ws_id in app_granted_ids
            in_local = ws_id in local_bindings

            if in_app and in_local:
                status = TapdWorkspaceBindStatus.BOUND
            elif in_app and not in_local:
                # 五态判定：importable 状态增加 tombstone 检查，若存在则标记为 manually_unbound
                # 🔒 约束：batch tombstone 查询已在 loop 外完成（避免 N+1）
                if tombstone_ids and ws_id in tombstone_ids:
                    status = TapdWorkspaceBindStatus.MANUALLY_UNBOUND
                else:
                    status = TapdWorkspaceBindStatus.IMPORTABLE
                    if try_bind_importable(
                        ws_id, bk_biz_id, tenant_id, username, space_uid, tapd_workspace_name=workspace_name
                    ):
                        status = TapdWorkspaceBindStatus.BOUND
            elif not in_app and in_local:
                status = TapdWorkspaceBindStatus.STALE
                any_unbound_or_stale = True
            else:  # not in_app and not in_local
                status = TapdWorkspaceBindStatus.UNBOUND
                any_unbound_or_stale = True

            # 名称优先用本地 binding（可能用户改过名），其次详情 API 返回值
            final_name = local_bindings.get(ws_id, {}).get("tapd_workspace_name") or workspace_name
            items.append({"workspace_id": ws_id, "workspace_name": final_name, "is_bound": status})

        return items, any_unbound_or_stale


class UnbindWorkspaceResource(Resource):
    """解除 TAPD 项目与当前业务的关联

    仅删除本地 TapdWorkspaceBinding，不在 TAPD 侧撤回应用授权。
    解绑前会校验 Issue-TAPD 关联关系：若存在活跃 Issue（待审核/未解决）关联此项目，则阻止解绑。
    端点：POST /fta/issue/tapd/unbind_workspace
    """

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="蓝鲸业务ID", required=True)
        workspace_id = serializers.CharField(label="TAPD项目ID", required=True)

    ACTIVE_RELATION_ES_CHUNK_SIZE = 500
    ACTIVE_RELATION_PREVIEW_LIMIT = 10

    def perform_request(self, validated_request_data: dict) -> dict:
        bk_biz_id: int = validated_request_data["bk_biz_id"]
        workspace_id: str = validated_request_data["workspace_id"]
        space_uid = bk_biz_id_to_space_uid(bk_biz_id)
        tenant_id = space_uid_to_bk_tenant_id(space_uid)

        binding_qs = TapdWorkspaceBinding.objects.filter(
            bk_tenant_id=tenant_id,
            space_uid=space_uid,
            tapd_workspace_id=workspace_id,
        )
        if not binding_qs.exists():
            raise HTTP404Error(
                message=f"TAPD 项目 {workspace_id} 未与当前业务关联",
            )

        # 校验：检查是否存在活跃的 Issue-TAPD 关联关系
        # 仅当 Issue 处于活跃状态（待审核/未解决）时阻止解绑
        # RESOLVED 和 ARCHIVED 视为"过时"，允许解绑
        self._check_active_tapd_relations(bk_biz_id, workspace_id)

        # 写入 tombstone + 删除 binding，放在同一事务中保证一致性（避免 tombstone 已写但 binding 删除失败）
        with transaction.atomic():
            TapdWorkspaceManualUnbind.objects.get_or_create(
                bk_tenant_id=tenant_id,
                space_uid=space_uid,
                tapd_workspace_id=workspace_id,
                defaults={"bk_biz_id": bk_biz_id},
            )
            # 删除 binding（不存在时 delete() 返回 (0, {})）
            deleted_count, _ = binding_qs.delete()
        logger.info(
            "UnbindTapdWorkspace: tombstone created + binding deleted biz=%s ws=%s tenant=%s count=%s",
            bk_biz_id,
            workspace_id,
            tenant_id,
            deleted_count,
        )

        return {"success": True}

    def _check_active_tapd_relations(self, bk_biz_id: int, workspace_id: str) -> None:
        """检查是否存在活跃的 Issue-TAPD 关联关系

        若关联的 Issue 仍处于活跃状态（待审核/未解决），则阻止解绑。
        ES 查询直接在 status 维度过滤 ACTIVE_STATUSES，仅返回活跃 Issue。
        ES 查询失败时 fail-open，记录日志后允许解绑。
        """
        try:
            workspace_id_int = int(workspace_id)
        except (TypeError, ValueError):
            # workspace_id 无法转换为 int，IssueTapdRelation.workspace_id 是 IntegerField，
            # 无法匹配任何记录，直接返回
            return

        relations_qs = IssueTapdRelation.objects.filter(
            bk_biz_id=bk_biz_id,
            workspace_id=workspace_id_int,
        )
        if not relations_qs.exists():
            return

        # 分批查询关联的 Issue，ES 侧直接过滤业务和活跃状态，避免拉取全量再逐条判断。
        issue_ids = list(relations_qs.values_list("issue_id", flat=True).distinct())
        try:
            active_count = 0
            preview_ids: list[str] = []
            for index in range(0, len(issue_ids), self.ACTIVE_RELATION_ES_CHUNK_SIZE):
                chunk_issue_ids = issue_ids[index : index + self.ACTIVE_RELATION_ES_CHUNK_SIZE]
                search_result = (
                    IssueDocument.search(all_indices=True)
                    .filter("terms", **{"_id": chunk_issue_ids})
                    .filter("term", bk_biz_id=bk_biz_id)
                    .filter("terms", status=IssueStatus.ACTIVE_STATUSES)
                    .source(False)
                    .params(
                        size=max(0, self.ACTIVE_RELATION_PREVIEW_LIMIT - len(preview_ids)),
                        track_total_hits=True,
                    )
                    .execute()
                )
                total = getattr(search_result.hits, "total", 0)
                active_count += getattr(total, "value", total) or 0
                if len(preview_ids) < self.ACTIVE_RELATION_PREVIEW_LIMIT:
                    preview_ids.extend(
                        str(hit.meta.id)
                        for hit in search_result.hits
                        if len(preview_ids) < self.ACTIVE_RELATION_PREVIEW_LIMIT
                    )
        except Exception as e:
            # ES 查询失败时 fail-open，记录日志后允许解绑
            logger.warning(
                "UnbindTapdWorkspace: ES query failed, fail-open. biz=%s ws=%s error=%s",
                bk_biz_id,
                workspace_id,
                e,
            )
            return

        if active_count:
            preview = ", ".join(preview_ids)
            raise CustomException(
                f"存在 {active_count} 个活跃的 Issue 关联此 TAPD 项目，"
                f"请先解决或归档这些 Issue 后再解绑。活跃 Issue ID: {preview}"
            )


class RebindWorkspaceResource(Resource):
    """重新关联 TAPD 项目与当前业务

    删除 tombstone 记录后，创建本地 TapdWorkspaceBinding。
    重新获取项目信息（Basic Auth）以填充 workspace_name。
    端点：POST /fta/issue/tapd/rebind_workspace
    """

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="蓝鲸业务ID", required=True)
        workspace_id = serializers.CharField(label="TAPD项目ID", required=True)

    def perform_request(self, validated_request_data: dict) -> dict:
        bk_biz_id = validated_request_data["bk_biz_id"]
        workspace_id = validated_request_data["workspace_id"]
        username = get_request_username()
        space_uid = bk_biz_id_to_space_uid(bk_biz_id)
        tenant_id = space_uid_to_bk_tenant_id(space_uid)

        # 1. 验重：若 binding 已存在，无需重新关联
        try:
            existing = TapdWorkspaceBinding.objects.get(
                bk_tenant_id=tenant_id, space_uid=space_uid, tapd_workspace_id=workspace_id
            )
            # 兜底：清理可能残留的 tombstone（并发/脏数据场景）
            TapdWorkspaceManualUnbind.objects.filter(
                bk_tenant_id=tenant_id, space_uid=space_uid, tapd_workspace_id=workspace_id
            ).delete()
            return {"success": True, "workspace": {"id": workspace_id, "name": existing.tapd_workspace_name}}
        except TapdWorkspaceBinding.DoesNotExist:
            pass

        # 2. 校验用户态 token 存在并可用（重新关联需用户明确授权）
        # 授权失效时返回 403（HTTP 状态码 200），前端按 code=403 自行跳转授权流程，无需 auth_url
        user_token = get_tapd_token(tenant_id, username)
        if not user_token.get("access_token"):
            exc = CustomException(message="TAPD 用户态授权已失效或未授权，请先完成授权", code=403)
            exc.status_code = 200
            raise exc

        # 3. 校验当前用户是否仍有权访问该 workspace（用户态鉴权有效性检查）
        try:
            ws_info = api.tapd.get_workspace_info(
                workspace_id=workspace_id,
                access_token=user_token["access_token"],
            )["Workspace"]
            workspace_name = ws_info.get("name", "")
        except BKAPIError as e:
            if GetUserWorkspaceResource._is_tapd_token_invalid_422(e):
                logger.info("TAPD user token invalid (422) during rebind, clearing token: ws=%s", workspace_id)
                delete_tapd_token(tenant_id=tenant_id, username=username)
                # token 失效，返回 403（HTTP 状态码 200），前端按 code=403 自行跳转授权流程
                exc = CustomException(message="TAPD 用户态授权已失效（422），请重新完成授权", code=403)
                exc.status_code = 200
                raise exc
            raise

        # 4. 校验应用态授权仍然存在，避免绕过 TAPD 应用安装直接恢复本地 binding
        app_granted_ids = GetUserWorkspaceResource._fetch_app_granted_ids(bk_biz_id)
        if workspace_id not in app_granted_ids:
            exc = CustomException(message="TAPD 项目未完成应用授权，请先完成项目关联授权", code=403)
            exc.status_code = 200
            raise exc

        # 5. 删除 tombstone + 创建 binding，事务包裹保证原子性
        with transaction.atomic():
            TapdWorkspaceManualUnbind.objects.filter(
                bk_tenant_id=tenant_id, space_uid=space_uid, tapd_workspace_id=workspace_id
            ).delete()
            binding, _ = TapdWorkspaceBinding.objects.get_or_create(
                bk_tenant_id=tenant_id,
                space_uid=space_uid,
                tapd_workspace_id=workspace_id,
                defaults={
                    "bk_biz_id": bk_biz_id,
                    "tapd_workspace_name": workspace_name,
                    "create_user": username,
                    "update_user": username,
                },
            )

        return {"success": True, "workspace": {"id": workspace_id, "name": binding.tapd_workspace_name}}


class RevokeAuthResource(Resource):
    """撤销 TAPD 用户态授权

    仅清除用户级用户态 token（Redis），不清除 TapdWorkspaceBinding。
    前端重新授权即可恢复。
    端点：POST /fta/issue/tapd/revoke_auth
    """

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="蓝鲸业务ID", required=True)

    def perform_request(self, validated_request_data: dict) -> dict:
        # 1. 获取当前用户和租户
        username = get_request_username()
        tenant_id = bk_biz_id_to_bk_tenant_id(validated_request_data["bk_biz_id"])

        # 2. 删除用户态 token（Redis）
        delete_tapd_token(tenant_id, username)

        logger.info("RevokeTapdUserAuth: token deleted tenant=%s user=%s", tenant_id, username)

        return {"success": True, "message": "授权已撤销"}


@api_view(["GET"])
@csrf_exempt
def tapd_app_install_callback(request):
    """TAPD `open_app_install` 回调 — 应用态授权。

    Query params: code, resource, state（即 signed_state，TAPD 原样透传 authorize 时的 state）
    1. 解析 signed_state → 验签、验过期
    2. 提取 workspace_id → 调 app 级 Basic Auth 获取 name
    3. upsert TapdWorkspaceBinding（create_user = initiator）
    4. 302 重定向前端 success / 失败重定向 error_url
    """
    signed_state = request.query_params.get("state", "")
    if not signed_state:
        # signed_state 缺失时无法获取前端地址，回退到根路径
        return HttpResponseRedirect(request.build_absolute_uri("/"))

    # 1) 解析并验签 signed_state
    try:
        payload = verify_signed_state(signed_state)
    except exceptions.ValidationError as e:
        logger.warning("signed_state verification failed: %s", e.detail)
        return HttpResponseRedirect(request.build_absolute_uri("/"))

    bk_biz_id = payload["bk_biz_id"]
    tenant_id = payload["bk_tenant_id"]
    space_uid = payload["space_uid"]
    initiator = payload["initiator"]
    success_url = payload["success_url"]
    error_url = payload["error_url"]

    # 安全性由 verify_signed_state 保证：HMAC 签名 + 过期时间校验
    # 解码 resource JSON 获取 workspace_id
    resource_json = request.query_params.get("resource", "{}")
    try:
        resource = json.loads(resource_json) if resource_json else {}
    except Exception:
        safe_resource_json = resource_json.replace("\r", "").replace("\n", "")
        logger.warning("invalid resource JSON: %s", safe_resource_json)
        return HttpResponseRedirect(error_url)

    if not isinstance(resource, dict):
        logger.warning("invalid resource JSON object")
        return HttpResponseRedirect(error_url)

    raw_workspace_id = resource.get("workspace_id", "")
    try:
        workspace_id = str(int(raw_workspace_id))
    except (TypeError, ValueError):
        logger.warning("invalid workspace_id: %s", _sanitize_for_log(raw_workspace_id))
        return HttpResponseRedirect(error_url)

    # 2) 获取项目信息（app 级 Basic Auth）
    try:
        info = api.tapd.get_workspace_info(workspace_id=int(workspace_id))
        ws = info.get("Workspace", {})
        ws_name = ws.get("name") or ws.get("pretty_name") or str(workspace_id)
    except BKAPIError:
        logger.exception("get_workspace_info failed: ws=%s", _sanitize_for_log(workspace_id))
        return HttpResponseRedirect(error_url)
    except Exception as e:
        logger.exception(f"get_workspace_info unexpected error: ws=%s,{e}", workspace_id)
        return HttpResponseRedirect(error_url)

    # 3) upsert binding（set_local_username 确保 AbstractRecordModel.save() 审计字段正确）
    set_local_username(initiator)
    TapdWorkspaceBinding.objects.update_or_create(
        bk_tenant_id=tenant_id,
        space_uid=space_uid,
        tapd_workspace_id=workspace_id,
        defaults={
            "bk_biz_id": bk_biz_id,
            "tapd_workspace_name": ws_name,
            "create_user": initiator,
            "update_user": initiator,
        },
    )
    logger.info(
        "TapdWorkspaceBinding upserted: tenant=%s space=%s ws=%s name=%s initiator=%s",
        tenant_id,
        space_uid,
        workspace_id,
        ws_name,
        initiator,
    )

    return HttpResponseRedirect(success_url)


@api_view(["GET"])
@csrf_exempt
def tapd_user_oauth_callback(request):
    """TAPD 用户态 OAuth 回调。

    Query params: code, state（signed_state）, error（用户取消授权时由 TAPD 回传）
    1. state 为自包含 signed_state → 验签、验过期（不依赖 session）
    2. 若携带 error 参数（如 error=access_denied）→ 用户主动取消授权，重定向到 error_url 友好提示
    3. 用 code 换取 access_token（UserOauthTokenResource），redirect_uri 取 payload 中的 backend_callback
    4. 加密 token → 存入 Redis（TTL = expires_in），key = tapd_uat:{tenant}:{user}
    5. 302 重定向前端 success_url
    """
    code = request.query_params.get("code", "")
    state = request.query_params.get("state", "")
    error = request.query_params.get("error", "")

    # 1) 解析并验签 signed_state（自包含 payload，不依赖 session）
    try:
        payload = verify_signed_state(state)
    except exceptions.ValidationError as e:
        logger.warning("signed_state verification failed: %s", e.detail)
        return HttpResponseRedirect(request.build_absolute_uri("/"))

    bk_biz_id = payload["bk_biz_id"]
    tenant_id = payload["bk_tenant_id"]
    username = payload["initiator"]
    success_url = payload.get("success_url", "")
    error_url = payload.get("error_url") or success_url or request.build_absolute_uri("/")

    # 2) 用户主动取消授权：TAPD 重定向回 redirect_uri 并携带 error=access_denied
    #    属正常业务分支，重定向到 error_url 展示友好提示（如"您已取消授权"），不当作系统错误
    if error:
        logger.info(
            "TAPD user oauth canceled by user, bk_biz_id=%s, error=%s, error_description=%s",
            bk_biz_id,
            error,
            request.query_params.get("error_description", "").replace("\r", "").replace("\n", ""),
        )
        return HttpResponseRedirect(error_url)

    # 缺少 code 参数（非取消场景），回退到 error_url
    if not code:
        logger.warning("missing code in TAPD user oauth callback, bk_biz_id=%s", bk_biz_id)
        return HttpResponseRedirect(error_url)

    # 校验失败统一处理：记日志 + 重定向到 error_url
    def _fail(log_msg, *args):
        logger.warning(log_msg, *args)
        return HttpResponseRedirect(error_url)

    # 3) 校验 username + backend_callback
    if not username:
        return _fail("missing initiator in signed_state payload, bk_biz_id=%s", bk_biz_id)

    callback_username = get_request_username()
    if not callback_username or callback_username != username:
        return _fail(
            "TAPD user oauth callback user mismatch, bk_biz_id=%s, initiator=%s, callback_user=%s",
            bk_biz_id,
            username,
            callback_username,
        )

    backend_callback = payload.get("backend_callback", "")
    if not backend_callback:
        return _fail("missing backend_callback in signed_state payload, bk_biz_id=%s", bk_biz_id)

    # 4) code 换 token（Basic Auth，client_id:client_secret）
    # redirect_uri 必须和 authorize 时传给 TAPD 的一致（即 backend_callback）
    try:
        token_resp = api.tapd.user_oauth_token(
            code=code,
            redirect_uri=backend_callback.rstrip("/"),
        )
    except BKAPIError:
        logger.exception("exchange token failed")
        return HttpResponseRedirect(error_url)
    except Exception:
        logger.exception("exchange token unexpected error")
        return HttpResponseRedirect(error_url)

    access_token = token_resp.get("access_token", "")
    expires_in = token_resp.get("expires_in", 7200)
    if not access_token:
        return _fail("empty access_token from TAPD")

    # 5) 存 Redis（AESCipher 加密），key 按 (tenant, username)
    save_tapd_token(
        tenant_id=tenant_id,
        username=username,
        token_data=token_resp,
        expires_in=expires_in,
    )

    # 6) 302 重定向到 success_url（含 # 的前端地址）
    return HttpResponseRedirect(success_url)


# 导出告警跟进与期限提醒 Resource，供 core.drf_resource.resource.issue 自动注册
from fta_web.issue.followup_resources import (  # noqa: E402, F401
    AlertIssuesResource,
    CreateIssueFromAlertResource,
    CreateIssueShieldsResource,
    LinkAlertToIssueResource,
    ListIssueShieldsResource,
    UpdateIssueDeadlineResource,
)
