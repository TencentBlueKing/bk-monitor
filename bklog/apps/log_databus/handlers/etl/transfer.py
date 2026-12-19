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

import copy
import re
from functools import partial
from uuid import uuid4

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _
from rest_framework.exceptions import ValidationError

from apps.api import TransferApi
from apps.constants import UserOperationActionEnum, UserOperationTypeEnum
from apps.decorators import user_operation_record
from apps.exceptions import ApiResultError

from apps.log_clustering.constants import ClusteringRuntimePhaseEnum
from apps.log_clustering.exceptions import QuixClusteringParamsInvalidException
from apps.log_clustering.models import ClusteringConfig, LogClusteringRuntime
from apps.log_clustering.tasks.flow import update_clustering_clean
from apps.log_databus.constants import EtlConfig, STORAGE_CLUSTER_TYPE
from apps.log_databus.exceptions import CleanTemplateNotExistException, CollectorActiveException
from apps.log_databus.handlers.collector.base import CollectorHandler, serialize_collector_update
from apps.log_databus.handlers.collector_scenario import CollectorScenario
from apps.log_databus.handlers.collector_scenario.custom_define import get_custom
from apps.log_databus.handlers.etl.base import EtlHandler
from apps.log_databus.handlers.etl_storage import EtlStorage
from apps.log_databus.handlers.itsm import CollectorWriteRecovery
from apps.log_databus.handlers.storage import StorageHandler
from apps.log_databus.models import CleanTemplate, CollectorConfig, CollectorStartRecovery
from apps.log_search.constants import CollectorScenarioEnum
from apps.log_search.models import LogIndexSet
from apps.utils.local import get_local_param, get_request_tenant_id, get_request_username
from apps.utils.log import logger


_CLEAN_TEMPLATE_ID_NOT_PROVIDED = object()
# 只恢复随结果表提交的采集项属性，不能把整个采集项的旧快照写回。
_RESULT_TABLE_FIELDS = ("enable_v4", "is_nanos", "storage_shards_nums", "storage_shards_size", "storage_replies")


class ResultTableWritePending(Exception):
    """写请求未收到响应，当前读到的仍是提交前的状态。"""


class TransferEtlHandler(EtlHandler):
    write_recovery: CollectorWriteRecovery | None = None

    def _validate_clean_template(self, clean_template_id):
        if clean_template_id is None:
            return None

        try:
            return CleanTemplate.objects.get(
                clean_template_id=clean_template_id,
                bk_biz_id=self.data.bk_biz_id,
            )
        except CleanTemplate.DoesNotExist:
            raise CleanTemplateNotExistException(
                CleanTemplateNotExistException.MESSAGE.format(clean_template_id=clean_template_id)
            )

    def _prepare_clean_template_config(
        self, clean_template_id, etl_config, etl_params, fields, use_provided_clean_config=False
    ):
        clean_template = self._validate_clean_template(clean_template_id)
        if clean_template is None:
            return clean_template, etl_config, etl_params, fields

        if not use_provided_clean_config:
            etl_config = clean_template.clean_type
            etl_params = copy.deepcopy(clean_template.etl_params or {})
            fields = clean_template.etl_fields

        # 兼容历史模板字段整体不完整：统一补齐缺省键
        etl_fields = copy.deepcopy(fields or [])
        for field in etl_fields:
            field.setdefault("is_delete", False)
            field.setdefault("is_analyzed", False)
            field.setdefault("is_time", False)
            field.setdefault("is_built_in", False)
            field.setdefault("field_type", "string")
            field.setdefault("is_dimension", not field.get("is_analyzed", False))

        return (
            clean_template,
            etl_config,
            etl_params,
            etl_fields,
        )

    def _update_clean_template(self, clean_template):
        if clean_template is not None:
            # 加事务和行锁，避免并发导致绑定到已经删除的模板
            with transaction.atomic():
                active_template = (
                    CleanTemplate.objects.select_for_update()
                    .filter(
                        clean_template_id=clean_template.clean_template_id,
                        is_deleted=False,
                    )
                    .first()
                )
                if active_template is None:
                    raise CleanTemplateNotExistException(
                        CleanTemplateNotExistException.MESSAGE.format(
                            clean_template_id=clean_template.clean_template_id
                        )
                    )
                self._save_clean_template_association(clean_template)
            return
        self._save_clean_template_association(clean_template)

    def _save_clean_template_association(self, clean_template):
        update_fields = {"clean_template_id": clean_template.clean_template_id if clean_template else None}
        CollectorConfig.objects.filter(collector_config_id=self.collector_config_id).update(**update_fields)
        for field, value in update_fields.items():
            setattr(self.data, field, value)

    def _persist_local_state(
        self,
        *,
        etl_config,
        storage_cluster_id,
        storage_cluster_type,
        view_roles,
        username,
        sort_fields,
        target_fields,
        is_platform_index,
        platform_index_visibility,
        platform_index_filter,
        etl_params,
        user_fields,
        clean_template,
        clean_template_id_provided,
        sync_result_table,
        clustering_update,
        scene_labels=None,
        preserve_active=False,
    ):
        # 2. 创建/更新索引集
        index_set = self._update_or_create_index_set(
            etl_config,
            storage_cluster_id,
            view_roles,
            username=username,
            sort_fields=sort_fields,
            target_fields=target_fields,
            is_platform_index=is_platform_index,
            platform_index_visibility=platform_index_visibility,
            platform_index_filter=platform_index_filter,
            preserve_active=preserve_active,
        )

        # 3. 更新完结果表之后, 如果存在fields的snapshot, 清理一次
        LogIndexSet.objects.filter(index_set_id=index_set["index_set_id"]).update(fields_snapshot={})

        # 4. 保存存储集群类型
        if self.collector_config_id:
            CollectorConfig.objects.filter(collector_config_id=self.collector_config_id).update(
                storage_cluster_type=storage_cluster_type
            )
            self.data.storage_cluster_type = storage_cluster_type

        clean_stash_template_id = clean_template.clean_template_id if clean_template else None
        if not clean_template_id_provided:
            clean_stash_template_id = (
                CollectorConfig.objects.filter(collector_config_id=self.collector_config_id)
                .values_list("clean_template_id", flat=True)
                .first()
            )
        CollectorHandler(collector_config_id=self.collector_config_id).create_clean_stash(
            {
                "clean_template_id": clean_stash_template_id,
                "clean_type": etl_config,
                "etl_params": etl_params,
                "etl_fields": user_fields,
                "bk_biz_id": self.data.bk_biz_id,
            }
        )
        if clean_template_id_provided:
            self._update_clean_template(clean_template)
        if self.data.collector_scenario_id == CollectorScenarioEnum.CUSTOM.value:
            get_custom(self.data.custom_type).after_etl_hook(self.data)
        if scene_labels is not None:
            # 首次建表和恢复都使用实际保存的索引集 ID。空字典表示清除原有场景标签。
            CollectorHandler.sync_scene_tags_to_index_set(index_set["index_set_id"], scene_labels)
        if sync_result_table and clustering_update:
            transaction.on_commit(clustering_update)
        return index_set

    def _enqueue_local_state_reconciliation(self, local_state, err, *, persist=False, pending=None):
        """远端提交结果不明或本地落库失败时，投递可重试的对账恢复任务。"""
        logger.exception(
            "[TransferEtlHandler] result table reconciliation required, "
            "collector_config_id=%s, table_id=%s, storage_cluster_id=%s, storage_cluster_type=%s, error=%s",
            self.collector_config_id,
            local_state.get("table_id"),
            local_state.get("storage_cluster_id"),
            local_state.get("storage_cluster_type"),
            err,
            exc_info=err,
        )
        # 自定义上报在释放采集项锁前已保存记录。审批恢复在外层事务回滚后落库。
        dispatch = {}
        tenant_id = get_local_param("bk_tenant_id")
        if persist and pending is None:
            try:
                pending = CollectorStartRecovery.pending(
                    self.collector_config_id, CollectorStartRecovery.TABLE, local_state
                )
            except Exception:
                logger.exception(
                    "Failed to persist result table recovery, collector_config_id=%s", self.collector_config_id
                )
        if pending is not None:
            dispatch["recovery_id"] = pending.pk
            tenant_id = pending.bk_tenant_id
        try:
            from apps.log_databus.tasks.collector import reconcile_collector_etl_local_state

            reconcile_collector_etl_local_state.delay(
                collector_config_id=self.collector_config_id,
                local_state=local_state,
                bk_tenant_id=tenant_id,
                **dispatch,
            )
        except Exception as enqueue_err:  # pylint: disable=broad-except
            logger.exception(
                "[TransferEtlHandler] enqueue reconcile_collector_etl_local_state failed, "
                "collector_config_id=%s, error=%s",
                self.collector_config_id,
                enqueue_err,
            )

    def _lock_index_set_for_reconciliation(self, placeholder_index_set_id, *, bound_custom=False) -> LogIndexSet | None:
        """返回锁定的原索引集，只有首次建表前预建的占位索引集允许从未启用状态恢复。"""
        index_set = (
            LogIndexSet.objects.filter(pk=self.data.index_set_id, is_deleted=False)
            .select_for_update()
            .only("is_active", "collector_config_id", "storage_cluster_id")
            .first()
        )
        if index_set is None:
            return None
        if bound_custom:
            return index_set if index_set.collector_config_id in (None, self.data.pk) else None
        if not self.data.table_id and placeholder_index_set_id is not None:
            if index_set.collector_config_id != self.data.pk or index_set.storage_cluster_id is not None:
                return None
            return index_set
        return index_set if index_set.is_active else None

    @staticmethod
    def _get_matching_result_table(
        data, table_id, etl_revision, storage_cluster_type, storage_cluster_id, write_attempt=None
    ):
        """返回核实过的当前结果表，过期任务返回 None，信息不全时交给任务重试。"""
        if not table_id or (data.table_id and data.table_id != table_id):
            return None
        try:
            rt_info = TransferApi.get_result_table_uncached(params={"table_id": table_id})
        except ApiResultError as err:
            if (
                write_attempt
                and write_attempt["creating"]
                and re.search(r"\bResultTable matching query does not exist\b", str(err), re.I)
            ):
                raise ResultTableWritePending from err
            raise
        if write_attempt and write_attempt["creating"] and rt_info == {}:
            raise ResultTableWritePending
        if not rt_info or not rt_info.get("default_storage") or rt_info.get("is_enable") is None:
            raise RuntimeError("Missing result table metadata for reconciliation")

        remote_revision = (rt_info.get("option") or {}).get(EtlStorage.ETL_REVISION_OPTION)
        if write_attempt and etl_revision and remote_revision == etl_revision:
            # metadata 分别读取主表和版本选项，可能读到新版本和提交前的启停状态。
            # 两次结果不一致时走普通重试，不能按延迟复核后仍未提交的情况清除任务。
            latest = TransferApi.get_result_table_uncached(params={"table_id": table_id}) or {}
            identity_fields = ("table_id", "bk_data_id", "bk_tenant_id", "default_storage", "is_enable")
            if (
                (latest.get("option") or {}).get(EtlStorage.ETL_REVISION_OPTION) != etl_revision
                or any(latest.get(field) != rt_info.get(field) for field in identity_fields)
                or latest.get("default_storage") != storage_cluster_type
            ):
                raise RuntimeError("Inconsistent result table metadata after uncertain write")
            rt_info = latest
        if etl_revision:
            if not rt_info.get("table_id") or rt_info.get("bk_data_id") is None:
                raise RuntimeError("Missing result table identity for reconciliation")
            if rt_info["table_id"] != table_id or str(rt_info["bk_data_id"]) != str(data.bk_data_id):
                return None
            # 远端事务尚未提交时，旧表可能仍处于停用状态或仍使用原存储。
            if (
                write_attempt
                and not write_attempt["creating"]
                and remote_revision == write_attempt["previous_revision"]
            ):
                raise ResultTableWritePending
        elif not data.table_id or data.collector_scenario_id == CollectorScenarioEnum.CUSTOM.value:
            # 旧任务无法证明自定义上报的字段仍然有效，也不能据此新建关联。
            return None
        if etl_revision != remote_revision or rt_info["default_storage"] != storage_cluster_type:
            return None
        if data.is_active and not rt_info["is_enable"]:
            return None

        storage_info = TransferApi.get_result_table_storage(
            params={"result_table_list": table_id, "storage_type": storage_cluster_type}
        )
        cluster = ((storage_info or {}).get(table_id) or {}).get("cluster_config") or {}
        if cluster.get("cluster_id") is None:
            raise RuntimeError("Missing storage cluster metadata for reconciliation")
        if str(cluster["cluster_id"]) != str(storage_cluster_id):
            if write_attempt:
                raise RuntimeError("Unexpected storage cluster after uncertain write")
            return None
        return rt_info

    @classmethod
    def _stop_unbound_table(
        cls, data, table_id, etl_revision, storage_cluster_type, storage_cluster_id, bk_data_id, write_attempt=None
    ):
        """仅操作经核实的原表，绝不把旧关联写回已删除或已改绑的采集项。调用方持有采集项锁。"""
        if not table_id or not etl_revision or CollectorConfig.objects.filter(table_id__iexact=table_id).exists():
            return False
        original = copy.copy(data)
        original.table_id = table_id
        original.bk_data_id = bk_data_id
        original.is_active = False
        rt_info = cls._get_matching_result_table(
            original, table_id, etl_revision, storage_cluster_type, storage_cluster_id, write_attempt
        )
        if not rt_info:
            return False
        if rt_info["is_enable"]:
            EtlStorage.switch_result_table(original, is_enable=False)
        return True

    @classmethod
    @transaction.atomic
    def stop_superseded_table(cls, pending):
        """原任务已消费。新工单接管前保留补停依据，停用后再核实远端，绝不恢复旧清洗配置。"""
        data = CollectorConfig.origin_objects.select_for_update().filter(pk=pending.collector_config_id).first()
        pending = (
            CollectorStartRecovery.objects.select_for_update()
            .filter(
                pk=pending.pk,
                action=CollectorStartRecovery.STOPPED_TABLE,
                bk_tenant_id=get_request_tenant_id() or "",
                retry_at__isnull=False,
            )
            .first()
        )
        if not pending:
            return
        state = pending.payload
        if not data or (not data.is_deleted and data.table_id == state["table_id"]):
            pending.delete()
            return
        detached = data.is_deleted or bool(data.table_id) or data.bk_data_id != state["bk_data_id"]
        if not detached and data.is_active:
            return
        verified = cls._stop_unbound_table(
            data,
            state["table_id"],
            state["etl_revision"],
            state["storage_cluster_type"],
            state["storage_cluster_id"],
            state["bk_data_id"],
        )
        if detached or not verified:
            pending.delete()
            return
        pending.retry_at = None
        pending.save(update_fields=["retry_at"])

    @transaction.atomic
    def _stop_reconciled_table(self, table_id, etl_revision, storage_cluster_type, storage_cluster_id, index_set_id):
        """本地关联已提交。补停失败可独立重试，期间用户重新启用则以启用为准。"""
        self.data = CollectorConfig.objects.select_for_update().get(pk=self.collector_config_id)
        if (
            self.data.is_deleted
            or self.data.is_active
            or self.data.table_id != table_id
            or self.data.index_set_id != index_set_id
            or self.data.storage_cluster_type != storage_cluster_type
        ):
            return
        index_set = (
            LogIndexSet.objects.select_for_update()
            .filter(
                pk=index_set_id,
                collector_config_id=self.data.pk,
                storage_cluster_id=storage_cluster_id,
                is_deleted=False,
            )
            .first()
        )
        if not index_set:
            return
        rt_info = self._get_matching_result_table(
            self.data, table_id, etl_revision, storage_cluster_type, storage_cluster_id
        )
        if rt_info and rt_info["is_enable"]:
            EtlStorage.switch_result_table(self.data, is_enable=False)

    @classmethod
    def reconcile_before_custom_write(cls, data, *, prepare_v4=False):
        """调用方已锁定采集项。先恢复上次已生效的配置，再用它生成本次局部更新。"""
        pending_writes = (
            CollectorStartRecovery.objects.select_for_update()
            .filter(
                collector_config_id=data.pk,
                bk_tenant_id=get_request_tenant_id() or "",
                action=CollectorStartRecovery.TABLE,
                payload__initial_write=False,
                payload__table_id=data.table_id,
                payload__bk_data_id=data.bk_data_id,
            )
            .order_by("pk")
        )
        for pending in pending_writes:
            if pending.payload.get("bound_index_set_id") != data.index_set_id:
                continue
            if prepare_v4:
                # 迁移预览和停用预置只生成载荷，不能在预览中执行对账副作用。
                raise ValidationError(_("自定义上报配置正在恢复，请稍后再迁移"))
            handler = cls(data.pk)
            try:
                restored = handler.reconcile_local_state(**pending.payload)
            except ResultTableWritePending:
                restored = None
            if restored is None:
                raise ValidationError(_("上次自定义上报更新尚未确认，请稍后重试"))
            pending.delete()
            data = handler.data
        return data

    @transaction.atomic
    def reconcile_local_state(
        self,
        *,
        etl_config,
        storage_cluster_id,
        storage_cluster_type,
        view_roles=None,
        username="",
        sort_fields=None,
        target_fields=None,
        is_platform_index=None,
        platform_index_visibility=None,
        platform_index_filter=None,
        etl_params=None,
        user_fields=None,
        clean_template_id=None,
        clean_template_id_provided=False,
        table_id=None,
        etl_revision=None,
        result_table_fields=None,
        initial_write=False,
        placeholder_index_set_id=None,
        bound_index_set_id=None,
        itsm_ticket_sn=None,
        bk_data_id=None,
        write_attempt=None,
        sync_scene_tags=False,
        scene_labels=None,  # 兼容旧任务，只判断是否需要同步，不写回快照
        storage_switched=False,  # 兼容已入队的旧对账任务，聚类存储由 metadata 随源表下发
    ):
        """以 metadata 当前生效状态为准，幂等恢复 BKLog 本地索引集、存储类型与清洗缓存。"""
        # 新旧任务都与启停操作按相同顺序锁定采集项和索引集。
        self.data = CollectorConfig.origin_objects.select_for_update().filter(pk=self.collector_config_id).first()
        if not self.data:
            return None
        # 存量写入只能修复原关联，不能把清洗配置写入后续更换的索引集或重新关联已解绑的表。
        if (
            not initial_write
            and bk_data_id is not None
            and (
                self.data.table_id != table_id
                or self.data.bk_data_id != bk_data_id
                or self.data.index_set_id != bound_index_set_id
            )
        ):
            return None
        bound_custom = bool(
            not initial_write
            and etl_revision
            and bk_data_id is not None
            and bound_index_set_id is not None
            and self.data.collector_scenario_id == CollectorScenarioEnum.CUSTOM.value
        )
        if bk_data_id is None:
            bk_data_id = self.data.bk_data_id
        if (
            initial_write
            and itsm_ticket_sn
            and (
                self.data.is_deleted
                or (self.data.table_id and self.data.table_id != table_id)
                or (not self.data.table_id and self.data.bk_data_id != bk_data_id)
            )
        ):
            # 可能在首次恢复任务消费前就已删除或改绑，只补停旧表，不恢复任何本地状态。
            self._stop_unbound_table(
                self.data, table_id, etl_revision, storage_cluster_type, storage_cluster_id, bk_data_id, write_attempt
            )
            return None
        if self.data.is_deleted:
            return None
        # 首次建表回滚后 stop() 没有 table_id，无法通知远端。只有原来的首次建表任务能补齐这次停用。
        restore_stopped = not self.data.is_active and not bound_custom
        if initial_write and self.data.table_id:
            # 关联已恢复，重试只补停，不再用旧任务重写清洗配置。
            if restore_stopped and etl_revision and placeholder_index_set_id in (None, self.data.index_set_id):
                self._stop_reconciled_table(
                    table_id, etl_revision, storage_cluster_type, storage_cluster_id, self.data.index_set_id
                )
            return None
        if restore_stopped and (not initial_write or not etl_revision):
            return None
        if itsm_ticket_sn and (
            self.data.itsm_ticket_sn != itsm_ticket_sn
            or not (self.data.itsm_has_appling() or self.data.itsm_has_success())
        ):
            # 新工单可能已在停用期间获批。不能写回旧表关联、模板或清洗缓存，否则启用会跳过新工单。
            previous = self._get_matching_result_table(
                self.data, table_id, etl_revision, storage_cluster_type, storage_cluster_id, write_attempt
            )
            if previous and previous["is_enable"]:
                # 原任务完成后只保留经核实的表身份。采集项仍启用时，后续停用由定时任务补偿。
                pending, _ = CollectorStartRecovery.objects.update_or_create(
                    collector_config_id=self.data.pk,
                    bk_tenant_id=get_request_tenant_id() or "",
                    action=CollectorStartRecovery.STOPPED_TABLE,
                    payload={
                        "table_id": table_id,
                        "etl_revision": etl_revision,
                        "bk_data_id": self.data.bk_data_id,
                        "storage_cluster_type": storage_cluster_type,
                        "storage_cluster_id": storage_cluster_id,
                    },
                    defaults={"retry_at": timezone.now()},
                )
                if restore_stopped:
                    transaction.on_commit(partial(self.stop_superseded_table, pending))
            return None
        if (
            restore_stopped or placeholder_index_set_id is not None
        ) and self.data.index_set_id != placeholder_index_set_id:
            return None
        keep_search = False
        if self.data.index_set_id:
            current_index = self._lock_index_set_for_reconciliation(placeholder_index_set_id, bound_custom=bound_custom)
            if current_index is None:
                return None
            keep_search = current_index.is_active
        self.storage_cluster_type = self.data.storage_cluster_type
        table_id = table_id or self.data.table_id
        rt_info = self._get_matching_result_table(
            self.data, table_id, etl_revision, storage_cluster_type, storage_cluster_id, write_attempt
        )
        if rt_info is None:
            logger.warning(
                "[reconcile_local_state] skip stale reconciliation: collector_config_id=%s, table_id=%s",
                self.collector_config_id,
                table_id,
            )
            return None

        if bound_custom:
            # 响应丢失时正常写入的缓存清理回调不会运行。只在已核实目标版本后失效普通详情。
            TransferApi.invalidate_result_table_cache(table_id)

        # 独立刷新场景标签不会变更 ETL 版本。复用本次无缓存查询，空字典表示清空。
        current_labels = None
        if sync_scene_tags or scene_labels is not None:
            current_labels = rt_info.get("labels")
            if not isinstance(current_labels, dict):
                raise RuntimeError("Missing result table labels for reconciliation")

        if etl_revision:
            result_table_fields = result_table_fields or {}
            for field in _RESULT_TABLE_FIELDS:
                if field in result_table_fields:
                    setattr(self.data, field, result_table_fields[field])
            if not self.data.table_id:
                # 首次建表后的事务可能已回滚。先补回关联，再用完整结果表 ID 创建索引集。
                self.data.table_id = table_id
                self.data.save(update_fields=["table_id"])
                CollectorStartRecovery.unbound_tables(self.data, table_id).delete()

        clean_template = self._validate_clean_template(clean_template_id) if clean_template_id_provided else None
        clustering_update = None
        if self.data.is_clustering:
            clustering_update = partial(
                update_clustering_clean.delay,
                collector_config_id=self.data.collector_config_id,
                fields=copy.deepcopy(user_fields),
                etl_config=etl_config,
                etl_params=copy.deepcopy(etl_params or {}),
            )
        index_set = self._persist_local_state(
            etl_config=etl_config,
            storage_cluster_id=storage_cluster_id,
            storage_cluster_type=storage_cluster_type,
            view_roles=view_roles or [],
            username=username,
            sort_fields=sort_fields,
            target_fields=target_fields,
            is_platform_index=is_platform_index,
            platform_index_visibility=platform_index_visibility,
            platform_index_filter=platform_index_filter,
            etl_params=etl_params or {},
            user_fields=user_fields,
            clean_template=clean_template,
            clean_template_id_provided=clean_template_id_provided,
            sync_result_table=True,
            clustering_update=clustering_update,
            scene_labels=current_labels,
            preserve_active=bound_custom,
        )
        # 仅补齐本次已核验、已落库的审批。回调重放不得再次应用清洗或覆盖后续工单。
        if (
            initial_write
            and etl_revision
            and itsm_ticket_sn
            and self.data.itsm_ticket_sn == itsm_ticket_sn
            and self.data.itsm_has_appling()
        ):
            self.data.set_itsm_success()
        if restore_stopped:
            # 仅停采集时原索引集仍可查询。没有原索引集则默认停用，不影响远端停表。
            if not keep_search:
                LogIndexSet.objects.filter(pk=index_set["index_set_id"]).update(is_active=False)
                index_set["is_active"] = False
            if rt_info["is_enable"]:
                # 先提交绑定，再通知远端。即使停表响应丢失，start() 也能找到并启用这张表。
                transaction.on_commit(
                    partial(
                        self._stop_reconciled_table,
                        table_id,
                        etl_revision,
                        storage_cluster_type,
                        storage_cluster_id,
                        index_set["index_set_id"],
                    )
                )
        return index_set

    @serialize_collector_update(lock_initial=True)
    def update_or_create(
        self,
        etl_config,
        table_id,
        storage_cluster_id,
        retention,
        allocation_min_days,
        storage_replies,
        es_shards=settings.ES_SHARDS,
        view_roles=None,
        etl_params=None,
        fields=None,
        sort_fields=None,
        target_fields=None,
        username="",
        total_shards_per_node=None,
        storage_cluster_type=None,
        labels=None,
        is_platform_index=None,
        platform_index_visibility=None,
        platform_index_filter=None,
        clean_template_id=_CLEAN_TEMPLATE_ID_NOT_PROVIDED,
        use_provided_clean_config=False,
        resave_v4_source=None,
        *args,
        sync_result_table=False,
        prepare_v4=False,
        sync_scene_tags=False,
        **kwargs,
    ):
        if prepare_v4:
            # patch_update 和本方法都会重新加锁读取，必须在最后一次读取后应用迁移意图。
            self.data.enable_v4 = True

        # 未显式传入模板 ID 时沿用采集项当前关联，避免请求中的清洗参数与模板关联产生偏差。
        clean_template_id_provided = clean_template_id is not _CLEAN_TEMPLATE_ID_NOT_PROVIDED
        if not clean_template_id_provided:
            clean_template_id = self.data.clean_template_id
        # 普通采集项保存以关联模板为配置来源；模板批量同步则使用发布时固定的调用参数。
        clean_template, etl_config, etl_params, fields = self._prepare_clean_template_config(
            clean_template_id,
            etl_config,
            etl_params,
            fields,
            use_provided_clean_config=use_provided_clean_config,
        )

        etl_params = etl_params or {}
        user_fields = copy.deepcopy(fields)

        # 自定义上报的排序、定位字段也参与结果表唯一键计算。锁定后同步下发，避免异步任务乱序覆盖。
        is_custom = self.data.collector_scenario_id == CollectorScenarioEnum.CUSTOM.value
        index_sets = LogIndexSet.objects.select_for_update() if is_custom else LogIndexSet.objects
        index_set_obj = index_sets.filter(index_set_id=self.data.index_set_id).first()
        storage_switched = bool(index_set_obj and index_set_obj.storage_cluster_id != storage_cluster_id)
        sync_result_table = bool(sync_result_table or storage_switched or is_custom)

        # 存储集群信息
        cluster_info = StorageHandler(storage_cluster_id).get_cluster_info_by_id()

        if not storage_cluster_type:
            storage_cluster_type = cluster_info.get("cluster_type") or STORAGE_CLUSTER_TYPE

        # 轻量化聚类的结果表只支持 ES 存储，聚类未关闭时不能切到其他类型的集群
        if (
            storage_switched
            and storage_cluster_type != STORAGE_CLUSTER_TYPE
            and LogClusteringRuntime.objects.filter(index_set_id=index_set_obj.index_set_id)
            .exclude(phase=ClusteringRuntimePhaseEnum.STOPPED.value)
            .exists()
        ):
            raise QuixClusteringParamsInvalidException(
                QuixClusteringParamsInvalidException.MESSAGE.format(
                    detail=_("轻量化聚类仅支持 ES 存储，请先关闭聚类再切换到其他类型的存储集群")
                )
            )

        # es 集群获取 es 版本, doris 集群将 es 版本设置为空
        if not cluster_info["cluster_config"]["version"] or storage_cluster_type != STORAGE_CLUSTER_TYPE:
            es_version = "7.x"
        else:
            es_version = cluster_info["cluster_config"]["version"]

        self.check_es_storage_capacity(cluster_info, storage_cluster_id)
        is_add = False if self.data.table_id else True

        clustering_update = None
        if self.data.is_clustering:
            clustering_config = ClusteringConfig.objects.get(collector_config_id=self.data.collector_config_id)

            clustering_update = partial(
                update_clustering_clean.delay,
                collector_config_id=self.data.collector_config_id,
                fields=user_fields,
                etl_config=etl_config,
                etl_params=copy.deepcopy(etl_params),
            )
            if not sync_result_table:
                clustering_update()

            if clustering_config.bkdata_data_id and clustering_config.bkdata_data_id != self.data.bk_data_id:
                # 旧版聚类链路，由于入库链路不是独立的，需要更新 transfer 的结果表配置；新版则无需更新
                etl_params["etl_flat"] = True
                etl_params["separator_node_action"] = ""
                log_clustering_fields = CollectorScenario.log_clustering_fields(es_version)
                fields = CollectorScenario.fields_insert_field_index(
                    source_fields=fields, dst_fields=log_clustering_fields
                )

                # 涉及到字段映射的，需要把前缀去掉，比如 bk_separator_object.abc => abc
                for field in fields:
                    if "option" in field and "real_path" in field["option"]:
                        field["option"]["real_path"] = field["option"]["real_path"].replace(
                            f"{EtlStorage.separator_node_name}.", ""
                        )

        # 1. meta-创建/修改结果表
        etl_storage = EtlStorage.get_instance(etl_config=etl_config)
        etl_revision = uuid4().hex if sync_result_table or is_add else None
        # 迁移预览会在提交前抛出异常以截取载荷，聚类重存也有独立的版本校验。
        recover_custom = is_custom and not is_add and not prepare_v4 and resave_v4_source is None
        approved_ticket_sn = self.write_recovery.ticket_sn if is_add and self.write_recovery else None
        recovery = self.write_recovery if approved_ticket_sn or recover_custom else None
        if not view_roles:
            view_roles = []

        def recovery_state():
            return {
                "table_id": self.data.table_id,
                "etl_revision": etl_revision,
                "initial_write": is_add,
                "placeholder_index_set_id": (
                    index_set_obj.pk
                    if is_add
                    and index_set_obj
                    and index_set_obj.collector_config_id == self.data.pk
                    and index_set_obj.storage_cluster_id is None
                    else None
                ),
                "sync_scene_tags": labels is not None,
                "result_table_fields": {
                    field: getattr(self.data, field) for field in _RESULT_TABLE_FIELDS if hasattr(self.data, field)
                },
                "etl_config": etl_config,
                "storage_cluster_id": storage_cluster_id,
                "storage_cluster_type": storage_cluster_type,
                "view_roles": view_roles,
                "username": username or get_request_username(),
                "sort_fields": sort_fields,
                "target_fields": target_fields,
                "is_platform_index": is_platform_index,
                "platform_index_visibility": platform_index_visibility,
                "platform_index_filter": platform_index_filter,
                "etl_params": copy.deepcopy(etl_params),
                "user_fields": copy.deepcopy(user_fields),
                "clean_template_id": clean_template.clean_template_id if clean_template else None,
                "clean_template_id_provided": clean_template_id_provided,
            }

        state = None

        def register_recovery(remote_table_id, is_nanos, write_attempt):
            nonlocal state
            state = recovery_state()
            state["table_id"] = remote_table_id
            state["bk_data_id"] = self.data.bk_data_id
            state["write_attempt"] = write_attempt
            state["result_table_fields"]["is_nanos"] = is_nanos
            if approved_ticket_sn:
                state["itsm_ticket_sn"] = approved_ticket_sn
            else:
                state["bound_index_set_id"] = self.data.index_set_id
                recovery.custom_state = state
            recovery.enqueue = partial(self._enqueue_local_state_reconciliation, state, persist=True)

        etl_storage.update_or_create_result_table(
            self.data,
            table_id=table_id,
            storage_cluster_id=storage_cluster_id,
            storage_cluster_type=storage_cluster_type,
            retention=retention,
            allocation_min_days=allocation_min_days,
            storage_replies=storage_replies,
            fields=fields,
            etl_params=etl_params,
            es_version=es_version,
            hot_warm_config=cluster_info["cluster_config"].get("custom_option", {}).get("hot_warm_config"),
            es_shards=es_shards,
            # 未提交的字段沿用当前值，失败重试仍保留 None，避免覆盖后续修改。
            sort_fields=index_set_obj.sort_fields if sort_fields is None and index_set_obj else sort_fields,
            target_fields=index_set_obj.target_fields if target_fields is None and index_set_obj else target_fields,
            total_shards_per_node=total_shards_per_node,
            labels=labels,
            resave_v4_source=resave_v4_source,
            sync_result_table=sync_result_table,
            etl_revision=etl_revision,
            approved_ticket_sn=approved_ticket_sn,
            before_write=register_recovery if recovery else None,
            current_table=recovery.current_table if recovery else None,
        )

        if state is not None:
            # 已收到写入成功响应。之后本地失败仍需恢复，但旧版本无需等待迟到提交。
            state.pop("write_attempt")
            state["table_id"] = self.data.table_id

        try:
            if is_add:
                self.data.save(update_fields=["table_id"])
                CollectorStartRecovery.unbound_tables(self.data, self.data.table_id).delete()
            index_set = self._persist_local_state(
                etl_config=etl_config,
                storage_cluster_id=storage_cluster_id,
                storage_cluster_type=storage_cluster_type,
                view_roles=view_roles,
                username=username,
                sort_fields=sort_fields,
                target_fields=target_fields,
                is_platform_index=is_platform_index,
                platform_index_visibility=platform_index_visibility,
                platform_index_filter=platform_index_filter,
                etl_params=etl_params,
                user_fields=user_fields,
                clean_template=clean_template,
                clean_template_id_provided=clean_template_id_provided,
                sync_result_table=sync_result_table,
                clustering_update=clustering_update,
                scene_labels=labels if sync_scene_tags else None,
            )
        except Exception as err:
            if etl_revision and recovery is None:
                self._enqueue_local_state_reconciliation(recovery_state(), err)
            raise

        # add user_operation_record
        operation_record = {
            "username": username or get_request_username(),
            "biz_id": self.data.bk_biz_id,
            "record_type": UserOperationTypeEnum.ETL,
            "record_object_id": self.data.collector_config_id,
            "action": UserOperationActionEnum.CREATE if is_add else UserOperationActionEnum.UPDATE,
            "params": {
                "etl_config": etl_config,
                "table_id": table_id,
                "storage_cluster_id": storage_cluster_id,
                "retention": retention,
                "allocation_min_days": allocation_min_days,
                "view_roles": view_roles,
                "etl_params": etl_params,
                "fields": fields,
                "es_shards": es_shards,
            },
        }
        try:
            user_operation_record.delay(operation_record)
        except Exception as err:  # pylint: disable=broad-except
            logger.exception(
                "[TransferEtlHandler] enqueue user_operation_record failed, collector_config_id=%s, error=%s",
                self.collector_config_id,
                err,
            )

        return {
            "collector_config_id": self.data.collector_config_id,
            "collector_config_name": self.data.collector_config_name,
            "etl_config": etl_config,
            "index_set_id": index_set["index_set_id"],
            "scenario_id": index_set["scenario_id"],
            "storage_cluster_id": storage_cluster_id,
            "retention": retention,
            "es_shards": es_shards,
        }

    @serialize_collector_update
    def patch_update(
        self,
        storage_cluster_id=None,
        retention=None,
        allocation_min_days=None,
        storage_replies=None,
        es_shards=None,
        sync_result_table=False,
        labels=None,
        *,
        prepare_v4=False,
        require_active=False,
        expected_storage_cluster_id=None,
    ):
        from apps.log_databus.handlers.collector import CollectorHandler

        if require_active and not self.data.is_active:
            raise CollectorActiveException()
        handler = CollectorHandler(self.collector_config_id)
        collect_config = handler.retrieve()
        if (
            expected_storage_cluster_id is not None
            and collect_config["storage_cluster_id"] != expected_storage_cluster_id
        ):
            return
        clean_stash = handler.get_clean_stash()

        etl_config = collect_config["etl_config"] or EtlConfig.BK_LOG_TEXT
        use_clean_stash = bool(
            clean_stash and (not clean_stash.get("clean_type") or clean_stash.get("clean_type") == etl_config)
        )
        etl_params = (
            copy.deepcopy(clean_stash["etl_params"])
            if use_clean_stash
            else copy.deepcopy(collect_config.get("etl_params") or {})
        )
        # 自定义上报的纯文本清洗也可包含用户字段，存储更新须保留本次对账恢复的字段。
        if etl_config == EtlConfig.BK_LOG_TEXT and not (use_clean_stash and self.data.is_custom_scenario):
            etl_fields = []
        elif use_clean_stash:
            etl_fields = [
                field for field in copy.deepcopy(clean_stash.get("etl_fields") or []) if not field.get("is_built_in")
            ]
        else:
            etl_fields = [
                field for field in copy.deepcopy(collect_config.get("fields") or []) if not field.get("is_built_in")
            ]

        storage_cluster_id = (
            storage_cluster_id if storage_cluster_id is not None else collect_config["storage_cluster_id"]
        )
        retention = retention if retention is not None else collect_config["retention"]
        allocation_min_days = (
            allocation_min_days if allocation_min_days is not None else collect_config.get("allocation_min_days") or 0
        )
        storage_replies = storage_replies if storage_replies is not None else collect_config["storage_replies"]
        es_shards = es_shards if es_shards is not None else collect_config["storage_shards_nums"]

        if storage_cluster_id:
            cluster_info = StorageHandler(storage_cluster_id).get_cluster_info_by_id()
            hot_warm_enabled = (
                cluster_info["cluster_config"].get("custom_option", {}).get("hot_warm_config", {}).get("is_enabled")
            )
        else:
            hot_warm_enabled = False

        table_id = collect_config.get("table_id") or self.data.collector_config_name_en
        update_params = {
            "table_id": table_id,
            "storage_cluster_id": storage_cluster_id,
            "retention": retention,
            "allocation_min_days": allocation_min_days if hot_warm_enabled else 0,
            "storage_replies": storage_replies,
            "es_shards": es_shards,
            "etl_params": etl_params,
            "etl_config": etl_config,
            "fields": etl_fields,
        }
        if labels is not None:
            update_params["labels"] = labels
        if sync_result_table:
            update_params["sync_result_table"] = True
        if prepare_v4:
            update_params["prepare_v4"] = True
        return self.update_or_create(**update_params)
