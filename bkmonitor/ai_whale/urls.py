"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from django.urls import include, re_path

from core.drf_resource.routers import ResourceRouter
from ai_whale import views

router = ResourceRouter()
router.register_module(views)
urlpatterns = [
    re_path(r"^chat/chat_steer/?$", views.ChatSteerView.as_view(), name="chat_steer"),
    re_path(r"^chat/user_operation/?$", views.UserOperationView.as_view(), name="user_operation"),
    re_path(r"^chat/chat_group/?$", views.ChatGroupView.as_view(), name="chat_group"),
    re_path(r"^chat/agent/access/?$", views.AgentAccessStatusView.as_view(), name="agent_access"),
    re_path(r"^chat/agent/access/status/?$", views.AgentAccessStatusView.as_view(), name="agent_access_status"),
    re_path(r"^chat/agent/access/apply/?$", views.AgentAccessApplyView.as_view(), name="agent_access_apply"),
    re_path(r"^chat/agent/version/?$", views.AgentVersionView.as_view(), name="agent_version"),
    re_path(r"^chat/share/?$", views.ShareSessionCreateView.as_view(), name="share_session_create"),
    re_path(
        r"^chat/share/(?P<share_token>[^/]+)/pv_files/download_url/?$",
        views.ShareSessionPvFileDownloadUrlView.as_view(),
        name="share_session_pv_files_download_url",
    ),
    re_path(
        r"^chat/share/(?P<share_token>[^/]+)/pv_files/content/?$",
        views.ShareSessionPvFileContentView.as_view(),
        name="share_session_pv_files_content",
    ),
    re_path(
        r"^chat/share/(?P<share_token>[^/]+)/?$",
        views.ShareSessionRetrieveView.as_view(),
        name="share_session_retrieve",
    ),
    re_path(r"^chat/flow_agent/start/?$", views.FlowAgentStartView.as_view(), name="flow_agent_start"),
    re_path(r"^chat/flow_agent/stop/?$", views.FlowAgentStopView.as_view(), name="flow_agent_stop"),
    re_path(r"^chat/flow_agent/pause/?$", views.FlowAgentPauseView.as_view(), name="flow_agent_pause"),
    re_path(r"^chat/flow_agent/resume/?$", views.FlowAgentResumeView.as_view(), name="flow_agent_resume"),
    re_path(
        r"^chat/flow_agent/(?P<task_id>[^/]+)/task_info/?$",
        views.FlowAgentTaskInfoView.as_view(),
        name="flow_agent_task_info",
    ),
    re_path(
        r"^chat/flow_agent/(?P<task_id>[^/]+)/task_node_info/(?P<node_id>[^/]+)/?$",
        views.FlowAgentTaskNodeInfoView.as_view(),
        name="flow_agent_task_node_info",
    ),
    re_path(
        r"^chat/flow_agent/(?P<session_code>[^/]+)/node/(?P<node_id>[^/]+)/retry/?$",
        views.FlowAgentNodeRetryView.as_view(),
        name="flow_agent_node_retry",
    ),
    re_path(
        r"^chat/flow_agent/(?P<session_code>[^/]+)/node/(?P<node_id>[^/]+)/skip/?$",
        views.FlowAgentNodeSkipView.as_view(),
        name="flow_agent_node_skip",
    ),
    re_path(
        r"^chat/session/(?P<session_code>[^/]+)/is_resume/?$",
        views.SessionIsResumeView.as_view(),
        name="session_is_resume",
    ),
    re_path(
        r"^chat/session/(?P<session_code>[^/]+)/pv_files/upload/?$",
        views.SessionPvFileUploadView.as_view(),
        name="session_pv_files_upload",
    ),
    re_path(
        r"^chat/session/(?P<session_code>[^/]+)/pv_files/stat/?$",
        views.SessionPvFileStatView.as_view(),
        name="session_pv_files_stat",
    ),
    re_path(
        r"^chat/session/(?P<session_code>[^/]+)/pv_files/preview/?$",
        views.SessionPvFilePreviewView.as_view(),
        name="session_pv_files_preview",
    ),
    re_path(
        r"^chat/session/(?P<session_code>[^/]+)/pv_files/download_url/?$",
        views.SessionPvFileDownloadUrlView.as_view(),
        name="session_pv_files_download_url",
    ),
    re_path(
        r"^chat/session/(?P<session_code>[^/]+)/pv_files/content/?$",
        views.SessionPvFileContentView.as_view(),
        name="session_pv_files_content",
    ),
    re_path(
        r"^chat/session/(?P<session_code>[^/]+)/pv_files/?$",
        views.SessionPvFilesView.as_view(),
        name="session_pv_files",
    ),
    re_path(
        r"^chat/session/(?P<session_code>[^/]+)/upload/(?P<file_name>.+?)/?$",
        views.SessionLegacyUploadView.as_view(),
        name="session_legacy_upload",
    ),
    re_path(r"^chat/", include(router.urls)),
]
