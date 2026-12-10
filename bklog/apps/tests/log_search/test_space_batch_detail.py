from contextlib import contextmanager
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

        with self.assertNumQueries(1):
            details = SpaceApi.batch_get_space_detail({uid})

        self.assertEqual(details[uid].id, 10)
        metadata.assert_not_called()

    @patch("apps.log_search.models.TransferApi.get_space_detail")
    def test_batch_misses_go_directly_to_metadata_without_redundant_single_queries(self, metadata):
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

    def test_space_detail_cache_hits_and_isolates_mutations(self):
        create_space("bkci__first", 10, properties={"resources": []})
        create_space("bkci__second", 12, properties={"resources": []})

        SpaceApi.clear_space_detail_cache()
        self.addCleanup(SpaceApi.clear_space_detail_cache)
        with patch.object(SpaceApi, "SPACE_DETAIL_CACHE_TTL", 60):
            with self.assertNumQueries(1):
                first = SpaceApi.get_space_detail(space_uid="bkci__first")
            first.extend["mutated"] = True

            with self.assertNumQueries(0):
                cached_first = SpaceApi.get_space_detail(space_uid="bkci__first")
            self.assertEqual(cached_first.id, 10)
            self.assertNotIn("mutated", cached_first.extend)

            with self.assertNumQueries(1):
                details = SpaceApi.batch_get_space_detail({"bkci__first", "bkci__second"})
            self.assertEqual({uid: detail.id for uid, detail in details.items()}, {"bkci__first": 10, "bkci__second": 12})

            with self.assertNumQueries(0):
                self.assertEqual(SpaceApi.get_space_detail(space_uid="bkci__second").id, 12)

            with self.assertNumQueries(1):
                self.assertEqual(SpaceApi.get_space_detail(id=10).space_uid, "bkci__first")
            with self.assertNumQueries(0):
                self.assertEqual(SpaceApi.get_space_detail(id=10).space_uid, "bkci__first")

            with patch.object(SpaceApi, "_get_space_detail_from_metadata", return_value=None) as metadata:
                with self.assertNumQueries(1):
                    self.assertIsNone(SpaceApi.get_space_detail(space_uid="bkci__missing"))
                with self.assertNumQueries(1):
                    self.assertIsNone(SpaceApi.get_space_detail(space_uid="bkci__missing"))
                self.assertEqual(metadata.call_count, 2)

    @patch("apps.log_search.models.TransferApi.get_space_detail")
    def test_space_detail_with_both_parameters_bypasses_cache(self, metadata):
        local = create_space("bkci__local", 10)
        fallback = create_space("bkci__fallback", 11)
        remote_uid = "bkci__remote"
        metadata.return_value = {"id": 12, "space_type_id": "bkci", "space_id": "remote", "space_uid": remote_uid}

        SpaceApi.clear_space_detail_cache()
        self.addCleanup(SpaceApi.clear_space_detail_cache)
        with patch.object(SpaceApi, "SPACE_DETAIL_CACHE_TTL", 60):
            self.assertEqual(SpaceApi.get_space_detail(space_uid=local.space_uid, id=fallback.id).id, local.id)
            self.assertEqual(SpaceApi.get_space_detail(space_uid=remote_uid, id=fallback.id).id, fallback.id)
            self.assertEqual(SpaceApi.batch_get_space_detail({remote_uid})[remote_uid].id, 12)
            self.assertEqual(SpaceApi.get_space_detail(space_uid=remote_uid).id, 12)
            self.assertEqual(SpaceApi.get_space_detail(space_uid=remote_uid, id=fallback.id).id, fallback.id)

        metadata.assert_called_once_with({"space_type_id": "bkci", "space_id": "remote", "no_request": True})

    def test_empty_uid_maps_to_zero_without_space_queries(self):
        with self.assertNumQueries(0):
            result = batch_space_uid_to_bk_biz_id([None, "", "bkcc__7"])

        self.assertEqual(result, {None: 0, "": 0, "bkcc__7": 7})


class SpaceBatchDetailCollationTest(TransactionTestCase):
    def test_case_sensitive_uids_resolve_to_distinct_rows_in_one_batch(self):
        collation = {"sqlite": "binary", "mysql": "utf8mb4_bin"}.get(connection.vendor)
        with self._space_uid_collation(collation):
            create_space("bkci__Project", 10)
            create_space("bkci__project", 12)

            with self.assertNumQueries(1):
                ids = batch_space_uid_to_bk_biz_id({"bkci__Project", "bkci__project"})

        self.assertEqual(ids, {"bkci__Project": -10, "bkci__project": -12})

    def test_case_variants_match_single_lookup_and_iam_path(self):
        collation = {"sqlite": "nocase", "mysql": "utf8mb4_general_ci"}.get(connection.vendor)
        with self._space_uid_collation(collation):
            self._check_case_variants()

    @contextmanager
    def _space_uid_collation(self, collation):
        if collation is None:
            self.skipTest("当前数据库未配置所需的测试排序规则")

        original_field = Space._meta.get_field("space_uid")
        test_field = original_field.clone()
        test_field.set_attributes_from_name(original_field.name)
        test_field.model = Space
        test_field.db_collation = collation

        with connection.schema_editor() as editor:
            editor.alter_field(Space, original_field, test_field)
        try:
            yield
        finally:
            with connection.schema_editor() as editor:
                editor.alter_field(Space, test_field, original_field)

    def _check_case_variants(self):
        create_space("bkci__Project", 10)
        create_space("bkci__project", 12)
        requested_uids = {"bkci__Project", "bkci__project", "bkci__PROJECT"}
        if connection.vendor == "mysql":
            requested_uids.add("bkci__próject")
        self.assertEqual(SpaceApi.get_space_detail("bkci__project").id, 10)

        with self.assertNumQueries(len(requested_uids)):
            ids = batch_space_uid_to_bk_biz_id(requested_uids)

        self.assertEqual(ids, dict.fromkeys(requested_uids, -10))
        with self.assertNumQueries(0):
            resource = Indices.create_simple_instance(
                "1",
                {"space_uid": "bkci__project", "bk_biz_id": ids["bkci__project"]},
                path_bk_biz_id=ids["bkci__project"],
            )
        self.assertEqual(resource.attribute["_bk_iam_path_"], "/space,-10/")
