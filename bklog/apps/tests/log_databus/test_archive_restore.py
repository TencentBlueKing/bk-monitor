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
from apps.log_search.handlers.index_set import BaseIndexSetHandler, LogIndexSetDataHandler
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
    """索引集软删除后，已有归档配置的删除与回溯按删除时有效成员集合兼容。"""

    def _create_archived_index_set(self, name, table_ids, scenario_id=Scenario.ES):
        index_set = LogIndexSet.objects.create(
            index_set_name=name,
            space_uid="bkcc__2",
            scenario_id=scenario_id,
            storage_cluster_id=11,
        )
        rows = {}
        for table_id in table_ids:
            rows[table_id] = LogIndexSetData.objects.create(
                index_set_id=index_set.index_set_id,
                result_table_id=table_id,
                scenario_id=scenario_id,
                bk_biz_id=2,
                storage_cluster_id=11,
                apply_status=LogIndexSetData.Status.NORMAL,
            )
        archive = ArchiveConfig.objects.create(
            bk_biz_id=2,
            instance_id=index_set.index_set_id,
            instance_type=ArchiveInstanceType.INDEX_SET.value,
            snapshot_days=30,
            target_snapshot_repository_name="repo",
        )
        return index_set, rows, archive

    def _delete_index_set(self, index_set):
        with (
            mock.patch(
                "apps.log_search.handlers.index_set.TransferApi.clean_log_router", return_value={}
            ) as mock_clean_router,
            mock.patch("apps.log_search.handlers.index_set.sync_index_set_archive.delay") as mock_archive_sync,
        ):
            BaseIndexSetHandler(
                index_set_name=index_set.index_set_name,
                space_uid=index_set.space_uid,
                storage_cluster_id=index_set.storage_cluster_id,
                view_roles=index_set.view_roles,
                action="delete",
            ).delete_index_set(index_set)
        mock_archive_sync.assert_not_called()
        return mock_clean_router

    def _restore_archive(self, archive, table_ids):
        restored_index_set = LogIndexSet.objects.create(
            index_set_name="[restore]restore_target",
            space_uid="bkcc__2",
            scenario_id=Scenario.ES,
            storage_cluster_id=11,
        )
        now = timezone.now()
        table_storage = {table_id: {"cluster_config": {"cluster_id": 11}} for table_id in table_ids}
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
                return_value=table_storage,
            ),
            mock.patch.object(
                archive_module.TransferApi,
                "restore_result_table_snapshot",
                return_value={"restore_id": 1, "total_store_size": 10, "total_doc_count": 100},
            ) as mock_restore,
        ):
            result = ArchiveHandler(archive.archive_config_id).restore(
                bk_biz_id=2,
                index_set_name="restore_target",
                start_time=now,
                end_time=now,
                expired_time=now,
                notice_user=["tester"],
            )
        return result, mock_restore, restored_index_set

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
        self._delete_index_set(self.index_set)

    def test_sync_index_set_archive_skips_soft_deleted_index_set_data(self):
        """已软删索引集的归档同步直接返回，不调用快照查询与删除接口。"""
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
        mock_list_snapshot.assert_not_called()
        mock_delete_snapshot.assert_not_called()

    def test_delete_index_set_then_pending_archive_sync_then_restore(self):
        """删除索引集后执行待处理同步任务不清理快照，归档仍可回溯。"""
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
        mock_list_snapshot.assert_not_called()
        mock_delete_snapshot.assert_not_called()

        result, mock_restore, restored_index_set = self._restore_archive(self.archive, [self.result_table_id])
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["index_set_id"], restored_index_set.index_set_id)
        mock_restore.assert_called_once()
        self.assertEqual(mock_restore.call_args.args[0]["table_id"], self.result_table_id)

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
        """索引集软删除后归档回溯仍能基于删除时有效成员的结果表明细发起恢复。"""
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
        """归档列表批量路径映射已软删索引集删除时有效成员的结果表，且不纳入历史已移除表与 type=INDEX_SET 组关系行。"""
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
        """批量获取归档明细固定为 2 次查询，已软删索引集按删除时有效成员过滤并去重，且不纳入活跃索引集的历史软删 RT。"""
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

    def test_archive_delete_excludes_previously_removed_result_table(self):
        """先移除 B 再删除索引集，删除归档配置只清理删除时仍有效的 A。"""
        index_set, rows, archive = self._create_archived_index_set(
            "archive_remove_b", ["2_rt_a", "2_rt_b"]
        )
        LogIndexSetDataHandler(
            index_set,
            bk_biz_id=2,
            time_field="",
            result_table_id="2_rt_b",
            storage_cluster_id=11,
        ).delete_index()
        self._delete_index_set(index_set)
        with mock.patch.object(archive_module.TransferApi, "delete_result_table_snapshot") as mock_delete_snapshot:
            ArchiveHandler(archive.archive_config_id).delete()
        mock_delete_snapshot.assert_called_once_with({"table_id": "2_rt_a"})

    def test_archive_restore_excludes_previously_removed_result_table(self):
        """先移除 B 再删除索引集，回溯只恢复删除时仍有效的 A。"""
        index_set, rows, archive = self._create_archived_index_set(
            "archive_restore_remove_b", ["2_rt_a", "2_rt_b"]
        )
        LogIndexSetDataHandler(
            index_set,
            bk_biz_id=2,
            time_field="",
            result_table_id="2_rt_b",
            storage_cluster_id=11,
        ).delete_index()
        self._delete_index_set(index_set)
        result, mock_restore, _ = self._restore_archive(archive, ["2_rt_a"])
        self.assertEqual(result["errors"], [])
        mock_restore.assert_called_once()
        self.assertEqual(mock_restore.call_args.args[0]["table_id"], "2_rt_a")

    def test_remove_then_readd_result_table_then_delete_dedupes(self):
        """移除 B 后重新加入再删除索引集，成员表去重且删除/回溯各操作一次。"""
        index_set, rows, archive = self._create_archived_index_set(
            "archive_readd_b", ["2_rt_a", "2_rt_b"]
        )
        data_handler = LogIndexSetDataHandler(
            index_set,
            bk_biz_id=2,
            time_field="",
            result_table_id="2_rt_b",
            storage_cluster_id=11,
            scenario_id=Scenario.ES,
        )
        data_handler.delete_index()
        data_handler.add_index()
        self._delete_index_set(index_set)
        self.assertCountEqual(
            ArchiveHandler._get_index_set_table_ids(index_set.index_set_id),
            ["2_rt_a", "2_rt_b"],
        )
        result, mock_restore, _ = self._restore_archive(archive, ["2_rt_a", "2_rt_b"])
        self.assertEqual(result["errors"], [])
        self.assertEqual(mock_restore.call_count, 2)
        self.assertCountEqual(
            [call_item.args[0]["table_id"] for call_item in mock_restore.call_args_list],
            ["2_rt_a", "2_rt_b"],
        )
        with mock.patch.object(archive_module.TransferApi, "delete_result_table_snapshot") as mock_delete_snapshot:
            ArchiveHandler(archive.archive_config_id).delete()
        self.assertEqual(mock_delete_snapshot.call_count, 2)
        self.assertCountEqual(
            [call_item.args[0]["table_id"] for call_item in mock_delete_snapshot.call_args_list],
            ["2_rt_a", "2_rt_b"],
        )

    def test_archive_list_dedupes_readded_result_table(self):
        """移除后重新加入的结果表在归档列表统计与批量查询中只出现一次。"""
        index_set, rows, archive = self._create_archived_index_set(
            "archive_list_readd_b", ["2_rt_a", "2_rt_b"]
        )
        data_handler = LogIndexSetDataHandler(
            index_set,
            bk_biz_id=2,
            time_field="",
            result_table_id="2_rt_b",
            storage_cluster_id=11,
            scenario_id=Scenario.ES,
        )
        data_handler.delete_index()
        data_handler.add_index()
        self._delete_index_set(index_set)
        archives = [
            {
                "archive_config_id": archive.archive_config_id,
                "doc_count": 0,
                "store_size": 0,
                "index_count": 0,
            }
        ]
        with mock.patch.object(
            archive_module.TransferApi,
            "list_result_table_snapshot",
            return_value=[
                {"table_id": "2_rt_a", "doc_count": 3, "store_size": 5, "index_count": 1},
                {"table_id": "2_rt_b", "doc_count": 7, "store_size": 11, "index_count": 2},
            ],
        ) as mock_list_snapshot:
            ArchiveHandler.list(archives)
        passed_table_ids = mock_list_snapshot.call_args.args[0]["table_ids"]
        self.assertEqual(len(passed_table_ids), 2)
        self.assertCountEqual(passed_table_ids, ["2_rt_a", "2_rt_b"])
        self.assertEqual(archives[0]["doc_count"], 10)
        self.assertEqual(archives[0]["store_size"], 16)
        self.assertEqual(archives[0]["index_count"], 3)

    def test_archive_retrieve_and_state_exclude_previously_removed_result_table(self):
        """先移除 B 再删除索引集，retrieve 与 archive_state 均不包含 B。"""
        index_set, rows, archive = self._create_archived_index_set(
            "archive_retrieve_remove_b", ["2_rt_a", "2_rt_b"]
        )
        LogIndexSetDataHandler(
            index_set,
            bk_biz_id=2,
            time_field="",
            result_table_id="2_rt_b",
            storage_cluster_id=11,
        ).delete_index()
        self._delete_index_set(index_set)
        with mock.patch.object(
            archive_module.TransferApi, "list_result_table_snapshot_indices", return_value=[]
        ) as mock_list_snapshot:
            result = ArchiveHandler(archive.archive_config_id).retrieve(page=0, pagesize=10)
        mock_list_snapshot.assert_called_once_with({"table_ids": ["2_rt_a"]})
        self.assertEqual(result["indices"], [])
        with mock.patch.object(
            archive_module.TransferApi, "get_result_table_snapshot_state", return_value=[]
        ) as mock_state:
            state = ArchiveHandler(archive.archive_config_id).archive_state()
        self.assertEqual(state, [])
        mock_state.assert_called_once_with({"table_ids": ["2_rt_a"]})

    def test_archive_restore_rejects_empty_index_set_members(self):
        """删除时成员为空时 restore 显式抛 ArchiveIndexSetInfoNotFound，retrieve/state/list 不报错。"""
        index_set, rows, archive = self._create_archived_index_set("archive_empty_members", ["2_rt_a"])
        LogIndexSetDataHandler(
            index_set,
            bk_biz_id=2,
            time_field="",
            result_table_id="2_rt_a",
            storage_cluster_id=11,
        ).delete_index()
        self._delete_index_set(index_set)
        now = timezone.now()
        with (
            mock.patch.object(archive_module.IndexSetHandler, "create") as mock_create,
            mock.patch.object(archive_module.TransferApi, "restore_result_table_snapshot") as mock_restore,
        ):
            with self.assertRaises(ArchiveIndexSetInfoNotFound):
                ArchiveHandler(archive.archive_config_id).restore(
                    bk_biz_id=2,
                    index_set_name="empty_restore",
                    start_time=now,
                    end_time=now,
                    expired_time=now,
                    notice_user=["tester"],
                )
        mock_create.assert_not_called()
        mock_restore.assert_not_called()
        with mock.patch.object(
            archive_module.TransferApi, "list_result_table_snapshot_indices"
        ) as mock_list_snapshot:
            result = ArchiveHandler(archive.archive_config_id).retrieve(page=0, pagesize=10)
        mock_list_snapshot.assert_not_called()
        self.assertEqual(result["indices"], [])
        with mock.patch.object(
            archive_module.TransferApi, "get_result_table_snapshot_state"
        ) as mock_state:
            self.assertEqual(ArchiveHandler(archive.archive_config_id).archive_state(), [])
        mock_state.assert_not_called()
        archives = [{"archive_config_id": archive.archive_config_id, "doc_count": 1, "store_size": 1, "index_count": 1}]
        with mock.patch.object(archive_module.TransferApi, "list_result_table_snapshot", return_value=[]):
            ArchiveHandler.list(archives)
        self.assertEqual(archives[0]["doc_count"], 0)
        self.assertEqual(archives[0]["store_size"], 0)
        self.assertEqual(archives[0]["index_count"], 0)

    def test_archive_scope_ignores_active_detail_created_after_index_set_delete(self):
        """合成防御：删除后直接写入的活跃明细不纳入索引集归档成员集合。"""
        index_set, rows, archive = self._create_archived_index_set(
            "archive_post_delete_write", ["2_rt_a"]
        )
        self._delete_index_set(index_set)
        new_row = LogIndexSetData.objects.create(
            index_set_id=index_set.index_set_id,
            result_table_id="2_rt_new",
            scenario_id=Scenario.ES,
            bk_biz_id=2,
            storage_cluster_id=11,
            apply_status=LogIndexSetData.Status.NORMAL,
        )
        deleted_index_set = LogIndexSet.origin_objects.get(index_set_id=index_set.index_set_id)
        LogIndexSetData.origin_objects.filter(index_id=new_row.index_id).update(
            created_at=deleted_index_set.deleted_at + timedelta(seconds=1)
        )
        self.assertEqual(
            ArchiveHandler._get_index_set_table_ids(index_set.index_set_id),
            ["2_rt_a"],
        )
        batch_rows = ArchiveHandler._get_index_set_data_objs([index_set.index_set_id])
        self.assertEqual([row.result_table_id for row in batch_rows], ["2_rt_a"])

    def test_archive_missing_index_set_scope_matches_single_and_batch(self):
        """索引集记录不存在时单条与批量路径口径一致：保留孤儿活跃明细、排除软删明细。"""
        missing_index_set_id = 987654321
        LogIndexSetData.objects.create(
            index_set_id=missing_index_set_id,
            result_table_id="2_orphan_active",
            scenario_id=Scenario.ES,
            bk_biz_id=2,
            apply_status=LogIndexSetData.Status.NORMAL,
        )
        orphan_deleted = LogIndexSetData.objects.create(
            index_set_id=missing_index_set_id,
            result_table_id="2_orphan_deleted",
            scenario_id=Scenario.ES,
            bk_biz_id=2,
            apply_status=LogIndexSetData.Status.NORMAL,
        )
        orphan_deleted.delete()
        self.assertEqual(
            ArchiveHandler._get_index_set_table_ids(missing_index_set_id),
            ["2_orphan_active"],
        )
        batch_rows = ArchiveHandler._get_index_set_data_objs([missing_index_set_id])
        self.assertEqual([row.result_table_id for row in batch_rows], ["2_orphan_active"])

    def test_archive_deleted_index_set_without_deleted_at_falls_back_to_active_rows(self):
        """异常数据：索引集 is_deleted=True 且 deleted_at=NULL 时退回活跃明细口径。"""
        index_set, rows, archive = self._create_archived_index_set(
            "archive_deleted_at_none", ["2_rt_a", "2_rt_b"]
        )
        LogIndexSetDataHandler(
            index_set,
            bk_biz_id=2,
            time_field="",
            result_table_id="2_rt_b",
            storage_cluster_id=11,
        ).delete_index()
        LogIndexSet.origin_objects.filter(index_set_id=index_set.index_set_id).update(
            is_deleted=True, deleted_at=None
        )
        self.assertEqual(
            ArchiveHandler._get_index_set_table_ids(index_set.index_set_id),
            ["2_rt_a"],
        )
        batch_rows = ArchiveHandler._get_index_set_data_objs([index_set.index_set_id])
        self.assertEqual([row.result_table_id for row in batch_rows], ["2_rt_a"])

    def test_sync_index_set_archive_skips_when_deleted_after_detail_read(self):
        """受控时序：明细读取后索引集删除，二次校验提前返回且不调用快照接口。"""
        index_set, rows, archive = self._create_archived_index_set("archive_race_after_read", ["2_race_rt"])
        with (
            mock.patch(
                "apps.log_search.tasks.sync_index_set_archive._is_index_set_deleted",
                side_effect=[False, True],
            ),
            mock.patch(
                "apps.log_search.tasks.sync_index_set_archive.TransferApi.list_result_table_snapshot_indices",
                return_value=[],
            ) as mock_list_snapshot,
            mock.patch(
                "apps.log_search.tasks.sync_index_set_archive.TransferApi.delete_result_table_snapshot"
            ) as mock_delete_snapshot,
        ):
            sync_index_set_archive(index_set.index_set_id)
        mock_list_snapshot.assert_not_called()
        mock_delete_snapshot.assert_not_called()

    def test_sync_index_set_archive_skips_when_deleted_before_run(self):
        """受控时序：run 前索引集删除，第三次校验跳过执行且不新建或删除快照配置。"""
        index_set, rows, archive = self._create_archived_index_set("archive_race_before_run", ["2_race_rt"])
        with (
            mock.patch(
                "apps.log_search.tasks.sync_index_set_archive._is_index_set_deleted",
                side_effect=[False, False, True],
            ),
            mock.patch(
                "apps.log_search.tasks.sync_index_set_archive.TransferApi.list_result_table_snapshot_indices",
                return_value=[],
            ) as mock_list_snapshot,
            mock.patch(
                "apps.log_search.tasks.sync_index_set_archive.TransferApi.create_result_table_snapshot"
            ) as mock_create_snapshot,
            mock.patch(
                "apps.log_search.tasks.sync_index_set_archive.TransferApi.delete_result_table_snapshot"
            ) as mock_delete_snapshot,
        ):
            sync_index_set_archive(index_set.index_set_id)
        mock_list_snapshot.assert_called_once_with({"table_ids": ["2_race_rt"]})
        mock_create_snapshot.assert_not_called()
        mock_delete_snapshot.assert_not_called()
