from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase, override_settings

from alarm_backends.service.access.incident.processor import AccessIncidentProcess
from bkmonitor.aiops.incident.notice import IncidentNoticeHelper
from bkmonitor.aiops.incident.operation import IncidentOperationManager
from bkmonitor.documents.incident import IncidentDocument
from constants.action import NoticeWay
from constants.incident import (
    ASSIGNEE_SOURCE_KEY,
    BKFARA_NOTICE_SOURCE,
    CMDB_HOST_ASSIGNEE_SOURCE,
    HOST_OWNER_DIRECT_NOTICE_KEY,
    HOST_OWNERSHIP_EVENT_ID_KEY,
    HOST_OWNERSHIP_REVISION_KEY,
    IncidentOperationType,
    NOTICE_SOURCE_KEY,
)
from tests.web.monitor.test_access_incident_processor import (
    TestAccessIncidentProcessor as AccessFixtures,
    _FakeIncidentDocument,
    _FakeSnapshotDocument,
)


class TestHostOwnershipDocument(SimpleTestCase):
    def test_event_revision_round_trips_through_es_object_field(self):
        incident = IncidentDocument(extra_info={NOTICE_SOURCE_KEY: BKFARA_NOTICE_SOURCE})
        event = {
            NOTICE_SOURCE_KEY: BKFARA_NOTICE_SOURCE,
            "incident_info": {"extra_info": {ASSIGNEE_SOURCE_KEY: None}},
            "event_id": "ownership-reset",
            "aggregate_revision": 2,
        }
        self.assertFalse(AccessIncidentProcess.duplicate_host_ownership_event(event, incident))
        AccessIncidentProcess.remember_host_ownership_event(event, incident)
        self.assertEqual(incident.extra_info[HOST_OWNERSHIP_REVISION_KEY], 2)
        self.assertTrue(AccessIncidentProcess.duplicate_host_ownership_event(event, incident))

    def test_snapshot_refresh_preserves_explicit_bkfara_host_owners(self):
        incident = IncidentDocument(
            assignees=["host-owner"],
            extra_info={NOTICE_SOURCE_KEY: BKFARA_NOTICE_SOURCE, ASSIGNEE_SOURCE_KEY: CMDB_HOST_ASSIGNEE_SOURCE},
        )
        snapshot = SimpleNamespace(
            alert_entity_mapping={"a": SimpleNamespace(id="a", entity=SimpleNamespace(is_root=True))}
        )
        incident.generate_assignees(snapshot, alert_docs={"a": SimpleNamespace(assignee=["alert-owner"])})
        self.assertEqual(list(incident.assignees), ["host-owner"])
        incident.generate_assignees(SimpleNamespace(alert_entity_mapping={}))
        self.assertEqual(list(incident.assignees), ["host-owner"])

    def test_unmarked_or_legacy_sources_keep_original_alert_owner_rules(self):
        for extra_info in (
            {},
            {NOTICE_SOURCE_KEY: BKFARA_NOTICE_SOURCE},
            {NOTICE_SOURCE_KEY: "bkdata", ASSIGNEE_SOURCE_KEY: CMDB_HOST_ASSIGNEE_SOURCE},
        ):
            with self.subTest(extra_info=extra_info):
                incident = IncidentDocument(assignees=["host-owner"], extra_info=extra_info)
                snapshot = SimpleNamespace(
                    alert_entity_mapping={"a": SimpleNamespace(id="a", entity=SimpleNamespace(is_root=True))}
                )
                incident.generate_assignees(snapshot, alert_docs={"a": SimpleNamespace(assignee=["alert-owner"])})
                self.assertEqual(list(incident.assignees), ["alert-owner"])

    def test_marker_requires_nonempty_valid_incoming_owner_list(self):
        for owners in ([], None, "host-owner", [None], [" "]):
            with self.subTest(owners=owners):
                document = SimpleNamespace(assignees=["old-owner"], extra_info={})
                sync = {
                    NOTICE_SOURCE_KEY: BKFARA_NOTICE_SOURCE,
                    "incident_info": {
                        "assignees": owners,
                        "extra_info": {ASSIGNEE_SOURCE_KEY: CMDB_HOST_ASSIGNEE_SOURCE},
                    },
                }
                self.assertFalse(AccessIncidentProcess.apply_bkfara_host_ownership(sync, document))
                self.assertEqual(document.assignees, ["old-owner"])

    def test_non_bkfara_message_cannot_claim_host_ownership_with_nested_source_marker(self):
        incident = IncidentDocument(
            assignees=["injected-owner"],
            extra_info={NOTICE_SOURCE_KEY: BKFARA_NOTICE_SOURCE, ASSIGNEE_SOURCE_KEY: CMDB_HOST_ASSIGNEE_SOURCE},
        )
        self.assertFalse(AccessIncidentProcess.apply_bkfara_host_ownership({NOTICE_SOURCE_KEY: "bkdata"}, incident))
        snapshot = SimpleNamespace(
            alert_entity_mapping={"a": SimpleNamespace(id="a", entity=SimpleNamespace(is_root=True))}
        )
        incident.generate_assignees(snapshot, alert_docs={"a": SimpleNamespace(assignee=["alert-owner"])})
        self.assertEqual(list(incident.assignees), ["alert-owner"])


class TestHostOwnershipAccess(SimpleTestCase):
    setUp = AccessFixtures.setUp
    _base_sync_info = AccessFixtures._base_sync_info

    def _host_sync_info(self):
        sync = self._base_sync_info()
        sync[NOTICE_SOURCE_KEY] = BKFARA_NOTICE_SOURCE
        sync["incident_info"].update(
            {
                "assignees": ["host-owner"],
                "incident_reason": "disk full\n主机负责人：192.0.2.1（host-owner）",
                "extra_info": {ASSIGNEE_SOURCE_KEY: CMDB_HOST_ASSIGNEE_SOURCE},
                "send_notice": True,
            }
        )
        return sync

    def test_duplicate_or_older_host_event_cannot_override_new_owner_or_resend(self):
        incident = _FakeIncidentDocument(
            incident_id=1001,
            assignees=["new-owner"],
            status="recovering",
            extra_info={
                NOTICE_SOURCE_KEY: BKFARA_NOTICE_SOURCE,
                ASSIGNEE_SOURCE_KEY: CMDB_HOST_ASSIGNEE_SOURCE,
                HOST_OWNERSHIP_EVENT_ID_KEY: "event-2",
                HOST_OWNERSHIP_REVISION_KEY: 2,
            },
        )
        for event_id, revision in (("event-2", 2), ("event-1", 1)):
            sync = self._host_sync_info()
            sync.update(
                event_id=event_id,
                aggregate_revision=revision,
                update_attributes={
                    "assignees": {"from": [], "to": ["host-owner"]},
                    "status": {"from": "recovering", "to": "abnormal"},
                },
            )
            with (
                self.subTest(event_id=event_id),
                patch("alarm_backends.service.access.incident.processor.IncidentDocument.get", return_value=incident),
                patch(
                    "alarm_backends.service.access.incident.processor.IncidentOperationManager.record_update_incident"
                ) as record,
                patch(
                    "alarm_backends.service.access.incident.processor.IncidentSnapshotDocument.bulk_create"
                ) as snapshot,
            ):
                self.processor.update_incident(sync)
                self.assertEqual(incident.assignees, ["new-owner"])
                self.assertEqual(incident.status, "recovering")
                record.assert_not_called()
                snapshot.assert_not_called()

    @patch("alarm_backends.service.access.incident.processor.api")
    @patch("alarm_backends.service.access.incident.processor.IncidentSnapshot")
    @patch("alarm_backends.service.access.incident.processor.IncidentSnapshotDocument", _FakeSnapshotDocument)
    @patch("alarm_backends.service.access.incident.processor.IncidentDocument", _FakeIncidentDocument)
    @patch("alarm_backends.service.access.incident.processor.IncidentOperationManager.record_create_incident")
    def test_host_create_preserves_owner_through_writeback_and_notice(self, record, snapshot, api):
        snapshot.side_effect = lambda payload: SimpleNamespace(alert_entity_mapping={})
        with patch.object(_FakeIncidentDocument, "generate_assignees", IncidentDocument.generate_assignees):
            sync = self._host_sync_info()
            sync.update(event_id="create-event", bk_tenant_id="tenant-a")
            sync["incident_info"]["scope_id"] = "bkcc_132"
            expected_key = self.processor.notice_event_key(sync)
            self.processor.create_incident(sync)
        self.assertEqual(record.call_args.kwargs["notice_event_key"], expected_key)
        self.assertEqual(sync["incident_info"]["scope_id"], "bkcc_132")
        self.assertEqual(api.bk_incident.update_incident_detail.call_args.kwargs["assignees"], ["host-owner"])
        self.assertTrue(record.call_args.kwargs["should_send_notice"])
        self.assertEqual(record.call_args.kwargs["assignees"], ["host-owner"])
        self.assertIn("主机负责人", record.call_args.kwargs["incident_document"].incident_reason)
        api.bkdata.update_incident_detail.assert_not_called()

    @patch("alarm_backends.service.access.incident.processor.api")
    @patch("alarm_backends.service.access.incident.processor.IncidentSnapshot")
    @patch("alarm_backends.service.access.incident.processor.IncidentSnapshotDocument", _FakeSnapshotDocument)
    @patch("alarm_backends.service.access.incident.processor.IncidentOperationManager.record_update_incident")
    def test_host_update_replaces_existing_es_owners_and_notifies_even_from_unassigned(self, record, snapshot, api):
        snapshot.side_effect = lambda payload: SimpleNamespace(alert_entity_mapping={})
        incident = _FakeIncidentDocument(**self._base_sync_info()["incident_info"], incident_id=1001)
        sync = self._host_sync_info()
        sync["update_attributes"] = {"assignees": {"from": [], "to": ["host-owner"]}}
        with (
            patch("alarm_backends.service.access.incident.processor.IncidentDocument.get", return_value=incident),
            patch("alarm_backends.service.access.incident.processor.IncidentDocument.bulk_create"),
            patch.object(_FakeIncidentDocument, "generate_assignees", IncidentDocument.generate_assignees),
        ):
            self.processor.update_incident(sync)
        self.assertEqual(incident.assignees, ["host-owner"])
        self.assertEqual(api.bk_incident.update_incident_detail.call_args.kwargs["assignees"], ["host-owner"])
        self.assertTrue(record.call_args.kwargs["notify_assignee_change"])
        self.assertTrue(record.call_args.kwargs["should_send_notice"])
        self.assertIn("主机负责人", incident.incident_reason)


class TestHostOwnershipNotice(SimpleTestCase):
    def test_enabled_personal_channel_includes_host_owner_with_explicit_receivers(self):
        incident = SimpleNamespace(
            assignees=["host-owner"],
            extra_info={NOTICE_SOURCE_KEY: BKFARA_NOTICE_SOURCE, ASSIGNEE_SOURCE_KEY: CMDB_HOST_ASSIGNEE_SOURCE},
        )
        targets = IncidentNoticeHelper._get_configured_notice_targets(
            incident,
            {
                HOST_OWNER_DIRECT_NOTICE_KEY: True,
                "module": {
                    "im": {"is_select": True, "receivers": ["configured-user"]},
                    "email": {"is_select": False, "users": ["disabled-user"]},
                    "group_robot": {"is_select": True, "chat_ids": ["chat-1"]},
                },
            },
        )
        self.assertEqual(targets[0]["receivers"], ["configured-user", "host-owner"])
        self.assertEqual(targets[1]["receivers"], ["chat-1"])
        self.assertEqual(len(targets), 2)

    def test_host_direct_notice_requires_explicit_opt_in_after_group_expansion(self):
        incident = SimpleNamespace(
            assignees=["owner", "backup"],
            extra_info={NOTICE_SOURCE_KEY: BKFARA_NOTICE_SOURCE, ASSIGNEE_SOURCE_KEY: CMDB_HOST_ASSIGNEE_SOURCE},
        )
        for flag in ({}, {HOST_OWNER_DIRECT_NOTICE_KEY: False}, {HOST_OWNER_DIRECT_NOTICE_KEY: "true"}):
            with self.subTest(flag=flag):
                channels = {
                    key: {"is_select": True, "users": ["owner", "other"], "groups": ["incident-owner"]}
                    for key in ("im", "sms", "email", "voice_call")
                }
                channels["group_robot"] = {"is_select": True, "chat_ids": ["chat"]}
                targets = IncidentNoticeHelper._get_configured_notice_targets(incident, {**flag, "module": channels})
                self.assertEqual([target["receivers"] for target in targets], [["other"]] * 4 + [["chat"]])
                self.assertEqual(incident.assignees, ["owner", "backup"])

    def test_legacy_owner_only_notice_skips_delivery(self):
        incident = SimpleNamespace(
            assignees=["owner"],
            extra_info={NOTICE_SOURCE_KEY: BKFARA_NOTICE_SOURCE, ASSIGNEE_SOURCE_KEY: CMDB_HOST_ASSIGNEE_SOURCE},
        )
        config = {"module": {"im": {"is_select": True, "receivers": ["owner"]}}}
        with patch.object(IncidentNoticeHelper, "_personal_im_channel") as channel:
            self.assertEqual(
                IncidentNoticeHelper.send_incident_notice(incident, notice_config=config, user_ids=["owner"]), {}
            )
            channel.assert_not_called()

    def test_unmarked_incident_does_not_add_new_recipients(self):
        incident = SimpleNamespace(assignees=["host-owner"], extra_info={NOTICE_SOURCE_KEY: BKFARA_NOTICE_SOURCE})
        targets = IncidentNoticeHelper._get_configured_notice_targets(
            incident, {"module": {"im": {"is_select": True, "users": ["configured-user"]}}}
        )
        self.assertEqual(targets[0]["receivers"], ["configured-user"])

    @override_settings(ENABLE_BK_INCIDENT_NOTICE=True)
    def test_only_explicit_host_owner_updates_can_send_update_notices(self):
        for marker, key, enabled, expected in (
            (True, "assignees", True, 1),
            (False, "assignees", True, 0),
            (True, "level", True, 0),
            (True, "assignees", False, 0),
        ):
            with (
                self.subTest(marker=marker, key=key, enabled=enabled),
                patch("bkmonitor.aiops.incident.operation.IncidentOperationDocument.bulk_create"),
                patch.object(IncidentOperationManager, "_send_incident_notice") as send,
            ):
                IncidentOperationManager.record_update_incident(
                    1001,
                    1710000000,
                    key,
                    "ERROR" if key == "level" else [],
                    "WARN" if key == "level" else ["host-owner"],
                    should_send_notice=enabled,
                    notify_assignee_change=marker,
                    incident_document=SimpleNamespace(assignees=["host-owner"]),
                )
                self.assertEqual(send.call_count, expected)
                if expected:
                    self.assertEqual(send.call_args.args[1], IncidentOperationType.UPDATE)


class TestHostOwnershipReviewRegressions(TestHostOwnershipAccess):
    def _run_update(self, sync, incident, record=None, alert_owners=None):
        from unittest.mock import Mock

        record = record or Mock()
        with (
            patch("alarm_backends.service.access.incident.processor.api") as api,
            patch(
                "alarm_backends.service.access.incident.processor.IncidentSnapshot",
                side_effect=lambda payload: SimpleNamespace(
                    alert_entity_mapping={"alert": SimpleNamespace(id="alert", entity=SimpleNamespace(is_root=True))}
                    if alert_owners
                    else {}
                ),
            ),
            patch("alarm_backends.service.access.incident.processor.IncidentSnapshotDocument", _FakeSnapshotDocument),
            patch("alarm_backends.service.access.incident.processor.IncidentDocument.get", return_value=incident),
            patch("alarm_backends.service.access.incident.processor.IncidentDocument.bulk_create"),
            patch(
                "alarm_backends.service.access.incident.processor.IncidentOperationManager.record_update_incident",
                record,
            ),
            patch.object(_FakeIncidentDocument, "generate_assignees", IncidentDocument.generate_assignees),
            patch.object(
                _FakeIncidentDocument,
                "get_alert_document",
                return_value=SimpleNamespace(assignee=alert_owners),
                create=True,
            ),
        ):
            self.processor.update_incident(sync)
        return record, api

    def _existing(self):
        incident = _FakeIncidentDocument(**self._base_sync_info()["incident_info"], incident_id=1001)
        incident.assignees = ["saved-owner"]
        incident.extra_info = {NOTICE_SOURCE_KEY: BKFARA_NOTICE_SOURCE, ASSIGNEE_SOURCE_KEY: CMDB_HOST_ASSIGNEE_SOURCE}
        return incident

    def _reason_update(self):
        sync = self._base_sync_info()
        sync[NOTICE_SOURCE_KEY] = BKFARA_NOTICE_SOURCE
        sync.update(operation="fault_updated", sync_type="update", update_attributes={})
        sync["incident_info"]["incident_reason"] = "updated analysis"
        return sync

    def test_analysis_refresh_without_owner_delta_updates_reason_silently(self):
        for has_owner in (True, False):
            with self.subTest(has_owner=has_owner):
                incident = self._existing()
                if not has_owner:
                    incident.extra_info = {}
                    incident.assignees = []
                    incident.incident_reason = ""
                record, api = self._run_update(self._reason_update(), incident)
                self.assertEqual(incident.incident_reason, "updated analysis")
                self.assertEqual(incident.assignees, ["saved-owner"] if has_owner else [])
                record.assert_not_called()
                self.assertNotIn("incident_reason", api.bk_incident.update_incident_detail.call_args.kwargs)

    def test_legacy_update_without_operation_refreshes_only_analysis(self):
        for updates, expected in (
            ({}, "updated analysis"),
            ({"status": {"from": "abnormal", "to": "recovering"}}, "root cause"),
        ):
            with self.subTest(updates=updates):
                incident = self._existing()
                sync = self._reason_update()
                del sync["operation"]
                sync["update_attributes"] = updates
                self._run_update(sync, incident)
                self.assertEqual(incident.incident_reason, expected)

    def test_same_analysis_time_preserves_existing_reason_even_without_recorded_time(self):
        sync = self._reason_update()
        incident = self._existing()
        incident.snapshot = SimpleNamespace(create_time=sync["rca_time"])
        incident.incident_reason = "manual"
        record, _ = self._run_update(sync, incident)
        self.assertEqual(incident.incident_reason, "manual")
        record.assert_not_called()

    def _edit_incident(self, incident, timestamp, **changes):
        from monitor_web.incident.resources import EditIncidentResource

        resource = object.__new__(EditIncidentResource)
        with (
            patch.object(IncidentDocument, "get", return_value=incident),
            patch.object(IncidentDocument, "bulk_create"),
            patch.object(EditIncidentResource, "get_remote_incident_api") as remote,
            patch.object(IncidentOperationManager, "record_user_update_incident"),
            patch("monitor_web.incident.resources.arrow.get") as get_time,
            patch("monitor_web.incident.resources.timezone") as timezone,
        ):
            timezone.get_current_timezone.return_value.zone = "UTC"
            get_time.return_value.replace.return_value.timestamp = timestamp
            remote.return_value.get_incident_detail.return_value = {
                "incident_id": incident.incident_id,
                "incident_reason": incident.incident_reason,
            }
            remote.return_value.update_incident_detail.return_value = {"updated_at": timestamp}
            resource.perform_request({"id": incident.id, "incident_id": incident.incident_id, **changes})

    def test_manual_edit_or_clear_rejects_late_and_duplicate_callbacks_until_new_analysis(self):
        for value in ("manual", "", None):
            with self.subTest(value=value):
                incident = self._existing()
                sync = self._reason_update()
                edited_at = sync["rca_time"] + 10
                self._run_update(sync, incident)
                self._edit_incident(incident, edited_at, incident_reason=value)
                for offset in (-1, 0, -1):
                    delayed = self._reason_update()
                    delayed["rca_time"] = edited_at + offset
                    record, _ = self._run_update(delayed, incident)
                    self.assertEqual(incident.incident_reason, value)
                    record.assert_not_called()
                newer = self._reason_update()
                newer["rca_time"] = edited_at + 1
                self._run_update(newer, incident)
                self.assertEqual(incident.incident_reason, "updated analysis")

    def test_fractional_edit_time_protects_against_delayed_analysis(self):
        incident = self._existing()
        sync = self._reason_update()
        incident.snapshot = SimpleNamespace(create_time=sync["rca_time"] - 1)
        self._edit_incident(incident, sync["rca_time"] + 10.5, incident_reason="manual")
        self.assertIs(type(incident.extra_info["bkfara_reason_time"]), int)
        self._run_update(sync, incident)
        self.assertEqual(incident.incident_reason, "manual")

    def test_persisted_float_seconds_are_respected_after_readback(self):
        incident = self._existing()
        sync = self._reason_update()
        incident.snapshot = SimpleNamespace(create_time=sync["rca_time"] - 1)
        incident.extra_info["bkfara_reason_time"] = float(sync["rca_time"] + 1)
        incident.incident_reason = "manual"
        self._run_update(sync, incident)
        self.assertEqual(incident.incident_reason, "manual")

    def test_same_analysis_host_enrichment_updates_snapshot_reason_until_manually_edited(self):
        for prior_analysis in (False, True):
            with self.subTest(prior_analysis=prior_analysis):
                incident = self._existing()
                sync = self._host_sync_info()
                sync["update_attributes"] = {}
                if prior_analysis:
                    self._run_update(self._reason_update(), incident)
                incident.snapshot = SimpleNamespace(create_time=sync["rca_time"])
                self._run_update(sync, incident)
                self.assertEqual(incident.incident_reason, sync["incident_info"]["incident_reason"])
                self._run_update(self._reason_update(), incident)
                self.assertIn("主机负责人", incident.incident_reason)

    def test_rejected_projection_does_not_consume_analysis_time(self):
        for kind in ("status", "legacy", "invalid_owner", "empty"):
            with self.subTest(kind=kind):
                sync = self._reason_update()
                incident = self._existing()
                incident.snapshot = SimpleNamespace(create_time=sync["rca_time"] - 1)
                if kind == "status":
                    sync["operation"] = "fault_recovered"
                elif kind == "legacy":
                    sync.pop("operation")
                    sync["update_attributes"] = {"incident_name": {"from": "original", "to": "renamed"}}
                elif kind == "invalid_owner":
                    sync["incident_info"]["extra_info"] = {ASSIGNEE_SOURCE_KEY: CMDB_HOST_ASSIGNEE_SOURCE}
                else:
                    sync["incident_info"]["incident_reason"] = "  "
                self._run_update(sync, incident)
                self.assertEqual(incident.incident_reason, "root cause")
                # Every update replaces the snapshot, including a status-only callback.
                incident.snapshot = SimpleNamespace(create_time=sync["rca_time"])
                self._run_update(self._reason_update(), incident)
                self.assertEqual(incident.incident_reason, "updated analysis")

    def test_unrelated_edit_does_not_mark_projected_reason_as_manual(self):
        incident = self._existing()
        sync = self._reason_update()
        self._edit_incident(incident, sync["rca_time"] + 10, incident_name="renamed")
        self._run_update(sync, incident)
        self.assertEqual(incident.incident_reason, "updated analysis")

    def test_echoed_reason_does_not_block_delayed_analysis(self):
        for changes in ({"incident_name": "renamed"}, {"level": "2"}, {"labels": []}, {"status": "closed"}):
            with self.subTest(changes=changes):
                incident = self._existing()
                sync = self._reason_update()
                self._edit_incident(
                    incident, sync["rca_time"] + 10, incident_reason=incident.incident_reason, **changes
                )
                self.assertFalse(incident.extra_info.get("bkfara_reason_manual"))
                self._run_update(sync, incident)
                self.assertEqual(incident.incident_reason, "updated analysis")

    def test_resubmitting_manual_reason_keeps_original_protection_time(self):
        incident = self._existing()
        edited_at = self._reason_update()["rca_time"]
        self._edit_incident(incident, edited_at, incident_reason="manual")
        self._edit_incident(incident, edited_at + 10, incident_reason="manual", incident_name="renamed")
        self.assertTrue(incident.extra_info["bkfara_reason_manual"])
        self.assertEqual(incident.extra_info["bkfara_reason_time"], edited_at)

    def test_owner_change_does_not_bypass_manual_reason_protection(self):
        incident = self._existing()
        sync = self._host_sync_info()
        sync["update_attributes"] = {}
        self._edit_incident(incident, sync["rca_time"], incident_reason="manual")
        self._run_update(sync, incident)
        self.assertEqual(incident.assignees, ["host-owner"])
        self.assertEqual(incident.incident_reason, "manual")

    def test_other_sources_do_not_record_bkfara_edit_time(self):
        incident = self._existing()
        incident.extra_info = {NOTICE_SOURCE_KEY: "bkdata"}
        self._edit_incident(incident, self._base_sync_info()["rca_time"], incident_reason="manual")
        self.assertEqual(incident.incident_reason, "manual")
        self.assertEqual(incident.extra_info, {NOTICE_SOURCE_KEY: "bkdata"})

    def test_empty_or_unrelated_projection_preserves_reason(self):
        for source, operation, reason in (
            ("bkdata", "fault_updated", "untrusted"),
            (BKFARA_NOTICE_SOURCE, "fault_recovered", "status only"),
            (BKFARA_NOTICE_SOURCE, "fault_updated", None),
            (BKFARA_NOTICE_SOURCE, "fault_updated", "  "),
            (BKFARA_NOTICE_SOURCE, "fault_updated", []),
        ):
            with self.subTest(source=source, operation=operation, reason=reason):
                incident = self._existing()
                sync = self._reason_update()
                sync[NOTICE_SOURCE_KEY] = source
                sync["operation"] = operation
                sync["incident_info"]["incident_reason"] = reason
                self._run_update(sync, incident)
                self.assertEqual(incident.incident_reason, "root cause")

    def test_late_analysis_cannot_replace_newer_snapshot_reason(self):
        sync = self._reason_update()
        incident = self._existing()
        incident.snapshot = SimpleNamespace(create_time=sync["rca_time"] + 1)
        self._run_update(sync, incident)
        self._run_update(self._reason_update(), incident)
        self.assertEqual(incident.incident_reason, "root cause")

    def test_invalid_owner_claim_cannot_replace_reason(self):
        sync = self._reason_update()
        sync["incident_info"]["extra_info"] = {ASSIGNEE_SOURCE_KEY: CMDB_HOST_ASSIGNEE_SOURCE}
        incident = self._existing()
        self._run_update(sync, incident)
        self.assertEqual(incident.incident_reason, "root cause")
        self.assertEqual(incident.assignees, ["saved-owner"])

    def test_explicit_reason_change_takes_precedence_over_analysis(self):
        sync = self._reason_update()
        sync["update_attributes"]["incident_reason"] = {"from": "root cause", "to": "explicit"}
        incident = self._existing()
        record, _ = self._run_update(sync, incident)
        self.assertEqual(incident.incident_reason, "explicit")
        record.assert_called_once()

    def test_partial_status_update_preserves_owner_and_remote_writeback(self):
        sync = self._host_sync_info()
        sync["incident_info"].pop("extra_info")
        sync["update_attributes"] = {
            "status": {"from": "abnormal", "to": "recovering"},
            "assignees": {"from": ["saved-owner"], "to": []},
        }
        incident = self._existing()
        _, api = self._run_update(sync, incident)
        self.assertEqual(incident.assignees, ["saved-owner"])
        self.assertEqual(incident.status, "recovering")
        self.assertEqual(incident.extra_info[ASSIGNEE_SOURCE_KEY], CMDB_HOST_ASSIGNEE_SOURCE)
        self.assertEqual(api.bk_incident.update_incident_detail.call_args.kwargs["assignees"], ["saved-owner"])

    def test_invalid_claim_preserves_previous_owner(self):
        for owners in (["alice,bob"], ["alice;bob"], ["<a>"], ["bad user"], [], None, "alice"):
            with self.subTest(owners=owners):
                incident = self._existing()
                sync = self._host_sync_info()
                sync["incident_info"]["assignees"] = owners
                sync["update_attributes"] = {"assignees": {"from": ["saved-owner"], "to": owners}}
                self._run_update(sync, incident)
                self.assertEqual(incident.assignees, ["saved-owner"])
                self.assertEqual(incident.extra_info[ASSIGNEE_SOURCE_KEY], CMDB_HOST_ASSIGNEE_SOURCE)

    def test_explicit_null_revokes_ownership(self):
        incident = self._existing()
        sync = self._host_sync_info()
        sync["incident_info"]["extra_info"][ASSIGNEE_SOURCE_KEY] = None
        self.assertFalse(AccessIncidentProcess.apply_bkfara_host_ownership(sync, incident))
        self.assertIsNone(incident.extra_info[ASSIGNEE_SOURCE_KEY])
        IncidentDocument.generate_assignees(incident, SimpleNamespace(alert_entity_mapping={}))
        self.assertEqual(incident.assignees, [])

    def test_revocation_discards_raw_assignees_before_status_notification_and_writeback(self):
        from copy import deepcopy
        from unittest.mock import Mock

        for raw_owners in ("alice,bob", ["alice,bob"], ["untrusted-owner"], None):
            for status_first in (False, True):
                with self.subTest(raw_owners=raw_owners, status_first=status_first):
                    incident = self._existing()
                    sync = self._host_sync_info()
                    sync.update(event_id="revoke-owner", aggregate_revision=2)
                    sync["incident_info"]["extra_info"][ASSIGNEE_SOURCE_KEY] = None
                    updates = [
                        ("assignees", {"from": ["saved-owner"], "to": raw_owners}),
                        ("status", {"from": "abnormal", "to": "recovering"}),
                    ]
                    sync["update_attributes"] = dict(reversed(updates) if status_first else updates)
                    noticed_owners = []
                    record = Mock(
                        side_effect=lambda **kwargs: noticed_owners.append(
                            deepcopy(kwargs["incident_document"].assignees)
                        )
                    )
                    _, api = self._run_update(sync, incident, record)
                    self.assertEqual(incident.assignees, [])
                    self.assertIsNone(incident.extra_info[ASSIGNEE_SOURCE_KEY])
                    self.assertEqual(incident.extra_info[HOST_OWNERSHIP_EVENT_ID_KEY], "revoke-owner")
                    self.assertEqual(incident.extra_info[HOST_OWNERSHIP_REVISION_KEY], 2)
                    self.assertEqual(incident.status, "recovering")
                    self.assertEqual(noticed_owners, [[]])
                    self.assertNotIn("assignees", sync["update_attributes"])
                    self.assertTrue(api.bk_incident.update_incident_detail.called)
                    for call in api.bk_incident.update_incident_detail.call_args_list:
                        self.assertEqual(call.kwargs["assignees"], [])

    def test_revocation_preserves_nonempty_alert_owners(self):
        incident = self._existing()
        sync = self._host_sync_info()
        sync["incident_info"]["extra_info"][ASSIGNEE_SOURCE_KEY] = None
        sync["update_attributes"] = {"assignees": {"from": ["saved-owner"], "to": ["untrusted-owner"]}}
        record, api = self._run_update(sync, incident, alert_owners=["alert-owner"])
        self.assertEqual(incident.assignees, ["alert-owner"])
        self.assertIsNone(incident.extra_info[ASSIGNEE_SOURCE_KEY])
        record.assert_not_called()
        self.assertEqual(api.bk_incident.update_incident_detail.call_args.kwargs["assignees"], ["alert-owner"])

    def test_update_projection_cannot_overwrite_normalized_owners(self):
        incident = self._existing()
        sync = self._host_sync_info()
        sync["incident_info"]["assignees"] = [" alice ", "alice", "bob"]
        sync["update_attributes"] = {"assignees": {"from": [], "to": "unvalidated-owner"}}
        record, api = self._run_update(sync, incident)
        self.assertEqual(incident.assignees, ["alice", "bob"])
        self.assertEqual(record.call_args.kwargs["to_value"], ["alice", "bob"])
        self.assertEqual(record.call_args.kwargs["from_value"], ["saved-owner"])
        self.assertEqual(api.bk_incident.update_incident_detail.call_args.kwargs["assignees"], ["alice", "bob"])

    def test_notification_failure_completes_receipt_and_duplicate_skips_incident_writes(self):
        from copy import deepcopy
        from unittest.mock import Mock

        sync = self._host_sync_info()
        sync.update(
            event_id="failed-notice",
            aggregate_revision=3,
            update_attributes={"assignees": {"from": ["saved-owner"], "to": ["host-owner"]}},
        )
        duplicate = deepcopy(sync)
        incident = self._existing()
        record, _ = self._run_update(sync, incident, Mock(return_value={"alice": {"result": False}}))
        self.assertEqual(incident.extra_info[HOST_OWNERSHIP_EVENT_ID_KEY], "failed-notice")
        self.assertEqual(record.call_count, 1)
        record, api = self._run_update(duplicate, incident)
        record.assert_not_called()
        api.bk_incident.update_incident_detail.assert_not_called()

    def test_invalid_claim_does_not_advance_receipt_and_corrected_event_can_apply(self):
        for source, owners in ((CMDB_HOST_ASSIGNEE_SOURCE, ["alice,bob"]), ("unknown", ["alice"])):
            incident = self._existing()
            sync = self._host_sync_info()
            sync.update(event_id="correctable", aggregate_revision=3, update_attributes={})
            sync["incident_info"]["extra_info"][ASSIGNEE_SOURCE_KEY] = source
            sync["incident_info"]["assignees"] = owners
            self._run_update(sync, incident)
            self.assertNotIn(HOST_OWNERSHIP_REVISION_KEY, incident.extra_info)
            corrected = self._host_sync_info()
            corrected.update(event_id="correctable", aggregate_revision=3, update_attributes={})
            corrected["incident_info"]["assignees"] = ["alice"]
            self._run_update(corrected, incident)
            self.assertEqual(incident.assignees, ["alice"])
            self.assertEqual(incident.extra_info[HOST_OWNERSHIP_REVISION_KEY], 3)

    def test_event_delivery_namespace_includes_scope_and_tenant(self):
        sync = self._host_sync_info()
        sync.update(event_id="same-event", bk_tenant_id="tenant-a", scope_id="bkcc_2")
        first = self.processor.notice_event_key(sync)
        sync["bk_tenant_id"] = "tenant-b"
        self.assertNotEqual(first, self.processor.notice_event_key(sync))

    def test_nested_scope_precedes_legacy_top_level_and_isolates_delivery(self):
        sync = self._host_sync_info()
        sync.update(event_id="same-event", bk_tenant_id="tenant-a", scope_id="legacy")
        sync["incident_info"]["scope_id"] = "bkcc_1"
        first = self.processor.notice_event_key(sync)
        sync["scope_id"] = "ignored"
        self.assertEqual(first, self.processor.notice_event_key(sync))
        sync["incident_info"]["scope_id"] = "bkcc_2"
        self.assertNotEqual(first, self.processor.notice_event_key(sync))
        del sync["incident_info"]["scope_id"]
        sync["scope_id"] = "bkcc_1"
        self.assertEqual(first, self.processor.notice_event_key(sync))

    def test_partial_sync_cannot_move_receipt_or_allow_old_owner_replay(self):
        for revision in (1, 10):
            incident = self._existing()
            incident.extra_info.update({HOST_OWNERSHIP_EVENT_ID_KEY: "current", HOST_OWNERSHIP_REVISION_KEY: 5})
            sync = self._host_sync_info()
            sync.update(event_id="partial", aggregate_revision=revision, update_attributes={})
            sync["incident_info"].pop("extra_info")
            self._run_update(sync, incident)
            self.assertEqual(incident.extra_info[HOST_OWNERSHIP_REVISION_KEY], 5)
            self.assertEqual(incident.extra_info[HOST_OWNERSHIP_EVENT_ID_KEY], "current")
            replay = self._host_sync_info()
            replay.update(event_id="old-owner", aggregate_revision=4, update_attributes={})
            record, api = self._run_update(replay, incident)
            record.assert_not_called()
            api.bk_incident.update_incident_detail.assert_not_called()
            self.assertEqual(incident.assignees, ["saved-owner"])


class TestNoticeContentSafety(SimpleTestCase):
    def test_personal_markdown_escapes_untrusted_links(self):
        from constants.action import NoticeWay

        context = {
            "incident_reason": "[click](https://example.invalid) <b>bad</b>",
            "assignees": "alice",
            "incident_name": "**fake**",
            "url": "https://example.invalid/incident/1",
        }
        with (
            patch.object(IncidentNoticeHelper, "get_incident_context", return_value=context),
            patch("bkmonitor.aiops.incident.notice.IncidentSender") as sender,
            override_settings(MD_SUPPORTED_NOTICE_WAYS=[NoticeWay.QY_WEIXIN]),
        ):
            IncidentNoticeHelper._send_personal_notice(SimpleNamespace(incident_id=1), ["alice"], NoticeWay.QY_WEIXIN)
        sent_context = sender.call_args.kwargs["context"]
        self.assertIn(r"\[click\]\(", sent_context["incident_reason"])
        self.assertIn(r"<b\>bad</b\>", sent_context["incident_reason"])
        self.assertEqual(sent_context["url"], "https://example.invalid/incident/1")

    def test_plain_text_keeps_punctuation_and_addresses(self):
        from constants.action import NoticeWay

        context = {"incident_name": "MySQL-主从延迟", "incident_reason": "10.0.0.1 (timeout)!", "assignees": "alice"}
        with (
            patch.object(IncidentNoticeHelper, "get_incident_context", return_value=context),
            patch("bkmonitor.aiops.incident.notice.IncidentSender") as sender,
            override_settings(MD_SUPPORTED_NOTICE_WAYS=[NoticeWay.WX_BOT]),
        ):
            IncidentNoticeHelper._send_personal_notice(SimpleNamespace(incident_id=1), ["alice"], NoticeWay.QY_WEIXIN)
        self.assertEqual(sender.call_args.kwargs["context"]["incident_reason"], "10.0.0.1 (timeout)!")
        self.assertEqual(context["incident_name"], "MySQL-主从延迟")

    def test_robot_markdown_escapes_text_but_preserves_template_links(self):
        from constants.action import NoticeWay
        from pathlib import Path
        from bkmonitor.utils.template import Jinja2Renderer

        context = {
            "incident_name": "[name](https://example.invalid)",
            "incident_reason": "[click](https://example.invalid)",
            "assignees": "<b>alice</b>",
            "url": "https://example.invalid/incident/1",
        }
        with (
            patch.object(IncidentNoticeHelper, "get_incident_context", return_value=context),
            patch("bkmonitor.aiops.incident.notice.IncidentSender") as sender,
            override_settings(
                WXWORK_BOT_WEBHOOK_URL="https://example.invalid", MD_SUPPORTED_NOTICE_WAYS=[NoticeWay.WX_BOT]
            ),
        ):
            IncidentNoticeHelper._send_wxwork_bot_notice(SimpleNamespace(incident_id=1), ["chat"])
        rendered_context = sender.call_args.kwargs["context"]
        template = Path(__file__).resolve().parents[3] / "templates/notice/incident/markdown_content.jinja"
        with override_settings(MD_SUPPORTED_NOTICE_WAYS=[NoticeWay.WX_BOT]):
            rendered = Jinja2Renderer.render(template.read_text(), rendered_context)
        self.assertNotIn("[click](", rendered)
        self.assertIn("[故障诊断详情](https://example.invalid/incident/1)", rendered)
        self.assertEqual(rendered_context["notice_way"], NoticeWay.WX_BOT)

    @override_settings(MD_SUPPORTED_NOTICE_WAYS=[NoticeWay.WX_BOT])
    def test_real_markdown_renderer_escapes_once_and_preserves_readable_ip_and_name(self):
        from constants.action import NoticeWay
        from bkmonitor.utils.template import Jinja2Renderer

        context = {
            "incident_reason": "10.0.0.1 [click](https://example.invalid)",
            "incident_name": "MySQL-主从延迟 disk > 90% & inode's",
            "assignees": "alice",
        }
        IncidentNoticeHelper.prepare_notice_context(context, NoticeWay.WX_BOT)
        rendered = Jinja2Renderer.render("{{ incident_name }}: {{ incident_reason }}", context)
        self.assertEqual(
            rendered, r"MySQL-主从延迟 disk \> 90% & inode's: 10.0.0.1 \[click\]\(https://example.invalid\)"
        )

    def test_subtitle_escapes_name_and_update_values_without_breaking_merge_links(self):
        from constants.action import NoticeWay
        from bkmonitor.utils.template import Jinja2Renderer

        name = "disk > 90% & inode's [click](https://example.invalid/injected)"
        incident = SimpleNamespace(
            incident_name=name,
            incident_reason=name,
            bk_biz_id=1,
            status="abnormal",
            level="ERROR",
            assignees=["alice"],
            end_time=None,
            begin_time=1,
            snapshot=None,
            alert_count=0,
            incident_id=1,
            id="doc-1",
            extra_info={},
        )
        with (
            override_settings(
                MD_SUPPORTED_NOTICE_WAYS=[NoticeWay.WX_BOT],
                BK_MONITOR_HOST="https://monitor.invalid",
                BK_INCIDENT_SAAS_HOST="https://fara.invalid",
            ),
            patch("bkmonitor.aiops.incident.notice.api"),
            patch.object(
                IncidentNoticeHelper,
                "_format_duration",
                return_value={"duration_range": ["start"], "duration_msg": "1秒", "duration_range_msg": ""},
            ),
        ):
            for operation in (
                IncidentOperationType.CREATE,
                IncidentOperationType.RECOVER,
                IncidentOperationType.UPDATE,
                IncidentOperationType.MERGE,
            ):
                with self.subTest(operation=operation):
                    context = IncidentNoticeHelper.get_incident_context(
                        incident,
                        operation_type=operation,
                        notice_way=NoticeWay.WX_BOT,
                        incident_key="assignees",
                        from_value=name,
                        to_value=name,
                        link_incident_name=name,
                        link_incident_doc_id="doc-2",
                    )
                    IncidentNoticeHelper.prepare_notice_context(context, NoticeWay.WX_BOT)
                    rendered = Jinja2Renderer.render("{{ subtitle }}", context)
                    self.assertNotIn(name, rendered)
                    self.assertIn(r"disk \> 90% & inode's", rendered)
                    self.assertNotIn("&gt;", rendered)
                    self.assertNotIn("&amp;", rendered)
                    self.assertIn(r"\[click\]\(https://example.invalid/injected\)", rendered)
                    if operation == IncidentOperationType.MERGE:
                        self.assertIn("](" + context["url"] + ")", rendered)
                        self.assertIn("](https://monitor.invalid/?bizId=1#/trace/incident/detail/doc-2)", rendered)

    def assert_mail_fields_explicitly_escaped(self, source):
        from jinja2 import Environment, nodes

        environment = Environment(autoescape=True)
        fields = {"incident_reason", "assignees", "incident_name"}
        found = set()
        for output in environment.parse(source).find_all(nodes.Output):
            for expression in output.nodes:
                names = [expression] if isinstance(expression, nodes.Name) else expression.find_all(nodes.Name)
                for name in names:
                    if name.name not in fields:
                        continue
                    # Require explicit escaping even when the rendering environment is safe.
                    self.assertIsInstance(expression, nodes.Filter)
                    self.assertIn(expression.name, {"e", "escape"})
                    self.assertIsInstance(expression.node, nodes.Name)
                    found.add(name.name)
        self.assertEqual(found, fields)
        return environment.from_string(source)

    def test_mail_template_escapes_reason_and_owner(self):
        from pathlib import Path

        template = Path(__file__).resolve().parents[3] / "templates/notice/incident/mail_content.jinja"
        html = self.assert_mail_fields_explicitly_escaped(template.read_text()).render(
            incident_reason='<a href="https://example.invalid">click</a>',
            assignees="<b>alice</b>",
            incident_name="<img src=x>",
        )
        self.assertNotIn('<a href="https://example.invalid">', html)
        self.assertIn("&lt;b&gt;alice&lt;/b&gt;", html)
        self.assertIn("&lt;img src=x&gt;", html)

    def test_removing_explicit_mail_escape_fails_even_with_autoescape_enabled(self):
        from pathlib import Path

        template = Path(__file__).resolve().parents[3] / "templates/notice/incident/mail_content.jinja"
        source = template.read_text()
        for field in ("incident_reason", "assignees", "incident_name"):
            with self.subTest(field=field), self.assertRaises(AssertionError):
                self.assert_mail_fields_explicitly_escaped(source.replace(field + " | e", field))


class TestNoticeDeliveryRouting(SimpleTestCase):
    def test_personal_im_uses_rtx_but_keeps_logical_receipt_and_result_channel(self):
        incident = SimpleNamespace(
            incident_id=1,
            assignees=["owner"],
            extra_info={
                NOTICE_SOURCE_KEY: BKFARA_NOTICE_SOURCE,
                ASSIGNEE_SOURCE_KEY: CMDB_HOST_ASSIGNEE_SOURCE,
            },
        )
        config = {HOST_OWNER_DIRECT_NOTICE_KEY: True, "module": {"im": {"is_select": True, "users": []}}}
        with (
            patch("bkmonitor.aiops.incident.notice.api") as api,
            patch.object(IncidentNoticeHelper, "get_incident_context", return_value={"incident_reason": "*test*"}),
            patch("bkmonitor.aiops.incident.notice.IncidentSender") as sender,
            patch(
                "bkmonitor.aiops.incident.notice.dispatch_once", side_effect=lambda key, way, user, send: send()
            ) as receipt,
            override_settings(MD_SUPPORTED_NOTICE_WAYS=["rtx"]),
        ):
            api.cmsi.get_msg_type.return_value = [{"type": "rtx", "is_active": True}]
            sender.return_value.send.return_value = {"owner": {"result": True}}
            result = IncidentNoticeHelper.send_incident_notice(
                incident, notice_config=config, notice_event_key="event", operation_type=IncidentOperationType.CREATE
            )
        self.assertEqual(receipt.call_args.args[1:3], (NoticeWay.QY_WEIXIN, "owner"))
        self.assertEqual(result, {NoticeWay.QY_WEIXIN: {"owner": {"result": True}}})
        sender.return_value.send.assert_called_once_with(notice_way="rtx", notice_receivers=["owner"])
        self.assertEqual(sender.call_args.kwargs["context"]["incident_reason"], r"\*test\*")

    def test_default_personal_im_keeps_failed_receipt_without_retrying_another_channel(self):
        with (
            patch("bkmonitor.aiops.incident.notice.api") as api,
            patch.object(IncidentNoticeHelper, "get_incident_context", return_value={}),
            patch("bkmonitor.aiops.incident.notice.IncidentSender") as sender,
            patch("bkmonitor.aiops.incident.notice.logger") as logger,
        ):
            api.cmsi.get_msg_type.return_value = [{"type": "rtx", "is_active": True}]
            sender.return_value.send.return_value = {"owner": {"result": False}}
            result = IncidentNoticeHelper.send_incident_notice(SimpleNamespace(incident_id=1), user_ids=["owner"])
        sender.return_value.send.assert_called_once_with(notice_way="rtx", notice_receivers=["owner"])
        self.assertEqual(result, {NoticeWay.QY_WEIXIN: {"owner": {"result": False}}})
        logger.info.assert_not_called()
        logger.warning.assert_called_once()

    def test_im_channel_discovery_preserves_logical_key_and_skips_disabled_channels(self):
        for channels, expected in (
            ([{"type": "qy_weixin", "is_active": True}], "qy_weixin"),
            ([{"type": "rtx", "enabled": "false"}, {"type": "qy_weixin", "enabled": True}], "qy_weixin"),
            ([{"type": "qy_weixin"}, {"type": "rtx"}], "rtx"),
            ([{"type": "rtx", "is_active": False}], None),
            ([], None),
        ):
            with (
                self.subTest(channels=channels),
                patch("bkmonitor.aiops.incident.notice.api") as api,
                patch.object(IncidentNoticeHelper, "_send_personal_notice") as send,
            ):
                api.cmsi.get_msg_type.return_value = channels
                result = IncidentNoticeHelper.send_incident_notice(SimpleNamespace(incident_id=1), user_ids=["owner"])
                if expected:
                    self.assertEqual(send.call_args.kwargs["notice_way"], expected)
                    self.assertEqual(list(result), [NoticeWay.QY_WEIXIN])
                else:
                    send.assert_not_called()
                    self.assertEqual(result, {})

    def test_im_discovery_failure_uses_original_channel_once(self):
        with (
            patch("bkmonitor.aiops.incident.notice.api") as api,
            patch.object(IncidentNoticeHelper, "_send_personal_notice") as send,
        ):
            api.cmsi.get_msg_type.side_effect = TimeoutError
            IncidentNoticeHelper.send_incident_notice(SimpleNamespace(incident_id=1), user_ids=["owner"])
        send.assert_called_once()
        self.assertEqual(send.call_args.kwargs["notice_way"], NoticeWay.QY_WEIXIN)

    def test_batch_voice_counts_joint_receipt_without_changing_result(self):
        for success in (True, False):
            with (
                self.subTest(success=success),
                patch.object(IncidentNoticeHelper, "get_incident_context", return_value={}),
                patch("bkmonitor.aiops.incident.notice.IncidentSender") as sender,
                patch("bkmonitor.aiops.incident.notice.logger") as logger,
            ):
                response = {"first,second": {"result": success}}
                sender.return_value.send.return_value = response
                result = IncidentNoticeHelper._send_personal_notice(
                    SimpleNamespace(incident_id=1), ["first", "second"], NoticeWay.VOICE
                )
                self.assertIs(result, response)
                log = logger.info if success else logger.warning
                self.assertEqual(log.call_args.args[-2:], (2 if success else 0, 2))

    def test_personal_notice_does_not_log_success_for_incomplete_or_failed_receipts(self):
        for outcome in ({"result": False}, {}, None):
            with (
                self.subTest(outcome=outcome),
                patch.object(IncidentNoticeHelper, "get_incident_context", return_value={}),
                patch("bkmonitor.aiops.incident.notice.IncidentSender") as sender,
                patch("bkmonitor.aiops.incident.notice.logger") as logger,
            ):
                response = {"first": {"result": True}}
                if outcome is not None:
                    response["second"] = outcome
                sender.return_value.send.return_value = response
                result = IncidentNoticeHelper._send_personal_notice(
                    SimpleNamespace(incident_id=1), ["first", "second"], NoticeWay.MAIL
                )
                sender.return_value.send.assert_called_once_with(
                    notice_way=NoticeWay.MAIL, notice_receivers=["first", "second"]
                )
                self.assertIs(result, response)
                logger.info.assert_not_called()
                logger.warning.assert_called_once()

    def test_queue_acknowledges_completed_sync_without_sleep_or_notification_requeue(self):
        from unittest.mock import Mock

        processor = object.__new__(AccessIncidentProcess)
        processor.queue_name = "incident-test"
        processor.client = Mock()
        processor.handle_sync_info = Mock(return_value={"alice": {"result": False}})
        processor.process()
        callback = processor.client.start_consuming.call_args.kwargs["callback"]
        channel = Mock()
        with patch("alarm_backends.service.access.incident.processor.time.sleep") as sleep:
            callback(channel, SimpleNamespace(delivery_tag=9), {}, '{"incident_id":1}')
        channel.basic_ack.assert_called_once_with(9)
        channel.basic_nack.assert_not_called()
        sleep.assert_not_called()

    def test_channel_receipts_are_scoped_per_recipient_and_operation(self):
        from constants.action import NoticeWay

        incident = SimpleNamespace(incident_id=1)
        targets = [{"notice_way": NoticeWay.SMS, "receivers": ["alice", "bob"]}]

        def dispatch(key, channel, recipient, send):
            return send()

        with (
            patch.object(IncidentNoticeHelper, "_get_configured_notice_targets", return_value=targets),
            patch.object(
                IncidentNoticeHelper,
                "_send_notice_by_way",
                side_effect=lambda **kw: {user: {"result": True} for user in kw["receivers"]},
            ) as send,
            patch("bkmonitor.aiops.incident.notice.dispatch_once", side_effect=dispatch) as receipt,
        ):
            IncidentNoticeHelper.send_incident_notice(
                incident,
                operation_type=IncidentOperationType.UPDATE,
                notice_event_key="event-key",
                incident_key="assignees",
            )
            IncidentNoticeHelper.send_incident_notice(
                incident, operation_type=IncidentOperationType.RECOVER, notice_event_key="event-key"
            )
        self.assertEqual(
            [call.kwargs["receivers"] for call in send.call_args_list], [["alice"], ["bob"], ["alice"], ["bob"]]
        )
        self.assertNotEqual(receipt.call_args_list[0].args[0], receipt.call_args_list[2].args[0])


class TestOwnershipRevocationOrder(SimpleTestCase):
    def test_old_revocation_cannot_clear_new_assignment_and_old_assignment_cannot_reactivate(self):
        for incoming, stored in ((None, CMDB_HOST_ASSIGNEE_SOURCE), (CMDB_HOST_ASSIGNEE_SOURCE, None)):
            incident = SimpleNamespace(
                extra_info={
                    NOTICE_SOURCE_KEY: BKFARA_NOTICE_SOURCE,
                    ASSIGNEE_SOURCE_KEY: stored,
                    HOST_OWNERSHIP_EVENT_ID_KEY: "new",
                    HOST_OWNERSHIP_REVISION_KEY: 3,
                }
            )
            event = {
                NOTICE_SOURCE_KEY: BKFARA_NOTICE_SOURCE,
                "event_id": "old",
                "aggregate_revision": 2,
                "incident_info": {"extra_info": {ASSIGNEE_SOURCE_KEY: incoming}},
            }
            self.assertTrue(AccessIncidentProcess.duplicate_host_ownership_event(event, incident))

    def test_revocation_advances_receipt(self):
        incident = SimpleNamespace(extra_info={NOTICE_SOURCE_KEY: BKFARA_NOTICE_SOURCE, ASSIGNEE_SOURCE_KEY: None})
        event = {
            NOTICE_SOURCE_KEY: BKFARA_NOTICE_SOURCE,
            "event_id": "revoke",
            "aggregate_revision": 4,
            "incident_info": {"extra_info": {ASSIGNEE_SOURCE_KEY: None}},
        }
        AccessIncidentProcess.remember_host_ownership_event(event, incident)
        self.assertEqual(incident.extra_info[HOST_OWNERSHIP_REVISION_KEY], 4)

    def test_receipt_is_monotonic_even_when_called_after_an_accepted_assignment(self):
        incident = SimpleNamespace(
            assignees=["alice"],
            extra_info={
                NOTICE_SOURCE_KEY: BKFARA_NOTICE_SOURCE,
                ASSIGNEE_SOURCE_KEY: CMDB_HOST_ASSIGNEE_SOURCE,
                HOST_OWNERSHIP_EVENT_ID_KEY: "current",
                HOST_OWNERSHIP_REVISION_KEY: 5,
            },
        )
        for source in (CMDB_HOST_ASSIGNEE_SOURCE, None):
            incident.extra_info[ASSIGNEE_SOURCE_KEY] = source
            for revision in (4, 5, True, 0):
                event = {
                    NOTICE_SOURCE_KEY: BKFARA_NOTICE_SOURCE,
                    "event_id": "older",
                    "aggregate_revision": revision,
                    "incident_info": {"assignees": ["alice"], "extra_info": {ASSIGNEE_SOURCE_KEY: source}},
                }
                AccessIncidentProcess.remember_host_ownership_event(event, incident)
                self.assertEqual(incident.extra_info[HOST_OWNERSHIP_REVISION_KEY], 5)
                self.assertEqual(incident.extra_info[HOST_OWNERSHIP_EVENT_ID_KEY], "current")


class TestHostReasonEdit(SimpleTestCase):
    def test_only_unchanged_bkfara_host_annotation_is_restored_on_close(self):
        from monitor_web.incident.resources import EditIncidentResource

        original = "timeout\n主机负责人：192.0.2.1（user1）"
        display = "timeout\n主机：192.0.2.1（user1）"
        changed_mapping = "updated\n主机：192.0.2.1（user2）"
        resource = EditIncidentResource()
        for source, submitted, expected in (
            (BKFARA_NOTICE_SOURCE, display, original),
            (BKFARA_NOTICE_SOURCE, "updated\r\n主机：192.0.2.1（user1）", "updated\r\n主机负责人：192.0.2.1（user1）"),
            (BKFARA_NOTICE_SOURCE, changed_mapping, changed_mapping),
            (BKFARA_NOTICE_SOURCE, None, None),
            (BKFARA_NOTICE_SOURCE, "updated", "updated"),
            (BKFARA_NOTICE_SOURCE, "", ""),
            ("other", display, display),
        ):
            incident = SimpleNamespace(extra_info={NOTICE_SOURCE_KEY: source})
            with (
                self.subTest(source=source, submitted=submitted),
                patch.object(resource, "get_incident_document", return_value=incident),
                patch.object(resource, "get_remote_incident_api") as remote,
                patch.object(resource, "update_incident_document") as update,
            ):
                remote.return_value.get_incident_detail.return_value = {"incident_reason": original}
                remote.return_value.update_incident_detail.return_value = {"updated_at": 1}
                resource.perform_request({"id": 1, "incident_id": 1, "status": "closed", "incident_reason": submitted})
                sent = remote.return_value.update_incident_detail.call_args.kwargs
                self.assertEqual(sent["incident_reason"], expected)
                self.assertEqual(update.call_args.args[0]["incident_reason"], expected)
