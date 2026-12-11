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

from types import SimpleNamespace
from unittest import mock

from django.test import SimpleTestCase, override_settings

from apps.iam import ActionEnum, ResourceEnum
from apps.iam.exceptions import PermissionDeniedError
from apps.log_databus.constants import DORIS_CLUSTER_TYPE, EtlConfig
from apps.log_databus.handlers.etl import base as etl_module
from apps.log_databus.handlers.etl.base import EtlHandler
from apps.log_databus.models import CleanTemplate, CollectorConfig
from apps.log_databus.views import clean_views, collector_views

LOG_SAMPLE = '{"message": "example"}'
COLLECTOR_ID = 1
BIZ_ID = 2
DATA_BIZ_ID = 3
TEMPLATE_BIZ_ID = 4


class CollectorEtlPreviewTests(SimpleTestCase):
    def setUp(self):
        self.collector = CollectorConfig(bk_biz_id=BIZ_ID, bkdata_biz_id=DATA_BIZ_ID, table_id="2_bklog.example")
        self.storage = self.enterContext(mock.patch.object(etl_module.EtlStorage, "get_instance")).return_value
        self.storage.etl_preview.return_value = []
        self.storage.etl_preview_v4.return_value = []
        self.switch = self.enterContext(mock.patch.object(etl_module.FeatureToggleObject, "switch", return_value=True))

    def test_collector_preview_keeps_v3_when_default_is_on(self):
        view = collector_views.CollectorViewSet()
        view.request = SimpleNamespace(
            method="POST", data={"etl_config": EtlConfig.BK_LOG_JSON, "etl_params": {}, "data": LOG_SAMPLE}
        )
        with mock.patch.object(collector_views, "CollectorHandler") as handler:
            handler.return_value.data = self.collector
            response = view.etl_preview(view.request, collector_config_id=COLLECTOR_ID)

        handler.assert_called_once_with(collector_config_id=COLLECTOR_ID)
        self.assertEqual(response.data, {"fields": []})
        self.storage.etl_preview.assert_called_once_with(LOG_SAMPLE, mock.ANY)
        self.assertEqual(self.storage.etl_preview.call_args.args[1]["bk_biz_id"], DATA_BIZ_ID)
        self.storage.etl_preview_v4.assert_not_called()
        self.switch.assert_not_called()

    def test_v4_and_doris_collectors_keep_v4_when_switch_is_off(self):
        self.switch.return_value = False
        for collector_settings in ({"enable_v4": True}, {"storage_cluster_type": DORIS_CLUSTER_TYPE}):
            with self.subTest(collector_settings=collector_settings):
                collector = CollectorConfig(bk_biz_id=BIZ_ID, table_id="2_bklog.example", **collector_settings)
                EtlHandler.etl_preview(EtlConfig.BK_LOG_JSON, {}, LOG_SAMPLE, collector=collector)

        self.assertEqual(self.storage.etl_preview_v4.call_count, 2)
        self.storage.etl_preview.assert_not_called()
        self.switch.assert_not_called()

    def test_collector_without_result_table_uses_business_switch(self):
        self.collector.table_id = None
        EtlHandler.etl_preview(EtlConfig.BK_LOG_JSON, {}, LOG_SAMPLE, collector=self.collector)

        self.switch.assert_called_once_with("log_v4_data_link", DATA_BIZ_ID)
        self.storage.etl_preview_v4.assert_called_once_with(LOG_SAMPLE, {"bk_biz_id": DATA_BIZ_ID})

    def make_template_preview_view(self, **payload):
        template = CleanTemplate(clean_template_id=2, bk_biz_id=TEMPLATE_BIZ_ID, clean_type=EtlConfig.BK_LOG_JSON)
        view = clean_views.CleanTemplateViewSet()
        view.request = SimpleNamespace(method="POST", data={"data": LOG_SAMPLE, **payload})
        self.enterContext(mock.patch.object(view, "get_object", return_value=template))
        self.enterContext(mock.patch.object(CleanTemplate.objects, "get", return_value=template))
        self.enterContext(mock.patch.object(CollectorConfig.objects, "get", return_value=self.collector))
        return view

    @override_settings(IGNORE_IAM_PERMISSION=False)
    def test_template_preview_uses_authorized_collectors_v3_chain(self):
        view = self.make_template_preview_view(collector_config_id=str(COLLECTOR_ID))
        with (
            mock.patch.object(clean_views, "Permission") as permission,
            mock.patch.object(clean_views, "CollectorHandler") as collector_handler,
        ):
            collector_handler.return_value.data = self.collector
            response = view.template_etl_preview(view.request)

        permission.assert_called_once_with(request=view.request)
        check_permission = permission.return_value.is_allowed
        check_permission.assert_called_once_with(
            action=ActionEnum.MANAGE_COLLECTION,
            resources=mock.ANY,
            raise_exception=True,
        )
        (resource,) = check_permission.call_args.kwargs["resources"]
        self.assertEqual(resource.type, ResourceEnum.COLLECTION.id)
        self.assertEqual(resource.id, str(COLLECTOR_ID))
        self.assertEqual(response.data["match_rate"], 100.0)
        self.storage.etl_preview.assert_called_once_with(LOG_SAMPLE, {"bk_biz_id": DATA_BIZ_ID})
        self.storage.etl_preview_v4.assert_not_called()

    @override_settings(IGNORE_IAM_PERMISSION=False)
    def test_template_preview_rejects_unauthorized_collector(self):
        view = self.make_template_preview_view(collector_config_id=COLLECTOR_ID)
        with (
            mock.patch.object(clean_views, "Permission") as permission,
            mock.patch.object(clean_views, "CollectorHandler") as collector_handler,
        ):
            permission.return_value.is_allowed.side_effect = PermissionDeniedError(
                action_name=ActionEnum.MANAGE_COLLECTION.name, permission={}
            )
            with self.assertRaises(PermissionDeniedError):
                view.template_etl_preview(view.request)

        collector_handler.assert_not_called()
        self.storage.etl_preview.assert_not_called()
        self.storage.etl_preview_v4.assert_not_called()

    def test_standalone_template_preview_uses_template_business_switch(self):
        view = self.make_template_preview_view()
        view.template_etl_preview(view.request)

        self.switch.assert_called_once_with("log_v4_data_link", TEMPLATE_BIZ_ID)
        self.storage.etl_preview_v4.assert_called_once_with(LOG_SAMPLE, {"bk_biz_id": TEMPLATE_BIZ_ID})
