"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

节点管理处理页跳转地址解析。

站点地址沿用 ``BK_NODEMAN_HOST``（部署时由 ``BK_NODEMAN_SITE_URL`` 注入），升级 V3 时由部署侧改为 V3 站点，
与权限中心升级 V4 时直接替换站点地址的做法一致。V2 与 V3 的页面路由不同，前端不做版本判断，
由后端按 ENABLE_NODEMAN_V3 选择路由并拼出完整地址下发。
"""

from django.conf import settings

# 各版本节点管理的页面路由（hash 路由）。V2 与 V3 路径完全不同，不可互相兜底。
NODEMAN_PAGE_ROUTES = {
    "v2": {
        "agent": "#/agent-manager/status",
        "plugin": "#/plugin-manager/list",
    },
    "v3": {
        "agent": "#/node-manager/agent",
        "plugin": "#/node-manager/plugin",
    },
}


def get_nodeman_page_urls() -> dict[str, str]:
    """节点管理各处理页面的完整地址，key 与 ``NODEMAN_PAGE_ROUTES`` 的页面一致。

    - agent：Agent 状态列表
    - plugin：官方采集器（bkmonitorbeat 等）插件列表

    站点地址为空时返回空串，由前端决定降级行为。
    """
    routes = NODEMAN_PAGE_ROUTES["v3" if settings.ENABLE_NODEMAN_V3 else "v2"]
    site_url = (settings.BK_NODEMAN_HOST or "").strip().rstrip("/")
    return {page: f"{site_url}/{route}" if site_url else "" for page, route in routes.items()}
