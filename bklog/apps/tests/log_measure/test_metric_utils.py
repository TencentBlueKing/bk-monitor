# -*- coding: utf-8 -*-
"""
Tencent is pleased to support the open source community by making BK-LOG 蓝鲸日志平台 available.
Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
BK-LOG 蓝鲸日志平台 is licensed under the MIT License.
"""
from unittest.mock import MagicMock, patch

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from apps.log_databus.constants import EtlConfig
from apps.log_databus.models import BKDataClean, CollectorConfig
from apps.log_measure.handlers.metric_collectors.business import BusinessMetricCollector
from apps.log_measure.handlers.metric_collectors.grafana import GrafanaMetricCollector
from apps.log_measure.handlers.metric_collectors.log_databus import CleanMetricCollector
from apps.log_measure.handlers.metric_collectors.log_search import IndexSetMetricCollector
from apps.log_measure.utils.metric import MetricUtils
from apps.log_search.models import LogIndexSet, Space


class TestMetricUtilsOnDemandSpaceQuery(TestCase):
    def setUp(self):
        MetricUtils.del_instance()
        self.space_biz = Space.objects.create(
            space_uid="bkcc__2",
            bk_biz_id=2,
            space_type_id="bkcc",
            space_type_name="业务",
            space_id="2",
            space_name="蓝鲸",
            properties={"resources": [{"resource_type": "bkci", "resource_id": "p1"}]},
        )
        self.space_neg = Space.objects.create(
            space_uid="bkci__proj_a",
            bk_biz_id=-101,
            space_type_id="bkci",
            space_type_name="研发项目",
            space_id="proj_a",
            space_name="项目A",
            properties={"extra": "large_payload"},
        )
        self.space_empty_name = Space.objects.create(
            space_uid="bkcc__3",
            bk_biz_id=3,
            space_type_id="bkcc",
            space_type_name="业务",
            space_id="3",
            space_name="",
        )
        self.space_deleted = Space.objects.create(
            space_uid="bkcc__999",
            bk_biz_id=999,
            space_type_id="bkcc",
            space_type_name="业务",
            space_id="999",
            space_name="已删除业务",
            is_deleted=True,
        )

    def tearDown(self):
        MetricUtils.del_instance()

    @patch.object(MetricUtils, "list_cluster_info")
    def test_init_and_report_ts_trigger_no_db_or_api_calls(self, mock_list_cluster_info):
        with self.assertNumQueries(0):
            util = MetricUtils.get_instance()
            _ = util.report_ts
            _ = util.time_range

        mock_list_cluster_info.assert_not_called()

    def test_prefetch_and_get_biz_names_on_demand_with_negative_cache(self):
        util = MetricUtils.get_instance()

        with CaptureQueriesContext(connection) as ctx:
            names = util.get_biz_names([2, "2", -101, 3, 999, 8888, None, True, "bad"])

        self.assertEqual(names, {2: "蓝鲸", -101: "项目A", 3: ""})
        self.assertEqual(len(ctx), 1)
        sql = ctx[0]["sql"]
        self.assertIn("log_search_space", sql)
        self.assertIn("bk_biz_id", sql)
        self.assertNotIn("properties", sql)

        # 命中缓存和负缓存后不再触发 SQL
        with self.assertNumQueries(0):
            self.assertEqual(util.get_biz_name(2), "蓝鲸")
            self.assertEqual(util.get_biz_name("2"), "蓝鲸")
            self.assertEqual(util.get_biz_name(-101), "项目A")
            self.assertEqual(util.get_biz_name(3), "")
            self.assertEqual(util.get_biz_name(999), 999)
            self.assertEqual(util.get_biz_name(8888), 8888)
            self.assertEqual(util.get_biz_name("invalid"), "invalid")

    def test_get_biz_names_respects_batch_size(self):
        util = MetricUtils.get_instance()

        with patch("apps.log_measure.utils.metric.SPACE_QUERY_BATCH_SIZE", 2):
            with self.assertNumQueries(2):
                names = util.get_biz_names([2, -101, 3])

        self.assertEqual(names, {2: "蓝鲸", -101: "项目A", 3: ""})

    def test_get_space_info_by_uids_on_demand_populates_biz_name_cache(self):
        util = MetricUtils.get_instance()

        with CaptureQueriesContext(connection) as ctx:
            space_map = util.get_space_info_by_uids(["bkcc__2", "bkci__proj_a", "bkcc__999", "missing__1", ""])

        self.assertEqual(set(space_map.keys()), {"bkcc__2", "bkci__proj_a"})
        self.assertEqual(space_map["bkcc__2"].bk_biz_id, 2)
        self.assertEqual(space_map["bkcc__2"].space_name, "蓝鲸")
        self.assertEqual(space_map["bkci__proj_a"].bk_biz_id, -101)
        self.assertEqual(len(ctx), 1)
        self.assertNotIn("properties", ctx[0]["sql"])

        # space_uid 查过的空间同时回填了 biz_name 缓存，缺失的 uid 也已负缓存
        with self.assertNumQueries(0):
            self.assertEqual(util.get_biz_name(2), "蓝鲸")
            self.assertEqual(util.get_biz_name(-101), "项目A")
            self.assertEqual(util.get_space_info_by_uids(["missing__1", "bkcc__999"]), {})

    def test_lazy_biz_info_and_space_info_skip_properties_column(self):
        util = MetricUtils.get_instance()

        with CaptureQueriesContext(connection) as ctx:
            biz_info = util.biz_info

        self.assertEqual(set(biz_info.keys()), {2, -101, 3})
        self.assertEqual(biz_info[2], {"bk_biz_id": 2, "bk_biz_name": "蓝鲸"})
        self.assertEqual(len(ctx), 1)
        self.assertNotIn("properties", ctx[0]["sql"])

        # 已加载 biz_info 后，按需查 biz_name 不再查库
        with self.assertNumQueries(0):
            self.assertEqual(util.get_biz_name(2), "蓝鲸")
            self.assertEqual(util.get_biz_name(7777), 7777)

        MetricUtils.del_instance()
        util2 = MetricUtils.get_instance()
        with CaptureQueriesContext(connection) as ctx2:
            space_info = util2.space_info

        self.assertEqual(set(space_info.keys()), {"bkcc__2", "bkci__proj_a", "bkcc__3"})
        self.assertEqual(space_info["bkcc__2"].bk_biz_id, 2)
        self.assertEqual(len(ctx2), 1)
        self.assertNotIn("properties", ctx2[0]["sql"])

    @patch.object(
        MetricUtils,
        "list_cluster_info",
        return_value=[{"cluster_config": {"cluster_id": 10, "cluster_name": "es-1"}}],
    )
    def test_cluster_infos_is_lazy(self, mock_list_cluster_info):
        util = MetricUtils.get_instance()
        mock_list_cluster_info.assert_not_called()

        self.assertIn(10, util.cluster_infos)
        self.assertIn(10, util.cluster_infos)
        mock_list_cluster_info.assert_called_once()

    def test_business_metric_does_not_select_properties(self):
        with CaptureQueriesContext(connection) as ctx:
            metrics = BusinessMetricCollector.business()

        self.assertEqual(metrics[0].metric_name, "total")
        self.assertEqual(metrics[0].metric_value, 3)
        space_queries = [q["sql"] for q in ctx if "log_search_space" in q["sql"]]
        self.assertEqual(len(space_queries), 1)
        self.assertNotIn("properties", space_queries[0])

    @patch("apps.log_measure.handlers.metric_collectors.business.FeatureToggleObject.switch", return_value=True)
    @patch("apps.log_measure.handlers.metric_collectors.log_databus.FeatureToggleObject.switch", return_value=True)
    def test_clean_metrics_query_spaces_on_demand(self, _mock_databus_switch, _mock_biz_switch):
        c1 = CollectorConfig.objects.create(
            collector_config_name="c1",
            bk_biz_id=2,
            collector_scenario_id="row",
            category_id="os",
            index_set_id=1001,
            etl_config=EtlConfig.BK_LOG_JSON,
            table_id="2_bklog.c1",
            bk_data_id=2001,
        )
        # 已删除空间下的采集项应被过滤掉
        CollectorConfig.objects.create(
            collector_config_name="c_deleted",
            bk_biz_id=999,
            collector_scenario_id="row",
            category_id="os",
            index_set_id=1002,
            etl_config=EtlConfig.BK_LOG_JSON,
            table_id="999_bklog.c_deleted",
            bk_data_id=2002,
        )
        # 纯文本清洗应被排除
        CollectorConfig.objects.create(
            collector_config_name="c_text",
            bk_biz_id=-101,
            collector_scenario_id="row",
            category_id="os",
            index_set_id=1003,
            etl_config=EtlConfig.BK_LOG_TEXT,
            table_id="-101_bklog.c_text",
            bk_data_id=2003,
        )
        BKDataClean.objects.create(
            bk_biz_id=-101,
            collector_config_id=c1.collector_config_id,
            raw_data_id=2001,
            result_table_id="2_bklog_bkdata_c1",
            log_index_set_id=1004,
            status="started",
            status_en="started",
            result_table_name="c1",
            result_table_name_alias="c1",
            data_name="data_c1",
            data_type="clean",
            storage_type="es",
            storage_cluster="es_default",
            is_authorized=True,
        )
        # 软删除的 BKDataClean 应被过滤
        BKDataClean.objects.create(
            bk_biz_id=3,
            collector_config_id=c1.collector_config_id,
            raw_data_id=2009,
            result_table_id="3_bklog_bkdata_deleted",
            log_index_set_id=1005,
            status="started",
            status_en="started",
            result_table_name="c_del",
            result_table_name_alias="c_del",
            data_name="data_del",
            data_type="clean",
            storage_type="es",
            storage_cluster="es_default",
            is_authorized=True,
            is_deleted=True,
        )

        with CaptureQueriesContext(connection) as ctx:
            biz_count = BusinessMetricCollector.get_clean_biz_usage()

        self.assertEqual(biz_count, 1)
        space_queries = [q["sql"] for q in ctx if "log_search_space" in q["sql"]]
        self.assertEqual(len(space_queries), 1)
        self.assertIn("IN (", space_queries[0])
        self.assertNotIn("properties", space_queries[0])

        MetricUtils.del_instance()
        with CaptureQueriesContext(connection) as ctx2:
            cleans = CleanMetricCollector.get_clean_config()

        self.assertEqual(list(cleans.keys()), [2])
        self.assertEqual(len(cleans[2]), 2)
        space_queries2 = [q["sql"] for q in ctx2 if "log_search_space" in q["sql"]]
        self.assertEqual(len(space_queries2), 1)
        self.assertIn("IN (", space_queries2[0])
        self.assertNotIn("properties", space_queries2[0])

    def test_index_set_metric_queries_only_referenced_space_uids(self):
        LogIndexSet.objects.create(
            index_set_name="idx_active",
            space_uid="bkcc__2",
            scenario_id="log",
            is_active=True,
        )
        LogIndexSet.objects.create(
            index_set_name="idx_deleted_space",
            space_uid="bkcc__999",
            scenario_id="log",
            is_active=True,
        )

        with CaptureQueriesContext(connection) as ctx:
            metrics = IndexSetMetricCollector.index_set()

        total_metric = next(m for m in metrics if m.metric_name == "total")
        count_metrics = [m for m in metrics if m.metric_name == "count"]
        self.assertEqual(total_metric.metric_value, 1)
        self.assertEqual(len(count_metrics), 1)
        self.assertEqual(count_metrics[0].dimensions["bk_biz_id"], 2)
        self.assertEqual(count_metrics[0].dimensions["bk_biz_name"], "蓝鲸")

        space_queries = [q["sql"] for q in ctx if "log_search_space" in q["sql"]]
        self.assertEqual(len(space_queries), 1)
        self.assertIn("space_uid", space_queries[0])
        self.assertNotIn("properties", space_queries[0])

    @patch("apps.log_measure.handlers.metric_collectors.grafana.grafana_client")
    def test_grafana_dashboard_filters_orgs_on_demand(self, mock_grafana):
        orgs_resp = MagicMock()
        orgs_resp.json.return_value = [
            {"id": 1, "name": "2"},
            {"id": 2, "name": "999"},
            {"id": 3, "name": "non_numeric"},
        ]
        dashboards_resp = MagicMock()
        dashboards_resp.json.return_value = []
        mock_grafana.get_all_organization.return_value = orgs_resp
        mock_grafana.search_dashboard.return_value = dashboards_resp

        with CaptureQueriesContext(connection) as ctx:
            metrics = GrafanaMetricCollector.grafana_dashboard()

        self.assertEqual(len(metrics), 2)
        self.assertEqual(metrics[0].dimensions["bk_biz_id"], 2)
        self.assertEqual(metrics[0].dimensions["bk_biz_name"], "蓝鲸")
        space_queries = [q["sql"] for q in ctx if "log_search_space" in q["sql"]]
        self.assertEqual(len(space_queries), 1)
        self.assertIn("bk_biz_id", space_queries[0])
        self.assertNotIn("properties", space_queries[0])

    def test_clean_biz_usage_deduplicates_multiple_collectors_per_biz(self):
        c1 = CollectorConfig.objects.create(
            collector_config_name="c1",
            bk_biz_id=2,
            collector_scenario_id="row",
            category_id="os",
            index_set_id=3001,
            etl_config=EtlConfig.BK_LOG_JSON,
            table_id="2_bklog.c1",
            bk_data_id=3001,
        )
        c2 = CollectorConfig.objects.create(
            collector_config_name="c2",
            bk_biz_id=2,
            collector_scenario_id="row",
            category_id="os",
            index_set_id=3002,
            etl_config=EtlConfig.BK_LOG_JSON,
            table_id="2_bklog.c2",
            bk_data_id=3002,
        )
        # 显式制造不同 updated_at，验证默认 -updated_at 排序不会破坏 bk_biz_id 去重
        CollectorConfig.objects.filter(collector_config_id=c1.collector_config_id).update(
            updated_at="2026-12-08 10:00:00+00:00"
        )
        CollectorConfig.objects.filter(collector_config_id=c2.collector_config_id).update(
            updated_at="2026-12-08 11:00:00+00:00"
        )

        # 场景 1：高级清洗开关关闭
        with patch("apps.log_measure.handlers.metric_collectors.business.FeatureToggleObject.switch", return_value=False):
            with CaptureQueriesContext(connection) as ctx:
                count_switch_off = BusinessMetricCollector.get_clean_biz_usage()
        self.assertEqual(count_switch_off, 1)
        collector_sql = next(q["sql"] for q in ctx if "log_databus_collectorconfig" in q["sql"])
        self.assertNotIn("updated_at", collector_sql)

        # 场景 2：高级清洗开关开启但无 BKDataClean 记录
        MetricUtils.del_instance()
        with patch("apps.log_measure.handlers.metric_collectors.business.FeatureToggleObject.switch", return_value=True):
            count_no_bkdata = BusinessMetricCollector.get_clean_biz_usage()
        self.assertEqual(count_no_bkdata, 1)

    def test_lazy_space_properties_do_not_poison_cache_on_query_failure(self):
        util = MetricUtils.get_instance()

        def _failing_iter():
            raise RuntimeError("transient db error")
            yield  # pragma: no cover

        with patch("apps.log_measure.utils.metric.Space.objects.all") as mock_all:
            mock_all.return_value.values.return_value = _failing_iter()
            with self.assertRaises(RuntimeError):
                _ = util.biz_info

        # 查询恢复后同一实例应能正常重新加载而非命中空缓存
        self.assertIsNone(util._biz_info)
        self.assertEqual(util.get_biz_name(2), "蓝鲸")
        self.assertEqual(len(util.biz_info), 3)

        MetricUtils.del_instance()
        util2 = MetricUtils.get_instance()
        with patch("apps.log_measure.utils.metric.Space.objects.all") as mock_all2:
            mock_all2.return_value.values.return_value = _failing_iter()
            with self.assertRaises(RuntimeError):
                _ = util2.space_info

        self.assertIsNone(util2._space_info)
        self.assertEqual(len(util2.space_info), 3)

    @patch("apps.log_measure.handlers.metric_collectors.business.FeatureToggleObject.switch", return_value=True)
    @patch("apps.log_measure.handlers.metric_collectors.log_databus.FeatureToggleObject.switch", return_value=True)
    def test_bkdata_clean_collector_lookup_is_batched_and_narrow(self, _mock_databus_switch, _mock_biz_switch):
        collectors = []
        for idx, biz_id in enumerate([2, -101, 3], start=1):
            c = CollectorConfig.objects.create(
                collector_config_name=f"batch_c_{idx}",
                bk_biz_id=biz_id,
                collector_scenario_id="row",
                category_id="os",
                index_set_id=4000 + idx,
                etl_config=EtlConfig.BK_LOG_TEXT,
                table_id=f"{biz_id}_bklog.c_{idx}",
                bk_data_id=4000 + idx,
            )
            collectors.append(c)
            BKDataClean.objects.create(
                bk_biz_id=biz_id,
                collector_config_id=c.collector_config_id,
                raw_data_id=4000 + idx,
                result_table_id=f"{biz_id}_bklog_bkdata_{idx}",
                log_index_set_id=5000 + idx,
                status="started",
                status_en="started",
                result_table_name=f"c_{idx}",
                result_table_name_alias=f"c_{idx}",
                data_name=f"data_{idx}",
                data_type="clean",
                storage_type="es",
                storage_cluster="es_default",
                is_authorized=True,
            )

        with patch("apps.log_measure.handlers.metric_collectors.business.SPACE_QUERY_BATCH_SIZE", 2):
            with CaptureQueriesContext(connection) as ctx_biz:
                biz_count = BusinessMetricCollector.get_clean_biz_usage()
        self.assertEqual(biz_count, 3)
        biz_in_queries = [
            q["sql"]
            for q in ctx_biz
            if "log_databus_collectorconfig" in q["sql"] and "collector_config_id" in q["sql"] and "IN (" in q["sql"]
        ]
        self.assertEqual(len(biz_in_queries), 2)

        MetricUtils.del_instance()
        with patch("apps.log_measure.handlers.metric_collectors.log_databus.SPACE_QUERY_BATCH_SIZE", 2):
            with CaptureQueriesContext(connection) as ctx_cfg:
                cleans = CleanMetricCollector.get_clean_config()
        self.assertEqual(set(cleans.keys()), {2, -101, 3})
        cfg_collector_queries = [q["sql"] for q in ctx_cfg if "log_databus_collectorconfig" in q["sql"]]
        cfg_in_queries = [q for q in cfg_collector_queries if "collector_config_id" in q and "IN (" in q]
        self.assertEqual(len(cfg_in_queries), 2)
        for sql in cfg_collector_queries:
            self.assertNotIn("params", sql)

