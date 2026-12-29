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
NAMESPACE_DATA_SOURCE_ALIAS_MAX_LENGTH = 100
NAMESPACE_DATA_SOURCE_DESCRIPTION_MAX_LENGTH = 256


def build_namespace_description(name: str, name_en: str, prefix: str, suffix: str) -> str:
    """
    生成授权数据源的描述

    固定段（来源前缀与资源 ID 后缀）优先，名称其次，英文名按剩余预算截断且括号成对。

    :param name: 资源名称
    :param name_en: 资源英文名
    :param prefix: 来源前缀
    :param suffix: 资源 ID 后缀
    :return: 长度不超过 NAMESPACE_DATA_SOURCE_DESCRIPTION_MAX_LENGTH 的描述
    """
    budget = max(0, NAMESPACE_DATA_SOURCE_DESCRIPTION_MAX_LENGTH - len(prefix) - len(suffix))
    display_name = name[:budget]
    remaining = budget - len(display_name)
    # 括号段至少需要「（」、1 个字符的英文名和「）」，放不下时整段省略
    bracket = ""
    if name and name_en and remaining >= 3:
        bracket = f"（{name_en[: remaining - 2]}）"
    return f"{prefix}{display_name}{bracket}{suffix}"
