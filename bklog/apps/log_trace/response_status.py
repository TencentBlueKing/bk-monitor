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

import re
from typing import Any

from opentelemetry.trace import Span

# 蓝鲸各接口成功时返回的 code 不一致：ESB 为 0，经 API 网关的监控接口为 200，数据平台为 1500200，
# 但都带布尔的 result。只按 code 判定会把后两类成功调用记为错误，所以优先看 result。
SUCCESS_CODES = frozenset({"0", "00", "200"})


def is_blueking_success(result: dict) -> bool:
    """蓝鲸接口 JSON 响应是否成功：有布尔 result 时以它为准，否则按 code 判定。"""
    flag = result.get("result")
    if isinstance(flag, bool):
        return flag
    return str(result.get("code", 0)) in SUCCESS_CODES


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
        span.set_attribute("http.response.code_text", str(code)[:MAX_CODE_TEXT_SIZE])
