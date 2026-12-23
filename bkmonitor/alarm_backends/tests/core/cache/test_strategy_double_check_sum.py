"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import json

import fakeredis
import pytest

from alarm_backends.core.cache.strategy import StrategyCacheManager
from bkm_space.api import SpaceApi


@pytest.fixture
def cached(monkeypatch):
    """刷新策略 1、2、12 的缓存，返回写进缓存的内容"""
    cache = fakeredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr(StrategyCacheManager, "cache", cache)
    monkeypatch.setattr(
        SpaceApi, "list_spaces_dict", lambda: [{"bk_biz_id": 2, "bk_tenant_id": "system", "space_uid": "bkcc__2"}]
    )

    def refresh():
        StrategyCacheManager.refresh_strategy(
            [{"id": strategy_id, "bk_biz_id": 2, "items": []} for strategy_id in (1, 2, 12)]
        )
        return {
            strategy_id: json.loads(cache.get(StrategyCacheManager.CACHE_KEY_TEMPLATE.format(strategy_id=strategy_id)))
            for strategy_id in (1, 2, 12)
        }

    return refresh


@pytest.mark.parametrize("configured", [[2], ["7, 2"], "2", 2, [2, [1, 12, 3]]])
def test_only_listed_strategies_are_marked(cached, settings, configured):
    settings.DOUBLE_CHECK_SUM_STRATEGY_IDS = configured

    strategies = cached()

    assert strategies[2]["double_check_sum"] is True
    # 不在名单里的策略，缓存内容和原来一样
    unlisted = {"bk_biz_id": 2, "items": [], "bk_tenant_id": "system", "space_uid": "bkcc__2"}
    assert strategies[1] == {"id": 1, **unlisted}
    assert strategies[12] == {"id": 12, **unlisted}


@pytest.mark.parametrize("configured", [[], "", None, ["abc"]])
def test_no_strategy_is_marked_without_a_list(cached, settings, configured):
    settings.DOUBLE_CHECK_SUM_STRATEGY_IDS = configured

    assert all("double_check_sum" not in strategy for strategy in cached().values())


def test_mark_follows_the_list(cached, settings):
    settings.DOUBLE_CHECK_SUM_STRATEGY_IDS = [1, 2]
    assert cached()[1]["double_check_sum"] is True

    settings.DOUBLE_CHECK_SUM_STRATEGY_IDS = [2]
    strategies = cached()
    assert "double_check_sum" not in strategies[1]
    assert strategies[2]["double_check_sum"] is True
