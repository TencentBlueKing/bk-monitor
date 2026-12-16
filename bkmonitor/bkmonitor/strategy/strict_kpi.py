"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from uuid import uuid4

from constants.aiops import SDKDetectStatus

KPI_STRICT_PLAN_ID = 5
KPI_STRICT_LEGACY_ROUTE_KEY = "kpi_strict_legacy_route"
BKFARA_RESOURCE = "bkfara_resource"
# 已持久化的逻辑路由标记，不能随环境部署名变化。
KPI_BKM = "kpi-bkm"


def is_strict_kpi(type_: str, config: dict) -> bool:
    return type_ == "IntelligentDetect" and config.get("plan_id") == KPI_STRICT_PLAN_ID


def kpi_sdk_control(config: dict, grey_to_bkfara: bool, route: dict) -> dict:
    # 两个后端的严格模型名称不同，部署选择不能改变页面选定的方案。
    if not is_strict_kpi("IntelligentDetect", config):
        return {"service_name": "default"}
    if grey_to_bkfara:
        return {"service_name": "strict", **kpi_resource_control(route)}
    return {"service_name": "strict_mode"}


def clear_stale_strict_model(type_: str, config: dict) -> None:
    if (
        type_ == "IntelligentDetect"
        and not is_strict_kpi(type_, config)
        and config.get("service_name") in ("strict", "strict_mode")
    ):
        config["service_name"] = "default"


def kpi_resource_control(config: dict) -> dict:
    # 策略只能选择已知路由，不能指定上游地址。
    return {BKFARA_RESOURCE: KPI_BKM} if config.get(BKFARA_RESOURCE) == KPI_BKM else {}


def reset_bkm_preparation(route: dict) -> None:
    # Distinguish two preparations for the same deployment but different history scopes.
    route.update(status=SDKDetectStatus.PREPARING, preparation_id=uuid4().hex)


def strict_kpi_access_delay(item: dict) -> int | None:
    """Return the explicit delay for a migrated single-query KPI, including zero."""
    queries = item.get("query_configs", [])
    if len(queries) == 1:
        route = queries[0].get("intelligent_detect") or {}
        if route.get("use_sdk") and (route.get(KPI_STRICT_LEGACY_ROUTE_KEY) or kpi_resource_control(route)):
            return item.get("time_delay", 0)
    return None
