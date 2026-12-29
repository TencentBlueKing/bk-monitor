from bkmonitor.aiops.incident.ownership import format_host_detail


def test_host_detail_formats_topology_and_plain_reason_without_changing_root_link():
    reason = "timeout\n主机负责人：192.0.2.1（user1, user2）；2001:db8::1（user3）"
    expected = "timeout\n主机：192.0.2.1（user1, user2）；2001:db8::1（user3）"
    template = {"template": "{0} {1}", "elements": [["service", "origin"], reason]}
    detail = {"incident_reason": reason, "current_snapshot": {"content": {"incident_name_template": template}}}

    format_host_detail(detail)
    format_host_detail(detail)

    assert detail["incident_reason"] == expected
    display = detail["current_snapshot"]["content"]["incident_name_template"]
    assert display["elements"] == [["service", "origin"], expected]
    assert template["elements"][1] == reason


def test_host_detail_without_topology_supports_host_id_and_crlf():
    detail = {"incident_reason": "timeout\r\n主机负责人：42（user1）"}
    format_host_detail(detail)
    assert detail == {"incident_reason": "timeout\r\n主机：42（user1）"}


def test_host_detail_preserves_free_text_and_missing_or_incomplete_data():
    for reason in (
        None,
        "",
        "请联系主机负责人：user1",
        "主机负责人：待确认",
        "主机负责人：abc（值班）",
        "主机负责人：a.b（值班）",
        "主机负责人：192.0.2.1（user1）\n手写说明",
        "主机：192.0.2.1（user1）",
    ):
        detail = {"incident_reason": reason, "current_snapshot": None}
        format_host_detail(detail)
        assert detail["incident_reason"] == reason
    for elements in (None, [], [["service", "origin"]], [[], None]):
        detail = {"current_snapshot": {"content": {"incident_name_template": {"elements": elements}}}}
        format_host_detail(detail)
        assert "incident_reason" not in detail


def test_host_detail_preserves_ipv6_and_truncated_owner_text():
    detail = {"incident_reason": "主机负责人：2001:db8::1（user…"}
    format_host_detail(detail)
    assert detail["incident_reason"] == "主机：2001:db8::1（user…"
