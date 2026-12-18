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

from alarm_backends.service.access.data import processor as access_processor
from alarm_backends.service.access.data.processor import AccessBatchDataProcess, AccessDataProcess
from alarm_backends.service.detect import process as detect_process
from alarm_backends.service.trigger import runner
from api.unify_query.query_user import get_backend_query_username
from core.errors.alarm_backends import LockError


def test_access_data_process_exposes_inline_trigger_entry():
    assert callable(getattr(AccessDataProcess, "run_inline_trigger", None))


def test_access_merge_records_item_pair_after_anomaly_is_pushed(mocker):
    processor = object.__new__(AccessDataProcess)
    processor.strategy_group_key = "group"
    processor.record_list = []
    processor.inline_trigger_items = []
    item = mocker.MagicMock(id=1, no_data_config={"is_enabled": False})
    item.strategy.id = 10
    processor.items = [item]

    inline_candidate = mocker.MagicMock()
    inline_candidate.outputs = {1: ["anomaly"]}
    inline_candidate.inline_trigger_items = [1]
    cached = mocker.patch("bkmonitor.utils.user.get_cached_backend_username", return_value="tenant-user")
    inline_candidate.double_check.side_effect = lambda _: get_backend_query_username("tenant-a")
    detect_process_class = mocker.patch.object(
        detect_process,
        "DetectProcess",
        return_value=inline_candidate,
    )
    mocker.patch.object(access_processor, "PriorityChecker")
    mocker.patch.object(access_processor, "metrics")
    producer_context = mocker.patch.object(
        access_processor,
        "check_result_producer",
        create=True,
    )

    processor._detect_and_push_abnormal()

    producer_context.assert_not_called()
    cached.assert_called_once_with("tenant-a")
    assert get_backend_query_username("tenant-a") is None
    detect_process_class.assert_called_once_with(10)
    inline_candidate.push_data.assert_called_once_with()
    assert processor.inline_trigger_items == [(10, 1)]


def test_access_data_process_runs_recorded_items_and_continues_after_lock_error(mocker):
    processor = object.__new__(AccessDataProcess)
    processor.inline_trigger_items = [(10, 1), (10, 2)]
    publish_anomaly_signals = mocker.MagicMock()
    processor.publish_anomaly_signals = publish_anomaly_signals
    mocker.patch.object(access_processor.settings, "ENABLE_DETECT_INLINE_TRIGGER", False)
    run_trigger_item = mocker.patch.object(
        runner,
        "run_trigger_item",
        side_effect=[LockError(msg="locked"), 1],
    )

    processor.run_inline_trigger()

    assert run_trigger_item.call_args_list == [
        mocker.call(10, 1, executor="detect_inline"),
        mocker.call(10, 2, executor="detect_inline"),
    ]
    publish_anomaly_signals.assert_called_once_with(["10.1"])


def test_access_merge_records_no_inline_item_when_detect_publishes_signal(mocker):
    processor = object.__new__(AccessDataProcess)
    processor.strategy_group_key = "group"
    processor.record_list = []
    processor.inline_trigger_items = []
    item = mocker.MagicMock(id=1, no_data_config={"is_enabled": False})
    item.strategy.id = 10
    processor.items = [item]

    inline_candidate = mocker.MagicMock()
    inline_candidate.outputs = {1: ["anomaly"]}
    inline_candidate.inline_trigger_items = []
    mocker.patch.object(detect_process, "DetectProcess", return_value=inline_candidate)
    mocker.patch.object(access_processor, "PriorityChecker")
    mocker.patch.object(access_processor, "metrics")
    producer_context = mocker.patch.object(
        access_processor,
        "check_result_producer",
        create=True,
    )

    processor._detect_and_push_abnormal()

    producer_context.assert_not_called()
    assert processor.inline_trigger_items == []


def test_access_batch_result_returns_inline_trigger_items(mocker):
    processor = object.__new__(AccessBatchDataProcess)
    processor.strategy_group_key = "group"
    processor.batch_timestamp = 1
    processor.sub_task_id = "1.2"
    processor.process_counts = {}
    processor.inline_trigger_items = [(10, 1), (10, 2)]
    processor.access_detect_merged = True
    mocker.patch.object(AccessDataProcess, "process", return_value=None)
    batch_result_key = mocker.patch.object(access_processor.key, "ACCESS_BATCH_DATA_RESULT_KEY")
    batch_result_key.get_key.return_value = "batch-result"

    processor.process()

    payload = json.loads(batch_result_key.client.lpush.call_args.args[1])
    assert payload["inline_trigger_items"] == [[10, 1], [10, 2]]
    assert payload["access_detect_merged"] is True


def test_access_main_collects_unique_inline_items_from_batch_results(mocker):
    processor = object.__new__(AccessDataProcess)
    processor.strategy_group_key = "group"
    processor.batch_timestamp = 1
    processor.batch_count = 3
    processor.sub_task_id = "1.1"
    processor.process_counts = {}
    processor.inline_trigger_items = [(10, 1)]
    processor.check_result_opportunity_high_load = True
    processor.access_detect_merged = True
    processor.check_result_opportunity_trim_ready = False
    processor.batch_log = mocker.MagicMock()
    processor.publish_anomaly_signals = mocker.MagicMock()

    batch_result_key = mocker.patch.object(access_processor.key, "ACCESS_BATCH_DATA_RESULT_KEY")
    batch_result_key.get_key.return_value = "batch-result"
    batch_result_key.client.brpop.side_effect = [
        (
            "batch-result",
            json.dumps(
                {
                    "sub_task_id": "1.2",
                    "result": True,
                    "error": "",
                    "process_counts": {},
                    "inline_trigger_items": [[10, 1], [10, 2]],
                    "access_detect_merged": True,
                }
            ),
        ),
        (
            "batch-result",
            json.dumps(
                {
                    "sub_task_id": "1.3",
                    "result": True,
                    "error": "",
                    "process_counts": {},
                    "inline_trigger_items": [[10, 2], [11, 3]],
                    "access_detect_merged": True,
                }
            ),
        ),
    ]
    mocker.patch.object(access_processor.base.BaseAccessProcess, "process", return_value=None)
    mocker.patch.object(access_processor, "metrics")

    processor.process()

    assert processor.inline_trigger_items == [(10, 1), (10, 2), (11, 3)]
    assert processor.check_result_opportunity_trim_ready is True
    processor.publish_anomaly_signals.assert_not_called()


def test_access_main_publishes_all_strategy_item_signals_when_batch_result_times_out(mocker):
    processor = object.__new__(AccessDataProcess)
    processor.strategy_group_key = "group"
    processor.batch_timestamp = 100
    processor.batch_count = 2
    processor.sub_task_id = "100.1"
    processor.process_counts = {}
    processor.inline_trigger_items = [(10, 1)]
    processor.check_result_opportunity_high_load = True
    processor.access_detect_merged = True
    processor.check_result_opportunity_trim_ready = False
    processor.batch_log = mocker.MagicMock()
    item_1 = mocker.MagicMock(id=1)
    item_1.strategy.id = 10
    item_2 = mocker.MagicMock(id=2)
    item_2.strategy.id = 10
    item_3 = mocker.MagicMock(id=3)
    item_3.strategy.id = 11
    processor._items = [item_1, item_2, item_3]
    publish_anomaly_signals = mocker.MagicMock()
    processor.publish_anomaly_signals = publish_anomaly_signals

    batch_result_key = mocker.patch.object(access_processor.key, "ACCESS_BATCH_DATA_RESULT_KEY")
    batch_result_key.get_key.return_value = "batch-result"
    batch_result_key.client.brpop.return_value = None
    mocker.patch.object(access_processor.base.BaseAccessProcess, "process", return_value=None)
    mocker.patch.object(access_processor, "metrics")
    mocker.patch.object(access_processor.constants, "CONST_MINUTES", 0)

    processor.process()

    publish_anomaly_signals.assert_called_once_with(["10.1", "10.2", "11.3"])
    assert processor.check_result_opportunity_trim_ready is False


def test_access_opportunity_trim_is_not_scheduled_when_not_ready(mocker):
    processor = object.__new__(AccessDataProcess)
    processor.strategy_group_key = "group"
    processor.check_result_opportunity_trim_ready = False
    claim = mocker.patch(
        "alarm_backends.core.detect_result.opportunity.claim_opportunity_trim",
        create=True,
    )

    assert processor.schedule_check_result_opportunity_trim() is False
    claim.assert_not_called()


def test_access_opportunity_trim_claims_before_enqueue(mocker):
    processor = object.__new__(AccessDataProcess)
    processor.strategy_group_key = "group"
    processor.check_result_opportunity_trim_ready = True
    claim = mocker.patch(
        "alarm_backends.core.detect_result.opportunity.claim_opportunity_trim",
        return_value=True,
        create=True,
    )
    task = mocker.patch(
        "alarm_backends.core.detect_result.tasks.async_trim_check_result_opportunity",
        create=True,
    )
    mocker.patch.object(access_processor.time, "time", return_value=123.0)

    assert processor.schedule_check_result_opportunity_trim() is True
    claim.assert_called_once_with("group", 123.0)
    task.apply_async.assert_called_once_with(args=("group", 123.0), expires=600)


def test_access_opportunity_trim_does_not_clear_claim_when_enqueue_fails(mocker):
    processor = object.__new__(AccessDataProcess)
    processor.strategy_group_key = "group"
    processor.check_result_opportunity_trim_ready = True
    claim = mocker.patch(
        "alarm_backends.core.detect_result.opportunity.claim_opportunity_trim",
        return_value=True,
    )
    task = mocker.patch(
        "alarm_backends.core.detect_result.tasks.async_trim_check_result_opportunity",
    )
    task.apply_async.side_effect = RuntimeError("queue unavailable")
    mocker.patch.object(access_processor.time, "time", return_value=123.0)

    assert processor.schedule_check_result_opportunity_trim() is False
    claim.assert_called_once_with("group", 123.0)
    task.apply_async.assert_called_once_with(args=("group", 123.0), expires=600)
