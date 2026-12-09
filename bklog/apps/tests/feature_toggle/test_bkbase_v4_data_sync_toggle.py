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

import json
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.test import RequestFactory, TestCase

from apps.feature_toggle.handlers.toggle import FeatureToggleObject
from apps.feature_toggle.models import FeatureToggle
from apps.feature_toggle.plugins.constants import FEATURE_BKBASE_V4_DATA_SYNC
from apps.utils.db import get_toggle_data


class BkbaseV4DataSyncToggleTests(TestCase):
    """开关默认值与首页下发的契约。"""

    def test_default_status_is_off(self):
        toggle = FeatureToggle.objects.get(name=FEATURE_BKBASE_V4_DATA_SYNC)

        self.assertNotIn(FEATURE_BKBASE_V4_DATA_SYNC, settings.FEATURE_TOGGLE)
        self.assertEqual(toggle.status, "off")
        self.assertTrue(toggle.is_viewed)
        self.assertEqual(toggle.biz_id_white_list, [])
        self.assertEqual(toggle.biz_id_black_list, [])

    def test_switch_reads_status_from_db_record(self):
        FeatureToggle.objects.filter(name=FEATURE_BKBASE_V4_DATA_SYNC).update(status="on")

        self.assertTrue(FeatureToggleObject.switch(FEATURE_BKBASE_V4_DATA_SYNC))

        FeatureToggle.objects.filter(name=FEATURE_BKBASE_V4_DATA_SYNC).update(status="off")

        self.assertFalse(FeatureToggleObject.switch(FEATURE_BKBASE_V4_DATA_SYNC))

    def test_db_record_overrides_settings(self):
        FeatureToggle.objects.filter(name=FEATURE_BKBASE_V4_DATA_SYNC).update(status="on")

        with patch.dict(settings.FEATURE_TOGGLE, {FEATURE_BKBASE_V4_DATA_SYNC: "off"}):
            self.assertTrue(FeatureToggleObject.switch(FEATURE_BKBASE_V4_DATA_SYNC))

    def test_switch_falls_back_to_default_without_db_record(self):
        # 无 DB 行时按 switch 的默认关闭处理
        FeatureToggle.origin_objects.filter(name=FEATURE_BKBASE_V4_DATA_SYNC).delete()

        self.assertFalse(FeatureToggleObject.switch(FEATURE_BKBASE_V4_DATA_SYNC))

    def test_toggle_is_delivered_to_frontend(self):
        toggles = {toggle.name: toggle for toggle in FeatureToggleObject.toggle_list(is_viewed=True)}

        toggle = toggles[FEATURE_BKBASE_V4_DATA_SYNC]
        self.assertEqual(toggle.status, "off")
        self.assertTrue(toggle.is_viewed)

    def test_toggle_data_delivers_status_and_rollout_lists(self):
        FeatureToggle.objects.filter(name=FEATURE_BKBASE_V4_DATA_SYNC).update(
            status="debug", biz_id_white_list=[2], biz_id_black_list=[3]
        )
        request = RequestFactory().get("/")
        request.user = AnonymousUser()

        data = get_toggle_data(request)

        self.assertEqual(json.loads(data["FEATURE_TOGGLE"])[FEATURE_BKBASE_V4_DATA_SYNC], "debug")
        self.assertEqual(json.loads(data["FEATURE_TOGGLE_WHITE_LIST"])[FEATURE_BKBASE_V4_DATA_SYNC], [2])
        self.assertEqual(json.loads(data["FEATURE_TOGGLE_BLACK_LIST"])[FEATURE_BKBASE_V4_DATA_SYNC], [3])
