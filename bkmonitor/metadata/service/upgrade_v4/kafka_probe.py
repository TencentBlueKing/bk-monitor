"""按 GSE 实际路由只读抽查每个 Kafka 分区，不加入或提交业务消费组。"""

import json
import time

from django.conf import settings

from core.drf_resource import api


def source_connection(data_id):
    from bkmonitor.utils.user import single_tenant_backend_username
    from metadata import config

    operation = {"operator_name": single_tenant_backend_username(settings.COMMON_USERNAME)}
    routes = api.gse.query_route(
        condition={"channel_id": data_id, "plat_name": config.DEFAULT_GSE_API_PLAT_NAME}, operation=operation
    )
    targets = [
        route for entry in routes if entry for route in entry.get("route", []) if "kafka" in route.get("stream_to", {})
    ]
    if len(targets) != 1:
        raise ValueError("GSE Kafka 路由缺失或有多个目标，无法确认输入范围")
    target = targets[0]
    topic = target.get("stream_to", {}).get("kafka", {}).get("topic_name")
    stream_id = target.get("stream_to", {}).get("stream_to_id")
    if not topic or not stream_id:
        raise ValueError("GSE 路由缺少 Kafka topic 或 stream_to_id")
    streams = api.gse.query_stream_to(
        condition={"stream_to_id": stream_id, "plat_name": config.DEFAULT_GSE_API_PLAT_NAME}, operation=operation
    )
    kafka = next((entry["kafka"] for entry in streams if entry.get("kafka", {}).get("storage_address")), None)
    if not kafka:
        raise ValueError("GSE Kafka 连接信息缺失")
    servers = [f"{address['ip']}:{address['port']}" for address in kafka["storage_address"]]
    options = {
        "bootstrap.servers": ",".join(servers),
        "group.id": "bkmonitor-upgrade-read-only",
        "enable.auto.commit": False,
        "enable.auto.offset.store": False,
        "allow.auto.create.topics": False,
    }
    if kafka.get("sasl_username"):
        options.update(
            {
                "security.protocol": kafka.get("security_protocol") or config.KAFKA_SASL_PROTOCOL,
                "sasl.mechanisms": kafka.get("sasl_mechanisms") or config.KAFKA_SASL_MECHANISM,
                "sasl.username": kafka["sasl_username"],
                "sasl.password": kafka["sasl_passwd"],
            }
        )
    return topic, options


def tail_partitions(data_id, *, timeout=5):
    """每个非空分区取末尾一条；超时、解码或元数据失败均报错，不伪装成空输入。"""
    from confluent_kafka import Consumer, KafkaException, TopicPartition

    topic, options = source_connection(data_id)
    consumer = Consumer(options)
    try:
        metadata = consumer.list_topics(topic, timeout=timeout)
        info = metadata.topics.get(topic)
        if info is None or info.error:
            raise ValueError("Kafka topic 元数据不可用")
        if not info.partitions:
            raise ValueError("Kafka topic 没有可查询分区")
        samples = []
        for partition in sorted(info.partitions):
            tp = TopicPartition(topic, partition)
            low, high = consumer.get_watermark_offsets(tp, timeout=timeout, cached=False)
            if high <= low:
                continue
            # 手动 assign，不 subscribe，不加入业务消费组；不保存或提交 offset。
            consumer.assign([TopicPartition(topic, partition, high - 1)])
            deadline = time.monotonic() + timeout
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("Kafka 非空分区末尾样本读取超时")
                message = consumer.poll(remaining)
                if message is None:
                    raise TimeoutError("Kafka 非空分区末尾样本读取超时")
                if message.error():
                    raise KafkaException(message.error())
                if message.partition() == partition and message.offset() >= high - 1:
                    samples.append(json.loads(message.value()))
                    break
        return samples
    finally:
        consumer.close()
