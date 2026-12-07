import copy
import json
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pika
from django.test import SimpleTestCase
from elasticsearch_dsl.utils import AttrDict

from alarm_backends.core.storage.rabbitmq import RabbitMQClient
from alarm_backends.service.access.incident.processor import AccessIncidentProcess
from bkmonitor.documents.incident import IncidentDocument
from constants.incident import ASSIGNEE_SOURCE_KEY, BKFARA_NOTICE_SOURCE, CMDB_HOST_ASSIGNEE_SOURCE, NOTICE_SOURCE_KEY
from core.errors.incident import IncidentNotFoundError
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


class TestIncidentDeliveryFailure(SimpleTestCase):
    def run_delivery(self, body, handler, preserve=None, ack_error=None):
        processor = object.__new__(AccessIncidentProcess)
        processor.queue_name = "synthetic.incident"
        processor.handle_sync_info = handler
        processor.client = Mock()
        if preserve is not None:
            processor.client.preserve_failed_message.side_effect = preserve
        channel = Mock()
        channel.basic_ack.side_effect = ack_error
        properties = pika.BasicProperties(message_id="synthetic-event")
        processor.client.start_consuming.side_effect = lambda queue, callback: callback(
            channel, SimpleNamespace(delivery_tag=3), properties, body
        )
        return processor, channel, properties

    def test_success_acknowledges_without_archiving(self):
        p, ch, _ = self.run_delivery(json.dumps(incident_event()), Mock())
        p.process()
        ch.basic_ack.assert_called_once_with(3)
        p.client.preserve_failed_message.assert_not_called()

    def test_failure_is_preserved_before_ack_and_is_not_replayed(self):
        body = json.dumps(incident_event())
        calls = []
        handler = Mock(side_effect=RuntimeError("synthetic failure"))
        p, ch, properties = self.run_delivery(body, handler, lambda *args: calls.append("preserved"))
        ch.basic_ack.side_effect = lambda tag: calls.append("ack")
        p.process()
        self.assertEqual(calls, ["preserved", "ack"])
        handler.assert_called_once()
        p.client.preserve_failed_message.assert_called_once_with(p.queue_name, body, properties, "RuntimeError")

    def test_failed_handoff_does_not_ack_and_closes_connection(self):
        p, ch, _ = self.run_delivery("{}", Mock(side_effect=ValueError()), RuntimeError("broker unavailable"))
        with self.assertRaisesRegex(RuntimeError, "broker unavailable"):
            p.process()
        ch.basic_ack.assert_not_called()
        p.client.connection.close.assert_called_once()

    def test_invalid_payload_is_preserved_without_calling_handler(self):
        for body in (b"invalid-json", b"[]", b"null"):
            with self.subTest(body=body):
                handler = Mock()
                p, ch, _ = self.run_delivery(body, handler)
                p.process()
                handler.assert_not_called()
                self.assertEqual(p.client.preserve_failed_message.call_args.args[1], body)
                ch.basic_ack.assert_called_once_with(3)

    def test_unknown_operation_cannot_be_acknowledged_as_success(self):
        p = object.__new__(AccessIncidentProcess)
        with self.assertRaisesRegex(ValueError, "Unsupported"):
            p.handle_sync_info({"sync_type": "unsupported"})

    def test_ack_failure_releases_unacknowledged_delivery(self):
        p, _, _ = self.run_delivery("{}", Mock(), ack_error=RuntimeError("ack interrupted"))
        with self.assertRaisesRegex(RuntimeError, "ack interrupted"):
            p.process()
        p.client.connection.close.assert_called_once()


class TestFailedMessagePreservation(SimpleTestCase):
    def setUp(self):
        self.client = object.__new__(RabbitMQClient)
        self.client.connection = Mock()
        self.channel = self.client.connection.channel.return_value
        self.channel.basic_publish.return_value = None

    def test_persistent_confirmed_copy_keeps_original_body_without_expiration(self):
        original = pika.BasicProperties(headers={"trace": "synthetic"}, delivery_mode=1, expiration="1", message_id="m")
        body = b'{"synthetic":true}'
        self.client.preserve_failed_message("synthetic.incident", body, original, "ValueError")
        self.channel.queue_declare.assert_called_once_with(queue="synthetic.incident.failed", durable=True)
        self.channel.confirm_delivery.assert_called_once()
        call = self.channel.basic_publish.call_args.kwargs
        self.assertTrue(call["mandatory"])
        self.assertEqual(call["body"], body)
        self.assertEqual(call["routing_key"], "synthetic.incident.failed")
        self.assertEqual(call["properties"].delivery_mode, 2)
        self.assertIsNone(call["properties"].expiration)
        self.assertEqual(call["properties"].headers["failure_type"], "ValueError")
        self.assertEqual(call["properties"].message_id, "m")
        self.assertEqual(original.headers, {"trace": "synthetic"})
        self.assertEqual(original.expiration, "1")
        self.channel.close.assert_called_once()

    def test_declare_confirm_and_publish_failures_propagate(self):
        for method in ("queue_declare", "confirm_delivery", "basic_publish"):
            with self.subTest(method=method):
                self.setUp()
                getattr(self.channel, method).side_effect = RuntimeError("broker failure")
                with self.assertRaisesRegex(RuntimeError, "broker failure"):
                    self.client.preserve_failed_message("synthetic.incident", b"body", None, "ValueError")
                self.channel.close.assert_called_once()

    def test_explicit_negative_confirmation_propagates(self):
        self.channel.basic_publish.return_value = False
        with self.assertRaisesRegex(RuntimeError, "not confirmed"):
            self.client.preserve_failed_message("synthetic.incident", b"body", None, "ValueError")


class TestIncidentAccessFailurePropagation(SimpleTestCase):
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

    def test_core_storage_failure_is_not_swallowed(self):
        self.bulk.side_effect = RuntimeError("storage unavailable")
        for operation in ("create", "update"):
            with self.subTest(operation=operation):
                event = incident_event()
                document = IncidentDocument(incident_id=17, status="abnormal", extra_info={})
                with patch.object(IncidentDocument, "get", return_value=document):
                    with self.assertRaisesRegex(RuntimeError, "storage unavailable"):
                        getattr(self.p, f"{operation}_incident")(event)
        self.record_create.assert_not_called()
        self.record_update.assert_not_called()

    def test_failure_in_access_stages_reaches_durable_handoff(self):
        for operation in ("create", "update"):
            for stage in ("generate_handlers", "generate_assignees", "bulk_create"):
                with self.subTest(operation=operation, stage=stage):
                    event = incident_event()
                    event["sync_type"] = operation
                    document = IncidentDocument(incident_id=17, status="abnormal", extra_info={})
                    body = json.dumps(event)
                    client = Mock()
                    channel = Mock()
                    self.p.client = client
                    self.p.queue_name = "synthetic.incident"
                    client.start_consuming.side_effect = lambda queue, callback: callback(
                        channel, SimpleNamespace(delivery_tag=5), None, body
                    )
                    with patch.object(IncidentDocument, "get", return_value=document):
                        with patch.object(IncidentDocument, stage, side_effect=RuntimeError("synthetic failure")):
                            self.p.process()
                    client.preserve_failed_message.assert_called_once_with(
                        "synthetic.incident", body, None, "RuntimeError"
                    )
                    channel.basic_ack.assert_called_once_with(5)

    def test_assignee_generation_failure_is_not_swallowed(self):
        with patch.object(IncidentDocument, "generate_assignees", side_effect=AttributeError("synthetic")):
            with self.assertRaises(AttributeError):
                self.p.create_incident(incident_event())
        self.record_create.assert_not_called()

    def test_update_fallback_keeps_notice_configuration_and_original_payload(self):
        event = incident_event()
        event["sync_type"] = "update"
        original = copy.deepcopy(event)
        with patch.object(IncidentDocument, "get", side_effect=IncidentNotFoundError()):
            self.p.update_incident(event)
        self.assertEqual(event, original)
        self.assertTrue(self.record_create.call_args.kwargs["should_send_notice"])
        self.assertEqual(
            self.record_create.call_args.kwargs["notice_config"], original["incident_info"]["notice_config"]
        )

    def test_operation_record_failure_propagates_without_replaying(self):
        self.record_create.side_effect = RuntimeError("operation storage unavailable")
        with self.assertRaisesRegex(RuntimeError, "operation storage unavailable"):
            self.p.create_incident(incident_event())
        self.record_create.assert_called_once()
