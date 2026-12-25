"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import pytest

from bkmonitor.strategy.double_check import parse_strategy_ids


@pytest.mark.parametrize(
    "value,strategy_ids,unknown",
    [
        ([2, 1], [2, 1], []),
        # 设置页：一次粘贴的内容整段存成一个元素
        (["1,2"], [1, 2], []),
        ([3, "1, 2", "2"], [3, 1, 2], []),
        (["1\n2"], [1, 2], []),
        # 环境变量
        ("1,2,", [1, 2], []),
        # 单个值、空名单
        (2, [2], []),
        ([], [], []),
        (None, [], []),
        ([2, None, ""], [2], []),
        # 认不出的只跳过它自己，原样返回
        ([1, "abc,2", "-3", "0"], [1, 2], ["abc", "-3", "0"]),
        ([2, [1, 8, 3]], [2], [[1, 8, 3]]),
        ([2, {"id": 8}], [2], [{"id": 8}]),
        ([2, False, 3, True], [2, 3], [False, True]),
        ([2, -1, 0], [2], [-1, 0]),
        ([1, 2.0], [1], [2.0]),
    ],
)
def test_parse_strategy_ids(value, strategy_ids, unknown):
    # 按 repr 比：False == 0、2.0 == 2，直接比分不出来
    assert repr(parse_strategy_ids(value)) == repr((strategy_ids, unknown))
