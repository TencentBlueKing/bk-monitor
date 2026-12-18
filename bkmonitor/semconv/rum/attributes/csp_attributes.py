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
from semconv.rum.constants import CspDisposition
from semconv.rum.field import FieldSpec

CSP_EFFECTIVE_DIRECTIVE = FieldSpec(
    field_name="csp.effective_directive",
    field_alias=_("CSP 生效指令"),
    extra_config={"hover": hover.CSP_EFFECTIVE_DIRECTIVE},
)
CSP_BLOCKED_URI = FieldSpec(
    field_name="csp.blocked_uri",
    field_alias=_("CSP 违规目标"),
    extra_config={"hover": hover.CSP_BLOCKED_URI},
)
CSP_DISPOSITION = FieldSpec(
    field_name="csp.disposition",
    field_alias=_("CSP 处置方式"),
    option_values=CspDisposition,
    extra_config={"hover": hover.CSP_DISPOSITION},
)
CSP_VIOLATED_DIRECTIVE = FieldSpec(
    field_name="csp.violated_directive",
    field_alias=_("CSP 违规指令"),
    extra_config={"hover": hover.CSP_VIOLATED_DIRECTIVE},
)
CSP_SOURCE_FILE = FieldSpec(field_name="csp.source_file", field_alias=_("CSP 源文件"))
CSP_LINE_NUMBER = FieldSpec(
    field_name="csp.line_number", field_alias=_("CSP 行号"), field_type=FieldTypeEnum.LONG.value
)
CSP_COLUMN_NUMBER = FieldSpec(
    field_name="csp.column_number", field_alias=_("CSP 列号"), field_type=FieldTypeEnum.LONG.value
)
CSP_STATUS_CODE = FieldSpec(
    field_name="csp.status_code",
    field_alias=_("CSP 页面状态码"),
    field_type=FieldTypeEnum.LONG.value,
    extra_config={"hover": hover.CSP_STATUS_CODE},
)
CSP_ORIGINAL_POLICY = FieldSpec(field_name="csp.original_policy", field_alias=_("CSP 原始策略"))
