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
    re_path(
        r"^chat/session/(?P<session_code>[^/]+)/pv_files/upload/?$",
        views.SessionPvFileUploadView.as_view(),
        name="session_pv_files_upload",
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
