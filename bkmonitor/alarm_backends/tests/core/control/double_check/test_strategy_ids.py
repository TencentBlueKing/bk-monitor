"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import logging

import pytest

from bkmonitor.strategy import double_check


@pytest.fixture(autouse=True)
def nothing_reported(monkeypatch):
    monkeypatch.setattr(double_check, "_reported_unknown", [])


@pytest.mark.parametrize(
    "value",
    [
        [1, 2, 3],
        ["1", "2", "3"],
        "1,2,3",
        "1,2,3,",
        # 设置页一次粘贴多个，整段存成一个元素
        ["1,2,3"],
        ["1, 2", " 3 "],
        ["1\n2\n3"],
        ["1，2 3"],
        ["1、2;3"],
        [1, "2", "3", 2, None, ""],
        [1.0, 2, "3"],
    ],
)
def test_every_saved_form_is_the_same_list(value):
    assert double_check.parse_strategy_ids(value) == ([1, 2, 3], [])


@pytest.mark.parametrize("value", [None, "", [], [""], " , "])
def test_empty_list(value):
    assert double_check.parse_strategy_ids(value) == ([], [])


@pytest.mark.parametrize("value", [2, "2", 2.0])
def test_single_value(value):
    assert double_check.parse_strategy_ids(value) == ([2], [])


@pytest.mark.parametrize("unknown", ["abc", "-1", "0", "1.5", -1, 0, 1.5, True, {"id": 1}, [1]])
def test_unknown_element_is_skipped_alone(unknown):
    assert double_check.parse_strategy_ids([1, unknown, "3"]) == ([1, 3], [unknown])


def test_unknown_elements_are_logged_once_until_they_change(settings, caplog):
    caplog.set_level(logging.WARNING, logger=double_check.logger.name)

    for value in (["2,abc"], ["2,abc"], [2], ["2,abc"], [2, "x"]):
        settings.DOUBLE_CHECK_SUM_STRATEGY_IDS = value
        assert double_check.get_double_check_sum_strategy_ids() == [2]

    logged = [record.getMessage() for record in caplog.records]
    assert len(logged) == 3
    assert "abc" in logged[0] and "abc" in logged[1] and "x" in logged[2]
