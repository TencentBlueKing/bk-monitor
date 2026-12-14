# -*- coding: utf-8 -*-
"""
Tencent is pleased to support the open source community by making BK-LOG 蓝鲸日志平台 available.
Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
BK-LOG 蓝鲸日志平台 is licensed under the MIT License.
License for BK-LOG 蓝鲸日志平台:
--------------------------------------------------------------------
Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
documentation files (the "Software"), to deal in the Software without restriction, including without limitation
the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software,
and to permit persons to whom the Software is furnished to do so, subject to the following conditions:
The above copyright notice and this permission notice shall be included in all copies or substantial
portions of the Software.
THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT
LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN
NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY,
WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE
SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
We undertake not to change the open source license (MIT license) applicable to the current version of
the project delivered to anyone in the future.
"""
from typing import Optional

from apps.log_desensitize.utils import expand_nested_data


def collect_field_texts_by_field(log: dict, fields: set[str]) -> dict[str, list[str]]:
    """按字段收集执行阶段实际会匹配的文本：展开后可寻址的字段值，每项独立成条。

    不使用祖先拼接文本，也不展开 JSON 字符串（执行阶段不展开），保证推荐与执行同语料。
    """

    flat = expand_nested_data(log)
    result: dict[str, list[str]] = {field: [] for field in fields}
    for path, value in flat.items():
        text = "" if value is None else str(value)
        parts = path.split(".")
        for index in range(1, len(parts) + 1):
            field = ".".join(parts[:index])
            if field in result:
                result[field].append(text)
    return result


def is_field_path_matched(field_name: str, match_fields: Optional[list[str]]) -> bool:
    """判断规则声明的字段名是否与配置字段精确相等。

    点号按普通字符处理，不按路径拆分；父字段规则不覆盖子字段，裸名也不匹配叶子。
    """
    if not match_fields:
        return False
    return any(candidate and field_name == candidate for candidate in match_fields)
