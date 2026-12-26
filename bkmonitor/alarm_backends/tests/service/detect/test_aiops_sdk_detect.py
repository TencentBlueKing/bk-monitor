import copy
from types import SimpleNamespace
from unittest import TestCase, mock

import pytest

from alarm_backends.service.detect import DataPoint
from alarm_backends.service.detect.strategy.intelligent_detect import IntelligentDetect
from alarm_backends.tests.service.detect.mocked_data import mocked_item
from bkmonitor.models import CacheNode


@pytest.mark.django_db(databases="__all__")
class TestAIOpsSDKDetect(TestCase):
    def setUp(self):
        # 重置测试用例的Item防止ID超过用例上限
        CacheNode.refresh_from_settings()

        self.mocked_aiops_item = copy.deepcopy(mocked_item)
        self.mocked_aiops_item.query_configs[0]["intelligent_detect"] = {"use_sdk": True, "status": "ready"}
        self.mocked_aiops_item.bk_tenant_id = "tenant_demo"
        self.datapoint99 = DataPoint(
            {
                "record_id": "342a08e0f85f169a7e099c18db3708ed",
                "value": 99,
                "values": {"timestamp": 1569246480, "load5": 99},
                "dimensions": {"mocked": "127.0.0.1"},
                "time": 1569246480,
            },
            self.mocked_aiops_item,
        )

        self.anomaly_pre_detect = [
            {
                "__index__": self.datapoint99.record_id,
                "__id__": "",
                "__group_id__": "",
                "is_anomaly": 1,
                "timestamp": 1736404800000,
                "lower_bound": 9,
                "upper_bound": 10,
                "extra_info": '{"anomaly_uncertainty": 0.1, "anomaly_alert": 1.0, "alert_msg": "上升异常"}',
                "anomaly_alert": 0,
                "anomaly_score": 0.5,
                "value": 9.094444,
            }
        ]
        self.common_pre_detect = [
            {
                "__index__": self.datapoint99.record_id,
                "__id__": "",
                "__group_id__": "",
                "is_anomaly": 0,
                "timestamp": 1736404800000,
                "lower_bound": 9,
                "upper_bound": 10,
                "extra_info": '{"anomaly_uncertainty": 0.001, "anomaly_alert": 0.0, "alert_msg": "正常"}',
                "anomaly_alert": 0,
                "anomaly_score": 0.1,
                "value": 9.094444,
            }
        ]

    def test_direct_and_batch_prediction_use_same_interval(self):
        engine = IntelligentDetect(config={"args": {}, "plan_id": 1})
        self.datapoint99.item.query_configs[0]["agg_interval"] = 300
        self.datapoint99.item.strategy = SimpleNamespace(id="101", name="interval", bk_biz_id=2)
        with mock.patch.object(engine, "PREDICT_FUNC", return_value=self.common_pre_detect) as predict:
            engine.detect_by_sdk(self.datapoint99)
            engine.pre_detect([self.datapoint99])
            assert [call.kwargs["interval"] for call in predict.call_args_list] == [300, 300]

    def test_detect_anomaly(self):
        with mock.patch(
            "alarm_backends.service.detect.strategy.intelligent_detect.IntelligentDetect.PREDICT_FUNC",
            return_value=self.anomaly_pre_detect,
        ) as mock_predict:
            detect_engine = IntelligentDetect(
                config={
                    "args": {"$alert_down": "1", "$sensitivity": 5, "$alert_upward": "1"},
                    "plan_id": 1,
                    "visual_type": "score",
                }
            )
            anomaly_result = detect_engine.detect_records([self.datapoint99], 1)
            # 多租户：SDK 预测调用须透传策略实际租户，不能回落 system
            assert mock_predict.call_args.kwargs["bk_tenant_id"] == "tenant_demo"
            assert mock_predict.call_args.kwargs["serving_config"]["service_name"] == "default"
            assert len(anomaly_result) == 1
            assert (
                anomaly_result[0].anomaly_message
                == "avg(测试指标)智能模型检测到异常, 异常类型: 上升异常, 异常分值: 0.5, 当前值99%"
            )

    def test_detect_not_anomaly(self):
        with mock.patch(
            "alarm_backends.service.detect.strategy.intelligent_detect.IntelligentDetect.PREDICT_FUNC",
            return_value=self.common_pre_detect,
        ):
            detect_engine = IntelligentDetect(
                config={
                    "args": {"$alert_down": "1", "$sensitivity": 5, "$alert_upward": "1"},
                    "plan_id": 1,
                    "visual_type": "score",
                }
            )
            anomaly_result = detect_engine.detect_records([self.datapoint99], 1)
            assert not anomaly_result

    def test_anomaly_with_previous_point(self):
        previous_datapoint = DataPoint(
            {
                "record_id": "772a08e0f85f169a7e099c18db3708ed",
                "value": 90,
                "values": {"is_anomaly": 0},
                "dimensions": {"ip": "127.0.0.1"},
                "time": 1569246420,
            },
            self.mocked_aiops_item,
        )

        with mock.patch(
            "alarm_backends.service.detect.strategy.intelligent_detect.IntelligentDetect.history_point_fetcher",
            return_value=previous_datapoint,
        ):
            with mock.patch(
                "alarm_backends.service.detect.strategy.intelligent_detect.IntelligentDetect.PREDICT_FUNC",
                return_value=self.anomaly_pre_detect,
            ):
                detect_engine = IntelligentDetect(
                    config={
                        "args": {"$alert_down": "1", "$sensitivity": 5, "$alert_upward": "1"},
                        "plan_id": 1,
                        "visual_type": "score",
                    }
                )
                anomaly_result = detect_engine.detect_records([self.datapoint99], 1)
                assert len(anomaly_result) == 1
                assert anomaly_result[0].anomaly_message == (
                    "avg(测试指标)智能模型检测到异常, 异常类型: 上升异常, 异常分值: 0.5, 前一时刻值90%, 当前值99%"
                )


@pytest.fixture
def predict_batch(monkeypatch, settings):
    item = copy.deepcopy(mocked_item)
    item.strategy = SimpleNamespace(id=101, name="cycle log test", bk_biz_id=2)
    strategy_id = str(item.strategy.id)
    settings.AIOPS_KPI_PREDICTION_LOG_STRATEGY_IDS = {strategy_id}
    settings.AIOPS_SDK_PREDICT_CONCURRENCY = 1
    item.query_configs[0].update(intelligent_detect={"use_sdk": True, "status": "ready"}, agg_interval=60)
    engine = IntelligentDetect(config={"args": {}, "plan_id": 1}, extra_config={"service_name": "strict_mode"})
    logger = mock.Mock()
    monkeypatch.setattr("alarm_backends.service.detect.strategy.intelligent_detect.logger", logger)
    monkeypatch.setattr("alarm_backends.service.detect.strategy.metrics", mock.Mock())

    def run(points, reply):
        logger.reset_mock()
        records = [
            DataPoint(
                {"record_id": f"{dim}.{ts}", "value": 1, "time": ts, "dimensions": {"mocked": dim}},
                item,
            )
            for dim, ts in points
        ]
        monkeypatch.setattr(engine, "PREDICT_FUNC", reply)
        engine.pre_detect(records)
        messages = [call.args[0] % call.args[1:] for call in logger.info.call_args_list]
        return [dict(field.split("=", 1) for field in line.split()[1:]) for line in messages]

    return run


def predict_normal(data, **kwargs):
    return [dict(point, is_anomaly=0) for point in data]


@pytest.mark.parametrize("plan,expected", [(1, "default"), (5, "strict")])
def test_direct_prediction_uses_plan_even_with_stale_control(plan, expected):
    engine = IntelligentDetect(
        config={"args": {}, "plan_id": plan},
        extra_config={"grey_to_bkfara": True, "service_name": "strict_mode", "bkfara_resource": "kpi-bkm"},
    )
    serving = engine.generate_sdk_predict_params()["serving_config"]
    assert serving["service_name"] == expected
    assert serving.get("bkfara_resource") == ("kpi-bkm" if plan == 5 else None)


def test_prediction_log_backfill_and_retry(predict_batch):
    first, second = predict_batch([("a", 60), ("a", 120)], predict_normal)
    (retry,) = predict_batch([("a", 120)], predict_normal)
    assert first["batch_id"] == second["batch_id"] != retry["batch_id"]
    assert first["input_timestamp_ms"] == "60000"
    assert second["input_timestamp_ms"] == retry["input_timestamp_ms"] == "120000"
    assert second["interval_s"] == "60"
    assert second["observed_at_ms"] == first["observed_at_ms"]
    assert int(second["observed_at_ms"]) > int(second["input_timestamp_ms"])
    assert first["item_id"] == retry["item_id"]
    assert second["grey_to_bkfara"] == "False"
    assert second["service_name"] == "default"
    assert all(r["matched_points"] == r["input_points"] == "1" for r in (first, second, retry))


def test_prediction_log_partial_and_failed_dimensions(predict_batch):
    def partial(data, dimensions, **kwargs):
        if dimensions["mocked"] == "failed":
            raise TimeoutError("simulated")
        return [dict(data[0], is_anomaly=0)]

    first, second = predict_batch([("a", 60), ("a", 120), ("failed", 60)], partial)
    assert (first["input_points"], first["matched_points"], first["batch_failed_requests"]) == ("2", "1", "1")
    assert (second["input_points"], second["matched_points"], second["batch_failed_requests"]) == ("1", "0", "1")


@pytest.mark.parametrize("override", [{"timestamp": 120000}, {"__index__": "unexpected"}, {"is_anomaly": None}])
def test_prediction_log_ignores_unmatched_output(predict_batch, override):
    def mismatch(data, **kwargs):
        return [dict(predict_normal(data)[0], **override)]

    (row,) = predict_batch([("a", 60)], mismatch)
    assert row["matched_points"] == "0"


def test_prediction_log_disabled(predict_batch, settings):
    settings.AIOPS_KPI_PREDICTION_LOG_STRATEGY_IDS = set()
    predict = mock.Mock(side_effect=predict_normal)
    assert predict_batch([("a", 60)], predict) == []
    predict.assert_called_once()


def test_prediction_log_error_preserves_detection(predict_batch, monkeypatch):
    failing_log = mock.Mock(side_effect=RuntimeError("logging unavailable"))
    monkeypatch.setattr(IntelligentDetect, "log_prediction_cycles", failing_log)
    predict = mock.Mock(side_effect=predict_normal)
    assert predict_batch([("a", 60)], predict) == []
    predict.assert_called_once()
    failing_log.assert_called_once()


def test_preheat_failure_keeps_successful_dimensions(predict_batch, monkeypatch):
    enqueue = mock.Mock(side_effect=RuntimeError("broker down"))
    monkeypatch.setattr("alarm_backends.service.preparation.aiops.warmup.enqueue_missing_history", enqueue)

    def partial(data, dimensions, **kwargs):
        if dimensions["mocked"] == "cold":
            raise RuntimeError("('1583143', 'short history')")
        return [dict(data[0], is_anomaly=0)]

    (cycle,) = predict_batch([("cold", 60), ("ok", 60)], partial)
    assert cycle["matched_points"] == "1"
    assert cycle["batch_failed_requests"] == "1"
    enqueue.assert_called_once()
    assert enqueue.call_args.args[1][0][0] == {"mocked": "cold", "strategy_id": 101}
