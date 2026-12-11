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
import json
from typing import Any, Optional

from apps.log_desensitize.utils import _load_json_container, expand_nested_data


MAX_JSON_CONTAINER_BYTES = 65536
MAX_FIELD_PATH_DEPTH = 10


def _field_text(value: Any) -> str:
    """把字段值转换为可用于正则匹配的文本。"""

    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, default=str)
    return str(value)


def _collect_empty_nodes(data: dict, prefix: str, texts: dict[str, str]) -> None:
    """自底向上登记「子树中没有任何叶子值」的对象节点。"""

    def visit(node: dict, path: str) -> bool:
        """返回该节点的子树中是否存在非 dict 的叶子值。"""

        child_has_leaf = False
        for key, value in node.items():
            child_path = f"{path}.{key}" if path else key
            if not isinstance(value, dict):
                child_has_leaf = True
                continue
            if visit(value, child_path):
                child_has_leaf = True
        if not child_has_leaf and path and path not in texts:
            texts[path] = _field_text(node)
        return child_has_leaf

    visit(data, prefix)


def _walk_value(path: str, value: Any, texts: dict[str, str], depth: int) -> None:
    """按路径展开字段值，JSON object 字符串按容器解析，带深度与大小上限。"""

    if depth >= MAX_FIELD_PATH_DEPTH:
        return
    if isinstance(value, dict):
        for sub_key, sub_value in value.items():
            _walk_value(f"{path}.{sub_key}", sub_value, texts, depth + 1)
        return
    if isinstance(value, str) and len(value) <= MAX_JSON_CONTAINER_BYTES:
        container, failed = _load_json_container(value)
        if not failed and isinstance(container, dict):
            _walk_value(path, container, texts, depth + 1)
            return
    texts.setdefault(path, _field_text(value))


def collect_field_texts(log: dict, wanted_fields: Optional[set[str]] = None) -> dict[str, str]:
    """把一条日志规范化为字段路径到可匹配文本的映射。"""

    flat = expand_nested_data(log)
    texts = {key: _field_text(value) for key, value in flat.items()}
    for key, value in flat.items():
        # 已是点号路径的键本身可被推荐，展开其 JSON 串值会污染祖先聚合文本
        if "." not in key:
            _walk_value(key, value, texts, 0)
    leaves = dict(texts)
    parent_values: dict[str, list] = {}
    for key, value in leaves.items():
        parts = key.split(".")
        for index in range(1, len(parts)):
            parent = ".".join(parts[:index])
            parent_values.setdefault(parent, []).append(value)
    for parent, values in parent_values.items():
        if parent in texts:
            continue
        if wanted_fields is not None and parent not in wanted_fields:
            continue
        texts[parent] = " ".join(values)
    _collect_empty_nodes(log, "", texts)
    return texts


def is_field_path_matched(field_name: str, match_fields: Optional[list[str]]) -> bool:
    """判断规则声明的字段名是否与配置字段精确相等。

    点号按普通字符处理，不按路径拆分；父字段规则不覆盖子字段，裸名也不匹配叶子。
    """
    if not match_fields:
        return False
    return any(candidate and field_name == candidate for candidate in match_fields)
