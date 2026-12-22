"""单索引集常驻筛选：公共配置、字段响应与个人偏好的读写。"""

from unittest.mock import patch

from django.test import TestCase
from rest_framework.exceptions import PermissionDenied
from rest_framework.parsers import JSONParser
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from apps.iam import ActionEnum
from apps.log_search.handlers.index_set import IndexSetCustomConfigHandler, UserIndexSetConfigHandler
from apps.log_search.models import LogIndexSet, UserIndexSetCustomConfig
from apps.log_search.serializers import IndexSetCustomConfigSerializer
from apps.log_search.views.search_views import SearchViewSet


def field(name, **kwargs):
    return {"field_name": name, "field_type": "keyword", "field_operator": [{"operator": "="}], **kwargs}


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
        self.assertEqual(self.save_config(config, personal=True), config)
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
