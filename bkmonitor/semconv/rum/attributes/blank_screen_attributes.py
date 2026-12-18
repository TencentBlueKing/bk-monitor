"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from django.utils.translation import gettext_lazy as _

from constants.otel_query import FieldTypeEnum
from semconv.rum import hover
from semconv.rum.field import FieldSpec
from semconv.rum.constants import BlankScreenPhase, BlankScreenReason

BLANK_SCREEN_PHASE = FieldSpec(
    field_name="blank_screen.phase",
    field_alias=_("白屏检测阶段"),
    option_values=BlankScreenPhase,
    extra_config={"hover": hover.BLANK_SCREEN_PHASE},
)
BLANK_SCREEN_REASON = FieldSpec(
    field_name="blank_screen.reason",
    field_alias=_("白屏判定依据"),
    option_values=BlankScreenReason,
    extra_config={"hover": hover.BLANK_SCREEN_REASON},
)
BLANK_SCREEN_EMPTY_RATIO = FieldSpec(field_name="blank_screen.empty_ratio", field_alias=_("空白点占比"))
BLANK_SCREEN_EMPTY_SAMPLE_COUNT = FieldSpec(
    field_name="blank_screen.empty_sample_count",
    field_alias=_("空白点数"),
    field_type=FieldTypeEnum.LONG.value,
)
BLANK_SCREEN_VALID_SAMPLE_COUNT = FieldSpec(
    field_name="blank_screen.valid_sample_count",
    field_alias=_("有效采样点数"),
    field_type=FieldTypeEnum.LONG.value,
    extra_config={"hover": hover.BLANK_SCREEN_VALID_SAMPLE_COUNT},
)
BLANK_SCREEN_ID = FieldSpec(field_name="blank_screen.id", field_alias=_("白屏 ID"))
