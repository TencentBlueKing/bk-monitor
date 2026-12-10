from apm_web.metric.resources import HostInstanceDetailListResource
from monitor_web.collecting.constant import CollectStatus


def test_add_status_skips_nodeman_and_maps_status(mocker):
    def fake_get_agent_status(bk_biz_id, hosts, data, check_nodeman=True):
        assert bk_biz_id == 2
        assert check_nodeman is False
        assert [host.bk_host_id for host in hosts] == [1, 2]
        data[1]["status"] = 0
        data[2]["status"] = 3

    agent = mocker.patch(
        "apm_web.metric.resources.resource.performance.search_host_metric.get_agent_status",
        side_effect=fake_get_agent_status,
    )
    hosts = {
        1: {"bk_host_id": 1, "bk_host_innerip": "127.0.0.1", "bk_cloud_id": 0, "status": CollectStatus.NODATA},
        2: {"bk_host_id": 2, "bk_host_innerip": "127.0.0.2", "bk_cloud_id": 0, "status": CollectStatus.NODATA},
    }

    HostInstanceDetailListResource().add_status(2, hosts)

    agent.assert_called_once()
    assert hosts[1]["status"] == CollectStatus.SUCCESS
    assert hosts[2]["status"] == CollectStatus.NODATA


def test_add_status_degrades_to_nodata_on_query_error(mocker):
    mocker.patch(
        "apm_web.metric.resources.resource.performance.search_host_metric.get_agent_status",
        side_effect=RuntimeError("uq unavailable"),
    )
    hosts = {
        1: {"bk_host_id": 1, "bk_host_innerip": "127.0.0.1", "bk_cloud_id": 0, "status": CollectStatus.NODATA},
    }

    HostInstanceDetailListResource().add_status(2, hosts)

    assert hosts[1]["status"] == CollectStatus.NODATA


def test_add_status_skips_empty_hosts(mocker):
    agent = mocker.patch("apm_web.metric.resources.resource.performance.search_host_metric.get_agent_status")

    HostInstanceDetailListResource().add_status(2, {})

    agent.assert_not_called()
