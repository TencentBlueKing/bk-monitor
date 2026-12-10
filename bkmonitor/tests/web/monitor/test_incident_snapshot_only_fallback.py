from copy import deepcopy
from unittest.mock import patch

from django.test import SimpleTestCase
from elasticsearch_dsl.utils import AttrDict

from alarm_backends.service.access.incident import processor as access
from bkmonitor.documents.incident import IncidentDocument, IncidentSnapshotDocument
from core.errors.incident import IncidentNotFoundError


class TestSnapshotOnlyFallback(SimpleTestCase):
    def test_graphless_create_and_missing_main_fallback_preserve_notice_policy(self):
        for operation, status, notify in (
            ("create", "recovering", True),
            ("update", "recovered", False),
            ("update", "recovered", True),
        ):
            with self.subTest(operation=operation, notify=notify):
                proc = object.__new__(access.AccessIncidentProcess)
                config = {
                    "operation": "fault_recovered" if operation == "update" else "fault_occurred",
                    "module": {"im": {"groups": ["test-group"]}},
                }
                notice = {
                    "sync_type": operation,
                    "notice_source": "bkfara",
                    "scope_id": "bkcc_7",
                    "bk_tenant_id": "system",
                    "incident_stage": "stage_new",
                    "incident_id": 321,
                    "rca_time": 1700000030,
                    "scope": {"bk_biz_ids": [7], "alerts": ["111"], "events": []},
                    "fpp_snapshot_id": "fpp:None",
                    "incident_info": {
                        "incident_name": "test",
                        "create_time": 1700000000,
                        "update_time": 1700000030,
                        "status": status,
                        "level": "ERROR",
                        "bk_biz_id": 7,
                        "labels": [],
                        "scope_id": "bkcc_7",
                        "send_notice": notify,
                        "notice_config": deepcopy(config),
                    },
                    "update_attributes": {"status": {"from": "recovering", "to": "recovered"}}
                    if operation == "update"
                    else {},
                }
                with (
                    patch.object(IncidentDocument, "get", side_effect=IncidentNotFoundError({"id": "test"})),
                    patch.object(IncidentSnapshotDocument, "bulk_create") as snapshots,
                    patch.object(IncidentDocument, "bulk_create") as documents,
                    patch.object(proc, "update_alert_incident_relations", return_value={}),
                    patch.object(access.StrategyCacheManager, "get_strategy_by_ids", return_value=[]),
                    patch.object(access, "api"),
                    patch.object(access.IncidentOperationManager, "record_create_incident") as created,
                ):
                    original = deepcopy(notice)
                    if operation == "create":
                        proc.create_incident(notice)
                    else:
                        proc.update_incident(notice)
                    snapshots.assert_called_once()
                    snapshot = snapshots.call_args.args[0][0]
                    self.assertEqual(snapshot.content.to_dict()["incident_alerts"], [{"id": "111"}])
                    self.assertEqual(snapshot.fpp_snapshot_id, "fpp:None")
                    documents.assert_called_once()
                    document = documents.call_args.args[0][0]
                    self.assertIsInstance(document.extra_info, AttrDict)
                    self.assertEqual(document.id, "1700000000321")
                    self.assertEqual(document.status, status)
                    self.assertEqual(document.end_time, 1700000030 if operation == "update" else None)
                    self.assertEqual(document.alert_count, 1)
                    created.assert_called_once()
                    self.assertIs(created.call_args.kwargs["should_send_notice"], notify)
                    self.assertEqual(created.call_args.kwargs["notice_config"], config)
                    self.assertEqual(notice, original)
                    # A second materialization that loses ES CREATE must not announce creation again.
                    documents.side_effect = RuntimeError("version_conflict_engine_exception")
                    proc.create_incident(deepcopy(original))
                    created.assert_called_once()
