"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.db import router, transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from bkmonitor.documents.alert import AlertDocument
from bkmonitor.models import Shield
from monitor_web.shield.resources.backend_resources import AddShieldResource, BulkAddAlertShieldResource


def _request_data(**dimension_config):
    return {
        "bk_biz_id": 1,
        "category": "alert",
        "begin_time": "2026-01-01 00:00:00",
        "end_time": "2026-01-01 01:00:00",
        "cycle_config": {"type": 1},
        "shield_notice": False,
        "dimension_config": dimension_config,
    }


@pytest.mark.parametrize(("method", "values"), [("neq", []), ("nreg", ["["])])
def test_alert_shield_rejects_invalid_conditions(method, values):
    conditions = [{"key": "host", "method": method, "value": values}]
    with pytest.raises(ValidationError):
        AddShieldResource().validate_request_data(_request_data(alert_id="a", dimension_conditions=conditions))
    with pytest.raises(ValidationError):
        BulkAddAlertShieldResource().validate_request_data(
            _request_data(alert_ids=["a", "b"], dimension_conditions=conditions)
        )
    with pytest.raises(ValidationError):
        BulkAddAlertShieldResource().validate_request_data(
            _request_data(alert_ids=["a", "b"], dimension_conditions_map={"b": conditions})
        )


@pytest.fixture
def alert_updates():
    alerts = [SimpleNamespace(id=key, strategy_id=1, severity=1, event=None, dimensions=[]) for key in ("a", "b")]
    now = timezone.now()
    with (
        patch.object(AlertDocument, "get", return_value=alerts[0]),
        patch.object(AlertDocument, "mget", return_value=alerts),
        patch.object(AlertDocument, "bulk_create") as update,
        patch("bkmonitor.utils.model_manager.get_global_user", return_value="tester"),
        patch(
            "monitor_web.shield.resources.backend_resources.handle_shield_time",
            return_value=(now, now + timedelta(hours=1)),
        ),
    ):
        yield update


@pytest.mark.django_db(databases="__all__")
@pytest.mark.parametrize("bulk", [False, True])
def test_alert_marked_only_after_outer_commit(alert_updates, bulk, django_capture_on_commit_callbacks):
    conditions = [{"key": "host", "method": "eq", "value": ["one"]}]
    if bulk:
        resource = BulkAddAlertShieldResource()
        data = _request_data(alert_ids=["a", "b"], dimension_conditions_map={"a": conditions})
    else:
        resource = AddShieldResource()
        data = _request_data(alert_id="a", dimension_conditions=conditions)

    alias = router.db_for_write(Shield)
    with django_capture_on_commit_callbacks(using=alias, execute=True) as callbacks:
        with transaction.atomic(using=alias):
            resource.request(**data)
            alert_updates.assert_not_called()
            transaction.set_rollback(True, using=alias)
    assert not callbacks
    alert_updates.assert_not_called()

    # 外层事务成功后，ES 写失败也不能让已生效的规则被重复提交。
    alert_updates.side_effect = RuntimeError("ES unavailable")
    with django_capture_on_commit_callbacks(using=alias, execute=True):
        with transaction.atomic(using=alias):
            result = resource.request(**data)
        alert_updates.assert_not_called()
    alert_updates.assert_called_once()
    documents = alert_updates.call_args.args[0]
    assert [doc.id for doc in documents] == (["a", "b"] if bulk else ["a"])
    assert all(doc.is_shielded for doc in documents)
    ids = result["ids"] if bulk else [result["id"]]
    assert len(ids) == len(documents)
    assert Shield.objects.get(pk=ids[0]).dimension_config["dimension_conditions"][0]["value"] == ["one"]


@pytest.mark.django_db(databases="__all__")
def test_second_shield_failure_rolls_back_batch(alert_updates, monkeypatch):
    save = Shield.save

    def fail_second(shield, *args, **kwargs):
        if shield.dimension_config["_alert_id"] == "b":
            raise RuntimeError("save failed")
        save(shield, *args, **kwargs)

    monkeypatch.setattr(Shield, "save", fail_second)
    count = Shield.objects.count()
    with pytest.raises(RuntimeError, match="save failed"):
        BulkAddAlertShieldResource().request(**_request_data(alert_ids=["a", "b"]))
    assert Shield.objects.count() == count
    alert_updates.assert_not_called()
