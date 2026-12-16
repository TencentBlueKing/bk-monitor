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
from collections import defaultdict

from django.conf import settings

SIZE = "__acd_batch_size"


def enabled(items):
    ids = settings.ACD_SINGLE_TIMESTAMP_STRATEGY_IDS
    if not ids or len(items) != 1:
        return False
    item = items[0]
    if int(item.strategy.id) not in ids or len(item.strategy.items) != 1 or not item.strategy.use_api_sdk:
        return False
    types = {algorithm["type"] for algorithm in item.algorithms}
    return types in ({"AbnormalCluster"}, {"AbnormalCluster", "Threshold"})


def enqueue(pipeline, queue, records):
    by_time = defaultdict(list)
    for record in records:
        by_time[record.time].append(record.data)
    for stamp in sorted(by_time):
        rows = by_time[stamp]
        if len(rows) > settings.SQL_MAX_LIMIT:
            raise ValueError("ACD batch size exceeds SQL_MAX_LIMIT")
        # One LPUSH publishes all peers atomically. Old readers still see ordinary records.
        first = {SIZE: len(rows), **rows[0]}
        pipeline.lpush(queue, json.dumps(first), *(json.dumps(row) for row in rows[1:]))


def has_header(raw):
    prefix = '{"' + SIZE + '":'
    return raw.startswith(prefix.encode() if isinstance(raw, bytes) else prefix)


def read(client, queue):
    first = client.lindex(queue, -1)
    if first is None or not has_header(first):
        return None
    size = json.loads(first).get(SIZE)
    if size is None:
        return None
    if type(size) is not int or not 0 < size <= settings.SQL_MAX_LIMIT:
        raise ValueError("Invalid ACD batch size")
    rows = [json.loads(raw) for raw in reversed(client.lrange(queue, -size, -1))]
    if (
        len(rows) != size
        or rows[0].pop(SIZE, None) != size
        or any(SIZE in row or row["time"] != rows[0]["time"] for row in rows)
    ):
        raise ValueError("Incomplete ACD timestamp batch")
    return rows
