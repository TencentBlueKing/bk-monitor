"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

"""Access boundary for opt-in ACD windows; never feed sliced peer populations."""

from django.conf import settings

from alarm_backends.core.cache import key
from alarm_backends.service.detect.group_batch import (
    GroupBatchError,
    build_windows,
    configured,
    group_key,
    validate_item,
)
from alarm_backends.service.detect.group_batch_store import WindowStore


def grouped_access(items):
    if not settings.AIOPS_ACD_GROUP_TASK_STRATEGY_IDS:
        return False
    selected = [item for item in items if configured(item.strategy.id)]
    if not selected:
        return False
    if len(selected) != len(items):
        raise GroupBatchError("Opt-in ACD queries must not share an access group with legacy strategies")
    for item in selected:
        validate_item(item)
    return True


def enqueue_records(item, changed, all_records):
    validate_item(item)
    if getattr(item.query, "is_partial", False):
        raise GroupBatchError("Partial query cannot establish a complete partition comparison group")
    old_key = key.DATA_LIST_KEY.get_key(strategy_id=item.strategy.id, item_id=item.id)
    if key.DATA_LIST_KEY.client.llen(old_key):
        raise GroupBatchError("Legacy ACD data must drain before enabling grouped tasks")
    changed_groups = {group_key(record.data) for record in changed}
    # A corrected partition must be compared with all peers in this query,
    # including peers already present in the access duplicate cache.
    records = [
        record.data
        for record in all_records
        if group_key(record.data) in changed_groups and record.is_retains[item.id] and not record.inhibitions[item.id]
    ]
    windows = build_windows(item, records)
    store = WindowStore(item.strategy.id, item.id)
    for window in windows:
        store.enqueue(window)


def access_cursor(items, default):
    values = []
    for item in items:
        store = WindowStore(item.strategy.id, item.id)
        cursor = store.prefix + ".access-cursor"
        # Preserve the original start even when backpressure lasts beyond the
        # legacy 30-minute checkpoint floor. This cursor has no expiry.
        store.client.set(cursor, default, nx=True)
        values.append(int(store.client.get(cursor)))
    return min(values)


def advance_access_cursor(items, timestamp):
    for item in items:
        store = WindowStore(item.strategy.id, item.id)
        store.client.eval(
            "if tonumber(redis.call('GET', KEYS[1]) or '0') < tonumber(ARGV[1]) "
            "then redis.call('SET', KEYS[1], ARGV[1]) end; return 1",
            1,
            store.prefix + ".access-cursor",
            timestamp,
        )
