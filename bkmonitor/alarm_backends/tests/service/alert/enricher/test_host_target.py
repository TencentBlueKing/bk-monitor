"""告警缺少 IP 时，从原始主机目标提取管控区。"""

from unittest.mock import Mock

import pytest

from alarm_backends.service.alert.enricher.dimension import StandardTranslateEnricher


@pytest.mark.parametrize(
    "target, expected",
    [
        ("127.0.0.1|-1", ("127.0.0.1", -1)),
        ("::1|-1", ("::1", -1)),
        ("::1|0", ("::1", 0)),
        ("::1|90000001", ("::1", 90000001)),
        ("::1", ("::1", None)),
        ("::1|-2", ("::1", None)),
        ("::1|invalid", ("::1", None)),
        ("invalid|-1", (None, None)),
    ],
)
def test_parse_host_target(target, expected):
    assert StandardTranslateEnricher.parse_host_target(target) == expected


def test_enrich_unassigned_host_only_adds_display_dimensions():
    alert = Mock(top_event={"target": "::1|-1"})
    StandardTranslateEnricher.enrich_host_target(alert, {"bk_target_ip", "bk_target_cloud_id"})

    assert {call.kwargs["key"]: call.kwargs["value"] for call in alert.add_dimension.call_args_list} == {
        "ip": "::1",
        "bk_cloud_id": -1,
    }
    assert alert.top_event == {"target": "::1|-1"}
