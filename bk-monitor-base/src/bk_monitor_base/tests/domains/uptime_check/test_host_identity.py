"""验证拨测旧节点回填与测试任务对管控区的处理。"""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from bk_monitor_base.domains.uptime_check import models
from bk_monitor_base.domains.uptime_check.services.task_manager import TaskManager, UptimeCheckCollector
from bk_monitor_base.domains.uptime_check.services.task_manager import TestTaskError as TaskTestError


def make_host(host_id: int, cloud_id: int) -> SimpleNamespace:
    """构造同 IP、不同管控区的 CMDB 主机。"""
    return SimpleNamespace(
        bk_host_id=host_id,
        bk_biz_id=2,
        bk_host_innerip="127.0.0.1",
        bk_host_innerip_v6="",
        bk_cloud_id=cloud_id,
        bk_os_type_name="Linux",
    )


@pytest.mark.parametrize("cloud_id", [-1, 0, 3, 90000001, None])
def test_backfill_unique_host(cloud_id: int | None) -> None:
    """省略区域时仅按 IP，显式区域原样查询，唯一命中后才落库。"""
    node = models.UptimeCheckNodeModel.objects.create(name="node", bk_biz_id=2, ip="127.0.0.1", plat_id=cloud_id)
    host = make_host(7, cloud_id if cloud_id is not None else 3)
    with patch.object(models.cmdb_api, "get_host_by_ip", return_value=[host]) as query:
        assert node.set_host_id() == 7
        assert node.set_host_id() == 7
    target = {"ip": node.ip}
    if cloud_id is not None:
        target["bk_cloud_id"] = cloud_id
    query.assert_called_once_with(bk_tenant_id=node.bk_tenant_id, bk_biz_id=2, ips=[target])
    node.refresh_from_db()
    assert node.bk_host_id == 7


@pytest.mark.parametrize(
    "cloud_id, candidates",
    [(-1, []), (-1, [(7, 0)]), (-1, [(7, -1), (8, -1)]), (None, [(7, 0), (8, -1)]), (None, [(8, -1), (7, 0)])],
)
def test_backfill_skips_unresolved_host(cloud_id: int | None, candidates: list[tuple[int, int]]) -> None:
    """无匹配、区域不符或多候选时不取首条。"""
    node = models.UptimeCheckNodeModel.objects.create(name="node", bk_biz_id=2, ip="127.0.0.1", plat_id=cloud_id)
    with patch.object(models.cmdb_api, "get_host_by_ip", return_value=[make_host(*pair) for pair in candidates]):
        assert node.set_host_id() is None
    node.refresh_from_db()
    assert node.bk_host_id is None


def test_backfill_does_not_replace_concurrent_update() -> None:
    """查询期间其他进程已写入的主机 ID 应保留。"""
    node = models.UptimeCheckNodeModel.objects.create(name="node", bk_biz_id=2, ip="127.0.0.1", plat_id=-1)
    models.UptimeCheckNodeModel.objects.filter(pk=node.pk).update(bk_host_id=8)
    with patch.object(models.cmdb_api, "get_host_by_ip", return_value=[make_host(7, -1)]):
        assert node.set_host_id() is None
    node.refresh_from_db()
    assert node.bk_host_id == 8


@pytest.mark.parametrize("reverse", [True, False])
def test_grouping_resolves_only_unambiguous_hosts(reverse: bool) -> None:
    """混合查询时，明确区域的目标使用对应安装路径，缺省区域的多候选目标禁止下发。"""
    hosts = [make_host(7, -1), make_host(8, 0)]
    if reverse:
        hosts.reverse()
    ip = "127.0.0.1"
    nodes = [{"ip": ip, "plat_id": -1}, {"ip": ip, "bk_cloud_id": 0}, {"ip": ip, "plat_id": None}]
    paths = [{"bk_host_id": 7, "setup_path": "/a"}, {"bk_host_id": 8, "setup_path": "/b"}]
    with (
        patch("bk_monitor_base.domains.uptime_check.collector.get_host_by_ip", return_value=hosts) as query,
        patch("bk_monitor_base.domains.uptime_check.collector.host_queries.beat_plugin_status", return_value=paths),
    ):
        groups, errors = UptimeCheckCollector(bk_biz_id=2)._separate_hosts_by_system_and_path("default", nodes)
    assert query.call_args.kwargs["ips"] == [{"ip": ip, "bk_cloud_id": -1}, {"ip": ip, "bk_cloud_id": 0}, {"ip": ip}]
    assert {group["setup_path"]: group["hosts"] for group in groups} == {
        "/a": [{"ip": ip, "bk_cloud_id": -1}],
        "/b": [{"ip": ip, "bk_cloud_id": 0}],
    }
    assert len(errors) == 1 and errors[0]["ip"] == ip and errors[0]["bk_host_id"] is None


def test_grouping_does_not_dispatch_to_duplicate_ip_in_one_cloud() -> None:
    """同区同 IP 仍有多个不同主机时，不查询插件也不调用 JOB。"""
    with (
        patch(
            "bk_monitor_base.domains.uptime_check.collector.get_host_by_ip",
            return_value=[make_host(7, -1), make_host(8, -1)],
        ),
        patch(
            "bk_monitor_base.domains.uptime_check.collector.host_queries.beat_plugin_status", return_value=[]
        ) as plugins,
        patch("bk_monitor_base.domains.uptime_check.collector.fast_execute_script") as execute,
    ):
        result = UptimeCheckCollector(bk_biz_id=2)._fast_execute_script(
            "default", [{"ip": "127.0.0.1", "plat_id": -1}], ""
        )
    assert len(result["failed"]) == 1
    plugins.assert_not_called()
    execute.assert_not_called()


def test_grouping_uses_unique_ipv6_host_cloud_when_unspecified() -> None:
    """缺省管控区且 IPv6 唯一命中时，测试目标保留查到的真实管控区。"""
    host = make_host(7, 3)
    host.bk_host_innerip_v6 = "::1"
    with (
        patch("bk_monitor_base.domains.uptime_check.collector.get_host_by_ip", return_value=[host]) as query,
        patch("bk_monitor_base.domains.uptime_check.collector.host_queries.beat_plugin_status", return_value=[]),
    ):
        groups, errors = UptimeCheckCollector(bk_biz_id=2)._separate_hosts_by_system_and_path(
            "default", [{"ip": "::1"}]
        )
    assert query.call_args.kwargs["ips"] == [{"ip": "::1"}]
    assert errors == []
    assert groups[0]["hosts"] == [{"ip": "::1", "bk_cloud_id": 3}]


def test_same_host_backfilled_concurrently(sample_task: models.UptimeCheckTaskModel) -> None:
    """两个请求命中同一台主机时，后一个请求仍能正常部署。"""
    node = models.UptimeCheckNodeModel.objects.create(name="node", bk_biz_id=2, ip="127.0.0.1", plat_id=-1)
    sample_task.nodes.add(node)  # pyright: ignore[reportAttributeAccessIssue]

    def backfill(**kwargs: object) -> list[SimpleNamespace]:
        models.UptimeCheckNodeModel.objects.filter(pk=node.pk).update(bk_host_id=7)
        return [make_host(7, -1)]

    with patch.object(models.cmdb_api, "get_host_by_ip", side_effect=backfill):
        assert TaskManager(sample_task)._get_node_host_ids() == [7]


@pytest.mark.parametrize("new_host_id", [8, None])
def test_node_changed_during_lookup(sample_task: models.UptimeCheckTaskModel, new_host_id: int | None) -> None:
    """查 CMDB 期间切换管控区，即便新节点尚无主机 ID 也不能向旧目标下发。"""
    node = models.UptimeCheckNodeModel.objects.create(name="node", bk_biz_id=2, ip="127.0.0.1", plat_id=-1)

    def change_target(**kwargs: object) -> list[SimpleNamespace]:
        models.UptimeCheckNodeModel.objects.filter(pk=node.pk).update(bk_host_id=new_host_id, plat_id=0)
        return [make_host(7, -1)]

    with (
        patch.object(models.cmdb_api, "get_host_by_ip", side_effect=change_target),
        patch(
            "bk_monitor_base.domains.uptime_check.services.task_manager.host_queries.beat_plugin_status",
            return_value=[],
        ),
        patch.object(UptimeCheckCollector, "test", return_value={"success": [], "failed": []}) as execute,
        pytest.raises(TaskTestError, match="节点.*已变更"),
    ):
        TaskManager(sample_task).test(node_id_list=[node.pk])
    execute.assert_not_called()
    node.refresh_from_db()
    assert (node.bk_host_id, node.plat_id) == (new_host_id, 0)


@pytest.mark.parametrize(
    "host_id, cloud_id, label",
    [(8, -1, "unassigned"), (None, -1, "unassigned"), (None, 0, "direct"), (9, -1, "bk_host_id:9")],
)
def test_failure_label_across_clouds(
    sample_task: models.UptimeCheckTaskModel, host_id: int | None, cloud_id: int, label: str
) -> None:
    """失败结果优先看主机 ID，缺失时用 IP 和管控区，未知 ID 不得借用其他节点名。"""
    ip = "127.0.0.1"
    nodes = [
        models.UptimeCheckNodeModel.objects.create(name=name, bk_biz_id=2, ip=ip, plat_id=area, bk_host_id=pk)
        for name, area, pk in [("direct", 0, 7), ("unassigned", -1, 8)]
    ]
    result = {"ip": ip, "bk_cloud_id": cloud_id, "bk_host_id": host_id, "log_content": '{"error_code":1101}'}
    with (
        patch(
            "bk_monitor_base.domains.uptime_check.services.task_manager.host_queries.beat_plugin_status",
            return_value=[],
        ),
        patch.object(UptimeCheckCollector, "test", return_value={"success": [result], "failed": []}),
        pytest.raises(TaskTestError, match=f"node:{label},"),
    ):
        TaskManager(sample_task).test(node_id_list=[n.pk for n in nodes])
