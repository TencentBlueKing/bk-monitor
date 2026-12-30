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

from django.conf import settings
from django.utils.translation import gettext_lazy as _

from apm.models import ProfileDataSource
from apm_web.profile.active_collection.constants import (
    BUILTIN_PROFILE_SERVICE_NAME,
    COLLECTION_MIN_VERSIONS,
    PLUGIN_NAME,
    RUNNING_EXECUTION_WINDOW_MS,
)
from apm_web.profile.constants import NORMAL_SERVICE_MAX_QUERY_SIZE
from apm_web.profile.doris.querier import APIType
from bkm_space.validate import validate_bk_biz_id
from bkmonitor.utils.request import get_request_tenant_id
from bkmonitor.utils.version import compare_versions
from constants.apm import BUILTIN_PROFILING_APP_NAME
from core.drf_resource import api

logger = logging.getLogger("apm")


def is_version_satisfied(version, min_version):
    """版本号为空（未安装）或无法比较都按不满足处理"""
    return bool(version) and compare_versions(version, min_version) == 1


def parse_beat_host(host):
    """节点管理插件检索返回的主机，取出 IP 与 bkmonitorbeat 版本，没有安装时版本为空串"""
    versions = {plugin["name"]: plugin["version"] for plugin in host["plugin_status"]}
    return {
        "bk_host_id": host["bk_host_id"],
        "ip": host.get("inner_ip") or host.get("inner_ipv6") or "",
        "bk_cloud_id": host["bk_cloud_id"],
        "version": (versions.get(PLUGIN_NAME) or "").strip(),
    }


class BeatVersionHandler:
    """提交采集前按采集方式的最低版本校验目标主机的 bkmonitorbeat，低于要求的主机分两类：
    可以自动升级的由后台升级到 ACTIVE_PROFILING_PLUGIN_VERSION 后再采集，其余要用户手动升级。
    节点管理查不到的主机不参与校验"""

    def __init__(self, bk_biz_id, collection_method):
        self.bk_biz_id = bk_biz_id
        self.bk_tenant_id = get_request_tenant_id()
        self.min_version = COLLECTION_MIN_VERSIONS[collection_method]

    def classify(self, bk_host_ids):
        """返回 (可以自动升级的主机 ID, 需要手动升级的主机)"""
        # 节点管理 V3 的升级尚未适配，开关打开的环境不校验也不升级
        if settings.ENABLE_NODEMAN_V3:
            return [], []

        low_hosts = [
            host
            for host in map(parse_beat_host, self._search_hosts(bk_host_ids))
            if not is_version_satisfied(host["version"], self.min_version)
        ]
        if not low_hosts:
            return [], []

        policy_names = self._query_policy_names([host["bk_host_id"] for host in low_hosts])
        # 要升级到的版本本身达不到最低版本，或是无法比较的 latest 时，升级了也不能保证可用
        can_upgrade = is_version_satisfied(settings.ACTIVE_PROFILING_PLUGIN_VERSION, self.min_version)
        upgrade_host_ids, manual_hosts = [], []
        for host in low_hosts:
            if can_upgrade and host["bk_host_id"] not in policy_names:
                upgrade_host_ids.append(host["bk_host_id"])
            else:
                manual_hosts.append({**host, "policy_name": policy_names.get(host["bk_host_id"], "")})
        return upgrade_host_ids, manual_hosts

    def _search_hosts(self, bk_host_ids, conditions=()):
        """只返回本业务的主机：升级以管理员身份执行，不能借提交采集升级其他业务的主机。
        插件检索默认缓存 1 分钟。用户手动升级后会马上重试，自动升级后也可能接着再提交，都要取最新的版本"""
        bk_biz_id = validate_bk_biz_id(self.bk_biz_id)
        hosts = api.node_man.plugin_search.request.refresh(
            bk_tenant_id=self.bk_tenant_id,
            page=1,
            pagesize=len(bk_host_ids),
            conditions=list(conditions),
            bk_host_id=bk_host_ids,
        )["list"]
        return [host for host in hosts if host["bk_biz_id"] == bk_biz_id]

    def _query_policy_names(self, bk_host_ids):
        """返回 {主机 ID: 管控它的部署策略名}。节点管理会忽略对这些主机的一次性升级，判断条件与它一致：
        策略已启用，且主机当前的 bkmonitorbeat 由该策略部署。
        查询失败时按没有策略管控处理，后台按节点管理返回的忽略结果给出原因"""
        policy_names = {}
        try:
            policies = api.node_man.search_deploy_policy(
                bk_tenant_id=self.bk_tenant_id,
                bk_biz_ids=[validate_bk_biz_id(self.bk_biz_id)],
                conditions=[{"key": "plugin_name", "value": PLUGIN_NAME}],
            )["list"]
            for policy in policies:
                if not policy["enable"]:
                    continue
                conditions = [
                    {"key": "source_id", "value": [policy["id"]]},
                    {"key": "plugin_name", "value": [PLUGIN_NAME]},
                ]
                for host in self._search_hosts(bk_host_ids, conditions):
                    policy_names[host["bk_host_id"]] = policy["name"]
        except Exception:  # pylint: disable=broad-except
            logger.exception("[ActiveProfiling] query deploy policy failed, bk_biz_id->[%s]", self.bk_biz_id)
        return policy_names


class BeatUpgradeMixin:
    """提交采集、编辑与启用计划共用。页面在操作前已校验并弹窗，重新采集、MCP 与外部接口等没有弹窗的入口靠这里兜底"""

    @staticmethod
    def _get_plan(bk_biz_id, task_id):
        """计划当前的启停状态与配置，计划不存在时返回 None，由后台报错。
        滚动升级时旧版本后台不识别 task_id，返回的可能是别的计划，所以再核对一次 ID"""
        tasks = api.apm_api.list_active_profiling_tasks(bk_biz_id=bk_biz_id, task_id=task_id, page=1, page_size=1)
        return next((task for task in tasks["data"] if task["task_id"] == task_id), None)

    def _get_upgrade_params(self, bk_biz_id, config):
        """config 为提交的配置或计划当前的配置。有主机要手动升级时拒绝本次操作；
        可以自动升级的主机随请求交给后台，升级完成后再采集"""
        collection_method = config["collection_method"]
        bk_host_ids = [node["bk_host_id"] for node in config["target_config"]["nodes"]]
        try:
            upgrade_host_ids, manual_hosts = BeatVersionHandler(bk_biz_id, collection_method).classify(bk_host_ids)
        except Exception:  # pylint: disable=broad-except
            # 查不到版本时照常下发，立即执行只依赖作业平台，不能因为节点管理异常而无法采集
            logger.exception("[ActiveProfiling] check beat version failed, bk_host_ids->[%s]", bk_host_ids)
            return {}

        if manual_hosts:
            raise ValueError(
                _("以下主机的 bkmonitorbeat 低于该采集方式要求的版本 {}，且无法自动升级，请手动升级后重试：{}").format(
                    COLLECTION_MIN_VERSIONS[collection_method],
                    "、".join(self._describe_manual_host(host) for host in manual_hosts),
                )
            )
        return {"upgrade_host_ids": upgrade_host_ids} if upgrade_host_ids else {}

    @staticmethod
    def _describe_manual_host(host):
        details = [_("当前版本 {}").format(host["version"] or _("未知"))]
        if host["policy_name"]:
            details.append(_("由节点管理部署策略「{}」管控").format(host["policy_name"]))
        return "{}（{}）".format(host["ip"] or host["bk_host_id"], "，".join(details))


class ActiveProfilingResultMixin:
    """查看与导出 Profiling 结果共用：定位键与起止时间由前端从主机执行行传入，取数复用现有 Profiling 检索"""

    def _locate_samples(self, validated_request_data):
        """单次采集的样本按 scheduled_at + bk_host_id 定位，计划任务再匹配 task_id，返回 Profiling 检索的查询参数

        传 pid 时只取该进程的样本：多进程用一次 perf 合并采集，每个样本带 pid 标签。不按 comm 过滤，
        样本的 comm 是线程名，与执行行 processes 里的进程名不是一回事。
        """
        bk_biz_id = validated_request_data["bk_biz_id"]
        filter_labels = {
            "scheduled_at": str(validated_request_data["scheduled_at"]),
            "bk_host_id": str(validated_request_data["bk_host_id"]),
        }
        if "task_id" in validated_request_data:
            filter_labels["task_id"] = str(validated_request_data["task_id"])
        if "pid" in validated_request_data:
            filter_labels["pid"] = str(validated_request_data["pid"])
        # 查询窗取该主机的实际起止，两端各放宽一个运行窗口容忍上报端时钟偏差
        return {
            "bk_biz_id": bk_biz_id,
            "app_name": BUILTIN_PROFILING_APP_NAME,
            "service_name": BUILTIN_PROFILE_SERVICE_NAME,
            "start": validated_request_data["started_at"] - RUNNING_EXECUTION_WINDOW_MS,
            "end": validated_request_data["finished_at"] + RUNNING_EXECUTION_WINDOW_MS,
            "result_table_id": self._get_profile_datasource(bk_biz_id).result_table_id,
            "filter_labels": filter_labels,
        }

    def _convert_samples(self, validated_request_data, converter):
        """按单次采集定位样本，用调用方的转换器转换；没有样本时返回 None"""
        from apm_web.profile.views import ProfileQueryViewSet

        query_params = self._locate_samples(validated_request_data)
        samples = ProfileQueryViewSet.query(
            **query_params,
            sample_type=validated_request_data["data_type"],
            # 多取一行判断是否超限，超限时报错而不是截断
            extra_params={"limit": {"offset": 0, "rows": NORMAL_SERVICE_MAX_QUERY_SIZE + 1}},
        )

        if not samples or not samples.get("list"):
            return None
        if len(samples["list"]) > NORMAL_SERVICE_MAX_QUERY_SIZE:
            raise ValueError(_("该次采集的调用栈超过 {} 条，无法完整查看或导出").format(NORMAL_SERVICE_MAX_QUERY_SIZE))
        converter.convert(
            samples, agg_interval=ProfileQueryViewSet.get_agg_interval(query_params["start"], query_params["end"])
        )
        return converter

    def _query_sample_types(self, validated_request_data):
        """按单次采集定位样本，返回其中出现过的 sample_type，按名称排序"""
        from apm_web.profile.views import ProfileQueryViewSet

        rows = ProfileQueryViewSet.query(
            **self._locate_samples(validated_request_data),
            api_type=APIType.SELECT_COUNT,
            dimension_fields="sample_type",
            extra_params={"metric_fields": "count(*)"},
        ).get("list", [])
        return sorted(rows, key=lambda row: row["sample_type"])

    def _get_profile_datasource(self, bk_biz_id):
        """enable 开通的 Profiling 数据源，bk_data_id 仍为 -1 说明链路没建成"""
        profile_datasource = ProfileDataSource.objects.filter(
            bk_biz_id=bk_biz_id, app_name=BUILTIN_PROFILING_APP_NAME
        ).first()
        if not profile_datasource or profile_datasource.bk_data_id == -1:
            raise ValueError(_("业务未开通主动 Profiling，请先开通"))
        return profile_datasource
