"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import logging

from alarm_backends.core.cache import key
from alarm_backends.service.detect.process import DetectProcess
from alarm_backends.service.scheduler.app import app, periodic_task
from core.errors.alarm_backends import LockError
from core.prometheus import metrics

logger = logging.getLogger("detect")


@app.task(ignore_result=True, queue="celery_service")
def run_detect(strategy_id, inline_trigger_enabled=None):
    from alarm_backends.service.detect.group_batch import configured

    if configured(strategy_id):
        from alarm_backends.service.detect.group_batch_runner import dispatch

        return dispatch(strategy_id)
    client = key.DATA_SIGNAL_KEY.client
    data_signal_key = key.DATA_SIGNAL_KEY.get_key()
    exc = None
    try:
        processor = DetectProcess(strategy_id, inline_trigger_enabled=inline_trigger_enabled)
        processor.process()
    except LockError:
        logger.info(f"Failed to acquire lock. on strategy({strategy_id})")
        client.delay("lpush", data_signal_key, strategy_id, delay=20)
    except Exception as e:
        exc = e
        logger.exception(f"Process strategy({strategy_id}) exception, {e}")
    else:
        # 当前策略待检测数据过多
        if processor.is_busy:
            run_detect.apply_async(args=(strategy_id,))
            logger.info(f"detect processor is busy with strategy({strategy_id})")

    metrics.DETECT_PROCESS_COUNT.labels(
        strategy_id=metrics.TOTAL_TAG, status=metrics.StatusEnum.from_exc(exc), exception=exc
    ).inc()

    metrics.report_all()


@app.task(ignore_result=True, queue="celery_service_aiops")
def run_detect_with_sdk(strategy_id):
    # AIOPS worker only performs detection; Kafka delivery stays on the dedicated Trigger worker.
    return run_detect(strategy_id, inline_trigger_enabled=False)


@app.task(
    ignore_result=True,
    queue="celery_service_aiops",
    acks_late=True,
    reject_on_worker_lost=True,
    soft_time_limit=45,
    time_limit=60,
)
def predict_acd_batch(strategy_id, item_id, timestamp, chunk, token):
    from alarm_backends.service.detect.group_batch_runner import predict_batch

    predict_batch(strategy_id, item_id, timestamp, chunk, token)
    dispatch_acd_window.delay(strategy_id)


@app.task(
    ignore_result=True,
    queue="celery_service_aiops",
    acks_late=True,
    reject_on_worker_lost=True,
    soft_time_limit=45,
    time_limit=60,
)
def finalize_acd_window(strategy_id, item_id, timestamp, token):
    from alarm_backends.service.detect.group_batch_runner import finalize

    finalize(strategy_id, item_id, timestamp, token)
    dispatch_acd_window.delay(strategy_id)


@app.task(ignore_result=True, queue="celery_service", soft_time_limit=20, time_limit=30)
def dispatch_acd_window(strategy_id):
    from alarm_backends.service.detect.group_batch_runner import dispatch

    dispatch(strategy_id)


# Recovery must not depend on a new metric point or a successful broker publish.
# The empty default makes this periodic task a no-op for existing installations.
@periodic_task(run_every=10, queue="celery_service", soft_time_limit=20, time_limit=30)
def recover_acd_windows():
    from django.conf import settings

    for strategy_id in settings.AIOPS_ACD_GROUP_TASK_STRATEGY_IDS:
        try:
            dispatch_acd_window.delay(strategy_id)
        except Exception:
            logger.exception("Failed to schedule ACD window recovery for strategy(%s)", strategy_id)
