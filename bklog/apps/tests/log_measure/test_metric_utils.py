# -*- coding: utf-8 -*-
"""
Tencent is pleased to support the open source community by making BK-LOG 蓝鲸日志平台 available.
Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
BK-LOG 蓝鲸日志平台 is licensed under the MIT License.
"""
from unittest.mock import patch

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from apps.log_measure.utils.metric import MetricUtils
from apps.log_search.models import Space


class TestMetricUtilsLazyLoad(TestCase):
    def setUp(self):
        MetricUtils.del_instance()
        Space.objects.create(
            space_uid="bkcc__2",
            bk_biz_id=2,
            space_type_id="bkcc",
            space_type_name="业务",
            space_id="2",
            space_name="蓝鲸",
            properties={"resources": [{"resource_type": "bkci", "resource_id": "p1"}]},
        )
        Space.objects.create(
            space_uid="bkci__proj_a",
            bk_biz_id=-101,
            space_type_id="bkci",
            space_type_name="研发项目",
            space_id="proj_a",
            space_name="项目A",
        )
        Space.objects.create(
            space_uid="bkcc__3",
            bk_biz_id=3,
            space_type_id="bkcc",
            space_type_name="业务",
            space_id="3",
            space_name="",
        )
        Space.objects.create(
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

    def test_space_data_lazy_loaded_once_without_properties_and_excludes_deleted(self):
        util = MetricUtils.get_instance()

        with CaptureQueriesContext(connection) as ctx:
            biz_info = util.biz_info
            space_info = util.space_info
            self.assertEqual(util.get_biz_name(2), "蓝鲸")
            self.assertEqual(util.get_biz_name("2"), "蓝鲸")
            self.assertEqual(util.get_biz_name(-101), "项目A")
            self.assertEqual(util.get_biz_name(3), "")
            self.assertEqual(util.get_biz_name(999), 999)
            self.assertEqual(util.get_biz_name(8888), 8888)

        self.assertEqual(set(biz_info.keys()), {2, -101, 3})
        self.assertEqual(set(space_info.keys()), {"bkcc__2", "bkci__proj_a", "bkcc__3"})
        self.assertEqual(space_info["bkcc__2"].bk_biz_id, 2)
        self.assertEqual(space_info["bkcc__2"].space_uid, "bkcc__2")
        self.assertEqual(space_info["bkcc__2"].space_name, "蓝鲸")
        self.assertEqual(len(ctx), 1)
        self.assertIn("is_deleted", ctx[0]["sql"])
        self.assertNotIn("properties", ctx[0]["sql"])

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

    def test_query_failure_does_not_poison_space_cache(self):
        util = MetricUtils.get_instance()

        def _failing_iter():
            raise RuntimeError("transient db error")
            yield  # pragma: no cover

        with patch("apps.log_measure.utils.metric.Space.objects.all") as mock_all:
            mock_all.return_value.values_list.return_value = _failing_iter()
            with self.assertRaises(RuntimeError):
                _ = util.biz_info

        self.assertIsNone(util._biz_info)
        self.assertIsNone(util._space_info)
        self.assertEqual(util.get_biz_name(2), "蓝鲸")
        self.assertEqual(len(util.space_info), 3)
