from datetime import datetime, timezone

import pytest
from rest_framework.exceptions import PermissionDenied, ValidationError
from test_denoise import params

FILTERS = {
    "rule_name": "Redis 压测降噪",
    "alert_start_time": "2026-09-01T08:00:00+08:00",
    "alert_end_time": "2026-11-01T08:00:00+08:00",
}


def test_history_filters_survive_web_and_transport_validation(boundary, transport):
    resource = transport.resource
    resource.client_operation = "list_decisions"

    def forward(payload):
        serializer = resource.RequestSerializer(data=payload)
        serializer.is_valid(raise_exception=True)
        return resource.perform_request(serializer.validated_data)

    boundary.api.bk_incident.list_denoise_decisions.side_effect = forward
    serializer = boundary.web.DenoiseQuerySerializer(data={**params(), **FILTERS})
    serializer.is_valid(raise_exception=True)
    result = boundary.web.ListDenoiseDecisionsResource().perform_request(serializer.validated_data)
    assert result == {"items": []}
    payload = transport.client.denoise.list_decisions.call_args.kwargs["data"]
    assert payload["rule_name"] == FILTERS["rule_name"]
    for key, expected in [
        ("alert_start_time", datetime(2026, 9, 1, tzinfo=timezone.utc)),
        ("alert_end_time", datetime(2026, 11, 1, tzinfo=timezone.utc)),
    ]:
        assert datetime.fromisoformat(payload[key]) == expected
    assert payload["scope_id"] == "bkcc_2" and payload["bk_tenant_id"] == "tenant-a"
    assert payload["alert_source"] == "bk_monitor" and "bk_biz_id" not in payload


@pytest.mark.parametrize(
    "extra",
    [
        {"alert_start_time": FILTERS["alert_start_time"]},
        {"alert_end_time": FILTERS["alert_end_time"]},
        {"alert_start_time": FILTERS["alert_start_time"], "alert_end_time": FILTERS["alert_start_time"]},
        {"alert_start_time": FILTERS["alert_end_time"], "alert_end_time": FILTERS["alert_start_time"]},
        {"alert_start_time": None, "alert_end_time": FILTERS["alert_end_time"]},
        {"alert_start_time": "invalid", "alert_end_time": FILTERS["alert_end_time"]},
        {"rule_name": "x" * 1025},
    ],
)
def test_invalid_history_filters_rejected_at_permission_entry(boundary, extra):
    boundary.request.data = {**params(), **extra}
    view = type("View", (), {"action": "denoise_decisions"})()
    with pytest.raises(ValidationError):
        boundary.web.DenoiseReadPermission().has_permission(boundary.request, view)
    boundary.api.bk_incident.list_denoise_decisions.assert_not_called()
    boundary.iam.is_allowed.assert_not_called()


def test_history_accepts_rule_name_length_boundary(boundary):
    assert boundary.web.DenoiseQuerySerializer(data={**params(), "rule_name": "x" * 1024}).is_valid()


@pytest.mark.parametrize(
    "extra",
    [
        {"rule_name": FILTERS["rule_name"]},
        {"alert_start_time": FILTERS["alert_start_time"]},
        {"alert_end_time": FILTERS["alert_end_time"]},
        {key: value for key, value in FILTERS.items() if key != "rule_name"},
        FILTERS,
    ],
)
def test_batch_latest_rejects_new_filters_before_forwarding(boundary, extra):
    boundary.request.data = {**params(), **extra}
    view = type("View", (), {"action": "alert_denoise_decisions"})()
    with pytest.raises(ValidationError):
        boundary.web.DenoiseReadPermission().has_permission(boundary.request, view)
    boundary.api.bk_incident.get_alert_denoise_decisions.assert_not_called()


@pytest.mark.parametrize("denial", ["share_token", "business", "tenant", "iam"])
def test_history_filters_do_not_bypass_authorization(boundary, denial):
    if denial == "share_token":
        boundary.request.token = "synthetic-share-token"
    elif denial == "business":
        boundary.request.biz_id = 3
    elif denial == "tenant":
        boundary.spaces.get_space_detail.return_value.bk_tenant_id = "other"
    else:
        boundary.iam.is_allowed.return_value = False
    serializer = boundary.web.DenoiseQuerySerializer(data={**params(), **FILTERS})
    serializer.is_valid(raise_exception=True)
    with pytest.raises(PermissionDenied):
        boundary.web.ListDenoiseDecisionsResource().perform_request(serializer.validated_data)
    boundary.api.bk_incident.list_denoise_decisions.assert_not_called()
