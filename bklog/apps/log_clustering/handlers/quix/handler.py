"""
Tencent is pleased to support the open source community by making BK-LOG 蓝鲸日志平台 available.
Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
BK-LOG 蓝鲸日志平台 is licensed under the MIT License.
License for BK-LOG 蓝鲸日志平台:
--------------------------------------------------------------------
Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
documentation files (the "Software"), to deal in the Software without restriction, including without limitation
the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software,
and to permit persons to whom the Software is furnished to do so, subject to the following conditions:
The above copyright notice and this permission notice shall be included in all copies or substantial
portions of the Software.
THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT
LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN
NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY,
WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE
SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
We undertake not to change the open source license (MIT license) applicable to the current version of
the project delivered to anyone in the future.
"""

from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.api import BkFaraApi

from apps.log_clustering.constants import (
    CLUSTERING_CONFIG_EXCLUDE,
    DEFAULT_CLUSTERING_FIELDS,
    ClusteringOperationStatusEnum,
    ClusteringOperationTypeEnum,
    ClusteringRuntimePhaseEnum,
    RegexRuleTypeEnum,
)
from apps.log_clustering.exceptions import ClusteringConfigHasExistException, QuixClusteringParamsInvalidException
from apps.log_clustering.handlers.dataflow.constants import OnlineTaskTrainingArgs
from apps.log_clustering.handlers.dataflow.dataflow_handler import DataFlowHandler
from apps.log_clustering.handlers.quix.adapter import build_clustering_config
from apps.log_clustering.handlers.quix.cleanup import ClusteringAlertCleaner
from apps.log_clustering.handlers.quix.config import get_quix_config
from apps.log_clustering.handlers.quix.operation import QuixClusteringOperationRunner
from apps.log_clustering.handlers.regex_template import RegexTemplateHandler
from apps.log_clustering.models import ClusteringConfig, LogClusteringOperation, LogClusteringRuntime
from apps.log_databus.constants import STORAGE_CLUSTER_TYPE
from apps.log_databus.models import CollectorConfig
from apps.log_search.models import LogIndexSet, Space
from apps.models import model_to_dict
from apps.utils.log import logger
from bkm_space.utils import space_uid_to_bk_biz_id

# 页面配置；其中模型参数通过现有参数构造方法映射到 BKFara。
BUSINESS_UPDATE_FIELDS = (
    "min_members",
    "predefined_varibles",
    "delimeter",
    "max_log_length",
    "is_case_sensitive",
    "regex_rule_type",
    "regex_template_id",
)

# 停用后再次接入时重置绑定和页面配置。BKFara 按 index_id 只保留一个任务，
# 任务号还在时不能清空，否则对同一个索引集新建任务会返回 409。
# 任务和 Sink 都还在时，再次接入走 reopen，不经过这里。
REACCESS_RESET_FIELDS = {
    "bkfara_task_id": "",
    "generation": None,
    "input_revision": None,
    "control_version": None,
    "kafka_binding": {},
    "active_config": {},
    "candidate_boundary": None,
}

# 开启流程中各步骤对应到现有接入状态的三段展示
ACCESS_STATUS_STEPS = {
    "flow_create": ("create_task", "read_binding"),
    "flow_run": ("enable_clustering", "metadata_set", "register_query_routes", "finish"),
}


class QuixClusteringHandler:
    """轻量化聚类（BKBase LogClusteringSink + BKFara Quix）的业务入口"""

    def __init__(self, log_index_set: LogIndexSet):
        self.index_set = log_index_set
        self.index_set_id = log_index_set.index_set_id

    def enable(self, params: dict) -> dict:
        from apps.log_clustering.handlers.clustering_config import ClusteringConfigHandler
        from apps.log_clustering.tasks.quix import run_quix_clustering_operation

        has_exist = ClusteringConfigHasExistException(
            ClusteringConfigHasExistException.MESSAGE.format(index_set_id=self.index_set_id)
        )
        runtime = LogClusteringRuntime.objects.filter(index_set_id=self.index_set_id).first()
        if runtime and self._should_restart_existing_task(runtime):
            if "log_replacements" in params and params["log_replacements"] != runtime.active_config.get(
                "log_replacements", []
            ):
                raise QuixClusteringParamsInvalidException(
                    QuixClusteringParamsInvalidException.MESSAGE.format(detail=_("请先恢复聚类，再修改日志替换规则"))
                )
            # BKFara 按 index_id 只保留一个任务。停用只是 STOPPED，原任务还在，再次接入必须重开它。
            return self._restart_existing_task()
        if runtime:
            if (
                runtime.pending_config is not None
                and "log_replacements" in params
                and params["log_replacements"] != runtime.pending_config.get("log_replacements", [])
            ):
                raise QuixClusteringParamsInvalidException(
                    QuixClusteringParamsInvalidException.MESSAGE.format(
                        detail=_("已有待生效的日志替换规则，请先完成当前操作")
                    )
                )
            # 开启失败后再次提交时续跑原操作，沿用已申请的任务和幂等键
            operation = self._resume_failed_operation(ClusteringOperationTypeEnum.ENABLE.value)
            if operation:
                run_quix_clustering_operation.delay(operation.operation_id)
                return self._access_response(operation)
            # 没有可重开的原任务时，才按新任务再次接入
            if runtime.phase != ClusteringRuntimePhaseEnum.STOPPED.value:
                raise has_exist
        elif ClusteringConfig.get_by_index_set_id(index_set_id=self.index_set_id, raise_exception=False):
            # 已通过其他链路接入聚类的索引集不能直接切换
            raise has_exist

        clustering_fields = params.get("clustering_fields") or DEFAULT_CLUSTERING_FIELDS
        filter_rules = params.get("filter_rules", [])
        # 先完成参数与环境配置校验，再落库并申请外部资源
        clustering_config = build_clustering_config(clustering_fields, filter_rules)
        if params.get("log_replacements"):
            clustering_config["log_replacements"] = params["log_replacements"]
        quix_config = get_quix_config()
        result_mode = (quix_config.get("result_modes") or {}).get(str(self.index_set_id), "update_original")
        if runtime:
            result_mode = (runtime.pending_config or runtime.active_config).get("result_mode", "update_original")
        if result_mode not in ("update_original", "append"):
            raise QuixClusteringParamsInvalidException(
                QuixClusteringParamsInvalidException.MESSAGE.format(detail="无效的聚类结果写入模式")
            )
        clustering_config["result_mode"] = result_mode

        collector_config = CollectorConfig.objects.get(collector_config_id=self.index_set.collector_config_id)
        if collector_config.storage_cluster_type != STORAGE_CLUSTER_TYPE:
            raise QuixClusteringParamsInvalidException(
                QuixClusteringParamsInvalidException.MESSAGE.format(detail=_("当前仅支持 ES 存储的索引集"))
            )
        etl_config = collector_config.get_etl_config()
        ClusteringConfigHandler.pre_check_fields(
            fields=etl_config["fields"],
            etl_config=collector_config.etl_config,
            clustering_fields=clustering_fields,
        )
        enable_fields = {
            "phase": ClusteringRuntimePhaseEnum.ENABLING.value,
            "pending_config": clustering_config,
        }
        reset_fields = dict(REACCESS_RESET_FIELDS)
        if runtime and runtime.bkfara_task_id:
            reset_fields.pop("bkfara_task_id")
        # 业务配置与可调度操作一起提交，保存失败时不能由定时恢复任务继续开启。
        with transaction.atomic():
            _runtime, operation = LogClusteringRuntime.start_operation(
                self.index_set_id,
                ClusteringOperationTypeEnum.ENABLE.value,
                {
                    "clustering_fields": clustering_fields,
                    "filter_rules": filter_rules,
                    "log_replacements": clustering_config.get("log_replacements", []),
                    "prepare_source": True,
                },
                defaults={
                    "bk_biz_id": collector_config.bk_biz_id,
                    "bk_tenant_id": Space.get_tenant_id(space_uid=self.index_set.space_uid),
                    "collector_config_id": collector_config.collector_config_id,
                    "table_id": collector_config.table_id,
                    "bk_data_id": collector_config.bk_data_id,
                    **enable_fields,
                },
                allowed_phases=(ClusteringRuntimePhaseEnum.STOPPED.value,) if runtime else None,
                updates={**enable_fields, **reset_fields} if runtime else None,
            )
            business_config = self._save_business_config(
                collector_config, params, clustering_fields, filter_rules, reaccess=runtime is not None
            )
            operation.request_snapshot["model_parameters"] = DataFlowHandler.get_clustering_training_params(
                business_config
            )
            operation.save(update_fields=["request_snapshot", "updated_at", "updated_by"])
        run_quix_clustering_operation.delay(operation.operation_id)
        return self._access_response(operation)

    @staticmethod
    def _should_restart_existing_task(runtime: LogClusteringRuntime) -> bool:
        """停用后仍持有 BKFara 任务和聚类 Sink 时，再次接入只重开原任务，不从头建任务。"""
        if not runtime.sink or not runtime.bkfara_task_id:
            return False
        return runtime.phase in (
            ClusteringRuntimePhaseEnum.STOPPED.value,
            ClusteringRuntimePhaseEnum.REOPENING.value,
        )

    def _restart_existing_task(self) -> dict:
        operation_id = self.reopen()
        operation = LogClusteringOperation.objects.get(index_set_id=self.index_set_id, operation_id=operation_id)
        return self._access_response(operation)

    def update(self, params: dict) -> str | None:
        """分别下发输入映射、过滤配置和已有模型参数；相同目标的在途请求可续跑。"""
        from apps.log_clustering.handlers.clustering_config import ClusteringConfigHandler
        from apps.log_clustering.tasks.quix import run_quix_clustering_operation

        with transaction.atomic():
            runtime = LogClusteringRuntime.objects.select_for_update().get(index_set_id=self.index_set_id)
            if not runtime.active_config:
                raise QuixClusteringParamsInvalidException(
                    QuixClusteringParamsInvalidException.MESSAGE.format(detail=_("聚类开启尚未完成，暂不能修改配置"))
                )
            business_config = ClusteringConfig.objects.get(index_set_id=self.index_set_id)
            original_model = DataFlowHandler.get_clustering_training_params(business_config)
            filter_rules = params.get("filter_rules", business_config.filter_rules or [])
            clustering_fields = params.get("clustering_fields") or runtime.active_config["input_mapping"]["log"]
            clustering_config = build_clustering_config(clustering_fields, filter_rules)
            for key in ("result_mode", "kafka_cluster_id", "log_replacements"):
                if key in runtime.active_config:
                    clustering_config[key] = runtime.active_config[key]
            if "log_replacements" in params and params["log_replacements"] != clustering_config.get(
                "log_replacements", []
            ):
                clustering_config["log_replacements"] = params["log_replacements"]
            if clustering_config["input_mapping"] != runtime.active_config["input_mapping"]:
                collector = CollectorConfig.objects.get(collector_config_id=runtime.collector_config_id)
                ClusteringConfigHandler.pre_check_fields(
                    fields=collector.get_etl_config()["fields"],
                    etl_config=collector.etl_config,
                    clustering_fields=clustering_fields,
                )
            business_fields = {field: params[field] for field in BUSINESS_UPDATE_FIELDS if field in params}
            previous_fields = {field: getattr(business_config, field) for field in business_fields}
            for field, value in business_fields.items():
                setattr(business_config, field, value)
            model_parameters = DataFlowHandler.get_clustering_training_params(business_config)
            operation = LogClusteringOperation.objects.filter(
                index_set_id=self.index_set_id,
                status__in=ClusteringOperationStatusEnum.unfinished_statuses(),
            ).first()
            if operation:
                if (
                    operation.operation_type
                    not in (ClusteringOperationTypeEnum.UPDATE.value, ClusteringOperationTypeEnum.UPDATE_MODEL.value)
                    or (runtime.pending_config or runtime.active_config)["input_mapping"]
                    != clustering_config["input_mapping"]
                    or (runtime.pending_config or runtime.active_config).get("log_replacements", [])
                    != clustering_config.get("log_replacements", [])
                    or operation.request_snapshot.get("filter_rules") != filter_rules
                    or operation.request_snapshot.get("model_parameters") != model_parameters
                    or (
                        operation.request_snapshot.get("update_model")
                        and any(
                            value
                            != operation.request_snapshot.get("business_fields", {}).get(key, previous_fields[key])
                            for key, value in business_fields.items()
                        )
                    )
                ):
                    raise QuixClusteringParamsInvalidException(
                        QuixClusteringParamsInvalidException.MESSAGE.format(
                            detail=_("已有未完成操作，请完成后再修改配置")
                        )
                    )
                if operation.status == ClusteringOperationStatusEnum.FAILED.value:
                    operation = self._resume_failed_operation(operation.operation_type)
            else:
                binding_changed = clustering_config != runtime.active_config
                model_changed = model_parameters != original_model
                if binding_changed or model_changed:
                    runtime, operation = LogClusteringRuntime.start_operation(
                        self.index_set_id,
                        ClusteringOperationTypeEnum.UPDATE.value
                        if binding_changed
                        else ClusteringOperationTypeEnum.UPDATE_MODEL.value,
                        {
                            "filter_rules": filter_rules,
                            "log_replacements": clustering_config.get("log_replacements", []),
                            "model_parameters": model_parameters,
                            "update_model": model_changed,
                            "business_fields": business_fields if model_changed else {},
                        },
                        allowed_phases=(ClusteringRuntimePhaseEnum.RUNNING.value,),
                    )
                    runtime.pending_config = clustering_config if binding_changed else None
                    runtime.phase = ClusteringRuntimePhaseEnum.UPDATING.value
                    runtime.save(update_fields=["pending_config", "phase", "updated_at", "updated_by"])
            if not operation:
                business_fields["filter_rules"] = filter_rules
            if business_fields and not (operation and operation.request_snapshot.get("update_model")):
                ClusteringConfig.objects.filter(index_set_id=self.index_set_id).update(**business_fields)
        if not operation:
            return None
        if operation.status == ClusteringOperationStatusEnum.PENDING.value:
            run_quix_clustering_operation.delay(operation.operation_id)
        return operation.operation_id

    def disable(self) -> str:
        """关闭聚类，原日志链路继续入库；返回操作ID"""
        from apps.log_clustering.tasks.quix import run_quix_clustering_operation

        runtime = LogClusteringRuntime.objects.get(index_set_id=self.index_set_id)
        operation = None
        if runtime.phase == ClusteringRuntimePhaseEnum.DISABLING.value:
            # 续跑沿用已固定的候选边界
            operation = self._resume_failed_operation(ClusteringOperationTypeEnum.DISABLE.value)
        if not operation:
            with transaction.atomic():
                updates = self._supersede_unfinished_operation()
                runtime, operation = LogClusteringRuntime.start_operation(
                    self.index_set_id,
                    ClusteringOperationTypeEnum.DISABLE.value,
                    {},
                    allowed_phases=(
                        ClusteringRuntimePhaseEnum.RUNNING.value,
                        ClusteringRuntimePhaseEnum.ENABLING.value,
                        ClusteringRuntimePhaseEnum.UPDATING.value,
                        ClusteringRuntimePhaseEnum.REOPENING.value,
                    ),
                    updates={**updates, "phase": ClusteringRuntimePhaseEnum.DISABLING.value},
                )
        run_quix_clustering_operation.delay(operation.operation_id)
        return operation.operation_id

    def get_disable_preview(self) -> dict:
        """停用前展示将删除的告警策略与订阅数量，实际删除以执行时的存量为准"""
        return ClusteringAlertCleaner(self.index_set_id).preview()

    @transaction.atomic
    def reopen(self) -> str:
        """重开已关闭的聚类，复用原任务和绑定；返回操作ID"""
        from apps.log_clustering.tasks.quix import run_quix_clustering_operation

        runtime = LogClusteringRuntime.objects.select_for_update().get(index_set_id=self.index_set_id)
        if not runtime.sink or not runtime.bkfara_task_id:
            detail = (
                _("未建立聚类 Sink 绑定，请通过开启入口接入聚类")
                if not runtime.sink
                else _("缺少原 BKFara 任务，无法重开聚类")
            )
            raise QuixClusteringParamsInvalidException(
                QuixClusteringParamsInvalidException.MESSAGE.format(detail=detail)
            )
        operation = None
        if runtime.phase == ClusteringRuntimePhaseEnum.REOPENING.value:
            operation = self._resume_failed_operation(ClusteringOperationTypeEnum.REOPEN.value)
        if not operation:
            warm = False
            if runtime.phase == ClusteringRuntimePhaseEnum.DISABLING.value:
                cleanup = (
                    LogClusteringOperation.objects.select_for_update().filter(index_set_id=self.index_set_id).last()
                )
                if not self._can_resume_before_worker_stop(cleanup):
                    raise QuixClusteringParamsInvalidException(_("聚类后台收尾正在执行，请稍后重开"))
                # 仅接替在等待关闭边界的操作。锁内取消后，已排队的旧任务无法再领取执行。
                cleanup.status = ClusteringOperationStatusEnum.CANCELED.value
                cleanup.finished_at = timezone.now()
                cleanup.save(update_fields=["status", "finished_at", "updated_at", "updated_by"])
                warm = True
            runtime, operation = LogClusteringRuntime.start_operation(
                self.index_set_id,
                ClusteringOperationTypeEnum.REOPEN.value,
                {"worker_kept_running": True} if warm else {},
                allowed_phases=(
                    ClusteringRuntimePhaseEnum.DISABLING.value if warm else ClusteringRuntimePhaseEnum.STOPPED.value,
                ),
                updates={"phase": ClusteringRuntimePhaseEnum.REOPENING.value},
            )
        transaction.on_commit(lambda: run_quix_clustering_operation.delay(operation.operation_id))
        return operation.operation_id

    @staticmethod
    def _can_resume_before_worker_stop(operation):
        return (
            operation is not None
            and operation.operation_type == ClusteringOperationTypeEnum.DISABLE.value
            and operation.step == "confirm_closed"
            and operation.status
            in (ClusteringOperationStatusEnum.AWAITING_RECEIPT.value, ClusteringOperationStatusEnum.FAILED.value)
        )

    def _supersede_unfinished_operation(self) -> dict:
        """
        关闭接替失败或待采用确认的开启/更新/重开操作，避免这些操作无法续跑时索引集无法关闭
        已下发到 metadata 的待生效配置即当前绑定使用的配置；返回需要随关闭一起写入运行绑定的字段
        """
        operation = (
            LogClusteringOperation.objects.select_for_update()
            .filter(
                index_set_id=self.index_set_id,
                status__in=(
                    ClusteringOperationStatusEnum.FAILED.value,
                    ClusteringOperationStatusEnum.AWAITING_RECEIPT.value,
                ),
            )
            .exclude(operation_type=ClusteringOperationTypeEnum.DISABLE.value)
            .first()
        )
        if operation is None:
            return {}

        # 请求发出后超时不能当作未执行。先沿用原操作的幂等键/请求体确认结果，
        # 否则可能把已绑定的链路误判为未绑定，或遗失远端已经采用的新过滤规则。
        completed = {
            item["step"] for item in operation.steps if item["status"] == ClusteringOperationStatusEnum.SUCCESS.value
        }
        # 模型 PATCH 后还需回读并保存业务参数，关闭不能接替尚未确认的写入。
        if "confirm_model_parameters" not in completed:
            completed.discard("update_model_parameters")
        unconfirmed = set(operation.request_payloads) - completed
        if operation.step == "enable_clustering" and operation.step not in completed:
            unconfirmed.add(operation.step)
        if unconfirmed & {
            "create_task",
            "update_model_parameters",
            "metadata_set",
            "restart",
            "enable_clustering",
        }:
            raise QuixClusteringParamsInvalidException(
                QuixClusteringParamsInvalidException.MESSAGE.format(
                    detail=_("外部写请求结果尚未确认，请先重试原操作确认结果，再关闭聚类")
                )
            )

        updates = {}
        runtime = LogClusteringRuntime.objects.get(index_set_id=self.index_set_id)
        if runtime.pending_config is not None:
            applied = any(
                item["step"] == "metadata_set" and item["status"] == ClusteringOperationStatusEnum.SUCCESS.value
                for item in operation.steps
            )
            if applied:
                updates["active_config"] = runtime.pending_config
                if operation.operation_type == ClusteringOperationTypeEnum.UPDATE.value:
                    ClusteringConfig.objects.filter(index_set_id=self.index_set_id).update(
                        filter_rules=operation.request_snapshot["filter_rules"],
                        log_replacements=runtime.pending_config.get("log_replacements", []),
                    )
            if applied or operation.operation_type == ClusteringOperationTypeEnum.UPDATE.value:
                updates["pending_config"] = None

        operation.record_step(operation.step, ClusteringOperationStatusEnum.CANCELED.value, _("已由关闭操作接替"))
        operation.status = ClusteringOperationStatusEnum.CANCELED.value
        operation.finished_at = timezone.now()
        operation.save(update_fields=["status", "finished_at", "updated_at", "updated_by"])
        return updates

    def get_access_status(self) -> dict:
        from apps.log_clustering.handlers.clustering_config import ClusteringConfigHandler

        status_code = ClusteringConfigHandler.AccessStatusCode
        runtime = LogClusteringRuntime.objects.get(index_set_id=self.index_set_id)
        operation = LogClusteringOperation.objects.filter(index_set_id=self.index_set_id).order_by("-id").first()
        result = {"access_finished": runtime.phase == ClusteringRuntimePhaseEnum.RUNNING.value}
        for section in ACCESS_STATUS_STEPS:
            result[section] = self._section_status(status_code, operation, self._section_steps(operation, section))
        result["data_check"] = (
            {"status": status_code.SUCCESS, "message": _("步骤完成")}
            if result["access_finished"]
            else {"status": status_code.PENDING, "message": _("等待执行")}
        )
        phase = runtime.phase
        can_reopen = bool(runtime.sink and runtime.bkfara_task_id)
        if (
            phase == ClusteringRuntimePhaseEnum.DISABLING.value
            and operation
            and any(
                step["step"] == "disable_clustering" and step["status"] == ClusteringOperationStatusEnum.SUCCESS.value
                for step in operation.steps
            )
        ):
            phase = ClusteringRuntimePhaseEnum.STOPPED.value
            result["flow_run"] = {"status": status_code.SUCCESS, "message": _("聚类已停用")}
            can_reopen = can_reopen and self._can_resume_before_worker_stop(operation)
        result["quix"] = {
            "phase": phase,
            "distance_threshold": runtime.active_config.get("distance_threshold"),
            "can_reopen": can_reopen,
            "operation": self._format_operation(operation),
            "bkfara": self._get_bkfara_clustering(runtime),
        }
        return result

    @transaction.atomic
    def retry(self, operation_id: str) -> str:
        """只续跑页面看到的失败操作，沿用它保存的请求和已完成步骤。"""
        from apps.log_clustering.tasks.quix import run_quix_clustering_operation

        LogClusteringRuntime.objects.select_for_update().get(index_set_id=self.index_set_id)
        operation = LogClusteringOperation.objects.select_for_update().filter(index_set_id=self.index_set_id).last()
        if (
            not operation
            or operation.operation_id != operation_id
            or operation.status != ClusteringOperationStatusEnum.FAILED.value
        ):
            raise QuixClusteringParamsInvalidException(_("只能重试当前失败的聚类操作，请刷新状态"))
        operation.status = ClusteringOperationStatusEnum.PENDING.value
        operation.retry_count = 0
        operation.last_error = ""
        operation.finished_at = None
        operation.save(update_fields=["status", "retry_count", "last_error", "finished_at", "updated_at", "updated_by"])
        transaction.on_commit(lambda: run_quix_clustering_operation.delay(operation_id))
        return operation_id

    @staticmethod
    def _get_bkfara_clustering(runtime: LogClusteringRuntime) -> dict | None:
        """BKFara 原始运行状态；逻辑停止、Pod 退出和预留释放由页面分别展示"""
        if not runtime.bkfara_task_id:
            return None
        try:
            return BkFaraApi.get_clustering({"task_id": runtime.bkfara_task_id})
        except Exception as e:  # pylint: disable=broad-except
            # 原始错误可能包含内部地址等运维细节，只记录到服务端日志
            logger.warning("[quix_clustering] index_set(%s) get bkfara status failed: %s", runtime.index_set_id, e)
            return {"error": _("BKFara 运行状态查询失败")}

    @transaction.atomic
    def _resume_failed_operation(self, operation_type: str) -> LogClusteringOperation | None:
        operation = (
            LogClusteringOperation.objects.select_for_update()
            .filter(
                index_set_id=self.index_set_id,
                operation_type=operation_type,
                status=ClusteringOperationStatusEnum.FAILED.value,
            )
            .first()
        )
        if operation:
            operation.status = ClusteringOperationStatusEnum.PENDING.value
            operation.retry_count = 0
            operation.save(update_fields=["status", "retry_count", "updated_at", "updated_by"])
        return operation

    def _save_business_config(self, collector_config, params, clustering_fields, filter_rules, reaccess=False):
        defaults = {
            "collector_config_id": collector_config.collector_config_id,
            "collector_config_name_en": collector_config.collector_config_name_en,
            "bk_biz_id": space_uid_to_bk_biz_id(self.index_set.space_uid),
            "clustering_fields": clustering_fields,
            "filter_rules": filter_rules,
            "log_replacements": params.get("log_replacements", []),
            "min_members": params.get("min_members", OnlineTaskTrainingArgs.MIN_MEMBERS),
            "max_dist_list": OnlineTaskTrainingArgs.MAX_DIST_LIST,
            "depth": OnlineTaskTrainingArgs.DEPTH,
            "delimeter": params.get("delimeter", OnlineTaskTrainingArgs.DELIMETER),
            "max_log_length": params.get("max_log_length", OnlineTaskTrainingArgs.MAX_LOG_LENGTH),
            "is_case_sensitive": params.get("is_case_sensitive", OnlineTaskTrainingArgs.IS_CASE_SENSITIVE),
            "signature_enable": True,
            "category_id": self.index_set.category_id,
            "log_bk_data_id": collector_config.bk_data_id,
            "new_cls_strategy_enable": params.get("new_cls_strategy_enable", False),
            "normal_strategy_enable": params.get("normal_strategy_enable", False),
            "access_finished": False,
        }
        # 再次接入不沿用上一轮的分组和告警开关，也不在这里重建策略
        if reaccess:
            defaults.update(
                new_cls_strategy_enable=False,
                normal_strategy_enable=False,
                new_cls_strategy_output="",
                normal_strategy_output="",
                group_fields=[],
            )
        clustering_config, _created = ClusteringConfig.objects.update_or_create(
            index_set_id=self.index_set_id,
            defaults=defaults,
        )
        regex_template = RegexTemplateHandler().list_templates(space_uid=self.index_set.space_uid)[0]
        clustering_config.regex_template_id = regex_template["id"]
        clustering_config.predefined_varibles = regex_template["predefined_varibles"]
        clustering_config.regex_rule_type = RegexRuleTypeEnum.TEMPLATE.value
        clustering_config.save()
        return clustering_config

    def _access_response(self, operation: LogClusteringOperation) -> dict:
        clustering_config = ClusteringConfig.get_by_index_set_id(index_set_id=self.index_set_id)
        return {
            **model_to_dict(clustering_config, exclude=CLUSTERING_CONFIG_EXCLUDE),
            "operation_id": operation.operation_id,
        }

    @staticmethod
    def _section_steps(operation: LogClusteringOperation | None, section: str) -> tuple:
        if operation is None:
            return ()
        if operation.operation_type == ClusteringOperationTypeEnum.ENABLE.value:
            if section == "flow_create" and operation.request_snapshot.get("prepare_source"):
                return ("prepare_source", *ACCESS_STATUS_STEPS[section])
            return ACCESS_STATUS_STEPS[section]
        # 非开启操作不涉及任务创建，整个操作的进度展示在链路运行段
        if section == "flow_create":
            return ()
        return (*QuixClusteringOperationRunner.STEPS.get(operation.operation_type, ()), "finish")

    @staticmethod
    def _section_status(status_code, operation: LogClusteringOperation | None, steps: tuple) -> dict:
        if not steps or operation.status == ClusteringOperationStatusEnum.SUCCESS.value:
            return {"status": status_code.SUCCESS, "message": _("步骤完成")}
        finished = {
            item["step"] for item in operation.steps if item["status"] == ClusteringOperationStatusEnum.SUCCESS.value
        }
        if all(step in finished for step in steps):
            return {"status": status_code.SUCCESS, "message": _("步骤完成")}
        if operation.step in steps:
            if operation.status in (
                ClusteringOperationStatusEnum.FAILED.value,
                ClusteringOperationStatusEnum.CANCELED.value,
            ):
                return {"status": status_code.FAILED, "message": operation.last_error}
            if operation.status == ClusteringOperationStatusEnum.AWAITING_RECEIPT.value:
                return {"status": status_code.RUNNING, "message": _("配置已下发，待采用确认")}
            return {"status": status_code.RUNNING, "message": operation.step}
        return {"status": status_code.PENDING, "message": _("等待执行")}

    @staticmethod
    def _format_operation(operation: LogClusteringOperation | None) -> dict | None:
        if operation is None:
            return None
        return {
            "operation_id": operation.operation_id,
            "operation_type": operation.operation_type,
            "status": operation.status,
            "step": operation.step,
            "steps": operation.steps,
            "retry_count": operation.retry_count,
            "last_error": operation.last_error,
        }
