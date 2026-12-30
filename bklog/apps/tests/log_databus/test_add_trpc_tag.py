"""存量自定义上报补标回归。"""

from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

from django.core.management import call_command, CommandError
from django.test import TestCase, override_settings
from django.urls import resolve
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.exceptions import ValidationError as TagValidationError
from apps.iam import ActionEnum
from apps.iam.handlers.drf import InstanceActionPermission
from apps.log_databus.handlers.collector.base import CollectorConfigNotExistException, CollectorHandler
from apps.log_databus.models import CollectorConfig
from apps.log_databus.views.collector_views import CollectorViewSet
from apps.log_search.handlers.index_set import IndexSetHandler
from apps.log_search.handlers.search.config_rule import get_matched_config
from apps.log_search.models import IndexSetConfigRuleGroup, IndexSetTag, LogIndexSet


class TestAddTrpcTag(TestCase):
    def setUp(self):
        self.collector = CollectorConfig.objects.create(
            collector_config_name="sample",
            collector_scenario_id="custom",
            custom_type="otlp_log",
            bk_biz_id=1,
            bk_data_id=7,
            category_id="application",
            table_id="sample.table",
        )
        self.index = self.collector.create_index_set()
        self.index.is_active = True
        self.index.tag_ids = [str(IndexSetTag.get_tag_id("scene", value="trpc", tag_type="scene"))]
        self.index.save()
        LogIndexSet.replace_report_tags(self.index.pk, ["other"])
        self.index.refresh_from_db()

    @override_settings(ESQUERY_WHITE_LIST=["query"], IGNORE_IAM_PERMISSION=False)
    @patch("apps.log_databus.views.collector_views.Permission.get_auth_info", return_value={"bk_app_code": "query"})
    def test_route_requires_management_even_for_query_whitelist(self, _auth):
        route = resolve(f"/api/v1/databus/collectors/{self.collector.pk}/add_trpc_tag/")
        view = CollectorViewSet()
        view.action = route.func.actions["post"]
        view.request = SimpleNamespace(query_params={}, data={})
        self.assertEqual(view.action, "add_trpc_tag")
        (permission,) = view.get_permissions()
        self.assertIsInstance(permission, InstanceActionPermission)
        self.assertEqual(permission.actions, [ActionEnum.MANAGE_COLLECTION])

        view.kwargs = route.kwargs
        with patch("apps.iam.handlers.drf.Permission.is_allowed", side_effect=PermissionDenied) as check:
            with self.assertRaises(PermissionDenied):
                view.check_permissions(view.request)
        check.assert_called_once()
        self.assertTrue(check.call_args.kwargs["raise_exception"])
        self.assertFalse(IndexSetTag.objects.filter(name="trpc", value="report").exists())

    @override_settings(CACHES={"default": {"BACKEND": "django.core.cache.backends.dummy.DummyCache"}})
    def test_append_keeps_other_tags_and_only_enables_target(self):
        IndexSetConfigRuleGroup.objects.all().delete()
        IndexSetConfigRuleGroup.objects.create(
            code="test_trpc",
            name="test_trpc",
            match_conditions={"tags": ["trpc"]},
            config={"display_fields": ["body"]},
        )
        before = CollectorConfig.objects.values().get(pk=self.collector.pk)
        other = LogIndexSet.objects.create(index_set_name="other", scenario_id="log", space_uid=self.index.space_uid)
        self.assertEqual(get_matched_config(self.index), {})
        original = self.index.tag_ids
        for added in (True, False):
            response = CollectorViewSet().add_trpc_tag(None, self.collector.pk)
            self.assertEqual(response.data, {"index_set_id": self.index.pk, "added": added})
        self.index.refresh_from_db()
        tag = IndexSetTag.objects.get(name="trpc", value="report", tag_type="inner", space_uid=self.index.space_uid)
        self.assertEqual(self.index.tag_ids, [*original, str(tag.pk)])
        self.assertEqual(get_matched_config(self.index), {"display_fields": ["body"]})
        other.refresh_from_db()
        self.assertEqual(get_matched_config(other), {})
        self.assertEqual(before, CollectorConfig.objects.values().get(pk=self.collector.pk))

    def test_reject_invalid_targets(self):
        with self.assertRaises(CollectorConfigNotExistException):
            CollectorHandler.add_trpc_tag(self.collector.pk + 1)
        for changes in ({"space_uid": "bkcc__2"}, {"collector_config_id": self.collector.pk + 1}):
            with self.subTest(changes=changes):
                LogIndexSet.objects.filter(pk=self.index.pk).update(**changes)
                with self.assertRaises(ValidationError):
                    CollectorHandler.add_trpc_tag(self.collector.pk)
                self.index.save()
        for changes in ({"collector_scenario_id": "row"}, {"index_set_id": None}):
            CollectorConfig.objects.filter(pk=self.collector.pk).update(collector_scenario_id="custom")
            CollectorConfig.objects.filter(pk=self.collector.pk).update(**changes)
            with self.assertRaises(ValidationError):
                CollectorHandler.add_trpc_tag(self.collector.pk)
        self.assertFalse(IndexSetTag.objects.filter(name="trpc", value="report").exists())

    def test_overflow_rolls_back_new_tag(self):
        self.index.tag_ids = [str(i) for i in range(100, 164)]
        self.index.save(update_fields=["tag_ids"])
        with self.assertRaises(TagValidationError):
            CollectorHandler.add_trpc_tag(self.collector.pk)
        self.assertFalse(IndexSetTag.objects.filter(name="trpc", value="report").exists())
        self.assertEqual(LogIndexSet.objects.get(pk=self.index.pk).tag_ids, self.index.tag_ids)

    def assert_tags_unchanged(self):
        stored = LogIndexSet.origin_objects.get(pk=self.index.pk)
        self.assertEqual(stored.tag_ids, self.index.tag_ids)
        self.assertFalse(IndexSetTag.objects.filter(name="trpc", value="report").exists())

    def test_reject_deleted_collector(self):
        self.collector.delete()
        with self.assertRaises(CollectorConfigNotExistException):
            CollectorHandler.add_trpc_tag(self.collector.pk)
        self.assert_tags_unchanged()

    def test_reject_deleted_index(self):
        self.index.delete()
        with self.assertRaises(ValidationError):
            CollectorHandler.add_trpc_tag(self.collector.pk)
        self.assert_tags_unchanged()

    def test_reject_trace(self):
        CollectorConfig.objects.filter(pk=self.collector.pk).update(custom_type="otlp_trace")
        with self.assertRaises(ValidationError):
            CollectorHandler.add_trpc_tag(self.collector.pk)
        self.assert_tags_unchanged()

    def test_allow_custom_log(self):
        CollectorConfig.objects.filter(pk=self.collector.pk).update(custom_type="log")
        self.assertTrue(CollectorHandler.add_trpc_tag(self.collector.pk)["added"])

    @override_settings(IGNORE_IAM_PERMISSION=False)
    def test_invalid_id_rejected_before_iam(self):
        view = CollectorViewSet()
        view.action = "add_trpc_tag"
        with patch.object(InstanceActionPermission, "has_permission") as check:
            for invalid in ("bad", "0", "-1", "1e3", "１２", "2147483648", "9" * 30):
                with self.subTest(invalid=invalid):
                    view.kwargs = {"collector_config_id": invalid}
                    with self.assertRaises(TagValidationError):
                        view.check_permissions(SimpleNamespace())
            check.assert_not_called()
        self.assert_tags_unchanged()

    def run_backfill(self, rows, *flags):
        output = StringIO()
        with patch("sys.stdin", StringIO(rows)):
            call_command("backfill_trpc_tags", "-", *flags, stdout=output, stderr=StringIO())
        return output.getvalue()

    def test_preview_never_locks_or_creates_tags(self):
        row = f"1\t{self.collector.pk}\t{self.index.pk}\t7\n"
        with (
            patch("django.db.models.query.QuerySet.select_for_update", side_effect=AssertionError),
            patch.object(IndexSetTag, "get_tag_id", side_effect=AssertionError),
        ):
            for flags in ([], ["--dry-run"]):
                self.assertIn("would_add=1", self.run_backfill(row, *flags))
        self.assert_tags_unchanged()

    def test_preview_apply_and_rerun(self):
        row = f"1\t{self.collector.pk}\t{self.index.pk}\t7\n"
        self.assertIn("total=1 would_add=1", self.run_backfill(row * 2))
        self.assert_tags_unchanged()
        self.assertIn("added=1", self.run_backfill(row, "--apply"))
        self.assertIn("would_add=0 existing=1", self.run_backfill(row, "--dry-run"))
        self.assertIn("added=0 existing=1", self.run_backfill(row, "--apply"))

    def test_reject_conflicts_before_writing(self):
        row = f"1\t{self.collector.pk}\t{self.index.pk}\t7\n"
        for bad in ("invalid", row.replace("\t7\n", "\t8\n")):
            with self.assertRaises(CommandError):
                self.run_backfill(row + bad, "--apply")
            self.assert_tags_unchanged()

    def test_skip_inactive_and_reject_stale_mapping(self):
        row = f"1\t{self.collector.pk}\t{self.index.pk}\t7\n"
        for obj in (self.collector, self.index):
            type(obj).objects.filter(pk=obj.pk).update(is_active=False)
            self.assertIn("inactive=1", self.run_backfill(row, "--apply"))
            type(obj).objects.filter(pk=obj.pk).update(is_active=True)
        for biz, index, data in ((2, self.index.pk, 7), (1, self.index.pk + 1, 7), (1, self.index.pk, 8)):
            with self.assertRaises(CommandError):
                self.run_backfill(f"{biz}\t{self.collector.pk}\t{index}\t{data}", "--apply")
        CollectorConfig.objects.filter(pk=self.collector.pk).update(custom_type="log")
        with self.assertRaises(CommandError):
            self.run_backfill(row, "--apply")
        self.assert_tags_unchanged()

    def test_failed_row_does_not_block_next_collector(self):
        rows = "".join(f"1\t{pk}\t{self.index.pk}\t7\n" for pk in (self.collector.pk + 1, self.collector.pk))
        with self.assertRaises(CommandError):
            self.run_backfill(rows, "--apply")
        self.index.refresh_from_db()
        self.assertFalse(self.index.append_report_tag("trpc", dry_run=True))

    def test_capacity_preview_rejects_full_field_without_creating_tags(self):
        self.index.tag_ids = [str(i) for i in range(100, 162)] + ["1000"]
        self.index.save(update_fields=["tag_ids"])
        row = f"1\t{self.collector.pk}\t{self.index.pk}\t7\n"
        for flag in ("--dry-run", "--apply"):
            with self.assertRaises(CommandError):
                self.run_backfill(row, flag)
            self.assert_tags_unchanged()

    def test_report_count_limit_ignores_scene_and_allows_idempotent_retry(self):
        row = f"1\t{self.collector.pk}\t{self.index.pk}\t7\n"
        tags = [f"test{i}" for i in range(32)]
        LogIndexSet.replace_report_tags(self.index.pk, tags)
        self.index.refresh_from_db()
        for flag in ("--dry-run", "--apply"):
            with self.assertRaises(CommandError):
                self.run_backfill(row, flag)
            self.assert_tags_unchanged()
        LogIndexSet.replace_report_tags(self.index.pk, tags[:-1])
        self.assertIn("would_add=1", self.run_backfill(row))
        self.assertIn("added=1", self.run_backfill(row, "--apply"))
        self.assertIn("existing=1", self.run_backfill(row, "--dry-run"))
        self.assertIn("existing=1", self.run_backfill(row, "--apply"))

    def test_alias_save_preserves_tag_added_during_mapping(self):
        handler = IndexSetHandler(self.index.pk)
        aliases = [{"field_name": "body", "query_alias": "message"}]

        def load_mapping(*args):
            self.assertTrue(CollectorHandler.add_trpc_tag(self.collector.pk)["added"])
            return {}, {}

        with patch.object(handler, "get_rt_alias_settings", side_effect=load_mapping):
            handler.update_alias_settings(aliases)

        self.index.refresh_from_db()
        self.assertEqual(self.index.query_alias_settings, aliases)
        self.assertFalse(self.index.append_report_tag("trpc", dry_run=True))
