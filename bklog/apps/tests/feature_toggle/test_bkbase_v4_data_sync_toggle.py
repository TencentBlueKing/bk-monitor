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

from django.test import TestCase

from apps.feature_toggle.handlers.toggle import FeatureToggleObject
from apps.feature_toggle.models import FeatureToggle
from apps.feature_toggle.plugins.constants import FEATURE_BKBASE_V4_DATA_SYNC


class BkbaseV4DataSyncToggleTests(TestCase):
    """开关默认值与首页下发的契约。"""

    def test_default_status_is_off(self):
        toggle = FeatureToggle.objects.get(name=FEATURE_BKBASE_V4_DATA_SYNC)

        self.assertEqual(toggle.status, "off")
        self.assertTrue(toggle.is_viewed)
        self.assertEqual(toggle.biz_id_white_list, [])
        self.assertEqual(toggle.biz_id_black_list, [])

    def test_switch_reads_status_from_db_record(self):
        FeatureToggle.objects.filter(name=FEATURE_BKBASE_V4_DATA_SYNC).update(status="on")

        self.assertTrue(FeatureToggleObject.switch(FEATURE_BKBASE_V4_DATA_SYNC))

    def test_switch_falls_back_to_settings_without_db_record(self):
        FeatureToggle.origin_objects.filter(name=FEATURE_BKBASE_V4_DATA_SYNC).delete()

        self.assertFalse(FeatureToggleObject.switch(FEATURE_BKBASE_V4_DATA_SYNC))

    def test_toggle_is_delivered_to_frontend(self):
        toggles = {toggle.name: toggle for toggle in FeatureToggleObject.toggle_list(is_viewed=True)}

        toggle = toggles[FEATURE_BKBASE_V4_DATA_SYNC]
        self.assertEqual(toggle.status, "off")
        self.assertTrue(toggle.is_viewed)
