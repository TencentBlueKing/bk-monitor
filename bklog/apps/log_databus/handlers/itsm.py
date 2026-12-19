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
import json
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass

from django.conf import settings
from django.db import transaction
from django.utils.translation import gettext as _
from rest_framework.reverse import reverse

from apps.api import BkItsmApi
from apps.feature_toggle.handlers.toggle import FeatureToggleObject
from apps.feature_toggle.plugins.constants import (
    FEATURE_COLLECTOR_ITSM,
    ITSM_SERVICE_ID,
)
from apps.log_databus.constants import CollectItsmStatus, ETLProcessorChoices
from apps.log_databus.exceptions import (
    CollectItsmHasApply,
    CollectItsmNotExists,
    CollectItsmTokenIllega,
)
from apps.log_databus.models import CollectorConfig, ItsmEtlConfig
from apps.log_search.constants import CollectorScenarioEnum
from apps.utils.local import get_request, get_request_username
from apps.utils.local import single_tenant_backend_username
from apps.utils.log import logger


@dataclass
class CollectorWriteRecovery:
    """一次采集项事务对应一次结果表写入，审批建表时还需核对工单。"""

    ticket_sn: str = ""
    enqueue: Callable[..., None] | None = None
    custom_state: dict | None = None
    current_table: dict | None = None
    undo_subscription: Callable[[], None] | None = None

    def clear(self):
        self.enqueue = None
        self.custom_state = None
        self.current_table = None
        self.undo_subscription = None


@contextmanager
def collector_write_transaction():
    recovery = CollectorWriteRecovery()
    try:
        with transaction.atomic():
            # 先于后续提交回调清除恢复操作。提交后投递任务失败不代表本地事务回滚。
            transaction.on_commit(recovery.clear)
            yield recovery
    except Exception as err:
        if recovery.enqueue:
            recovery.enqueue(err)
        if recovery.undo_subscription:
            try:
                recovery.undo_subscription()
            except Exception:
                logger.exception("Failed to restore subscription after collector start rollback")
        raise


class ItsmHandler:
    ITSM_TRUE = "true"
    ITSM_FALSE = "false"

    @transaction.atomic
    def apply_itsm_ticket(self, collect_config_id, params: dict):
        collect_config = CollectorConfig.objects.get(collector_config_id=collect_config_id)
        params.update(
            {
                "collector_detail": self.generate_collector_detail_itsm_form(collect_config),
            }
        )
        if not collect_config.can_apply_itsm():
            raise CollectItsmHasApply
        sn = self.create_ticket(params)
        collect_config.set_itsm_applying(sn)
        return self.collect_itsm_status(collect_config_id)

    def collect_itsm_status(self, collect_config_id):
        collect_config = CollectorConfig.objects.get(collector_config_id=collect_config_id)
        ret = {
            "collect_itsm_status": collect_config.itsm_ticket_status,
            "collect_itsm_status_display": CollectItsmStatus.get_choice_label(collect_config.itsm_ticket_status),
            "ticket_url": settings.ITSM_LOG_DISPLAY_ROLE,
            "iframe_ticket_url": "",
        }
        if collect_config.has_apply_itsm():
            ticket_info = self.ticket_status(collect_config.itsm_ticket_sn)
            ticket_detail_info = self.ticket_info(collect_config.itsm_ticket_sn)
            apply_info = {field.get("key"): field.get("value") for field in ticket_detail_info.get("fields", [])}
            ret.update({"ticket_url": ticket_info["ticket_url"], "iframe_ticket_url": ticket_info["iframe_ticket_url"]})
            ret.update(apply_info)
        return ret

    def get_log_itsm_service_id(self) -> int:
        params = {"display_role": settings.ITSM_LOG_DISPLAY_ROLE, "display_type": "API", "no_request": True}
        result = BkItsmApi.get_services(params)
        if not result:
            raise CollectItsmNotExists
        return result[0].get("id")

    def create_ticket(self, apply_params):
        username = get_request_username()
        params = {
            "service_id": FeatureToggleObject.toggle(FEATURE_COLLECTOR_ITSM).feature_config.get(
                ITSM_SERVICE_ID, settings.COLLECTOR_ITSM_SERVICE_ID
            ),
            "creator": username,
            "fields": [{"key": param_key, "value": param_value} for param_key, param_value in apply_params.items()],
            "meta": {"callback_url": self._generate_callback_url()},
            # 这里是因为需要使用admin创建单据，方能越过创建单据的权限限制
            "bk_username": single_tenant_backend_username("admin"),
            # operator和creator保持一致
            "operator": username,
        }
        result = BkItsmApi.create_ticket(params)
        return result["sn"]

    def ticket_info(self, sn: str):
        return BkItsmApi.get_ticket_info({"sn": sn})

    def ticket_status(self, sn: str):
        return BkItsmApi.get_ticket_status({"sn": sn})

    def _generate_callback_url(self) -> str:
        return reverse("collect_itsm_cb-collect-itsm-callback", request=get_request())

    def verify_token(self, token: str, raise_exception=True) -> bool:
        result = BkItsmApi.token_verify({"token": token})
        if not result["is_passed"]:
            if raise_exception:
                raise CollectItsmTokenIllega
        return result["is_passed"]

    def clean_failed_ticket_callback(self):
        fail_ticket_sn_list = BkItsmApi.callback_failed_ticket()
        current_ticket_sn_list = CollectorConfig.objects.filter(
            itsm_ticket_status=CollectItsmStatus.APPLYING.value
        ).values_list("itsm_ticket_sn", flat=True)
        bklog_itsm_sn_list = set(fail_ticket_sn_list) | set(current_ticket_sn_list)
        if not bklog_itsm_sn_list:
            return
        ticket_approval_result = BkItsmApi.ticket_approval_result({"sn": list(bklog_itsm_sn_list)})
        for ticket_info in ticket_approval_result:
            try:
                self.update_collect_itsm_status(ticket_info)
            except Exception as e:  # pylint: disable=broad-except
                logger.error(f"clean failed itsm cb fail => [{e}]")
                continue

    def update_collect_itsm_status(self, ticket_info: dict):
        if not self._ticket_is_finish(ticket_info):
            return
        sn = ticket_info["sn"]
        collector_id = CollectorConfig.objects.values_list("pk", flat=True).get(itsm_ticket_sn=sn)
        ticket_detail_info = self.ticket_info(sn)
        with collector_write_transaction() as recovery:
            # 单号没有索引。查询工单后按主键锁定，和启停串行，并排除已被新申请替换的回调。
            collector = CollectorConfig.objects.select_for_update().get(pk=collector_id, is_deleted=False)
            if collector.itsm_ticket_sn != sn or collector.itsm_has_success():
                return
            if self._ticket_approve_result(ticket_detail_info):
                # 停用期间不建表。当前已批准工单的 ItsmEtlConfig 保留到显式启用时再应用。
                if (
                    collector.is_active
                    or collector.table_id
                    or collector.etl_processor != ETLProcessorChoices.TRANSFER.value
                ):
                    self.apply_approved_config(collector.pk, sn, recovery=recovery)
                collector.set_itsm_success()
                return
            collector.set_itsm_fail()

    def apply_approved_config(self, collect_id, sn, *, recovery=None):
        itsm_etl_config = ItsmEtlConfig.objects.filter(ticket_sn=sn).first()
        if not itsm_etl_config:
            # 单独申请采集接入的工单没有清洗配置。
            return
        request_param = copy.deepcopy(itsm_etl_config.request_param or {})
        from apps.log_databus.handlers.etl import EtlHandler
        from apps.log_databus.handlers.collector.base import CollectorHandler

        for key in ["need_assessment", "assessment_config"]:
            request_param.pop(key, None)
        storage_only = request_param.pop("storage_only", False)
        etl_handler = EtlHandler.get_instance(collect_id)
        if recovery is not None:
            # 只在本次处理器实例上传递，不能由清洗请求参数指定工单。
            recovery.ticket_sn = sn
            etl_handler.write_recovery = recovery
        collector_handler = CollectorHandler.get_instance(collect_id)
        labels = collector_handler.build_scene_labels()
        if storage_only:
            result = etl_handler.patch_update(
                storage_cluster_id=request_param.get("storage_cluster_id"),
                retention=request_param.get("retention"),
                allocation_min_days=request_param.get("allocation_min_days"),
                storage_replies=request_param.get("storage_replies"),
                es_shards=request_param.get("es_shards"),
                sync_result_table=request_param.get("sync_result_table", False),
                labels=labels,
            )
        else:
            request_param["labels"] = labels
            result = etl_handler.update_or_create(**request_param)
        index_set_id = (result or {}).get("index_set_id") or etl_handler.data.index_set_id
        CollectorHandler.sync_scene_tags_to_index_set(index_set_id, labels)

    def _ticket_is_finish(self, ticket_info: dict):
        return "RUNNING" != ticket_info["current_status"]

    def _ticket_approve_result(self, ticket_info: dict):
        value = self._get_detail_ticket_info_field("approval_result", ticket_info)
        return value == self.ITSM_TRUE

    def _get_detail_ticket_info_field(self, key: str, ticket_info: dict):
        for field in ticket_info.get("fields", []):
            if field.get("key") == key:
                return field.get("value")
        return ""

    def _generate_collector_detail(self, collector: CollectorConfig):
        form_value = [
            {"label": _("名称："), "scheme": "base_text_scheme", "value": collector.collector_config_name},
            {"label": "备注说明：", "scheme": "base_text_scheme", "value": collector.description},
            {
                "label": _("日志类型："),
                "scheme": "base_text_scheme",
                "value": str(CollectorScenarioEnum.get_choice_label(collector.collector_scenario_id)),
            },
            {"label": _("日志字符集："), "scheme": "base_text_scheme", "value": collector.data_encoding},
        ]
        paths = [
            {"label": _("日志路径-{index}：").format(index=index), "scheme": "base_text_scheme", "value": path}
            for index, path in enumerate(collector.params.get("paths", []), 1)
        ]
        form_value.extend(paths)
        return form_value

    def generate_collector_detail_itsm_form(self, collector: CollectorConfig):  # pylint: disable=function-name-too-long
        form_detail = {
            "config": {},
            "schemes": {
                "base_text_scheme": {
                    "type": "text",
                    "attrs": {"styles": {"label": ["border"], "value": ["highlight", "border"]}},
                }
            },
            "form_data": [
                {
                    "label": "",
                    "scheme": "base_text_scheme",
                    "value": collector.collector_config_name,
                    "children": self._generate_collector_detail(collector),
                }
            ],
        }
        return json.dumps(form_detail)
