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
from functools import partial

from django.conf import settings
from django.db import transaction
from django.utils.translation import gettext as _

from apps.api import TransferApi
from apps.constants import UserOperationActionEnum, UserOperationTypeEnum
from apps.decorators import user_operation_record

from apps.log_clustering.constants import ClusteringRuntimePhaseEnum
from apps.log_clustering.exceptions import QuixClusteringParamsInvalidException
from apps.log_clustering.models import ClusteringConfig, LogClusteringRuntime
from apps.log_clustering.tasks.flow import update_clustering_clean
from apps.log_databus.constants import EtlConfig, STORAGE_CLUSTER_TYPE
from apps.log_databus.exceptions import CleanTemplateNotExistException
from apps.log_databus.handlers.collector import CollectorHandler
from apps.log_databus.handlers.collector_scenario import CollectorScenario
from apps.log_databus.handlers.collector_scenario.custom_define import get_custom
from apps.log_databus.handlers.etl.base import EtlHandler
from apps.log_databus.handlers.etl_storage import EtlStorage
from apps.log_databus.handlers.storage import StorageHandler
from apps.log_databus.models import CleanTemplate, CollectorConfig
from apps.log_search.constants import CollectorScenarioEnum
from apps.log_search.models import LogIndexSet
from apps.utils.local import get_local_param, get_request_username
from apps.utils.log import logger


_CLEAN_TEMPLATE_ID_NOT_PROVIDED = object()


class TransferEtlHandler(EtlHandler):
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
        storage_switched,
        sync_result_table,
        clustering_update,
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
        )

        if storage_switched:
            from apps.log_clustering.tasks.quix import follow_quix_clustering_storage

            # 轻量化聚类的 Pattern/独立结果表及路由跟随索引集的新集群
            transaction.on_commit(lambda: follow_quix_clustering_storage.delay(self.data.index_set_id))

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
        if sync_result_table and clustering_update:
            transaction.on_commit(clustering_update)
        return index_set

    def _enqueue_local_state_reconciliation(self, local_state, err):
        """metadata 已提交但本地落库失败时，投递可重试的对账恢复任务。"""
        logger.exception(
            "[TransferEtlHandler] metadata committed but local persistence failed, "
            "collector_config_id=%s, table_id=%s, storage_cluster_id=%s, storage_cluster_type=%s, error=%s",
            self.collector_config_id,
            getattr(self.data, "table_id", ""),
            local_state.get("storage_cluster_id"),
            local_state.get("storage_cluster_type"),
            err,
        )
        try:
            from apps.log_databus.tasks.collector import reconcile_collector_etl_local_state

            reconcile_collector_etl_local_state.delay(
                collector_config_id=self.collector_config_id,
                local_state=local_state,
                bk_tenant_id=get_local_param("bk_tenant_id"),
            )
        except Exception as enqueue_err:  # pylint: disable=broad-except
            logger.exception(
                "[TransferEtlHandler] enqueue reconcile_collector_etl_local_state failed, "
                "collector_config_id=%s, error=%s",
                self.collector_config_id,
                enqueue_err,
            )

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
        storage_switched=False,
    ):
        """以 metadata 当前生效状态为准，幂等恢复 BKLog 本地索引集、存储类型与清洗缓存。"""
        if self.data.table_id:
            rt_info = TransferApi.get_result_table(params={"table_id": self.data.table_id}) or {}
            remote_storage_type = rt_info.get("default_storage")
            if remote_storage_type and remote_storage_type != storage_cluster_type:
                logger.warning(
                    "[reconcile_local_state] skip stale reconciliation: collector_config_id=%s, "
                    "table_id=%s, expected_type=%s, remote_type=%s",
                    self.collector_config_id,
                    self.data.table_id,
                    storage_cluster_type,
                    remote_storage_type,
                )
                return None
            storage_info = (
                TransferApi.get_result_table_storage(
                    params={"result_table_list": self.data.table_id, "storage_type": storage_cluster_type}
                )
                or {}
            )
            remote_cluster_id = (storage_info.get(self.data.table_id) or {}).get("cluster_config", {}).get("cluster_id")
            if remote_cluster_id is not None and str(remote_cluster_id) != str(storage_cluster_id):
                logger.warning(
                    "[reconcile_local_state] skip stale reconciliation: collector_config_id=%s, "
                    "table_id=%s, expected_cluster=%s, remote_cluster=%s",
                    self.collector_config_id,
                    self.data.table_id,
                    storage_cluster_id,
                    remote_cluster_id,
                )
                return None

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
        return self._persist_local_state(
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
            storage_switched=storage_switched,
            sync_result_table=True,
            clustering_update=clustering_update,
        )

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
        **kwargs,
    ):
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

        index_set_obj = LogIndexSet.objects.filter(index_set_id=self.data.index_set_id).first()
        storage_switched = bool(index_set_obj and index_set_obj.storage_cluster_id != storage_cluster_id)
        sync_result_table = bool(sync_result_table or storage_switched)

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

        if sort_fields is None and index_set_obj:
            sort_fields = index_set_obj.sort_fields
        if target_fields is None and index_set_obj:
            target_fields = index_set_obj.target_fields

        # 1. meta-创建/修改结果表
        etl_storage = EtlStorage.get_instance(etl_config=etl_config)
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
            sort_fields=sort_fields,
            target_fields=target_fields,
            total_shards_per_node=total_shards_per_node,
            labels=labels,
            resave_v4_source=resave_v4_source,
            sync_result_table=sync_result_table,
        )

        if not view_roles:
            view_roles = []

        try:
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
                storage_switched=storage_switched,
                sync_result_table=sync_result_table,
                clustering_update=clustering_update,
            )
        except Exception as err:
            if sync_result_table or is_add:
                self._enqueue_local_state_reconciliation(
                    {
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
                        "storage_switched": storage_switched,
                    },
                    err,
                )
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
        if self.data.collector_scenario_id == CollectorScenarioEnum.CUSTOM.value:
            custom_config = get_custom(self.data.custom_type)
            custom_config.after_etl_hook(self.data)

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

    def patch_update(
        self,
        storage_cluster_id=None,
        retention=None,
        allocation_min_days=None,
        storage_replies=None,
        es_shards=None,
        sync_result_table=False,
        labels=None,
    ):
        from apps.log_databus.handlers.collector import CollectorHandler

        handler = CollectorHandler(self.collector_config_id)
        collect_config = handler.retrieve()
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
        if etl_config == EtlConfig.BK_LOG_TEXT:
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
            allocation_min_days if allocation_min_days is not None else collect_config["allocation_min_days"]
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
        return self.update_or_create(**update_params)
