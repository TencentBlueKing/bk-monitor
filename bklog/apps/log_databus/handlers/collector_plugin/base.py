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

import logging

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils.module_loading import import_string
from django.utils.translation import gettext_lazy as _
from rest_framework.exceptions import PermissionDenied

from apps.api import TransferApi
from apps.constants import UserOperationActionEnum, UserOperationTypeEnum
from apps.decorators import user_operation_record
from apps.log_databus.constants import ETLProcessorChoices
from apps.log_databus.exceptions import (
    CollectorPluginDataIdNotExistException,
    CollectorPluginNameDuplicateException,
    CollectorPluginNotExistException,
)
from apps.log_databus.handlers.collector import CollectorHandler
from apps.log_databus.handlers.collector import HostCollectorHandler
from apps.log_databus.handlers.collector.base import (
    NAMESPACE_DATA_SOURCE_ALIAS_MAX_LENGTH,
    NAMESPACE_DATA_SOURCE_DESCRIPTION_MAX_LENGTH,
)
from apps.log_databus.models import CollectorConfig, CollectorPlugin, DataLinkConfig
from apps.log_search.models import Space
from apps.models import model_to_dict
from apps.utils.local import get_request_username, get_request_tenant_id

logger = logging.getLogger("app")


def get_collector_plugin_handler(etl_processor, collector_plugin_id=None):
    mapping = {
        ETLProcessorChoices.BKBASE.value: "BKBaseCollectorPluginHandler",
    }
    try:
        collector_plugin_handler = import_string(
            f"apps.log_databus.handlers.collector_plugin.{etl_processor}.{mapping.get(etl_processor)}"
        )
        return collector_plugin_handler(collector_plugin_id)
    except ImportError as error:
        raise NotImplementedError(f"CollectorPluginHandler of {etl_processor} not implement, error: {error}")


class CollectorPluginHandler:
    """
    采集插件
    """

    def __init__(self, collector_plugin_id=None):
        """
        初始化
        """
        self.collector_plugin = None
        self.collector_plugin_id = None

        if collector_plugin_id:
            self.collector_plugin_id = collector_plugin_id
            try:
                self.collector_plugin: CollectorPlugin = CollectorPlugin.objects.get(
                    collector_plugin_id=collector_plugin_id
                )
            except CollectorPlugin.DoesNotExist:
                raise CollectorPluginNotExistException()

    def _pre_check_en_name(self, en_name: str) -> None:
        """
        校验英文名称，不能与插件或实例的名字重复
        """

        config_name_duplicate = CollectorConfig.objects.filter(collector_config_name_en=en_name).exists()
        plugin_name_duplicate = CollectorPlugin.objects.filter(collector_plugin_name_en=en_name).exists()
        if config_name_duplicate or plugin_name_duplicate:
            raise CollectorPluginNameDuplicateException()

    def _create_metadata_dataid(self, params: dict) -> None:
        """
        预置操作
        """

        pass

    def _create_metadata_result_table(self) -> None:
        """
        创建metadata结果表
        """

        pass

    def _update_or_create_etl_storage(self, params: dict, is_create: bool) -> None:
        """
        创建或更新采集插件清洗入库
        """

        raise NotImplementedError

    def _update_or_create_instance_etl(self, collect_config: CollectorConfig, params: dict) -> None:
        """
        创建或更新实例清洗入库
        """

        raise NotImplementedError

    def _create_data_id(self, instance: CollectorConfig | CollectorPlugin) -> int:
        """
        创建数据源
        """

        return CollectorHandler.update_or_create_data_id(instance)

    def _update_data_id(self, instance: CollectorConfig | CollectorPlugin) -> int:
        return CollectorHandler.update_or_create_data_id(instance)

    @transaction.atomic()
    def _update_or_create(self, params: dict) -> bool:
        """
        创建或更新插件
        """

        # 通用参数，允许更新
        collector_plugin_name = params["collector_plugin_name"]
        description = params.get("description")
        data_encoding = params.get("data_encoding")
        is_display_collector = params["is_display_collector"]
        is_allow_alone_data_id = params["is_allow_alone_data_id"]
        is_allow_alone_etl_config = params["is_allow_alone_etl_config"]
        is_allow_alone_storage = params["is_allow_alone_storage"]
        is_create_storage = params.get("is_create_storage", True)
        model_fields = {
            "collector_plugin_name": collector_plugin_name,
            "description": description,
            "data_encoding": data_encoding,
            "is_display_collector": is_display_collector,
            "is_allow_alone_data_id": is_allow_alone_data_id,
            "is_allow_alone_etl_config": is_allow_alone_etl_config,
            "is_allow_alone_storage": is_allow_alone_storage,
            "storage_cluster_id": params.get("storage_cluster_id"),
            "etl_config": params.get("etl_config"),
            "etl_params": params.get("etl_params", {}),
            "fields": params.get("fields", []),
            "params": params.get("params", []),
            "index_settings": params.get("index_settings", {}),
            "is_create_storage": is_create_storage,
        }
        if is_create_storage:
            model_fields.update(
                {
                    "retention": params.get("retention", 1),
                    "allocation_min_days": params.get("allocation_min_days", 0),
                    "storage_replies": params.get("storage_replies", 1),
                    "storage_shards_nums": params.get("storage_shards_nums", 1),
                    "storage_shards_size": params.get("storage_shards_size", 10),
                }
            )

        is_create_public_data_id = params.get("is_create_public_data_id", False)

        # 创建插件
        if not self.collector_plugin:
            # 创建后不允许更新的参数
            bk_biz_id = params["bk_biz_id"]
            collector_plugin_name_en = params["collector_plugin_name_en"]
            collector_scenario_id = params["collector_scenario_id"]
            category_id = params["category_id"]
            data_link_id = params.get("data_link_id")
            bkdata_biz_id = params.get("bkdata_biz_id")
            etl_processor = params["etl_processor"]
            model_fields.update(
                {
                    "bk_biz_id": bk_biz_id,
                    "collector_plugin_name_en": collector_plugin_name_en,
                    "collector_scenario_id": collector_scenario_id,
                    "category_id": category_id,
                    "data_link_id": data_link_id,
                    "bkdata_biz_id": bkdata_biz_id,
                    "etl_processor": etl_processor,
                }
            )

            # 校验英文名
            self._pre_check_en_name(collector_plugin_name_en)

            # 创建采集插件
            try:
                self.collector_plugin: CollectorPlugin = CollectorPlugin.objects.create(**model_fields)
            except IntegrityError:
                logger.warning(f"collector plugin name duplicate => [{collector_plugin_name}]")
                raise CollectorPluginNameDuplicateException()

            # DATA_ID
            if (
                not is_allow_alone_data_id
                or is_create_public_data_id
                or not is_allow_alone_storage
                or not is_allow_alone_etl_config
            ):
                # 绑定采集链路
                if not data_link_id:
                    data_links = DataLinkConfig.objects.filter(
                        bk_biz_id__in=[0, bk_biz_id], bk_tenant_id=get_request_tenant_id(), is_active=True
                    ).order_by("data_link_id")
                    if data_links.exists():
                        self.collector_plugin.data_link_id = data_links.first().data_link_id
                # 创建 DATA ID
                self.collector_plugin.bk_data_id = self._create_data_id(self.collector_plugin)

            is_create = True

        # 更新插件
        else:
            # 更新字段
            for key, val in model_fields.items():
                setattr(self.collector_plugin, key, val)

            # 更新可见性
            self.collector_plugin.change_collector_display_status(is_display_collector)

            # DATA_ID
            if not is_allow_alone_data_id or is_create_public_data_id:
                self.collector_plugin.bk_data_id = self._update_data_id(self.collector_plugin)

            is_create = False

        # 清洗
        if not is_allow_alone_etl_config:
            self._update_or_create_etl_storage(params, is_create)

        # 独立存储
        if not is_allow_alone_storage and is_create_storage:
            self._create_metadata_result_table()

        self.collector_plugin.save()

        return is_create

    def update_or_create(self, params: dict) -> dict:
        """
        创建采集插件
        1. 创建采集插件
        2. 根据需要初始化 data id & 数据链路
        3. 根据需要创建清洗规则
        4. 根据需要创建存储集群
        """

        is_create = self._update_or_create(params)

        # add user_operation_record
        user_operation_record.delay(
            {
                "username": get_request_username(),
                "biz_id": self.collector_plugin.bk_biz_id,
                "record_type": UserOperationTypeEnum.COLLECTOR_PLUGIN,
                "record_object_id": self.collector_plugin.collector_plugin_id,
                "action": UserOperationActionEnum.CREATE.value if is_create else UserOperationActionEnum.UPDATE.value,
                "params": model_to_dict(self.collector_plugin, exclude=["deleted_at", "created_at", "updated_at"]),
            }
        )

        return {
            "collector_plugin_id": self.collector_plugin.collector_plugin_id,
            "collector_plugin_name": self.collector_plugin.collector_plugin_name,
            "bk_data_id": self.collector_plugin.bk_data_id,
        }

    def _build_instance_params(self) -> dict:
        """
        构造插件实例更新字段
        """

        build_in_params = {
            "etl_processor": self.collector_plugin.etl_processor,
            "collector_scenario_id": self.collector_plugin.collector_scenario_id,
            "category_id": self.collector_plugin.category_id,
            "is_display": self.collector_plugin.is_display_collector,
            "is_allow_alone_data_id": self.collector_plugin.is_allow_alone_data_id,
            "is_allow_alone_etl_config": self.collector_plugin.is_allow_alone_etl_config,
            "is_allow_alone_storage": self.collector_plugin.is_allow_alone_storage,
        }

        # 不独立DATAID
        if not self.collector_plugin.is_allow_alone_data_id:
            build_in_params.update(
                {
                    "bk_data_id": self.collector_plugin.bk_data_id,
                    "data_link_id": self.collector_plugin.data_link_id,
                }
            )
        # 允许独立DATAID，指定数据归属业务
        else:
            bkdata_biz_id = self.collector_plugin.bkdata_biz_id
            if bkdata_biz_id:
                build_in_params.update({"bkdata_biz_id": bkdata_biz_id})

        # 独立存储
        if not self.collector_plugin.is_allow_alone_storage:
            build_in_params.update(
                {
                    "storage_cluster_id": self.collector_plugin.storage_cluster_id,
                    "retention": self.collector_plugin.retention,
                    "allocation_min_days": self.collector_plugin.allocation_min_days,
                    "storage_replies": self.collector_plugin.storage_replies,
                    "storage_shards_nums": self.collector_plugin.storage_shards_nums,
                    "storage_shards_size": self.collector_plugin.storage_shards_size,
                    "table_id": self.collector_plugin.table_id,
                    "bkbase_table_id": self.collector_plugin.bkbase_table_id,
                }
            )

        # 独立清洗入库
        if not self.collector_plugin.is_allow_alone_etl_config:
            build_in_params.update(
                {
                    "etl_config": self.collector_plugin.etl_config,
                    "etl_params": self.collector_plugin.etl_params,
                    "fields": self.collector_plugin.fields,
                }
            )

        return build_in_params

    def _replenish_params(self, params: dict) -> dict:
        """
        补全不足的参数
        """

        all_param_keys = [
            "storage_cluster_id",
            "retention",
            "allocation_min_days",
            "storage_replies",
            "storage_shards_nums",
            "storage_shards_size",
            "etl_params",
            "fields",
            "etl_config",
            "data_encoding",
        ]
        for key in all_param_keys:
            if key not in params.keys():
                params[key] = getattr(self.collector_plugin, key)
        return params

    def build_instance_params(self, params: dict) -> dict:
        """
        构造参数
        """

        build_in_params = self._build_instance_params()
        params.update(build_in_params)
        params = self._replenish_params(params)
        return params

    def create_instance(self, params: dict) -> dict:
        """
        采集插件实例化
        """

        # 构造参数
        params = self.build_instance_params(params)

        # 创建采集项
        return HostCollectorHandler().update_or_create(params)

    def update_instance(self, params: dict) -> dict:
        """
        更新采集插件
        """

        # 构造参数
        params = self.build_instance_params(params)

        # 更新采集项
        return HostCollectorHandler(params["collector_config_id"]).update_or_create(params)

    def create_instance_etl(self, instance: CollectorConfig, params: dict) -> dict:
        """
        创建采集项清洗规则
        """

        # 构造参数
        params = self.build_instance_params(params)

        # 清洗入库
        if self.collector_plugin.is_allow_alone_etl_config:
            self._update_or_create_instance_etl(instance, params)

        return {
            "collector_config_id": instance.collector_config_id,
            "collector_config_name": instance.collector_config_name,
        }

    def _check_namespace_scope(self, bk_biz_id: int) -> int:
        """
        校验插件归属与请求一致，返回可授权的 Data ID

        公共插件（业务 ID 为 0）无法确定所属租户，Space.get_tenant_id 对 0 会回落到请求租户，
        因此先行拦截；跨租户按不存在处理，避免暴露其他租户的插件。
        """
        plugin = self.collector_plugin
        if not plugin.bk_biz_id:
            raise CollectorPluginNotExistException()
        if settings.ENABLE_MULTI_TENANT_MODE and (
            Space.get_tenant_id(bk_biz_id=plugin.bk_biz_id, is_need_default=False) != get_request_tenant_id()
        ):
            raise CollectorPluginNotExistException()
        if plugin.bk_biz_id != bk_biz_id:
            raise PermissionDenied(_("请求业务与采集插件所属业务不一致"))
        if not plugin.bk_data_id:
            raise CollectorPluginDataIdNotExistException()
        return plugin.bk_data_id

    def list_authorized_namespaces(self, bk_biz_id: int) -> dict:
        """
        查询插件 Data ID 已登记的 BKBase 项目
        """
        bk_data_id = self._check_namespace_scope(bk_biz_id)
        registered = TransferApi.list_data_source_namespaces(
            {"bk_data_id": bk_data_id}, bk_tenant_id=get_request_tenant_id()
        )
        return {
            "collector_plugin_id": self.collector_plugin.collector_plugin_id,
            "bk_data_id": bk_data_id,
            "namespaces": [
                {"namespace": entry["namespace"], "data_id_name": entry["name"], "status": entry["status"]}
                for entry in registered
            ],
        }

    def _namespace_display_params(self) -> dict:
        """
        生成授权数据源的别名和描述
        """
        plugin = self.collector_plugin
        name = (plugin.collector_plugin_name or "").strip()
        name_en = (plugin.collector_plugin_name_en or "").strip()
        alias = name[:NAMESPACE_DATA_SOURCE_ALIAS_MAX_LENGTH]
        params = {}
        if len(alias) >= 2:
            params["alias"] = alias

        prefix = "来源于日志平台，采集插件：" if name else "来源于日志平台"
        suffix = f"，采集插件 ID：{plugin.collector_plugin_id}"
        budget = max(0, NAMESPACE_DATA_SOURCE_DESCRIPTION_MAX_LENGTH - len(prefix) - len(suffix))
        display_name = name[:budget]
        remaining = budget - len(display_name)
        bracket = ""
        if name and name_en and remaining >= 3:
            bracket = f"（{name_en[: remaining - 2]}）"
        params["description"] = f"{prefix}{display_name}{bracket}{suffix}"
        return params

    def authorize_namespace(self, bk_biz_id: int, namespace: str) -> dict:
        """
        将插件 Data ID 下发到目标 BKBase 项目

        BKBase 项目列表接口依赖用户登录票据，应用身份调用时拿不到，因此这里不查询项目列表，
        目标项目的存在性、所属业务和受管项目拦截都交给 Metadata，错误原样透传。
        """
        bk_data_id = self._check_namespace_scope(bk_biz_id)
        params = {"bk_data_id": bk_data_id, "target_namespace": namespace}
        params.update(self._namespace_display_params())
        result = TransferApi.apply_data_source(
            params,
            bk_tenant_id=get_request_tenant_id(),
            request_cookies=False,
        )
        return {
            "collector_plugin_id": self.collector_plugin.collector_plugin_id,
            "bk_data_id": bk_data_id,
            "namespace": result["target_namespace"],
            "data_id_name": result["name"],
            "is_authorized": True,
        }
