"""自定义上报局部更新不应把预读到的定位、排序字段覆盖回索引集。"""

from unittest.mock import Mock, patch

from django.test import SimpleTestCase, TestCase

from apps.log_databus.handlers.collector import base as collector
from apps.log_databus.handlers.etl import base as etl
from apps.log_databus.handlers.etl import transfer
from apps.log_search.models import LogIndexSet


class TestCustomUpdateFields(SimpleTestCase):
    def test_otlp_defaults_only_apply_to_new_index_sets(self):
        for index_set_id, fields in ((None, None), (1, None), (1, [])):
            with self.subTest(index_set_id=index_set_id, fields=fields):
                data = Mock(
                    collector_config_id=1,
                    collector_config_name="sample",
                    custom_type="otlp_log",
                    index_set_id=index_set_id,
                    bk_data_id=None,
                    etl_config=None,
                    table_id=None,
                )
                handler = collector.CollectorHandler(data=data)
                with (
                    patch.object(handler, "build_bk_data_name"),
                    patch.object(handler, "build_scene_labels"),
                    patch.object(collector.CollectorHandler, "obtain_parent_index_set_ids"),
                    patch.object(collector, "IndexSetHandler"),
                    patch.object(etl.EtlHandler, "get_instance") as get_etl,
                ):
                    update = get_etl.return_value.update_or_create
                    update.side_effect = RuntimeError("stop at ETL")
                    with self.assertRaisesRegex(RuntimeError, "stop at ETL"):
                        handler.custom_update(
                            collector_config_name="sample",
                            storage_cluster_id=2,
                            sort_fields=fields,
                            target_fields=fields,
                        )
                for key in ("sort_fields", "target_fields"):
                    if index_set_id is None:
                        self.assertTrue(update.call_args.kwargs[key])
                    else:
                        self.assertEqual(update.call_args.kwargs[key], fields)


class TestIndexSetFieldPreservation(TestCase):
    def test_partial_update_preserves_changes_made_during_metadata_write(self):
        index_set = LogIndexSet.objects.create(
            index_set_name="sample",
            scenario_id="log",
            storage_cluster_id=2,
            target_fields=["old"],
            sort_fields=["time"],
        )
        handler = transfer.TransferEtlHandler()
        handler.data = Mock(
            index_set_id=index_set.pk,
            collector_config_name="sample",
            bk_biz_id=1,
            table_id="sample",
            clean_template_id=None,
            is_clustering=False,
        )

        def update_metadata(*args, **kwargs):
            self.assertEqual(kwargs["target_fields"], ["old"])
            self.assertEqual(kwargs["sort_fields"], [])
            LogIndexSet.objects.filter(pk=index_set.pk).update(target_fields=["new"])

        with (
            patch.object(transfer, "StorageHandler") as storage,
            patch.object(handler, "check_es_storage_capacity"),
            patch.object(transfer.EtlStorage, "get_instance") as etl_storage,
            patch.object(transfer, "CollectorConfig"),
            patch.object(transfer, "CollectorHandler"),
            patch.object(transfer.user_operation_record, "delay"),
            patch.object(etl.IndexSetHandler, "update", return_value=index_set) as update_index,
        ):
            storage.return_value.get_cluster_info_by_id.return_value = {"cluster_config": {"version": "7.x"}}
            etl_storage.return_value.update_or_create_result_table.side_effect = update_metadata
            handler.update_or_create(
                etl_config="bk_log_json",
                table_id="sample",
                storage_cluster_id=2,
                retention=10,
                allocation_min_days=0,
                storage_replies=0,
                sort_fields=[],
                username="tester",
            )
        self.assertEqual(update_index.call_args.kwargs["target_fields"], ["new"])
        self.assertEqual(update_index.call_args.kwargs["sort_fields"], [])
