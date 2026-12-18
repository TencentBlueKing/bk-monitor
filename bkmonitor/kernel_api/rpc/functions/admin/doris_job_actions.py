"""Admin 的 DorisJob 审批动作，与 doris_job 管理命令共用声明和调谐逻辑。"""

from functools import partial

from django.core.exceptions import ObjectDoesNotExist

from core.drf_resource.exceptions import CustomException
from kernel_api.rpc import KernelRPCRegistry
from kernel_api.rpc.functions.admin.common import (
    REQUIRED_TENANT_SCHEMA,
    SAFETY_LEVEL_DESTRUCTIVE,
    SAFETY_LEVEL_WRITE,
    build_response,
    require_bk_tenant_id,
)
from metadata.service.doris_job import request_action
from metadata.service.doris_job_config import adopt_job, change_registration, render_configs, save_configs

CONFIG = {
    "cluster_id": 1,
    "database": "example",
    "name": "rollup",
    "interval_minutes": 1,
    "insert_sql": "INSERT INTO example.dst SELECT * FROM example.src",
    "sources": {"input": {"table": "src"}},
    "targets": {"output": {"table": "dst"}},
}
CONFIG_DESCRIPTION = "单条 INSERT 或 sum_without / window_projection 模板配置，含集群、库名、任务名、调度分钟数及上下游"


@KernelRPCRegistry.register(
    "admin.datalink.doris_job_preview",
    summary="预览 DorisJob 配置",
    description="只读渲染任务定义及 SQL，不保存、不执行，不检查物理表或 SQL 可执行性。",
    params_schema={"bk_tenant_id": REQUIRED_TENANT_SCHEMA, "config": CONFIG_DESCRIPTION},
    example_params={"bk_tenant_id": "system", "config": CONFIG},
)
def preview_doris_job(params):
    tenant = require_bk_tenant_id(params)
    try:
        definitions = render_configs(params["config"])
        jobs = [{"name": item["name"], "insert_sql": item["insert_sql"]} for item in definitions]
    except (KeyError, TypeError, ValueError) as error:
        raise CustomException(message=f"DorisJob 配置错误：{error}") from error
    return build_response(
        operation="datalink.doris_job_preview",
        func_name="admin.datalink.doris_job_preview",
        bk_tenant_id=tenant,
        data={"jobs": jobs},
    )


def change_doris_job(params, *, action):
    tenant = require_bk_tenant_id(params)
    operation = f"datalink.doris_job_{action}"
    try:
        if action == "save":
            ids = save_configs(tenant, params["data_link_name"], params["config"], params.get("id"))
            result = {"ids": ids}
        else:
            job_id = int(params["id"])
            if action in ("detach", "relations"):
                change_registration(tenant, job_id, action, params.get("config"))
                result = {"id": job_id}
            elif action == "adopt":
                adopt_job(tenant, job_id, int(params["remote_id"]), relations=params.get("config"))
                result = {"id": job_id, "reconcile_status": "ready"}
            else:
                job = request_action(tenant, job_id, action)
                result = {"id": job.pk, "reconcile_status": job.reconcile_status, "pending_action": job.pending_action}
    except ObjectDoesNotExist as error:
        raise CustomException(message="指定租户下未找到相应的 DorisJob、链路、组件或集群") from error
    except (KeyError, TypeError, ValueError) as error:
        raise CustomException(message=f"DorisJob 操作失败：{error}") from error
    return build_response(
        operation=operation,
        func_name=f"admin.{operation}",
        bk_tenant_id=tenant,
        data=result,
        safety_level=SAFETY_LEVEL_DESTRUCTIVE if action in ("drop", "detach", "retry") else SAFETY_LEVEL_WRITE,
    )


# 审批固定到每个具体动作，调用参数不能改变操作类型。
TARGET = {"bk_tenant_id": REQUIRED_TENANT_SCHEMA, "id": "必填，本地 DorisJob 配置 ID"}
EXAMPLE = {"bk_tenant_id": "system", "id": 1}
RELATIONS = {"sources": CONFIG["sources"], "targets": CONFIG["targets"]}
for action, description, schema, example in [
    ("create", "提交创建远端定时任务请求", TARGET, EXAMPLE),
    ("pause", "提交暂停远端任务请求", TARGET, EXAMPLE),
    ("resume", "提交恢复远端任务请求", TARGET, EXAMPLE),
    ("drop", "提交删除远端任务请求，保留本地草稿", TARGET, EXAMPLE),
    ("retry", "重新提交失败或待确认的动作，可能包含删除", TARGET, EXAMPLE),
    ("cancel", "撤销待执行或失败的管理请求", TARGET, EXAMPLE),
    ("detach", "解除本地托管并删除本地配置和依赖，不改变远端任务", TARGET, EXAMPLE),
    (
        "relations",
        "替换本地上下游依赖",
        {**TARGET, "config": "必填，完整的 sources 和 targets 映射"},
        {**EXAMPLE, "config": RELATIONS},
    ),
    (
        "adopt",
        "将已存在的远端定时任务纳入本地托管",
        {**TARGET, "remote_id": "必填，FE Job ID 数字字符串", "config": "已有依赖时必填，完整 sources 和 targets 映射"},
        {**EXAMPLE, "remote_id": "1001", "config": RELATIONS},
    ),
    (
        "save",
        "新建或更新本地任务草稿",
        {
            **TARGET,
            "id": "可选，要更新的草稿 ID，省略时新建",
            "data_link_name": "所属链路名",
            "config": CONFIG_DESCRIPTION,
        },
        {"bk_tenant_id": "system", "data_link_name": "example_link", "config": CONFIG},
    ),
]:
    KernelRPCRegistry.register_function(
        func_name=f"admin.datalink.doris_job_{action}",
        handler=partial(change_doris_job, action=action),
        summary=f"DorisJob {action}",
        description=description,
        params_schema=schema,
        example_params=example,
    )
