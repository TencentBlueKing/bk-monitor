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
from semconv.rum import composite, hover
from semconv.rum.constants import WebSocketErrorPhase, WebSocketPhase
from semconv.rum.field import FieldSpec

WEBSOCKET_PHASE = FieldSpec(
    field_name="websocket.phase",
    field_alias=_("连接阶段"),
    option_values=WebSocketPhase,
    extra_config={"hover": hover.WEBSOCKET_PHASE, "composite": composite.WEBSOCKET_PHASE},
)
WEBSOCKET_CONNECTION_ID = FieldSpec(field_name="websocket.connection.id", field_alias=_("连接 ID"))
WEBSOCKET_ERROR_PHASE = FieldSpec(
    field_name="websocket.error.phase",
    field_alias=_("出错阶段"),
    option_values=WebSocketErrorPhase,
    extra_config={"hover": hover.WEBSOCKET_ERROR_PHASE},
)
WEBSOCKET_CLOSE_CODE = FieldSpec(
    field_name="websocket.close.code",
    field_alias=_("关闭码"),
    field_type=FieldTypeEnum.LONG.value,
    extra_config={"hover": hover.WEBSOCKET_CLOSE_CODE},
)
WEBSOCKET_CLOSE_WAS_CLEAN = FieldSpec(
    field_name="websocket.close.was_clean",
    field_alias=_("是否正常关闭"),
    field_type=FieldTypeEnum.BOOLEAN.value,
    extra_config={"hover": hover.WEBSOCKET_CLOSE_WAS_CLEAN},
)
WEBSOCKET_CLOSE_REASON = FieldSpec(field_name="websocket.close.reason", field_alias=_("关闭原因"))
