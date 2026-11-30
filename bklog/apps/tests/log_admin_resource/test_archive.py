# -*- coding: utf-8 -*-
"""归档资源查询接口的租户隔离与分页参数约束。"""

from functools import partial
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from apps.exceptions import ValidationError
from apps.log_admin_resource.handlers import archive
from apps.log_admin_resource.registry import AdminResourceRegistry
from apps.log_databus.models import ArchiveConfig, RestoreConfig
from apps.log_search.models import Space


class ArchiveResourceCallTest(TestCase):
    """校验归档配置与回溯查询按租户隔离，并拒绝超出上限的分页参数。"""

    def setUp(self):
        for biz, tenant in [(7, "system"), (9, "another")]:
            Space.objects.bulk_create([Space(bk_biz_id=biz, bk_tenant_id=tenant, space_uid=f"bkcc__{biz}")])
            ArchiveConfig.objects.bulk_create([ArchiveConfig(archive_config_id=biz, instance_id=biz, bk_biz_id=biz)])
            RestoreConfig.objects.bulk_create(
                [
                    RestoreConfig(
                        bk_biz_id=biz,
                        archive_config_id=biz,
                        start_time=timezone.now(),
                        end_time=timezone.now(),
                        expired_time=timezone.now(),
                        meta_restore_id=66,
                    )
                ]
            )
        self.enterContext(patch.object(archive, "get_request_tenant_id", return_value="system"))

    def test_handlers_only_return_current_tenant_rows(self):
        for name in archive.HANDLERS:
            with self.subTest(handler=name):
                handler = partial(AdminResourceRegistry.call, name, app_code="unit-test")

                result = handler({})
                self.assertEqual(result["total"], 1)
                self.assertEqual(result["items"][0]["bk_biz_id"], 7)
                self.assertEqual(handler({"archive_config_id": 9})["items"], [])
                self.assertEqual(handler({"page": 2, "page_size": 1})["items"], [])

    def test_page_size_upper_bound_raises_validation_error(self):
        for name in archive.HANDLERS:
            with self.subTest(handler=name):
                handler = partial(AdminResourceRegistry.call, name, app_code="unit-test")
                with self.assertRaises(ValidationError):
                    handler({"page_size": 101})
