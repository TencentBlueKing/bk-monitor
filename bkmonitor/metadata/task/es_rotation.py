"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import datetime
import logging
from collections import defaultdict

from bkmonitor.utils.common_utils import chunks
from metadata.models.storage import ES_NOT_FOUND

logger = logging.getLogger("metadata")

ROTATION_BATCH_SIZE = 12


def iter_rotation_batches(storages):
    groups = defaultdict(list)
    for storage in storages:
        groups[storage.bk_tenant_id, storage.storage_cluster_id].append(storage)
    for group in groups.values():
        # 两种索引命名共用一次 GET，为较长的表名预留请求行空间。
        for batch in chunks(group, ROTATION_BATCH_SIZE):
            try:
                snapshot = _read_rotation_batch(batch)
            except Exception:
                logger.exception("Cannot read ES rotation batch for cluster %s", batch[0].storage_cluster_id)
                snapshot = None
            for storage in batch:
                yield storage, snapshot


def _read_rotation_batch(batch):
    client = batch[0].get_client()
    patterns = [pattern for s in batch for pattern in (s.search_format_v2(), s.search_format_v1())]
    stats = client.indices.stats(
        index=",".join(patterns),
        metric="store",
        filter_path="_shards.failed,indices.*.primaries.store.size_in_bytes",
    )
    if stats["_shards"]["failed"]:
        return None

    # 按别名查所有绑定，包括指向该批受管索引以外的旧写绑定。
    names = [pattern for s in batch for pattern in (f"write_*_{s.index_name}", f"{s.index_name}_*_read")]
    try:
        raw_aliases = client.indices.get_alias(name=",".join(names))
    except ES_NOT_FOUND:
        raw_aliases = {}
    bindings = defaultdict(dict)
    for index, details in raw_aliases.items():
        for alias, options in details["aliases"].items():
            bindings[alias][index] = options

    return stats.get("indices", {}), bindings


def rotation_is_current(storage, snapshot):
    """只有索引和目标别名均无需处理时才跳过；读取不完整时由原流程重查。"""
    try:
        route = storage.bk_tenant_id, storage.storage_cluster_id, storage.table_id
        storage.refresh_from_db()
        if route != (storage.bk_tenant_id, storage.storage_cluster_id, storage.table_id):
            return False
        stats, bindings = snapshot
        for version, pattern in (("v2", storage.index_re_v2), ("v1", storage.index_re_v1)):
            matches = {name: row for name, row in stats.items() if pattern.fullmatch(name)}
            if matches:
                break
        else:
            return False
        latest = storage.latest_index_info(matches, version)
        now = storage.now
        if latest["datetime_object"] > now or storage.slice_gap < 0:
            return False
        index = storage.make_index_name(latest["datetime_object"], latest["index"], version)
        dates = {
            now.strftime(storage.date_format),
            (now + datetime.timedelta(minutes=storage.slice_gap)).strftime(storage.date_format),
        }
        for date in dates:
            write = bindings.get(f"write_{date}_{storage.index_name}", {})
            read = bindings.get(f"{storage.index_name}_{date}_read", {})
            if write != {index: {}} or read.get(index) != {}:
                return False
        return storage.index_rotation_reason(latest) is None
    except Exception:
        logger.exception("Cannot check ES rotation batch data for table %s", storage.table_id)
        return False
