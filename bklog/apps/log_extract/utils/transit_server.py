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
from dataclasses import InitVar, dataclass

from django.conf import settings

from apps.log_commons.adapt_ipv6 import fill_bk_host_id, fill_ip_and_cloud_id


@dataclass
class TransitServer(object):
    ip: str
    target_dir: str
    bk_cloud_id: int
    bk_biz_id: InitVar[int] = None

    def __post_init__(self, bk_biz_id):
        # BKRepo 使用平台业务，普通链路使用自身的执行业务。
        if bk_biz_id is None:
            bk_biz_id = settings.BLUEKING_BK_BIZ_ID
        host_info = {"bk_cloud_id": self.bk_cloud_id, "ip": self.ip}
        if settings.ENABLE_DHCP:
            resolved = fill_bk_host_id(ip_list=[host_info], bk_biz_id=bk_biz_id)[0]
        else:
            resolved = fill_ip_and_cloud_id(ip_list=[host_info], bk_biz_id=bk_biz_id)[0]
        self.bk_host_id = resolved.get("bk_host_id", 0)
        self.bk_cloud_id = resolved.get("bk_cloud_id", self.bk_cloud_id)
