"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from django.conf import settings

from core.drf_resource.contrib.nested_api import KernelAPIResource


class IssueAPIResource(KernelAPIResource):
    """
    Issue API 基类
    """

    TIMEOUT = 300
    base_url = (
        settings.NEW_MONITOR_API_BASE_URL or f"{settings.BK_COMPONENT_API_URL}/api/bk-monitor/{settings.APIGW_STAGE}/"
    )
    module_name = "issue"

    @property
    def label(self):
        return self.__doc__


class AssignResource(IssueAPIResource):
    """指派/改派 Issue 负责人"""

    action = "/app/issue/assign/"
    method = "POST"


class ResolveResource(IssueAPIResource):
    """标记 Issue 为已解决"""

    action = "/app/issue/resolve/"
    method = "POST"


class ReopenResource(IssueAPIResource):
    """重新打开 Issue（已解决 → 未解决）"""

    action = "/app/issue/reopen/"
    method = "POST"


class ArchiveResource(IssueAPIResource):
    """归档 Issue"""

    action = "/app/issue/archive/"
    method = "POST"


class RestoreResource(IssueAPIResource):
    """恢复归档 Issue"""

    action = "/app/issue/restore/"
    method = "POST"


class UpdatePriorityResource(IssueAPIResource):
    """修改 Issue 优先级"""

    action = "/app/issue/update_priority/"
    method = "POST"


class RenameResource(IssueAPIResource):
    """重命名 Issue"""

    action = "/app/issue/rename/"
    method = "POST"


class AddFollowUpResource(IssueAPIResource):
    """向 Issue 添加跟进评论"""

    action = "/app/issue/add_follow_up/"
    method = "POST"


class EditFollowUpResource(IssueAPIResource):
    """编辑 Issue 跟进评论"""

    action = "/app/issue/edit_follow_up/"
    method = "POST"


class MergeResource(IssueAPIResource):
    """合并 Issue：把多个 Issue 收敛到一个主 Issue"""

    action = "/app/issue/merge/"
    method = "POST"


class SplitResource(IssueAPIResource):
    """拆分单个 member Issue 为独立 Issue"""

    action = "/app/issue/split/"
    method = "POST"


class RegenerateTitleResource(IssueAPIResource):
    """批量重跑 Issue LLM 标题（运维显式补偿，最多 5 个，同步）"""

    action = "/app/issue/regenerate_title/"
    method = "POST"


class CreateFromAlertResource(IssueAPIResource):
    """从告警人工新建 Issue"""

    action = "/app/issue/create_from_alert/"
    method = "POST"


class UpdateDeadlineResource(IssueAPIResource):
    """修改 Issue 预期解决时间"""

    action = "/app/issue/update_deadline/"
    method = "POST"


class EvaluateShieldCoverageResource(IssueAPIResource):
    """评估告警在当前业务内的真实屏蔽覆盖状态"""

    action = "/app/issue/evaluate_shield_coverage/"
    method = "POST"
