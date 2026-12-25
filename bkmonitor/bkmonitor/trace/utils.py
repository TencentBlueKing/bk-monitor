# -*- coding: utf-8 -*-
"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""
import json
import re
from typing import Any

from opentelemetry.trace import Span

# 参数最大字符限制
MAX_PARAMS_SIZE = 10000


def jsonify(data: Any) -> str:
    """尝试将数据转为 JSON 字符串"""
    try:
        return json.dumps(data)
    except (TypeError, ValueError):
        if isinstance(data, dict):
            return json.dumps({k: v for k, v in data.items() if not v or isinstance(v, (str, int, float, bool))})
        if isinstance(data, bytes):
            try:
                return data.decode('utf-8')
            except UnicodeDecodeError:
                return str(data)
        return str(data)


# 蓝鲸各接口成功时返回的 code 不一致：ESB 为 0，经 API 网关的监控接口为 200，数据平台为 1500200，
# 但都带布尔的 result。只按 code 判定会把成功调用记为错误，所以优先看 result。
SUCCESS_CODES = frozenset({"0", "00", "200"})


def is_blueking_success(result: dict) -> bool:
    """蓝鲸接口 JSON 响应是否成功：有布尔 result 时以它为准，否则按 code 判定。"""
    flag = result.get("result")
    if isinstance(flag, bool):
        return flag
    return str(result.get("code", 0)) in SUCCESS_CODES


def encodable(value: Any) -> Any:
    """把字符串里不成对的代理字符（JSON 里被截断的 emoji 转义，如 "\\ud83d"）换成 ?，其他值原样返回。

    这种字符不能编码成 UTF-8：写进属性，导出时丢掉该属性；写进状态描述，同一批 span 全部导出失败。
    """
    return value.encode("utf-8", "replace").decode("utf-8") if isinstance(value, str) else value


# trace 存储按天建索引，同一个属性在一个索引里只能有一种类型，http.response.code 是整数。
# 写入非数字的码（如 AI 接口成功时的 "success"、失败时的 "model_not_found"）会让整条 span 被拒收。
INTEGER_CODE_PATTERN = re.compile(r"-?[0-9]{1,18}")
MAX_CODE_TEXT_SIZE = 128


def set_response_code(span: Span, code: Any) -> None:
    """记录接口返回的业务码：整数写 http.response.code，其他值写 http.response.code_text。"""
    if code is None or code == "":
        return
    if not isinstance(code, bool) and INTEGER_CODE_PATTERN.fullmatch(str(code)):
        span.set_attribute("http.response.code", int(code))
    else:
        span.set_attribute("http.response.code_text", encodable(str(code)[:MAX_CODE_TEXT_SIZE]))
