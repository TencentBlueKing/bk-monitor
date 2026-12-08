"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import time
from types import SimpleNamespace
from unittest import mock

import pytest

from alarm_backends.core.cache import key
from alarm_backends.core.storage import redis_cluster
from alarm_backends.service.alert.manager.checker.recover import RecoverStatusChecker
from alarm_backends.service.alert.manager.checker.utils import terminate_new_series_lifecycle_state
from alarm_backends.service.detect import DataPoint
from alarm_backends.service.detect.strategy.new_series import NewSeries
from bkmonitor.utils.common_utils import count_md5
from constants.data_source import DataSourceLabel, DataTypeLabel

ITEM_ID = 1
AGG_DIMENSION = ["bk_target_ip", "bk_target_cloud_id"]

# 每个测试用唯一 strategy_id 隔离 Redis key（fakeredis 全会话共享单实例，状态跨测试持久）
_UID = [8000]


@pytest.fixture(autouse=True)
def _isolate_keys():
    _UID[0] += 1
    # use_fake_cache_router() 会改写 redis_cluster 的三个进程级全局；这里 setup 存旧值、teardown 恢复，
    # 避免泄漏到后续用例(同一 pytest 进程共享模块状态)形成顺序依赖或掩盖真实路由问题。
    saved = (
        redis_cluster.DEFAULT_NODE,
        redis_cluster.STRATEGY_ROUTER_CACHE,
        redis_cluster.STRATEGY_NODE_MAP,
    )
    use_fake_cache_router()
    yield
    (
        redis_cluster.DEFAULT_NODE,
        redis_cluster.STRATEGY_ROUTER_CACHE,
        redis_cluster.STRATEGY_NODE_MAP,
    ) = saved


def make_item(
    strategy_id=None,
    item_id=ITEM_ID,
    agg_dimension=None,
    agg_interval=60,
    ns_configs=None,
    data_source_label=None,
    data_type_label=None,
):
    item = mock.MagicMock()
    item.strategy.id = _UID[0] if strategy_id is None else strategy_id
    item.id = item_id
    item.query_configs = [
        {
            "agg_dimension": AGG_DIMENSION if agg_dimension is None else agg_dimension,
            "agg_interval": agg_interval,
            "data_source_label": data_source_label,
            "data_type_label": data_type_label,
        }
    ]
    # item.algorithms 必须是真实 list(检测器写侧据此取 max(detect_range)/max(max_series))
    item.algorithms = [{"type": "NewSeries", "config": c} for c in (ns_configs or [default_config()])]
    item.query.is_partial = False
    # 让 _new_series_cache 这类动态属性走真实 dict，而非 MagicMock 自动属性
    item._new_series_cache = None
    item.name = "new-series-item"
    return item


def make_dp(fingerprint, timestamp, item, value=1, is_partial=False):
    accessed_data = {
        "value": value,
        "values": {"_result_": value},
        "time": timestamp,
        "record_id": f"{fingerprint}.{timestamp}",
    }
    if is_partial:
        accessed_data["is_partial"] = True
    dp = DataPoint(
        accessed_data=accessed_data,
        item=item,
    )
    return dp


def default_config(detect_range=86400, effective_delay=86400, max_series=100000, threshold=0, alert_mode=None):
    config = {
        "detect_range": detect_range,
        "effective_delay": effective_delay,
        "max_series": max_series,
        "threshold": threshold,
    }
    if alert_mode is not None:
        config["alert_mode"] = alert_mode
    return config


def signature(item):
    return count_md5(sorted(item.query_configs[0]["agg_dimension"]))


def seed_learned(item, ago=10):
    """把 learn_start 预置为很久以前，模拟宽限期已过(非冷启动)。"""
    sig = signature(item)
    learn_key = key.NEW_SERIES_LEARN_START_KEY.get_key(
        strategy_id=item.strategy.id, item_id=item.id, dimension_signature=sig
    )
    key.NEW_SERIES_LEARN_START_KEY.client.set(learn_key, int(time.time()) - 86400 - ago)


def seen_score(item, fingerprint, threshold=0):
    sig = signature(item)
    if threshold == 0:
        seen_key = key.NEW_SERIES_SEEN_KEY.get_key(
            strategy_id=item.strategy.id, item_id=item.id, dimension_signature=sig
        )
        cache_key = key.NEW_SERIES_SEEN_KEY
    else:
        seen_key = key.NEW_SERIES_THRESHOLD_SEEN_KEY.get_key(
            strategy_id=item.strategy.id,
            item_id=item.id,
            dimension_signature=sig,
            threshold=NewSeries.threshold_token(threshold),
        )
        cache_key = key.NEW_SERIES_THRESHOLD_SEEN_KEY
    return cache_key.client.zscore(seen_key, fingerprint)


def active_score(item, fingerprint, threshold=0, detect_range=86400, level=0):
    active_key = NewSeries.active_state_key(
        strategy_id=item.strategy.id,
        item_id=item.id,
        dimension_signature=signature(item),
        threshold=threshold,
        detect_range=detect_range,
        level=level,
    )
    return key.NEW_SERIES_ACTIVE_KEY.client.zscore(active_key, fingerprint)


def active_count(item, threshold=0, detect_range=86400, level=0):
    active_key = NewSeries.active_state_key(
        strategy_id=item.strategy.id,
        item_id=item.id,
        dimension_signature=signature(item),
        threshold=threshold,
        detect_range=detect_range,
        level=level,
    )
    return key.NEW_SERIES_ACTIVE_KEY.client.zcard(active_key)


def terminated_score(item, fingerprint, threshold=0, detect_range=86400, level=0):
    terminated_key = NewSeries.terminated_state_key(
        strategy_id=item.strategy.id,
        item_id=item.id,
        dimension_signature=signature(item),
        threshold=threshold,
        detect_range=detect_range,
        level=level,
    )
    return key.NEW_SERIES_TERMINATED_KEY.client.zscore(terminated_key, fingerprint)


def baseline_done(item, threshold=0):
    sig = signature(item)
    if threshold == 0:
        done_key = key.NEW_SERIES_BASELINE_DONE_KEY.get_key(
            strategy_id=item.strategy.id, item_id=item.id, dimension_signature=sig
        )
        cache_key = key.NEW_SERIES_BASELINE_DONE_KEY
    else:
        done_key = key.NEW_SERIES_THRESHOLD_BASELINE_DONE_KEY.get_key(
            strategy_id=item.strategy.id,
            item_id=item.id,
            dimension_signature=sig,
            threshold=NewSeries.threshold_token(threshold),
        )
        cache_key = key.NEW_SERIES_THRESHOLD_BASELINE_DONE_KEY
    return cache_key.client.exists(done_key) == 1


def baseline_progress(item, threshold=0):
    progress_key = key.NEW_SERIES_BASELINE_PROGRESS_KEY.get_key(
        strategy_id=item.strategy.id,
        item_id=item.id,
        dimension_signature=signature(item),
        threshold=NewSeries.threshold_token(threshold),
    )
    value = key.NEW_SERIES_BASELINE_PROGRESS_KEY.client.get(progress_key)
    return int(value or 0)


def seed_baseline(item, threshold):
    NewSeries._mark_baseline_done(item, signature(item), threshold, 86400)


def test_lookback_switch_preserves_baseline_and_seen_and_detects_late_new_series():
    item = make_item(data_source_label=DataSourceLabel.BK_LOG_SEARCH, data_type_label=DataTypeLabel.LOG)
    seed_baseline(item, 0)
    detector = NewSeries(config=default_config())
    current = make_dp("known", 100000000, item)
    detector.pre_detect([current])
    assert len(detector.detect(current)) == 1

    # 模拟配置刷新后的新 Item 实例，策略和监控项 ID 保持不变。
    updated = make_item(
        strategy_id=item.strategy.id,
        data_source_label=DataSourceLabel.BK_LOG_SEARCH,
        data_type_label=DataTypeLabel.LOG,
    )
    updated.access_lookback_periods = 15
    assert baseline_done(updated)
    assert seen_score(updated, "known") == 100000000
    replay = make_dp("known", 99999940, updated)
    late_new = make_dp("late-new", 99999400, updated)
    next_detector = NewSeries(config=default_config())
    next_detector.pre_detect([replay, late_new])
    assert len(next_detector.detect(replay)) == 0
    assert len(next_detector.detect(late_new)) == 1
    assert seen_score(updated, "known") == 100000000
    assert seen_score(updated, "late-new") == 99999400
    assert baseline_done(updated)


def learn_start_exists(item):
    sig = signature(item)
    learn_key = key.NEW_SERIES_LEARN_START_KEY.get_key(
        strategy_id=item.strategy.id, item_id=item.id, dimension_signature=sig
    )
    return key.NEW_SERIES_LEARN_START_KEY.client.exists(learn_key) == 1


def use_fake_cache_router():
    node = SimpleNamespace(id="fake-default", cache_type="RedisCache", host="127.0.0.1", port=6379, password=None)
    redis_cluster.DEFAULT_NODE = node
    redis_cluster.STRATEGY_ROUTER_CACHE = [SimpleNamespace(strategy_score=10**12, node=node)]
    redis_cluster.STRATEGY_NODE_MAP = {}


def test_detector_serializer_preserves_nonzero_threshold():
    assert NewSeries(config=default_config(threshold=-2)).threshold == -2


def test_detector_serializer_defaults_alert_mode_to_once():
    assert NewSeries(config=default_config()).alert_mode == "once"


def test_log_count_zero_bucket_does_not_alert_or_mark_seen():
    use_fake_cache_router()
    item = make_item(data_source_label=DataSourceLabel.BK_LOG_SEARCH, data_type_label=DataTypeLabel.LOG)
    seed_learned(item)

    detector = NewSeries(config=default_config())
    zero_bucket = make_dp("log-pattern", 100000000, item, value=0)

    detector.pre_detect([zero_bucket])

    assert len(detector.detect(zero_bucket)) == 0
    assert seen_score(item, "log-pattern") is None


def test_log_count_zero_bucket_does_not_consume_later_real_point():
    use_fake_cache_router()
    item = make_item(data_source_label=DataSourceLabel.BK_LOG_SEARCH, data_type_label=DataTypeLabel.LOG)
    seed_learned(item)

    detector = NewSeries(config=default_config())
    zero_bucket = make_dp("log-pattern", 100000000, item, value=0)
    real_bucket = make_dp("log-pattern", 100000060, item, value=1)

    detector.pre_detect([zero_bucket, real_bucket])

    assert len(detector.detect(zero_bucket)) == 0
    assert len(detector.detect(real_bucket)) == 1
    assert int(seen_score(item, "log-pattern")) == 100000060


def test_log_count_zero_bucket_bootstraps_baseline_for_later_real_point():
    use_fake_cache_router()
    item = make_item(data_source_label=DataSourceLabel.BK_LOG_SEARCH, data_type_label=DataTypeLabel.LOG)

    detector = NewSeries(config=default_config())
    zero_bucket = make_dp("log-pattern", 100000000, item, value=0)
    detector.pre_detect([zero_bucket])

    assert len(detector.detect(zero_bucket)) == 0
    assert baseline_progress(item) == 1
    assert baseline_done(item) is False
    assert seen_score(item, "log-pattern") is None

    next_detector = NewSeries(config=default_config())
    real_bucket = make_dp("log-pattern", 100000060, item, value=1)
    next_detector.pre_detect([real_bucket])

    assert len(next_detector.detect(real_bucket)) == 0
    assert int(seen_score(item, "log-pattern")) == 100000060


def test_metric_zero_value_does_not_alert_or_mark_seen_at_default_threshold():
    use_fake_cache_router()
    item = make_item()
    seed_learned(item)

    detector = NewSeries(config=default_config())
    zero_metric = make_dp("metric-zero", 100000000, item, value=0)

    detector.pre_detect([zero_metric])

    assert len(detector.detect(zero_metric)) == 0
    assert seen_score(item, "metric-zero") is None
    assert learn_start_exists(item)
    assert baseline_done(item)
    assert baseline_progress(item) == 0


def test_threshold_boundary_and_non_numeric_values_are_ineligible():
    use_fake_cache_router()
    config = default_config(threshold=10)
    item = make_item(ns_configs=[config])
    seed_baseline(item, 10)
    detector = NewSeries(config=config)
    below = make_dp("below", 100000000, item, value=9)
    equal = make_dp("equal", 100000000, item, value=10)
    invalid = make_dp("invalid", 100000000, item, value="not-a-number")

    detector.pre_detect([below, equal, invalid])

    assert all(len(detector.detect(dp)) == 0 for dp in (below, equal, invalid))
    assert seen_score(item, "below", 10) is None
    assert seen_score(item, "equal", 10) is None
    assert seen_score(item, "invalid", 10) is None


def test_negative_threshold_accepts_metric_but_never_log_synthetic_zero():
    use_fake_cache_router()
    config = default_config(threshold=-1)
    metric_item = make_item(ns_configs=[config])
    seed_baseline(metric_item, -1)
    metric_zero = make_dp("metric-zero", 100000000, metric_item, value=0)
    NewSeries(config=config).pre_detect([metric_zero])
    assert int(seen_score(metric_item, "metric-zero", -1)) == 100000000

    log_item = make_item(
        ns_configs=[config], data_source_label=DataSourceLabel.BK_LOG_SEARCH, data_type_label=DataTypeLabel.LOG
    )
    seed_baseline(log_item, -1)
    log_zero = make_dp("log-zero", 100000000, log_item, value=0)
    log_detector = NewSeries(config=config)
    log_detector.pre_detect([log_zero])
    assert len(log_detector.detect(log_zero)) == 0
    assert seen_score(log_item, "log-zero", -1) is None


def test_threshold_zero_reuses_legacy_state_keys():
    use_fake_cache_router()
    item = make_item()
    seed_learned(item)
    detector = NewSeries(config=default_config(threshold=0))
    dp = make_dp("legacy", 100000000, item, value=1)

    detector.pre_detect([dp])

    assert int(seen_score(item, "legacy", 0)) == 100000000
    assert learn_start_exists(item)
    assert baseline_done(item, 0)
    assert baseline_progress(item, 0) == 0


def test_first_seen_write_sets_ttl_in_transaction_pipeline():
    use_fake_cache_router()
    item = make_item()
    seed_learned(item)
    detector = NewSeries(config=default_config())
    dp = make_dp("atomic", 100000000, item, value=1)
    client = key.NEW_SERIES_SEEN_KEY.client

    with mock.patch.object(client, "pipeline", wraps=client.pipeline) as pipeline:
        detector.pre_detect([dp])

    assert pipeline.call_args_list
    assert all(call == mock.call(transaction=True) for call in pipeline.call_args_list)
    seen_key = key.NEW_SERIES_SEEN_KEY.get_key(
        strategy_id=item.strategy.id, item_id=item.id, dimension_signature=signature(item)
    )
    assert client.ttl(seen_key) > 0


def test_multi_level_cache_isolated_by_threshold_and_reused_in_zero_hundred_zero_order():
    use_fake_cache_router()
    zero = default_config(threshold=0)
    hundred = default_config(threshold=100)
    item = make_item(ns_configs=[zero, hundred, zero])
    seed_learned(item)
    seed_baseline(item, 100)
    dp = make_dp("shared", 100000000, item, value=50)
    d_zero_first = NewSeries(config=zero)
    d_hundred = NewSeries(config=hundred)
    d_zero_second = NewSeries(config=zero)
    batch = [dp]

    d_zero_first.pre_detect(batch)
    d_hundred.pre_detect(batch)
    d_zero_second.pre_detect(batch)

    assert len(d_zero_first.detect(dp)) == 1
    assert len(d_hundred.detect(dp)) == 0
    assert len(d_zero_second.detect(dp)) == 1
    assert int(seen_score(item, "shared", 0)) == 100000000
    assert seen_score(item, "shared", 100) is None


def test_same_threshold_levels_advance_baseline_once_per_batch():
    use_fake_cache_router()
    config = default_config(threshold=100)
    item = make_item(ns_configs=[config, config])
    batch = [make_dp("below", 100000000, item, value=50)]

    NewSeries(config=config).pre_detect(batch)
    NewSeries(config=config).pre_detect(batch)

    assert baseline_progress(item, 100) == 1
    assert not baseline_done(item, 100)


def test_nonempty_batch_without_eligible_points_bootstraps_only_current_threshold_group():
    use_fake_cache_router()
    zero = default_config(threshold=0)
    hundred = default_config(threshold=100)
    item = make_item(ns_configs=[zero, hundred])
    dp = make_dp("below", 100000000, item, value=50)

    NewSeries(config=hundred).pre_detect([dp])

    assert baseline_progress(item, 100) == 1
    assert not baseline_done(item, 100)
    assert baseline_progress(item, 0) == 0
    assert not baseline_done(item, 0)
    assert seen_score(item, "below", 100) is None


def test_below_threshold_is_not_seen_then_first_eligible_value_alerts_and_equal_value_does_not_refresh():
    use_fake_cache_router()
    config = default_config(threshold=10)
    item = make_item(ns_configs=[config])

    for cycle in range(5):
        item._new_series_cache = None
        below = make_dp("candidate", 100000000 + cycle * 60, item, value=9)
        below_detector = NewSeries(config=config)
        below_detector.pre_detect([below])
        assert len(below_detector.detect(below)) == 0
        assert seen_score(item, "candidate", 10) is None

    assert baseline_progress(item, 10) == 5
    assert baseline_done(item, 10)

    item._new_series_cache = None
    eligible = make_dp("candidate", 100000300, item, value=11)
    eligible_detector = NewSeries(config=config)
    eligible_detector.pre_detect([eligible])
    assert len(eligible_detector.detect(eligible)) == 1
    assert int(seen_score(item, "candidate", 10)) == 100000300

    item._new_series_cache = None
    equal = make_dp("candidate", 100000360, item, value=10)
    equal_detector = NewSeries(config=config)
    equal_detector.pre_detect([equal])
    assert len(equal_detector.detect(equal)) == 0
    assert int(seen_score(item, "candidate", 10)) == 100000300


def test_physical_empty_batch_does_not_advance_threshold_groups():
    use_fake_cache_router()
    item = make_item(ns_configs=[default_config(threshold=0), default_config(threshold=100)])

    assert NewSeries.bootstrap_empty_batch(item)

    assert baseline_progress(item, 0) == 0
    assert baseline_progress(item, 100) == 0
    assert not baseline_done(item, 0)
    assert not baseline_done(item, 100)


def test_log_count_zero_bucket_filtered_across_shared_multi_level():
    # 多 level 共享同一 seen-zset 时，日志关键字批次内 0 桶 + 真实点混合：
    # 0 桶两个 level 都不报、真实点两个 level 都报，且 seen 只按真实点写一次。
    use_fake_cache_router()
    item = make_item(data_source_label=DataSourceLabel.BK_LOG_SEARCH, data_type_label=DataTypeLabel.LOG)
    seed_learned(item)

    d1 = NewSeries(config=default_config())
    d2 = NewSeries(config=default_config())
    zero_bucket = make_dp("log-pattern", 100000000, item, value=0)
    real_bucket = make_dp("log-pattern", 100000060, item, value=1)
    batch = [zero_bucket, real_bucket]

    d1.pre_detect(batch)  # 读干净态 + 只按真实点写
    d2.pre_detect(batch)  # 复用 d1 快照(干净态)，不被写污染

    assert len(d1.detect(zero_bucket)) == 0
    assert len(d2.detect(zero_bucket)) == 0
    assert len(d1.detect(real_bucket)) == 1
    assert len(d2.detect(real_bucket)) == 1
    assert int(seen_score(item, "log-pattern")) == 100000060


def test_periodic_clean_uses_threshold_group_limits_without_refreshing_positive_ttl():
    from alarm_backends.core.detect_result.clean import CleanResult

    use_fake_cache_router()
    sid = _UID[0]
    iid = 8
    sig = count_md5(sorted(AGG_DIMENSION))
    legacy_key = key.NEW_SERIES_SEEN_KEY.get_key(strategy_id=sid, item_id=iid, dimension_signature=sig)
    threshold_key = key.NEW_SERIES_THRESHOLD_SEEN_KEY.get_key(
        strategy_id=sid,
        item_id=iid,
        dimension_signature=sig,
        threshold=NewSeries.threshold_token(100),
    )
    client = key.NEW_SERIES_SEEN_KEY.client
    client.zadd(legacy_key, {f"legacy-{i}": i for i in range(5)})
    client.zadd(threshold_key, {f"threshold-{i}": i for i in range(5)})
    client.expire(legacy_key, 1234)
    client.expire(threshold_key, 2345)
    strategy = {
        "id": sid,
        "items": [
            {
                "id": iid,
                "algorithms": [
                    {"type": "NewSeries", "config": default_config(max_series=4, threshold=0)},
                    {"type": "NewSeries", "config": default_config(max_series=2, threshold=100)},
                ],
                "query_configs": [{"agg_dimension": AGG_DIMENSION, "agg_interval": 60}],
            }
        ],
    }
    with (
        mock.patch("alarm_backends.core.detect_result.clean.StrategyCacheManager.get_strategy_ids", return_value=[sid]),
        mock.patch(
            "alarm_backends.core.detect_result.clean.StrategyCacheManager.get_strategy_by_ids",
            return_value=[strategy],
        ),
    ):
        CleanResult.clean_new_series_seen_cache()

    assert client.zcard(legacy_key) == 4
    assert client.zcard(threshold_key) == 2
    assert 0 < client.ttl(legacy_key) <= 1234
    assert 0 < client.ttl(threshold_key) <= 2345


class TestNewSeries:
    def test_config_validate(self):
        # detect_range 必填，缺失则抛 InvalidAlgorithmsConfig
        from core.errors.alarm_backends.detect import InvalidAlgorithmsConfig

        with pytest.raises(InvalidAlgorithmsConfig):
            NewSeries(config={})

    def test_a1_first_dimension_alerts_after_warmup(self):
        item = make_item()
        seed_learned(item)  # 非冷启动
        detector = NewSeries(config=default_config())
        dp = make_dp("dimA", 100000000, item)
        detector.pre_detect([dp])
        # 库空 + 非宽限 + 首现 -> 告警
        assert len(detector.detect(dp)) == 1
        # 写入后 score = 数据时间戳
        assert int(seen_score(item, "dimA")) == 100000000

    def test_a2_seen_within_window_no_alert(self):
        item = make_item()
        seed_learned(item)
        detector = NewSeries(config=default_config(detect_range=86400))
        dp1 = make_dp("dimB", 100000000, item)
        detector.pre_detect([dp1])
        assert len(detector.detect(dp1)) == 1  # 首现告警，并写入
        # 第二批：同维度，窗内再现 -> 不告警
        item._new_series_cache = None
        detector2 = NewSeries(config=default_config(detect_range=86400))
        dp2 = make_dp("dimB", 100000000 + 60, item)
        detector2.pre_detect([dp2])
        assert len(detector2.detect(dp2)) == 0

    def test_a3_reappear_after_detect_range_alerts(self):
        item = make_item()
        seed_learned(item)
        sig = signature(item)
        seen_key = key.NEW_SERIES_SEEN_KEY.get_key(
            strategy_id=item.strategy.id, item_id=item.id, dimension_signature=sig
        )
        # 预置 dimC last_seen 在 detect_range 之外
        key.NEW_SERIES_SEEN_KEY.client.zadd(seen_key, {"dimC": 100000000 - 86400 - 100})
        detector = NewSeries(config=default_config(detect_range=86400))
        dp = make_dp("dimC", 100000000, item)
        detector.pre_detect([dp])
        assert len(detector.detect(dp)) == 1

    def test_once_first_seen_does_not_create_active_state(self):
        item = make_item()
        seed_learned(item)
        detector = NewSeries(config=default_config(detect_range=60, alert_mode="once"))
        data_point = make_dp("once-new", 100000000, item)

        detector.pre_detect([data_point])

        assert len(detector.detect(data_point)) == 1
        assert active_score(item, "once-new", detect_range=60) is None

    def test_continuous_first_seen_alerts_and_marks_active(self):
        item = make_item()
        seed_learned(item)
        config = default_config(detect_range=60, alert_mode="continuous")
        detector = NewSeries(config=config)
        dp = make_dp("continuous-new", 100000000, item)

        with mock.patch.object(NewSeries, "_observed_at", return_value=2000):
            detector.pre_detect([dp])

        assert len(detector.detect(dp)) == 1
        assert int(active_score(item, "continuous-new", detect_range=60)) == 2000

    def test_continuous_reappearance_renews_without_new_anomaly(self):
        item = make_item()
        seed_learned(item)
        config = default_config(detect_range=60, alert_mode="continuous")
        first = make_dp("continuous-active", 100000000, item)
        with mock.patch.object(NewSeries, "_observed_at", return_value=2000):
            first_detector = NewSeries(config=config)
            first_detector.pre_detect([first])
        assert len(first_detector.detect(first)) == 1

        item._new_series_cache = None
        again = make_dp("continuous-active", 100000030, item)
        with mock.patch.object(NewSeries, "_observed_at", return_value=2030):
            next_detector = NewSeries(config=config)
            next_detector.pre_detect([again])

        assert len(next_detector.detect(again)) == 0
        assert int(active_score(item, "continuous-active", detect_range=60)) == 2030

    def test_continuous_expired_member_renews_before_manager_claims_it(self):
        item = make_item()
        seed_learned(item)
        config = default_config(detect_range=60, alert_mode="continuous")
        first = make_dp("continuous-pending-expiration", 100000000, item)
        with mock.patch.object(NewSeries, "_observed_at", return_value=2000):
            first_detector = NewSeries(config=config)
            first_detector.pre_detect([first])

        item._new_series_cache = None
        again = make_dp("continuous-pending-expiration", 100000030, item)
        with mock.patch.object(NewSeries, "_observed_at", return_value=2061):
            next_detector = NewSeries(config=config)
            next_detector.pre_detect([again])

        assert len(next_detector.detect(again)) == 0
        assert int(active_score(item, "continuous-pending-expiration", detect_range=60)) == 2061

    def test_continuous_expired_seen_state_renews_without_new_anomaly_until_manager_claims(self):
        item = make_item()
        seed_learned(item)
        config = default_config(detect_range=60, alert_mode="continuous")
        first = make_dp("continuous-expired", 100000000, item)
        with mock.patch.object(NewSeries, "_observed_at", return_value=2000):
            first_detector = NewSeries(config=config)
            first_detector.pre_detect([first])
        assert len(first_detector.detect(first)) == 1

        item._new_series_cache = None
        again = make_dp("continuous-expired", 100000061, item)
        with mock.patch.object(NewSeries, "_observed_at", return_value=2061):
            next_detector = NewSeries(config=config)
            next_detector.pre_detect([again])

        assert len(next_detector.detect(again)) == 0
        assert int(active_score(item, "continuous-expired", detect_range=60)) == 2061

    def test_continuous_reappears_after_manager_claims_as_new_lifecycle(self):
        item = make_item()
        seed_learned(item)
        config = default_config(detect_range=60, alert_mode="continuous")
        first = make_dp("continuous-claimed", 100000000, item)
        with mock.patch.object(NewSeries, "_observed_at", return_value=2000):
            first_detector = NewSeries(config=config)
            first_detector.pre_detect([first])
        assert len(first_detector.detect(first)) == 1

        active_key = NewSeries.active_state_key(
            strategy_id=item.strategy.id,
            item_id=item.id,
            dimension_signature=signature(item),
            threshold=0,
            detect_range=60,
        )
        key.NEW_SERIES_ACTIVE_KEY.client.zrem(active_key, "continuous-claimed")

        item._new_series_cache = None
        again = make_dp("continuous-claimed", 100000061, item)
        with mock.patch.object(NewSeries, "_observed_at", return_value=2061):
            next_detector = NewSeries(config=config)
            next_detector.pre_detect([again])

        assert len(next_detector.detect(again)) == 1
        assert int(active_score(item, "continuous-claimed", detect_range=60)) == 2061

    def test_manager_claim_between_detector_read_and_write_restarts_lifecycle(self):
        item = make_item()
        seed_learned(item)
        config = default_config(detect_range=60, alert_mode="continuous")
        first = make_dp("continuous-race", 100000000, item)
        with mock.patch.object(NewSeries, "_observed_at", return_value=2000):
            first_detector = NewSeries(config=config)
            first_detector.pre_detect([first])

        item._new_series_cache = None
        # 源数据相邻时间仍在 seen 窗口内；若丢失 active，后续常规点也不会靠 is_new 自动重建生命周期。
        again = make_dp("continuous-race", 100000030, item)
        next_detector = NewSeries(config=config)
        active_key = NewSeries.active_state_key(
            strategy_id=item.strategy.id,
            item_id=item.id,
            dimension_signature=signature(item),
            threshold=0,
            detect_range=60,
        )
        original_read_active = next_detector._read_active

        def read_then_manager_claim(*args, **kwargs):
            result = original_read_active(*args, **kwargs)
            key.NEW_SERIES_ACTIVE_KEY.client.zrem(active_key, "continuous-race")
            return result

        with (
            mock.patch.object(NewSeries, "_observed_at", return_value=2061),
            mock.patch.object(next_detector, "_read_active", side_effect=read_then_manager_claim),
        ):
            next_detector.pre_detect([again])

        assert len(next_detector.detect(again)) == 1
        assert int(active_score(item, "continuous-race", detect_range=60)) == 2061

    def test_manager_claim_before_detector_active_read_restarts_non_new_lifecycle(self):
        item = make_item()
        seed_learned(item)
        config = default_config(detect_range=60, alert_mode="continuous")
        first = make_dp("continuous-manager-first", 100000000, item)
        with mock.patch.object(NewSeries, "_observed_at", return_value=2000):
            first_detector = NewSeries(config=config)
            first_detector.pre_detect([first])

        item._new_series_cache = None
        again = make_dp("continuous-manager-first", 100000030, item)
        next_detector = NewSeries(config=config)
        active_key = NewSeries.active_state_key(
            strategy_id=item.strategy.id,
            item_id=item.id,
            dimension_signature=signature(item),
            threshold=0,
            detect_range=60,
        )
        claimed_key = NewSeries.claimed_state_key(
            strategy_id=item.strategy.id,
            item_id=item.id,
            dimension_signature=signature(item),
            threshold=0,
            detect_range=60,
        )
        original_read_active = next_detector._read_active
        manager_claimed = False

        def manager_claim_then_read(*args, **kwargs):
            nonlocal manager_claimed
            if not manager_claimed:
                manager_claimed = True
                assert (
                    RecoverStatusChecker.claim_new_series_expiration(
                        active_key,
                        "continuous-manager-first",
                        expire_before=2001,
                        claimed_key=claimed_key,
                        observed_at=2061,
                        soft_ttl=NewSeries.active_soft_ttl(60),
                        max_series=100000,
                    )
                    == RecoverStatusChecker.NEW_SERIES_EXPIRED
                )
            return original_read_active(*args, **kwargs)

        with (
            mock.patch.object(NewSeries, "_observed_at", return_value=2061),
            mock.patch.object(next_detector, "_read_active", side_effect=manager_claim_then_read),
        ):
            next_detector.pre_detect([again])

        assert len(next_detector.detect(again)) == 1
        assert int(active_score(item, "continuous-manager-first", detect_range=60)) == 2061
        assert key.NEW_SERIES_CLAIMED_KEY.client.zscore(claimed_key, "continuous-manager-first") is None

    def test_external_close_between_detector_read_and_write_does_not_restart_lifecycle(self):
        item = make_item()
        seed_learned(item)
        config = default_config(detect_range=60, alert_mode="continuous")
        first = make_dp("continuous-external-close-race", 100000000, item)
        with mock.patch.object(NewSeries, "_observed_at", return_value=2000):
            NewSeries(config=config).pre_detect([first])

        item._new_series_cache = None
        again = make_dp("continuous-external-close-race", 100000030, item)
        next_detector = NewSeries(config=config)
        params = {
            "strategy_id": item.strategy.id,
            "item_id": item.id,
            "dimension_signature": signature(item),
            "threshold": 0,
            "detect_range": 60,
        }
        active_key = NewSeries.active_state_key(**params)
        claimed_key = NewSeries.claimed_state_key(**params)
        terminated_key = NewSeries.terminated_state_key(**params)
        original_read_active = next_detector._read_active
        lifecycle_terminated = False

        def read_then_external_close(*args, **kwargs):
            nonlocal lifecycle_terminated
            result = original_read_active(*args, **kwargs)
            if not lifecycle_terminated:
                lifecycle_terminated = True
                pipe = key.NEW_SERIES_ACTIVE_KEY.client.pipeline(transaction=True)
                pipe.zrem(active_key, "continuous-external-close-race")
                pipe.zrem(claimed_key, "continuous-external-close-race")
                pipe.zadd(terminated_key, {"continuous-external-close-race": 2061})
                pipe.execute()
            return result

        with (
            mock.patch.object(NewSeries, "_observed_at", return_value=2061),
            mock.patch.object(next_detector, "_read_active", side_effect=read_then_external_close),
        ):
            next_detector.pre_detect([again])

        assert len(next_detector.detect(again)) == 0
        assert active_score(item, "continuous-external-close-race", detect_range=60) is None
        assert int(terminated_score(item, "continuous-external-close-race", detect_range=60)) == 2061

    def test_reenable_after_detect_range_starts_new_lifecycle_after_external_termination(self):
        item = make_item()
        seed_learned(item)
        config = default_config(detect_range=60, alert_mode="continuous")
        first = make_dp("continuous-after-close", 100000000, item)
        with mock.patch.object(NewSeries, "_observed_at", return_value=2000):
            first_detector = NewSeries(config=config)
            first_detector.pre_detect([first])
        assert len(first_detector.detect(first)) == 1

        strategy = {
            "items": [
                {
                    "id": item.id,
                    "query_configs": item.query_configs,
                    "algorithms": [{"type": "NewSeries", "level": 0, "config": config}],
                }
            ]
        }
        alert = SimpleNamespace(
            top_event={"event_id": f"continuous-after-close.100000000.{item.strategy.id}.{item.id}.0"},
            get_extra_info=lambda _: strategy,
        )
        assert terminate_new_series_lifecycle_state(alert, observed_at=2000)
        assert active_score(item, "continuous-after-close", detect_range=60) is None

        item._new_series_cache = None
        again = make_dp("continuous-after-close", 100000061, item)

        with mock.patch.object(NewSeries, "_observed_at", return_value=2061):
            detector = NewSeries(config=config)
            detector.pre_detect([again])

        assert len(detector.detect(again)) == 1
        assert int(active_score(item, "continuous-after-close", detect_range=60)) == 2061
        assert terminated_score(item, "continuous-after-close", detect_range=60) is None

    def test_continuous_hot_active_key_trims_stale_members(self):
        item = make_item()
        seed_learned(item)
        config = default_config(detect_range=60, alert_mode="continuous")
        active_key = NewSeries.active_state_key(
            strategy_id=item.strategy.id,
            item_id=item.id,
            dimension_signature=signature(item),
            threshold=0,
            detect_range=60,
        )
        key.NEW_SERIES_ACTIVE_KEY.client.zadd(active_key, {"stale": -100000, "recent": 1990})
        data_point = make_dp("continuous-new", 100000000, item)

        with mock.patch.object(NewSeries, "_observed_at", return_value=2000):
            detector = NewSeries(config=config)
            detector.pre_detect([data_point])

        assert active_score(item, "stale", detect_range=60) is None
        assert int(active_score(item, "recent", detect_range=60)) == 1990
        assert int(active_score(item, "continuous-new", detect_range=60)) == 2000

    def test_continuous_ineligible_value_does_not_renew_active_state(self):
        config = default_config(detect_range=60, threshold=10, alert_mode="continuous")
        item = make_item(ns_configs=[config])
        seed_baseline(item, 10)
        first = make_dp("continuous-threshold", 100000000, item, value=11)
        with mock.patch.object(NewSeries, "_observed_at", return_value=2000):
            first_detector = NewSeries(config=config)
            first_detector.pre_detect([first])
        assert len(first_detector.detect(first)) == 1

        item._new_series_cache = None
        below = make_dp("continuous-threshold", 100000030, item, value=10)
        with mock.patch.object(NewSeries, "_observed_at", return_value=2030):
            next_detector = NewSeries(config=config)
            next_detector.pre_detect([below])

        assert len(next_detector.detect(below)) == 0
        assert int(active_score(item, "continuous-threshold", threshold=10, detect_range=60)) == 2000

    def test_continuous_partial_batch_does_not_renew_active_state(self):
        item = make_item()
        seed_learned(item)
        config = default_config(detect_range=60, alert_mode="continuous")
        first = make_dp("continuous-partial", 100000000, item)
        with mock.patch.object(NewSeries, "_observed_at", return_value=2000):
            first_detector = NewSeries(config=config)
            first_detector.pre_detect([first])

        item._new_series_cache = None
        partial = make_dp("continuous-partial", 100000030, item, is_partial=True)
        with mock.patch.object(NewSeries, "_observed_at", return_value=2030):
            next_detector = NewSeries(config=config)
            next_detector.pre_detect([partial])

        assert len(next_detector.detect(partial)) == 0
        assert int(active_score(item, "continuous-partial", detect_range=60)) == 2000

    def test_continuous_active_read_failure_renews_existing_members_only(self):
        item = make_item()
        seed_learned(item)
        config = default_config(detect_range=60, alert_mode="continuous")
        first = make_dp("continuous-read-failure", 100000000, item)
        with mock.patch.object(NewSeries, "_observed_at", return_value=2000):
            first_detector = NewSeries(config=config)
            first_detector.pre_detect([first])

        item._new_series_cache = None
        again = make_dp("continuous-read-failure", 100000030, item)
        unrelated = make_dp("seen-without-alert", 100000030, item)
        seen_key = key.NEW_SERIES_SEEN_KEY.get_key(
            strategy_id=item.strategy.id,
            item_id=item.id,
            dimension_signature=signature(item),
        )
        key.NEW_SERIES_SEEN_KEY.client.zadd(seen_key, {"seen-without-alert": 100000000})
        next_detector = NewSeries(config=config)
        with (
            mock.patch.object(NewSeries, "_observed_at", return_value=2030),
            mock.patch.object(next_detector, "_read_active", side_effect=RuntimeError("redis timeout")),
        ):
            next_detector.pre_detect([again, unrelated])

        assert len(next_detector.detect(again)) == 0
        assert len(next_detector.detect(unrelated)) == 0
        assert int(active_score(item, "continuous-read-failure", detect_range=60)) == 2030
        assert active_score(item, "seen-without-alert", detect_range=60) is None

    def test_continuous_active_state_is_bounded_across_batches_and_existing_member_still_renews(self):
        config = default_config(detect_range=60, max_series=2, alert_mode="continuous")
        item = make_item(ns_configs=[config])
        seed_learned(item)

        for index, fingerprint in enumerate(("active-a", "active-b", "active-c")):
            item._new_series_cache = None
            data_point = make_dp(fingerprint, 100000000 + index * 10, item)
            with mock.patch.object(NewSeries, "_observed_at", return_value=2000 + index * 10):
                detector = NewSeries(config=config)
                detector.pre_detect([data_point])
            assert len(detector.detect(data_point)) == 1

        assert active_count(item, detect_range=60) == 2
        assert active_score(item, "active-c", detect_range=60) is None

        item._new_series_cache = None
        again = make_dp("active-a", 100000030, item)
        with mock.patch.object(NewSeries, "_observed_at", return_value=2030):
            detector = NewSeries(config=config)
            detector.pre_detect([again])

        assert len(detector.detect(again)) == 0
        assert int(active_score(item, "active-a", detect_range=60)) == 2030
        assert active_count(item, detect_range=60) == 2

    def test_continuous_active_state_converges_when_max_series_is_lowered(self):
        config = default_config(detect_range=60, max_series=2, alert_mode="continuous")
        item = make_item(ns_configs=[config])
        seed_learned(item)
        active_key = NewSeries.active_state_key(
            strategy_id=item.strategy.id,
            item_id=item.id,
            dimension_signature=signature(item),
            threshold=0,
            detect_range=60,
        )
        key.NEW_SERIES_ACTIVE_KEY.client.zadd(active_key, {"active-a": 1990, "active-b": 1980, "active-c": 1995})
        seen_key = key.NEW_SERIES_SEEN_KEY.get_key(
            strategy_id=item.strategy.id,
            item_id=item.id,
            dimension_signature=signature(item),
        )
        key.NEW_SERIES_SEEN_KEY.client.zadd(seen_key, {"active-a": 100000000})
        again = make_dp("active-a", 100000030, item)

        with mock.patch.object(NewSeries, "_observed_at", return_value=2000):
            detector = NewSeries(config=config)
            detector.pre_detect([again])

        assert len(detector.detect(again)) == 0
        assert active_count(item, detect_range=60) == 2
        assert int(active_score(item, "active-a", detect_range=60)) == 2000
        assert active_score(item, "active-b", detect_range=60) is None
        assert int(active_score(item, "active-c", detect_range=60)) == 1995

    def test_continuous_claimed_state_converges_when_max_series_is_lowered(self):
        config = default_config(detect_range=60, max_series=2, alert_mode="continuous")
        item = make_item(ns_configs=[config])
        seed_learned(item)
        claimed_key = NewSeries.claimed_state_key(
            strategy_id=item.strategy.id,
            item_id=item.id,
            dimension_signature=signature(item),
            threshold=0,
            detect_range=60,
        )
        key.NEW_SERIES_CLAIMED_KEY.client.zadd(
            claimed_key,
            {"claimed-a": 1980, "claimed-b": 1990, "claimed-c": 1995},
        )
        active_key = NewSeries.active_state_key(
            strategy_id=item.strategy.id,
            item_id=item.id,
            dimension_signature=signature(item),
            threshold=0,
            detect_range=60,
        )
        key.NEW_SERIES_ACTIVE_KEY.client.zadd(active_key, {"active": 1990})
        seen_key = key.NEW_SERIES_SEEN_KEY.get_key(
            strategy_id=item.strategy.id,
            item_id=item.id,
            dimension_signature=signature(item),
        )
        key.NEW_SERIES_SEEN_KEY.client.zadd(seen_key, {"active": 100000000})
        again = make_dp("active", 100000030, item)

        with mock.patch.object(NewSeries, "_observed_at", return_value=2000):
            detector = NewSeries(config=config)
            detector.pre_detect([again])

        assert len(detector.detect(again)) == 0
        assert key.NEW_SERIES_CLAIMED_KEY.client.zcard(claimed_key) == 2
        assert key.NEW_SERIES_CLAIMED_KEY.client.zscore(claimed_key, "claimed-a") is None

    def test_continuous_terminated_state_converges_when_max_series_is_lowered(self):
        config = default_config(detect_range=60, max_series=2, alert_mode="continuous")
        item = make_item(ns_configs=[config])
        seed_learned(item)
        terminated_key = NewSeries.terminated_state_key(
            strategy_id=item.strategy.id,
            item_id=item.id,
            dimension_signature=signature(item),
            threshold=0,
            detect_range=60,
        )
        key.NEW_SERIES_TERMINATED_KEY.client.zadd(
            terminated_key,
            {"terminated-a": 1980, "terminated-b": 1990, "terminated-c": 1995},
        )
        active_key = NewSeries.active_state_key(
            strategy_id=item.strategy.id,
            item_id=item.id,
            dimension_signature=signature(item),
            threshold=0,
            detect_range=60,
        )
        key.NEW_SERIES_ACTIVE_KEY.client.zadd(active_key, {"active": 1990})
        seen_key = key.NEW_SERIES_SEEN_KEY.get_key(
            strategy_id=item.strategy.id,
            item_id=item.id,
            dimension_signature=signature(item),
        )
        key.NEW_SERIES_SEEN_KEY.client.zadd(seen_key, {"active": 100000000})
        again = make_dp("active", 100000030, item)

        with mock.patch.object(NewSeries, "_observed_at", return_value=2000):
            detector = NewSeries(config=config)
            detector.pre_detect([again])

        assert len(detector.detect(again)) == 0
        assert key.NEW_SERIES_TERMINATED_KEY.client.zcard(terminated_key) == 2
        assert key.NEW_SERIES_TERMINATED_KEY.client.zscore(terminated_key, "terminated-a") is None

    def test_active_state_key_is_isolated_by_level(self):
        params = {
            "strategy_id": 1,
            "item_id": 2,
            "dimension_signature": "signature",
            "threshold": 0,
            "detect_range": 60,
        }

        assert NewSeries.active_state_key(**params, level=1) != NewSeries.active_state_key(**params, level=2)
        assert NewSeries.claimed_state_key(**params, level=1) != NewSeries.claimed_state_key(**params, level=2)
        assert NewSeries.terminated_state_key(**params, level=1) != NewSeries.terminated_state_key(**params, level=2)

    def test_continuous_active_write_failure_keeps_first_anomaly(self):
        item = make_item()
        seed_learned(item)
        config = default_config(detect_range=60, alert_mode="continuous")
        detector = NewSeries(config=config)
        dp = make_dp("continuous-write-failure", 100000000, item)

        with mock.patch.object(detector, "_write_active", side_effect=RuntimeError("redis timeout")):
            detector.pre_detect([dp])

        assert len(detector.detect(dp)) == 1
        assert active_score(item, "continuous-write-failure", detect_range=60) is None

    def test_b1_cold_start_warmup_no_alert_but_learns(self):
        item = make_item()
        # 不预置 baseline -> 首个非空批次作为基线，只积累不告警
        detector = NewSeries(config=default_config(effective_delay=86400))
        dp1 = make_dp("dimD", 100000000, item)
        dp2 = make_dp("dimE", 100000000, item)
        detector.pre_detect([dp1, dp2])
        assert len(detector.detect(dp1)) == 0
        assert len(detector.detect(dp2)) == 0
        assert int(seen_score(item, "dimD")) == 100000000
        assert int(seen_score(item, "dimE")) == 100000000
        assert baseline_progress(item) == 1
        assert not baseline_done(item)

    def test_first_five_effective_batches_are_baseline_then_sixth_new_dimension_alerts(self):
        item = make_item()
        for cycle in range(5):
            item._new_series_cache = None
            detector = NewSeries(config=default_config(detect_range=86400))
            baseline_dp = make_dp(f"baseline-{cycle}", 100000000 + cycle * 60, item)
            detector.pre_detect([baseline_dp])
            assert len(detector.detect(baseline_dp)) == 0
            assert baseline_progress(item) == cycle + 1

        assert baseline_done(item)
        item._new_series_cache = None
        detector2 = NewSeries(config=default_config(detect_range=86400))
        new_dp = make_dp("new-after-baseline", 100000300, item)
        detector2.pre_detect([new_dp])
        assert len(detector2.detect(new_dp)) == 1

    def test_empty_first_pull_does_not_advance_baseline(self):
        item = make_item()
        NewSeries.bootstrap_empty_batch(item)
        assert baseline_progress(item) == 0
        assert not baseline_done(item)

        detector = NewSeries(config=default_config(detect_range=86400))
        dp = make_dp("first-real-dim", 100000000, item)
        detector.pre_detect([dp])
        assert len(detector.detect(dp)) == 0
        assert baseline_progress(item) == 1

    def test_partial_batch_does_not_advance_or_write_seen(self):
        item = make_item()
        detector = NewSeries(config=default_config())
        dp = make_dp("partial", 100000000, item, is_partial=True)

        detector.pre_detect([dp])

        assert len(detector.detect(dp)) == 0
        assert baseline_progress(item) == 0
        assert not baseline_done(item)
        assert seen_score(item, "partial") is None

    def test_baseline_done_failure_does_not_leave_legacy_completion_state(self):
        item = make_item()
        for cycle in range(4):
            item._new_series_cache = None
            detector = NewSeries(config=default_config(detect_range=86400))
            detector.pre_detect([make_dp(f"baseline-{cycle}", 100000000 + cycle * 60, item)])

        item._new_series_cache = None
        detector = NewSeries(config=default_config(detect_range=86400))
        failed_dp = make_dp("failed-baseline", 100000240, item)

        with mock.patch.object(NewSeries, "_mark_baseline_done", side_effect=RuntimeError("redis timeout")):
            detector.pre_detect([failed_dp])

        assert not baseline_done(item)
        assert baseline_progress(item) == 5
        assert not learn_start_exists(item)
        assert len(detector.detect(failed_dp)) == 0

        item._new_series_cache = None
        detector2 = NewSeries(config=default_config(detect_range=86400))
        next_dp = make_dp("next-baseline", 100000300, item)
        detector2.pre_detect([next_dp])
        assert len(detector2.detect(next_dp)) == 0
        assert baseline_done(item)

    def test_detect_process_empty_batch_does_not_advance_new_series_item(self):
        from alarm_backends.service.detect.process import DetectProcess

        item = make_item()
        item.detect = mock.Mock(return_value=[])
        process = object.__new__(DetectProcess)
        process.inputs = {item.id: []}
        process.outputs = {}

        process.handle_data(item)

        assert baseline_progress(item) == 0
        assert not baseline_done(item)
        item.detect.assert_called_once_with([])

    def test_empty_batch_does_not_bootstrap_non_new_series_item(self):
        from alarm_backends.service.detect.process import DetectProcess

        item = make_item()
        item.algorithms = []
        item.detect = mock.Mock(return_value=[])
        process = object.__new__(DetectProcess)
        process.inputs = {item.id: []}
        process.outputs = {}

        process.handle_data(item)

        assert not baseline_done(item)
        item.detect.assert_called_once_with([])

    def test_effective_delay_equals_detect_range(self):
        # NewSeries 不设独立宽限期：detector 忽略存档 effective_delay,运行宽限恒 = detect_range(小/大输入都一样)。
        d1 = NewSeries(config=default_config(detect_range=86400, effective_delay=3600))
        assert d1.effective_delay == 86400
        d2 = NewSeries(config=default_config(detect_range=3600, effective_delay=604800))
        assert d2.effective_delay == 3600

    def _set_learn_start(self, item, seconds_ago):
        sig = signature(item)
        learn_key = key.NEW_SERIES_LEARN_START_KEY.get_key(
            strategy_id=item.strategy.id, item_id=item.id, dimension_signature=sig
        )
        key.NEW_SERIES_LEARN_START_KEY.client.set(learn_key, int(time.time()) - seconds_ago)

    def test_rewarmup_when_history_shorter_than_detect_range(self):
        # 兼容旧状态：只有 learn_start 的线上策略视为已完成基线，不再按 detect_range 继续压制。
        item = make_item()
        self._set_learn_start(item, 5400)  # 历史仅 1.5h
        detector = NewSeries(config=default_config(detect_range=10800, effective_delay=10800))  # 检测窗 3h
        dp = make_dp("dimNew", int(time.time()), item)
        detector.pre_detect([dp])
        assert len(detector.detect(dp)) == 1

    def test_no_rewarmup_when_history_covers_detect_range(self):
        # 历史 5h >= detect_range 3h -> 已学满 -> 正常告警(不会因 detect_range 较大而过度抑制)
        item = make_item()
        self._set_learn_start(item, 18000)  # 历史 5h
        detector = NewSeries(config=default_config(detect_range=10800, effective_delay=10800))
        dp = make_dp("dimNew2", int(time.time()), item)
        detector.pre_detect([dp])
        assert len(detector.detect(dp)) == 1  # 已学满,首现新维度 -> 告警

    def test_fp4_in_memory_max_ts(self):
        item = make_item()
        seed_learned(item)
        detector = NewSeries(config=default_config())
        # 同一维度，批内多个时间戳 -> 应记录最大 ts(不被更旧的覆盖)
        dp_old = make_dp("dimF", 100000000, item)
        dp_new = make_dp("dimF", 100000000 + 300, item)
        detector.pre_detect([dp_new, dp_old])  # 顺序故意先新后旧
        assert int(seen_score(item, "dimF")) == 100000000 + 300

    def test_batch_internal_same_fingerprint_reports_once(self):
        # 积压/补数：同一指纹在一批出现多个时间戳，_seen_before 是批前快照会让其全部命中 is_new，
        # 应批内去重只报一次；不同指纹各自照报。
        item = make_item()
        seed_learned(item)
        detector = NewSeries(config=default_config())
        same = [make_dp("dimN", 100000000 + i * 60, item) for i in range(3)]
        other = make_dp("dimO", 100000000, item)
        detector.pre_detect(same + [other])
        fired_same = sum(1 for dp in same if len(detector.detect(dp)) == 1)
        assert fired_same == 1  # 同指纹 3 个时间点只报 1 次
        assert len(detector.detect(other)) == 1  # 不同指纹照报
        # 两个指纹都已灌库(去重不影响写入)
        assert int(seen_score(item, "dimN")) == 100000000 + 120
        assert int(seen_score(item, "dimO")) == 100000000

    def test_batch_exact_duplicate_record_id_reports_once(self):
        # 同维度+同时间戳的重复点(record_id 相同,access 批内去重看不见)是两个独立 DataPoint 对象。
        # fire map 按 id(dp) 建键 -> 各占一格、首个照报(1 次)；若按 record_id 建键会互相覆盖成 0 次。
        item = make_item()
        seed_learned(item)
        detector = NewSeries(config=default_config())
        dup1 = make_dp("dimX", 100000000, item)
        dup2 = make_dp("dimX", 100000000, item)
        assert dup1.record_id == dup2.record_id  # 同 record_id
        assert id(dup1) != id(dup2)  # 但是不同对象
        detector.pre_detect([dup1, dup2])
        fired = sum(1 for dp in (dup1, dup2) if len(detector.detect(dp)) == 1)
        assert fired == 1

    def test_extra_context_is_pure_and_idempotent(self):
        # extra_context 必须纯读无副作用：框架命中后会再次调用它渲染消息，
        # 同一数据点连调两次结果必须一致(否则第二次会把 is_new_series 翻成 False)。
        item = make_item()
        seed_learned(item)
        detector = NewSeries(config=default_config())
        dp = make_dp("dimP", 100000000, item)
        detector.pre_detect([dp])
        ctx = {"data_point": dp}
        first = detector.extra_context(ctx)["is_new_series"]
        second = detector.extra_context(ctx)["is_new_series"]
        assert first is True
        assert second is True  # 幂等：第二次(消息渲染)不被首次副作用打穿

    def test_c2_late_data_no_backward_overwrite(self):
        # 跨批：先写当前 ts=1000000，再来一批迟到/补数 ts=900000(更旧) -> last_seen 不回退(取 max)
        item = make_item()
        seed_learned(item)
        d1 = NewSeries(config=default_config())
        dp_cur = make_dp("dimL", 1000000, item)
        d1.pre_detect([dp_cur])
        assert int(seen_score(item, "dimL")) == 1000000
        # 第二批迟到数据(更旧 ts)
        item._new_series_cache = None
        d2 = NewSeries(config=default_config())
        dp_late = make_dp("dimL", 900000, item)
        d2.pre_detect([dp_late])
        # last_seen 必须仍是 1000000(不被 900000 倒退覆盖)，否则后续会误判新
        assert int(seen_score(item, "dimL")) == 1000000

    def test_c1_multi_level_diff_config_uses_max(self):
        # 两个 NewSeries 不同 max_series/detect_range 共享同一 seen-zset -> 写侧取 max(最宽松)
        small = default_config(detect_range=3600, max_series=2)
        large = default_config(detect_range=30 * 86400, max_series=100000)
        item = make_item(ns_configs=[small, large])
        seed_learned(item)
        # level 1(小配置)先跑
        d_small = NewSeries(config=small)
        d_large = NewSeries(config=large)
        # 喂 3 个维度：若用 small.max_series=2 判 over-limit 会 safe-fail；用 max=10w 则正常
        dps = [make_dp(f"dimM{i}", 1000000, item) for i in range(3)]
        d_small.pre_detect(dps)
        d_large.pre_detect(dps)
        # 写侧用 max(max_series)=10w -> 不 over-limit，正常写入(seen_before 非 None)
        assert d_small._seen_before is not None
        assert int(seen_score(item, "dimM0")) == 1000000
        # TTL 用 max(detect_range)*2=60 天 -> 远大于 small 的 3600
        sig = signature(item)
        seen_key = key.NEW_SERIES_SEEN_KEY.get_key(
            strategy_id=item.strategy.id, item_id=item.id, dimension_signature=sig
        )
        assert key.NEW_SERIES_SEEN_KEY.client.ttl(seen_key) > 86400

    def test_q2_multi_level_share_clean_snapshot(self):
        item = make_item()
        seed_learned(item)
        # level=1 与 level=2 两个 NewSeries 共享同一 item/签名
        d1 = NewSeries(config=default_config())
        d2 = NewSeries(config=default_config())
        dp = make_dp("dimG", 100000000, item)
        batch = [dp]
        d1.pre_detect(batch)  # 读干净态(空) + 写
        d2.pre_detect(batch)  # 复用 d1 的快照(干净态)，不被 d1 的写污染
        # 两个 level 都应判 dimG 为新
        assert len(d1.detect(dp)) == 1
        assert len(d2.detect(dp)) == 1
        # 且只写一次(score 正确)
        assert int(seen_score(item, "dimG")) == 100000000

    def test_over_limit_safe_fail(self):
        # item.algorithms 与 detector 配置一致(max_series=2)，写侧 eff_max_series=2
        item = make_item(ns_configs=[default_config(max_series=2)])
        seed_learned(item)
        detector = NewSeries(config=default_config(max_series=2))
        dps = [make_dp(f"dim{i}", 100000000, item) for i in range(5)]
        detector.pre_detect(dps)
        # 批内去重维度数(5) > max_series(2) -> 安全失败：不写 seen、不告警
        assert detector._seen_before is None
        for dp in dps:
            assert len(detector.detect(dp)) == 0
        assert seen_score(item, "dim0") is None

    def test_fingerprint_is_record_id_prefix(self):
        item = make_item()
        # record_id = "{dimensions_md5}.{ts}"，指纹取前段，与 access 全链路口径一致
        dp = make_dp("abc123md5", 100000000, item)
        assert NewSeries._fingerprint(dp) == "abc123md5"

    def test_failure_safe_branch_no_alert(self):
        item = make_item()
        seed_learned(item)
        detector = NewSeries(config=default_config())
        dp = make_dp("dimH", 100000000, item)
        # 模拟 pre_detect 内部 Redis 失败 -> 安全分支，不报
        with mock.patch.object(NewSeries, "_read_and_write", return_value=None):
            detector.pre_detect([dp])
        assert detector._seen_before is None
        assert len(detector.detect(dp)) == 0

    def test_periodic_clean_trims_to_max_series_and_signature_matches(self):
        from alarm_backends.core.detect_result.clean import CleanResult

        sid = _UID[0]
        iid = 7
        agg_dimension = ["bk_target_ip"]
        max_series = 3
        sig = count_md5(sorted(agg_dimension))
        seen_key = key.NEW_SERIES_SEEN_KEY.get_key(strategy_id=sid, item_id=iid, dimension_signature=sig)
        # 预置 5 个成员(> max_series=3)
        key.NEW_SERIES_SEEN_KEY.client.zadd(seen_key, {f"m{i}": 1000 + i for i in range(5)})

        strategy = {
            "id": sid,
            "items": [
                {
                    "id": iid,
                    "algorithms": [{"type": "NewSeries", "config": {"max_series": max_series, "detect_range": 86400}}],
                    "query_configs": [{"agg_dimension": agg_dimension, "agg_interval": 60}],
                }
            ],
        }
        with (
            mock.patch(
                "alarm_backends.core.detect_result.clean.StrategyCacheManager.get_strategy_ids", return_value=[sid]
            ),
            mock.patch(
                "alarm_backends.core.detect_result.clean.StrategyCacheManager.get_strategy_by_ids",
                return_value=[strategy],
            ),
        ):
            CleanResult.clean_new_series_seen_cache()
        # 清理走的 key 与 detector 同签名口径 -> 真实 zset 被收口到 max_series
        assert key.NEW_SERIES_SEEN_KEY.client.zcard(seen_key) == max_series
        # 收口删最旧(score 最小)，保留最新的 m2/m3/m4
        assert key.NEW_SERIES_SEEN_KEY.client.zscore(seen_key, "m0") is None
        assert key.NEW_SERIES_SEEN_KEY.client.zscore(seen_key, "m4") is not None

    def test_periodic_clean_renews_baseline_done_only_for_log_clustering(self):
        from alarm_backends.core.detect_result.clean import CleanResult

        sig = count_md5(sorted(AGG_DIMENSION))
        clustering_sid, normal_sid = _UID[0], _UID[0] + 1000000
        client = key.NEW_SERIES_BASELINE_DONE_KEY.client

        def done_key(sid):
            return key.NEW_SERIES_BASELINE_DONE_KEY.get_key(strategy_id=sid, item_id=ITEM_ID, dimension_signature=sig)

        def strategy(sid, labels):
            return {
                "id": sid,
                "labels": labels,
                "items": [
                    {
                        "id": ITEM_ID,
                        "algorithms": [
                            {"type": "NewSeries", "config": default_config(threshold=0)},
                            {"type": "NewSeries", "config": default_config(threshold=100)},
                        ],
                        "query_configs": [{"agg_dimension": AGG_DIMENSION, "agg_interval": 60}],
                    }
                ],
            }

        threshold_done_key = key.NEW_SERIES_THRESHOLD_BASELINE_DONE_KEY.get_key(
            strategy_id=clustering_sid,
            item_id=ITEM_ID,
            dimension_signature=sig,
            threshold=NewSeries.threshold_token(100),
        )
        for sid in (clustering_sid, normal_sid):
            client.set(done_key(sid), 1, ex=100)

        with (
            mock.patch(
                "alarm_backends.core.detect_result.clean.StrategyCacheManager.get_strategy_ids",
                return_value=[clustering_sid, normal_sid],
            ),
            mock.patch(
                "alarm_backends.core.detect_result.clean.StrategyCacheManager.get_strategy_by_ids",
                return_value=[strategy(clustering_sid, ["LogClustering/Count/2"]), strategy(normal_sid, [])],
            ),
        ):
            CleanResult.clean_new_series_seen_cache()

        # 日志聚类策略：已存在的标记续期到软 TTL(2*detect_range)，不存在的标记不会被创建
        assert client.ttl(done_key(clustering_sid)) > 86400
        assert not client.exists(threshold_done_key)
        # 其他 NewSeries 策略保持原 TTL，仍随数据静默过期
        assert 0 < client.ttl(done_key(normal_sid)) <= 100


class TestNewSeriesRedisBackendIsolation:
    """验证 NEW_SERIES_* 状态键默认走分片 RedisProxy("service")，配置 REDIS_CACHE_NEW_SERIES_URL 时走独立单实例。"""

    ALL_NEW_SERIES_KEYS = (
        key.NEW_SERIES_SEEN_KEY,
        key.NEW_SERIES_THRESHOLD_SEEN_KEY,
        key.NEW_SERIES_ACTIVE_KEY,
        key.NEW_SERIES_CLAIMED_KEY,
        key.NEW_SERIES_TERMINATED_KEY,
        key.NEW_SERIES_LEARN_START_KEY,
        key.NEW_SERIES_BASELINE_PROGRESS_KEY,
        key.NEW_SERIES_BASELINE_DONE_KEY,
        key.NEW_SERIES_THRESHOLD_BASELINE_DONE_KEY,
    )

    def test_default_without_env_falls_back_to_sharded_service_proxy(self, monkeypatch):
        from alarm_backends.core.storage.redis_cluster import RedisProxy

        monkeypatch.delenv("REDIS_CACHE_NEW_SERIES_URL", raising=False)
        for k in self.ALL_NEW_SERIES_KEYS:
            assert k.backend == "service-new_series"
            k._cache = None
            try:
                client = k.client
                assert isinstance(client, RedisProxy)
                assert client.backend == "service"
            finally:
                k._cache = None

    def test_configured_url_isolates_state_and_supports_watch_lifecycle(self, monkeypatch):
        import fakeredis
        from alarm_backends.core.storage.redis import BaseRedisCache, RedisCache

        monkeypatch.setenv("REDIS_CACHE_NEW_SERIES_URL", "redis://:pwd@192.0.2.20:6379")
        isolated_redis = fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)
        sharded_redis = key.CHECK_RESULT_CACHE_KEY.client

        saved_attr = getattr(RedisCache, "_service-new_series_instance", None)
        if hasattr(RedisCache, "_service-new_series_instance"):
            delattr(RedisCache, "_service-new_series_instance")
        for k in self.ALL_NEW_SERIES_KEYS:
            k._cache = None

        try:
            with mock.patch("alarm_backends.core.storage.redis.redis.Redis", return_value=isolated_redis):
                ns_client = key.NEW_SERIES_SEEN_KEY.client
                assert isinstance(ns_client, BaseRedisCache)

            sid = _UID[0]
            config = default_config(detect_range=60, max_series=10, alert_mode="continuous")
            item = make_item(strategy_id=sid, ns_configs=[config])
            sig = NewSeries._dimension_signature(item)

            # 完成 5 个基线周期
            for cycle in range(5):
                item._new_series_cache = None
                detector = NewSeries(config=config, extra_config={"algorithm_level": 1})
                dp = make_dp("dim-base", 1000 + cycle * 60, item)
                detector.pre_detect([dp])

            # 第 6 周期新序列触发 continuous 活跃态（内部走 routed_client + WATCH/MULTI）
            item._new_series_cache = None
            detector = NewSeries(config=config, extra_config={"algorithm_level": 1})
            dp_new = make_dp("dim-isolated", 2000, item)
            with mock.patch.object(NewSeries, "_observed_at", return_value=2000):
                detector.pre_detect([dp_new])
            assert len(detector.detect(dp_new)) == 1

            seen_key = key.NEW_SERIES_SEEN_KEY.get_key(strategy_id=sid, item_id=ITEM_ID, dimension_signature=sig)
            active_key = NewSeries.active_state_key(
                strategy_id=sid,
                item_id=ITEM_ID,
                dimension_signature=sig,
                threshold=0,
                detect_range=60,
                level=1,
            )
            claimed_key = NewSeries.claimed_state_key(
                strategy_id=sid,
                item_id=ITEM_ID,
                dimension_signature=sig,
                threshold=0,
                detect_range=60,
                level=1,
            )
            fp = NewSeries._fingerprint(dp_new)

            # 数据写在独立实例，原分片实例无该 key
            assert isolated_redis.zscore(seen_key, fp) == 2000
            assert isolated_redis.zscore(active_key, fp) == 2000
            assert sharded_redis.zscore(seen_key, fp) is None

            # AlertManager 到期认领同样走独立实例的 routed_client + WATCH/MULTI
            result = RecoverStatusChecker.claim_new_series_expiration(
                active_key,
                fp,
                expire_before=2100 - 60,
                claimed_key=claimed_key,
                observed_at=2100,
                soft_ttl=86400,
                max_series=10,
            )
            assert result == RecoverStatusChecker.NEW_SERIES_EXPIRED
            assert isolated_redis.zscore(active_key, fp) is None
            assert isolated_redis.zscore(claimed_key, fp) == 2100
        finally:
            if saved_attr is not None:
                setattr(RedisCache, "_service-new_series_instance", saved_attr)
            elif hasattr(RedisCache, "_service-new_series_instance"):
                delattr(RedisCache, "_service-new_series_instance")
            for k in self.ALL_NEW_SERIES_KEYS:
                k._cache = None
