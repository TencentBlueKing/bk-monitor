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

from datetime import timedelta
from unittest import mock

from django.test import TestCase, override_settings
from django.urls import resolve
from django.utils import timezone
from rest_framework.test import APIRequestFactory

from apps.log_databus.constants import ArchiveInstanceType
from apps.log_databus.exceptions import ArchiveIndexSetInfoNotFound, ArchiveIndexSetStatusError
from apps.log_databus.handlers import archive as archive_module
from apps.log_databus.handlers.archive import ArchiveHandler
from apps.log_databus.models import ArchiveConfig, RestoreConfig
from apps.log_databus.views.restore_views import RestoreViewSet
from apps.log_search.constants import IndexSetDataType
from apps.log_search.handlers.index_set import BaseIndexSetHandler
from apps.log_search.models import LogIndexSet, LogIndexSetData, Scenario
from apps.log_search.tasks.sync_index_set_archive import sync_index_set_archive


@override_settings(TIME_ZONE="UTC")
class ArchiveRestoreTests(TestCase):
    def test_put_updates_all_restores_in_target_index_set(self):
        archive = ArchiveConfig.objects.create(
            bk_biz_id=2, instance_id=100, instance_type=ArchiveInstanceType.INDEX_SET.value
        )
        now = timezone.now().replace(microsecond=0)
        expired_time = now + timedelta(days=1)
        new_expired_time = now + timedelta(days=2)
        restores = [
            RestoreConfig.objects.create(
                bk_biz_id=2,
                archive_config_id=archive.pk,
                meta_restore_id=meta_restore_id,
                index_set_id=index_set_id,
                index_set_name=f"restore_{index_set_id}",
                start_time=now - timedelta(days=2),
                end_time=now - timedelta(days=1),
                expired_time=expired_time,
                notice_user="tester",
            )
            for meta_restore_id, index_set_id in [(11, 200), (12, 200), (13, 201)]
        ]
        path = f"/api/v1/databus/restore/{restores[0].pk}/"
        request = APIRequestFactory().put(path, {"expired_time": new_expired_time.isoformat()}, format="json")
        resolved = resolve(path)
        with (
            mock.patch.object(RestoreViewSet, "get_permissions", return_value=[]),
            mock.patch.object(archive_module.TransferApi, "modify_restore_result_table_snapshot") as modify_restore,
        ):
            response = resolved.func(request, **resolved.kwargs)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["result"])
        self.assertEqual(response.data["data"]["errors"], [])
        self.assertEqual(
            {item["restore_config_id"] for item in response.data["data"]["restore_config_info"]},
            {restore.pk for restore in restores[:2]},
        )
        for restore in restores:
            restore.refresh_from_db()
            self.assertEqual(restore.expired_time, new_expired_time if restore.index_set_id == 200 else expired_time)
        self.assertEqual(modify_restore.call_count, 2)
        modify_restore.assert_has_calls(
            [
                mock.call(
                    {"restore_id": meta_restore_id, "expired_time": new_expired_time.strftime("%Y-%m-%d %H:%M:%S.%f")}
                )
                for meta_restore_id in (11, 12)
            ],
            any_order=True,
        )


class IndexSetArchiveDeleteCompatibilityTests(TestCase):
    """索引集软删除后，已有归档配置的同步、删除与回溯保持可用。"""

    def setUp(self):
        self.index_set = LogIndexSet.objects.create(
            index_set_name="archive_index_set",
            space_uid="bkcc__2",
            scenario_id=Scenario.ES,
            storage_cluster_id=11,
        )
        self.result_table_id = "2_archive_rt"
        self.index_set_data = LogIndexSetData.objects.create(
            index_set_id=self.index_set.index_set_id,
            result_table_id=self.result_table_id,
            scenario_id=Scenario.ES,
            bk_biz_id=2,
            apply_status=LogIndexSetData.Status.NORMAL,
        )
        self.archive = ArchiveConfig.objects.create(
            bk_biz_id=2,
            instance_id=self.index_set.index_set_id,
            instance_type=ArchiveInstanceType.INDEX_SET.value,
            snapshot_days=30,
            target_snapshot_repository_name="repo",
        )
        with (
            mock.patch("apps.log_search.handlers.index_set.TransferApi.clean_log_router", return_value={}),
            mock.patch("apps.log_search.handlers.index_set.sync_index_set_archive.delay"),
        ):
            BaseIndexSetHandler(
                index_set_name=self.index_set.index_set_name,
                space_uid=self.index_set.space_uid,
                storage_cluster_id=self.index_set.storage_cluster_id,
                view_roles=self.index_set.view_roles,
                action="delete",
            ).delete_index_set(self.index_set)

    def test_sync_index_set_archive_processes_soft_deleted_index_set_data(self):
        """软删除的索引集明细仍被归档同步识别为待删除快照的表。"""
        self.assertEqual(
            LogIndexSetData.origin_objects.get(index_id=self.index_set_data.index_id).is_deleted,
            True,
        )
        with (
            mock.patch(
                "apps.log_search.tasks.sync_index_set_archive.TransferApi.list_result_table_snapshot_indices",
                return_value=([{"table_id": self.result_table_id}],),
            ) as mock_list_snapshot,
            mock.patch(
                "apps.log_search.tasks.sync_index_set_archive.TransferApi.delete_result_table_snapshot"
            ) as mock_delete_snapshot,
        ):
            sync_index_set_archive(self.index_set.index_set_id)
        mock_list_snapshot.assert_called_once_with({"table_ids": [self.result_table_id]})
        mock_delete_snapshot.assert_called_once_with({"table_id": self.result_table_id})

    def test_archive_delete_removes_snapshot_for_soft_deleted_index_set_data(self):
        """索引集软删除后删除归档配置仍会删除对应表快照配置。"""
        with mock.patch.object(archive_module.TransferApi, "delete_result_table_snapshot") as mock_delete_snapshot:
            ArchiveHandler(self.archive.archive_config_id).delete()
        mock_delete_snapshot.assert_called_once_with({"table_id": self.result_table_id})
        self.assertEqual(
            ArchiveConfig.origin_objects.filter(
                archive_config_id=self.archive.archive_config_id,
                is_deleted=True,
            ).count(),
            1,
        )

    def test_archive_restore_works_for_soft_deleted_index_set_data(self):
        """索引集软删除后归档回溯仍能基于历史结果表明细发起恢复。"""
        restored_index_set = LogIndexSet.objects.create(
            index_set_name="[restore]archive_index_set",
            space_uid="bkcc__2",
            scenario_id=Scenario.ES,
            storage_cluster_id=11,
        )
        start_time = timezone.now()
        end_time = timezone.now()
        expired_time = timezone.now()
        with (
            mock.patch.object(
                archive_module.IndexSetHandler,
                "create",
                return_value=restored_index_set,
            ),
            mock.patch.object(
                archive_module.CollectorConfig,
                "get_storage_cluster_type_by_table_id",
                return_value="elasticsearch",
            ),
            mock.patch.object(
                archive_module.TransferApi,
                "get_result_table_storage",
                return_value={self.result_table_id: {"cluster_config": {"cluster_id": 11}}},
            ),
            mock.patch.object(
                archive_module.TransferApi,
                "restore_result_table_snapshot",
                return_value={"restore_id": 1, "total_store_size": 10, "total_doc_count": 100},
            ) as mock_restore,
        ):
            result = ArchiveHandler(self.archive.archive_config_id).restore(
                bk_biz_id=2,
                index_set_name="restore_target",
                start_time=start_time,
                end_time=end_time,
                expired_time=expired_time,
                notice_user=["tester"],
            )
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["index_set_id"], restored_index_set.index_set_id)
        mock_restore.assert_called_once_with(
            {
                "table_id": self.result_table_id,
                "start_time": start_time,
                "end_time": end_time,
                "expired_time": expired_time,
            }
        )
        restore_record = RestoreConfig.objects.get(
            archive_config_id=self.archive.archive_config_id,
            index_set_name="restore_target",
        )
        self.assertEqual(restore_record.index_set_id, restored_index_set.index_set_id)

    def test_sync_index_set_archive_handles_deleted_and_normal_tables(self):
        """归档同步同时处理已软删表的快照删除与正常表的快照创建。"""
        active_index_set = LogIndexSet.objects.create(
            index_set_name="archive_sync_mixed",
            space_uid="bkcc__2",
            scenario_id=Scenario.ES,
            storage_cluster_id=11,
        )
        normal_rt = "2_archive_normal_rt"
        deleted_rt = "2_archive_deleted_rt"
        LogIndexSetData.objects.create(
            index_set_id=active_index_set.index_set_id,
            result_table_id=normal_rt,
            scenario_id=Scenario.ES,
            bk_biz_id=2,
            apply_status=LogIndexSetData.Status.NORMAL,
        )
        deleted_data = LogIndexSetData.objects.create(
            index_set_id=active_index_set.index_set_id,
            result_table_id=deleted_rt,
            scenario_id=Scenario.ES,
            bk_biz_id=2,
            apply_status=LogIndexSetData.Status.NORMAL,
        )
        deleted_data.delete()
        ArchiveConfig.objects.create(
            bk_biz_id=2,
            instance_id=active_index_set.index_set_id,
            instance_type=ArchiveInstanceType.INDEX_SET.value,
            snapshot_days=30,
            target_snapshot_repository_name="repo",
        )
        with (
            mock.patch(
                "apps.log_search.tasks.sync_index_set_archive.TransferApi.list_result_table_snapshot_indices",
                return_value=([{"table_id": deleted_rt}],),
            ) as mock_list_snapshot,
            mock.patch(
                "apps.log_search.tasks.sync_index_set_archive.TransferApi.delete_result_table_snapshot"
            ) as mock_delete_snapshot,
            mock.patch(
                "apps.log_search.tasks.sync_index_set_archive.TransferApi.create_result_table_snapshot"
            ) as mock_create_snapshot,
        ):
            sync_index_set_archive(active_index_set.index_set_id)
        self.assertCountEqual(
            mock_list_snapshot.call_args.args[0]["table_ids"],
            [normal_rt, deleted_rt],
        )
        mock_delete_snapshot.assert_called_once_with({"table_id": deleted_rt})
        mock_create_snapshot.assert_called_once_with(
            {
                "table_id": normal_rt,
                "target_snapshot_repository_name": "repo",
                "snapshot_days": 30,
            }
        )

    def test_archive_create_or_update_rejects_soft_deleted_index_set(self):
        """索引集软删后不允许用历史明细新建或更新归档快照配置。"""
        with (
            mock.patch.object(archive_module.TransferApi, "modify_result_table_snapshot") as mock_modify_snapshot,
            mock.patch.object(archive_module.TransferApi, "create_result_table_snapshot") as mock_create_snapshot,
        ):
            with self.assertRaises(ArchiveIndexSetInfoNotFound):
                ArchiveHandler(self.archive.archive_config_id).create_or_update({"snapshot_days": 15})
        mock_modify_snapshot.assert_not_called()
        mock_create_snapshot.assert_not_called()

    def test_archive_restore_excludes_historically_deleted_result_table_for_active_index_set(self):
        """活跃索引集回溯时只使用活跃明细，不纳入历史已软删结果表。"""
        active_index_set = LogIndexSet.objects.create(
            index_set_name="archive_restore_active",
            space_uid="bkcc__2",
            scenario_id=Scenario.ES,
            storage_cluster_id=11,
        )
        active_rt = "2_active_archive_rt"
        deleted_rt = "2_deleted_archive_rt"
        LogIndexSetData.objects.create(
            index_set_id=active_index_set.index_set_id,
            result_table_id=active_rt,
            scenario_id=Scenario.ES,
            bk_biz_id=2,
            apply_status=LogIndexSetData.Status.NORMAL,
        )
        deleted_data = LogIndexSetData.objects.create(
            index_set_id=active_index_set.index_set_id,
            result_table_id=deleted_rt,
            scenario_id=Scenario.ES,
            bk_biz_id=2,
            apply_status=LogIndexSetData.Status.NORMAL,
        )
        deleted_data.delete()
        archive = ArchiveConfig.objects.create(
            bk_biz_id=2,
            instance_id=active_index_set.index_set_id,
            instance_type=ArchiveInstanceType.INDEX_SET.value,
            snapshot_days=30,
            target_snapshot_repository_name="repo",
        )
        restored_index_set = LogIndexSet.objects.create(
            index_set_name="[restore]archive_restore_active",
            space_uid="bkcc__2",
            scenario_id=Scenario.ES,
            storage_cluster_id=11,
        )
        start_time = timezone.now()
        end_time = timezone.now()
        expired_time = timezone.now()
        with (
            mock.patch.object(
                archive_module.IndexSetHandler,
                "create",
                return_value=restored_index_set,
            ),
            mock.patch.object(
                archive_module.CollectorConfig,
                "get_storage_cluster_type_by_table_id",
                return_value="elasticsearch",
            ),
            mock.patch.object(
                archive_module.TransferApi,
                "get_result_table_storage",
                return_value={active_rt: {"cluster_config": {"cluster_id": 11}}},
            ),
            mock.patch.object(
                archive_module.TransferApi,
                "restore_result_table_snapshot",
                return_value={"restore_id": 1, "total_store_size": 10, "total_doc_count": 100},
            ) as mock_restore,
        ):
            ArchiveHandler(archive.archive_config_id).restore(
                bk_biz_id=2,
                index_set_name="restore_active_target",
                start_time=start_time,
                end_time=end_time,
                expired_time=expired_time,
                notice_user=["tester"],
            )
        mock_restore.assert_called_once_with(
            {
                "table_id": active_rt,
                "start_time": start_time,
                "end_time": end_time,
                "expired_time": expired_time,
            }
        )

    def test_archive_create_or_update_keeps_all_type_apply_status_validation(self):
        """create_or_update 保持全类型明细的 apply_status 校验，不因新增 type 过滤而改变行为。"""
        active_index_set = LogIndexSet.objects.create(
            index_set_name="archive_status_check",
            space_uid="bkcc__2",
            scenario_id=Scenario.ES,
            storage_cluster_id=11,
        )
        LogIndexSetData.objects.create(
            index_set_id=active_index_set.index_set_id,
            result_table_id="2_archive_valid_rt",
            scenario_id=Scenario.ES,
            bk_biz_id=2,
            apply_status=LogIndexSetData.Status.NORMAL,
        )
        LogIndexSetData.objects.create(
            index_set_id=active_index_set.index_set_id,
            result_table_id="2_archive_group_relation",
            scenario_id=Scenario.ES,
            bk_biz_id=2,
            type=IndexSetDataType.INDEX_SET.value,
            apply_status=LogIndexSetData.Status.PENDING,
        )
        with mock.patch.object(archive_module.TransferApi, "create_result_table_snapshot") as mock_create_snapshot:
            with self.assertRaises(ArchiveIndexSetStatusError):
                ArchiveHandler().create_or_update(
                    {
                        "instance_id": active_index_set.index_set_id,
                        "instance_type": ArchiveInstanceType.INDEX_SET.value,
                        "bk_biz_id": 2,
                        "snapshot_days": 30,
                        "target_snapshot_repository_name": "repo",
                    }
                )
        mock_create_snapshot.assert_not_called()

    def test_archive_list_maps_soft_deleted_index_set_tables(self):
        """归档列表批量路径映射已软删索引集历史结果表，且不包含 type=INDEX_SET 组关系行。"""
        relation_table_id = f"{self.index_set.index_set_id}_relation"
        LogIndexSetData.objects.create(
            index_set_id=self.index_set.index_set_id,
            result_table_id=relation_table_id,
            scenario_id=Scenario.ES,
            bk_biz_id=2,
            type=IndexSetDataType.INDEX_SET.value,
            apply_status=LogIndexSetData.Status.NORMAL,
        )
        archives = [
            {
                "archive_config_id": self.archive.archive_config_id,
                "doc_count": 0,
                "store_size": 0,
                "index_count": 0,
            }
        ]
        with mock.patch.object(
            archive_module.TransferApi,
            "list_result_table_snapshot",
            return_value=[{"table_id": self.result_table_id, "doc_count": 5, "store_size": 10, "index_count": 2}],
        ) as mock_list_snapshot:
            ArchiveHandler.list(archives)
        mock_list_snapshot.assert_called_once_with({"table_ids": [self.result_table_id]})
        self.assertEqual(archives[0]["doc_count"], 5)
        self.assertEqual(archives[0]["store_size"], 10)
        self.assertEqual(archives[0]["index_count"], 2)
        self.assertEqual(archives[0]["instance_name"], self.index_set.index_set_name)
        self.assertEqual(archives[0]["_index_set_id"], self.index_set.index_set_id)

    def test_get_index_set_data_objs_uses_constant_queries(self):
        """批量获取归档明细固定为 2 次查询，且不纳入 active 索引集的历史软删 RT。"""
        active_index_set = LogIndexSet.objects.create(
            index_set_name="archive_query_count",
            space_uid="bkcc__2",
            scenario_id=Scenario.ES,
            storage_cluster_id=11,
        )
        active_rt = "2_active_query_count_rt"
        removed_rt = "2_removed_query_count_rt"
        LogIndexSetData.objects.create(
            index_set_id=active_index_set.index_set_id,
            result_table_id=active_rt,
            scenario_id=Scenario.ES,
            bk_biz_id=2,
            apply_status=LogIndexSetData.Status.NORMAL,
        )
        removed_data = LogIndexSetData.objects.create(
            index_set_id=active_index_set.index_set_id,
            result_table_id=removed_rt,
            scenario_id=Scenario.ES,
            bk_biz_id=2,
            apply_status=LogIndexSetData.Status.NORMAL,
        )
        removed_data.delete()
        with self.assertNumQueries(2):
            rows = ArchiveHandler._get_index_set_data_objs(
                [active_index_set.index_set_id, self.index_set.index_set_id]
            )
        self.assertEqual(
            sorted((row.index_set_id, row.result_table_id, row.is_deleted) for row in rows),
            sorted(
                [
                    (active_index_set.index_set_id, active_rt, False),
                    (self.index_set.index_set_id, self.result_table_id, True),
                ]
            ),
        )
