"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import copy
import json
import logging
import time

from pika.adapters.blocking_connection import BlockingChannel
from pika.spec import Basic

from alarm_backends.core.cache.strategy import StrategyCacheManager
from alarm_backends.core.storage.rabbitmq import RabbitMQClient
from alarm_backends.service.access.base import BaseAccessProcess
from alarm_backends.service.composite.tasks import check_incident_action_and_composite
from bkmonitor.aiops.incident.delivery import digest
from bkmonitor.aiops.incident.models import IncidentSnapshot
from bkmonitor.aiops.incident.operation import IncidentOperationManager
from bkmonitor.aiops.incident.ownership import normalize_host_owners
from bkmonitor.documents.alert import AlertDocument
from bkmonitor.documents.base import BulkActionType
from bkmonitor.documents.incident import (
    IncidentDocument,
    IncidentSnapshotDocument,
    bkfara_reason_time,
    incident_extra_info,
)
from constants.alert import EventStatus
from constants.incident import (
    ASSIGNEE_SOURCE_KEY,
    BKFARA_NOTICE_SOURCE,
    CMDB_HOST_ASSIGNEE_SOURCE,
    HOST_OWNERSHIP_EVENT_ID_KEY,
    HOST_OWNERSHIP_REVISION_KEY,
    IncidentGraphComponentType,
    IncidentStatus,
    IncidentSyncType,
    NOTICE_SOURCE_KEY,
)
from core.drf_resource import api
from core.errors.incident import IncidentNotFoundError

logger = logging.getLogger("access.incident")
SLOW_STAGE_THRESHOLD_SECONDS = 10


class BaseAccessIncidentProcess(BaseAccessProcess):
    @staticmethod
    def generate_version_id() -> str:
        """生成版本ID，用于标识同一批次的故障和告警更新.

        :return: 版本ID，格式为 {timestamp}_{random_hex}
        """
        import uuid

        timestamp = int(time.time())
        random_hex = uuid.uuid4().hex[:8]
        return f"{timestamp}_{random_hex}"


class AccessIncidentProcess(BaseAccessIncidentProcess):
    BKFARA_NOTICE_SOURCE = BKFARA_NOTICE_SOURCE

    def __init__(self, broker_url: str, queue_name: str) -> None:
        super().__init__()

        self.broker_url = broker_url
        self.queue_name = queue_name
        self.client = RabbitMQClient(broker_url=broker_url)
        self.client.ping()
        self.actions = []

    def process(self) -> None:
        def callback(ch: BlockingChannel, method: Basic.Deliver, properties: dict, body: str):
            sync_info = json.loads(body)
            started_at = time.monotonic()
            try:
                self.handle_sync_info(sync_info)
                ch.basic_ack(method.delivery_tag)
            finally:
                logger.info(
                    "[PERF] incident_id=%s sync_type=%s alert_count=%s stage=callback cost_ms=%s",
                    sync_info.get("incident_id"),
                    sync_info.get("sync_type"),
                    len(sync_info.get("scope", {}).get("alerts", [])),
                    int((time.monotonic() - started_at) * 1000),
                )

        self.client.start_consuming(self.queue_name, callback=callback)

    @staticmethod
    def log_slow_stage(sync_info: dict, stage: str, started_at: float, **extra) -> None:
        cost_ms = int((time.monotonic() - started_at) * 1000)
        if cost_ms < SLOW_STAGE_THRESHOLD_SECONDS * 1000:
            return
        logger.warning(
            "[PERF] incident_id=%s sync_type=%s alert_count=%s stage=%s cost_ms=%s extra=%s",
            sync_info.get("incident_id"),
            sync_info.get("sync_type"),
            len(sync_info.get("scope", {}).get("alerts", [])),
            stage,
            cost_ms,
            extra,
        )

    def measure_stage(self, sync_info: dict, stage: str, callback, *args, log_extra: dict = None, **kwargs):
        started_at = time.monotonic()
        try:
            return callback(*args, **kwargs)
        finally:
            self.log_slow_stage(sync_info, stage, started_at, **(log_extra or {}))

    def check_incident_actions(self, sync_info):
        if sync_info.get("incident_stage") == "stage_exp" and sync_info.get("incident_actions"):
            self.actions = sync_info["incident_actions"]
            return True
        return False

    @classmethod
    def is_bkfara_notice(cls, sync_info: dict) -> bool:
        return sync_info.get(NOTICE_SOURCE_KEY) == cls.BKFARA_NOTICE_SOURCE

    @classmethod
    def get_incident_api(cls, sync_info: dict):
        return api.bk_incident if cls.is_bkfara_notice(sync_info) else api.bkdata

    @classmethod
    def extract_bkfara_process_info(
        cls, sync_info: dict, incident_info: dict, remove_from_incident_info: bool = False
    ) -> dict:
        """提取 BKFara 故障分析过程信息，兼容历史顶层字段。"""
        process_info = {}
        for key in ("scope_id", "task_id"):
            value = (
                incident_info.pop(key, sync_info.get(key))
                if remove_from_incident_info
                else incident_info.get(key, sync_info.get(key))
            )
            if value is not None:
                process_info[key] = value
        return process_info

    @classmethod
    def mark_incident_source(
        cls, sync_info: dict, incident_document: IncidentDocument, process_info: dict = None
    ) -> None:
        if not cls.is_bkfara_notice(sync_info):
            return
        if not incident_document.extra_info:
            incident_document.extra_info = {}
        incident_document.extra_info[NOTICE_SOURCE_KEY] = cls.BKFARA_NOTICE_SOURCE
        for key, value in (process_info or {}).items():
            incident_document.extra_info[key] = value

    def update_remote_incident_detail(
        self,
        sync_info: dict,
        incident_document: IncidentDocument,
        mark_received: bool = False,
        **overrides,
    ) -> None:
        params = {
            "incident_id": sync_info["incident_id"],
            "assignees": incident_document.assignees,
            "handlers": incident_document.handlers,
            "labels": incident_document.labels,
        }
        if self.is_bkfara_notice(sync_info) and mark_received:
            params["bkmonitor_received_time"] = int(time.time())
        params.update(overrides)
        self.get_incident_api(sync_info).update_incident_detail(**params)

    @classmethod
    def apply_bkfara_host_ownership(cls, sync_info: dict, incident_document: IncidentDocument) -> bool:
        if not cls.is_bkfara_notice(sync_info):
            if incident_extra_info(incident_document).get(ASSIGNEE_SOURCE_KEY) == CMDB_HOST_ASSIGNEE_SOURCE:
                incident_document.extra_info[ASSIGNEE_SOURCE_KEY] = None
            return False
        info = sync_info.get("incident_info") or {}
        metadata = info.get("extra_info") or {}
        if ASSIGNEE_SOURCE_KEY not in metadata:
            return False
        source = metadata[ASSIGNEE_SOURCE_KEY]
        if not incident_document.extra_info:
            incident_document.extra_info = {}
        if source is None:
            # Only an explicit trusted null revokes ownership; omission is a partial update.
            incident_document.extra_info[ASSIGNEE_SOURCE_KEY] = None
            return False
        owners = normalize_host_owners(info.get("assignees"))
        if source != CMDB_HOST_ASSIGNEE_SOURCE or not owners:
            return False
        incident_document.extra_info[ASSIGNEE_SOURCE_KEY] = source
        incident_document.assignees = owners
        return True

    @classmethod
    def refresh_bkfara_reason(
        cls, sync_info: dict, incident_document: IncidentDocument, applied_ownership: bool
    ) -> None:
        incoming = sync_info.get("rca_time")
        if not cls.is_bkfara_notice(sync_info) or type(incoming) is not int:
            return
        latest = bkfara_reason_time(incident_document)
        if not incident_document.extra_info:
            incident_document.extra_info = {}
        extra = incident_document.extra_info
        # 保存旧快照的时间基准，只有实际写入根因时才推进。
        extra["bkfara_reason_time"] = latest
        updates = sync_info.get("update_attributes", {})
        if "incident_reason" in updates:
            extra["bkfara_reason_time"] = max(latest, incoming)
            extra["bkfara_reason_manual"] = True
            return
        # 主机负责人可能在同一轮分析后补发，允许补充文本，但不能覆盖人工编辑。
        if incoming < latest or (incoming == latest and (not applied_ownership or extra.get("bkfara_reason_manual"))):
            return

        info = sync_info["incident_info"]
        if not applied_ownership:
            # 旧协议没有顶层 operation，只接受无字段变更的更新，避免状态回调携带旧结论。
            legacy_analysis = (
                "operation" not in sync_info
                and sync_info.get("sync_type") == IncidentSyncType.UPDATE.value
                and not updates
            )
            if not legacy_analysis and sync_info.get("operation") != "fault_updated":
                return
            if (info.get("extra_info") or {}).get(ASSIGNEE_SOURCE_KEY):
                return
        reason = info.get("incident_reason")
        if isinstance(reason, str) and reason.strip():
            incident_document.incident_reason = reason
            extra["bkfara_reason_time"] = incoming
            extra["bkfara_reason_manual"] = False

    @classmethod
    def duplicate_host_ownership_event(cls, sync_info: dict, incident_document: IncidentDocument) -> bool:
        info = sync_info.get("incident_info") or {}
        if not cls.is_bkfara_notice(sync_info) or ASSIGNEE_SOURCE_KEY not in (info.get("extra_info") or {}):
            return False
        previous = incident_extra_info(incident_document)
        if previous.get(NOTICE_SOURCE_KEY) != BKFARA_NOTICE_SOURCE:
            return False
        event_id, revision = sync_info.get("event_id"), sync_info.get("aggregate_revision")
        if not isinstance(event_id, str) or not event_id or type(revision) is not int or revision <= 0:
            return False
        previous_revision = previous.get(HOST_OWNERSHIP_REVISION_KEY, 0)
        previous_revision = previous_revision if type(previous_revision) is int else 0
        return previous.get(HOST_OWNERSHIP_EVENT_ID_KEY) == event_id or revision <= previous_revision

    @staticmethod
    def remember_host_ownership_event(sync_info: dict, incident_document: IncidentDocument) -> None:
        extra = incident_extra_info(incident_document)
        info = sync_info.get("incident_info") or {}
        metadata = info.get("extra_info") or {}
        if ASSIGNEE_SOURCE_KEY not in metadata:
            return
        source = metadata[ASSIGNEE_SOURCE_KEY]
        owners = normalize_host_owners(info.get("assignees"))
        accepted = (source is None and extra.get(ASSIGNEE_SOURCE_KEY) is None) or (
            source == CMDB_HOST_ASSIGNEE_SOURCE
            and bool(owners)
            and owners == incident_document.assignees
            and extra.get(ASSIGNEE_SOURCE_KEY) == CMDB_HOST_ASSIGNEE_SOURCE
        )
        event_id, revision = sync_info.get("event_id"), sync_info.get("aggregate_revision")
        previous_revision = extra.get(HOST_OWNERSHIP_REVISION_KEY, 0)
        previous_revision = previous_revision if type(previous_revision) is int else 0
        if (
            sync_info.get(NOTICE_SOURCE_KEY) == BKFARA_NOTICE_SOURCE
            and extra.get(NOTICE_SOURCE_KEY) == BKFARA_NOTICE_SOURCE
            and accepted
            and isinstance(event_id, str)
            and event_id
            and type(revision) is int
            and revision > max(previous_revision, 0)
        ):
            incident_document.extra_info[HOST_OWNERSHIP_EVENT_ID_KEY] = event_id
            incident_document.extra_info[HOST_OWNERSHIP_REVISION_KEY] = revision

    @classmethod
    def notice_event_key(cls, sync_info):
        event_id = sync_info.get("event_id")
        if not cls.is_bkfara_notice(sync_info) or not isinstance(event_id, str) or not event_id:
            return None
        process_info = cls.extract_bkfara_process_info(sync_info, sync_info.get("incident_info") or {})
        return digest([sync_info.get("bk_tenant_id"), process_info.get("scope_id"), sync_info["incident_id"], event_id])

    def handle_sync_info(self, sync_info: dict) -> None:
        """处理rabbitmq中的内容.

        :param sync_info: 同步内容
        """
        if sync_info["sync_type"] == IncidentSyncType.CREATE.value:
            self.create_incident(sync_info)
        elif sync_info["sync_type"] == IncidentSyncType.UPDATE.value:
            self.update_incident(sync_info)

    def merge_info_to_incident(self, merge_info: dict):
        """处理merge_info中的内容，生成merge_info中的origin_incident_doc_id和target_incident_doc_id"""
        if not merge_info or not isinstance(merge_info, dict):
            return merge_info

        try:
            origin_incident_id = merge_info.get("origin_incident_id")
            target_incident_id = merge_info.get("target_incident_id")
            origin_created_at = merge_info.get("origin_created_at")
            target_created_at = merge_info.get("target_created_at")
            origin_incident_id = int(origin_incident_id)
            target_incident_id = int(target_incident_id)
            # 构建故障文档ID，用于链接跳转
            # IncidentDocument的id格式为: {create_time}{incident_id}
            origin_incident_doc_id = f"{origin_created_at}{origin_incident_id}" if origin_created_at else None
            target_incident_doc_id = f"{target_created_at}{target_incident_id}" if target_created_at else None
            merge_info["origin_incident_doc_id"] = origin_incident_doc_id
            merge_info["target_incident_doc_id"] = target_incident_doc_id

        except Exception as e:
            logger.error(f"[MERGE]Access incident error: {e}", exc_info=True)

        return merge_info

    def normalize_incident_status(self, status: str):
        """兼容上游使用大写状态值的故障事件。"""
        if isinstance(status, str) and status.lower() in IncidentStatus.get_enum_value_list():
            return status.lower()
        return status

    def normalize_incident_status_updates(self, update_attributes: dict) -> None:
        status_update = update_attributes.get("status") if isinstance(update_attributes, dict) else None
        if not isinstance(status_update, dict):
            return

        status_update["from"] = self.normalize_incident_status(status_update.get("from"))
        status_update["to"] = self.normalize_incident_status(status_update.get("to"))

    def set_incident_merge_info(self, incident_document: IncidentDocument, merge_info: dict) -> None:
        if not merge_info or not isinstance(merge_info, dict):
            return

        if not incident_document.extra_info:
            incident_document.extra_info = {}
        incident_document.extra_info["merge_info"] = self.merge_info_to_incident(merge_info)

    def create_incident(self, sync_info: dict) -> None:
        """根据同步信息，从AIOPS接口获取故障详情，并创建到监控的ES中.

        :param sync_info: 同步内容
        """
        # 生成故障归档记录
        logger.info(f"[CREATE]Access incident[{sync_info['incident_id']}], sync_info: {json.dumps(sync_info)}")
        try:
            if self.check_incident_actions(sync_info):
                check_incident_action_and_composite.apply_async(
                    kwargs={
                        "incident_id": sync_info["incident_id"],
                        "incident_stage": sync_info["incident_stage"],
                        "incident_actions": self.actions,
                    },
                    countdown=1,
                )
                # Todo: alert级别故障页面展示开发未完成，暂不进行快照和前端展示
                return

            incident_info = copy.deepcopy(sync_info["incident_info"])
            should_send_notice = incident_info.pop("send_notice", None)
            notice_config = incident_info.pop("notice_config", None)
            process_info = self.extract_bkfara_process_info(sync_info, incident_info, remove_from_incident_info=True)
            incident_info["incident_id"] = sync_info["incident_id"]
            incident_info["status"] = self.normalize_incident_status(incident_info.get("status"))
            merge_info = incident_info.pop("merge_info", None)

            if (
                incident_info.get("status") == IncidentStatus.MERGED.value
                and isinstance(merge_info, dict)
                and merge_info
            ):
                # 处理merge_info中的内容，生成merge_info中的origin_incident_doc_id和target_incident_doc_id
                if not incident_info.get("extra_info"):
                    incident_info["extra_info"] = {}

                incident_info["extra_info"]["merge_info"] = self.merge_info_to_incident(merge_info)

            if (incident_info.get("extra_info") or {}).get(ASSIGNEE_SOURCE_KEY) == CMDB_HOST_ASSIGNEE_SOURCE:
                incident_info["assignees"] = normalize_host_owners(incident_info.get("assignees"))
                if not self.is_bkfara_notice(sync_info) or not incident_info["assignees"]:
                    incident_info["extra_info"].pop(ASSIGNEE_SOURCE_KEY, None)
            incident_document = IncidentDocument(**incident_info)
            self.mark_incident_source(sync_info, incident_document, process_info)
            self.apply_bkfara_host_ownership(sync_info, incident_document)
            self.remember_host_ownership_event(sync_info, incident_document)

            if sync_info["fpp_snapshot_id"] == "fpp:None":
                snapshot_info = {
                    "bk_biz_id": incident_info["bk_biz_id"],
                    "incident_alerts": [{"id": alert_id} for alert_id in sync_info.get("scope", {}).get("alerts", [])],
                    "rca_summary": {"bk_biz_ids": [incident_info["bk_biz_id"]]},
                }
            else:
                incident_api = self.get_incident_api(sync_info)
                snapshot_info = self.measure_stage(
                    sync_info,
                    "incident_snapshot_request",
                    incident_api.get_incident_snapshot,
                    snapshot_id=sync_info["fpp_snapshot_id"],
                    log_extra={"timeout_seconds": incident_api.get_incident_snapshot.TIMEOUT},
                )

            snapshot = IncidentSnapshotDocument(
                incident_id=sync_info["incident_id"],
                bk_biz_ids=sync_info["scope"]["bk_biz_ids"],
                status=incident_info["status"],
                alerts=sync_info["scope"]["alerts"],
                events=sync_info["scope"]["events"],
                create_time=sync_info["rca_time"],
                content=snapshot_info,
                fpp_snapshot_id=sync_info["fpp_snapshot_id"],
            )
            logger.info(f"[CREATE]Success to init incident[{sync_info['incident_id']}] data")
        except Exception as e:
            logger.error(f"[CREATE]Access incident error: {e}", exc_info=True)
            return

        # 生成版本ID
        version_id = self.generate_version_id()

        # 更新告警所属故障
        snapshot_alerts = self.measure_stage(
            sync_info,
            "alert_document_relations",
            self.update_alert_incident_relations,
            incident_document,
            snapshot,
            version_id,
        )

        # 生成故障快照记录
        try:
            self.measure_stage(
                sync_info,
                "incident_snapshot_bulk_create",
                IncidentSnapshotDocument.bulk_create,
                [snapshot],
                action=BulkActionType.CREATE,
            )

            # 补充快照记录并写入ES
            incident_document.snapshot = snapshot
            incident_document.status_order = IncidentStatus(incident_document.status).order
            incident_document.alert_count = len(snapshot.alerts)
            snapshot_model = IncidentSnapshot(copy.deepcopy(snapshot.content.to_dict()))
            self.measure_stage(
                sync_info, "incident_label_generation", self.generate_incident_labels, incident_document, snapshot_model
            )
            self.measure_stage(
                sync_info,
                "incident_handler_generation",
                incident_document.generate_handlers,
                snapshot_model,
                alert_docs=snapshot_alerts,
            )
            self.measure_stage(
                sync_info,
                "incident_assignee_generation",
                incident_document.generate_assignees,
                snapshot_model,
                alert_docs=snapshot_alerts,
            )

            # 设置故障的版本信息
            if not incident_document.extra_info:
                incident_document.extra_info = {}
            incident_document.extra_info["version_id"] = version_id

            self.measure_stage(
                sync_info,
                "remote_incident_update",
                self.update_remote_incident_detail,
                sync_info,
                incident_document,
                mark_received=True,
                log_extra={"timeout_seconds": self.get_incident_api(sync_info).update_incident_detail.TIMEOUT},
            )
            self.measure_stage(
                sync_info,
                "incident_document_bulk_create",
                IncidentDocument.bulk_create,
                [incident_document],
                action=BulkActionType.CREATE,
            )
            logger.info(
                f"[CREATE]Success to access incident[{sync_info['incident_id']}] as document with version_id: {version_id}"
            )
        except Exception as e:
            logger.error(f"[CREATE]Access incident as document error: {e}", exc_info=True)
            return

        # 记录故障流转
        try:
            IncidentOperationManager.record_create_incident(
                incident_id=sync_info["incident_id"],
                operate_time=incident_info["create_time"],
                alert_count=len(sync_info["scope"]["alerts"]),
                assignees=incident_document.assignees,
                incident_document=incident_document,  # 直接传入文档，避免 ES 查询延迟
                incident_name=incident_info.get("incident_name"),  # 用于判断是否为匿名故障
                should_send_notice=should_send_notice,
                notice_config=notice_config,
                notice_event_key=self.notice_event_key(sync_info),
            )
            self.generate_alert_operations(
                snapshot_alerts,
                incident_status=IncidentStatus(snapshot.status),
                new_incident_id=sync_info["incident_id"],
            )
        except Exception as e:
            logger.error(f"[CREATE]Record incident operations error: {e}", exc_info=True)
            return

    def update_alert_incident_relations(
        self,
        incident_document: IncidentDocument,
        snapshot: IncidentSnapshotDocument,
        version_id: str = None,
        alert_documents: dict[str, AlertDocument] = None,
    ) -> dict[str, AlertDocument]:
        """更新告警所属故障.

        :param incident_document: 故障实例
        :param snapshot: 故障快照
        :param version_id: 版本ID，用于标识同一批次的更新
        :return: 告警字典，用于复用告警的内容
        """
        snapshot_alerts = (
            alert_documents if alert_documents is not None else self.get_snapshot_alert_documents(snapshot)
        )
        update_alerts = []
        for item in snapshot.content.incident_alerts:
            alert_id = str(item["id"])
            try:
                alert_doc = snapshot_alerts[alert_id]
                if alert_doc.incident_id == incident_document.id and not version_id:
                    continue

                alert_doc.incident_id = incident_document.id

                # 设置告警的版本信息
                if version_id:
                    if not alert_doc.extra_info:
                        alert_doc.extra_info = {}
                    alert_doc.extra_info["incident_version_id"] = version_id

                update_alerts.append(alert_doc)
            except KeyError:
                logger.warning(f"Alert document not found: {alert_id}, skip updating incident relation")
                continue
            except Exception as e:
                logger.error(f"Failed to get alert document {alert_id}: {e}")
                continue

        if update_alerts:
            AlertDocument.bulk_create(update_alerts, action=BulkActionType.UPSERT)

        return snapshot_alerts

    @staticmethod
    def get_snapshot_alert_documents(snapshot: IncidentSnapshotDocument) -> dict[str, AlertDocument]:
        alert_ids = list(dict.fromkeys(str(item["id"]) for item in snapshot.content.incident_alerts))
        return {str(alert_document.id): alert_document for alert_document in AlertDocument.mget(alert_ids)}

    def update_incident(self, sync_info: dict) -> None:
        """根据同步信息，从AIOPS接口获取故障详情，并更新到监控的ES中.

        :param sync_info: 同步内容
        """
        logger.info(f"[UPDATE]Access incident[{sync_info['incident_id']}], sync_info: {json.dumps(sync_info)}")

        # 更新故障归档记录
        try:
            incident_info = sync_info["incident_info"]
            should_send_notice = incident_info.pop("send_notice", None)
            notice_config = incident_info.pop("notice_config", None)
            process_info = self.extract_bkfara_process_info(sync_info, incident_info)
            incident_info["incident_id"] = sync_info["incident_id"]
            incident_info["status"] = self.normalize_incident_status(incident_info.get("status"))
            self.normalize_incident_status_updates(sync_info.get("update_attributes", {}))
            merge_info = incident_info.get("merge_info", None) or {}
            incident_document = IncidentDocument.get(
                f"{incident_info['create_time']}{incident_info['incident_id']}", fetch_remote=False
            )
            if self.duplicate_host_ownership_event(sync_info, incident_document):
                return
            self.mark_incident_source(sync_info, incident_document, process_info)
            previous_owners = list(incident_document.assignees or [])
            applied_ownership = self.apply_bkfara_host_ownership(sync_info, incident_document)
            self.refresh_bkfara_reason(sync_info, incident_document, applied_ownership)
            updates = sync_info.get("update_attributes", {})
            if incident_extra_info(incident_document).get(ASSIGNEE_SOURCE_KEY) == CMDB_HOST_ASSIGNEE_SOURCE:
                if applied_ownership and "assignees" in updates:
                    updates["assignees"] = {"from": previous_owners, "to": list(incident_document.assignees)}
                else:
                    updates.pop("assignees", None)
            elif (
                self.is_bkfara_notice(sync_info)
                and (incident_info.get("extra_info") or {}).get(ASSIGNEE_SOURCE_KEY, CMDB_HOST_ASSIGNEE_SOURCE) is None
            ):
                # Revocation restores alert-derived owners; the raw projection must not overwrite them later.
                updates.pop("assignees", None)
            status_update = sync_info.get("update_attributes", {}).get("status", {})
            if status_update.get("to") == IncidentStatus.MERGED.value:
                self.set_incident_merge_info(incident_document, merge_info)
            if "fpp_snapshot_id" in sync_info and sync_info["fpp_snapshot_id"] != "fpp:None":
                incident_api = self.get_incident_api(sync_info)
                snapshot_info = self.measure_stage(
                    sync_info,
                    "incident_snapshot_request",
                    incident_api.get_incident_snapshot,
                    snapshot_id=sync_info["fpp_snapshot_id"],
                    log_extra={"timeout_seconds": incident_api.get_incident_snapshot.TIMEOUT},
                )
            else:
                snapshot_info = {
                    "bk_biz_id": incident_info["bk_biz_id"],
                    "incident_alerts": [{"id": alert_id} for alert_id in sync_info.get("scope", {}).get("alerts", [])],
                    "rca_summary": {"bk_biz_ids": [incident_info["bk_biz_id"]]},
                }

            snapshot = IncidentSnapshotDocument(
                incident_id=sync_info["incident_id"],
                bk_biz_ids=sync_info["scope"]["bk_biz_ids"],
                status=incident_info["status"],
                alerts=sync_info["scope"]["alerts"],
                events=sync_info["scope"]["events"],
                create_time=sync_info["rca_time"],
                content=snapshot_info,
                fpp_snapshot_id=sync_info.get("fpp_snapshot_id") or "fpp:None",
            )

            logger.info(f"[UPDATE]Success to init incident[{sync_info['incident_id']}] data")
        except IncidentNotFoundError as e:
            # 检查是否为 merge 场景：故障生成后立即被合并，不推送 create 事件
            status_update = sync_info.get("update_attributes", {}).get("status", {})
            is_merge_scenario = (
                status_update.get("to") == IncidentStatus.MERGED.value
                and merge_info
                and merge_info.get("target_incident_id")
            )

            # 兜底创建文档
            logger.warn(f"[UPDATE]Access incident error: {e}, CREATE IT", exc_info=True)
            self.create_incident(sync_info)

            if is_merge_scenario:
                # merge 场景：记录 merge 流转
                # 源故障记录 MERGE_TO（匿名故障不发送通知），目标故障记录 MERGE（发送通知）
                incident_info = sync_info.get("incident_info", {})
                operate_time = incident_info.get("update_time", int(time.time()))
                alert_count = len(sync_info.get("scope", {}).get("alerts", []))

                logger.info(
                    f"[UPDATE]Incident[{sync_info['incident_id']}] is merge scenario, "
                    f"record merge operations to target incident[{merge_info.get('target_incident_id')}]"
                )
                IncidentOperationManager.record_merge_incident(
                    operate_time=operate_time,
                    merge_info=merge_info,
                    alert_count=alert_count,
                    should_send_notice=should_send_notice,
                    notice_config=notice_config,
                    notice_event_key=self.notice_event_key(sync_info),
                )
            return
        except Exception as e:
            logger.error(f"[UPDATE]Access incident error: {e}", exc_info=True)
            return

        # 生成故障快照记录
        try:
            if snapshot:
                # 生成版本ID
                version_id = self.generate_version_id()

                # 更新告警所属故障
                snapshot_alerts = self.measure_stage(
                    sync_info,
                    "alert_document_relations",
                    self.update_alert_incident_relations,
                    incident_document,
                    snapshot,
                    version_id,
                )

                self.measure_stage(
                    sync_info,
                    "incident_snapshot_bulk_create",
                    IncidentSnapshotDocument.bulk_create,
                    [snapshot],
                    action=BulkActionType.CREATE,
                )

                # 补充快照记录并写入ES
                self.measure_stage(
                    sync_info,
                    "incident_alert_operation_generation",
                    self.generate_alert_operations,
                    snapshot_alerts,
                    incident_status=IncidentStatus(snapshot.status),
                    last_snapshot=incident_document.snapshot,
                )
                incident_document.snapshot = snapshot
                incident_document.alert_count = len(snapshot.alerts)
                snapshot_model = IncidentSnapshot(copy.deepcopy(snapshot.content.to_dict()))
                self.measure_stage(
                    sync_info,
                    "incident_label_generation",
                    self.generate_incident_labels,
                    incident_document,
                    snapshot_model,
                )
                self.measure_stage(
                    sync_info,
                    "incident_handler_generation",
                    incident_document.generate_handlers,
                    snapshot_model,
                    alert_docs=snapshot_alerts,
                )
                self.measure_stage(
                    sync_info,
                    "incident_assignee_generation",
                    incident_document.generate_assignees,
                    snapshot_model,
                    alert_docs=snapshot_alerts,
                )

                # 设置故障的版本信息
                if not incident_document.extra_info:
                    incident_document.extra_info = {}
                incident_document.extra_info["version_id"] = version_id

                self.measure_stage(
                    sync_info,
                    "remote_incident_update",
                    self.update_remote_incident_detail,
                    sync_info,
                    incident_document,
                    log_extra={"timeout_seconds": self.get_incident_api(sync_info).update_incident_detail.TIMEOUT},
                )

            self.measure_stage(
                sync_info,
                "incident_document_bulk_update",
                IncidentDocument.bulk_create,
                [incident_document],
                action=BulkActionType.UPDATE,
            )
            logger.info(
                f"[UPDATE]Success to access incident[{sync_info['incident_id']}] as document with version_id: {version_id if snapshot else 'N/A'}"
            )
        except Exception as e:
            logger.error(f"[UPDATE]Access incident as document error: {e}", exc_info=True)
            return

        # 记录故障流转
        try:
            remote_status_update = None
            for incident_key, update_info in sync_info["update_attributes"].items():
                if update_info["from"] or (incident_key == "assignees" and update_info["from"] is not None):
                    # 对状态流转做处理， 补充end_time属性
                    if incident_key == "status":
                        if update_info["to"] in (
                            IncidentStatus.RECOVERING.value,
                            IncidentStatus.RECOVERED.value,
                            IncidentStatus.MERGED.value,
                        ):
                            # 结束状态下，end_time就是这次事件的update_time
                            incident_document.end_time = incident_info["update_time"]
                        elif update_info["to"] == IncidentStatus.ABNORMAL.value:
                            incident_document.end_time = None
                        remote_status_update = {"end_time": incident_document.end_time}
                    IncidentOperationManager.record_update_incident(
                        incident_id=sync_info["incident_id"],
                        operate_time=incident_info["update_time"],
                        incident_key=incident_key,
                        from_value=update_info["from"],
                        to_value=update_info["to"],
                        merge_info=merge_info,
                        should_send_notice=should_send_notice,
                        notice_config=notice_config,
                        incident_document=incident_document,  # 传递 incident_document 用于计算观察时长
                        notice_event_key=self.notice_event_key(sync_info),
                        notify_assignee_change=(
                            incident_key == "assignees"
                            and self.is_bkfara_notice(sync_info)
                            and incident_extra_info(incident_document).get(ASSIGNEE_SOURCE_KEY)
                            == CMDB_HOST_ASSIGNEE_SOURCE
                        ),
                    )
                setattr(incident_document, incident_key, update_info["to"])

            self.remember_host_ownership_event(sync_info, incident_document)
            incident_document.status_order = IncidentStatus(incident_document.status).order
            self.measure_stage(
                sync_info,
                "incident_document_bulk_update",
                IncidentDocument.bulk_create,
                [incident_document],
                action=BulkActionType.UPDATE,
            )
            if remote_status_update:
                self.measure_stage(
                    sync_info,
                    "remote_incident_status_update",
                    self.update_remote_incident_detail,
                    sync_info,
                    incident_document,
                    log_extra={"timeout_seconds": self.get_incident_api(sync_info).update_incident_detail.TIMEOUT},
                    **remote_status_update,
                )
        except Exception as e:
            logger.error(f"[UPDATE]Record incident operations error: {e}", exc_info=True)
            return

    def generate_incident_labels(self, incident, snapshot) -> None:
        """生成故障标签

        :param snapshot: 故障分析结果图谱快照信息
        """
        strategy_ids = set()
        for incident_alert in snapshot.alert_entity_mapping.values():
            if incident_alert.entity.component_type == IncidentGraphComponentType.PRIMARY:
                strategy_ids.add(incident_alert.strategy_id)

        strategies = StrategyCacheManager.get_strategy_by_ids(list(strategy_ids))
        labels = []
        for strategy in strategies:
            labels.extend(strategy["labels"])
        whole_labels = list(set(labels) | set(incident.labels))
        incident.labels = whole_labels

    @classmethod
    def generate_alert_operations(
        cls,
        snapshot_alerts: dict[int, AlertDocument],
        incident_status: IncidentStatus,
        last_snapshot: IncidentSnapshotDocument = None,
        **kwargs,
    ) -> None:
        """生成故障快照记录的告警操作记录."""
        last_snapshot_alerts = (
            {
                item["id"]: item.to_dict() if hasattr(item, "to_dict") else item
                for item in last_snapshot.content.incident_alerts
            }
            if last_snapshot
            else {}
        )
        for alert_doc in snapshot_alerts.values():
            # 故障生成，创建告警触发记录
            if incident_status is IncidentStatus.ABNORMAL and alert_doc.id not in last_snapshot_alerts:
                IncidentOperationManager.record_incident_alert_trigger(
                    last_snapshot.incident_id if last_snapshot else kwargs.get("new_incident_id"),
                    int(alert_doc.begin_time),
                    alert_doc.alert_name,
                    alert_doc.id,
                )
            # 故障恢复，变更告警恢复或关闭记录, 其他情况不需要生成告警记录
            elif incident_status is IncidentStatus.RECOVERING:
                _operation = {
                    EventStatus.RECOVERED: IncidentOperationManager.record_incident_alert_recover,
                    EventStatus.CLOSED: IncidentOperationManager.record_incident_alert_invalid,
                }.get(alert_doc.status)
                if _operation and callable(_operation) and last_snapshot:
                    _operation(
                        incident_id=int(last_snapshot.incident_id),
                        operate_time=int(alert_doc.update_time),
                        alert_name=str(alert_doc.alert_name),
                        alert_id=int(alert_doc.id),
                    )
