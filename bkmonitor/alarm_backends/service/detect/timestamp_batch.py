"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from collections import defaultdict

from django.conf import settings

BATCH_FIELD = "__acd_timestamp__"


def enabled(strategy_id):
    return str(strategy_id) in {str(i) for i in settings.AIOPS_ACD_SINGLE_TIMESTAMP_STRATEGY_IDS}


def access_enabled(items):
    if not settings.AIOPS_ACD_SINGLE_TIMESTAMP_STRATEGY_IDS:
        return False
    selected = [item for item in items if enabled(item.strategy.id)]
    if not selected:
        return False
    if len(selected) != len(items):
        raise ValueError("Single-timestamp ACD must not share an access group with legacy strategies")
    for item in selected:
        if (
            len(item.strategy.items) != 1
            or not any(a["type"] == "AbnormalCluster" for a in item.algorithms)
            or not any(q.get("intelligent_detect", {}).get("use_sdk") for q in item.query_configs)
        ):
            raise ValueError("Single-timestamp mode requires one SDK ACD item per strategy")
    return True


def pack(item, changed, complete):
    # A late/new partition needs all peers, including already-seen partitions.
    timestamps = {record.time for record in changed}
    groups = defaultdict(list)
    for record in complete:
        if record.time in timestamps and record.is_retains[item.id] and not record.inhibitions[item.id]:
            groups[record.time].append(record.data)
    return [{BATCH_FIELD: timestamp, "records": records} for timestamp, records in sorted(groups.items())]


def is_packed(raw):
    prefix = '{"' + BATCH_FIELD + '":'
    return raw.startswith(prefix.encode() if isinstance(raw, bytes) else prefix)


def unpack(payload):
    if not isinstance(payload, dict) or BATCH_FIELD not in payload:
        raise ValueError("Drain legacy ACD data before enabling single-timestamp mode")
    records = payload.get("records")
    if (
        not isinstance(records, list)
        or not records
        or any(not isinstance(r, dict) or r.get("time") != payload[BATCH_FIELD] for r in records)
    ):
        raise ValueError("Invalid complete-timestamp ACD message; keep it in the queue")
    return records
