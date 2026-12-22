"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2026 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import fakeredis
import pytest

from alarm_backends.core.cache.key import NOTICE_VOICE_COLLECT_KEY
from alarm_backends.core.storage import redis_cluster
from alarm_backends.service.fta_action.notice.processor import ActionProcessor
from constants.action import NoticeWay


@pytest.fixture
def nodes(monkeypatch):
    # 0 为默认节点，两个策略分别路由到独立节点。
    clients = {sid: fakeredis.FakeRedis(decode_responses=True) for sid in (0, 1, 2)}
    proxy = redis_cluster.RedisProxy("service")
    monkeypatch.setattr(redis_cluster, "get_node_by_strategy_id", lambda sid: sid)
    monkeypatch.setattr(proxy, "get_client", clients.__getitem__)
    monkeypatch.setattr(NOTICE_VOICE_COLLECT_KEY, "_cache", proxy)
    return clients


def check(strategy_id, receivers, way=NoticeWay.VOICE):
    action = SimpleNamespace(
        id=strategy_id,
        es_action_id=str(strategy_id),
        strategy_id=strategy_id,
        signal="abnormal",
        bk_biz_id=1,
        alert_level=1,
    )
    processor = SimpleNamespace(
        action=action, notice_receivers=receivers, context={"alert": SimpleNamespace(common_dimensions=[])}
    )
    return ActionProcessor.need_send_notice(processor, way)


def test_voice_collect_across_shards(nodes):
    receivers = ["a", "b"]
    assert check(1, receivers) == (True, None)
    key = NOTICE_VOICE_COLLECT_KEY.get_key(receiver=receivers)
    assert 119 <= nodes[0].ttl(key) <= 120
    nodes[0].expire(key, 30)
    assert check(2, receivers) == (False, "1")
    assert 0 < nodes[0].ttl(key) <= 30
    nodes[0].expire(key, 0)
    assert check(2, receivers) == (True, None)


def test_concurrent_voice_collect(nodes):
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(check, [1, 2], [["a"], ["a"]]))
    assert results.count((True, None)) == 1
    winner = results.index((True, None)) + 1
    assert (False, str(winner)) in results


def test_voice_collect_preserves_receiver_order_and_channel(nodes):
    assert check(1, ["a", "b"]) == (True, None)
    assert check(1, ["b", "a"]) == (True, None)
    assert check(1, ["a", "c"]) == (True, None)
    assert check(1, ["a", "b"], NoticeWay.MAIL) == (True, None)
