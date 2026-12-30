"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from contextlib import nullcontext
from datetime import timedelta

import pytest
from django.utils import timezone

from metadata.models import ESIndexOperation as Operation
from metadata.models import ESStorage
from metadata.task.config_refresh import refresh_es_index_operations
from metadata.task.tasks import execute_es_index_operation

pytestmark = pytest.mark.django_db(databases="__all__")


@pytest.fixture
def storage():
    return ESStorage.objects.create(table_id="demo.table", storage_cluster_id=1, date_format="%Y%m%d")


def test_queue_precedence_and_tenant_scope(storage):
    Operation.mark(storage, 1, ["one", "two"], "WARM")
    Operation.mark(storage, 1, ["one"], "EXPIRED")
    queued = Operation.objects.get(index_name="one")
    Operation.mark(storage, 1, ["one"], "WARM")
    Operation.mark(storage, 1, ["one"], "EXPIRED")
    storage.bk_tenant_id = "other"
    Operation.mark(storage, 1, ["one"], "WARM")
    assert Operation.objects.count() == 3
    task = Operation.take_next(1, {})
    assert task.pk == queued.pk
    assert task.operation == Operation.DELETE
    assert task.marked_at == queued.marked_at


def test_intervals_and_cooldown_restart(storage, mocker):
    now = timezone.now()
    clock = mocker.patch("metadata.models.es_index_operation.timezone.now", return_value=now)
    Operation.mark(storage, 1, ["a", "b"], "EXPIRED")
    Operation.mark(storage, 1, ["c", "d"], "WARM")
    Operation.mark(storage, 2, ["e"], "HISTORY")
    first = Operation.take_next(1, {})
    first.finish()
    assert Operation.take_next(2, {}).index_name == "e"
    clock.return_value = now + timedelta(seconds=59)
    assert Operation.take_next(1, {}) is None
    clock.return_value = now + timedelta(seconds=60)
    Operation.take_next(1, {}).finish()
    clock.return_value = now + timedelta(seconds=1859)
    assert Operation.take_next(1, {}) is None
    clock.return_value = now + timedelta(seconds=1860)
    cold = Operation.take_next(1, {})
    assert cold.operation == Operation.REALLOCATE
    cold.finish()
    Operation.mark(storage, 1, [cold.index_name], "EXPIRED")
    assert Operation.take_next(1, {}) is None
    clock.return_value += timedelta(seconds=120)
    assert Operation.take_next(1, {}).operation == Operation.DELETE


def test_retry_does_not_reset_on_rotation(storage, mocker):
    clock = mocker.patch("metadata.models.es_index_operation.timezone.now", return_value=timezone.now())
    Operation.mark(storage, 1, ["a"], "EXPIRED")
    for attempt in range(1, 4):
        task = Operation.take_next(1, {})
        task.finish("Timeout")
        Operation.mark(storage, 1, ["a"], "EXPIRED")
        assert Operation.take_next(1, {}) is None
        clock.return_value += timedelta(minutes=attempt)
    task.refresh_from_db()
    assert task.status == Operation.FAILED
    assert task.attempts == 3


def test_interrupted_request_honors_cooldown(storage):
    Operation.mark(storage, 1, ["a"], "EXPIRED")
    task = Operation.take_next(1, {})
    assert Operation.take_next(1, {}) is None
    task.refresh_from_db()
    assert task.status == Operation.PENDING
    assert task.last_delete_at is not None


def test_dispatch_and_pause(storage, mocker, settings):
    dispatch = mocker.patch.object(execute_es_index_operation, "delay")
    mocker.patch("metadata.task.tasks.renewing_share_lock", side_effect=lambda *a: nullcontext(lambda: None))
    Operation.mark(storage, 1, ["one", "two"], "EXPIRED")
    settings.ES_INDEX_MAINTENANCE_CONFIG = {}
    refresh_es_index_operations()
    dispatch.assert_not_called()
    settings.ES_INDEX_MAINTENANCE_CONFIG = {"cluster_ids": [1], "overrides": {"1": {"paused": True}}}
    execute_es_index_operation(1)
    assert Operation.objects.filter(status=Operation.PENDING).count() == 2
    settings.ES_INDEX_MAINTENANCE_CONFIG = {"cluster_ids": [1]}
    refresh_es_index_operations()
    dispatch.assert_called_once_with(1)


@pytest.fixture
def worker(settings, mocker):
    settings.ES_INDEX_MAINTENANCE_CONFIG = {"cluster_ids": [1]}
    mocker.patch("metadata.task.tasks.renewing_share_lock", side_effect=lambda *a: nullcontext(lambda: None))
    return mocker.patch("metadata.models.storage.es_tools.get_client").return_value


def test_worker_targets_one_index(storage, worker, settings):
    Operation.mark(storage, 1, ["a", "b"], "EXPIRED")
    execute_es_index_operation(1)
    execute_es_index_operation(1)
    worker.indices.delete.assert_called_once_with(index="a")
    assert Operation.objects.get(index_name="a").status == Operation.DONE
    assert Operation.objects.get(index_name="b").status == Operation.PENDING
    settings.ES_INDEX_MAINTENANCE_CONFIG["overrides"] = {"1": {"delete_interval_seconds": 0}}
    execute_es_index_operation(1)
    assert worker.indices.delete.call_count == 2


def test_worker_allocate_one(storage, worker, mocker):
    storage.warm_phase_days = 1
    storage.warm_phase_settings = {
        "allocation_attr_name": "tier",
        "allocation_attr_value": "cold",
        "allocation_type": "require",
    }
    storage.save()
    Operation.mark(storage, 1, ["a", "b"], "WARM")
    indices = mocker.patch("metadata.models.storage.IndexList")
    indices.return_value.indices = ["a"]
    allocation = mocker.patch("metadata.models.storage.curator.Allocation")
    execute_es_index_operation(1)
    indices.assert_called_once_with(worker, index_names=["a"])
    allocation.return_value.do_action.assert_called_once_with()
    assert Operation.objects.get(index_name="a").status == Operation.DONE


def test_worker_no_lock_or_blacklisted(storage, worker, settings, mocker):
    Operation.mark(storage, 1, ["a"], "EMPTY")
    settings.ES_CLUSTER_BLACKLIST = [1]
    execute_es_index_operation(1)
    settings.ES_CLUSTER_BLACKLIST = []
    mocker.patch("metadata.task.tasks.renewing_share_lock", return_value=nullcontext(None))
    execute_es_index_operation(1)
    worker.indices.delete.assert_not_called()
    assert Operation.objects.get().status == Operation.PENDING


def test_worker_timeout_then_missing_index(storage, worker, mocker):
    from elasticsearch import NotFoundError

    clock = mocker.patch("metadata.models.es_index_operation.timezone.now", return_value=timezone.now())
    Operation.mark(storage, 1, ["a"], "EXPIRED")
    worker.indices.delete.side_effect = [TimeoutError(), NotFoundError(404, "missing", None)]
    execute_es_index_operation(1)
    assert Operation.objects.get().last_error == "TimeoutError"
    clock.return_value += timedelta(minutes=1)
    execute_es_index_operation(1)
    assert Operation.objects.get().status == Operation.CANCELLED
