"""单索引集常驻筛选与按自定义上报标签初始化检索默认配置的单元测试。"""

from unittest.mock import patch

from django.contrib import admin
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import transaction
from django.test import TestCase, override_settings
from rest_framework.exceptions import PermissionDenied
from rest_framework.exceptions import ValidationError as SerializerError
from rest_framework.parsers import JSONParser
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from apps.iam import ActionEnum
from apps.log_databus.serializers import CustomCollectorBaseSerializer
from apps.log_search.constants import DEFAULT_INDEX_SET_FIELDS_CONFIG_NAME
from apps.log_search.handlers.index_set import (
    IndexSetCustomConfigHandler,
    IndexSetFieldsConfigHandler,
    IndexSetHandler,
    UserIndexSetConfigHandler,
)
from apps.log_search.handlers.search.config_rule import get_matched_config, validate_rule
from apps.log_search.models import (
    IndexSetConfigRuleGroup,
    IndexSetCustomConfig,
    IndexSetFieldsConfig,
    IndexSetTag,
    LogIndexSet,
    UserIndexSetCustomConfig,
)
from apps.log_search.serializers import IndexSetCustomConfigSerializer, UserIndexSetCustomConfigSerializer
from apps.log_search.views.search_views import SearchViewSet


def field(name, **kwargs):
    return {"field_name": name, "field_type": "keyword", "field_operator": [{"operator": "="}], **kwargs}


@override_settings(
    CACHES={
        "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "default-filter-fields"}
    }
)
class DefaultFilterFieldsTests(TestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.index = LogIndexSet.objects.create(index_set_name="test", scenario_id="log", space_uid="bkcc__1")
        self.index.fields_snapshot = {"fields": [field("a"), field("b", query_alias="alias")]}
        self.shared = IndexSetCustomConfigHandler(index_set_id=self.index.pk)
        self.personal = UserIndexSetConfigHandler(index_set_id=self.index.pk)
        self.username = self.enterContext(
            patch("apps.log_search.handlers.index_set.get_request_username", return_value="u")
        )

    def fields(self, **params):
        view = SearchViewSet()
        view.request = Request(self.factory.get("/", params))
        with patch.object(view, "get_object", return_value=self.index):
            return view.fields(view.request, index_set_id=self.index.pk).data

    def save_config(self, config, *, personal=False):
        view = SearchViewSet()
        data = {"index_set_id": self.index.pk, "index_set_type": "single", "index_set_config": config}
        view.request = Request(self.factory.post("/", data, format="json"), parsers=[JSONParser()])
        action = view.update_or_create_config if personal else view.update_or_create_index_set_config
        return action(view.request).data["index_set_config"]

    def test_inherit_ordered_controls_without_writing_personal_config_or_snapshot(self):
        self.index.fields_snapshot["fields"].extend(
            [field("virtual", field_type="__virtual__"), field("__ext"), field("object", field_operator=[])]
        )
        self.shared.update_or_create({"default_filter_fields": ["b", "virtual", "__ext", "missing", "object", "a"]})
        config = self.fields()["user_custom_config"]
        self.assertEqual(config["filterSetting"], [field("b", query_alias="alias"), field("a")])
        self.assertTrue(config["fixedFilterAddition"])
        self.assertEqual(config["filterAddition"], [])
        self.assertFalse(UserIndexSetCustomConfig.objects.exists())
        self.assertNotIn("user_custom_config", self.index.fields_snapshot)

    def test_width_save_keeps_inheriting_even_if_defaults_changed_while_page_open(self):
        self.personal.update_or_create({"fieldsWidth": {"a": 10}})
        self.shared.update_or_create({"default_filter_fields": ["a"]})
        config = self.fields()["user_custom_config"]
        self.assertEqual(config["fieldsWidth"], {"a": 10})
        self.shared.update_or_create({"default_filter_fields": ["b"]})
        config["fieldsWidth"] = {"a": 20}
        response = self.save_config(config, personal=True)
        self.assertEqual(response["_inheritedFilterFields"]["table"], {"fieldsWidth": {"a": 20}})
        self.assertEqual(response["filterSetting"], config["filterSetting"])
        self.assertEqual(self.personal.get_index_set_config(), {"fieldsWidth": {"a": 20}})
        self.assertEqual(self.fields()["user_custom_config"]["filterSetting"], [field("b", query_alias="alias")])
        self.shared.update_or_create({"default_filter_fields": []})
        self.assertEqual(self.fields()["user_custom_config"], {"fieldsWidth": {"a": 20}})

    def test_personal_override_clear_collapse_and_values_survive_refresh(self):
        self.shared.update_or_create({"default_filter_fields": ["a", "b"]})
        config = self.fields()["user_custom_config"]
        for change in (
            {"filterSetting": [field("b"), field("a")]},
            {"filterSetting": []},
            {"fixedFilterAddition": False},
            {"filterAddition": [{"field": "a", "operator": "=", "value": ["x"]}]},
        ):
            with self.subTest(change=change):
                result = self.save_config({**config, **change}, personal=True)
                self.assertIsNone(result["_inheritedFilterFields"])
                saved = self.fields()["user_custom_config"]
                self.assertNotIn("_inheritedFilterFields", saved)
                for key, value in change.items():
                    self.assertEqual(saved[key], value)
        self.username.return_value = "v"
        self.assertEqual(self.fields()["user_custom_config"], config)

    def test_existing_preferences_take_precedence_including_explicit_empty(self):
        self.shared.update_or_create({"default_filter_fields": ["b"]})
        for config in (
            {"filterSetting": [field("a")]},
            {"filterSetting": []},
            {"fixedFilterAddition": False},
            {"filterSetting": [], "filterAddition": [], "fixedFilterAddition": False},
        ):
            with self.subTest(config=config):
                self.personal.update_or_create(config)
                self.assertEqual(self.fields()["user_custom_config"], config)

    def test_inheritance_marker_from_another_index_cannot_discard_personal_fields(self):
        self.shared.update_or_create({"default_filter_fields": ["a"]})
        config = self.fields()["user_custom_config"]
        other = UserIndexSetConfigHandler(index_set_id=self.index.pk + 1)
        other.update_or_create(config)
        self.assertEqual(other.get_index_set_config()["filterSetting"], [field("a")])
        self.assertNotIn("_inheritedFilterFields", other.get_index_set_config())

    @patch("apps.log_search.views.search_views.UnifyQueryHandler")
    def test_use_current_fields_only_in_default_scope(self, query):
        self.assertEqual(self.fields()["user_custom_config"], {})
        self.shared.update_or_create({"default_filter_fields": ["c"]})
        self.assertEqual(self.fields()["user_custom_config"], {})
        query.return_value.fields.return_value = {"fields": [field("c")]}
        self.assertEqual(self.fields(is_realtime=True)["user_custom_config"]["filterSetting"], [field("c")])
        self.assertEqual(self.fields(scope="search_context")["user_custom_config"], {})

    @patch.object(SearchViewSet, "assert_allowed")
    def test_independent_shared_updates_and_management_permissions(self, check):
        self.save_config({"grade_options": {"enabled": True}})
        check.assert_not_called()
        config = self.save_config({"default_filter_fields": ["a", "a", "b"]})
        self.assertEqual(check.call_args.args[0], ActionEnum.MANAGE_INDICES)
        self.assertEqual(check.call_args.args[1][0].id, str(self.index.pk))
        self.assertEqual(config, {"default_filter_fields": ["a", "b"], "grade_options": {"enabled": True}})
        self.assertEqual(self.save_config({"grade_options": {}})["default_filter_fields"], ["a", "b"])

        LogIndexSet.objects.filter(pk=self.index.pk).update(collector_config_id=2)
        check.side_effect = PermissionDenied
        with self.assertRaises(PermissionDenied):
            self.save_config({"default_filter_fields": []})
        self.assertEqual(check.call_args.args[0], ActionEnum.MANAGE_COLLECTION)
        self.assertEqual(check.call_args.args[1][0].id, "2")
        self.assertEqual(self.shared.get_index_set_config()["default_filter_fields"], ["a", "b"])

    def test_reject_invalid_names_and_union_defaults(self):
        payload = {"index_set_id": self.index.pk, "index_set_type": "single"}
        for names in ("a", None, [False], [1], [" "], [{"field_name": "a"}]):
            with self.subTest(names=names):
                data = {**payload, "index_set_config": {"default_filter_fields": names}}
                self.assertFalse(IndexSetCustomConfigSerializer(data=data).is_valid())
        data = {"index_set_type": "union", "index_set_ids": [1, 2], "index_set_config": {"default_filter_fields": []}}
        self.assertFalse(IndexSetCustomConfigSerializer(data=data).is_valid())
        data["index_set_config"] = {"grade_options": {}}
        self.assertTrue(IndexSetCustomConfigSerializer(data=data).is_valid())

    def attach_rule(self):
        cache.delete(IndexSetConfigRuleGroup.CACHE_KEY)
        self.addCleanup(cache.delete, IndexSetConfigRuleGroup.CACHE_KEY)
        LogIndexSet.replace_report_tags(self.index.pk, ["example"])
        self.index.tag_ids = LogIndexSet.objects.get(pk=self.index.pk).tag_ids
        self.template = IndexSetFieldsConfig.objects.create(
            index_set_id=self.index.pk,
            name=DEFAULT_INDEX_SET_FIELDS_CONFIG_NAME,
            display_fields=["a"],
            sort_list=[["a", "desc"]],
            is_customized=False,
        )
        return IndexSetConfigRuleGroup.objects.create(
            code="example",
            name="example",
            match_conditions={"tags": ["EXAMPLE"]},
            config={
                "display_fields": ["missing", "b", "b"],
                "sort_list": [["b", "asc"]],
                "field_translations": {"b": "示例"},
                "default_filter_fields": ["b"],
            },
        )

    def test_rule_overlay_is_reversible_and_does_not_write_defaults(self):
        rule = self.attach_rule()
        self.index.sort_fields = ["a"]
        self.index.fields_snapshot["fields"][1]["es_doc_values"] = True
        result = self.fields()
        self.assertEqual(result["display_fields"], ["b"])
        self.assertEqual(result["config_id"], self.template.pk)
        self.assertEqual(result["sort_list"], [["b", "asc"]])
        self.assertEqual(result["default_sort_list"], result["sort_list"])
        self.assertNotIn("has_rule_sort", result)
        self.assertEqual([col["is_display"] for col in result["fields"]], [False, True])
        self.assertEqual(result["fields"][1]["field_alias"], "示例")
        self.assertEqual(result["fields"][1]["query_alias"], "alias")
        self.assertEqual(result["user_custom_config"]["filterSetting"][0]["description"], "示例")
        self.assertNotIn("field_alias", self.index.fields_snapshot["fields"][1])
        self.assertFalse(self.shared.get_index_set_config())
        self.template.refresh_from_db()
        self.assertEqual(self.template.display_fields, ["a"])
        with self.captureOnCommitCallbacks(execute=True):
            rule.is_enabled = False
            rule.save()
        self.assertNotIn("field_alias", self.fields()["fields"][1])

    @patch("apps.log_search.handlers.index_set.user_operation_record.delay")
    def test_manual_and_unknown_templates_and_explicit_empty_win(self, _delay):
        self.attach_rule()
        self.shared.update_or_create({"default_filter_fields": []})
        self.index.fields_snapshot["fields"][1]["field_alias"] = "manual"
        self.template.is_customized = None
        self.template.save()
        result = self.fields()
        self.assertEqual(result["display_fields"], ["a"])
        self.assertEqual(result["fields"][1]["field_alias"], "manual")
        self.assertEqual(result["custom_config"]["default_filter_fields"], [])
        IndexSetFieldsConfigHandler(config_id=self.template.pk, index_set_id=self.index.pk).create_or_update(
            self.template.name, ["a"], [["a", "desc"]]
        )
        self.template.refresh_from_db()
        self.assertTrue(self.template.is_customized)
        self.assertEqual(self.fields()["sort_list"], [["a", "desc"]])

    def test_tags_are_independent_of_rules_and_other_sources(self):
        LogIndexSet.set_tag(self.index.pk, "trace")
        user_tag = IndexSetTag.get_tag_id("example")
        self.index.refresh_from_db()
        self.index.tag_ids.append(str(user_tag))
        self.index.save(update_fields=["tag_ids"])
        original = set(self.index.tag_ids)
        self.attach_rule()
        self.assertTrue(get_matched_config(self.index))
        other_ids = {str(tag["tag_id"]) for tag in IndexSetHandler.tag_list("other")}
        self.assertIn(str(user_tag), other_ids)
        self.assertFalse((set(self.index.tag_ids) - original) & other_ids)
        LogIndexSet.replace_report_tags(self.index.pk, [])
        self.index.refresh_from_db()
        self.assertEqual(set(self.index.tag_ids), original)
        self.assertEqual(get_matched_config(self.index), {})
        serializer = CustomCollectorBaseSerializer()
        self.assertEqual(serializer.validate_tags(["Example", "example"]), ["example"])

        with self.assertRaises(SerializerError):
            serializer.validate_tags(["DORIS"])

    def test_rule_priority_and_personal_overrides(self):
        self.attach_rule()
        self.index.fields_snapshot["fields"][1]["es_doc_values"] = True
        IndexSetConfigRuleGroup.objects.create(
            name="higher",
            code="higher",
            priority=200,
            match_conditions={"tags": ["example"]},
            config={"default_filter_fields": ["a"]},
        )
        self.personal.update_or_create({"displayFields": ["a"], "sortList": [["a", "desc"]]})
        result = self.fields()
        self.assertEqual(result["custom_config"]["default_filter_fields"], ["a"])
        self.assertEqual(result["fields"][1]["description"], "示例")
        self.assertEqual(result["display_fields"], ["a"])
        self.assertEqual(result["sort_list"], [["a", "desc"]])

    def test_cache_invalidates_after_edit_and_bulk_delete(self):
        rule = self.attach_rule()
        with self.captureOnCommitCallbacks(execute=True):
            self.assertIn("display_fields", get_matched_config(self.index))
        self.assertIsNotNone(cache.get(IndexSetConfigRuleGroup.CACHE_KEY))
        with self.captureOnCommitCallbacks(execute=True):
            rule.config = {"default_filter_fields": ["a"]}
            rule.save()
        self.assertIsNone(cache.get(IndexSetConfigRuleGroup.CACHE_KEY))
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(get_matched_config(self.index), rule.config)
        with self.captureOnCommitCallbacks(execute=True):
            admin.site._registry[IndexSetConfigRuleGroup].delete_queryset(
                self.factory.post("/"), IndexSetConfigRuleGroup.objects.filter(pk=rule.pk)
            )
        self.assertEqual(get_matched_config(self.index), {})

    def test_single_delete_invalidates_after_commit(self):
        rule = self.attach_rule()
        with self.captureOnCommitCallbacks(execute=True):
            get_matched_config(self.index)
        with self.captureOnCommitCallbacks(execute=True):
            rule.delete()
            self.assertIsNotNone(cache.get(IndexSetConfigRuleGroup.CACHE_KEY))
        self.assertIsNone(cache.get(IndexSetConfigRuleGroup.CACHE_KEY))

    def test_no_template_for_other_app_uses_defaults_without_mutating_snapshot(self):
        self.attach_rule()
        self.index.fields_snapshot["fields"][1]["es_doc_values"] = True
        with patch("apps.log_search.models.get_request_app_code", return_value="another-app"):
            result = self.fields()
        self.assertEqual(result["display_fields"], ["b"])
        self.assertEqual(result["sort_list"], [["b", "asc"]])
        self.assertNotIn("sort_list", self.index.fields_snapshot)

    def test_keep_manual_parent_and_case_insensitive_fields(self):
        self.attach_rule()
        self.template.is_customized = True
        self.template.display_fields = ["resource", "A"]
        self.template.save()
        snapshot = self.index.fields_snapshot
        snapshot["fields"].append(field("resource.env"))
        snapshot.update(config_id=self.template.pk, display_fields=["resource", "A"])
        self.assertEqual(self.fields()["display_fields"], ["resource", "A"])
        snapshot["config_id"] = -1
        self.assertEqual(self.fields()["display_fields"], ["resource", "A"])

    def test_search_forwards_rule_sort_to_both_engines_only_as_fallback(self):
        self.attach_rule()
        self.index.fields_snapshot["fields"][1]["es_doc_values"] = True
        view = SearchViewSet()
        view.request = Request(self.factory.post("/"))
        base = "apps.log_search.views.search_views"
        for scroll, engine in [(False, "UnifyQueryHandler"), (True, "SearchHandlerEsquery")]:
            for explicit in ([], [["a", "desc"]]):
                data = {"sort_list": explicit, "is_scroll_search": scroll}
                with (
                    self.subTest(scroll=scroll, explicit=explicit),
                    patch.object(view, "get_object", return_value=self.index),
                    patch.object(view, "params_valid", return_value=data),
                    patch(f"{base}._apply_index_set_search_bk_biz_id"),
                    patch(f"{base}.{engine}") as handler,
                ):
                    handler.return_value.search.return_value = {}
                    handler.return_value.scroll_search.return_value = {}
                    view.search(view.request, index_set_id=self.index.pk)
                    self.assertEqual(handler.call_args.args[-1]["sort_list"], explicit or [["b", "asc"]])

    def test_search_sort_preserves_legacy_manual_and_unsortable_fields(self):
        from apps.log_search.handlers.search.config_rule import get_default_search_sort

        self.attach_rule()
        self.assertFalse(get_default_search_sort(self.index))
        self.index.fields_snapshot["fields"][1]["es_doc_values"] = True
        for customized in (True, None):
            self.template.is_customized = customized
            self.template.save()
            self.assertFalse(get_default_search_sort(self.index))

    def test_dirty_tag_ids_do_not_block_report_updates(self):
        self.index.tag_ids = ["bad", "123"]
        self.index.save(update_fields=["tag_ids"])
        LogIndexSet.replace_report_tags(self.index.pk, ["example"])
        self.index.refresh_from_db()
        self.assertNotIn("bad", self.index.tag_ids)
        self.assertIn("123", self.index.tag_ids)

    def test_unavailable_fields_keep_template_sort_and_display(self):
        rule = self.attach_rule()
        rule.config = {"display_fields": ["missing"], "sort_list": [["b", "asc"]]}
        rule.save()
        self.index.fields_snapshot["fields"][1]["es_doc_values"] = False
        result = self.fields()
        self.assertEqual(result["display_fields"], ["a"])
        self.assertEqual(result["sort_list"], [["a", "desc"]])

    def test_rule_field_candidates_resolve_in_order(self):
        rule = self.attach_rule()
        names = ["a", ["resource.server", "resource.service.name"], "a"]
        rule.config = {"display_fields": names, "default_filter_fields": names}
        rule.save()
        for present, selected in (
            (["resource.server"], ["resource.server"]),
            (["resource.service.name"], ["resource.service.name"]),
            (["resource.service.name", "resource.server"], ["resource.server"]),
            ([], []),
        ):
            with self.subTest(present=present):
                self.index.fields_snapshot = {"fields": [field("a"), *(field(name) for name in present)]}
                result = self.fields()
                self.assertEqual(result["display_fields"], ["a", *selected])
                controls = result["user_custom_config"]["filterSetting"]
                self.assertEqual([col["field_name"] for col in controls], ["a", *selected])
        self.index.fields_snapshot = {
            "fields": [field("a"), field("resource.server", field_operator=[]), field("resource.service.name")]
        }
        result = self.fields()
        self.assertEqual(result["display_fields"], ["a", "resource.server"])
        self.assertEqual(result["custom_config"]["default_filter_fields"], ["a", "resource.service.name"])

    def test_stale_inherited_width_save_preserves_newer_personal_filter(self):
        self.attach_rule()
        stale = self.fields()["user_custom_config"]
        for setting in ([field("a")], []):
            self.save_config({"filterSetting": setting, "fixedFilterAddition": True}, personal=True)
            response = self.save_config({**stale, "fieldsWidth": {"a": 30}}, personal=True)
            self.assertEqual(response["filterSetting"], setting)
            self.assertIsNone(response["_inheritedFilterFields"])
            saved = self.personal.get_index_set_config()
            self.assertEqual(saved["filterSetting"], setting)
            self.assertEqual(saved["fieldsWidth"], {"a": 30})
            self.assertNotIn("_inheritedFilterFields", saved)

    def test_first_visit_empty_ui_defaults_do_not_overwrite_another_tab(self):
        self.attach_rule()
        stale = self.fields()["user_custom_config"]
        self.assertEqual(stale["_inheritedFilterFields"]["table"], {})
        newer = {"sortList": [["b", "asc"]], "displayFields": ["b"]}
        self.save_config({**stale, **newer}, personal=True)
        result = self.save_config(
            {**stale, "sortList": [], "displayFields": [], "fieldsWidth": {"a": 30}}, personal=True
        )
        self.assertEqual(self.personal.get_index_set_config(), {**newer, "fieldsWidth": {"a": 30}})
        self.save_config({**result, "sortList": [], "displayFields": []}, personal=True)
        self.assertEqual(
            self.personal.get_index_set_config(), {"sortList": [], "displayFields": [], "fieldsWidth": {"a": 30}}
        )

    def test_stale_table_settings_are_merged_by_changed_key(self):
        self.attach_rule()
        self.personal.update_or_create({"sortList": [["a", "asc"]], "displayFields": ["a"], "fieldsWidth": {"a": 10}})
        first = self.fields()["user_custom_config"]
        second = self.fields()["user_custom_config"]
        self.save_config({**second, "sortList": [["b", "desc"]], "displayFields": ["b"]}, personal=True)
        first["fieldsWidth"]["a"] = 30
        result = self.save_config(first, personal=True)
        expected = {"sortList": [["b", "desc"]], "displayFields": ["b"], "fieldsWidth": {"a": 30}}
        self.assertEqual(self.personal.get_index_set_config(), expected)
        self.assertEqual(result["_inheritedFilterFields"]["table"], expected)
        self.assertEqual(result["sortList"], expected["sortList"])
        self.save_config({**result, "sortList": [], "filterSetting": []}, personal=True)
        self.save_config({**first, "fieldsWidth": {"a": 40}}, personal=True)
        saved = self.personal.get_index_set_config()
        self.assertEqual(saved["sortList"], [])
        self.assertEqual(saved["filterSetting"], [])
        self.assertEqual(saved["fieldsWidth"], {"a": 40})

    def test_legacy_filter_marker_keeps_inheritance(self):
        self.attach_rule()
        config = self.fields()["user_custom_config"]
        config["_inheritedFilterFields"].pop("table")
        self.save_config({**config, "sortList": [["a", "asc"]]}, personal=True)
        self.assertEqual(self.personal.get_index_set_config(), {"sortList": [["a", "asc"]]})

    def test_malformed_configuration_is_rejected_and_legacy_rows_are_read_only(self):
        self.attach_rule()
        for serializer in (UserIndexSetCustomConfigSerializer, IndexSetCustomConfigSerializer):
            for value in ([], "invalid", 42):
                data = {"index_set_id": self.index.pk, "index_set_type": "single", "index_set_config": value}
                self.assertFalse(serializer(data=data).is_valid())
        self.personal.update_or_create({})
        self.shared.update_or_create({})
        UserIndexSetCustomConfig.objects.filter(index_set_id=self.index.pk).update(index_set_config=[])
        IndexSetCustomConfig.objects.filter(index_set_id=self.index.pk).update(index_set_config="bad")
        self.assertEqual(self.fields()["user_custom_config"]["filterSetting"][0]["field_name"], "b")
        self.assertEqual(UserIndexSetCustomConfig.objects.get(index_set_id=self.index.pk).index_set_config, [])
        self.assertEqual(IndexSetCustomConfig.objects.get(index_set_id=self.index.pk).index_set_config, "bad")

    def test_rule_rollback_keeps_cache(self):
        rule = self.attach_rule()
        with self.captureOnCommitCallbacks(execute=True):
            get_matched_config(self.index)
        key = IndexSetConfigRuleGroup.CACHE_KEY
        cached = cache.get(key)
        self.assertIsNotNone(cached)
        with self.captureOnCommitCallbacks(execute=True), transaction.atomic():
            rule.delete()
            transaction.set_rollback(True)
        self.assertEqual(cache.get(key), cached)

    def test_invalid_rules(self):
        for config in (
            {},
            {"x": []},
            {"display_fields": [""]},
            {"display_fields": [[]]},
            {"default_filter_fields": [["a", 3]]},
            {"sort_list": [["x", "bad"]]},
            {"grade_options": {"settings": [None]}},
        ):
            with self.assertRaises(ValidationError):
                validate_rule({"tags": ["example"]}, config)
        with self.assertRaises(ValidationError):
            validate_rule({}, {"display_fields": ["a"]})
