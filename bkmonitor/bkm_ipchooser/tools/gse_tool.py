import logging
from concurrent.futures import ThreadPoolExecutor

from django.db import close_old_connections

from bkm_ipchooser import config
from bkm_ipchooser.constants import ScopeType
from bkmonitor.utils.nodeman import host_queries
from bkmonitor.utils.tenant import bk_biz_id_to_bk_tenant_id

logger = logging.getLogger("bkm_ipchooser")


def _build_agent_query_request(host_ids: list[int], bk_biz_id: int, bk_tenant_id: str) -> dict:
    """构造主机 Agent 状态查询请求；meta / scope_list 与租户解析由调用方复用"""
    meta = {"scope_type": ScopeType.BIZ.value, "scope_id": str(bk_biz_id), "bk_biz_id": bk_biz_id}
    return {
        "bk_tenant_id": bk_tenant_id,
        "no_request": True,
        "host_list": [{"host_id": host_id, "meta": meta} for host_id in host_ids],
        "scope_list": [{"scope_type": ScopeType.BIZ.value, "scope_id": str(bk_biz_id)}],
        "agent_realtime_state": True,
    }


def fill_agent_status(cc_hosts: list[dict], bk_biz_id: int) -> list[dict]:
    """填充主机agent状态"""
    if not cc_hosts:
        return cc_hosts

    host_map = {}
    for index, cc_host in enumerate(cc_hosts):
        host_map[cc_host["bk_host_id"]] = index

    meta = {"scope_type": ScopeType.BIZ.value, "scope_id": str(bk_biz_id), "bk_biz_id": bk_biz_id}
    host_list = [{"host_id": host["bk_host_id"], "meta": meta} for host in cc_hosts]
    scope_list = [{"scope_type": ScopeType.BIZ.value, "scope_id": str(bk_biz_id)}]
    # 添加no_request参数, 多线程调用时，保证用户信息不漏传
    request_params = {
        "bk_tenant_id": bk_biz_id_to_bk_tenant_id(bk_biz_id),
        "no_request": True,
        "host_list": host_list,
        "scope_list": scope_list,
        "agent_realtime_state": True,
    }
    try:
        host_info = host_queries.details(request_params)
    except Exception as e:
        logger.error("获取主机agent状态失败: %s", e)
        return cc_hosts

    for status in host_info:
        host_id = status.get("host_id")
        if host_id in host_map and "alive" in status:
            # status["alive"]为 1 时表示 ALIVE，为 0 时表示 NO_ALIVE
            cc_hosts[host_map[host_id]]["status"] = status["alive"]
    return cc_hosts


def query_agent_states(
    host_ids: list[int],
    bk_biz_id: int,
    floor: int | None = None,
    max_depth: int | None = None,
    _depth: int = 0,
    bk_tenant_id: str | None = None,
) -> dict[int, int]:
    """批量查询主机 Agent 状态。

    返回 {bk_host_id: alive}；查询失败时按二分降级拆分重试（最多 max_depth 层，避免故障
    时重试放大）。仍失败的主机不出现在返回值中——注意调用方 count_agent_status 对缺失
    status 的主机按 NO_ALIVE 计入 not_alive_count，聚合层无法区分「查询失败」与「全部
    离线」。空列表直接返回空字典；bk_tenant_id 可由调用方预先解析并在同一请求内复用。
    """
    if not host_ids:
        return {}

    level = config.IP_CHOOSER_TOPOLOGY_AGENT_FLOOR if floor is None else floor
    depth_limit = config.IP_CHOOSER_TOPOLOGY_AGENT_MAX_SPLIT_DEPTH if max_depth is None else max_depth
    tenant_id = bk_tenant_id or bk_biz_id_to_bk_tenant_id(bk_biz_id)
    request_params = _build_agent_query_request(host_ids, bk_biz_id, tenant_id)
    try:
        host_info = host_queries.details(request_params) or []
    except Exception as e:
        if len(host_ids) > level and _depth < depth_limit:
            mid = max(1, len(host_ids) // 2)
            logger.warning("获取主机agent状态失败，拆分重试: %s, host_count=%s, depth=%s", e, len(host_ids), _depth)
            child_kwargs = {
                "bk_biz_id": bk_biz_id,
                "floor": level,
                "max_depth": depth_limit,
                "_depth": _depth + 1,
                "bk_tenant_id": tenant_id,
            }
            states = {}
            states.update(query_agent_states(host_ids[:mid], **child_kwargs))
            states.update(query_agent_states(host_ids[mid:], **child_kwargs))
            return states
        logger.error("获取主机agent状态失败，本批标记未知: %s, host_count=%s", e, len(host_ids))
        return {}

    states: dict[int, int] = {}
    for status in host_info:
        host_id = status.get("host_id")
        if host_id is not None and "alive" in status:
            # status["alive"]为 1 时表示 ALIVE，为 0 时表示 NO_ALIVE
            states[host_id] = status["alive"]
    return states


def fill_agent_status_batched(
    template_host_map: dict[int, list[int]], bk_biz_id: int, batch_size: int | None = None
) -> dict[int, int]:
    """按批查询去重后的主机 Agent 状态。

    输入 {template_id: [bk_host_id, ...]}，返回 {bk_host_id: alive}；同一主机只查询一次
    （去重），再由调用方广播回填到它所属的全部模板。未返回的主机视为状态未知。
    租户 ID 整个请求只解析一次；线程池内每个 worker 结束后主动回收连接。
    """
    batch_size = batch_size or config.IP_CHOOSER_TOPOLOGY_AGENT_BATCH_SIZE
    host_ids = sorted({host_id for hosts in template_host_map.values() for host_id in hosts})
    if not host_ids:
        return {}

    bk_tenant_id = bk_biz_id_to_bk_tenant_id(bk_biz_id)
    batches = [host_ids[i : i + batch_size] for i in range(0, len(host_ids), batch_size)]
    concurrency = max(1, config.IP_CHOOSER_TOPOLOGY_AGENT_CONCURRENCY)

    states: dict[int, int] = {}
    if concurrency == 1 or len(batches) == 1:
        for batch in batches:
            states.update(query_agent_states(batch, bk_biz_id, bk_tenant_id=bk_tenant_id))
        return states

    def _query(batch: list[int]) -> dict[int, int]:
        try:
            return query_agent_states(batch, bk_biz_id, bk_tenant_id=bk_tenant_id)
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=min(concurrency, len(batches))) as pool:
        for batch_states in pool.map(_query, batches):
            states.update(batch_states)
    return states
