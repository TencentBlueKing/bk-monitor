"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

KPI_STRICT_PLAN_ID = 5
KPI_STRICT_LEGACY_ROUTE_KEY = "kpi_strict_legacy_route"


def strict_kpi_access_delay(item: dict) -> int | None:
    """Return the explicit delay for a migrated single-query KPI, including zero."""
    queries = item.get("query_configs", [])
    if len(queries) == 1:
        route = queries[0].get("intelligent_detect") or {}
        if route.get("use_sdk") and route.get(KPI_STRICT_LEGACY_ROUTE_KEY):
            return item.get("time_delay", 0)
    return None
