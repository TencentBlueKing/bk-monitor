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
"""

import abc
import copy
import base64
import datetime
import re
from collections import defaultdict
from functools import partial, wraps

import arrow
from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils.translation import gettext as _
from django.utils.module_loading import import_string
from rest_framework.exceptions import ValidationError

from apps.api import BkDataAccessApi, NodeApi, TransferApi
from apps.api.modules.bk_node import BKNodeApi
from apps.constants import UserOperationActionEnum, UserOperationTypeEnum
from apps.decorators import user_operation_record
from apps.exceptions import ApiError
from apps.feature_toggle.handlers.toggle import FeatureToggleObject
from apps.feature_toggle.plugins.constants import (
    FEATURE_COLLECTOR_ITSM,
)
from apps.iam import Permission, ResourceEnum
from apps.log_databus.constants import (
    ADMIN_REQUEST_USER,
    BKDATA_DATA_REGION,
    BKDATA_DATA_SCENARIO,
    BKDATA_DATA_SCENARIO_ID,
    BKDATA_DATA_SENSITIVITY,
    BKDATA_DATA_SOURCE,
    BKDATA_DATA_SOURCE_TAGS,
    BKDATA_PERMISSION,
    BKDATA_TAGS,
    BULK_CLUSTER_INFOS_LIMIT,
    CACHE_KEY_CLUSTER_INFO,
    META_DATA_ENCODING,
    ArchiveInstanceType,
    CollectStatus,
    EtlConfig,
    ETLProcessorChoices,
    LogPluginInfo,
    RunStatus,
    RETRIEVE_CHAIN,
    Environment,
    STORAGE_CLUSTER_TYPE,
    build_collector_scene_labels,
    detect_container_stream,
)
from apps.log_databus.exceptions import (
    CollectNotSuccess,
    CollectNotSuccessNotCanStart,
    CollectorActiveException,
    CollectorBkDataNameDuplicateException,
    CollectorConfigDataIdNotExistException,
    CollectorConfigNameDuplicateException,
    CollectorConfigNameENDuplicateException,
    CollectorConfigNotExistException,
    CollectorResultTableIDDuplicateException,
    PublicESClusterNotExistException,
    RegexInvalidException,
    RegexMatchException,
    ResultTableNotExistException,
    StorageSnapshotChanged,
    SubscriptionInfoNotFoundException,
    CollectorIdNotExistException,
)
from apps.log_databus.handlers.collector_scenario import CollectorScenario
from apps.log_databus.handlers.collector_scenario.custom_define import get_custom
from apps.log_databus.handlers.etl_storage import EtlStorage
from apps.log_databus.handlers.itsm import CollectorWriteRecovery, ItsmHandler, collector_write_transaction
from apps.log_databus.handlers.namespace_display import (
    NAMESPACE_DATA_SOURCE_ALIAS_MAX_LENGTH,
    build_namespace_description,
)
from apps.log_databus.handlers.storage import StorageHandler
from apps.log_databus.nodeman_v3.mode import resolve_nodeman_v3_collector_ids, should_use_nodeman_v3
from apps.log_databus.models import (
    ArchiveConfig,
    CleanStash,
    CollectorConfig,
    CollectorPlugin,
    CollectorStartRecovery,
    ContainerCollectorConfig,
    DataLinkConfig,
)
from apps.log_databus.tasks.bkdata import async_create_bkdata_data_id
from apps.log_databus.utils.storage_config import get_storage_retention
from apps.log_measure.events import NOTIFY_EVENT
from apps.log_search.constants import (
    CollectorScenarioEnum,
    CustomTypeEnum,
    GlobalCategoriesEnum,
    InnerTag,
    LogAccessTypeEnum,
)
from apps.log_search.handlers.biz import BizHandler
from apps.log_search.handlers.index_group import IndexGroupHandler
from apps.log_search.handlers.index_set import IndexSetHandler
from apps.log_search.models import (
    TAG_TYPE_SCENE,
    IndexSetTag,
    LogIndexSet,
    LogIndexSetData,
    Space,
)
from apps.models import model_to_dict
from apps.utils.cache import caches_ten_minute
from apps.utils.custom_report import BK_CUSTOM_REPORT, CONFIG_OTLP_FIELD
from apps.utils.db import array_chunk
from apps.utils.function import map_if
from apps.utils.local import get_local_param, get_request_username, get_request_tenant_id
from apps.utils.log import logger
from apps.utils.thread import MultiExecuteFunc
from apps.utils.time_handler import format_user_time_zone
from bkm_space.utils import bk_biz_id_to_space_uid

COLLECTOR_RE = re.compile(r".*\d{6,8}$")


def serialize_collector_update(method=None, *, lock_initial=False):
    """首次建表、自定义上报和手动清洗与启停、对账共用采集项锁。"""
    if method is None:
        return partial(serialize_collector_update, lock_initial=lock_initial)

    @wraps(method)
    def locked(self, *args, require_unbound_template=False, **kwargs):
        initial_write = lock_initial and not self.data.table_id
        assessment_sn = getattr(self, "assessment_ticket_sn", None) if lock_initial else None
        if assessment_sn:
            self.assessment_ticket_sn = None
        if (
            not initial_write
            and not assessment_sn
            and not require_unbound_template
            and getattr(self.data, "collector_scenario_id", None) != CollectorScenarioEnum.CUSTOM.value
        ):
            return method(self, *args, **kwargs)

        # custom_update / patch_update 嵌套调用清洗写入，只有外层负责恢复和投递。
        outer_recovery = getattr(self, "write_recovery", None)
        with transaction.atomic() if outer_recovery else collector_write_transaction() as recovery:
            try:
                self.data = CollectorConfig.objects.select_for_update().get(pk=self.data.pk, is_deleted=False)
            except CollectorConfig.DoesNotExist:
                raise CollectorConfigNotExistException()
            if assessment_sn and (self.data.itsm_ticket_sn != assessment_sn or not self.data.itsm_has_success()):
                raise ValidationError(_("评估工单已变更，请刷新后重试"))
            if initial_write and not self.data.is_active:
                raise CollectorActiveException()
            bound_custom = (
                self.data.collector_scenario_id == CollectorScenarioEnum.CUSTOM.value
                and self.data.etl_processor == ETLProcessorChoices.TRANSFER.value
                and self.data.table_id
            )
            if bound_custom and (not outer_recovery or outer_recovery.ticket_sn):
                from apps.log_databus.handlers.etl.transfer import TransferEtlHandler

                # 必须早于模板校验、清洗详情读取和未传字段的合并。
                self.data = TransferEtlHandler.reconcile_before_custom_write(
                    self.data, prepare_v4=kwargs.get("prepare_v4", False)
                )
            self.storage_cluster_type = self.data.storage_cluster_type
            if require_unbound_template and (
                self.data.clean_template_id is not None or kwargs.get("clean_template_id") is not None
            ):
                raise ValidationError(
                    {"clean_template_id": _("采集项已关联清洗模板，请重新读取后修改模板或解除关联。")}
                )
            if outer_recovery:
                return method(self, *args, **kwargs)
            if assessment_sn and not self.data.table_id:
                recovery.ticket_sn = assessment_sn
            self.write_recovery = recovery
            try:
                if not bound_custom:
                    return method(self, *args, **kwargs)
                # 在保存点内执行本次更新。回滚后仍持有采集项锁，下一次更新一定能看到恢复记录。
                with transaction.atomic():
                    return method(self, *args, **kwargs)
            except StorageSnapshotChanged as err:
                # 保留已完成的对账，让调用方重新读取、校验最新配置。此次更新尚未发起写入。
                dispatch = None
                failure = err
            except Exception as err:
                if recovery.custom_state is None:
                    raise
                try:
                    pending = CollectorStartRecovery.pending(
                        self.data.pk, CollectorStartRecovery.TABLE, recovery.custom_state
                    )
                except Exception:
                    # 持久化异常时由外层退出事务后重试，保留原始写入错误。
                    raise err
                dispatch = recovery.enqueue
                failure = err
            finally:
                self.write_recovery = None
        if dispatch:
            dispatch(failure, pending=pending)
        raise failure

    return locked


class CollectorHandler:
    data: CollectorConfig
    write_recovery: CollectorWriteRecovery | None = None

    def __init__(self, collector_config_id=None, data=None):
        self.collector_config_id = collector_config_id
        self.data = data if data else None
        self.storage_cluster_type = data.storage_cluster_type if data else STORAGE_CLUSTER_TYPE

        if collector_config_id and not data:
            try:
                self.data = CollectorConfig.objects.get(collector_config_id=self.collector_config_id)
                self.storage_cluster_type = self.data.storage_cluster_type
            except CollectorConfig.DoesNotExist:
                raise CollectorConfigNotExistException()

    @classmethod
    def get_instance(cls, collector_config_id=None, env=None):
        if env and not collector_config_id:
            if env == Environment.CONTAINER:
                collector_handler = import_string("apps.log_databus.handlers.collector.K8sCollectorHandler")
                return collector_handler()
            else:
                collector_handler = import_string("apps.log_databus.handlers.collector.HostCollectorHandler")
                return collector_handler()

        if collector_config_id:
            try:
                data = CollectorConfig.objects.get(collector_config_id=collector_config_id)
            except CollectorConfig.DoesNotExist:
                raise CollectorConfigNotExistException()

            if data.is_container_environment:
                collector_handler = import_string("apps.log_databus.handlers.collector.K8sCollectorHandler")
                return collector_handler(collector_config_id, data)
            else:
                collector_handler = import_string("apps.log_databus.handlers.collector.HostCollectorHandler")
                return collector_handler(collector_config_id, data)
        else:
            raise CollectorIdNotExistException()

    def _multi_info_get(self, use_request=True):
        """
        并发查询所需的配置
        @param use_request:
        @return:
        """
        multi_execute_func = MultiExecuteFunc()
        if self.data.bk_data_id:
            multi_execute_func.append(
                "data_id_config",
                TransferApi.get_data_id,
                params={"bk_data_id": self.data.bk_data_id},
                use_request=use_request,
            )
        if self.data.table_id:
            multi_execute_func.append(
                "result_table_config",
                TransferApi.get_result_table,
                params={"table_id": self.data.table_id},
                use_request=use_request,
            )
            multi_execute_func.append(
                "result_table_storage",
                TransferApi.get_result_table_storage,
                params={"result_table_list": self.data.table_id, "storage_type": self.storage_cluster_type},
                use_request=use_request,
            )
        if self.data.subscription_id:
            multi_execute_func.append(
                "subscription_config",
                BKNodeApi.get_subscription_info,
                params={"subscription_id_list": [self.data.subscription_id], "bk_biz_id": self.data.bk_biz_id},
                use_request=use_request,
            )
        return multi_execute_func.run()

    def set_itsm_info(self, collector_config, context):  # noqa
        """
        set_itsm_info
        @param collector_config:
        @param context:
        @return:
        """
        itsm_info = ItsmHandler().collect_itsm_status(collect_config_id=collector_config["collector_config_id"])
        collector_config.update(
            {
                "iframe_ticket_url": itsm_info["iframe_ticket_url"],
                "ticket_url": itsm_info["ticket_url"],
                "itsm_ticket_status": itsm_info["collect_itsm_status"],
                "itsm_ticket_status_display": itsm_info["collect_itsm_status_display"],
            }
        )
        return collector_config

    def set_default_field(self, collector_config, context):  # noqa
        """
        set_default_field
        @param collector_config:
        @param context:
        @return:
        """
        collector_config.update(
            {
                "collector_scenario_name": self.data.get_collector_scenario_id_display(),
                "bk_data_name": self.data.bk_data_name,
                "storage_cluster_id": None,
                "retention": None,
                "etl_params": {},
                "fields": [],
            }
        )
        return collector_config

    def set_split_rule(self, collector_config, context):  # noqa
        """
        set_split_rule
        @param collector_config:
        @param context:
        @return:
        """
        collector_config["index_split_rule"] = "--"
        if self.data.table_id and collector_config["storage_shards_size"]:
            slice_size = collector_config["storage_shards_nums"] * collector_config["storage_shards_size"]
            collector_config["index_split_rule"] = _("ES索引主分片大小达到{}G后分裂").format(slice_size)
        return collector_config

    def set_target(self, collector_config: dict, context):  # noqa
        """
        set_target
        @param collector_config:
        @param context:
        @return:
        """
        if collector_config["target_node_type"] == "INSTANCE":
            collector_config["target"] = collector_config.get("target_nodes", [])
            return collector_config
        nodes = collector_config.get("target_nodes", [])
        bk_module_inst_ids = self._get_ids("module", nodes)
        bk_set_inst_ids = self._get_ids("set", nodes)
        collector_config["target"] = []
        biz_handler = BizHandler(bk_biz_id=collector_config["bk_biz_id"])
        result_module = biz_handler.get_modules_info(bk_module_inst_ids)
        result_set = biz_handler.get_sets_info(bk_set_inst_ids)
        collector_config["target"].extend(result_module)
        collector_config["target"].extend(result_set)
        return collector_config

    def set_categorie_name(self, collector_config, context):
        """
        set_target
        @param collector_config:
        @param context:
        @return:
        """
        collector_config["category_name"] = GlobalCategoriesEnum.get_display(collector_config["category_id"])
        collector_config["custom_name"] = CustomTypeEnum.get_choice_label(collector_config["custom_type"])
        return collector_config

    def complement_metadata_info(self, collector_config, context):
        """
        补全保存在metadata 结果表中的配置
        @param collector_config:
        @param context:
        @return:
        """
        result = context
        if not self.data.table_id:
            collector_config.update(
                {"table_id_prefix": self._build_bk_table_id(self.data.bk_biz_id, ""), "table_id": ""}
            )
            return collector_config
        table_id_prefix, table_id = self.data.table_id.split(".")
        collector_config.update({"table_id_prefix": table_id_prefix + "_", "table_id": table_id})

        if "result_table_config" in result and "result_table_storage" in result:
            result_table_storage = result["result_table_storage"] or {}
            if self.data.table_id not in result_table_storage:
                # 若 metadata 已切换默认存储类型而本地 storage_cluster_type 尚未同步，按结果表实际存储类型兜底查询
                actual_storage_type = (result["result_table_config"] or {}).get("default_storage")
                if actual_storage_type and actual_storage_type != self.storage_cluster_type:
                    try:
                        fallback_storage = TransferApi.get_result_table_storage(
                            params={"result_table_list": self.data.table_id, "storage_type": actual_storage_type}
                        )
                        if isinstance(fallback_storage, dict) and self.data.table_id in fallback_storage:
                            result_table_storage = fallback_storage
                            collector_config["storage_cluster_type"] = actual_storage_type
                    except Exception as err:  # pylint: disable=broad-except
                        logger.warning(
                            "[databus retrieve] fallback get_result_table_storage failed, table_id=%s, storage_type=%s, error=%s",
                            self.data.table_id,
                            actual_storage_type,
                            err,
                        )
            if self.data.table_id in result_table_storage:
                self.data.etl_config = EtlStorage.get_etl_config(
                    result["result_table_config"], default=self.data.etl_config
                )
                etl_storage = EtlStorage.get_instance(etl_config=self.data.etl_config)
                collector_config.update(
                    etl_storage.parse_result_table_config(
                        result_table_config=result["result_table_config"],
                        result_table_storage=result_table_storage[self.data.table_id],
                        fields_dict=self.get_fields_dict(self.data.collector_config_id),
                    )
                )
                # 补充es集群端口号 、es集群域名
                storage_cluster_id = collector_config.get("storage_cluster_id", "")
                cluster_config = IndexSetHandler.get_cluster_map().get(storage_cluster_id, {})
                collector_config.update(
                    {
                        "storage_cluster_port": cluster_config.get("cluster_port", ""),
                        "storage_cluster_domain_name": cluster_config.get("cluster_domain_name", ""),
                    }
                )
            return collector_config
        return collector_config

    def complement_nodeman_info(self, collector_config, context):
        """
        补全保存在节点管理的订阅配置
        @param collector_config:
        @param context:
        @return:
        """
        result = context
        if should_use_nodeman_v3(self.data):
            # V3 没有订阅对象，详情回显的事实源就是 CollectorConfig.params 本身。
            # 这里显式返回而不是靠「subscription_id 恰好为空」兜住：后者是隐式依赖，
            # 一旦有人给 V3 模式回填了 subscription_id，就会去调 get_subscription_info 并报错。
            #
            # 注意两侧口径并不完全相同：V2 走 collector_scenario.parse_steps 从订阅步骤反解，
            # 会做一轮归一化；V3 直接用库里的 params。字段差异需要在 BKL-5 联调时按六种场景对齐。
            return collector_config
        if self.data.subscription_id and "subscription_config" in result:
            if not result["subscription_config"]:
                raise SubscriptionInfoNotFoundException()
            subscription_config = result["subscription_config"][0]
            collector_scenario = CollectorScenario.get_instance(collector_scenario_id=self.data.collector_scenario_id)
            params = collector_scenario.parse_steps(subscription_config["steps"])
            collector_config.update({"params": params})
            data_encoding = params.get("encoding")
            if data_encoding:
                # 将对应data_encoding 转换成大写供前端
                collector_config.update({"data_encoding": data_encoding.upper()})
        return collector_config

    def fields_is_empty(self, collector_config, context):  # noqa
        """
        如果数据未入库，则fields为空，直接使用默认标准字段返回
        @param collector_config:
        @param context:
        @return:
        """
        if not collector_config["fields"]:
            etl_storage = EtlStorage.get_instance(EtlConfig.BK_LOG_TEXT)
            collector_scenario = CollectorScenario.get_instance(collector_scenario_id=self.data.collector_scenario_id)
            built_in_config = collector_scenario.get_built_in_config()
            result_table_config = etl_storage.get_result_table_config(
                fields=None, etl_params=None, built_in_config=built_in_config
            )
            etl_config = etl_storage.parse_result_table_config(result_table_config)
            collector_config["fields"] = etl_config.get("fields", [])
        return collector_config

    def deal_time(self, collector_config, context):  # noqa
        """
        对 collector_config进行时区转换
        @param collector_config:
        @param context:
        @return:
        """
        time_zone = get_local_param("time_zone", settings.TIME_ZONE)
        collector_config["updated_at"] = format_user_time_zone(collector_config["updated_at"], time_zone=time_zone)
        collector_config["created_at"] = format_user_time_zone(collector_config["created_at"], time_zone=time_zone)
        return collector_config

    def add_container_configs(self, collector_config, context):
        """
        add_container_configs
        @param collector_config:
        @param context:
        @return:
        """
        if not self.data.is_container_environment:
            return collector_config

        container_configs = []
        for config in ContainerCollectorConfig.objects.filter(collector_config_id=self.collector_config_id):
            container_configs.append(model_to_dict(config))

        collector_config["configs"] = container_configs
        return collector_config

    def add_log_access_type(self, collector_config, context):
        """
        补充新版日志接入类型
        @param collector_config:
        @param context:
        @return:
        """
        container_collector_type = ""
        if self.data.is_container_environment:
            container_config = next(iter(collector_config.get("configs", [])), {})
            container_collector_type = container_config.get("collector_type", "")

        collector_config["log_access_type"] = LogAccessTypeEnum.get_log_access_type(
            scenario_id=collector_config.get("scenario_id", ""),
            collector_scenario_id=collector_config.get("collector_scenario_id", ""),
            environment=collector_config.get("environment", ""),
            container_collector_type=container_collector_type,
        )
        return collector_config

    def encode_yaml_config(self, collector_config, context):
        """
        encode_yaml_config
        @param collector_config:
        @param context:
        @return:
        """
        if not collector_config["yaml_config"]:
            return collector_config
        collector_config["yaml_config"] = base64.b64encode(collector_config["yaml_config"].encode("utf-8"))
        return collector_config

    @abc.abstractmethod
    def _pre_start(self):
        raise NotImplementedError

    def _apply_clean_template_before_start(self):
        """重新提交停用期间可能发生变化的模板正式配置。"""
        if not self.data.clean_template_id or not self.data.table_id:
            return

        # 不显式传 clean_template_id，让清洗更新链路按采集项当前关联读取模板最新正式配置。
        # 结果表修改仍由原有异步任务执行，这里只保证任务在采集项启用前完成提交。
        self.create_or_update_clean_config(is_update=True, params={})

    def start(self, **kwargs):
        """
        启动采集配置
        :return: task_id
        """
        with collector_write_transaction() as recovery:
            return self._start(recovery)

    def _start(self, recovery: CollectorWriteRecovery, *, undo_subscription=None):
        # 与停用态 V4 预置串行，并读取预置完成后的 enable_v4。
        self.data = CollectorConfig.objects.select_for_update().get(pk=self.data.pk)
        self._itsm_start_judge()
        was_active = self.data.is_active

        self._apply_clean_template_before_start()

        # 已批准的首次清洗和启用共用事务。失败时仍保持停用，下次启用可重试。
        apply_initial_config = (
            not self.data.is_active
            and not self.data.table_id
            and self.data.etl_processor == ETLProcessorChoices.TRANSFER.value
            and self.data.itsm_has_success()
            and bool(self.data.itsm_ticket_sn)
        )
        self.data.is_active = True
        self.data.save()
        if apply_initial_config:
            ItsmHandler().apply_approved_config(self.data.pk, self.data.itsm_ticket_sn, recovery=recovery)
            self.data.refresh_from_db()

        # 启用采集项
        if self.data.index_set_id:
            index_set_handler = IndexSetHandler(self.data.index_set_id)
            index_set_handler.start()

        # V2 开订阅的响应也可能丢失。仅在原来停用时登记本次尝试打开的订阅。
        if undo_subscription and not was_active and self.data.subscription_id:
            recovery.undo_subscription = partial(undo_subscription, self.data.pk, self.data.subscription_id)
        self._pre_start()

        # 首次清洗新建的结果表已启用。
        if self.data.table_id and not apply_initial_config:
            _, table_id = self.data.table_id.split(".")  # pylint: disable=unused-variable
            etl_storage = EtlStorage.get_instance(self.data.etl_config)
            etl_storage.switch_result_table(collector_config=self.data, is_enable=True)

        # add user_operation_record
        operation_record = {
            "username": get_request_username(),
            "biz_id": self.data.bk_biz_id,
            "record_type": UserOperationTypeEnum.COLLECTOR,
            "record_object_id": self.data.collector_config_id,
            "action": UserOperationActionEnum.START,
            "params": "",
        }
        transaction.on_commit(partial(self._record_start, operation_record))
        return True

    @staticmethod
    def _record_start(operation_record):
        try:
            user_operation_record.delay(operation_record)
        except Exception:
            # 高优队列不可用时直接执行同一条本地审计写入，不让审计故障回滚采集状态。
            try:
                user_operation_record(operation_record)
            except Exception:
                logger.exception(
                    "Failed to record collector start, collector_config_id=%s", operation_record["record_object_id"]
                )

    @abc.abstractmethod
    def _pre_stop(self):
        raise NotImplementedError

    @transaction.atomic
    def stop(self, is_stop_index_set=True, **kwargs):
        """
        停止采集配置
        :return: task_id
        """
        self.data = CollectorConfig.objects.select_for_update().get(pk=self.data.pk)
        self.data.is_active = False
        self.data.save()

        # 停止索引集
        if self.data.index_set_id:
            if is_stop_index_set:
                index_set_handler = IndexSetHandler(self.data.index_set_id)
                index_set_handler.stop()

        self._pre_stop()

        # 存在RT则停止RT
        if self.data.table_id:
            _, table_id = self.data.table_id.split(".")  # pylint: disable=unused-variable
            etl_storage = EtlStorage.get_instance(self.data.etl_config)
            etl_storage.switch_result_table(collector_config=self.data, is_enable=False)
        elif self.data.itsm_ticket_sn:
            # 旧工单建表后本地已回滚。只在本次停用提交后通知远端，失败由定时任务重试。
            for pending in CollectorStartRecovery.objects.filter(
                collector_config_id=self.data.pk,
                bk_tenant_id=get_request_tenant_id() or "",
                action=CollectorStartRecovery.STOPPED_TABLE,
                retry_at__isnull=False,
            ):
                transaction.on_commit(partial(self._stop_unbound_table, pending))

        # add user_operation_record
        operation_record = {
            "username": get_request_username(),
            "biz_id": self.data.bk_biz_id,
            "record_type": UserOperationTypeEnum.COLLECTOR,
            "record_object_id": self.data.collector_config_id,
            "action": UserOperationActionEnum.STOP,
            "params": "",
        }
        user_operation_record.delay(operation_record)
        return True

    @staticmethod
    def _stop_unbound_table(pending):
        from apps.log_databus.handlers.etl.transfer import TransferEtlHandler

        try:
            TransferEtlHandler.stop_superseded_table(pending)
        except Exception:
            logger.exception("Failed to stop unbound result table, recovery_id=%s", pending.pk)

    def retrieve(self, use_request=True):
        """
        获取采集配置
        @param use_request:
        @return:
        """
        context = self._multi_info_get(use_request)
        collector_config = model_to_dict(self.data)
        for process in RETRIEVE_CHAIN:
            collector_config = getattr(self, process, lambda x, y: x)(collector_config, context)
            logger.info(f"[databus retrieve] process => [{process}] collector_config => [{collector_config}]")

        # 添加索引集相关信息
        log_index_set_obj = LogIndexSet.objects.filter(collector_config_id=self.collector_config_id).first()
        if log_index_set_obj:
            collector_config.update(
                {"sort_fields": log_index_set_obj.sort_fields, "target_fields": log_index_set_obj.target_fields}
            )
            parent_index_set_ids = log_index_set_obj.get_parent_index_set_ids()
            collector_config.update({"parent_index_set_ids": parent_index_set_ids})
        return collector_config

    def _check_inherited_storage_days(self, fields, retention, allocation_min_days):
        # 详情读取早于采集项锁。对账后从当前结果表复核，不能用待切换的目标集群查询。
        table_id = self.data.table_id
        if not table_id:
            raise StorageSnapshotChanged()
        tables = TransferApi.get_result_table_storage(
            params={"result_table_list": table_id, "storage_type": self.data.storage_cluster_type}
        )
        storage = (tables.get(table_id) or {}).get("storage_config") or {}
        if "retention" in fields and str(get_storage_retention(storage)) != str(retention):
            raise StorageSnapshotChanged()
        # 未查到分层天数不能当成已关闭。显式提交的 0 不参与继承值校验。
        if "allocation_min_days" in fields and str(storage.get("warm_phase_days")) != str(allocation_min_days):
            raise StorageSnapshotChanged()

    @staticmethod
    @transaction.atomic
    def add_trpc_tag(collector_config_id, *, expected=None, dry_run=False):
        """预览使用普通查询。执行时依次锁定采集项和索引集，重新核对绑定。"""
        collectors = CollectorConfig.objects.all()
        indexes = LogIndexSet.objects.all()
        if not dry_run:
            collectors = collectors.select_for_update()
            indexes = indexes.select_for_update()
        try:
            collector = collectors.get(pk=collector_config_id, is_deleted=False)
        except CollectorConfig.DoesNotExist:
            raise CollectorConfigNotExistException()

        if not collector.is_custom_scenario or not collector.index_set_id:
            raise ValidationError(_("仅支持已关联索引集的自定义上报采集项"))
        if collector.custom_type not in (CustomTypeEnum.LOG.value, CustomTypeEnum.OTLP_LOG.value):
            raise ValidationError(_("仅支持普通日志和 OTLP 日志自定义上报采集项"))
        space_uid = bk_biz_id_to_space_uid(collector.bk_biz_id)
        if not space_uid:
            raise ValidationError(_("采集项所属空间不存在"))
        try:
            index = indexes.get(
                pk=collector.index_set_id, collector_config_id=collector.pk, space_uid=space_uid, is_deleted=False
            )
        except LogIndexSet.DoesNotExist:
            raise ValidationError(_("采集项关联的索引集不存在或归属不匹配"))

        if expected is not None:
            # 迁移清单来自 APM，需额外校验数据源和启用状态。
            if collector.custom_type != CustomTypeEnum.OTLP_LOG.value or expected != (
                collector.bk_biz_id,
                index.pk,
                collector.bk_data_id,
            ):
                raise ValidationError(_("APM 数据源与采集项不匹配"))
            if not collector.is_active or not index.is_active:
                return {"index_set_id": index.pk, "skipped": "inactive"}
        if dry_run:
            return {"index_set_id": index.pk, "would_add": index.append_report_tag("trpc", dry_run=True)}

        added = index.append_report_tag("trpc")
        return {"index_set_id": index.pk, "added": added}

    @serialize_collector_update
    def custom_update(
        self,
        collector_config_name=None,
        category_id=None,
        description=None,
        etl_config=None,
        etl_params=None,
        fields=None,
        storage_cluster_id=None,
        storage_cluster_type=STORAGE_CLUSTER_TYPE,
        retention=7,
        allocation_min_days=0,
        storage_replies=1,
        es_shards=settings.ES_SHARDS,
        is_display=True,
        sort_fields=None,
        target_fields=None,
        parent_index_set_ids=None,
        parent_index_set_names=None,
        is_platform_index=None,
        platform_index_visibility=None,
        platform_index_filter=None,
        owners=None,
        tags=None,
        preserve_storage_fields=None,
        preserve_base_fields=None,
    ):
        if preserve_storage_fields and storage_cluster_id:
            if ("es_shards" in preserve_storage_fields and es_shards != self.data.storage_shards_nums) or (
                "storage_replies" in preserve_storage_fields and storage_replies != self.data.storage_replies
            ):
                raise StorageSnapshotChanged()
            if "retention" in preserve_storage_fields or "allocation_min_days" in preserve_storage_fields:
                self._check_inherited_storage_days(preserve_storage_fields, retention, allocation_min_days)

        collector_config_update = {
            "collector_config_name": collector_config_name,
            "category_id": category_id,
            "description": description or collector_config_name,
            "is_display": is_display,
        }

        # 在采集项事务内先校验并更新标签，避免超长标签在远端写入后才触发回滚。
        if tags is not None and self.data.index_set_id:
            LogIndexSet.replace_report_tags(self.data.index_set_id, tags)

        _collector_config_name = self.data.collector_config_name
        bk_data_name = self.build_bk_data_name(
            bk_biz_id=self.data.get_bk_biz_id(), collector_config_name_en=self.data.collector_config_name_en
        )
        if self.data.bk_data_id and self.data.bk_data_name != bk_data_name:
            TransferApi.modify_data_id({"data_id": self.data.bk_data_id, "data_name": bk_data_name})
            self.data.bk_data_name = bk_data_name
            logger.info(
                f"[modify_data_name] bk_data_id=>{self.data.bk_data_id}, data_name {self.data.bk_data_name}=>{bk_data_name}"
            )

        # self.data 已在采集项锁内重新读取。跳过缺省字段，避免序列化默认值或名称覆盖最新记录。
        for key, value in collector_config_update.items():
            if not preserve_base_fields or key not in preserve_base_fields:
                setattr(self.data, key, value)
        try:
            self.data.save()
        except IntegrityError:
            logger.warning(f"collector config name duplicate => [{collector_config_name}]")
            raise CollectorConfigNameDuplicateException()

        # collector_config_name更改后更新索引集名称
        if _collector_config_name != self.data.collector_config_name and self.data.index_set_id:
            index_set_name = _("[采集项]") + self.data.collector_config_name
            LogIndexSet.objects.filter(index_set_id=self.data.index_set_id).update(index_set_name=index_set_name)

        # 更新归属索引集
        if self.data.index_set_id:
            parent_index_set_ids = CollectorHandler.obtain_parent_index_set_ids(
                parent_index_set_ids,
                parent_index_set_names,
                bk_biz_id=self.data.bk_biz_id,
                is_update=True,
            )

            IndexSetHandler(self.data.index_set_id).update_parent_index_sets(parent_index_set_ids)

        custom_config = get_custom(self.data.custom_type)

        # 仅初始化索引集时补 OTLP 默认值。已有索引集未传则保留，显式 [] 表示清空。
        if not self.data.index_set_id:
            if target_fields is None and custom_config.default_target_fields:
                target_fields = custom_config.default_target_fields.copy()
            if sort_fields is None and custom_config.default_sort_fields:
                sort_fields = custom_config.default_sort_fields.copy()

        if etl_params and fields:
            # 1. 传递了清洗参数，则优先级最高
            etl_params, etl_config, fields = etl_params, etl_config, fields
        elif self.data.etl_config:
            # 2. 局部更新按锁内核实的当前表解析清洗规则，不回写普通详情缓存里的旧配置。
            if (
                storage_cluster_id
                and self.data.table_id
                and self.data.etl_processor == ETLProcessorChoices.TRANSFER.value
            ):
                table = EtlStorage.read_bound_result_table(self.data)
                self.write_recovery.current_table = table
                etl_config = EtlStorage.get_etl_config(table, default=self.data.etl_config)
                collector_detail = EtlStorage.get_instance(etl_config).parse_result_table_config(
                    copy.deepcopy(table), fields_dict=self.get_fields_dict(self.data.pk)
                )
            else:
                collector_detail = self.retrieve()
                etl_config = collector_detail["etl_config"]
            # need drop built in field
            collector_detail["fields"] = map_if(
                collector_detail["fields"], if_func=lambda field: not field["is_built_in"]
            )
            etl_params = collector_detail["etl_params"]
            fields = collector_detail["fields"]
        else:
            # 3. 默认清洗规则，根据自定义类型来
            etl_params = custom_config.etl_params
            etl_config = custom_config.etl_config
            fields = custom_config.fields

        # 仅在传入集群ID时更新
        if storage_cluster_id:
            from apps.log_databus.handlers.etl import EtlHandler

            etl_handler = EtlHandler.get_instance(self.data.collector_config_id)
            # 优先使用collector_config的table_id，如果存在则提取表名部分
            if self.data.table_id:
                # table_id格式为: prefix.table_name，需要提取表名部分
                table_id_name = self.data.table_id.split(".")[-1]
            else:
                # 如果table_id不存在，则使用collector_config_name_en作为后备
                table_id_name = self.data.collector_config_name_en
            etl_params = {
                "table_id": table_id_name,
                "storage_cluster_id": storage_cluster_id,
                "storage_cluster_type": storage_cluster_type,
                "retention": retention,
                "es_shards": es_shards,
                "allocation_min_days": allocation_min_days,
                "storage_replies": storage_replies,
                "etl_params": etl_params,
                "etl_config": etl_config,
                "fields": fields,
                "sort_fields": sort_fields,
                "target_fields": target_fields,
                "labels": self.build_scene_labels(),
                "is_platform_index": is_platform_index,
                "platform_index_visibility": platform_index_visibility,
                "platform_index_filter": platform_index_filter,
            }
            if self.data.etl_processor == ETLProcessorChoices.TRANSFER.value:
                etl_handler.write_recovery = self.write_recovery
                result = etl_handler.update_or_create(**etl_params, sync_scene_tags=True)
                # 首次清洗由 ETL 创建并绑定索引集，当前采集项实例仍保留旧 ID。
                if not self.data.index_set_id:
                    self.data.index_set_id = result["index_set_id"]
                    if tags:
                        LogIndexSet.replace_report_tags(self.data.index_set_id, tags)
            else:
                etl_handler.update_or_create(**etl_params)
                self._sync_scene_tags_to_index_set(etl_params["labels"])

        self._authorization_owners(self.data, owners)

        custom_config.after_hook(self.data)

        # add user_operation_record
        operation_record = {
            "username": get_request_username(),
            "biz_id": self.data.bk_biz_id,
            "record_type": UserOperationTypeEnum.COLLECTOR,
            "record_object_id": self.data.collector_config_id,
            "action": UserOperationActionEnum.UPDATE,
            "params": model_to_dict(self.data, exclude=["deleted_at", "created_at", "updated_at"]),
        }

        def enqueue_audit():
            try:
                user_operation_record.delay(operation_record)
            except Exception:
                logger.exception(
                    "[custom_update] enqueue user_operation_record failed, collector_config_id=%s",
                    operation_record["record_object_id"],
                )

        transaction.on_commit(enqueue_audit)

    @abc.abstractmethod
    def _pre_destroy(self):
        raise NotImplementedError

    @transaction.atomic
    def destroy(self, **kwargs):
        """
        删除采集配置
        :return: task_id
        """
        # V2/容器链路保持原有语义：停止与后续删除仍在同一个外层事务中。
        self.stop()
        return self._destroy_after_stop(**kwargs)

    @transaction.atomic
    def _destroy_after_stop(self, *, skip_pre_destroy: bool = False, **kwargs):
        """完成已停止采集项的本地删除；供需要先提交停止期望态的 V3 链路复用。"""
        # 1. 重新命名采集项名称
        collector_config_name = (
            self.data.collector_config_name + "_delete_" + datetime.datetime.now().strftime("%Y%m%d%H%M%S")
        )

        # 2. 区分物理机和容器。V3 已由 stop() 完成远端清理，跳过等价的 destroy() 重放。
        if not skip_pre_destroy:
            self._pre_destroy()

        # 3. 删除索引集
        if self.data.index_set_id:
            index_set_handler = IndexSetHandler(index_set_id=self.data.index_set_id)
            index_set_handler.delete(self.data.collector_config_name)

        # 4. 删除CollectorConfig记录
        self.data.collector_config_name = collector_config_name
        self.data.save()
        self.data.delete()

        # 5. 删除META采集项：直接重命名采集项名称
        collector_scenario = CollectorScenario.get_instance(collector_scenario_id=self.data.collector_scenario_id)
        if self.data.bk_data_id:
            collector_scenario.delete_data_id(self.data.bk_data_id, collector_config_name)

        # 6. 如果存在归档使用了当前采集项, 则删除归档
        qs = ArchiveConfig.objects.filter(
            instance_id=self.data.collector_config_id, instance_type=ArchiveInstanceType.COLLECTOR_CONFIG.value
        )
        if qs.exists():
            qs.delete()

        # add user_operation_record
        operation_record = {
            "username": get_request_username(),
            "biz_id": self.data.bk_biz_id,
            "record_type": UserOperationTypeEnum.COLLECTOR,
            "record_object_id": self.data.collector_config_id,
            "action": UserOperationActionEnum.DESTROY,
            "params": "",
        }
        user_operation_record.delay(operation_record)

        return True

    @abc.abstractmethod
    def get_task_status(self, id_list, read_only=False):
        raise NotImplementedError

    @abc.abstractmethod
    def retry_instances(self, instance_id_list):
        raise NotImplementedError

    @abc.abstractmethod
    def get_subscription_status(self, include_plugin_status=True):
        raise NotImplementedError

    @staticmethod
    def get_fields_dict(collector_config_id: int):
        """
        获取字段的自定义分词和是否大小写信息
        """
        fields_dict = {}
        clean_stash = CleanStash.objects.filter(collector_config_id=collector_config_id).first()
        if not clean_stash:
            return fields_dict
        etl_params = clean_stash.etl_params or {}
        fields_dict = {
            "log": {
                "is_case_sensitive": etl_params.get("original_text_is_case_sensitive", False),
                "tokenize_on_chars": etl_params.get("original_text_tokenize_on_chars", ""),
            }
        }
        etl_fields = clean_stash.etl_fields or []
        for etl_field in etl_fields:
            fields_dict.update(
                {
                    etl_field["field_name"]: {
                        "is_case_sensitive": etl_field.get("is_case_sensitive", False),
                        "tokenize_on_chars": etl_field.get("tokenize_on_chars", ""),
                    }
                }
            )
        return fields_dict

    def get_report_token(self):
        """
        获取上报Token
        """
        data = {"bk_data_token": ""}
        if self.data.custom_type == CustomTypeEnum.OTLP_LOG.value and self.data.log_group_id:
            log_group = TransferApi.get_log_group({"log_group_id": self.data.log_group_id})
            data["bk_data_token"] = log_group.get("bk_data_token", "")
        return data

    @staticmethod
    def get_report_host():
        """
        获取上报Host
        """

        data = {}
        bk_custom_report = FeatureToggleObject.toggle(BK_CUSTOM_REPORT)
        if bk_custom_report:
            data = bk_custom_report.feature_config.get(CONFIG_OTLP_FIELD, {})
        return data

    @staticmethod
    def _get_ids(node_type: str, nodes: list):
        return [node["bk_inst_id"] for node in nodes if node["bk_obj_id"] == node_type]

    @staticmethod
    @caches_ten_minute(key=CACHE_KEY_CLUSTER_INFO, need_deconstruction_name="result_table_list", need_md5=True)
    def bulk_cluster_infos(result_table_list: list):
        """
        批量获取集群信息，单个失败不影响其他，将单个失败的 result_table 进行重试
        如果分片请求失败，则拆解为单个 result_table 重试
        @param result_table_list:
        @return:
        """

        def get_cluster_info(result_table_str: str, storage_type: str = "elasticsearch"):
            """
            获取集群信息（支持批量查询）
            """
            try:
                return TransferApi.get_result_table_storage(
                    params={"result_table_list": result_table_str, "storage_type": storage_type}
                )
            except Exception as e:
                logger.warning(
                    f"获取集群信息失败(result_tables={result_table_str}, storage_type={storage_type}): {e}",
                    exc_info=True,
                )
                return {}

        def _get_table_id_to_cluster_type_map(result_table_list: list):
            """
            获取结果表 -> 存储集群类型映射字典
            从 CollectorConfig.storage_cluster_type 字段读取，未命中的结果表默认走 ES
            """
            table_id_to_cluster_type = dict(
                CollectorConfig.objects.filter(table_id__in=result_table_list).values_list(
                    "table_id", "storage_cluster_type"
                )
            )
            return {t_id: table_id_to_cluster_type.get(t_id) or STORAGE_CLUSTER_TYPE for t_id in result_table_list}

        cluster_infos = {}

        if not result_table_list:
            return cluster_infos

        unique_tables = list(dict.fromkeys(result_table_list))

        table_id_to_cluster_type_map = _get_table_id_to_cluster_type_map(unique_tables)

        storage_cluster_type_to_table_ids_map = defaultdict(list)

        for t_id in unique_tables:
            storage_cluster_type_to_table_ids_map[table_id_to_cluster_type_map.get(t_id, STORAGE_CLUSTER_TYPE)].append(
                t_id
            )

        chunk_multi_execute_func = MultiExecuteFunc()
        # 记录每个 chunk_str 对应的 table_chunk
        table_chunk_dict: dict[str, list[str]] = {}

        # 不同存储集群类型分开查询
        for storage_cluster_type, current_tables in storage_cluster_type_to_table_ids_map.items():
            # 按分片批量查询
            current_table_chunks: list[list[str]] = array_chunk(current_tables, BULK_CLUSTER_INFOS_LIMIT)

            for table_chunk in current_table_chunks:
                chunk_str = ",".join(table_chunk)
                table_chunk_dict[chunk_str] = table_chunk
                chunk_multi_execute_func.append(
                    chunk_str,
                    get_cluster_info,
                    {"result_table_str": chunk_str, "storage_type": storage_cluster_type},
                    multi_func_params=True,
                )

        chunk_response = chunk_multi_execute_func.run()

        # 记录需要重试的 table_id
        retry_tables = []

        # 处理分片结果
        for chunk_str, response in chunk_response.items():
            table_chunk = table_chunk_dict.get(chunk_str, [])

            if response and isinstance(response, dict):
                cluster_infos.update(response)

                # 检查分片结果是否包含该分片中所有表的集群信息
                for table_id in table_chunk:
                    if table_id not in response:
                        # 如果分片结果中缺少某个表的集群信息, 则该表获取失败, 进行重试
                        retry_tables.append(table_id)
            else:
                # 分片获取失败, 记录该分片中的所有 table_id 进行重试
                retry_tables.extend(table_chunk)

        # 对获取集群信息失败的 table_id 进行重试
        if retry_tables:
            logger.warning(
                f"The chunk query result is incomplete, "
                f"querying {len(retry_tables)} result tables individually: {retry_tables}"
            )

            single_multi_execute_func = MultiExecuteFunc()
            for table_id in retry_tables:
                single_multi_execute_func.append(
                    table_id,
                    get_cluster_info,
                    {
                        "result_table_str": table_id,
                        "storage_type": table_id_to_cluster_type_map.get(table_id, STORAGE_CLUSTER_TYPE),
                    },
                    multi_func_params=True,
                )

            single_response = single_multi_execute_func.run()

            # 处理单独查询结果
            for table_id, response in single_response.items():
                if response and isinstance(response, dict) and response.get(table_id):
                    # 单个重试成功
                    cluster_infos[table_id] = response[table_id]

        # 确保所有 result_table 都有集群信息, 否则设置为默认值
        for table_id in result_table_list:
            cluster_infos.setdefault(
                table_id, {"cluster_config": {"cluster_id": -1, "cluster_name": ""}, "storage_config": {"retention": 0}}
            )

        return cluster_infos

    @classmethod
    def add_cluster_info(cls, data):
        """
        补充集群信息
        @param data:
        @return:
        """
        result_table_list = [_data["table_id"] for _data in data if _data.get("table_id")]

        try:
            cluster_infos = cls.bulk_cluster_infos(result_table_list=result_table_list)
        except ApiError as error:
            logger.exception(f"request cluster info error => [{error}]")
            cluster_infos = {}

        time_zone = get_local_param("time_zone")

        index_set_ids = {item["index_set_id"] for item in data if item.get("index_set_id")}
        active_index_set_ids = set(
            LogIndexSet.origin_objects.filter(index_set_id__in=index_set_ids, is_active=True)
            .order_by()
            .values_list("index_set_id", flat=True)
        )

        abnormal_index_set_ids = set(
            LogIndexSetData.objects.filter(
                index_set_id__in=index_set_ids,
            )
            .exclude(apply_status="normal")
            .values_list("index_set_id", flat=True)
            .distinct()
        )

        for _data in data:
            cluster_info = cluster_infos.get(
                _data["table_id"],
                {"cluster_config": {"cluster_id": -1, "cluster_name": ""}, "storage_config": {"retention": 0}},
            )
            _data["storage_cluster_id"] = cluster_info["cluster_config"]["cluster_id"]
            _data["storage_cluster_name"] = cluster_info["cluster_config"].get("cluster_name", "")
            _data["storage_display_name"] = (
                cluster_info["cluster_config"].get("display_name") or _data["storage_cluster_name"]
            )
            _data["retention"] = get_storage_retention(cluster_info["storage_config"], default=0)
            # table_id
            if _data.get("table_id"):
                table_id_prefix, table_id = _data["table_id"].split(".")
                _data["table_id_prefix"] = table_id_prefix + "_"
                _data["table_id"] = table_id
            # 分类名
            _data["category_name"] = GlobalCategoriesEnum.get_display(_data["category_id"])
            _data["custom_name"] = CustomTypeEnum.get_choice_label(_data["custom_type"])

            # ORM 的时间已带时区，旧接口传入的无时区字符串仍按服务端时区解释。
            for field in ("created_at", "updated_at"):
                value = _data[field]
                if not isinstance(value, datetime.datetime) or value.tzinfo is None:
                    value = arrow.get(value).replace(tzinfo=settings.TIME_ZONE)
                _data[field] = format_user_time_zone(value, time_zone)

            # 是否可以检索
            index_set_id = _data.get("index_set_id")
            _data["is_search"] = index_set_id in active_index_set_ids and index_set_id not in abnormal_index_set_ids

        return data

    @staticmethod
    def load_collector_tag_ids(data: list[dict]):
        """只读取尚未加载的标签，保证采集项的筛选和展示使用同一份标签列表。"""
        missing_ids = {item["index_set_id"] for item in data if "tag_ids" not in item and item.get("index_set_id")}
        if not missing_ids:
            return
        tag_ids_by_index = dict(
            LogIndexSet.origin_objects.filter(index_set_id__in=missing_ids)
            .order_by()
            .values_list("index_set_id", "tag_ids")
        )
        for item in data:
            if "tag_ids" not in item and item.get("index_set_id"):
                item["tag_ids"] = tag_ids_by_index.get(int(item["index_set_id"]), [])

    @classmethod
    def add_tags_info(cls, data):
        """添加标签信息"""
        cls.load_collector_tag_ids(data)
        tag_ids_all = {tag_id for item in data for tag_id in item.get("tag_ids") or []}

        # 查询出所有的tag信息（排除场景化检索路由标签，仅后端使用，不暴露给前端）
        index_set_tag_objs = IndexSetTag.objects.filter(tag_id__in=tag_ids_all).exclude(tag_type=TAG_TYPE_SCENE)
        index_set_tag_mapping = {
            obj.tag_id: {
                "name": InnerTag.get_choice_label(obj.name),
                "color": obj.color,
                "tag_id": obj.tag_id,
            }
            for obj in index_set_tag_objs
        }

        for item in data:
            tag_ids = item.pop("tag_ids", None) or []
            item["tags"] = [index_set_tag_mapping[int(t)] for t in tag_ids if int(t) in index_set_tag_mapping]

        return data

    @classmethod
    def update_or_create_data_id(
        cls, instance: CollectorConfig | CollectorPlugin, etl_processor: str = None, bk_data_id: int = None
    ) -> int:
        """
        创建或更新数据源
        @param instance:
        @param etl_processor:
        @param bk_data_id:
        @return:
        """

        if etl_processor is None:
            etl_processor = instance.etl_processor

        # 创建 Transfer
        if etl_processor == ETLProcessorChoices.TRANSFER.value:
            collector_scenario = CollectorScenario.get_instance(instance.collector_scenario_id)
            bk_data_id = collector_scenario.update_or_create_data_id(
                bk_data_id=instance.bk_data_id,
                data_link_id=instance.data_link_id,
                data_name=cls.build_bk_data_name(instance.get_bk_biz_id(), instance.get_en_name()),
                description=instance.description,
                encoding=META_DATA_ENCODING,
                bk_biz_id=instance.get_bk_biz_id(),
            )
            return bk_data_id

        # 兼容平台账户
        bk_username = getattr(instance, "__platform_username", None) or instance.get_updated_by()

        # 创建 BKBase
        maintainers = {bk_username} if bk_username else {instance.updated_by, instance.created_by}

        if ADMIN_REQUEST_USER in maintainers and len(maintainers) > 1:
            maintainers.discard(ADMIN_REQUEST_USER)

        bkdata_params = {
            "operator": bk_username,
            "bk_username": bk_username,
            "data_scenario": BKDATA_DATA_SCENARIO,
            "data_scenario_id": BKDATA_DATA_SCENARIO_ID,
            "permission": BKDATA_PERMISSION,
            "bk_biz_id": instance.get_bk_biz_id(),
            "description": instance.description,
            "access_raw_data": {
                "tags": BKDATA_TAGS,
                "raw_data_name": instance.get_en_name(),
                "maintainer": ",".join(maintainers),
                "raw_data_alias": instance.get_en_name(),
                "data_source_tags": BKDATA_DATA_SOURCE_TAGS,
                "data_region": BKDATA_DATA_REGION,
                "data_source": BKDATA_DATA_SOURCE,
                "data_encoding": (instance.data_encoding if instance.data_encoding else META_DATA_ENCODING),
                "sensitivity": BKDATA_DATA_SENSITIVITY,
                "description": instance.description,
            },
        }

        if bk_data_id and not instance.bk_data_id:
            bkdata_params["access_raw_data"]["preassigned_data_id"] = bk_data_id

        # 更新
        if instance.bk_data_id:
            bkdata_params["access_raw_data"].update({"preassigned_data_id": instance.bk_data_id})
            bkdata_params.update({"raw_data_id": instance.bk_data_id})
            BkDataAccessApi.deploy_plan_put(bkdata_params)
            return instance.bk_data_id

        # 创建
        result = BkDataAccessApi.deploy_plan_post(bkdata_params)
        return result["raw_data_id"]

    def _pre_check_collector_config_en(self, model_fields: dict, bk_biz_id: int):
        qs = CollectorConfig.objects.filter(
            collector_config_name_en=model_fields["collector_config_name_en"], bk_biz_id=bk_biz_id
        )
        if self.collector_config_id:
            qs = qs.exclude(collector_config_id=self.collector_config_id)
        return qs.exists()

    @staticmethod
    def _authorization_collector(collector_config: CollectorConfig):
        try:
            # 如果是创建，需要做新建授权
            Permission().grant_creator_action(
                resource=ResourceEnum.COLLECTION.create_simple_instance(
                    collector_config.collector_config_id, attribute={"name": collector_config.collector_config_name}
                ),
                creator=collector_config.created_by,
            )
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(
                f"collector_config->({collector_config.collector_config_id}) grant creator action failed, reason: {e}"
            )

    @staticmethod
    def _authorization_owners(collector_config: CollectorConfig, owners: list = None, grant_space_access: bool = True):
        """
        将采集项、索引集及所属业务的访问权限授予指定用户，仅新增授权，不回收历史权限

        :param grant_space_access: 是否一并授予业务访问。幂等命中已存在采集项时传 False，
            该分支只校验业务级新建权限，不校验对目标实例的管理权限，不应再扩大授权范围
        """
        if not owners:
            return

        try:
            permission = Permission()
            permission.grant_creator_action_batch(
                resource=ResourceEnum.COLLECTION.create_simple_instance(
                    collector_config.collector_config_id, attribute={"name": collector_config.collector_config_name}
                ),
                creators=owners,
            )

            # 按采集项反查索引集，避免内存中的 collector_config.index_set_id 尚未刷新
            index_set = LogIndexSet.objects.filter(collector_config_id=collector_config.collector_config_id).first()
            if index_set:
                permission.grant_creator_action_batch(
                    resource=ResourceEnum.INDICES.create_simple_instance(
                        index_set.index_set_id, attribute={"name": index_set.index_set_name}
                    ),
                    creators=owners,
                )

            if not grant_space_access:
                return

            # 创建者授权只绑定实例本身，owner 拿不到业务访问就进不了这个业务，
            # 采集项与索引集权限也就用不上，所以必须补一次空间访问授权
            failed_owners = permission.grant_space_access_batch(collector_config.bk_biz_id, owners)
            if failed_owners:
                logger.warning(
                    f"collector_config->({collector_config.collector_config_id}) grant space access to owners "
                    f"{failed_owners} failed, bk_biz_id: {collector_config.bk_biz_id}, "
                    f"bk_tenant_id: {permission.bk_tenant_id}"
                )
        except Exception as e:  # pylint: disable=broad-except
            logger.warning(
                f"collector_config->({collector_config.collector_config_id}) grant creator action to owners "
                f"{owners} failed, reason: {e}"
            )

    def _itsm_start_judge(self):
        if self.data.is_custom_scenario:
            return
        if self.data.itsm_has_appling() and FeatureToggleObject.switch(name=FEATURE_COLLECTOR_ITSM):
            raise CollectNotSuccessNotCanStart

    @classmethod
    def _get_kafka_broker(cls, broker_url):
        """
        判断是否为内网域名
        """
        if "consul" in broker_url and settings.DEFAULT_KAFKA_HOST:
            return settings.DEFAULT_KAFKA_HOST
        return broker_url

    def _namespace_display_params(self):
        """生成授权数据源的别名和描述。"""
        name = (self.data.collector_config_name or "").strip()
        name_en = (self.data.collector_config_name_en or "").strip()
        alias = name[:NAMESPACE_DATA_SOURCE_ALIAS_MAX_LENGTH]
        params = {}
        if len(alias) >= 2:
            params["alias"] = alias

        prefix = "来源于日志平台，采集项：" if name else "来源于日志平台"
        suffix = f"，采集项 ID：{self.data.collector_config_id}"
        if self.data.index_set_id is not None:
            suffix += f"，索引集 ID：{self.data.index_set_id}"
        params["description"] = build_namespace_description(name, name_en, prefix, suffix)
        return params

    def _namespace_data_id(self):
        if settings.ENABLE_MULTI_TENANT_MODE and (
            Space.get_tenant_id(bk_biz_id=self.data.bk_biz_id, is_need_default=False) != get_request_tenant_id()
        ):
            raise CollectorConfigNotExistException()
        if not self.data.bk_data_id:
            raise CollectorConfigDataIdNotExistException()
        return self.data.bk_data_id

    @staticmethod
    def _user_namespaces(tenant):
        namespaces = BkDataAccessApi.list_namespaces(
            {"tenant": tenant if settings.ENABLE_MULTI_TENANT_MODE else "default"},
            bk_tenant_id=tenant,
        )
        projects = {}
        for entry in namespaces:
            spec = entry["spec"]
            projects[entry["metadata"]["name"]] = {
                "alias": spec.get("alias"),
                "bk_biz_id": spec.get("bk_biz_id", spec.get("bkBizId")),
            }
        return projects

    def list_authorized_namespaces(self):
        data_id = self._namespace_data_id()
        tenant = get_request_tenant_id()
        namespaces = self._user_namespaces(tenant)
        if not namespaces:
            return []
        registered = TransferApi.list_data_source_namespaces({"bk_data_id": data_id}, bk_tenant_id=tenant)
        authorized = {entry["namespace"] for entry in registered}
        return [
            {
                "name": name,
                "alias": spec.get("alias"),
                "bk_biz_id": spec["bk_biz_id"],
                "is_authorized": name in authorized,
            }
            for name, spec in namespaces.items()
        ]

    def authorize_namespace(self, name):
        data_id = self._namespace_data_id()
        tenant = get_request_tenant_id()
        namespaces = self._user_namespaces(tenant)
        if name not in namespaces:
            raise ValidationError(_("目标命名空间不在当前用户的可选项目范围内"))
        params = {"bk_data_id": data_id, "target_namespace": name}
        if namespaces[name]["bk_biz_id"] is not None:
            params["bk_biz_id"] = namespaces[name]["bk_biz_id"]
        params.update(self._namespace_display_params())
        result = TransferApi.apply_data_source(
            params,
            bk_tenant_id=tenant,
            request_cookies=False,
        )
        return {
            "name": result["target_namespace"],
            "bk_data_id": result["bk_data_id"],
            "data_source_name": result["name"],
            "is_authorized": True,
        }

    def tail(self):
        if not self.data.bk_data_id:
            raise CollectorConfigDataIdNotExistException()
        data_result = TransferApi.list_kafka_tail(params={"bk_data_id": self.data.bk_data_id, "namespace": "bklog"})
        return_data = []
        for _message in data_result:
            # 数据预览
            etl_message = copy.deepcopy(_message)
            data_items = etl_message.get("items")
            if data_items:
                etl_message.update(
                    {
                        "data": data_items[0].get("data", ""),
                        "log": data_items[0].get("data", ""),
                        "iterationindex": data_items[0].get("iterationindex", ""),
                        "batch": [_item.get("data", "") for _item in data_items],
                    }
                )
            else:
                etl_message.update({"data": "", "iterationindex": "", "bathc": []})

            return_data.append({"etl": etl_message, "origin": _message})

        return return_data

    @staticmethod
    def _pre_get_subscription_status_by_list(
        collector_obj, container_collector_mapping, return_data, subscription_collector_map, subscription_id_list
    ):
        if collector_obj.is_container_environment:
            collector_handler = import_string("apps.log_databus.handlers.collector.K8sCollectorHandler")
            return_data = collector_handler.get_container_return_data(
                collector_obj, container_collector_mapping, return_data
            )
            return return_data, subscription_id_list, subscription_collector_map

        collector_handler = import_string("apps.log_databus.handlers.collector.HostCollectorHandler")
        return_data, subscription_id_list, subscription_collector_map = collector_handler.get_subscription_dispose(
            collector_obj, return_data, subscription_collector_map, subscription_id_list
        )
        return return_data, subscription_id_list, subscription_collector_map

    @staticmethod
    def _get_subscription_status_by_list_v3(collector_list, container_collector_mapping) -> list:
        """
        V3 下的采集项状态汇总，替代 V2 的 subscription_statistic。

        输出字段与 V2 的 format_subscription_status 保持一致（前端不改），差别只有两处：

        - `subscription_id` 恒为 None：V3 没有订阅对象，任务标识是字符串 trigger_id/workflow_id，
          写不进 IntegerField，也不该硬塞给前端当订阅用
        - 「已生效但旧版」计入 success：它确实在出数，翻红会让用户去重试一个正在正常采集的采集项
        """
        from apps.log_databus.nodeman_v3.status import CollectorStatusReader, summary_to_status

        return_data: list = []
        for collector_obj in collector_list:
            if collector_obj.is_container_environment:
                # 容器采集不在 V3 本期范围（BKL-5 的 Out 明确排除 K8s/BCS），沿用原路径
                collector_handler = import_string("apps.log_databus.handlers.collector.K8sCollectorHandler")
                return_data = collector_handler.get_container_return_data(
                    collector_obj, container_collector_mapping, return_data
                )
                continue

            try:
                summary = CollectorStatusReader(collector_obj).summary()
            except Exception:  # pylint: disable=broad-except
                # 单个采集项查不到状态不能让整个列表页 500，降级成 UNKNOWN
                logger.exception(
                    "get nodeman v3 status failed, collector_config_id: %s", collector_obj.collector_config_id
                )
                return_data.append(
                    {
                        "collector_id": collector_obj.collector_config_id,
                        "subscription_id": None,
                        "status": CollectStatus.UNKNOWN,
                        "status_name": RunStatus.UNKNOWN,
                        "total": 0,
                        "success": 0,
                        "failed": 0,
                        "pending": 0,
                    }
                )
                continue

            return_data.append(
                {
                    "collector_id": collector_obj.collector_config_id,
                    "subscription_id": None,
                    **summary_to_status(summary, collector_obj),
                }
            )
        return return_data

    def get_subscription_status_by_list(
        self,
        collector_id_list: list,
        *,
        no_request: bool = False,
        bk_tenant_id: str | None = None,
        include_is_active: bool = False,
    ) -> list:
        """
        批量获取采集项订阅状态
        :param  [list] collector_id_list: 采集项ID列表
        :param include_is_active: 仅列表筛选时附带当前启停状态，保持原状态接口的返回字段不变。
        :return: [dict]
        """
        return_data = list()
        subscription_id_list = list()
        subscription_collector_map = dict()

        collector_list = CollectorConfig.objects.filter(collector_config_id__in=collector_id_list)

        # 获取主采集项到容器子采集项的映射关系
        container_collector_mapping = defaultdict(list)
        for config in ContainerCollectorConfig.objects.filter(collector_config_id__in=collector_id_list):
            container_collector_mapping[config.collector_config_id].append(config)

        # 灰度期间同一个列表里会混着两类采集项：V3 归属的与存量 V2 的。必须按归属分流后各查各的，
        # 不能按环境模式一刀切 —— 那会让存量 V2 采集项在状态页集体失能（查不到 V3 binding 全变 UNKNOWN）
        v3_collector_ids = resolve_nodeman_v3_collector_ids(collector_list)
        if v3_collector_ids:
            return_data += self._get_subscription_status_by_list_v3(
                [obj for obj in collector_list if obj.collector_config_id in v3_collector_ids],
                container_collector_mapping,
            )
            collector_list = [obj for obj in collector_list if obj.collector_config_id not in v3_collector_ids]
            if not collector_list:
                return self._clean_terminated(return_data, include_is_active=include_is_active)

        for collector_obj in collector_list:
            return_data, subscription_id_list, subscription_collector_map = self._pre_get_subscription_status_by_list(
                collector_obj,
                container_collector_mapping,
                return_data,
                subscription_collector_map,
                subscription_id_list,
            )
        status_result = []
        multi_execute_func = MultiExecuteFunc(max_workers=10)
        for subscription_id in subscription_id_list:
            request_params = {"subscription_id_list": [subscription_id], "plugin_name": LogPluginInfo.NAME}
            if no_request:
                request_params["no_request"] = True
                if bk_tenant_id:
                    request_params["bk_tenant_id"] = bk_tenant_id
            multi_execute_func.append(
                result_key=subscription_id,
                func=NodeApi.subscription_statistic,
                params=request_params,
            )

        multi_result = multi_execute_func.run(return_exception=True)
        for key, ret in multi_result.items():
            if isinstance(ret, Exception):
                # 子查询异常
                logger.exception("subscription id(%s),subscription statistic failed：%s", key, ret)
                continue
            status_result.extend(ret)

        # 如果没有订阅ID，则直接返回
        if not subscription_id_list:
            return self._clean_terminated(return_data, include_is_active=include_is_active)

        # 接口查询到的数据进行处理
        subscription_status_data, subscription_id_list = self.format_subscription_status(
            status_result, subscription_id_list, subscription_collector_map
        )
        return_data += subscription_status_data

        # 节点管理接口未查到相应订阅ID数据
        for subscription_id in subscription_id_list:
            collector_key = subscription_collector_map[subscription_id]
            return_data.append(
                {
                    "collector_id": collector_key,
                    "subscription_id": subscription_id,
                    "status": CollectStatus.FAILED,
                    "status_name": RunStatus.FAILED,
                    "total": 0,
                    "success": 0,
                    "failed": 0,
                    "pending": 0,
                }
            )

        # 若采集项已停用，则采集状态修改为“已停用”
        return self._clean_terminated(return_data, include_is_active=include_is_active)

    @staticmethod
    def _clean_terminated(data: list, *, include_is_active: bool = False):
        if not data:
            return data

        # 订阅查询期间可能启停或删除采集项，统一读取仍存在的采集项，避免逐条回查。
        active_by_id = dict(
            CollectorConfig.objects.filter(collector_config_id__in={item["collector_id"] for item in data}).values_list(
                "collector_config_id", "is_active"
            )
        )
        result = []
        for item in data:
            collector_id = item["collector_id"]
            if collector_id not in active_by_id:
                continue
            is_active = active_by_id[collector_id]
            if include_is_active:
                item["is_active"] = is_active
            if not is_active and item["status"] != CollectStatus.RUNNING:
                item["status"] = CollectStatus.TERMINATED
                item["status_name"] = RunStatus.TERMINATED
            result.append(item)
        return result

    @staticmethod
    def format_subscription_status(status_result, subscription_id_list, subscription_collector_map):
        return_data = list()

        for status_obj in status_result:
            total_count = int(status_obj["instances"])
            status_group = {
                status["status"]: int(status["count"]) for status in status_obj["status"] if status["count"]
            }

            # 订阅状态
            group_status_keys = status_group.keys()
            if not status_group:
                status = CollectStatus.UNKNOWN
                status_name = RunStatus.UNKNOWN
            elif CollectStatus.PENDING in group_status_keys or CollectStatus.RUNNING in group_status_keys:
                status = CollectStatus.RUNNING
                status_name = RunStatus.RUNNING
            elif CollectStatus.FAILED in group_status_keys and CollectStatus.SUCCESS in group_status_keys:
                status = CollectStatus.FAILED
                status_name = RunStatus.PARTFAILED
            elif CollectStatus.FAILED in group_status_keys and CollectStatus.SUCCESS not in group_status_keys:
                status = CollectStatus.FAILED
                status_name = RunStatus.FAILED
            elif CollectStatus.TERMINATED in group_status_keys and CollectStatus.SUCCESS not in group_status_keys:
                status = CollectStatus.TERMINATED
                status_name = RunStatus.TERMINATED
            else:
                status = CollectStatus.SUCCESS
                status_name = RunStatus.SUCCESS

            # 各订阅状态实例数量
            pending_count = status_group.get(CollectStatus.PENDING, 0) + status_group.get(CollectStatus.RUNNING, 0)
            failed_count = status_group.get(CollectStatus.FAILED, 0)
            success_count = status_group.get(CollectStatus.SUCCESS, 0)

            subscription_id_list.remove(status_obj["subscription_id"])
            return_data.append(
                {
                    "collector_id": subscription_collector_map[status_obj["subscription_id"]],
                    "subscription_id": status_obj["subscription_id"],
                    "status": status,
                    "status_name": status_name,
                    "total": total_count,
                    "success": success_count,
                    "failed": failed_count,
                    "pending": pending_count,
                }
            )
        return return_data, subscription_id_list

    @staticmethod
    def regex_debug(data):
        """
        行首正则调试，返回匹配行数
        """
        lines = data["log_sample"].split("\n")
        match_lines = 0
        for line in lines:
            try:
                if re.search(data["multiline_pattern"], line):
                    match_lines += 1
            except re.error as e:
                raise RegexInvalidException(RegexInvalidException.MESSAGE.format(error=e))
        if not match_lines:
            raise RegexMatchException
        data.update({"match_lines": match_lines})
        return data

    def indices_info(self):
        result_table_id = self.data.table_id
        if not result_table_id:
            raise CollectNotSuccess
        return StorageHandler.get_result_table_indices(result_table_id)

    def get_clean_stash(self):
        clean_stash = CleanStash.objects.filter(collector_config_id=self.collector_config_id).first()
        if not clean_stash:
            return None
        config = model_to_dict(clean_stash)
        # 给未配置自定义分词符和大小写敏感的清洗配置添加默认值
        etl_params = config.get("etl_params", {})
        etl_params.setdefault("original_text_is_case_sensitive", False)
        etl_params.setdefault("original_text_tokenize_on_chars", "")
        config["etl_params"] = etl_params

        etl_fields = config.get("etl_fields", [])
        for etl_field in etl_fields:
            etl_field.setdefault("is_case_sensitive", False)
            etl_field.setdefault("tokenize_on_chars", "")
        config["etl_fields"] = etl_fields
        return config

    def create_clean_stash(self, params: dict):
        model_fields = {
            "clean_template_id": params.get("clean_template_id"),
            "clean_type": params["clean_type"],
            "etl_params": params["etl_params"],
            "etl_fields": params["etl_fields"],
            "collector_config_id": int(self.collector_config_id),
            "bk_biz_id": params["bk_biz_id"],
        }
        CleanStash.objects.filter(collector_config_id=self.collector_config_id).delete()
        logger.info(f"delete clean stash {self.collector_config_id}")
        return model_to_dict(CleanStash.objects.create(**model_fields))

    @staticmethod
    def list_collector(bk_biz_id):
        return [
            {
                "collector_config_id": collector.collector_config_id,
                "collector_config_name": collector.collector_config_name,
            }
            for collector in CollectorConfig.objects.filter(bk_biz_id=bk_biz_id)
        ]

    @classmethod
    def create_custom_log_group(cls, collector: CollectorConfig):
        resp = TransferApi.create_log_group(
            {
                "bk_data_id": collector.bk_data_id,
                "bk_biz_id": collector.get_bk_biz_id(),
                "log_group_name": collector.collector_config_name_en,
                "label": collector.category_id,
                "operator": collector.created_by,
            }
        )
        collector.log_group_id = resp["log_group_id"]
        collector.save(update_fields=["log_group_id"])

        return resp

    def custom_create(
        self,
        bk_biz_id=None,
        collector_config_name=None,
        collector_config_name_en=None,
        data_link_id=None,
        custom_type=None,
        category_id=None,
        description=None,
        etl_config=None,
        etl_params=None,
        fields=None,
        storage_cluster_id=None,
        auto_select_storage_cluster=False,
        storage_cluster_type=STORAGE_CLUSTER_TYPE,
        retention=7,
        allocation_min_days=0,
        storage_replies=1,
        es_shards=settings.ES_SHARDS,
        bk_app_code=settings.APP_CODE,
        bkdata_biz_id=None,
        is_display=True,
        sort_fields=None,
        target_fields=None,
        collector_scenario_id=CollectorScenarioEnum.CUSTOM.value,
        parent_index_set_ids=None,
        parent_index_set_names=None,
        is_platform_index=None,
        platform_index_visibility=None,
        platform_index_filter=None,
        ignore_exists=False,
        owners=None,
        tags=None,
    ):
        data_link_id = self.get_data_link_id(bk_biz_id=bk_biz_id, data_link_id=int(data_link_id or 0))
        collector_config_params = {
            "bk_biz_id": bk_biz_id,
            "collector_config_name": collector_config_name,
            "collector_config_name_en": collector_config_name_en,
            "collector_scenario_id": collector_scenario_id,
            "custom_type": custom_type,
            "category_id": category_id,
            "description": description or collector_config_name,
            "data_link_id": data_link_id,
            "bk_app_code": bk_app_code,
            "bkdata_biz_id": bkdata_biz_id,
            "is_display": is_display,
        }
        bkdata_biz_id = bkdata_biz_id or bk_biz_id
        # 判断是否已存在同英文名collector
        if self._pre_check_collector_config_en(model_fields=collector_config_params, bk_biz_id=bkdata_biz_id):
            if ignore_exists:
                existing = CollectorConfig.objects.get(
                    collector_config_name_en=collector_config_name_en, bk_biz_id=bkdata_biz_id
                )
                # 幂等创建同样要保证 owners 拿到采集项与索引集权限。
                # 但这个分支只校验了业务级新建权限，没有校验调用方对 existing 的管理权限，
                # 在实例级校验收口前不能再往外授业务访问（见 TAPD #1010158081138359778）。
                self._authorization_owners(existing, owners, grant_space_access=False)
                return {
                    "collector_config_id": existing.collector_config_id,
                    "index_set_id": existing.index_set_id,
                    "bk_data_id": existing.bk_data_id,
                    "created": False,
                }
            logger.error(f"collector_config_name_en {collector_config_name_en} already exists")
            raise CollectorConfigNameENDuplicateException(
                CollectorConfigNameENDuplicateException.MESSAGE.format(
                    collector_config_name_en=collector_config_name_en
                )
            )

        # 仅 MCP 等明确请求自动选择的调用使用 Fast Create 的公共集群策略；
        # 保留既有 custom_create 未传集群时不创建清洗配置的行为。
        # 幂等命中已有采集项时无需选择集群。
        if auto_select_storage_cluster and not storage_cluster_id:
            storage_cluster_id = self.get_random_public_cluster_id(bk_biz_id=bk_biz_id)
            if not storage_cluster_id:
                raise PublicESClusterNotExistException()

        # 判断是否已存在同bk_data_name, result_table_id
        bk_data_name = self.build_bk_data_name(
            bk_biz_id=bkdata_biz_id, collector_config_name_en=collector_config_name_en
        )
        result_table_id = self.build_result_table_id(
            bk_biz_id=bkdata_biz_id, collector_config_name_en=collector_config_name_en
        )
        if self._pre_check_bk_data_name(model_fields=collector_config_params, bk_data_name=bk_data_name):
            logger.error(f"bk_data_name {bk_data_name} already exists")
            raise CollectorBkDataNameDuplicateException(
                CollectorBkDataNameDuplicateException.MESSAGE.format(bk_data_name=bk_data_name)
            )
        if self._pre_check_result_table_id(model_fields=collector_config_params, result_table_id=result_table_id):
            logger.error(f"result_table_id {result_table_id} already exists")
            raise CollectorResultTableIDDuplicateException(
                CollectorResultTableIDDuplicateException.MESSAGE.format(result_table_id=result_table_id)
            )

        with transaction.atomic():
            try:
                self.data = CollectorConfig.objects.create(**collector_config_params)
            except IntegrityError:
                logger.warning(f"collector config name duplicate => [{collector_config_name}]")
                raise CollectorConfigNameDuplicateException()

            # 先完成本地打标，失败时事务可整体回滚，避免遗留同名远端 DataID 阻塞重试。
            index_set = self.data.create_index_set()
            if tags:
                LogIndexSet.replace_report_tags(index_set.pk, tags)

            collector_scenario = CollectorScenario.get_instance(CollectorScenarioEnum.CUSTOM.value)
            self.data.bk_data_id = collector_scenario.update_or_create_data_id(
                bk_data_id=self.data.bk_data_id,
                data_link_id=self.data.data_link_id,
                data_name=self.build_bk_data_name(bkdata_biz_id, collector_config_name_en),
                description=collector_config_params["description"],
                encoding=META_DATA_ENCODING,
                bk_biz_id=bkdata_biz_id,
            )
            self.data.save()

            parent_index_set_ids = CollectorHandler.obtain_parent_index_set_ids(
                parent_index_set_ids,
                parent_index_set_names,
                bk_biz_id=bk_biz_id,
                is_update=False,
            )

            if parent_index_set_ids:
                IndexSetHandler(index_set.index_set_id).add_to_parent_index_sets(parent_index_set_ids)

        # add user_operation_record
        operation_record = {
            "username": get_request_username(),
            "biz_id": self.data.bk_biz_id,
            "record_type": UserOperationTypeEnum.COLLECTOR,
            "record_object_id": self.data.collector_config_id,
            "action": UserOperationActionEnum.CREATE,
            "params": model_to_dict(self.data, exclude=["deleted_at", "created_at", "updated_at"]),
        }
        user_operation_record.delay(operation_record)

        self._authorization_collector(self.data)
        # 创建数据平台data_id
        async_create_bkdata_data_id.delay(self.data.collector_config_id)

        custom_config = get_custom(custom_type)

        # otlp 上报自动补充 target_fields、sort_fields 默认值
        if not target_fields and custom_config.default_target_fields:
            target_fields = custom_config.default_target_fields.copy()
        if not sort_fields and custom_config.default_sort_fields:
            sort_fields = custom_config.default_sort_fields.copy()

        # 仅在有集群ID时创建清洗
        if storage_cluster_id:
            from apps.log_databus.handlers.etl import EtlHandler

            etl_handler = EtlHandler.get_instance(self.data.collector_config_id)
            params = {
                "table_id": collector_config_name_en,
                "storage_cluster_id": storage_cluster_id,
                "storage_cluster_type": storage_cluster_type,
                "retention": retention,
                "allocation_min_days": allocation_min_days,
                "storage_replies": storage_replies,
                "es_shards": es_shards,
                "etl_params": custom_config.etl_params,
                "etl_config": custom_config.etl_config,
                "fields": custom_config.fields,
                "sort_fields": sort_fields,
                "target_fields": target_fields,
                "labels": self.build_scene_labels(),
                "is_platform_index": is_platform_index,
                "platform_index_visibility": platform_index_visibility,
                "platform_index_filter": platform_index_filter,
            }
            if etl_params and fields:
                params.update({"etl_params": etl_params, "etl_config": etl_config, "fields": fields})
            self.data.index_set_id = etl_handler.update_or_create(**params)["index_set_id"]
            with transaction.atomic():
                if tags and self.data.index_set_id != index_set.pk:
                    LogIndexSet.replace_report_tags(self.data.index_set_id, tags)
                self.data.save(update_fields=["index_set_id"])
            self._sync_scene_tags_to_index_set(params["labels"])

        # 索引集ID在清洗创建后才最终确定，因此在此处再对 owners 授权
        self._authorization_owners(self.data, owners)

        custom_config.after_hook(self.data)

        ret = {
            "collector_config_id": self.data.collector_config_id,
            "index_set_id": self.data.index_set_id,
            "bk_data_id": self.data.bk_data_id,
            "created": True,
        }

        # create custom Log Group
        if custom_type == CustomTypeEnum.OTLP_LOG.value:
            log_group_info = self.create_custom_log_group(self.data)
            ret.update({"bk_data_token": log_group_info.get("bk_data_token")})
        self._send_create_notify(self.data)

        return ret

    def pre_check(self, params: dict):
        data = {"allowed": False, "message": _("该数据名已重复")}
        bk_biz_id = params.get("bk_biz_id")
        collector_config_name_en = params.get("collector_config_name_en")

        if self._pre_check_collector_config_en(params, bk_biz_id):
            return data

        bk_data_name = params.get("bk_data_name") or self.build_bk_data_name(
            bk_biz_id=bk_biz_id, collector_config_name_en=collector_config_name_en
        )
        bk_data = CollectorConfig(bk_data_name=bk_data_name).get_bk_data_by_name()
        if bk_data:
            return data

        result_table_id = params.get("result_table_id") or self.build_result_table_id(
            bk_biz_id=bk_biz_id, collector_config_name_en=collector_config_name_en
        )
        result_table = CollectorConfig(table_id=result_table_id).get_result_table_by_id()
        if result_table:
            return data

        # 如果采集名不以6-8数字结尾, data.allowed返回True, 反之返回False
        if COLLECTOR_RE.match(collector_config_name_en):
            data.update({"allowed": False, "message": _("采集名不能以6-8位数字结尾")})
        else:
            data.update({"allowed": True, "message": ""})
        return data

    def _pre_check_bk_data_name(self, model_fields: dict, bk_data_name: str):
        if not self.collector_config_id:
            return CollectorConfig(bk_data_name=bk_data_name).get_bk_data_by_name()

        if model_fields["collector_config_name_en"] != self.data.collector_config_name_en:
            return CollectorConfig(bk_data_name=bk_data_name).get_bk_data_by_name()

        return None

    def _pre_check_result_table_id(self, model_fields: dict, result_table_id: str):
        if not self.collector_config_id:
            return CollectorConfig(table_id=result_table_id).get_result_table_by_id()

        if model_fields["collector_config_name_en"] != self.data.collector_config_name_en:
            return CollectorConfig(table_id=result_table_id).get_result_table_by_id()

        return None

    @classmethod
    def _generate_label(cls, obj_dict):
        if not obj_dict or not obj_dict["items"]:
            return []
        obj_item, *_ = obj_dict["items"]
        if not obj_item["metadata"]["labels"]:
            return []
        return [
            {"key": label_key, "value": label_valus}
            for label_key, label_valus in obj_item["metadata"]["labels"].items()
        ]

    def build_scene_labels(self) -> dict:
        """Build ResultTable.labels based on collector scenario and environment.

        场景优先级由无模型依赖的共享函数统一维护，在线路径仅负责补充
        ContainerCollectorConfig 中的 stream 信息。
        """
        scene_params = {
            "collector_scenario_id": self.data.collector_scenario_id,
            "custom_type": self.data.custom_type,
            "environment": self.data.environment,
            "is_container_collector": self.data.is_container_collector,
            "bcs_cluster_id": self.data.bcs_cluster_id,
            "bk_app_code": self.data.bk_app_code,
            "table_id": self.data.table_id,
            "collector_config_name_en": self.data.collector_config_name_en,
        }
        labels = build_collector_scene_labels(**scene_params)
        if labels["scene"] != "k8s":
            return labels

        return build_collector_scene_labels(
            **scene_params,
            container_stream=self._detect_container_stream(),
        )

    def _detect_container_stream(self) -> str:
        """Determine stream type (stdout / file) from ContainerCollectorConfig.collector_type."""
        container_configs = ContainerCollectorConfig.objects.filter(
            collector_config_id=self.data.collector_config_id
        ).values_list("collector_type", flat=True)
        return detect_container_stream(container_configs)

    @staticmethod
    @transaction.atomic
    def sync_scene_tags_to_index_set(index_set_id: int | None, labels: dict):
        """
        Persist scene labels as IndexSetTag records and attach them to the
        collector's LogIndexSet.tag_ids so that dimension_values can be
        queried purely from DB.
        """
        if not index_set_id:
            return

        try:
            index_set = LogIndexSet.objects.select_for_update().get(index_set_id=index_set_id)
        except LogIndexSet.DoesNotExist:
            return

        tag_ids = [
            str(IndexSetTag.get_tag_id(name=key, value=value, tag_type=TAG_TYPE_SCENE))
            for key, value in labels.items()
            if value
        ]
        existing = set(str(t) for t in (index_set.tag_ids or []) if t)
        old_scene_tag_ids = set(
            str(tag_id)
            for tag_id in IndexSetTag.objects.filter(tag_id__in=existing, tag_type=TAG_TYPE_SCENE).values_list(
                "tag_id", flat=True
            )
        )
        index_set.tag_ids = list((existing - old_scene_tag_ids) | set(tag_ids))
        index_set.save(update_fields=["tag_ids"])

    def _sync_scene_tags_to_index_set(self, labels: dict):
        self.sync_scene_tags_to_index_set(self.data.index_set_id, labels)

    @staticmethod
    def _get_current_allocation_min_days(result_table: dict) -> int:
        # 部分历史 RT 保留了 warm_phase_days，但当前集群并不支持冷热数据。
        allocation_min_days = result_table["storage_config"].get("warm_phase_days") or 0
        if not allocation_min_days:
            return 0

        storage_cluster_id = result_table["cluster_config"]["cluster_id"]
        cluster_config = StorageHandler(storage_cluster_id).get_cluster_info_by_id().get("cluster_config", {})
        hot_warm_enabled = cluster_config.get("custom_option", {}).get("hot_warm_config", {}).get("is_enabled", False)
        return allocation_min_days if hot_warm_enabled else 0

    def create_or_update_clean_config(self, is_update, params):
        if is_update:
            table_id = self.data.table_id
            # 更新场景，需要把之前的存储设置拿出来，和更新的配置合并一下
            result_table_info = TransferApi.get_result_table_storage(
                {"result_table_list": table_id, "storage_type": self.storage_cluster_type}
            )
            result_table = result_table_info.get(table_id, {})
            if not result_table:
                raise ResultTableNotExistException(ResultTableNotExistException.MESSAGE.format(table_id))

            current_storage_cluster_id = result_table["cluster_config"]["cluster_id"]
            target_storage_cluster_id = params.get("storage_cluster_id", current_storage_cluster_id)
            allocation_min_days = params.get("allocation_min_days", 0)
            if "allocation_min_days" not in params and target_storage_cluster_id == current_storage_cluster_id:
                allocation_min_days = self._get_current_allocation_min_days(result_table)

            default_etl_params = {
                "table_id": table_id.split(".")[-1],
                "es_shards": result_table["storage_config"].get("index_settings", {}).get("number_of_shards", 1),
                "storage_replies": (
                    result_table["storage_config"].get("index_settings", {}).get("number_of_replicas", 0)
                ),
                "storage_cluster_id": result_table["cluster_config"]["cluster_id"],
                "retention": get_storage_retention(result_table["storage_config"], default=0),
                "allocation_min_days": allocation_min_days,
                "etl_config": self.data.etl_config,
            }
            default_etl_params.update(params)
            params = default_etl_params

        params.setdefault("labels", self.build_scene_labels())

        from apps.log_databus.handlers.etl import EtlHandler

        etl_handler = EtlHandler.get_instance(self.data.collector_config_id)
        result = etl_handler.update_or_create(**params)
        self._sync_scene_tags_to_index_set(params["labels"])
        return result

    @classmethod
    def _send_create_notify(cls, collector_config: CollectorConfig):
        try:
            space = Space.objects.get(bk_biz_id=collector_config.bk_biz_id)
            space_uid = space.space_uid
            space_name = space.space_name
        except Space.DoesNotExist:
            space_uid = collector_config.bk_biz_id
            space_name = collector_config.bk_biz_id
        content = _(
            "有新采集项创建，请关注！采集项ID: {}, 采集项名称: {}, 空间ID: {}, 空间名称: {}, 创建者: {}, 来源: {}"
        ).format(
            collector_config.collector_config_id,
            collector_config.collector_config_name,
            space_uid,
            space_name,
            collector_config.created_by,
            collector_config.bk_app_code,
        )

        NOTIFY_EVENT(
            content=content,
            dimensions={
                "space_uid": space_uid,
                "collector_name": collector_config.collector_config_name,
                "collector_id": collector_config.collector_config_id,
                "enable_v4": collector_config.enable_v4,
                "msg_type": "create_collector_config",
            },
        )

    @staticmethod
    def get_data_link_id(bk_biz_id: int, data_link_id: int = 0) -> int:
        """
        获取随机的链路ID
        优先级如下:
        1. 传入的data_link_id
        2. 业务可见的私有链路ID
        3. 公共链路ID
        4. 透传0到监控使用监控的默认链路
        """
        if data_link_id:
            return data_link_id
        # 业务可见的私有链路ID
        data_link_obj = (
            DataLinkConfig.objects.filter(bk_biz_id=bk_biz_id, bk_tenant_id=get_request_tenant_id(), is_active=True)
            .order_by("data_link_id")
            .first()
        )
        if data_link_obj:
            return data_link_obj.data_link_id
        # 公共链路ID
        data_link_obj = (
            DataLinkConfig.objects.filter(bk_biz_id=0, bk_tenant_id=get_request_tenant_id(), is_active=True)
            .order_by("data_link_id")
            .first()
        )
        if data_link_obj:
            return data_link_obj.data_link_id

        return data_link_id

    @staticmethod
    def _build_bk_table_id(bk_biz_id: int, collector_config_name_en: str) -> str:
        """
        根据bk_biz_id和collector_config_name_en构建table_id
        """
        bk_biz_id = int(bk_biz_id)
        if bk_biz_id >= 0:
            bk_table_id = f"{bk_biz_id}_{settings.TABLE_ID_PREFIX}_{collector_config_name_en}"
        else:
            bk_table_id = (
                f"{settings.TABLE_SPACE_PREFIX}_{-bk_biz_id}_{settings.TABLE_ID_PREFIX}_{collector_config_name_en}"
            )
        return bk_table_id

    @staticmethod
    def get_random_public_cluster_id(bk_biz_id: int) -> int:
        from apps.log_databus.handlers.storage import StorageHandler

        # 拥有使用权限的集群列表
        clusters = StorageHandler().get_cluster_groups_filter(bk_biz_id=bk_biz_id)
        for cluster in clusters:
            if cluster.get("storage_cluster_id"):
                return cluster["storage_cluster_id"]

        return 0

    @classmethod
    def build_bk_data_name(cls, bk_biz_id: int, collector_config_name_en: str) -> str:
        """
        根据bk_biz_id和collector_config_name_en构建bk_data_name
        @param bk_biz_id:
        @param collector_config_name_en:
        @return:
        """
        bk_biz_id = int(bk_biz_id)
        if bk_biz_id >= 0:
            bk_data_name = f"{bk_biz_id}_{settings.TABLE_ID_PREFIX}_{collector_config_name_en}"
        else:
            bk_data_name = (
                f"{settings.TABLE_SPACE_PREFIX}_{-bk_biz_id}_{settings.TABLE_ID_PREFIX}_{collector_config_name_en}"
            )
        return bk_data_name

    @classmethod
    def build_result_table_id(cls, bk_biz_id: int, collector_config_name_en: str) -> str:
        """
        根据bk_biz_id和collector_config_name_en构建result_table_id
        @param bk_biz_id:
        @param collector_config_name_en:
        @return:
        """
        bk_biz_id = int(bk_biz_id)
        if bk_biz_id >= 0:
            result_table_id = f"{bk_biz_id}_{settings.TABLE_ID_PREFIX}.{collector_config_name_en}"
        else:
            result_table_id = (
                f"{settings.TABLE_SPACE_PREFIX}_{-bk_biz_id}_{settings.TABLE_ID_PREFIX}.{collector_config_name_en}"
            )
        return result_table_id

    @staticmethod
    def get_or_create_parent_index_set_ids_by_parent_index_set_names(
        parent_index_set_names, bk_biz_id: int | None = None, space_uid: str | None = None
    ) -> list | None:
        if parent_index_set_names is None:
            return None

        if not parent_index_set_names:
            return []

        if not space_uid:
            if bk_biz_id is None:
                return None
            space_uid = bk_biz_id_to_space_uid(bk_biz_id)

        return IndexGroupHandler.get_or_create_index_group_ids_by_index_group_names(
            space_uid=space_uid,
            index_groups_names=parent_index_set_names,
        )

    @staticmethod
    def obtain_parent_index_set_ids(
        parent_index_set_ids,
        parent_index_set_names,
        bk_biz_id: int | None = None,
        space_uid: str | None = None,
        is_update: bool = False,
    ) -> list | None:
        if not is_update:
            if not parent_index_set_ids and parent_index_set_names:
                return CollectorHandler.get_or_create_parent_index_set_ids_by_parent_index_set_names(
                    parent_index_set_names,
                    bk_biz_id=bk_biz_id,
                    space_uid=space_uid,
                )
        else:
            if parent_index_set_ids is None and parent_index_set_names is not None:
                return CollectorHandler.get_or_create_parent_index_set_ids_by_parent_index_set_names(
                    parent_index_set_names,
                    bk_biz_id=bk_biz_id,
                    space_uid=space_uid,
                )
        return parent_index_set_ids
