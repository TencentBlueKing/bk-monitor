"""模板 Agent 统计：业务拓扑归组路径契约测试

覆盖：
- 归组：按模板类型走不同归属键（服务模板=bk_module_id / 集群模板=bk_set_id），主机去重，
  默认维度（template_id=0）被过滤
- 路由：模板数超过阈值才走拓扑归组，小请求保留逐模板链路
- 批查：去重后同一主机只查一次；失败按二分降级，拿不到状态不伪造为 0
- 回填：跨模板重复主机状态广播到每个模板，统计结果与逐模板一致
"""

from bkm_ipchooser import config
from bkm_ipchooser.handlers import template_handler
from bkm_ipchooser.tools import gse_tool, topo_tool


def _make_service_template(bk_biz_id=2):
    return template_handler.ServiceTemplate(
        scope_list=[{"scope_type": "biz", "scope_id": str(bk_biz_id), "bk_biz_id": bk_biz_id}]
    )


def _make_set_template(bk_biz_id=2):
    return template_handler.SetTemplate(
        scope_list=[{"scope_type": "biz", "scope_id": str(bk_biz_id), "bk_biz_id": bk_biz_id}]
    )


def test_service_template_host_map_groups_by_service_template_and_dedupes(mocker):
    handler = _make_service_template()
    relations = [
        {"bk_host_id": 101, "bk_module_id": 10, "bk_set_id": 30},
        {"bk_host_id": 101, "bk_module_id": 11, "bk_set_id": 30},  # 同主机属两个同模板模块 -> 去重
        {"bk_host_id": 102, "bk_module_id": 11, "bk_set_id": 30},
        {"bk_host_id": 102, "bk_module_id": 12, "bk_set_id": 30},  # 同主机跨两个模板
        {"bk_host_id": 103, "bk_module_id": 13, "bk_set_id": 30},  # 默认模块（template_id=0）
    ]
    mocker.patch.object(
        template_handler.BkApi,
        "search_module",
        return_value={
            "count": 4,
            "info": [
                {"bk_module_id": 10, "service_template_id": 7},
                {"bk_module_id": 11, "service_template_id": 7},
                {"bk_module_id": 12, "service_template_id": 8},
                {"bk_module_id": 13, "service_template_id": 0},
            ],
        },
    )

    result = handler.build_topology_template_host_map(relations, handler.get_topology_dimension_map())

    assert result == {7: [101, 102], 8: [102]}


def test_set_template_host_map_groups_by_set_template(mocker):
    handler = _make_set_template()
    relations = [
        {"bk_host_id": 201, "bk_module_id": 10, "bk_set_id": 30},
        {"bk_host_id": 202, "bk_module_id": 10, "bk_set_id": 30},
        {"bk_host_id": 203, "bk_module_id": 20, "bk_set_id": 31},
        {"bk_host_id": 204, "bk_module_id": 20, "bk_set_id": 32},  # 未归属模板的集群
    ]
    mocker.patch.object(
        template_handler.BkApi,
        "search_set",
        return_value={
            "count": 3,
            "info": [
                {"bk_set_id": 30, "set_template_id": 5},
                {"bk_set_id": 31, "set_template_id": 6},
                {"bk_set_id": 32, "set_template_id": 0},
            ],
        },
    )

    result = handler.build_topology_template_host_map(relations, handler.get_topology_dimension_map())

    assert result == {5: [201, 202], 6: [203]}


def test_should_use_topology_threshold():
    handler = _make_service_template()
    threshold = config.IP_CHOOSER_TOPOLOGY_STAT_THRESHOLD

    assert handler.should_use_topology(threshold) is False
    assert handler.should_use_topology(threshold + 1) is True


def test_batched_agent_status_dedupes_hosts_across_templates(mocker):
    template_host_map = {7: [101, 102, 103], 8: [102, 104]}
    calls = []

    def fake_details(params):
        ids = [h["host_id"] for h in params["host_list"]]
        calls.append(ids)
        return [{"host_id": host_id, "alive": 1} for host_id in ids]

    mocker.patch.object(gse_tool.host_queries, "details", side_effect=fake_details)

    states = gse_tool.fill_agent_status_batched(template_host_map, bk_biz_id=2, batch_size=1000)

    assert states == {101: 1, 102: 1, 103: 1, 104: 1}
    # 去重：4 台主机只查一次
    assert sum(len(ids) for ids in calls) == 4


def test_query_agent_states_splits_on_failure_and_marks_unknown(mocker):
    calls = []

    def fake_details(params):
        ids = [h["host_id"] for h in params["host_list"]]
        calls.append(ids)
        if len(ids) > 100:
            raise RuntimeError("too many hosts")
        return [{"host_id": host_id, "alive": 1} for host_id in ids]

    mocker.patch.object(gse_tool.host_queries, "details", side_effect=fake_details)

    # 250 台 -> 第一次 250 失败 -> 125 失败 -> 62/63 成功
    states = gse_tool.query_agent_states(list(range(1, 251)), bk_biz_id=2, floor=100)

    assert len(states) == 250
    assert all(states[host_id] == 1 for host_id in states)


def test_query_agent_states_returns_empty_when_failure_below_floor(mocker):
    mocker.patch.object(gse_tool.host_queries, "details", side_effect=RuntimeError("boom"))

    assert gse_tool.query_agent_states([101, 102], bk_biz_id=2, floor=100) == {}


def test_topology_agent_statistics_matches_per_template_result(mocker):
    """归组路径与逐模板路径在相同主机数据下统计结果一致（含跨模板重复主机）"""
    handler = _make_service_template()
    templates = [
        {"id": 7, "name": "tpl-7", "meta": handler.meta},
        {"id": 8, "name": "tpl-8", "meta": handler.meta},
    ]
    relations = [
        {"bk_host_id": 101, "bk_module_id": 10, "bk_set_id": 30},
        {"bk_host_id": 102, "bk_module_id": 11, "bk_set_id": 30},
        {"bk_host_id": 102, "bk_module_id": 12, "bk_set_id": 30},
        {"bk_host_id": 103, "bk_module_id": 12, "bk_set_id": 30},
    ]
    mocker.patch.object(
        topo_tool.TopoTool,
        "get_host_topo_relations",
        return_value=relations,
    )
    mocker.patch.object(
        template_handler.BkApi,
        "search_module",
        return_value={
            "count": 3,
            "info": [
                {"bk_module_id": 10, "service_template_id": 7},
                {"bk_module_id": 11, "service_template_id": 7},
                {"bk_module_id": 12, "service_template_id": 8},
            ],
        },
    )
    mocker.patch.object(
        gse_tool.host_queries,
        "details",
        return_value=[
            {"host_id": 101, "alive": 1},
            {"host_id": 102, "alive": 0},
            {"host_id": 103, "alive": 1},
        ],
    )

    results = handler.topology_agent_statistics(templates)

    by_id = {r["service_template"]["id"]: r for r in results}
    assert by_id[7]["host_count"] == 2
    assert by_id[7]["node_count"] == 2
    assert by_id[7]["agent_statistics"] == {"total_count": 2, "alive_count": 1, "not_alive_count": 1}
    # 102 同时属于模板 7 与 8，需要广播回填
    assert by_id[8]["host_count"] == 2
    assert by_id[8]["node_count"] == 1
    assert by_id[8]["agent_statistics"] == {"total_count": 2, "alive_count": 1, "not_alive_count": 1}


def test_agent_statistics_uses_topology_only_above_threshold(mocker):
    handler = _make_service_template()
    templates = [{"id": i, "name": f"tpl-{i}", "meta": handler.meta} for i in range(1, 3)]
    mocker.patch.object(handler, "list_templates", return_value=templates)
    topology = mocker.patch.object(handler, "topology_agent_statistics", return_value=[{"ok": True}])
    mocker.patch.object(template_handler.batch_request, "request_multi_thread", return_value=[])

    mocker.patch.object(config, "IP_CHOOSER_TOPOLOGY_STAT_THRESHOLD", 10)
    assert handler.agent_statistics([1, 2]) == []
    topology.assert_not_called()

    mocker.patch.object(config, "IP_CHOOSER_TOPOLOGY_STAT_THRESHOLD", 1)
    assert handler.agent_statistics([1, 2]) == [{"ok": True}]
    topology.assert_called_once()


def test_topology_agent_statistics_falls_back_when_biz_has_no_relations(mocker):
    handler = _make_service_template()
    mocker.patch.object(topo_tool.TopoTool, "get_host_topo_relations", return_value=[])

    assert handler.topology_agent_statistics([{"id": 1, "name": "t", "meta": handler.meta}]) is None


def test_topology_agent_statistics_only_queries_requested_templates(mocker):
    """子集请求（如表格分页）只查本次请求模板的主机，不连带查询业务内其它模板"""
    handler = _make_service_template()
    templates = [{"id": 7, "name": "tpl-7", "meta": handler.meta}]
    relations = [
        {"bk_host_id": 101, "bk_module_id": 10, "bk_set_id": 30},
        {"bk_host_id": 201, "bk_module_id": 11, "bk_set_id": 30},
        {"bk_host_id": 301, "bk_module_id": 12, "bk_set_id": 30},
    ]
    mocker.patch.object(topo_tool.TopoTool, "get_host_topo_relations", return_value=relations)
    mocker.patch.object(
        template_handler.BkApi,
        "search_module",
        return_value={
            "count": 3,
            "info": [
                {"bk_module_id": 10, "service_template_id": 7},
                {"bk_module_id": 11, "service_template_id": 8},
                {"bk_module_id": 12, "service_template_id": 9},
            ],
        },
    )
    details = mocker.patch.object(
        gse_tool.host_queries,
        "details",
        return_value=[{"host_id": 101, "alive": 1}],
    )

    results = handler.topology_agent_statistics(templates)

    assert len(results) == 1
    assert results[0]["host_count"] == 1
    # 只应查询模板 7 的主机 101，而不是 101/201/301 全业务主机
    queried = [h["host_id"] for h in details.call_args[0][0]["host_list"]]
    assert queried == [101]


def test_topology_agent_statistics_returns_none_when_dimension_map_empty(mocker):
    """维度表为空（CC 查询空/失败）时降级回退，不得静默返回全零结果"""
    handler = _make_service_template()
    templates = [{"id": 7, "name": "tpl-7", "meta": handler.meta}]
    mocker.patch.object(
        topo_tool.TopoTool,
        "get_host_topo_relations",
        return_value=[{"bk_host_id": 1, "bk_module_id": 10, "bk_set_id": 30}],
    )
    mocker.patch.object(handler, "get_topology_dimension_map", return_value={})

    assert handler.topology_agent_statistics(templates) is None


def test_topology_agent_statistics_returns_none_on_prepare_exception(mocker):
    """拓扑关系拉取异常时降级回退，不中断整个请求"""
    handler = _make_service_template()
    templates = [{"id": 7, "name": "tpl-7", "meta": handler.meta}]
    mocker.patch.object(topo_tool.TopoTool, "get_host_topo_relations", side_effect=RuntimeError("cmdb down"))

    assert handler.topology_agent_statistics(templates) is None


def test_query_agent_states_depth_cap_prevents_retry_amplification(mocker):
    """持续失败时二分降级受最大深度约束，不会无限放大调用次数"""
    calls = []

    def _fail(params):
        calls.append(len(params["host_list"]))
        raise RuntimeError("down")

    mocker.patch.object(gse_tool.host_queries, "details", side_effect=_fail)

    states = gse_tool.query_agent_states(list(range(1, 9)), bk_biz_id=2, floor=1, max_depth=2)

    assert states == {}
    # depth 0 -> 1 split x2 -> 2 split x2 = 1+2+4 = 7 calls（8 台，floor=1，max_depth=2）
    assert len(calls) <= 7


def test_query_agent_states_single_host_floor_zero_terminates(mocker):
    """floor=0 且仅 1 台主机时不得因 mid=0 无限递归"""
    mocker.patch.object(gse_tool.host_queries, "details", side_effect=RuntimeError("down"))

    assert gse_tool.query_agent_states([101], bk_biz_id=2, floor=0) == {}


def test_service_template_dimension_map_narrow_fields(mocker):
    """Q3：服务模板维度表只取 bk_module_id + service_template_id，与集群模板实现保持一致"""
    handler = _make_service_template()
    search_module = mocker.patch.object(
        template_handler.BkApi,
        "search_module",
        return_value={
            "count": 2,
            "info": [
                {"bk_module_id": 10, "service_template_id": 7},
                {"bk_module_id": 11, "service_template_id": 0},
            ],
        },
    )

    result = handler.get_topology_dimension_map()

    assert result == {10: 7}
    assert search_module.call_args[0][0]["fields"] == ["bk_module_id", "service_template_id"]


def test_batched_agent_status_resolves_tenant_once_and_cleans_connections(mocker):
    """Q4：租户只解析一次；并发线程池内每次查询结束后回收连接"""
    template_host_map = {7: list(range(1, 8))}
    tenant_calls = []
    clean_calls = []

    mocker.patch.object(
        gse_tool,
        "bk_biz_id_to_bk_tenant_id",
        side_effect=lambda biz_id: (tenant_calls.append(biz_id), "default")[1],
    )
    mocker.patch.object(
        gse_tool,
        "close_old_connections",
        side_effect=lambda: clean_calls.append(1),
    )
    mocker.patch.object(
        gse_tool.host_queries,
        "details",
        side_effect=lambda params: [{"host_id": h["host_id"], "alive": 1} for h in params["host_list"]],
    )
    mocker.patch.object(config, "IP_CHOOSER_TOPOLOGY_AGENT_BATCH_SIZE", 2)
    mocker.patch.object(config, "IP_CHOOSER_TOPOLOGY_AGENT_CONCURRENCY", 3)

    states = gse_tool.fill_agent_status_batched(template_host_map, bk_biz_id=2)

    assert len(states) == 7
    assert tenant_calls == [2]
    assert len(clean_calls) >= 4


def test_build_topology_host_map_skips_relation_without_host_id(mocker):
    """关系记录缺 bk_host_id 时跳过该条，不抛 KeyError（直接加防御）"""
    handler = _make_service_template()
    relations = [
        {"bk_module_id": 10},  # 缺 bk_host_id -> 跳过
        {"bk_module_id": 10, "bk_host_id": None},  # None -> 跳过
        {"bk_module_id": 10, "bk_host_id": 101},
    ]
    mocker.patch.object(
        template_handler.BkApi,
        "search_module",
        return_value={"count": 1, "info": [{"bk_module_id": 10, "service_template_id": 7}]},
    )

    result = handler.build_topology_template_host_map(relations, handler.get_topology_dimension_map())

    assert result == {7: [101]}
