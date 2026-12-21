"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from django.urls import reverse
from rest_framework import permissions

from bkmonitor.iam import ActionEnum
from bkmonitor.iam.drf import BusinessActionPermission, IAMPermission
from bkmonitor.iam.resource import ResourceEnum
from bkmonitor.utils.tenant import bk_biz_id_to_bk_tenant_id
from core.drf_resource import resource
from core.drf_resource.exceptions import CustomException
from core.drf_resource.viewsets import ResourceRoute, ResourceViewSet
from fta_web.issue.utils.tapd import generate_auth_url, normalize_redirect_url


class SourceAnalysisOptionsViewSet(ResourceViewSet):
    """Issue 源码分析配置所需的只读选项接口。"""

    def get_permissions(self):
        return [BusinessActionPermission([ActionEnum.VIEW_RULE])]

    resource_routes = [
        ResourceRoute("GET", resource.issue.list_source_analysis_bkci_projects, endpoint="bkci_projects"),
        ResourceRoute("GET", resource.issue.list_source_analysis_bkci_repositories, endpoint="bkci_repositories"),
        ResourceRoute("GET", resource.issue.list_source_analysis_agents, endpoint="agents"),
        ResourceRoute("GET", resource.issue.list_source_analysis_skills, endpoint="skills"),
        ResourceRoute("GET", resource.issue.list_source_analysis_knowledge_bases, endpoint="knowledge_bases"),
    ]


class SourceAnalysisConfigViewSet(ResourceViewSet):
    """业务源码分析代码库配置。"""

    def get_permissions(self):
        action = ActionEnum.VIEW_RULE if self.request.method in permissions.SAFE_METHODS else ActionEnum.MANAGE_RULE
        return [BusinessActionPermission([action])]

    resource_routes = [
        ResourceRoute("GET", resource.issue.get_source_analysis_config),
        ResourceRoute("PUT", resource.issue.save_source_analysis_config, endpoint="save"),
    ]


class SourceAnalysisRulesViewSet(ResourceViewSet):
    """业务源码分析规则 CRUD。"""

    def get_permissions(self):
        action = ActionEnum.VIEW_RULE if self.request.method in permissions.SAFE_METHODS else ActionEnum.MANAGE_RULE
        return [BusinessActionPermission([action])]

    resource_routes = [
        ResourceRoute("GET", resource.issue.list_source_analysis_rules),
        ResourceRoute("POST", resource.issue.create_source_analysis_rule),
        ResourceRoute("GET", resource.issue.get_source_analysis_rule, pk_field="rule_id"),
        ResourceRoute("PATCH", resource.issue.update_source_analysis_rule, pk_field="rule_id"),
        ResourceRoute("DELETE", resource.issue.delete_source_analysis_rule, pk_field="rule_id"),
    ]


class IssueViewSet(ResourceViewSet):
    """Issues 功能接口 ViewSet"""

    # 只读接口使用 VIEW_EVENT 权限，写操作使用 MANAGE_EVENT 权限
    READ_ONLY_ENDPOINTS = [
        "issue/search",
        "issue/trend",
        "issue/detail",
        "issue/ai_analysis_overview",
        "issue/source_analysis",
        "issue/activities",
        "issue/history",
        "issue/top_n",
        "issue/export",
        "issue/recent_assignees",
        "issue/merge_sources",
        "issue/alert_enrich",
        "issue/alert_issues",
        "issue/shields",
        "issue/log_content",
        "tapd/workspace",
        "issue/get_tapd_fields",
        "issue/search_tapd_items",
        "issue/tapd_relations",
    ]

    # 允许不传业务 ID 的接口（由业务层自行限制数据范围）
    # 新增支持「无业务 ID」的接口时，只需在此处追加 endpoint 名称即可
    NO_BIZ_REQUIRED_ENDPOINTS = ["issue/search", "issue/top_n", "issue/recent_assignees"]

    # 所有 TAPD 相关接口，均需前置校验 TAPD 用户态授权（Redis tapd_uat:{tenant}:{user}）
    # 新增 TAPD 接口时，只需在此处追加 endpoint 名称即可
    TAPD_ENDPOINTS = [
        "tapd/workspace",
        "tapd/user_workspace",
        "tapd/unbind_workspace",
        "tapd/rebind_workspace",
        # “取消用户态授权”不需要进行tapd权限状态检查
        # "tapd/revoke_auth",
        "issue/get_tapd_fields",
        "issue/search_tapd_items",
        "issue/create_tapd",
        "issue/link_tapd",
        # 此接口没有涉及到tapd 相关接口调用，不用做授权检查
        # "issue/tapd_relations",
    ]

    class IssueBusinessActionPermission(IAMPermission):
        """
        Issue 功能专用业务权限校验。

        Issue 接口的 bk_biz_id 来源有三种情况：
        1. 批量写操作：bk_biz_id 嵌套在请求体的 issues[*].bk_biz_id 中；
        2. 查询接口（issue/search）：bk_biz_id 以列表形式存放在 bk_biz_ids 字段中；
        3. 其他接口（GET 接口等）：bk_biz_id 为顶层单值字段，或由框架从 URL 注入 request.biz_id。

        框架默认的 BusinessActionPermission 只提取顶层 bk_biz_id，
        导致上述情况 1、2 时 request.biz_id 为空，跳过 IAM 校验。

        本类按优先级依次尝试三种来源提取所有唯一 bk_biz_id，
        对每个业务 ID 分别做 IAM 校验，全部通过才放行。
        """

        def has_permission(self, request, view):
            body = request.data or {}
            issues = body.get("issues") if isinstance(body, dict) else None

            if issues:
                # 批量写操作：从 issues[*].bk_biz_id 提取
                biz_ids = {item["bk_biz_id"] for item in issues if isinstance(item, dict) and item.get("bk_biz_id")}
            elif isinstance(body, dict) and body.get("bk_biz_ids"):
                # 查询issue列表接口：bk_biz_ids 为列表
                biz_ids = set(body["bk_biz_ids"])
            else:
                # 其他接口：request.biz_id 由 RequestProvider middleware 在 process_view 阶段注入，
                # 提取来源依次为：URL 路径参数、GET query string（bk_biz_id）、POST 表单（bk_biz_id）、JSON body（bk_biz_id）
                biz_id = getattr(request, "biz_id", None)
                biz_ids = {biz_id} if biz_id else set()

            if not biz_ids:
                # 部分接口允许不传业务 ID（见 NO_BIZ_REQUIRED_ENDPOINTS），此时由业务层自行限制数据范围
                # 其他接口必须携带业务 ID，否则拒绝访问。
                return view.action in getattr(view, "NO_BIZ_REQUIRED_ENDPOINTS", [])

            for biz_id in biz_ids:
                self.resources = [ResourceEnum.BUSINESS.create_instance(str(biz_id))]
                super().has_permission(request, view)  # 无权限时 raise PermissionDeniedError
            return True

    class TAPDAuthPermission(IAMPermission):
        """校验用户是否持有有效 TAPD 用户态 token（Redis tapd_uat:{tenant}:{user}）。

        覆盖所有 TAPD 相关接口（见 TAPD_ENDPOINTS）：
        - 已授权（token 有效）：放行；
        - 未授权：
          * 携带 success_url（当前仅 tapd/user_workspace）→ 返回 403 + auth_url，前端跳转授权页；
          * 其余接口无回调地址参数 → 返回 403 提示未授权，前端自行引导授权。
        """

        def has_permission(self, request, view) -> bool:
            # 非 TAPD 接口不校验
            if getattr(view, "action", "") not in getattr(view, "TAPD_ENDPOINTS", []):
                return True

            body = request.data or {}
            bk_biz_id = body.get("bk_biz_id")
            if not bk_biz_id:
                return True  # 参数不完整，交由后续序列化器校验

            # 检查 Redis tapd_uat:{tenant_id}:{username} 中是否有有效 token
            from fta_web.issue.utils.tapd import get_tapd_token

            bk_tenant_id = bk_biz_id_to_bk_tenant_id(bk_biz_id)
            username = request.user.username
            token_data = get_tapd_token(bk_tenant_id=bk_tenant_id, username=username)
            if token_data and token_data.get("access_token"):
                return True

            # 未授权处理：
            # - tapd/user_workspace 携带 success_url/error_url，可生成完整 auth_url 引导跳转授权页
            # - 其余 TAPD 接口无回调地址参数，返回 403 提示未授权，前端自行引导授权
            success_url = body.get("success_url")
            error_url = body.get("error_url") or success_url
            if success_url:
                # URL 补全：前端可传路径或全 URL，路径自动补 / 前缀和域名
                success_url = normalize_redirect_url(success_url, request)
                error_url = normalize_redirect_url(error_url, request)
                # 构建 OAuth 回调地址（绝对 URL）
                backend_callback = request.build_absolute_uri(reverse("fta_web:tapd_user_oauth_callback"))
                auth_url = generate_auth_url(
                    int(bk_biz_id),
                    bk_tenant_id,
                    initiator=username,
                    success_url=success_url,
                    error_url=error_url,
                    backend_callback=backend_callback,
                )
                exc = CustomException(
                    message="TAPD 用户态授权未生效",
                    data={"auth_url": auth_url},
                    code=403,
                )
            else:
                exc = CustomException(
                    message="TAPD 用户态授权未生效，请先完成授权",
                    data={},
                    code=403,
                )
            # 使用 CustomException（非 DRF PermissionDenied）以保证
            # MonitorJSONRenderer 能输出 {"result":false, "code":403, "data":{...}}
            exc.status_code = 200
            raise exc

    def get_permissions(self):
        # 查询变更记录为只读操作，使用 VIEW_EVENT 权限
        # 为 Issue 创建快捷屏蔽同时校验 MANAGE_EVENT 与 MANAGE_DOWNTIME
        # 其余写操作（指派、解决、改优先级、添加跟进）使用 MANAGE_EVENT 权限
        if self.action in self.READ_ONLY_ENDPOINTS:
            actions = [ActionEnum.VIEW_EVENT]
        elif self.action == "issue/create_shields":
            actions = [ActionEnum.MANAGE_EVENT, ActionEnum.MANAGE_DOWNTIME]
        else:
            actions = [ActionEnum.MANAGE_EVENT]
        base_perm = self.IssueBusinessActionPermission(actions)
        # 所有 TAPD 相关接口需前置校验 TAPD 用户态授权
        if self.action in self.TAPD_ENDPOINTS:
            return [base_perm, self.TAPDAuthPermission(actions=[])]
        return [base_perm]

    resource_routes = [
        # Issue 列表查询
        ResourceRoute("POST", resource.issue.issue_search, endpoint="issue/search"),
        ResourceRoute("POST", resource.issue.issue_trend, endpoint="issue/trend"),
        # Issue TopN 统计
        ResourceRoute("POST", resource.issue.issue_top_n, endpoint="issue/top_n"),
        # Issue 详情（元数据）
        ResourceRoute("GET", resource.issue.issue_detail, endpoint="issue/detail"),
        # AI 分析快览采用通用聚合结构，当前只返回 source_analysis 模块
        ResourceRoute("GET", resource.issue.ai_analysis_overview, endpoint="issue/ai_analysis_overview"),
        # 源码分析最新状态、展示结果与触发操作
        ResourceRoute("GET", resource.issue.source_analysis, endpoint="issue/source_analysis"),
        ResourceRoute("POST", resource.issue.start_source_analysis, endpoint="issue/start_source_analysis"),
        ResourceRoute("POST", resource.issue.retry_source_analysis, endpoint="issue/retry_source_analysis"),
        ResourceRoute("POST", resource.issue.reanalyze_source_analysis, endpoint="issue/reanalyze_source_analysis"),
        # 指派负责人（含改派，支持批量）
        ResourceRoute("POST", resource.issue.assign_issue, endpoint="issue/assign"),
        # 标记为已解决（支持批量）
        ResourceRoute("POST", resource.issue.resolve_issue, endpoint="issue/resolve"),
        # 重新打开已解决 Issue（支持批量）
        ResourceRoute("POST", resource.issue.reopen_issue, endpoint="issue/reopen"),
        # 归档 Issue（实例级，支持批量）
        ResourceRoute("POST", resource.issue.archive_issue, endpoint="issue/archive"),
        # 恢复归档 Issue（实例级，支持批量）
        ResourceRoute("POST", resource.issue.restore_issue, endpoint="issue/restore"),
        # 修改优先级（支持批量）
        ResourceRoute("POST", resource.issue.update_issue_priority, endpoint="issue/update_priority"),
        # 重命名 Issue
        ResourceRoute("POST", resource.issue.rename_issue, endpoint="issue/rename"),
        # 添加跟进信息（支持批量）
        ResourceRoute("POST", resource.issue.add_issue_follow_up, endpoint="issue/add_follow_up"),
        # 编辑跟进评论
        ResourceRoute("POST", resource.issue.edit_issue_follow_up, endpoint="issue/edit_follow_up"),
        # 查询变更记录(活动日志)
        ResourceRoute("GET", resource.issue.list_issue_activities, endpoint="issue/activities"),
        # 查询历史 Issue（同策略下已解决的历史 Issue 列表）
        ResourceRoute("GET", resource.issue.list_issue_history, endpoint="issue/history"),
        # 导出 Issue 列表
        ResourceRoute("POST", resource.issue.export_issue, endpoint="issue/export"),
        # 最近使用负责人（基于 ES 聚合）
        ResourceRoute("POST", resource.issue.list_recent_assignees, endpoint="issue/recent_assignees"),
        # 合并 Issue（独立映射层）
        ResourceRoute("POST", resource.issue.merge_issue, endpoint="issue/merge"),
        # 拆分 Issue
        ResourceRoute("POST", resource.issue.split_issue, endpoint="issue/split"),
        # 列主 Issue 的合并来源（active + split 历史）
        ResourceRoute("GET", resource.issue.list_merge_sources, endpoint="issue/merge_sources"),
        # alert.issue_id → 主 Issue 展示信息 enrich（前端按需调用，模块解耦）
        ResourceRoute("POST", resource.issue.alert_issue_enrich, endpoint="issue/alert_enrich"),
        # 告警跟进与 Issue 跟踪（FR-1 / FR-3 / FR-4 / FR-5）
        ResourceRoute("GET", resource.issue.alert_issues, endpoint="issue/alert_issues"),
        ResourceRoute("POST", resource.issue.create_issue_from_alert, endpoint="issue/create_from_alert"),
        ResourceRoute("POST", resource.issue.link_alert_to_issue, endpoint="issue/link_alert"),
        ResourceRoute("POST", resource.issue.update_issue_deadline, endpoint="issue/update_deadline"),
        ResourceRoute("POST", resource.issue.create_issue_shields, endpoint="issue/create_shields"),
        ResourceRoute("GET", resource.issue.list_issue_shields, endpoint="issue/shields"),
        # 批量查询 Issue 关联日志内容（针对日志类别告警）
        ResourceRoute("POST", resource.issue.issue_log_content, endpoint="issue/log_content"),
        # 获取已授权的tapd项目列表
        ResourceRoute("POST", resource.issue.list_tapd_workspace, endpoint="tapd/workspace"),
        # 查询当前用户可见的 TAPD 项目列表（含 install_url）
        ResourceRoute("POST", resource.issue.get_user_workspace, endpoint="tapd/user_workspace"),
        # 解绑 TAPD 项目（删除本地 binding + 写入 tombstone）
        ResourceRoute("POST", resource.issue.unbind_workspace, endpoint="tapd/unbind_workspace"),
        # 重新关联 TAPD 项目（删除 tombstone + 恢复 binding）
        ResourceRoute("POST", resource.issue.rebind_workspace, endpoint="tapd/rebind_workspace"),
        # 撤销 TAPD 用户态授权（仅清除 token，保留 binding）
        ResourceRoute("POST", resource.issue.revoke_auth, endpoint="tapd/revoke_auth"),
        # 获取 TAPD 单据的字段
        ResourceRoute("POST", resource.issue.get_tapd_fields, endpoint="issue/get_tapd_fields"),
        # 查询已有TAPD单据
        ResourceRoute("POST", resource.issue.search_tapd_items, endpoint="issue/search_tapd_items"),
        # 创建TAPD单据
        ResourceRoute("POST", resource.issue.create_tapd, endpoint="issue/create_tapd"),
        # 指定 Issue 关联指定 TAPD 单据
        ResourceRoute("POST", resource.issue.link_issue_to_tapd, endpoint="issue/link_tapd"),
        # 获取指定Issue关联的TAPD单据信息
        ResourceRoute("POST", resource.issue.list_issue_tapd_relations, endpoint="issue/tapd_relations"),
    ]
