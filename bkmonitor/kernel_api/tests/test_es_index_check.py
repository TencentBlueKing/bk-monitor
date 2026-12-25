"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from datetime import datetime, timezone
from unittest import mock

import pytest

from kernel_api.rpc.functions.metadata import _build_es_index_check
from metadata.models import ESStorage

LATEST = "v2_2_bklog_check_20241016_1"
STALE = "v2_2_bklog_check_20241015_3"


@pytest.mark.parametrize(
    "hour,writing_index,expected_reasons",
    [
        # 02:00 时轮转已换日，数据还写前一天的别名
        (2, STALE, ["数据正在写入的写别名未指向最新索引"]),
        (2, None, ["数据正在写入的写别名不存在"]),
        (2, LATEST, []),
        # 数据也换日后，前一天的别名停在旧索引是正常的
        (9, STALE, []),
    ],
)
def test_index_check_covers_write_alias_in_use(settings, hour, writing_index, expected_reasons):
    settings.ES_STORAGE_OFFSET_HOURS = 8
    storage = ESStorage(
        table_id="2_bklog.check", need_create_index=True, slice_gap=1440, time_zone=0, date_format="%Y%m%d"
    )
    now = datetime(2024, 10, 16, hour, tzinfo=timezone.utc)
    bindings = {
        "write_20241016_2_bklog_check": LATEST,
        "2_bklog_check_20241016_read": LATEST,
        "write_20241015_2_bklog_check": writing_index,
    }

    def get_alias(name):
        if not bindings.get(name):
            raise RuntimeError("alias missing")
        return {bindings[name]: {}}

    storage.es_client = mock.Mock()
    storage.es_client.indices.get_alias.side_effect = get_alias
    storage.es_client.indices.get.return_value = {}
    storage.get_index_stats = mock.Mock(return_value=({}, "v2"))
    storage.current_index_info = mock.Mock(
        return_value={"datetime_object": now, "index": 1, "index_version": "v2", "size": 1}
    )
    storage.is_index_ready = mock.Mock(return_value=True)
    storage._should_create_index = mock.Mock(return_value=False)

    with mock.patch.object(ESStorage, "now", new_callable=mock.PropertyMock, return_value=now):
        check = _build_es_index_check(storage)["rotation_check"]

    assert check["abnormal_reasons"] == expected_reasons
    assert check["is_normal"] is (not expected_reasons)
