from unittest.mock import call, patch

from django.db import connection
from django.test import TestCase, TransactionTestCase

from apps.iam.handlers.resources import Indices
from apps.log_search.models import Space, SpaceApi
from bkm_space.utils import batch_space_uid_to_bk_biz_id


def create_space(uid, pk, **fields):
    space_type, space_id = uid.split("__", 1)
    return Space.objects.create(
        id=pk, space_uid=uid, space_type_id=space_type, space_id=space_id, bk_biz_id=-pk, **fields
    )


class SpaceBatchDetailTest(TestCase):
    @patch("apps.log_search.models.TransferApi.get_space_detail")
    def test_duplicate_uid_uses_first_active_row(self, metadata):
        uid = "bkci__project"
        create_space(uid, 8, is_deleted=True)
        create_space(uid, 12)
        create_space(uid, 10)

        with self.assertNumQueries(2):
            details = SpaceApi.batch_get_space_detail({uid})

        self.assertEqual(details[uid].id, 10)
        metadata.assert_not_called()

    @patch("apps.log_search.models.TransferApi.get_space_detail")
    def test_batch_misses_use_metadata_without_single_row_queries(self, metadata):
        expected = {"bkci__first": 10, "bkci__second": 12}
        metadata.side_effect = lambda params: {
            "id": expected[f"bkci__{params['space_id']}"],
            "space_type_id": "bkci",
        }

        with self.assertNumQueries(1):
            details = SpaceApi.batch_get_space_detail(set(expected))

        self.assertEqual({uid: detail.id for uid, detail in details.items()}, expected)
        metadata.assert_has_calls(
            [
                call({"space_type_id": "bkci", "space_id": "first", "no_request": True}),
                call({"space_type_id": "bkci", "space_id": "second", "no_request": True}),
            ],
            any_order=True,
        )
        self.assertEqual(metadata.call_count, 2)

    @patch.object(SpaceApi, "BATCH_GET_SPACE_SIZE", 2)
    def test_resolves_more_than_one_batch(self):
        expected = {"bkci__first": 10, "bkci__second": 12, "bkci__third": 14}
        for uid, pk in expected.items():
            create_space(uid, pk)

        with self.assertNumQueries(4):
            details = SpaceApi.batch_get_space_detail(set(expected))

        self.assertEqual({uid: detail.id for uid, detail in details.items()}, expected)

    def test_empty_uid_maps_to_zero_without_space_queries(self):
        with self.assertNumQueries(0):
            result = batch_space_uid_to_bk_biz_id([None, "", "bkcc__7"])

        self.assertEqual(result, {None: 0, "": 0, "bkcc__7": 7})


class SpaceBatchDetailCollationTest(TransactionTestCase):
    def test_case_variants_match_single_lookup_and_iam_path(self):
        collation = {"sqlite": "nocase", "mysql": "utf8mb4_general_ci"}.get(connection.vendor)
        if collation is None:
            self.skipTest("当前数据库未配置大小写不敏感的测试排序规则")

        original_field = Space._meta.get_field("space_uid")
        test_field = original_field.clone()
        test_field.set_attributes_from_name(original_field.name)
        test_field.model = Space
        test_field.db_collation = collation

        with connection.schema_editor() as editor:
            editor.alter_field(Space, original_field, test_field)
        try:
            self._check_case_variants()
        finally:
            with connection.schema_editor() as editor:
                editor.alter_field(Space, test_field, original_field)

    def _check_case_variants(self):
        create_space("bkci__Project", 10)
        create_space("bkci__project", 12)
        requested_uids = {"bkci__project", "bkci__PROJECT"}
        self.assertEqual(SpaceApi.get_space_detail("bkci__project").id, 10)

        with self.assertNumQueries(2):
            ids = batch_space_uid_to_bk_biz_id(requested_uids)

        self.assertEqual(ids, {"bkci__project": -10, "bkci__PROJECT": -10})
        resource = Indices.create_simple_instance(
            "1", {"space_uid": "bkci__project", "bk_biz_id": ids["bkci__project"]}, path_bk_biz_id=ids["bkci__project"]
        )
        self.assertEqual(resource.attribute["_bk_iam_path_"], "/space,-10/")
