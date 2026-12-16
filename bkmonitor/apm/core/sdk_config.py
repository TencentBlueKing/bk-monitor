"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from typing import Annotated

from django.utils.translation import gettext as _
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from typing_extensions import Self

Name = Annotated[str, Field(min_length=1, max_length=255)]
Boundary = Annotated[float, Field(gt=0, allow_inf_nan=False)]


class _SDKModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class HistogramRule(_SDKModel):
    monitor_name: Name | None = None
    metric_name: Name
    buckets: list[Boundary] = Field(min_length=1, max_length=50)

    @model_validator(mode="after")
    def validate_rule(self) -> Self:
        if self.monitor_name is None and self.metric_name not in (
            "rpc_client_handled_seconds",
            "rpc_server_handled_seconds",
        ):
            raise ValueError(_("自定义指标必须指定 monitor_name"))
        if self.metric_name.endswith("_bucket"):
            raise ValueError(_("请填写不含 _bucket 后缀的基础指标名"))
        if any(left >= right for left, right in zip(self.buckets, self.buckets[1:])):
            raise ValueError(_("分桶边界必须严格递增"))
        return self


class RPCConfig(_SDKModel):
    histogram_buckets: list[HistogramRule] = Field(max_length=50)

    @field_validator("histogram_buckets")
    @classmethod
    def check_unique_metrics(cls, rules: list[HistogramRule]) -> list[HistogramRule]:
        if len({(rule.monitor_name, rule.metric_name) for rule in rules}) != len(rules):
            raise ValueError(_("monitor_name 和 metric_name 组合不能重复"))
        return rules


class SDKRemoteConfig(_SDKModel):
    """应用或服务的 SDK 配置。空分桶列表显式清空继承，不能在序列化时丢弃。"""

    rpc: RPCConfig
