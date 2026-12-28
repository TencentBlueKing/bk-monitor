from django.test import SimpleTestCase

from apps.log_unifyquery.handler.pattern import UnifyQueryPatternHandler


class TestUnifyQueryPatternHandler(SimpleTestCase):
    def test_signature_alias_is_restored_without_group_dimension(self):
        result = {"series": [{"group_keys": ["signature"], "group_values": ["s"], "values": [[0, 1]]}]}

        reordered = UnifyQueryPatternHandler.deal_with_result_clustering_dimensions_order(result, ["__dist_05"])

        self.assertEqual(reordered["series"][0]["group_keys"], ["__dist_05"])
        self.assertEqual(reordered["series"][0]["group_values"], ["s"])
        self.assertEqual(
            UnifyQueryPatternHandler.handle_result_formats(reordered),
            [{"key": "s", "doc_count": 1, "group": "", "group_values": []}],
        )

    def test_signature_alias_is_ordered_before_group_dimension(self):
        result = {"series": [{"group_keys": ["field", "signature"], "group_values": ["a|b", "s"], "values": [[0, 2]]}]}

        reordered = UnifyQueryPatternHandler.deal_with_result_clustering_dimensions_order(
            result, ["__dist_05", "field"]
        )

        self.assertEqual(reordered["series"][0]["group_keys"], ["__dist_05", "field"])
        self.assertEqual(reordered["series"][0]["group_values"], ["s", "a|b"])
        self.assertEqual(
            UnifyQueryPatternHandler.handle_result_formats(reordered),
            [{"key": "s", "doc_count": 2, "group": "a|b", "group_values": ["a|b"]}],
        )
