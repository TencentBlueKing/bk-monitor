"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from typing import Any

from django.conf import settings


def parse_strategy_ids(value: Any) -> tuple[list[int], list[Any]]:
    """
    把配置里存的策略 ID 名单读成整数，返回（策略 ID，认不出的内容）。

    全局设置页把一次粘贴的内容整段存成一个字符串，如 ["1,2"]；环境变量是 "1,2"；也可能直接存了单个值。
    策略 ID 是正整数，嵌套列表、布尔、小数这些都算认不出，不去猜里面的数字。
    """
    strategy_ids: list[int] = []
    unknown: list[Any] = []
    for element in value if isinstance(value, list) else [value]:
        parts = element.replace(",", " ").split() if isinstance(element, str) else [element]
        for part in parts:
            strategy_id = int(part) if isinstance(part, str) and part.isdecimal() else part
            if type(strategy_id) is int and strategy_id > 0:
                strategy_ids.append(strategy_id)
            elif part is not None:
                unknown.append(part)
    return list(dict.fromkeys(strategy_ids)), unknown


def get_double_check_sum_strategy_ids() -> list[int]:
    """求和二次确认名单（DOUBLE_CHECK_SUM_STRATEGY_IDS）里的策略 ID，认不出的跳过"""
    return parse_strategy_ids(settings.DOUBLE_CHECK_SUM_STRATEGY_IDS)[0]
