from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.test import SimpleTestCase
from elasticsearch_dsl.utils import AttrDict

from alarm_backends.service.access.incident.processor import AccessIncidentProcess
from bkmonitor.documents.incident import IncidentDocument
from constants.incident import ASSIGNEE_SOURCE_KEY, BKFARA_NOTICE_SOURCE, CMDB_HOST_ASSIGNEE_SOURCE, NOTICE_SOURCE_KEY
from tests.web.monitor.test_access_incident_processor import _FakeSnapshotDocument


def incident_event():
    return {
        "sync_type": "create",
        "incident_id": 17,
        "notice_source": "bkfara",
        "rca_time": 1700000000,
        "fpp_snapshot_id": "fpp:None",
        "scope": {"bk_biz_ids": [], "alerts": [], "events": []},
        "incident_info": {
            "incident_name": "synthetic incident",
            "status": "abnormal",
            "level": "ERROR",
            "bk_biz_id": 0,
            "create_time": 1700000000,
            "update_time": 1700000010,
            "send_notice": True,
            "notice_config": {"module": {}},
        },
        "update_attributes": {},
    }


class TestIncidentEsMetadata(SimpleTestCase):
    def setUp(self):
        self.p = object.__new__(AccessIncidentProcess)
        self.p.actions = []
        self.p.check_incident_actions = lambda _: False
        self.p.update_alert_incident_relations = Mock(return_value={})
        self.p.generate_incident_labels = Mock()
        self.p.generate_alert_operations = Mock()
        self.p.update_remote_incident_detail = Mock()
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(
            patch("alarm_backends.service.access.incident.processor.IncidentSnapshotDocument", _FakeSnapshotDocument)
        )
        self.stack.enter_context(
            patch(
                "alarm_backends.service.access.incident.processor.IncidentSnapshot",
                return_value=SimpleNamespace(alert_entity_mapping={}),
            )
        )
        self.bulk = self.stack.enter_context(patch.object(IncidentDocument, "bulk_create"))
        self.record_create = self.stack.enter_context(
            patch("alarm_backends.service.access.incident.processor.IncidentOperationManager.record_create_incident")
        )
        self.record_update = self.stack.enter_context(
            patch("alarm_backends.service.access.incident.processor.IncidentOperationManager.record_update_incident")
        )

    def test_real_es_document_create_reaches_notice_recording(self):
        event = incident_event()
        self.p.create_incident(event)
        document = self.bulk.call_args.args[0][0]
        self.assertIsInstance(document.extra_info, AttrDict)
        self.record_create.assert_called_once()
        self.assertTrue(self.record_create.call_args.kwargs["should_send_notice"])

    def test_real_es_document_update_preserves_cmdb_owners_and_notifies(self):
        event = incident_event()
        event["sync_type"] = "update"
        event["incident_info"].update(
            assignees=["synthetic-owner"], extra_info={ASSIGNEE_SOURCE_KEY: CMDB_HOST_ASSIGNEE_SOURCE}
        )
        event["update_attributes"] = {"assignees": {"from": [], "to": ["synthetic-owner"]}}
        document = IncidentDocument(
            incident_id=17, status="abnormal", extra_info={NOTICE_SOURCE_KEY: BKFARA_NOTICE_SOURCE}
        )
        with patch.object(IncidentDocument, "get", return_value=document):
            self.p.update_incident(event)
        self.assertIsInstance(document.extra_info, AttrDict)
        self.assertEqual(list(document.assignees), ["synthetic-owner"])
        self.assertTrue(self.record_update.call_args.kwargs["notify_assignee_change"])
