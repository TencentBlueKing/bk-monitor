"""可独立调用的只读检查和集群注册；第二步修正约定的默认存储配置。"""

import inspect
import time

from django.conf import settings
from django.core.management import call_command
from django.db.models import Q

from core.drf_resource import api
from metadata.models import ClusterInfo, DataSource, ESStorage, KafkaTopicInfo
from metadata.models.data_link.constants import DataLinkKind
from metadata.models.data_link.data_link_configs import ClusterConfig
from metadata.utils.gse import KafkaGseSyncer
from metadata.service.upgrade_v4.common import require_single_tenant


def check_settings():
    return {
        "single_tenant": not settings.ENABLE_MULTI_TENANT_MODE,
        "v4_enabled": settings.ENABLE_V2_VM_DATA_LINK,
        "data_bk_biz_id": settings.DEFAULT_BKDATA_BIZ_ID,
    }


def check_runtime():
    """确认完整升级代码已部署，避免仅拷贝 management command 后才遇到签名错误。"""
    from metadata.task import datalink

    checks = [
        ("DataSource.register_to_bkbase", DataSource.register_to_bkbase, {"update_created_from"}),
        ("apply_event_group_datalink", datalink.apply_event_group_datalink, {"finalize", "refresh_route"}),
        ("apply_custom_format_datalink", datalink.apply_custom_format_datalink, {"finalize"}),
        ("apply_log_datalink", datalink.apply_log_datalink, {"finalize"}),
    ]
    results = []
    for name, function, required in checks:
        parameters = inspect.signature(getattr(function, "run", function)).parameters
        missing = sorted(required - set(parameters))
        results.append({"name": name, "success": not missing, "missing_parameters": missing})
    return {
        "success": all(item["success"] for item in results),
        "results": results,
        "message": "缺少参数时请完整部署升级代码，包含 metadata/models/data_source.py 和 metadata/task/datalink.py",
    }


def check_bkbase_api(*, bk_tenant_id="system"):
    """实际调用升级所需的查询接口；不返回配置内容或凭据。"""
    results = []
    for cluster_type in (ClusterInfo.TYPE_KAFKA, ClusterInfo.TYPE_VM, ClusterInfo.TYPE_ES):
        kind = ClusterConfig.CLUSTER_TYPE_TO_KIND_MAP[cluster_type]
        for namespace in ClusterConfig.KIND_TO_NAMESPACES_MAP[kind]:
            item = {"cluster_type": cluster_type, "namespace": namespace}
            try:
                api.bkdata.list_data_link(
                    bk_tenant_id=bk_tenant_id, namespace=namespace, kind=DataLinkKind.get_choice_value(kind)
                )
                item["success"] = True
            except Exception as error:
                item.update(success=False, error=str(error))
            results.append(item)
    return {"results": results, "success": all(item["success"] for item in results)}


def check_unify_query_api():
    """只读常量查询检查统一查询服务；存储路由和真实样本在 verify 中验收。"""
    result = {"sample_query_verified": False, "via": "unify-query", "probe": "vector(1)"}
    now = int(time.time())
    try:
        response = api.unify_query.query_data_by_promql(
            promql="vector(1)",
            bk_biz_ids=[str(settings.DEFAULT_BKDATA_BIZ_ID)],
            start=str(now - 60),
            end=str(now),
            step="30s",
            down_sample_range="",
        )
        status = response.get("status") or {}
        if status.get("code"):
            raise ValueError(f"unify-query 查询失败: {status['code']}: {status.get('message', '')}")
        if response.get("is_partial") or status.get("is_partial"):
            raise ValueError("unify-query 返回部分结果")
        result.update(success=True, message="unify-query 已响应常量查询；存储路由和实际样本由 verify 检查")
    except Exception as error:
        result.update(success=False, error=str(error))
    return result


def storage_scope(cluster_ids=None, *, bk_tenant_id="system"):
    """使用中的 Kafka/ES，加默认 VM；不按来源标记或启停状态漏掉存量引用。"""
    kafka_ids = DataSource.objects.filter(bk_tenant_id=bk_tenant_id).values_list("mq_cluster_id", flat=True)
    es_ids = ESStorage.objects.filter(bk_tenant_id=bk_tenant_id).values_list("storage_cluster_id", flat=True)
    clusters = ClusterInfo.objects.filter(bk_tenant_id=bk_tenant_id)
    if cluster_ids is None:
        clusters = clusters.filter(
            Q(cluster_type=ClusterInfo.TYPE_KAFKA, cluster_id__in=kafka_ids)
            | Q(cluster_type=ClusterInfo.TYPE_ES, cluster_id__in=es_ids)
            | Q(cluster_type=ClusterInfo.TYPE_VM, is_default_cluster=True)
        )
    else:
        clusters = clusters.filter(
            Q(cluster_type__in=[ClusterInfo.TYPE_KAFKA, ClusterInfo.TYPE_ES], cluster_id__in=cluster_ids)
            | Q(cluster_type=ClusterInfo.TYPE_VM, is_default_cluster=True)
        )
    return list(clusters.order_by("cluster_id"))


def wait_storage_status(cluster_ids, *, wait_timeout=60, poll_interval=5, bk_tenant_id="system"):
    """有限等待；每轮按 kind/namespace 聚合查询，不重新注册。"""
    deadline = time.monotonic() + wait_timeout
    attempts = 0
    while True:
        attempts += 1
        clusters = check_cluster_registration(cluster_ids, bk_tenant_id=bk_tenant_id)
        problems = []
        found = {cluster["cluster_id"] for cluster in clusters}
        for missing in sorted(set(cluster_ids) - found):
            problems.append({"cluster_id": missing, "phase": "Missing", "message": "本地集群不存在"})
        for cluster in clusters:
            for namespace, value in cluster["namespaces"].items():
                state = value["status"] or {}
                phase = state.get("phase", "Unknown") if value["registered"] else "Missing"
                if phase != "Ok":
                    problems.append(
                        {
                            "cluster_id": cluster["cluster_id"],
                            "cluster_name": cluster["cluster_name"],
                            "cluster_type": cluster["cluster_type"],
                            "namespace": namespace,
                            "phase": phase,
                            "message": state.get("message", "") or "注册资源缺失或尚未就绪",
                        }
                    )
        remaining = deadline - time.monotonic()
        if not problems or remaining <= 0:
            return {
                "success": not problems,
                "attempts": attempts,
                "clusters": clusters,
                "problems": problems,
                "message": "存储集群已就绪"
                if not problems
                else "以下集群尚未就绪，请检查 problems 后重新执行 storage-status；不需要再次注册",
            }
        time.sleep(min(poll_interval, remaining))


def prepare_storage(
    cluster_ids=None,
    *,
    register=True,
    sync_missing_vm=False,
    check_status=True,
    wait_timeout=60,
    poll_interval=5,
    bk_tenant_id="system",
):
    require_single_tenant()
    clusters = storage_scope(cluster_ids, bk_tenant_id=bk_tenant_id)
    results = []
    default_vm = [c for c in clusters if c.cluster_type == ClusterInfo.TYPE_VM]
    selected_vm = None
    if register and not default_vm:
        selected_vm = ClusterInfo.objects.filter(
            bk_tenant_id=bk_tenant_id, cluster_type=ClusterInfo.TYPE_VM, cluster_name="vm_default"
        ).first()
        if selected_vm is not None:
            selected_vm.is_default_cluster = True
            selected_vm.save(update_fields=["is_default_cluster"])
            clusters.append(selected_vm)
            default_vm.append(selected_vm)
    vm_error = "默认 VM 集群不存在，请先完成 VM 初始化"
    if register and sync_missing_vm and not default_vm:
        try:
            call_command("sync_cluster_config", bk_tenant_id=bk_tenant_id)
        except Exception as error:
            vm_error = f"自动同步集群失败：{error}"
        else:
            # 同步也可能更新 Kafka/ES，重新读取注册范围。
            clusters = storage_scope(cluster_ids, bk_tenant_id=bk_tenant_id)
            default_vm = [c for c in clusters if c.cluster_type == ClusterInfo.TYPE_VM]
            vm_error = "自动同步后仍无默认 VM 集群"
        vm_error += "。请检查 BKBase VM 初始化、租户可见性及默认集群配置，修复后重跑 preflight"
    if not default_vm:
        results.append({"success": False, "error": vm_error})
    found = {c.cluster_id for c in clusters}
    for missing in sorted(set(cluster_ids or []) - found):
        results.append({"cluster_id": missing, "success": False, "error": "指定 Kafka/ES 集群不存在或类型不适用"})
    for cluster in clusters:
        item = {
            "cluster_id": cluster.cluster_id,
            "cluster_name": cluster.cluster_name,
            "cluster_type": cluster.cluster_type,
            "action": "check-only",
        }
        if selected_vm is not None and cluster.cluster_id == selected_vm.cluster_id:
            item["action"] = "set-default"
            item["changes"] = {"is_default_cluster": {"before": False, "after": True}}
        try:
            if register and cluster.cluster_type == ClusterInfo.TYPE_KAFKA and cluster.domain_name == "bk-kafka":
                cluster.domain_name = "bk-kafka.blueking.svc.cluster.local"
                cluster.save(update_fields=["domain_name"])
                item["changes"] = {"domain_name": {"before": "bk-kafka", "after": cluster.domain_name}}
            if register and cluster.cluster_type != ClusterInfo.TYPE_VM:
                if cluster.cluster_type == ClusterInfo.TYPE_KAFKA and cluster.gse_stream_to_id <= 0:
                    register_kafka_to_gse([cluster.cluster_id], bk_tenant_id=bk_tenant_id)
                register_clusters([cluster.cluster_id], bk_tenant_id=bk_tenant_id)
                item["action"] = "registered"
            item["success"] = True
        except Exception as error:
            item.update(success=False, error=str(error))
        results.append(item)
    report = {"results": results, "success": all(item["success"] for item in results), "status_checked": check_status}
    if check_status:
        report["status"] = wait_storage_status(
            [c.cluster_id for c in clusters],
            wait_timeout=wait_timeout,
            poll_interval=poll_interval,
            bk_tenant_id=bk_tenant_id,
        )
        report["success"] &= report["status"]["success"]
    else:
        report["message"] = "已跳过就绪检查；注册成功不代表可用，请随后执行 storage-status"
    return report


def check_cluster_registration(cluster_ids=None, *, bk_tenant_id="system"):
    """查询 BKBase 实际资源，不以本地 registered_to_bkbase 代替远端状态。None=全部支持集群。"""
    clusters = ClusterInfo.objects.filter(
        bk_tenant_id=bk_tenant_id,
        cluster_type__in=[ClusterInfo.TYPE_KAFKA, ClusterInfo.TYPE_VM, ClusterInfo.TYPE_ES],
    )
    if cluster_ids is not None:
        clusters = clusters.filter(cluster_id__in=cluster_ids)
    inventories = {}
    result = []
    for cluster in clusters.order_by("cluster_id"):
        kind = ClusterConfig.CLUSTER_TYPE_TO_KIND_MAP[cluster.cluster_type]
        namespaces = {}
        for namespace in ClusterConfig.KIND_TO_NAMESPACES_MAP[kind]:
            key = (namespace, kind)
            if key not in inventories:
                inventories[key] = {
                    item["metadata"]["name"]: item
                    for item in api.bkdata.list_data_link(
                        bk_tenant_id=bk_tenant_id, namespace=namespace, kind=DataLinkKind.get_choice_value(kind)
                    )
                }
            item = inventories[key].get(cluster.cluster_name)
            namespaces[namespace] = {"registered": item is not None, "status": item.get("status") if item else None}
        result.append(
            {
                "cluster_id": cluster.cluster_id,
                "cluster_name": cluster.cluster_name,
                "cluster_type": cluster.cluster_type,
                "namespaces": namespaces,
            }
        )
    return result


def register_kafka_to_gse(cluster_ids, *, bk_tenant_id="system"):
    """显式注册选定 Kafka；与 BKBase 注册分开调用。"""
    require_single_tenant()
    result = []
    for cluster_id in dict.fromkeys(cluster_ids):
        cluster = ClusterInfo.objects.get(
            bk_tenant_id=bk_tenant_id, cluster_id=cluster_id, cluster_type=ClusterInfo.TYPE_KAFKA
        )
        KafkaGseSyncer.register_to_gse(mq_cluster=cluster)
        result.append(cluster_id)
    return result


def register_clusters(cluster_ids, *, namespaces=None, bk_tenant_id="system"):
    """重复 apply 同名集群，不改默认集群；Kafka 必须先有 GSE streamToId。"""
    require_single_tenant()
    if namespaces == []:
        return []
    result = []
    for cluster_id in dict.fromkeys(cluster_ids):
        cluster = ClusterInfo.objects.get(bk_tenant_id=bk_tenant_id, cluster_id=cluster_id)
        ClusterConfig.sync_cluster_config(cluster, sync_namespaces=namespaces)
        result.append(cluster_id)
    return result


def check_data_sources(data_ids=None, *, bk_tenant_id="system"):
    sources = DataSource.objects.filter(bk_tenant_id=bk_tenant_id)
    if data_ids is not None:
        sources = sources.filter(bk_data_id__in=data_ids)
    result = []
    for source in sources.order_by("bk_data_id"):
        try:
            topic = source.mq_config.topic
        except KafkaTopicInfo.DoesNotExist:
            topic = None
        result.append(
            {
                "data_id": source.bk_data_id,
                "enabled": source.is_enable,
                "etl_config": source.etl_config,
                "created_from": source.created_from,
                "mq_cluster_id": source.mq_cluster_id,
                "topic": topic,
                "topic_config_missing": topic is None,
            }
        )
    return result
