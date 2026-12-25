"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import json
import logging
import time

from django.conf import settings

from alarm_backends.core.cache import key
from alarm_backends.core.control.strategy import Strategy
from alarm_backends.core.i18n import i18n
from alarm_backends.core.lock.service_lock import service_lock
from alarm_backends.core.processor.base import BaseAbnormalPushProcessor
from alarm_backends.core.storage.redis_cluster import get_node_by_strategy_id
from alarm_backends.service.detect import DataPoint, acd_batch
from bkmonitor.strategy.double_check import get_double_check_sum_strategy_ids
from core.prometheus import metrics

logger = logging.getLogger("detect")


class DetectProcess(BaseAbnormalPushProcessor):
    acd_item_id = None

    def __init__(self, strategy_id: str, inline_trigger_enabled: bool | None = None):
        # note: 这里有个坑，进来的策略id是字符串
        self.strategy_id = strategy_id
        self.inputs = {}
        self.outputs = {}
        self.inline_trigger_items = []
        self.inline_trigger_enabled = inline_trigger_enabled
        self.strategy = Strategy(strategy_id)
        i18n.set_biz(self.strategy.bk_biz_id)
        self.is_busy = False
        self.acd_batch = False

    def pull_data(self, item, inputs=None):
        """
        :return: [datapoint, …]
        {
            "record_id":"f7659f5811a0e187c71d119c7d625f23",
            "value":1.38,
            "values":{
                "timestamp":1569246480,
                "load5":1.38
            },
            "dimensions":{
                "ip":"127.0.0.1"
            },
            "time":1569246480
        }
        """
        self.inputs[item.id] = []
        if inputs is not None:
            self.inputs[item.id].extend(inputs)
            return
        # pull data
        data_channel = key.DATA_LIST_KEY.get_key(strategy_id=self.strategy_id, item_id=item.id)
        client = key.DATA_LIST_KEY.client

        selected = acd_batch.enabled(self.strategy.items)
        if selected:
            batch = acd_batch.read(client, data_channel)
            if batch is not None:
                self.inputs[item.id] = [DataPoint(row, item) for row in batch]
                if batch:
                    client.ltrim(data_channel, 0, -len(batch) - 1)
                    self.acd_item_id = item.id
                self.is_busy = bool(client.llen(data_channel))
                self.acd_batch = True
                metrics.DETECT_PROCESS_DATA_COUNT.labels(strategy_id=metrics.TOTAL_TAG, type="pull").inc(len(batch))
                return

        total_points = client.llen(data_channel)
        assert settings.SQL_MAX_LIMIT > 0, "SQL_MAX_LIMIT should bigger than zero"
        offset = min([total_points, settings.SQL_MAX_LIMIT])
        if offset == 0:
            logger.info(f"[detect] strategy({self.strategy_id}) item({item.id}) 暂无待检测数据")
            return
        if offset == settings.SQL_MAX_LIMIT:
            self.is_busy = True
            logger.error(
                f"[detect] strategy({self.strategy_id}) item({item.id}) 待检测数据量达到配置值"
                f"(SQL_MAX_LIMIT){settings.SQL_MAX_LIMIT}，部分数据可能存在处理延时"
            )

        records = client.lrange(data_channel, -offset, -1)

        if selected:
            # Older records may precede a newly published timestamp during rollout.
            for index, raw in enumerate(reversed(records)):
                if acd_batch.has_header(raw):
                    if not index:
                        raise ValueError("ACD queue changed during read")
                    records = records[-index:]
                    offset = index
                    self.is_busy = self.acd_batch = True
                    break

        # 上报detect拉取数据量
        metrics.DETECT_PROCESS_DATA_COUNT.labels(strategy_id=metrics.TOTAL_TAG, type="pull").inc(len(records))

        unexpected_record_count = 0
        last_unexpected_record = None
        if records:
            client.ltrim(data_channel, 0, -offset - 1)
            # 队列左进右出，lrange 取出时需要做一次倒序才能保证先进先出
            for record in reversed(records):
                try:
                    data_point = DataPoint(json.loads(record), item)
                    # fill data point into inputs list
                    self.inputs[item.id].append(data_point)
                except ValueError:
                    unexpected_record_count += 1
                    last_unexpected_record = record
            if unexpected_record_count > 0:
                logger.error(
                    f"[detect] strategy({self.strategy_id}) item({item.id}) 发现非期望格式的待检测数据{unexpected_record_count}条,"
                    f" 其中之一: {last_unexpected_record}"
                )

            logger.info(
                f"[detect] strategy({self.strategy_id}) item({item.id}) 拉取数据({len(self.inputs[item.id])})条"
            )

    def handle_data(self, item):
        # detect data
        data_points = self.inputs[item.id]
        if not data_points:
            self.bootstrap_new_series_empty_batch(item)
        self.outputs[item.id] = item.detect(data_points)

    @staticmethod
    def bootstrap_new_series_empty_batch(item):
        from alarm_backends.service.detect.strategy.new_series import NewSeries

        NewSeries.bootstrap_empty_batch(item)

    def push_data(self):
        current_time = time.time()
        max_latency = 0
        for data_points in self.outputs.values():
            for data_point in data_points:
                if not data_point["data"].get("access_time"):
                    # 拿不到上一级记录的时间，忽略
                    continue
                latency = current_time - data_point["data"]["access_time"]
                # SLI(detect) - 记录当前处理时间，用于 SLI 统计各模块间处理延迟场景
                data_point["data"]["detect_time"] = current_time
                if latency > max_latency:
                    max_latency = latency

        # 检测延迟指标，按处理频率进行上报， 不再以数据量频率进行上报
        metrics.DETECT_PROCESS_LATENCY.labels(strategy_id=metrics.TOTAL_TAG).observe(max_latency)
        if max_latency > 60:
            logger.warning(
                "[access to detect]big latency %s,  strategy(%s)",
                max_latency,
                self.strategy_id,
            )
            metrics.PROCESS_BIG_LATENCY.labels(
                strategy_id=self.strategy_id,
                module="access_detect",
                bk_biz_id=self.strategy.bk_biz_id,
                strategy_name=self.strategy.name,
            ).observe(max_latency)
        inline_trigger_enabled = (
            settings.ENABLE_DETECT_INLINE_TRIGGER
            if self.inline_trigger_enabled is None
            else self.inline_trigger_enabled
        )
        self.inline_trigger_items = (
            [item.id for item in self.strategy.items if self.outputs.get(item.id)] if inline_trigger_enabled else []
        )
        # 内联路径先只写异常详情；抢 Trigger 锁失败时再由 run_inline_trigger() 补写信号。
        if self.acd_item_id is not None:
            anomaly_count = acd_batch.publish(self.strategy_id, self.acd_item_id, self.outputs[self.acd_item_id])
            if not anomaly_count:
                self.inline_trigger_items = []
            elif not inline_trigger_enabled:
                self.publish_anomaly_signals([f"{self.strategy_id}.{self.acd_item_id}"])
        else:
            anomaly_count = self.push_abnormal_data(
                self.outputs,
                self.strategy_id,
                publish_signal=not inline_trigger_enabled,
            )
        if anomaly_count > 1000:
            # 获取 Redis 节点信息（带异常处理）
            try:
                cache_node = get_node_by_strategy_id(int(self.strategy_id))
                redis_node = cache_node.node_alias or f"{cache_node.host}:{cache_node.port}"
            except Exception:
                redis_node = "unknown"  # 异常情况下使用默认值

            # 记录异常数据量较大的策略信息
            metrics.PROCESS_OVER_FLOW.labels(
                module="detect",
                strategy_id=self.strategy_id,
                bk_biz_id=self.strategy.bk_biz_id,
                strategy_name=self.strategy.name,
                redis_node=redis_node,
            ).inc(anomaly_count)
        if any(self.inputs.values()):
            logger.info(f"[detect] strategy({self.strategy_id}) 异常检测完成: 异常记录数({anomaly_count})")
            metrics.DETECT_PROCESS_DATA_COUNT.labels(strategy_id=metrics.TOTAL_TAG, type="push").inc(anomaly_count)

    def double_check(self, item):
        """二次确认"""
        # 当不存在异常时跳过二次确认
        if not self.outputs[item.id]:
            return
        # 灰度入口提前（不再放到二次确认代码逻辑中）
        # 基于性能考虑，先将逻辑设置为：没配置灰度，则不开启二次确认。
        # 后续优化性能后，考虑默认开启全量二次确认。
        if int(self.strategy_id) not in get_double_check_sum_strategy_ids():
            return
        logger.info(f"[detect] strategy({self.strategy_id}) item({item.id}) 开始异常二次确认流程")
        item.double_check(outputs=self.outputs[item.id])

    def run_inline_trigger(self):
        from alarm_backends.service.trigger.runner import run_trigger_item
        from core.errors.alarm_backends import LockError

        for item_id in self.inline_trigger_items:
            try:
                run_trigger_item(self.strategy_id, item_id, executor="detect_inline")
            except LockError:
                self.publish_anomaly_signals([f"{self.strategy_id}.{item_id}"])
                logger.info(
                    "[detect inline trigger] strategy(%s), item(%s) is locked; signal published for trigger worker",
                    self.strategy_id,
                    item_id,
                )

    def process(self):
        with service_lock(key.SERVICE_LOCK_DETECT, strategy_id=self.strategy_id):
            start_at = time.time()
            logger.info(f"[detect][latency] strategy({self.strategy_id}) processing start")
            self.strategy.gen_strategy_snapshot()
            for item in self.strategy.items:
                self.pull_data(item)
                self.handle_data(item)
                try:
                    self.double_check(item)
                except Exception:
                    logger.exception("[detect] strategy(%s) 二次确认时发生异常，不影响告警主流程", self.strategy_id)

            self.push_data()
            end_at = time.time()
            logger.info(f"[detect][latency] strategy({self.strategy_id}) processing end in {end_at - start_at}")
            metrics.DETECT_PROCESS_TIME.labels(strategy_id=metrics.TOTAL_TAG).observe(end_at - start_at)
        self.run_inline_trigger()
