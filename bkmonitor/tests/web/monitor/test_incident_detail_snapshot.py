from copy import deepcopy
from unittest import TestCase

from monitor_web.incident.detail_snapshot import current_snapshot_for_display


class TestCurrentSnapshotForDisplay(TestCase):
    def test_historical_snapshot_uses_plain_text_without_rewriting_the_archive(self):
        graph = {"entities": [{"is_root": True}, {"is_root": True}]}
        snapshot = {"content": {"incident_propagation_graph": graph}, "id": "sample"}
        original = deepcopy(snapshot)
        result = current_snapshot_for_display(snapshot, "  query {0} exceeded {limit}  ")
        self.assertEqual(snapshot, original)
        self.assertEqual(result["id"], "sample")
        self.assertIs(result["content"]["incident_propagation_graph"], graph)
        template = result["content"]["incident_name_template"]
        self.assertEqual(template["template"], "{1}")
        self.assertEqual(template["elements"], [["", ""], "query {0} exceeded {limit}"])

    def test_preserves_existing_template_and_clickable_root(self):
        existing = {"template": "{0} {1}", "elements": [["Service", "api"], "original"]}
        snapshot = {"content": {"incident_name_template": existing}}
        self.assertIs(current_snapshot_for_display(snapshot, "new text"), snapshot)

    def test_does_not_invent_a_reason_from_a_root_or_summary(self):
        snapshot = {"content": {"rca_summary": {"summary": "only a summary"}}}
        for reason in (None, "", "  ", [], {}, 7):
            with self.subTest(reason=reason):
                self.assertIs(current_snapshot_for_display(snapshot, reason), snapshot)

    def test_empty_or_incomplete_template(self):
        for old in (None, {}, {"template": "{0}", "elements": []}, {"elements": [["Service", "app"]]}):
            with self.subTest(old=old):
                snapshot = {"content": {"incident_name_template": old}}
                result = current_snapshot_for_display(snapshot, "failed")
                self.assertEqual(result["content"]["incident_name_template"]["elements"][1], "failed")
                self.assertIs(snapshot["content"]["incident_name_template"], old)

    def test_absent_snapshot_content(self):
        for snapshot in ({}, {"content": None}, {"content": {}}, {"content": "invalid"}):
            with self.subTest(snapshot=snapshot):
                result = current_snapshot_for_display(snapshot, "failed")
                if snapshot.get("content") == {}:
                    self.assertEqual(result["content"]["incident_name_template"]["elements"][1], "failed")
                else:
                    self.assertIs(result, snapshot)
