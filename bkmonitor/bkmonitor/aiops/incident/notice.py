"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import logging
import re
import time
from datetime import datetime
from urllib.parse import quote, urlencode

import arrow
from markupsafe import Markup
from django.conf import settings
from django.utils import timezone
from django.utils.translation import gettext as _

from bkmonitor.documents.alert import AlertDocument
from bkmonitor.documents.incident import IncidentDocument, incident_extra_info
from bkmonitor.aiops.incident.delivery import dispatch_once, digest
from bkmonitor.aiops.incident.ownership import normalize_host_owners
from bkmonitor.utils.send import IncidentSender
from constants.action import NoticeWay
from constants.alert import EventStatus
from constants.incident import (
    ASSIGNEE_SOURCE_KEY,
    BKFARA_NOTICE_SOURCE,
    CMDB_HOST_ASSIGNEE_SOURCE,
    HOST_OWNER_DIRECT_NOTICE_KEY,
    IncidentLevel,
    IncidentOperationType,
    IncidentStatus,
    NOTICE_SOURCE_KEY,
)
from core.drf_resource import api
from core.errors.alert import AlertNotFoundError

logger = logging.getLogger("incident.notice")


class IncidentNoticeHelper:
    """故障通知辅助类"""

    NOTICE_CHANNEL_MAPPING = {
        "im": NoticeWay.QY_WEIXIN,
        "email": NoticeWay.MAIL,
        "sms": NoticeWay.SMS,
        "voice_call": NoticeWay.VOICE,
        "group_robot": NoticeWay.WX_BOT,
        "bk_info_flow": NoticeWay.BK_CHAT,
    }
    HOST_OWNER_PREFIX = "主机负责人："
    INCIDENT_OWNER_GROUP = "incident-owner"
    ALERT_OWNER_GROUP = "alert-owner"

    @classmethod
    def get_incident_context(
        cls, incident: IncidentDocument, title: str = None, operation_type: IncidentOperationType = None, **kwargs
    ) -> dict:
        """
        构建故障通知的上下文

        :param incident: 故障文档对象
        :param title: 通知标题
        :param operation_type: 通知类型
        :return: 通知上下文字典
        """

        from bkmonitor.aiops.incident.operation import IncidentOperationManager

        # 获取业务名称
        # bk_biz_id 编码规则：bkcc 为正数（CMDB 业务 ID）；bkci/bksaas 等为负数（-metadata_space.id）
        try:
            bk_biz_id = int(incident.bk_biz_id)
            if bk_biz_id < 0:
                # 非 CMDB 空间：直接用 metadata 主键查询，无需区分 bkci/bksaas
                space_detail = api.metadata.get_space_detail(id=abs(bk_biz_id))
            else:
                # CMDB 业务：bk_biz_id 是 space_id，不是 metadata 主键，不能用 id=bk_biz_id
                space_detail = api.metadata.get_space_detail(space_type_id="bkcc", space_id=str(bk_biz_id))
            business_name = f"[{bk_biz_id}]{space_detail['space_name']}"
        except Exception as e:
            business_name = str(incident.bk_biz_id)
            logger.warning(f"获取业务名称失败: {e}")

        # 属性状态变化（提前获取，用于后续逻辑判断）
        incident_key = kwargs.get("incident_key")
        from_value = kwargs.get("from_value") or "null"
        to_value = kwargs.get("to_value") or "null"
        incident_key_alias = kwargs.get("incident_key_alias") or incident_key

        # 计算故障持续时间
        # 对于观察通知，从 kwargs 中获取 last_minutes（已在 operation.py 中计算好）
        # 对于其他通知，使用正常的持续时间计算
        observe_duration_info = {
            "duration_msg": "",
            "duration_range": [],
            "duration_range_msg": "",
        }
        if operation_type == IncidentOperationType.OBSERVE:
            operation_start_time = incident.end_time or None
            # 直接从 end_time（观察开始时间）计算到当前时间的观察时长
            observe_duration_info = cls._format_observe_duration(observe_start_time=operation_start_time)

        end_time_for_duration = incident.end_time if incident.end_time else None
        duration_info = cls._format_duration(incident.begin_time, end_time_for_duration)

        # 获取告警统计信息
        alert_stats = cls._get_alert_stats(incident)

        # 获取故障根因
        incident_reason = cls._get_incident_reason(incident)

        # 获取故障状态
        # 专用状态事件（恢复/观察/重开）优先使用事件语义，避免通知时序导致读取到旧状态
        operation_status_mapping = {
            IncidentOperationType.RECOVER: IncidentStatus.RECOVERED,
            IncidentOperationType.OBSERVE: IncidentStatus.RECOVERING,
            IncidentOperationType.REOPEN: IncidentStatus.ABNORMAL,
        }
        if operation_type in operation_status_mapping:
            status = operation_status_mapping[operation_type].alias
        # 如果是状态更新通知，优先使用新状态值
        elif operation_type == IncidentOperationType.UPDATE and incident_key == "status" and to_value:
            try:
                status = IncidentStatus(to_value).alias
            except (ValueError, AttributeError):
                status = IncidentStatus(incident.status).alias if incident.status else _("未知")
        else:
            status = IncidentStatus(incident.status).alias if incident.status else _("未知")

        # 获取故障级别
        level = IncidentLevel(incident.level).alias if incident.level else _("未知")

        # 获取故障负责人
        assignees = ", ".join(incident.assignees) if incident.assignees else _("未分配")

        # 通知时间
        notify_time = datetime.fromtimestamp(int(time.time())).strftime("%Y-%m-%d %H:%M:%S")

        # 故障合并信息
        link_incident_name = kwargs.get("link_incident_name")
        link_incident_doc_id = kwargs.get("link_incident_doc_id")
        is_anonymous_source = kwargs.get("is_anonymous_source", False)  # 源故障是否为匿名故障
        merge_alert_count = kwargs.get("alert_count")  # 合并的告警数量
        incident_display_name = IncidentOperationManager.get_display_incident_name(
            incident.incident_name, incident.status
        )
        link_incident_display_name = (
            IncidentOperationManager.get_display_incident_name(link_incident_name, IncidentStatus.MERGED.value)
            if is_anonymous_source
            else link_incident_name
        )

        markdown = kwargs.get("notice_way") in getattr(settings, "MD_SUPPORTED_NOTICE_WAYS", [NoticeWay.WX_BOT])
        if markdown:
            incident_display_name = cls.escape_markdown_text(incident_display_name)
            link_incident_display_name = cls.escape_markdown_text(link_incident_display_name)
            incident_key_alias = cls.escape_markdown_text(incident_key_alias)
            from_value = cls.escape_markdown_text(from_value)
            to_value = cls.escape_markdown_text(to_value)
            merge_alert_count = cls.escape_markdown_text(merge_alert_count) if merge_alert_count else None

        # 构建故障详情URL
        url = cls._get_incident_url(incident)
        link_incident_url = (
            cls._get_incident_url(incident, incident_doc_id=link_incident_doc_id) if link_incident_doc_id else ""
        )

        # 构建 MERGE 通知的 subtitle
        def _get_merge_subtitle(incident_name: str) -> str:
            incident_display = f"[{incident_name}]({url})" if incident_name else "当前故障"
            link_incident_display = (
                f"[{link_incident_display_name}]({link_incident_url})"
                if link_incident_display_name and link_incident_url
                else None
            )
            if is_anonymous_source:
                # 匿名故障：使用告警数量或简化描述
                if merge_alert_count:
                    return f"{merge_alert_count}条关联告警并入故障{incident_display}"
                else:
                    return f"检测到关联告警并入故障{incident_display}"
            elif link_incident_name:
                # 正常故障：显示故障名称
                return (
                    f"原故障{link_incident_display}并入故障{incident_display}"
                    if link_incident_display
                    else f"原故障{link_incident_display_name}并入故障{incident_display}"
                )
            else:
                return ""

        # 默认标题
        subtitle = ""
        if not title:
            # 根据操作类型确定通知标题
            title_map = {
                IncidentOperationType.CREATE: "故障生成",
                IncidentOperationType.OBSERVE: "故障通知",
                IncidentOperationType.RECOVER: "故障恢复",
                IncidentOperationType.REOPEN: "故障重新打开",
                IncidentOperationType.UPDATE: "故障更新",
                IncidentOperationType.MERGE: "故障合并",
                IncidentOperationType.MERGE_TO: "故障被合并",
            }
            subtitle_map = {
                IncidentOperationType.CREATE: f"【{incident_display_name}】",
                IncidentOperationType.OBSERVE: f"故障当前状态 观察中，已观察【{observe_duration_info['duration_msg']}】",
                IncidentOperationType.RECOVER: f"【{incident_display_name}】故障已恢复",
                IncidentOperationType.REOPEN: "故障在观察期间重新打开",
                IncidentOperationType.UPDATE: f"【{incident_key_alias}】原始值：{from_value} → 最新值：{to_value}"
                if incident_key
                else "故障状态更新",
                IncidentOperationType.MERGE: _get_merge_subtitle(incident_display_name),
            }
            title = title_map.get(operation_type, "故障通知")
            subtitle = subtitle_map.get(operation_type, "")

        context = {
            "title": title,
            # Names and update values were escaped before composing trusted diagnostic links.
            "subtitle": Markup(subtitle) if markdown else subtitle,
            "incident_name": incident_display_name or _("未命名故障"),
            "level": level,
            "begin_time": duration_info["duration_range"][0],
            "notify_time": notify_time,
            "sms_event_time": kwargs.get("operate_time"),
            "sms_level": incident.level,
            "sms_alert_count": len(incident.snapshot.content.incident_alerts)
            if incident.snapshot and incident.snapshot.content
            else incident.alert_count or 0,
            "business_name": business_name,
            "incident_reason": incident_reason,
            "status": status,
            "duration": f"{duration_info['duration_msg']}{duration_info['duration_range_msg']}",
            "number": alert_stats,
            "assignees": assignees,
            "url": url,
            "process_url": cls._get_process_url(incident),
            "noise_config_url": cls._get_noise_config_url(incident),
            "bk_biz_id": incident.bk_biz_id,
            "incident_id": incident.incident_id,
        }

        return context

    @classmethod
    def _format_observe_duration(cls, observe_start_time: int) -> dict:
        """
        格式化观察时长（从观察开始时间到当前时间）

        :param observe_start_time: 观察开始时间戳
        :return: 格式化的观察时长字典
        """

        current_time = int(time.time())
        if not observe_start_time:
            observe_start_time = current_time
        duration_seconds = max(current_time - observe_start_time, 0)

        # 将时间戳转换为本地时区的格式化字符串
        tz_name = timezone.get_current_timezone().zone
        observe_start_str = arrow.get(observe_start_time).to(tz_name).strftime("%Y-%m-%d %H:%M:%S")
        current_time_str = arrow.get(current_time).to(tz_name).strftime("%Y-%m-%d %H:%M:%S")

        if duration_seconds < 60:
            duration_msg = _("{}秒").format(duration_seconds)
        elif duration_seconds < 3600:
            minutes = duration_seconds // 60
            duration_msg = _("{}分钟").format(minutes)
        elif duration_seconds < 86400:
            hours = duration_seconds // 3600
            minutes = (duration_seconds % 3600) // 60
            if minutes > 0:
                duration_msg = _("{}小时{}分钟").format(hours, minutes)
            else:
                duration_msg = _("{}小时").format(hours)
        else:
            days = duration_seconds // 86400
            hours = (duration_seconds % 86400) // 3600
            if hours > 0:
                duration_msg = _("{}天{}小时").format(days, hours)
            else:
                duration_msg = _("{}天").format(days)

        return {
            "duration_msg": duration_msg,
            "duration_range": [observe_start_str, current_time_str],
            "duration_range_msg": f"({observe_start_str} 至 {current_time_str})",
        }

    @classmethod
    def _format_duration(cls, begin_time: int, end_time: int = None) -> dict:
        """
        格式化故障持续时间

        :param begin_time: 故障开始时间戳
        :param end_time: 结束时间戳
        :return: 格式化的持续时间字符串
        """
        if not begin_time:
            return _("未知")

        end = end_time if end_time else int(time.time())
        duration_seconds = end - begin_time

        # 将时间戳转换为本地时区的格式化字符串
        tz_name = timezone.get_current_timezone().zone
        begin_time_str = arrow.get(begin_time).to(tz_name).strftime("%Y-%m-%d %H:%M:%S")
        end_time_str = arrow.get(end).to(tz_name).strftime("%Y-%m-%d %H:%M:%S")

        if duration_seconds < 60:
            duration_msg = _("{}秒").format(duration_seconds)
        elif duration_seconds < 3600:
            minutes = duration_seconds // 60
            duration_msg = _("{}分钟").format(minutes)
        elif duration_seconds < 86400:
            hours = duration_seconds // 3600
            minutes = (duration_seconds % 3600) // 60
            if minutes > 0:
                duration_msg = _("{}小时{}分钟").format(hours, minutes)
            else:
                duration_msg = _("{}小时").format(hours)
        else:
            days = duration_seconds // 86400
            hours = (duration_seconds % 86400) // 3600
            if hours > 0:
                duration_msg = _("{}天{}小时").format(days, hours)
            else:
                duration_msg = _("{}天").format(days)
        return {
            "duration_msg": duration_msg,
            "duration_range": [begin_time_str, end_time_str],
            "duration_range_msg": f"({begin_time_str} 至 {end_time_str})",
        }

    @classmethod
    def _get_alert_stats(cls, incident: IncidentDocument) -> str:
        """
        获取告警统计信息

        :param incident: 故障文档对象
        :return: 格式化的告警统计字符串，如"共100条告警（未恢复10条）"
        """
        if not incident.snapshot or not incident.snapshot.content:
            total_count = incident.alert_count or 0
            return f"共{total_count}条告警"

        # 获取快照中的所有告警信息
        incident_alerts = incident.snapshot.content.incident_alerts
        total_count = len(incident_alerts)
        abnormal_count = 0

        # 统计未恢复的告警数量
        for item in incident_alerts:
            # 优先使用 incident_alerts 中的 alert_status 字段
            if "alert_status" in item and item["alert_status"]:
                if item["alert_status"] == EventStatus.ABNORMAL:
                    abnormal_count += 1
            else:
                # 如果没有 alert_status 字段，则查询 AlertDocument
                try:
                    alert_doc = AlertDocument.get(item["id"])
                    if alert_doc.status == EventStatus.ABNORMAL:
                        abnormal_count += 1
                except AlertNotFoundError:
                    logger.warning(f"Alert document not found: {item['id']}, skip counting")
                    continue
                except Exception as e:
                    logger.error(f"Failed to get alert document {item['id']}: {e}")
                    continue

        if abnormal_count > 0:
            return f"共{total_count}条告警（未恢复{abnormal_count}条）"
        else:
            return f"共{total_count}条告警"

    @classmethod
    def _get_incident_reason(cls, incident: IncidentDocument) -> str:
        """
        获取故障根因描述

        :param incident: 故障文档对象
        :return: 故障根因字符串
        """
        return incident.incident_reason or incident.incident_name

    @classmethod
    def _get_incident_url(cls, incident: IncidentDocument, incident_doc_id: str = None) -> str:
        """
        构建故障详情URL

        :param incident: 故障文档对象
        :param incident_doc_id: 指定故障文档ID（可选，默认使用当前 incident.id）
        :return: 故障详情URL
        """
        # 构建故障详情页面URL
        site_url = settings.BK_MONITOR_HOST.rstrip("/")
        return f"{site_url}/?bizId={incident.bk_biz_id}#/trace/incident/detail/{incident_doc_id or incident.id}"

    @classmethod
    def _get_process_url(cls, incident: IncidentDocument) -> str:
        """构建 BKFara 故障分析过程 URL。"""
        extra_info = incident.extra_info or {}
        if hasattr(extra_info, "to_dict"):
            extra_info = extra_info.to_dict()
        if extra_info.get(NOTICE_SOURCE_KEY) != BKFARA_NOTICE_SOURCE:
            return ""

        scope_id = extra_info.get("scope_id")
        task_id = extra_info.get("task_id")
        if not scope_id or task_id in (None, ""):
            return ""

        site_url = settings.BK_INCIDENT_SAAS_HOST.rstrip("/")
        scope_path = quote(str(scope_id), safe="")
        query = urlencode({"incident_task_id": task_id})
        return f"{site_url}/{scope_path}/record/fault/{incident.incident_id}?{query}"

    @classmethod
    def _get_noise_config_url(cls, incident: IncidentDocument) -> str:
        """构建故障所属 BKFARA 空间的降噪配置 URL。"""
        extra_info = incident.extra_info or {}
        if hasattr(extra_info, "to_dict"):
            extra_info = extra_info.to_dict()
        scope_id = extra_info.get("scope_id")
        site_url = settings.BK_INCIDENT_SAAS_HOST.rstrip("/")
        if extra_info.get(NOTICE_SOURCE_KEY) != BKFARA_NOTICE_SOURCE or not scope_id or not site_url:
            return ""

        # 降噪配置属于空间，无需等待分析任务生成，也不能用监控业务 ID 推测空间。
        scope_path = quote(str(scope_id), safe="")
        return f"{site_url}/{scope_path}/space/setting/noise"

    @classmethod
    def _get_alert_owners(cls, incident: IncidentDocument) -> list[str]:
        owners = set()
        incident_alerts = getattr(getattr(incident.snapshot, "content", None), "incident_alerts", []) or []
        for item in incident_alerts:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            if item.get("assignee"):
                owners.update(item.get("assignee") or [])
                continue
            try:
                alert_doc = AlertDocument.get(item["id"])
                owners.update(alert_doc.assignee or [])
            except AlertNotFoundError:
                logger.warning(f"Alert document not found: {item['id']}, skip resolving alert-owner")
            except Exception as err:
                logger.warning(f"Resolve alert-owner failed for alert {item['id']}: {err}")
        return sorted(owners)

    @classmethod
    def _resolve_config_receivers(cls, incident: IncidentDocument, channel_config: dict) -> list[str]:
        if not isinstance(channel_config, dict):
            return []

        direct_receivers = channel_config.get("chat_ids") or channel_config.get("receivers")
        receivers = set(direct_receivers or channel_config.get("users") or [])
        groups = set(channel_config.get("groups") or [])
        if cls.INCIDENT_OWNER_GROUP in groups:
            receivers.update(incident.assignees or [])
        if cls.ALERT_OWNER_GROUP in groups:
            receivers.update(cls._get_alert_owners(incident))
        return sorted({str(receiver) for receiver in receivers if receiver})

    @staticmethod
    def _host_notice_owners(incident: IncidentDocument) -> set[str]:
        extra_info = incident_extra_info(incident) if hasattr(incident, "extra_info") else {}
        if (
            extra_info.get(NOTICE_SOURCE_KEY) == BKFARA_NOTICE_SOURCE
            and extra_info.get(ASSIGNEE_SOURCE_KEY) == CMDB_HOST_ASSIGNEE_SOURCE
        ):
            return set(normalize_host_owners(list(incident.assignees or [])))
        return set()

    @classmethod
    def _get_configured_notice_targets(
        cls, incident: IncidentDocument, notice_config: dict | None = None
    ) -> list[dict]:
        notice_config = notice_config if isinstance(notice_config, dict) else {}
        module_config = notice_config.get("module") or {}
        targets = []
        owners = cls._host_notice_owners(incident)
        for channel_key, channel_config in module_config.items():
            notice_way = cls.NOTICE_CHANNEL_MAPPING.get(channel_key)
            if not notice_way or not isinstance(channel_config, dict) or not channel_config.get("is_select"):
                continue
            receivers = cls._resolve_config_receivers(incident, channel_config)
            if owners and notice_way in {NoticeWay.QY_WEIXIN, NoticeWay.MAIL, NoticeWay.SMS, NoticeWay.VOICE}:
                # Resolve groups first: incident-owner and explicit recipients can both contain CMDB owners.
                if notice_config.get(HOST_OWNER_DIRECT_NOTICE_KEY) is True:
                    receivers = sorted(set(receivers) | owners)
                else:
                    receivers = [receiver for receiver in receivers if receiver.strip() not in owners]
            if receivers:
                targets.append(
                    {
                        "channel_key": channel_key,
                        "notice_way": notice_way,
                        "receivers": receivers,
                    }
                )
        return targets

    @classmethod
    def _send_notice_by_way(
        cls,
        incident: IncidentDocument,
        notice_way: str,
        receivers: list[str],
        title: str = None,
        operation_type: IncidentOperationType = None,
        **kwargs,
    ) -> dict:
        if notice_way == NoticeWay.WX_BOT:
            return cls._send_wxwork_bot_notice(
                incident=incident,
                chat_ids=receivers,
                title=title,
                operation_type=operation_type,
                **kwargs,
            )
        return cls._send_personal_notice(
            incident=incident,
            user_ids=receivers,
            notice_way=notice_way,
            title=title,
            operation_type=operation_type,
            **kwargs,
        )

    @staticmethod
    def _personal_im_channel() -> str | None:
        # CMSI 渠道编码因环境而异，拆分收件人前仅查询一次，发送后不换渠道重试。
        try:
            enabled = {
                item["type"]
                for item in api.cmsi.get_msg_type()
                if str(item.get("is_active", item.get("enabled", True))).lower() in {"true", "1"}
            }
        except Exception:
            logger.warning("Cannot query CMSI channels, using the original personal IM channel", exc_info=True)
            return NoticeWay.QY_WEIXIN
        for channel in (NoticeWay.RTX, NoticeWay.QY_WEIXIN):
            if channel in enabled:
                return channel
        logger.warning("No active CMSI personal IM channel")
        return None

    @classmethod
    def send_incident_notice(
        cls,
        incident: IncidentDocument,
        chat_ids: list[str] = None,
        user_ids: list[str] = None,
        title: str = None,
        operation_type: IncidentOperationType = None,
        **kwargs,
    ) -> dict[str, dict]:
        """
        发送故障通知（支持多种通知方式）

        :param incident: 故障文档对象
        :param chat_ids: 企业微信群ID列表（用于群机器人通知）
        :param user_ids: 用户ID列表（用于个人通知）
        :param title: 通知标题
        :param operation_type: 操作类型
        :return: 发送结果，格式: {notice_way: {receiver: {result, message}}}
        """
        all_results = {}

        notice_config = kwargs.get("notice_config")
        configured_targets = cls._get_configured_notice_targets(incident, notice_config=notice_config)
        if configured_targets:
            for target in configured_targets:
                sender_way = target["notice_way"]
                if sender_way == NoticeWay.QY_WEIXIN:
                    sender_way = cls._personal_im_channel()
                    if not sender_way:
                        continue

                def send(receivers):
                    return cls._send_notice_by_way(
                        incident=incident,
                        notice_way=sender_way,
                        receivers=receivers,
                        title=title,
                        operation_type=operation_type,
                        **kwargs,
                    )

                event_key = kwargs.get("notice_event_key")
                if event_key:
                    # One operation can share an event with another; isolate their receipts.
                    operation_key = digest(
                        [event_key, getattr(operation_type, "value", operation_type), kwargs.get("incident_key")]
                    )
                    result = {}
                    for receiver in target["receivers"]:
                        result.update(
                            dispatch_once(
                                operation_key,
                                target["notice_way"],
                                receiver,
                                lambda receiver=receiver: send([receiver]),
                            )
                        )
                else:
                    result = send(target["receivers"])
                if result:
                    all_results.setdefault(target["notice_way"], {}).update(result)
            return all_results

        # 1. 发送企业微信群机器人通知
        if chat_ids:
            wxwork_bot_result = cls._send_wxwork_bot_notice(
                incident=incident, chat_ids=chat_ids, title=title, operation_type=operation_type, **kwargs
            )
            if wxwork_bot_result:
                all_results[NoticeWay.WX_BOT] = wxwork_bot_result

        # 2. 发送个人通知（企业微信、邮件、短信等）
        if user_ids and not (
            isinstance(notice_config, dict) and notice_config.get(HOST_OWNER_DIRECT_NOTICE_KEY) is True
        ):
            # Legacy callers can supply fallback users even when all configured targets were filtered.
            owners = cls._host_notice_owners(incident)
            user_ids = [user for user in user_ids if str(user).strip() not in owners]
        if user_ids:
            sender_way = cls._personal_im_channel()
            if sender_way:
                personal_result = cls._send_personal_notice(
                    incident=incident,
                    user_ids=user_ids,
                    notice_way=sender_way,
                    title=title,
                    operation_type=operation_type,
                    **kwargs,
                )
                if personal_result:
                    all_results[NoticeWay.QY_WEIXIN] = personal_result

        return all_results

    @staticmethod
    def escape_markdown_text(value):
        if isinstance(value, Markup):
            return value
        # The renderer recognizes Markup, so escaped text is not escaped a second time.
        # Markdown channels do not decode HTML entities; mail templates escape HTML separately.
        value = str(value or "")
        return Markup(re.sub(r"([\\`*_{}\[\]()#+|>~])", r"\\\1", value))

    @classmethod
    def prepare_notice_context(cls, context, notice_way):
        context["notice_way"] = notice_way
        if notice_way in getattr(settings, "MD_SUPPORTED_NOTICE_WAYS", [NoticeWay.WX_BOT]):
            for key in ("incident_reason", "assignees", "incident_name"):
                context[key] = cls.escape_markdown_text(context.get(key))

    @classmethod
    def _send_wxwork_bot_notice(
        cls,
        incident: IncidentDocument,
        chat_ids: list[str],
        title: str = None,
        operation_type: IncidentOperationType = None,
        **kwargs,
    ) -> dict:
        """
        发送企业微信群机器人通知

        :param incident: 故障文档对象
        :param chat_ids: 企业微信群ID列表
        :param title: 通知标题
        :param is_update: 是否为更新通知
        :return: 发送结果
        """
        if not chat_ids:
            logger.debug(f"No chat_ids provided for incident {incident.incident_id}")
            return {}

        if not settings.WXWORK_BOT_WEBHOOK_URL:
            logger.warning("WXWORK_BOT_WEBHOOK_URL not configured")
            return {}

        try:
            # 构建通知上下文
            context = cls.get_incident_context(
                incident, title, operation_type, **{**kwargs, "notice_way": NoticeWay.WX_BOT}
            )
            cls.prepare_notice_context(context, NoticeWay.WX_BOT)

            # 创建发送器
            sender = IncidentSender(
                context=context,
                title_template_path="notice/incident/markdown_title.jinja",
                content_template_path="notice/incident/markdown_content.jinja",
            )

            # 发送通知
            result = sender.send(
                notice_way=NoticeWay.WX_BOT,
                notice_receivers=chat_ids,
            )

            # 检查发送结果
            failed_chats = [chat_id for chat_id, res in result.items() if not res.get("result", False)]
            if failed_chats:
                logger.warning(
                    f"Failed to send wxwork_bot notice for incident {incident.incident_id} "
                    f"to {len(failed_chats)} chat(s): {result}"
                )
            else:
                logger.info(f"Sent wxwork_bot notice for incident {incident.incident_id} to {len(chat_ids)} chat(s)")

            return result

        except Exception as e:
            logger.exception(f"Failed to send wxwork_bot notice for incident {incident.incident_id}: {e}")
            return {}

    @classmethod
    def _send_personal_notice(
        cls,
        incident: IncidentDocument,
        user_ids: list[str],
        notice_way: str,
        title: str = None,
        operation_type: IncidentOperationType = None,
        **kwargs,
    ) -> dict:
        """
        发送个人通知（企业微信、邮件、短信等）

        :param incident: 故障文档对象
        :param user_ids: 用户ID列表
        :param notice_way: 通知方式
        :param title: 通知标题
        :param is_update: 是否为更新通知
        :return: 发送结果
        """
        if not user_ids:
            logger.debug(f"No user_ids provided for incident {incident.incident_id}")
            return {}

        try:
            # 兼容按逻辑渠道配置 Markdown 的环境，避免遗漏转义。
            logical_way = NoticeWay.ALIASES.get(notice_way, notice_way)
            render_way = logical_way if logical_way in getattr(settings, "MD_SUPPORTED_NOTICE_WAYS", []) else notice_way
            context = cls.get_incident_context(incident, title, operation_type, **{**kwargs, "notice_way": render_way})

            # 根据通知方式选择模板
            if notice_way == NoticeWay.MAIL:
                # 邮件使用HTML模板
                title_template = "notice/incident/mail_title.jinja"
                content_template = "notice/incident/mail_content.jinja"
            elif notice_way == NoticeWay.SMS:
                # SMS omits the diagnosis. Keep only the final CMDB mapping line.
                if cls._host_notice_owners(incident):
                    last_line = (context.get("incident_reason") or "").rstrip().rsplit("\n", 1)[-1]
                    if last_line.startswith(cls.HOST_OWNER_PREFIX):
                        context["host_owner_annotation"] = last_line
                title_template = "notice/incident/sms_title.jinja"
                content_template = "notice/incident/sms_content.jinja"
            else:
                # 企业微信等使用markdown模板
                title_template = "notice/incident/markdown_title.jinja"
                content_template = "notice/incident/markdown_content.jinja"

            cls.prepare_notice_context(context, render_way)
            # 创建发送器
            sender = IncidentSender(
                context=context,
                title_template_path=title_template,
                content_template_path=content_template,
            )

            # 发送通知
            result = sender.send(
                notice_way=notice_way,
                notice_receivers=user_ids,
            )

            receipts = result if isinstance(result, dict) else {}
            # 批量语音共用一个回执，其他渠道按接收人返回。
            if notice_way == NoticeWay.VOICE:
                batch = receipts.get(",".join(user_ids))
                confirmed = len(user_ids) if isinstance(batch, dict) and batch.get("result") is True else 0
            else:
                confirmed = sum(
                    isinstance(receipts.get(user), dict) and receipts[user].get("result") is True for user in user_ids
                )
            log = logger.info if confirmed == len(user_ids) else logger.warning
            log(
                "Incident notice channel=%s incident_id=%s confirmed=%s total=%s",
                notice_way,
                incident.incident_id,
                confirmed,
                len(user_ids),
            )

            return result

        except Exception as e:
            logger.exception(f"Failed to send {notice_way} notice for incident {incident.incident_id}: {e}")
            return {}
