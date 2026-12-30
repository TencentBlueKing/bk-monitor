"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import base64
import json
import logging
import os

from django.conf import settings
from django.utils.translation import gettext_lazy as _

from apm.models import ProfileDataSource
from apm_web.profile.active_collection.constants import (
    BKMONITORBEAT_RELATIVE_PATH,
    COLLECTION_MIN_VERSIONS,
    ERROR_TYPE_CONFIG_INVALID,
    ERROR_TYPE_DISPATCH_FAILED,
    EXECUTION_DETAIL_HOST_COLUMNS,
    EXECUTION_LIST_TASK_COLUMNS,
    HOST_QUERY_COLUMNS,
    META_CONFIG,
    PLUGIN_NAME,
    PREVIEW_MIN_VERSION,
    PROCESS_MATCH_SCRIPT,
    PROCESS_MATCH_UNSUPPORTED_OUTPUT,
    PROCESS_PREVIEW_COLUMNS,
    PROCESS_PREVIEW_MAX_HOSTS,
    TASK_LIST_COLUMNS,
    TASK_STATUS_BY_ENABLED,
)
from apm_web.profile.active_collection.handlers import (
    ActiveProfilingResultMixin,
    BeatUpgradeMixin,
    BeatVersionHandler,
    is_version_satisfied,
    parse_beat_host,
)
from apm_web.profile.active_collection.serializers import (
    EnableRequestSerializer,
    EventListRequestSerializer,
    ExecutionCancelRequestSerializer,
    ExecutionRenameRequestSerializer,
    ExecutionDetailRequestSerializer,
    MetaConfigRequestSerializer,
    PluginVersionCheckRequestSerializer,
    ProcessPreviewRequestSerializer,
    ResultDataTypesRequestSerializer,
    ResultExportRequestSerializer,
    ResultQueryRequestSerializer,
    TaskDeleteRequestSerializer,
    TaskEditRequestSerializer,
    TaskListRequestSerializer,
    TaskSubmitRequestSerializer,
    TaskSwitchRequestSerializer,
    TopKRequestSerializer,
)
from apm_web.profile.constants import DEFAULT_EXPORT_FORMAT, CallGraphResponseDataMode
from apm_web.profile.diagrams import get_diagrammer
from apm_web.profile.diagrams.tree_converter import TreeConverter
from apm_web.profile.doris.converter import DorisProfileConverter
from apm_web.profile.resources import QueryServicesDetailResource
from apm_web.tasks import check_active_profiling_lag
from bkmonitor.utils.nodeman import host_queries
from bkmonitor.utils.request import get_request_tenant_id
from constants.apm import BUILTIN_PROFILING_APP_NAME
from core.drf_resource import Resource, api, resource

logger = logging.getLogger("apm")


class ActiveProfilingMetaConfigResource(Resource):
    """获取表单默认值、请求枚举，以及当前业务是否已开通"""

    RequestSerializer = MetaConfigRequestSerializer

    def perform_request(self, validated_request_data):
        bk_biz_id = validated_request_data["bk_biz_id"]
        enabled = self._is_enabled(bk_biz_id)
        if enabled:
            self._check_lag_async(bk_biz_id)
        return {**META_CONFIG, "enabled": enabled}

    @staticmethod
    def _check_lag_async(bk_biz_id):
        """页面打开时异步判定预计算是否落后，列表查询直接读结论；页面依赖本接口打开，不等判定结果，投递失败也不影响。
        租户随任务一起传，worker 里没有请求上下文"""
        try:
            check_active_profiling_lag.delay(bk_biz_id, get_request_tenant_id())
        except Exception:  # pylint: disable=broad-except
            logger.exception("[ActiveProfiling] trigger precalculate lag check failed, bk_biz_id->[%s]", bk_biz_id)

    @staticmethod
    def _is_enabled(bk_biz_id):
        """内置 Profiling 数据源已有 DataID 即视为已开通，事件分组由 enable 一起创建"""
        profile = ProfileDataSource.objects.filter(bk_biz_id=bk_biz_id, app_name=BUILTIN_PROFILING_APP_NAME).first()
        return profile is not None and profile.bk_data_id != -1


class EnableActiveCollectionResource(Resource):
    """按业务幂等创建 Event DataID、Profiling DataID 及存储资源，由后台 apm 完成"""

    RequestSerializer = EnableRequestSerializer

    def perform_request(self, validated_request_data):
        api.apm_api.enable_active_profiling(bk_biz_id=validated_request_data["bk_biz_id"])


class PreviewProcessesResource(Resource):
    """预览命令行匹配进程"""

    RequestSerializer = ProcessPreviewRequestSerializer

    def perform_request(self, validated_request_data):
        nodes = validated_request_data["target_config"]["nodes"]
        if len(nodes) > PROCESS_PREVIEW_MAX_HOSTS:
            raise ValueError(_("预览主机数不能超过 {} 台").format(PROCESS_PREVIEW_MAX_HOSTS))

        beat_path = os.path.join(settings.LINUX_GSE_AGENT_PATH, BKMONITORBEAT_RELATIVE_PATH)
        task_result = resource.commons.fast_execute_script(
            bk_biz_id=validated_request_data["bk_biz_id"],
            host_list=[{"bk_host_id": node["bk_host_id"]} for node in nodes],
            script_content=PROCESS_MATCH_SCRIPT.format(beat_path=beat_path),
            script_param=self._build_selector_param(validated_request_data["process_selector"]),
            account_alias=settings.LINUX_JOB_EXECUTE_ACCOUNT,
        )
        return {
            "columns": PROCESS_PREVIEW_COLUMNS,
            "data": self._matched_processes(task_result["success"]) + self._failed_hosts(task_result["failed"]),
        }

    def _build_selector_param(self, process_selector):
        """选择器展开 config 后以 base64 传给脚本，base64 字符集不含 shell 元字符"""
        payload = json.dumps({"process_selector": {"type": process_selector["type"], **process_selector["config"]}})
        return base64.b64encode(payload.encode("utf-8")).decode("utf-8")

    def _matched_processes(self, success_hosts):
        """退出码为 0 时 stdout 是单个 JSON 对象；匹配不到进程的主机也返回一行，只有 bk_host_id 与 ip"""
        rows = []
        for host in success_hosts:
            processes = json.loads(host["log_content"])["processes"]
            if not processes:
                rows.append({"bk_host_id": host["bk_host_id"], "ip": host["ip"]})
            rows.extend({"bk_host_id": host["bk_host_id"], "ip": host["ip"], **process} for process in processes)
        return rows

    def _failed_hosts(self, failed_hosts):
        return [
            {"bk_host_id": host["bk_host_id"], "ip": host["ip"], **self._parse_failure(host)} for host in failed_hosts
        ]

    @staticmethod
    def _parse_failure(host):
        """退出码非 0 时 bkmonitorbeat 的 stdout 是带 error_type 的 JSON，作业平台把它放进 errmsg；
        旧版采集端输出的是错误文本，按配置不被支持归类，其中没有预览命令的版本输出的是参数用法，换成版本提示。
        退出码为 0 说明作业平台没有执行成功"""
        if not host["exit_code"]:
            return {"error_type": ERROR_TYPE_DISPATCH_FAILED, "err_msg": host["errmsg"]}
        try:
            failure = json.loads(host["errmsg"])
        except ValueError:
            err_msg = host["errmsg"]
            if PROCESS_MATCH_UNSUPPORTED_OUTPUT in err_msg:
                err_msg = _("采集器版本低于 {}，暂时无法预览进程").format(PREVIEW_MIN_VERSION)
            return {"error_type": ERROR_TYPE_CONFIG_INVALID, "err_msg": err_msg}
        return {"error_type": failure["error_type"], "err_msg": failure["message"]}


class CheckPluginVersionResource(Resource):
    """校验目标主机的 bkmonitorbeat 版本，plugin_version、invalid_host 与采集配置的 check_plugin_version 一致，
    节点管理查不到的主机不参与校验。分两个时机：
    - 选择目标主机时不传 collection_method：列出低于进程预览最低版本的主机，只提示不拦截；
    - 点击提交时传 collection_method：按该采集方式的最低版本校验，可以自动升级的主机不列出，
      只列出要用户手动升级的，明细见 manual_upgrade_hosts，这些主机不处理时提交会被拒绝。
    校验结论用 is_valid 而不是 result：Trace 的响应钩子把 Resource 返回值里的 result 当作请求成败，
    版本不满足会被记成请求异常"""

    RequestSerializer = PluginVersionCheckRequestSerializer

    def perform_request(self, validated_request_data):
        bk_biz_id = validated_request_data["bk_biz_id"]
        bk_host_ids = [node["bk_host_id"] for node in validated_request_data["target_config"]["nodes"]]
        collection_method = validated_request_data.get("collection_method")
        if collection_method:
            __, manual_hosts = BeatVersionHandler(bk_biz_id, collection_method).classify(bk_host_ids)
            return {
                **self._build_result(COLLECTION_MIN_VERSIONS[collection_method], manual_hosts),
                "manual_upgrade_hosts": manual_hosts,
            }

        hosts = host_queries.beat_plugin_status(bk_biz_ids=[bk_biz_id], bk_host_ids=bk_host_ids)
        low_hosts = [
            host
            for host in map(parse_beat_host, hosts)
            if not is_version_satisfied(host["version"], PREVIEW_MIN_VERSION)
        ]
        return self._build_result(PREVIEW_MIN_VERSION, low_hosts)

    @staticmethod
    def _build_result(min_version, invalid_hosts):
        invalid_host = {PLUGIN_NAME: [(host["ip"], host["bk_cloud_id"]) for host in invalid_hosts]}
        return {
            "is_valid": not invalid_hosts,
            "plugin_version": {PLUGIN_NAME: min_version},
            "invalid_host": invalid_host if invalid_hosts else {},
        }


class ListTasksResource(Resource):
    """查询指定时间/周期计划"""

    RequestSerializer = TaskListRequestSerializer

    def perform_request(self, validated_request_data):
        return {
            "columns": TASK_LIST_COLUMNS,
            **api.apm_api.list_active_profiling_tasks(**validated_request_data),
        }


class SubmitTaskResource(BeatUpgradeMixin, Resource):
    """统一提交立即、指定时间或周期采集"""

    RequestSerializer = TaskSubmitRequestSerializer

    def perform_request(self, validated_request_data):
        # 返回 {"task_id": ...}，页面不使用；外部接口靠它精确定位立即执行
        upgrade_params = self._get_upgrade_params(validated_request_data["bk_biz_id"], validated_request_data)
        return api.apm_api.submit_active_profiling_task(**validated_request_data, **upgrade_params)


class EditTaskResource(BeatUpgradeMixin, Resource):
    """编辑计划"""

    RequestSerializer = TaskEditRequestSerializer

    def perform_request(self, validated_request_data):
        bk_biz_id = validated_request_data["bk_biz_id"]
        plan = self._get_plan(bk_biz_id, validated_request_data["task_id"])
        upgrade_params = {}
        # 停用中的计划不会采集，编辑时不校验也不升级，等启用时再处理
        if plan and plan["task_status"] == TASK_STATUS_BY_ENABLED[True]:
            upgrade_params = self._get_upgrade_params(bk_biz_id, validated_request_data)
        api.apm_api.edit_active_profiling_task(**validated_request_data, **upgrade_params)


class DeleteTaskResource(Resource):
    """删除计划"""

    RequestSerializer = TaskDeleteRequestSerializer

    def perform_request(self, validated_request_data):
        api.apm_api.delete_active_profiling_task(**validated_request_data)


class SwitchTaskResource(BeatUpgradeMixin, Resource):
    """启停计划，启用时按计划当前的配置校验并升级 bkmonitorbeat"""

    RequestSerializer = TaskSwitchRequestSerializer

    def perform_request(self, validated_request_data):
        upgrade_params = {}
        if validated_request_data["enabled"]:
            bk_biz_id = validated_request_data["bk_biz_id"]
            plan = self._get_plan(bk_biz_id, validated_request_data["task_id"])
            if plan:
                upgrade_params = self._get_upgrade_params(bk_biz_id, plan)
        api.apm_api.switch_active_profiling_task(**validated_request_data, **upgrade_params)


def _paged_rows(result):
    """两个列表返回本页的行与筛选后的总行数，total 为 None 表示总数未知；
    API 模块还没升级时返回的是行列表，按总数未知处理"""
    if isinstance(result, list):
        return {"data": result, "total": None}
    return {"data": result["data"], "total": result["total"]}


class QueryHostsResource(Resource):
    """查询已采数据主机"""

    RequestSerializer = EventListRequestSerializer

    def perform_request(self, validated_request_data):
        return {
            "columns": HOST_QUERY_COLUMNS,
            **_paged_rows(api.apm_api.query_active_profiling_hosts(**validated_request_data)),
        }


class ListExecutionsResource(Resource):
    """查询任务历史列表：按执行汇总全部主机，一次执行一行"""

    RequestSerializer = EventListRequestSerializer

    def perform_request(self, validated_request_data):
        return {
            "task_columns": EXECUTION_LIST_TASK_COLUMNS,
            **_paged_rows(api.apm_api.list_active_profiling_executions(**validated_request_data)),
        }


class QueryTopKResource(Resource):
    """查询两个列表搜索框的候选值"""

    RequestSerializer = TopKRequestSerializer

    def perform_request(self, validated_request_data):
        return api.apm_api.query_active_profiling_top_k(**validated_request_data)


class ExecutionDetailResource(Resource):
    """查询单次执行详情及全部主机"""

    RequestSerializer = ExecutionDetailRequestSerializer

    def perform_request(self, validated_request_data):
        return {
            "host_columns": EXECUTION_DETAIL_HOST_COLUMNS,
            **api.apm_api.query_active_profiling_execution_detail(**validated_request_data),
        }


class CancelExecutionResource(Resource):
    """取消执行：后台逐台主机下发 CLI 取消命令，受理后把主机写为 cancelled"""

    RequestSerializer = ExecutionCancelRequestSerializer

    def perform_request(self, validated_request_data):
        api.apm_api.cancel_active_profiling_execution(**validated_request_data)


class RenameExecutionResource(Resource):
    """修改单次执行的任务名：只改执行行上的任务名快照，计划本身的名字不变，允许重复"""

    RequestSerializer = ExecutionRenameRequestSerializer

    def perform_request(self, validated_request_data):
        api.apm_api.rename_active_profiling_execution(**validated_request_data)


class QueryResultsResource(ActiveProfilingResultMixin, Resource):
    """查看 Profiling 结果：取数、转换与绘图复用现有 Profiling 检索"""

    RequestSerializer = ResultQueryRequestSerializer

    def perform_request(self, validated_request_data):
        tree_converter = self._convert_samples(validated_request_data, TreeConverter())
        if tree_converter is None or tree_converter.empty():
            return {}

        # 与 Profiling 检索的 query/samples 一致，调用图返回渲染好的 SVG
        options = {"sort": "-total", "data_mode": CallGraphResponseDataMode.IMAGE_DATA_MODE}
        result = {}
        for diagram_type in validated_request_data["diagram_types"]:
            result.update(get_diagrammer(diagram_type).draw(tree_converter, **options))
        result.update(tree_converter.get_sample_type())
        return result


class QueryResultDataTypesResource(ActiveProfilingResultMixin, Resource):
    """查询单次采集包含的采样类型：类型筛选与命名复用 Profiling 检索的服务详情"""

    RequestSerializer = ResultDataTypesRequestSerializer

    def perform_request(self, validated_request_data):
        data_types = QueryServicesDetailResource.to_data_types(self._query_sample_types(validated_request_data))
        return {"data_types": [{"key": data_type["key"], "name": data_type["name"]} for data_type in data_types]}


class ExportResultsResource(ActiveProfilingResultMixin, Resource):
    """导出 Profiling 结果：样本查询与 results/query 共用，pprof 打包复用 Profiling 检索导出"""

    RequestSerializer = ResultExportRequestSerializer

    def perform_request(self, validated_request_data):
        from apm_web.profile.views import ProfileQueryViewSet

        # 没有样本时传 None，由检索导出统一报“未查询到有效数据”
        return ProfileQueryViewSet.build_export_response(
            self._convert_samples(validated_request_data, DorisProfileConverter()),
            BUILTIN_PROFILING_APP_NAME,
            validated_request_data["data_type"],
            DEFAULT_EXPORT_FORMAT,
        )
