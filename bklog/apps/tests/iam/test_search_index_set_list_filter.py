from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.db import connection
from django.test import SimpleTestCase, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from rest_framework.response import Response
from rest_framework.test import APIRequestFactory

from apps.iam.handlers.actions import ActionEnum
from apps.log_search.constants import PLATFORM_INDEX_OWNER_SPACE_UID_FIELD
from apps.log_search.models import LogIndexSet, LogIndexSetData, Scenario, Space, SpaceApi
from apps.log_search.views.search_views import SearchViewSet


class SearchIndexSetListPermissionAnnotateTest(SimpleTestCase):
    @override_settings(IGNORE_IAM_PERMISSION=False)
    @patch("apps.iam.handlers.permission.Permission")
    @patch("apps.log_search.views.search_views.IndexSetHandler")
    def test_list_annotates_permission_without_removing_rows(self, handler_cls, permission_cls):
        handler_cls.return_value.get_user_index_set.return_value = [
            {
                "index_set_id": 1,
                "bk_biz_id": 2,
                "space_uid": "bkcc__2",
                "children": [
                    {"index_set_id": 11, "bk_biz_id": 2, "space_uid": "bkcc__2"},
                    {"index_set_id": 12, "bk_biz_id": 2, "space_uid": "bkcc__2"},
                ],
            },
            {"index_set_id": 2, "bk_biz_id": 2, "space_uid": "bkcc__2"},
        ]
        permission_cls.return_value.batch_is_allowed.return_value = {
            "1": {ActionEnum.SEARCH_LOG.id: True},
            "11": {ActionEnum.SEARCH_LOG.id: True},
            "12": {ActionEnum.SEARCH_LOG.id: False},
            "2": {ActionEnum.SEARCH_LOG.id: False},
        }

        view = SearchViewSet()
        view.request = SimpleNamespace()
        view.format_kwarg = None
        view.params_valid = MagicMock(return_value={"space_uid": "bkcc__2", "is_group": True})

        response = view.list(view.request)
        self.assertIsInstance(response, Response)
        self.assertEqual(len(response.data), 2)
        self.assertEqual(response.data[0]["index_set_id"], 1)
        self.assertEqual([child["index_set_id"] for child in response.data[0]["children"]], [11, 12])
        self.assertTrue(response.data[0]["permission"][ActionEnum.SEARCH_LOG.id])
        self.assertFalse(response.data[0]["children"][1]["permission"][ActionEnum.SEARCH_LOG.id])
        self.assertFalse(response.data[1]["permission"][ActionEnum.SEARCH_LOG.id])

    @override_settings(IGNORE_IAM_PERMISSION=False)
    @patch("apps.iam.handlers.permission.Permission")
    @patch("apps.log_search.views.search_views.IndexSetHandler")
    def test_list_skips_items_without_index_set_id(self, handler_cls, permission_cls):
        handler_cls.return_value.get_user_index_set.return_value = [
            {"index_set_id": None, "bk_biz_id": 2, "space_uid": "bkcc__2"},
            {"index_set_id": 1, "bk_biz_id": 2, "space_uid": "bkcc__2"},
        ]
        permission_cls.return_value.batch_is_allowed.return_value = {
            "1": {ActionEnum.SEARCH_LOG.id: True},
            "None": {ActionEnum.SEARCH_LOG.id: False},
        }

        view = SearchViewSet()
        view.request = SimpleNamespace()
        view.format_kwarg = None
        view.params_valid = MagicMock(return_value={"space_uid": "bkcc__2", "is_group": False})

        response = view.list(view.request)
        self.assertEqual(len(response.data), 2)
        self.assertNotIn("permission", response.data[0])
        self.assertTrue(response.data[1]["permission"][ActionEnum.SEARCH_LOG.id])


class SearchIndexSetListSpaceQueryTest(TestCase):
    @override_settings(IGNORE_IAM_PERMISSION=False)
    @patch("apps.log_search.models.cache.get", return_value=None)
    @patch.object(SearchViewSet, "get_permissions", return_value=[])
    @patch("apps.iam.handlers.permission.Permission.batch_is_allowed")
    def test_related_indexes_and_iam_share_batched_business_ids(self, batch_is_allowed, *_):
        space_uids = {"bkcc__7": 7, "bkci__project": -10, "bkci__another": -11}
        for space_uid, bk_biz_id in space_uids.items():
            space_type, space_id = space_uid.split("__", 1)
            resources = (
                [{"resource_type": "bkci", "resource_id": "project"}, {"resource_type": "bkci", "resource_id": "another"}]
                if space_type == "bkcc"
                else [{"resource_type": "bkcc", "resource_id": "7"}]
            )
            Space.objects.create(
                id=abs(bk_biz_id),
                space_uid=space_uid,
                bk_biz_id=bk_biz_id,
                space_type_id=space_type,
                space_id=space_id,
                properties={"resources": resources},
            )
        expected_spaces = {}
        for number, space_uid in enumerate(["bkcc__7", "bkci__another", "bkcc__8"] + ["bkci__project"] * 38):
            is_platform_index = space_uid == "bkcc__8"
            index_set = LogIndexSet.objects.create(
                index_set_name=f"index_{number}",
                space_uid=space_uid,
                scenario_id=Scenario.ES,
                is_platform_index=is_platform_index,
                platform_index_visibility={"type": "multi_biz", "bk_biz_ids": [7]} if is_platform_index else {},
            )
            LogIndexSetData.objects.create(
                index_set_id=index_set.pk,
                result_table_id=f"rt_{index_set.pk}",
                scenario_id=Scenario.ES,
                apply_status=LogIndexSetData.Status.NORMAL,
            )
            expected_spaces[index_set.pk] = "bkcc__7" if is_platform_index else space_uid
            if is_platform_index:
                platform_index_set_id = index_set.pk

        action_id = ActionEnum.SEARCH_LOG.id
        batch_is_allowed.return_value = {str(index_set_id): {action_id: True} for index_set_id in expected_spaces}
        request = APIRequestFactory().get("/search/index_set/", {"space_uid": "bkcc__7"})
        with CaptureQueriesContext(connection) as queries:
            response = SearchViewSet.as_view({"get": "list"})(request)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["result"], response.data)
        items = response.data["data"]
        self.assertEqual({item["index_set_id"]: item["space_uid"] for item in items}, expected_spaces)
        for item in items:
            self.assertEqual(item["bk_biz_id"], space_uids[item["space_uid"]])
            self.assertTrue(item["permission"][action_id])
            if item["index_set_id"] == platform_index_set_id:
                self.assertEqual(item[PLATFORM_INDEX_OWNER_SPACE_UID_FIELD], "bkcc__8")
        batch_is_allowed.assert_called_once()
        for (resource,) in batch_is_allowed.call_args.args[1]:
            space_uid = expected_spaces[int(resource.id)]
            self.assertEqual(
                resource.attribute,
                {
                    "space_uid": space_uid,
                    "bk_biz_id": space_uids[space_uid],
                    "_bk_iam_path_": f"/space,{space_uids[space_uid]}/",
                },
            )

        space_table = connection.ops.quote_name(Space._meta.db_table)
        space_queries = [query["sql"] for query in queries if space_table in query["sql"]]
        self.assertLessEqual(len(space_queries), 8)

        SpaceApi.clear_space_detail_cache()
        self.addCleanup(SpaceApi.clear_space_detail_cache)
        with patch.object(SpaceApi, "SPACE_DETAIL_CACHE_TTL", 60):
            with CaptureQueriesContext(connection) as cold_queries:
                cold_response = SearchViewSet.as_view({"get": "list"})(request)
            self.assertEqual(cold_response.status_code, 200)
            cold_space_queries = [query["sql"] for query in cold_queries if space_table in query["sql"]]
            self.assertLessEqual(len(cold_space_queries), 2)

            with CaptureQueriesContext(connection) as warm_queries:
                warm_response = SearchViewSet.as_view({"get": "list"})(request)
            self.assertEqual(warm_response.status_code, 200)
            warm_space_queries = [query["sql"] for query in warm_queries if space_table in query["sql"]]
            self.assertEqual(len(warm_space_queries), 0)
