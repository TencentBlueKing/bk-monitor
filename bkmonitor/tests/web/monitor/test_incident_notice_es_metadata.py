from types import SimpleNamespace

from django.test import SimpleTestCase
from elasticsearch_dsl.utils import AttrDict, AttrList

from bkmonitor.aiops.incident.notice import IncidentNoticeHelper
from bkmonitor.documents.incident import IncidentDocument
from constants.incident import (
    ASSIGNEE_SOURCE_KEY,
    BKFARA_NOTICE_SOURCE,
    CMDB_HOST_ASSIGNEE_SOURCE,
    HOST_OWNER_DIRECT_NOTICE_KEY,
    NOTICE_SOURCE_KEY,
)


class TestIncidentNoticeEsMetadata(SimpleTestCase):
    def incident(self, **kwargs):
        values = {
            "assignees": ["synthetic-owner", "synthetic-owner"],
            "extra_info": {
                NOTICE_SOURCE_KEY: BKFARA_NOTICE_SOURCE,
                ASSIGNEE_SOURCE_KEY: CMDB_HOST_ASSIGNEE_SOURCE,
            },
        }
        values.update(kwargs)
        return IncidentDocument(**values)

    def targets(self, incident, channel="im", enabled=True, **kwargs):
        config = {"is_select": True, "users": ["synthetic-direct"], **kwargs}
        return IncidentNoticeHelper._get_configured_notice_targets(
            incident, {HOST_OWNER_DIRECT_NOTICE_KEY: enabled, "module": {channel: config}}
        )

    def test_real_es_fields_preserve_configured_users_and_host_owners(self):
        incident = self.incident()
        self.assertIsInstance(incident.extra_info, AttrDict)
        self.assertIsInstance(incident.assignees, AttrList)
        for channel in ("im", "email", "sms", "voice_call"):
            with self.subTest(channel=channel):
                suppressed = self.targets(
                    incident, channel, enabled=False, users=["synthetic-direct", "synthetic-owner"]
                )
                self.assertEqual(suppressed[0]["receivers"], ["synthetic-direct"])
                targets = self.targets(incident, channel)
                self.assertEqual(targets[0]["receivers"], ["synthetic-direct", "synthetic-owner"])
        self.assertEqual(list(incident.assignees), ["synthetic-owner", "synthetic-owner"])

    def test_host_owners_can_supply_receivers_without_explicit_users(self):
        self.assertEqual(self.targets(self.incident(), users=[])[0]["receivers"], ["synthetic-owner"])

    def test_group_channels_do_not_add_personal_host_owners(self):
        for channel in ("group_robot", "bk_info_flow"):
            with self.subTest(channel=channel):
                targets = self.targets(self.incident(), channel, chat_ids=["synthetic-chat"])
                self.assertEqual(targets[0]["receivers"], ["synthetic-chat"])

    def test_disabled_channels_and_empty_configuration_do_not_notify(self):
        incident = self.incident()
        self.assertEqual(self.targets(incident, is_select=False), [])
        self.assertEqual(IncidentNoticeHelper._get_configured_notice_targets(incident), [])

    def test_plain_empty_and_missing_metadata_preserve_explicit_users(self):
        for incident in (
            SimpleNamespace(assignees=[]),
            SimpleNamespace(assignees=[], extra_info=None),
            SimpleNamespace(assignees=[], extra_info={}),
            self.incident(extra_info={}),
        ):
            with self.subTest(incident=incident):
                self.assertEqual(self.targets(incident)[0]["receivers"], ["synthetic-direct"])

    def test_plain_dictionary_and_list_remain_supported(self):
        incident = SimpleNamespace(
            assignees=["synthetic-owner"],
            extra_info={NOTICE_SOURCE_KEY: BKFARA_NOTICE_SOURCE, ASSIGNEE_SOURCE_KEY: CMDB_HOST_ASSIGNEE_SOURCE},
        )
        self.assertEqual(self.targets(incident)[0]["receivers"], ["synthetic-direct", "synthetic-owner"])

    def test_other_sources_do_not_add_host_owners(self):
        for metadata in (
            {NOTICE_SOURCE_KEY: "synthetic-other", ASSIGNEE_SOURCE_KEY: CMDB_HOST_ASSIGNEE_SOURCE},
            {NOTICE_SOURCE_KEY: BKFARA_NOTICE_SOURCE},
        ):
            with self.subTest(metadata=metadata):
                self.assertEqual(self.targets(self.incident(extra_info=metadata))[0]["receivers"], ["synthetic-direct"])

    def test_invalid_or_empty_host_owners_do_not_bypass_validation(self):
        for owners in ([], ["invalid owner"], ["synthetic-owner", "invalid owner"]):
            with self.subTest(owners=owners):
                self.assertEqual(self.targets(self.incident(assignees=owners))[0]["receivers"], ["synthetic-direct"])
