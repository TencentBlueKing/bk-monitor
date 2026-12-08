"""
Tencent is pleased to support the open source community by making BK-LOG 蓝鲸日志平台 available.
Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
BK-LOG 蓝鲸日志平台 is licensed under the MIT License.
License for BK-LOG 蓝鲸日志平台:
--------------------------------------------------------------------
Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
documentation files (the "Software"), to deal in the Software without restriction, including without limitation
the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software,
and to permit persons to whom the Software is furnished to do so, subject to the following conditions:
The above copyright notice and this permission notice shall be included in all copies or substantial
portions of the Software.
THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT
LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN
NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY,
WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE
SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
We undertake not to change the open source license (MIT license) applicable to the current version of
the project delivered to anyone in the future.
"""

from unittest.mock import patch

from django.conf import settings
from django.test import TestCase

from apps.feature_toggle.models import FeatureToggle
from apps.feature_toggle.plugins.constants import (
    FEATURE_BKBASE_V4_DATA_SYNC,
    FEATURE_BKDATA_DATAID,
    FEATURE_LOG_V4_DATA_LINK,
)
from apps.log_databus.models import CollectorConfig
from apps.log_databus.tasks import bkdata


class TestBkdataSyncToggle(TestCase):
    """V3 Data ID 注册入口在全局开关与按业务开关下的行为。"""

    def setUp(self):
        # 测试库使用 --keepdb，开关状态可能受残留数据影响，三个开关都显式复位
        self.reset_toggle(FEATURE_BKBASE_V4_DATA_SYNC, "off")
        self.reset_toggle(FEATURE_LOG_V4_DATA_LINK, "off")
        # feature_bkdata_dataid 没有默认值，补偿任务依赖它，这里显式开启
        self.reset_toggle(FEATURE_BKDATA_DATAID, "on")
        # 插件会在 scenario_bkdata 关闭时强制关闭 feature_bkdata_dataid
        scenario_patcher = patch.dict(settings.FEATURE_TOGGLE, {"scenario_bkdata": "on"})
        scenario_patcher.start()
        self.addCleanup(scenario_patcher.stop)
        # 测试库使用 --keepdb，可能残留其它用例的采集项，先清理避免补偿任务扫描到
        CollectorConfig.objects.filter(bkdata_data_id__isnull=True).delete()

    @staticmethod
    def reset_toggle(name, status):
        # 用普通 Manager 复位，兼容残留的软删除行，并清掉软删除审计字段
        FeatureToggle.origin_objects.update_or_create(
            name=name,
            defaults={
                "status": status,
                "is_deleted": False,
                "deleted_at": None,
                "deleted_by": None,
                "biz_id_white_list": [],
                "biz_id_black_list": [],
            },
        )

    @staticmethod
    def create_collector(name, bk_biz_id, sync_times=0, bk_data_id=100):
        return CollectorConfig.objects.create(
            collector_config_name=name,
            collector_scenario_id="row",
            bk_biz_id=bk_biz_id,
            category_id="os",
            bk_data_id=bk_data_id,
            bkdata_data_id=None,
            bkdata_data_id_sync_times=sync_times,
        )

    @patch.object(bkdata, "create_bkdata_data_id")
    def test_async_sync_skipped_when_global_switch_on(self, create_data_id):
        FeatureToggle.objects.update_or_create(name=FEATURE_BKBASE_V4_DATA_SYNC, defaults={"status": "on"})
        collector = self.create_collector("global_on", 2)

        bkdata.async_create_bkdata_data_id(collector.collector_config_id)

        create_data_id.assert_not_called()

    @patch.object(bkdata, "create_bkdata_data_id")
    def test_async_sync_skipped_when_business_on_v4_link(self, create_data_id):
        FeatureToggle.objects.update_or_create(
            name=FEATURE_LOG_V4_DATA_LINK,
            defaults={"status": "debug", "biz_id_white_list": [2]},
        )
        collector = self.create_collector("business_v4", 2)

        bkdata.async_create_bkdata_data_id(collector.collector_config_id)

        create_data_id.assert_not_called()

    @patch.object(bkdata, "create_bkdata_data_id")
    def test_async_sync_runs_when_both_switches_off(self, create_data_id):
        collector = self.create_collector("both_off", 2)

        bkdata.async_create_bkdata_data_id(collector.collector_config_id)

        create_data_id.assert_called_once_with(collector, None)

    @patch.object(bkdata, "create_bkdata_data_id")
    def test_review_skipped_when_global_switch_on(self, create_data_id):
        FeatureToggle.objects.update_or_create(name=FEATURE_BKBASE_V4_DATA_SYNC, defaults={"status": "on"})
        collector = self.create_collector("review_global_on", 2, sync_times=1)

        bkdata.review_bkdata_data_id()

        create_data_id.assert_not_called()
        collector.refresh_from_db()
        self.assertIsNone(collector.bkdata_data_id)
        self.assertEqual(collector.bkdata_data_id_sync_times, 1)

    @patch.object(bkdata, "create_bkdata_data_id")
    def test_review_skips_v4_business(self, create_data_id):
        FeatureToggle.objects.update_or_create(
            name=FEATURE_LOG_V4_DATA_LINK,
            defaults={"status": "debug", "biz_id_white_list": [2]},
        )
        v4_collector = self.create_collector("review_v4", 2, bk_data_id=200)
        v3_collector = self.create_collector("review_v3", 3, bk_data_id=300)

        bkdata.review_bkdata_data_id()

        create_data_id.assert_called_once_with(v3_collector, raise_exception=True)
        v4_collector.refresh_from_db()
        self.assertIsNone(v4_collector.bkdata_data_id)
        self.assertEqual(v4_collector.bkdata_data_id_sync_times, 0)

    @patch.object(bkdata, "create_bkdata_data_id")
    def test_review_respects_retry_limit(self, create_data_id):
        self.create_collector("review_retry_limit", 3, sync_times=3)

        bkdata.review_bkdata_data_id()

        create_data_id.assert_not_called()

    @patch.object(bkdata, "create_bkdata_data_id")
    def test_review_updates_sync_times(self, create_data_id):
        failing = self.create_collector("review_failing", 3, sync_times=1, bk_data_id=300)
        succeeding = self.create_collector("review_succeeding", 4, sync_times=1, bk_data_id=400)

        def side_effect(collector_config, raise_exception=False):
            if collector_config.collector_config_id == failing.collector_config_id:
                raise RuntimeError("mock failure")

        create_data_id.side_effect = side_effect

        bkdata.review_bkdata_data_id()

        self.assertEqual(create_data_id.call_count, 2)
        failing.refresh_from_db()
        succeeding.refresh_from_db()
        self.assertEqual(failing.bkdata_data_id_sync_times, 2)
        self.assertEqual(succeeding.bkdata_data_id_sync_times, 0)
