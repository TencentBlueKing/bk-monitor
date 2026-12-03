"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

"""Durable ACD work, bounded by complete comparison groups rather than point slices.

The opt-in path only distributes predictions. Existing detector/threshold composition
still consumes a complete timestamp after every prediction has succeeded.
"""

import copy
import hashlib
import json
from collections import defaultdict

from django.conf import settings

GROUP_FIELDS = ("cluster", "logical_tag")
PARTITION_FIELD = "partition_id"
GROUPS_PER_TASK = 64
POINTS_PER_TASK = 4096
POINTS_PER_WINDOW = 100000
MAX_WINDOW_BYTES = 32 * 1024 * 1024
MAX_PENDING_WINDOWS = 30
MAX_INFLIGHT = 8
LEASE_SECONDS = 120
DONE_TTL = 86400


class GroupBatchError(RuntimeError):
    pass


def dumps(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def digest(value):
    return hashlib.sha256(dumps(value).encode()).hexdigest()


def configured(strategy_id):
    return str(strategy_id) in {str(x) for x in settings.AIOPS_ACD_GROUP_TASK_STRATEGY_IDS}


def validate_item(item):
    """Fail closed on configuration drift instead of silently changing algorithms."""
    algorithms = item.algorithms
    acd = [a for a in algorithms if a["type"] == "AbnormalCluster"]
    if (
        len(item.strategy.items) != 1
        or len(acd) != 1
        or any(a["type"] not in {"AbnormalCluster", "Threshold"} for a in algorithms)
        or len({a["level"] for a in algorithms}) != 1
        or set(acd[0]["config"].get("group", [])) != set(GROUP_FIELDS)
        or len(item.query_configs) != 1
        or not item.query_configs[0].get("intelligent_detect", {}).get("use_sdk")
    ):
        raise GroupBatchError("Unsupported configuration for grouped ACD tasks")
    return acd[0]


def config_digest(item):
    # Runtime query enrichment and cache refresh timestamps are not detection policy.
    return digest(
        {
            "item": item.id,
            "algorithms": item.algorithms,
            "connectors": dict(item.algorithm_connectors),
            "queries": item.query_configs,
            "expression": item.expression,
            "functions": item.functions,
            "detects": item.strategy.config.get("detects", []),
        }
    )


def request_key(request):
    content = {k: request[k] for k in ("data", "dimensions", "predict_args", "bk_tenant_id")}
    content["data"] = sorted(content["data"], key=lambda row: row["__index__"])
    return digest(content)


def group_key(record):
    dims = record["dimensions"]
    if set(record["dimension_fields"]) != {*GROUP_FIELDS, PARTITION_FIELD}:
        raise GroupBatchError("Expected cluster, logical_tag and partition_id dimensions")
    return (int(record["time"]), *(dims[field] for field in GROUP_FIELDS))


def build_windows(item, records):
    algorithm = validate_item(item)
    by_time = defaultdict(dict)
    for record in records:
        group_key(record)
        by_time[int(record["time"])][record["record_id"]] = record
    windows = []
    for timestamp, unique in sorted(by_time.items()):
        points = list(unique.values())
        if len(points) > POINTS_PER_WINDOW:
            raise GroupBatchError("ACD timestamp exceeds the bounded finalization limit")
        groups = defaultdict(list)
        for record in points:
            groups[group_key(record)].append(record)
        requests = []
        for group, members in groups.items():
            if len(members) > POINTS_PER_TASK:
                raise GroupBatchError("One comparison group exceeds the task limit; refusing to split partitions")
            requests.append(
                {
                    "dimensions": dict(zip(GROUP_FIELDS, group[1:])),
                    "data": [
                        {
                            "__index__": r["record_id"],
                            "value": r["value"],
                            "timestamp": timestamp * 1000,
                            PARTITION_FIELD: r["dimensions"][PARTITION_FIELD],
                        }
                        for r in members
                    ],
                    "predict_args": {
                        "nsigma": algorithm["config"].get("args", {}).get("$sensitivity", 5),
                        "cluster": PARTITION_FIELD,
                    },
                    "bk_tenant_id": item.bk_tenant_id,
                }
            )
        chunks, chunk, point_count = [], [], 0
        for request in requests:
            count = len(request["data"])
            if chunk and (len(chunk) >= GROUPS_PER_TASK or point_count + count > POINTS_PER_TASK):
                chunks.append(chunk)
                chunk, point_count = [], 0
            chunk.append(request)
            point_count += count
        if chunk:
            chunks.append(chunk)
        # Access timestamps vary on replay; they must not change the work identity.
        fingerprint = digest({"config": config_digest(item), "requests": sorted(request_key(r) for r in requests)})
        window = {
            "timestamp": timestamp,
            "item_id": item.id,
            "config": config_digest(item),
            "records": points,
            "chunks": chunks,
            "fingerprint": fingerprint,
        }
        if len(dumps(window).encode()) > MAX_WINDOW_BYTES:
            raise GroupBatchError("ACD timestamp exceeds the durable payload limit")
        windows.append(window)
    return windows


def validate_response(request, result):
    if not isinstance(result, list) or not result:
        raise GroupBatchError("Missing ACD prediction receipt")
    indexes = {r["__index__"] for r in request["data"]}
    if len(result) != len(indexes) or {r.get("__index__") for r in result if isinstance(r, dict)} != indexes:
        raise GroupBatchError("ACD receipt is missing or duplicating partitions")
    timestamp = request["data"][0]["timestamp"]
    for row in result:
        if (
            not isinstance(row, dict)
            or row.get("__index__") not in indexes
            or row.get("timestamp") != timestamp
            or row.get("is_anomaly") not in (True, False, 0, 1)
        ):
            raise GroupBatchError("ACD receipt does not belong to this group and timestamp")
        if row["is_anomaly"] and "cluster" not in row:
            raise GroupBatchError("Anomalous ACD receipt has no partition details")


class PredictionCache:
    def __init__(self, results):
        self.results = results
        self.failed = False

    def __call__(self, **request):
        try:
            # The existing adapter annotates returned rows in place.
            return copy.deepcopy(self.results[request_key(request)])
        except Exception:
            self.failed = True
            raise

    def check(self):
        if self.failed:
            raise GroupBatchError("Incomplete prediction cache; do not write normal results")
