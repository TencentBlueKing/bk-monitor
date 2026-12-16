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

from django.db import models


class BCSLabel(models.Model):
    # hash_id 是 md5(key:value)，已唯一标识区分大小写的 K8s 标签；
    # 不在 key/value 上建唯一约束，MySQL 默认排序规则不区分大小写，会把 Helm/helm 判成重复。
    hash_id = models.CharField(max_length=64, primary_key=True)
    key = models.CharField(max_length=127)
    value = models.CharField(max_length=127)
