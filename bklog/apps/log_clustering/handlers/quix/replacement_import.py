import hashlib
import json

from django.db import transaction
from django.utils.translation import gettext as _
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from apps.api import TransferApi
from apps.log_clustering.constants import ClusteringOperationStatusEnum, ClusteringRuntimePhaseEnum
from apps.log_clustering.models import ClusteringConfig, LogClusteringOperation, LogClusteringRuntime
from apps.log_search.models import LogIndexSet, Space
from apps.utils.local import get_request_tenant_id


@transaction.atomic
def import_log_replacements(index_set: LogIndexSet, params: dict) -> dict:
    """同步已运行的迁移规则，使用与正常更新一致的运行绑定锁顺序。"""
    tenant = Space.get_tenant_id(space_uid=index_set.space_uid, is_need_default=False)
    if not tenant or tenant != get_request_tenant_id():
        raise PermissionDenied(_("索引集不属于当前租户"))

    index_set_id = index_set.index_set_id
    runtime = LogClusteringRuntime.objects.select_for_update().filter(index_set_id=index_set_id).first()
    try:
        config = ClusteringConfig.objects.select_for_update().get(index_set_id=index_set_id)
    except ClusteringConfig.DoesNotExist as exc:
        raise NotFound(_("索引集没有可导入的聚类配置")) from exc
    if config.bk_biz_id != params["bk_biz_id"]:
        raise PermissionDenied(_("聚类配置不属于指定业务"))

    sink = params["sink"]
    if runtime:
        if (
            runtime.bk_tenant_id != tenant
            or not runtime.active_config
            or runtime.phase != ClusteringRuntimePhaseEnum.RUNNING.value
            or runtime.pending_config is not None
            or runtime.bkfara_task_id != params["task_id"]
            or runtime.generation != params["generation"]
            or any(runtime.sink.get(field) != sink[field] for field in ("namespace", "name"))
        ):
            raise ValidationError(_("当前聚类运行绑定与待导入资源不一致"))
        if LogClusteringOperation.objects.filter(
            index_set_id=index_set_id, status__in=ClusteringOperationStatusEnum.unfinished_statuses()
        ).exists():
            raise ValidationError(_("请先完成当前聚类操作"))
        table_id = runtime.table_id
        source_data_ids = [runtime.bk_data_id]
    else:
        indexes = index_set.get_indexes(has_applied=True)
        if len(indexes) != 1:
            raise ValidationError(_("迁移导入需要唯一的源结果表"))
        table_id = indexes[0]["result_table_id"]
        source_data_ids = [config.log_bk_data_id, config.bkdata_data_id]

    rules = params["log_replacements"]
    digest = hashlib.sha256(json.dumps(rules, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    status = TransferApi.get_log_clustering_status(
        {
            "bk_tenant_id": tenant,
            "table_id": table_id,
            "import_index_id": str(index_set_id),
            "import_task_id": params["task_id"],
            "import_generation": params["generation"],
            "import_namespace": sink["namespace"],
            "import_sink_name": sink["name"],
            "import_rules_sha256": digest,
            "import_source_data_ids": ",".join(str(data_id) for data_id in source_data_ids if data_id),
        }
    )
    if status.get("replacement_import_ready") is not True:
        raise ValidationError(_("V4 聚类资源、源数据或日志替换规则尚未确认，请核对后重试"))

    if config.log_replacements != rules:
        config.log_replacements = rules
        config.save(update_fields=["log_replacements", "updated_at", "updated_by"])
    if runtime and runtime.active_config.get("log_replacements", []) != rules:
        runtime.active_config = {**runtime.active_config, "log_replacements": rules}
        runtime.save(update_fields=["active_config", "updated_at", "updated_by"])
    return {**params, "log_replacements": config.log_replacements}
