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

from django.conf import settings
from django.utils.translation import gettext_lazy as _  # noqa

from apps.api import MonitorApi
from apps.log_clustering.constants import (
    DEFAULT_ACTION_NOTICE,
    DEFAULT_ALERT_NOTICE,
    DEFAULT_MENTION_LIST,
    DEFAULT_NOTICE_WAY,
    DEFAULT_NOTIFY_RECEIVER_TYPE,
)
from apps.log_clustering.models import ClusteringConfig, NoticeGroup
from apps.log_databus.constants import EMPTY_REQUEST_USER
from apps.log_search.models import LogIndexSet
from apps.utils.log import logger


class MonitorUtils:
    @classmethod
    def use_monitor_apigw(cls, monitor_api=MonitorApi) -> bool:
        """与 MonitorApi.use_apigw 共用新旧网关判断，避免仅开 USE_APIGW 时参数协议错配。"""
        use_apigw = getattr(monitor_api, "use_apigw", None)
        if isinstance(use_apigw, bool):
            return use_apigw
        return bool(settings.USE_NEW_MONITOR_APIGATEWAY or settings.USE_APIGW)

    @staticmethod
    def _extract_notice_group_users(group_data: dict, use_apigw: bool):
        if not isinstance(group_data, dict):
            return None
        if use_apigw:
            if isinstance(group_data.get("users"), list):
                return group_data["users"]
            duty_arranges = group_data.get("duty_arranges")
            if isinstance(duty_arranges, list) and duty_arranges:
                users = []
                for arrange in duty_arranges:
                    if isinstance(arrange, dict) and isinstance(arrange.get("users"), list):
                        users.extend(arrange["users"])
                return users
            return None
        if isinstance(group_data.get("notice_receiver"), list):
            return group_data["notice_receiver"]
        return None

    @classmethod
    def _notice_group_matches_owners(cls, group_data: dict, owners: list[str], use_apigw: bool) -> bool:
        users = cls._extract_notice_group_users(group_data, use_apigw)
        if users is None:
            return False
        user_ids = []
        for item in users:
            if not isinstance(item, dict) or item.get("type") != "user" or not item.get("id"):
                return False
            user_ids.append(item["id"])
        return set(user_ids) == set(owners)

    @classmethod
    def sync_notice_group_owners(
        cls,
        *,
        bk_biz_id: int,
        notice_group_id: int,
        owners: list[str],
        user_group: dict | None = None,
        fallback_name: str = "",
        monitor_api=MonitorApi,
    ) -> bool:
        """仅在接收人确有变化且未启用轮值排班时同步通知组，并保留原有通知通道等无关配置。"""
        use_apigw = cls.use_monitor_apigw(monitor_api=monitor_api)
        base_group = user_group if isinstance(user_group, dict) else {}
        if use_apigw and (base_group.get("need_duty") or base_group.get("duty_rules")):
            return False
        if cls._notice_group_matches_owners(base_group, owners, use_apigw):
            return False

        receivers = [{"type": "user", "id": name} for name in owners]
        if not use_apigw:
            monitor_api.save_notice_group(
                params={
                    "id": notice_group_id,
                    "notice_receiver": receivers,
                    "bk_biz_id": bk_biz_id,
                }
            )
            return True

        group_biz_id = base_group.get("bk_biz_id", bk_biz_id)
        detail = {}
        fetch_detail = getattr(monitor_api, "search_user_group_detail", None)
        if callable(fetch_detail):
            try:
                raw_detail = fetch_detail({"id": notice_group_id, "bk_biz_id": group_biz_id})
                if isinstance(raw_detail, dict):
                    detail = raw_detail
            except Exception:  # pylint: disable=broad-except
                logger.warning(
                    "Failed to fetch notice group(%s) detail before syncing owners; falling back to list data.",
                    notice_group_id,
                    exc_info=True,
                )

        merged = {**base_group, **detail}
        if merged.get("need_duty") or merged.get("duty_rules"):
            return False
        if detail and cls._notice_group_matches_owners(detail, owners, use_apigw=True):
            return False

        existing_arranges = merged.get("duty_arranges")
        if isinstance(existing_arranges, list) and existing_arranges and isinstance(existing_arranges[0], dict):
            first_arrange = {
                k: v for k, v in existing_arranges[0].items() if k not in ("id", "user_group_id", "duty_rule_id")
            }
            first_arrange["users"] = receivers
            duty_arranges = [first_arrange]
        else:
            duty_arranges = [{"users": receivers}]

        save_params = {
            "id": notice_group_id,
            "name": merged.get("name") or fallback_name,
            "bk_biz_id": merged.get("bk_biz_id", bk_biz_id),
            "need_duty": False,
            "duty_arranges": duty_arranges,
            "alert_notice": merged.get("alert_notice") or DEFAULT_ALERT_NOTICE,
            "action_notice": merged.get("action_notice") or DEFAULT_ACTION_NOTICE,
        }
        for field in ("desc", "channels", "timezone", "mention_list", "mention_type", "path", "duty_notice"):
            if merged.get(field) is not None:
                save_params[field] = merged[field]

        monitor_api.save_notice_group(params=save_params)
        return True

    @classmethod
    def save_notice_group(cls, bk_biz_id: int, name: str, notice_way: dict, notice_receiver: list, message: str = ""):
        if cls.use_monitor_apigw():
            params = {
                "bk_biz_id": bk_biz_id,
                "name": name,
                "duty_arranges": [{"users": notice_receiver}],
                "mention_list": DEFAULT_MENTION_LIST,
                "alert_notice": DEFAULT_ALERT_NOTICE,
                "action_notice": DEFAULT_ACTION_NOTICE,
            }
        else:
            params = {
                "bk_biz_id": bk_biz_id,
                "name": name,
                "message": message,
                "notice_way": notice_way,
                "notice_receiver": notice_receiver,
            }
        return MonitorApi.save_notice_group(params=params)

    @classmethod
    def generate_notice_receiver(cls, receivers, notice_tye: str):
        return [{"type": notice_tye, "id": receiver} for receiver in receivers]

    @classmethod
    def get_or_create_notice_group(cls, log_index_set_id, bk_biz_id):
        notice_group = NoticeGroup.objects.filter(index_set_id=log_index_set_id, bk_biz_id=bk_biz_id).first()
        if notice_group:
            return notice_group.notice_group_id
        log_index_set = LogIndexSet.objects.filter(index_set_id=log_index_set_id).first()
        maintainers = cls._generate_maintainer(index_set_id=log_index_set_id)
        notice_receiver = cls.generate_notice_receiver(receivers=maintainers, notice_tye=DEFAULT_NOTIFY_RECEIVER_TYPE)
        group = cls.save_notice_group(
            bk_biz_id=bk_biz_id,
            name=_("{}_{}聚类告警组").format(log_index_set_id, log_index_set.index_set_name),
            message="",
            notice_receiver=notice_receiver,
            notice_way=DEFAULT_NOTICE_WAY,
        )
        NoticeGroup.objects.get_or_create(
            index_set_id=log_index_set_id, notice_group_id=group["id"], bk_biz_id=bk_biz_id
        )
        return group["id"]

    @classmethod
    def _generate_maintainer(cls, index_set_id):
        clustering_config = ClusteringConfig.get_by_index_set_id(index_set_id)
        maintainers = {clustering_config.created_by} - {EMPTY_REQUEST_USER}
        return maintainers
