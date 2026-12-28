# -*- coding: utf-8 -*-
"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2021 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""


import logging
from typing import List

import arrow

from alarm_backends import constants
from alarm_backends.core.cache.cmdb import HostManager
from alarm_backends.core.control.item import Item
from alarm_backends.service.access import base

logger = logging.getLogger("access.data")


class ExpireFilter(base.Filter):
    """
    过期数据过滤器
    """

    def filter(self, record):
        utctime = record.time
        # 丢弃超过max(半个小时 或者 10个周期延迟)的告警
        expire_seconds = max([record.items[0].query_configs[0]["agg_interval"] * 10, 30 * constants.CONST_MINUTES])
        if arrow.utcnow().timestamp - arrow.get(utctime).timestamp > expire_seconds:
            logger.info("Discard the data(%s) because it takes more than 30 minutes" % record.raw_data)
            return True
        else:
            return False


class RangeFilter(base.Filter):
    """
    策略目标过滤器
    """

    def filter(self, record):
        """
        1. 在范围内，则不过滤掉，返回False
        2. 不在范围内，则过滤掉，返回True

        注意：每个item的范围是不一致的，只有当所有的item都被过滤掉后，才返回True

        :param record: DataRecord / EventRecord
        """

        dimensions = record.dimensions
        resolved_host = getattr(record, "resolved_host", None)
        if resolved_host:
            dimensions = dict(dimensions, bk_host_id=resolved_host.bk_host_id)
        items: List[Item] = record.items
        for item in items:
            item_id = item.id
            if not record.is_retains[item_id]:
                # 如果被前面的filter过滤了，没有被保留下来，这里就直接跳过，节省时间
                continue

            is_match = item.is_range_match(dimensions)
            is_filtered = not is_match
            if is_filtered:
                logger.debug(
                    "Discard the alarm ({}) because it not match strategy({}) item({}) agg_condition".format(
                        record.raw_data, item.strategy.id, item_id
                    )
                )

            record.is_retains[item_id] = not is_filtered

        # 数据保留下来，因为数据可能多策略共用，不同策略有不同的过滤条件。同时都被过滤的情况下，也保留下来（给无数据告警使用）
        return False


class HostStatusFilter(base.Filter):
    """
    主机状态过滤器
    """

    def filter(self, record):
        """
        如果主机运营状态为不监控的几种类型，则直接过滤

        :param record: DataRecord / EventRecord
        """
        # 非主机数据不处理
        if "bk_host_id" not in record.dimensions and "bk_target_ip" not in record.dimensions:
            return False

        # 已通过 Agent ID 确认身份的 IPv6 主机可能没有内网 IPv4。
        host = getattr(record, "resolved_host", None)
        if not host and not record.dimensions.get("bk_target_ip") and not record.dimensions.get("bk_host_id"):
            return True

        biz_ids = {
            item.strategy.bk_biz_id
            for item in (getattr(record, "items", None) or [])
            if getattr(item, "strategy", None) is not None and getattr(item.strategy, "bk_biz_id", None)
        }
        only_biz_id = next(iter(biz_ids)) if len(biz_ids) == 1 else None
        cm_biz_id = HostManager.positive_cmdb_biz_id(only_biz_id)

        if host:
            if cm_biz_id and HostManager.positive_cmdb_biz_id(host.bk_biz_id) != cm_biz_id:
                return True
        elif record.dimensions.get("bk_host_id"):
            host = HostManager.get_by_id(bk_host_id=record.dimensions["bk_host_id"], using_mem=True)
            if host and cm_biz_id and getattr(host, "bk_biz_id", None) is not None and int(host.bk_biz_id) != cm_biz_id:
                host = None
        elif "bk_target_ip" in record.dimensions and "bk_target_cloud_id" in record.dimensions:
            host = HostManager.get(
                ip=record.dimensions["bk_target_ip"],
                bk_cloud_id=record.dimensions["bk_target_cloud_id"],
                using_mem=True,
                bk_biz_id=only_biz_id,
            )
        else:
            return False

        if host is None:
            logger.debug(f"Discard the record ({record.raw_data}) because host is unknown")
            return True

        is_filtered = host.ignore_monitoring
        for item in record.items:
            record.is_retains[item.id] = not is_filtered and record.is_retains[item.id]
        if is_filtered:
            logger.debug(
                f"Discard the record ({record.raw_data}) "
                f"because host({host.display_name}) status is {host.bk_state}"
            )
        return False
