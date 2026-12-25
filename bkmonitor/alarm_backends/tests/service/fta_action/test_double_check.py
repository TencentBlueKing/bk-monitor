"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import pytest

from alarm_backends.service.fta_action.double_check import DoubleCheckHandler
from bkmonitor.documents import AlertDocument, EventDocument
from constants.action import NoticeWay


@pytest.mark.parametrize(
    "others,degraded_to,receivers",
    [
        ({}, NoticeWay.SMS, {"admin", "andy"}),
        ({NoticeWay.WX_BOT: ["chat_1"]}, NoticeWay.SMS, {"admin", "andy"}),
        ({NoticeWay.WX_BOT: ["chat_1"], NoticeWay.MAIL: ["lisa"]}, NoticeWay.MAIL, {"admin", "andy", "lisa"}),
        ({NoticeWay.WEIXIN: ["lisa"], NoticeWay.MAIL: ["lisa"]}, NoticeWay.WEIXIN, {"admin", "andy", "lisa"}),
    ],
)
def test_voice_of_suspected_alert_goes_to_a_way_that_reaches_people(others, degraded_to, receivers):
    alert = AlertDocument(
        event=EventDocument(tags=[{"key": "__double_check_result", "value": "SUSPECTED_MISSING_POINTS"}])
    )
    notify_info = {NoticeWay.VOICE: [["admin", "andy"]], **{way: list(users) for way, users in others.items()}}

    DoubleCheckHandler(alert).handle(inputs={"notify_info": notify_info})

    assert set(notify_info.pop(degraded_to)) == receivers
    # 其余渠道不变，群机器人的接收方仍只有群 ID
    assert notify_info == {way: users for way, users in others.items() if way != degraded_to}
