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
import re
from typing import Any

from django.conf import settings

logger = logging.getLogger(__name__)

# 上次记过日志的认不出的内容。名单每次检测都会读，同样的内容一个进程只记一次
_reported_unknown: list[Any] = []


def parse_strategy_ids(value: Any) -> tuple[list[int], list[Any]]:
    """
    把配置里的策略 ID 名单规整成整数，返回（策略 ID，认不出的内容）。

    全局设置页把输入的内容按字符串保存，一次粘贴多个时整段存成一个元素，如 ["1,2", " 3"]；
    环境变量是逗号分隔的字符串；管理后台可能存成单个值。
    """
    strategy_ids: list[int] = []
    unknown: list[Any] = []
    for element in value if isinstance(value, list | tuple | set) else [value]:
        if isinstance(element, str):
            parts = [part for part in re.split(r"[,，、;；\s]+", element) if part]
        else:
            parts = [] if element is None else [element]
        for part in parts:
            matched = None if isinstance(part, bool) else re.fullmatch(r"0*([1-9][0-9]*)(\.0+)?", str(part))
            if matched is None:
                unknown.append(part)
            elif int(matched[1]) not in strategy_ids:
                strategy_ids.append(int(matched[1]))
    return strategy_ids, unknown


def get_double_check_sum_strategy_ids() -> list[int]:
    """求和二次确认名单（DOUBLE_CHECK_SUM_STRATEGY_IDS）里的策略 ID。认不出的跳过并记日志，不影响其余"""
    global _reported_unknown

    strategy_ids, unknown = parse_strategy_ids(settings.DOUBLE_CHECK_SUM_STRATEGY_IDS)
    if unknown != _reported_unknown:
        _reported_unknown = unknown
        if unknown:
            logger.warning("skip unknown strategy ids(%s) in DOUBLE_CHECK_SUM_STRATEGY_IDS", unknown)
    return strategy_ids
