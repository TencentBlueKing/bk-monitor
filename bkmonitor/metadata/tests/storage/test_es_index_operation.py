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
from metadata.models import ESStorage, StorageClusterRecord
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


@pytest.mark.parametrize("reason", ["EXPIRED", "HISTORY", "WARM"])
def test_rotation_preserves_pending_retries_and_reopens_failed(storage, mocker, reason):
    clock = mocker.patch("metadata.models.es_index_operation.timezone.now", return_value=timezone.now())
    Operation.mark(storage, 1, ["a"], reason)
    for attempt in range(1, 4):
        task = Operation.take_next(1, {})
        task.finish("Timeout")
        if attempt < 3:
            retry_at = task.next_retry_at
            Operation.mark(storage, 1, ["a"], reason)
            task.refresh_from_db()
            assert task.attempts == attempt
            assert task.next_retry_at == retry_at
            assert Operation.take_next(1, {}) is None
        clock.return_value += timedelta(minutes=2)
    task.refresh_from_db()
    assert task.status == Operation.FAILED
    assert task.attempts == 3
    assert Operation.take_next(1, {}) is None

    Operation.mark(storage, 1, ["a"], reason)
    task.refresh_from_db()
    assert task.status == Operation.PENDING
    assert task.attempts == 0
    assert task.last_error == ""
    assert task.finished_at is None
    assert Operation.take_next(1, {}).pk == task.pk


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


FIRST = "v2_demo_table_20000101_0"
SECOND = "v2_demo_table_20000102_0"


@pytest.fixture
def worker(settings, mocker):
    settings.ES_INDEX_MAINTENANCE_CONFIG = {"cluster_ids": [1]}
    mocker.patch("metadata.task.tasks.renewing_share_lock", side_effect=lambda *a: nullcontext(lambda: None))
    client = mocker.patch("metadata.models.storage.es_tools.get_client").return_value
    client.indices.get_alias.side_effect = lambda index: {index: {"aliases": {}}}
    return client


def test_worker_targets_one_index(storage, worker, settings):
    Operation.mark(storage, 1, [FIRST, SECOND], "EXPIRED")
    execute_es_index_operation(1)
    execute_es_index_operation(1)
    worker.indices.delete.assert_called_once_with(index=FIRST)
    assert Operation.objects.get(index_name=FIRST).status == Operation.DONE
    assert Operation.objects.get(index_name=SECOND).status == Operation.PENDING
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
    Operation.mark(storage, 1, [FIRST, SECOND], "WARM")
    indices = mocker.patch("metadata.models.storage.IndexList")
    indices.return_value.indices = [FIRST]
    allocation = mocker.patch("metadata.models.storage.curator.Allocation")
    execute_es_index_operation(1)
    indices.assert_called_once_with(worker, index_names=[FIRST])
    allocation.return_value.do_action.assert_called_once_with()
    assert Operation.objects.get(index_name=FIRST).status == Operation.DONE


def test_worker_no_lock_or_blacklisted(storage, worker, settings, mocker):
    Operation.mark(storage, 1, [FIRST], "EMPTY")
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
    Operation.mark(storage, 1, [FIRST], "EXPIRED")
    worker.indices.delete.side_effect = [TimeoutError(), NotFoundError(404, "missing", None)]
    execute_es_index_operation(1)
    assert Operation.objects.get().last_error == "TimeoutError"
    clock.return_value += timedelta(minutes=1)
    execute_es_index_operation(1)
    assert Operation.objects.get().status == Operation.CANCELLED


@pytest.mark.parametrize("raw", ["{", "null", "42", f'"{FIRST}"', f'{{"{FIRST}": true}}'])
def test_invalid_long_term_settings_do_not_block_expiry(storage, worker, raw):
    storage.long_term_storage_settings = raw
    storage.save()
    Operation.mark(storage, 1, [FIRST], "EXPIRED")
    execute_es_index_operation(1)
    worker.indices.delete.assert_called_once_with(index=FIRST)
    assert Operation.objects.get().status == Operation.DONE


@pytest.mark.parametrize("change", ["retention", "write_alias", "long_term", "cluster", "missing", "snapshot"])
def test_cancel_expired_when_conditions_change(storage, worker, change, mocker):
    Operation.mark(storage, 1, [FIRST], "EXPIRED")
    if change == "retention":
        yesterday = (storage.now - timedelta(days=2)).strftime("%Y%m%d")
        worker.indices.get_alias.side_effect = lambda index: {index: {"aliases": {f"demo_table_{yesterday}_read": {}}}}
        storage.retention = 30
    elif change == "write_alias":
        alias = f"write_{storage.now:%Y%m%d}_demo_table"
        worker.indices.get_alias.side_effect = lambda index: {index: {"aliases": {alias: {}}}}
    elif change == "long_term":
        storage.long_term_storage_settings = f'["{FIRST}"]'
    elif change == "cluster":
        storage.storage_cluster_id = 2
    elif change == "missing":
        worker.indices.get_alias.side_effect = lambda index: {}
    elif change == "snapshot":
        mocker.patch.object(ESStorage, "can_delete", return_value=True)
        mocker.patch.object(ESStorage, "have_snapshot_conf", new_callable=mocker.PropertyMock, return_value=True)
    storage.save()
    execute_es_index_operation(1)
    worker.indices.delete.assert_not_called()
    assert Operation.objects.get().status == Operation.CANCELLED


@pytest.mark.parametrize("written", [True, False])
def test_empty_index_rechecks_unrefreshed_writes(storage, worker, written):
    Operation.mark(storage, 1, [FIRST], "EMPTY")
    worker.indices.get_alias.side_effect = lambda index: {FIRST: {"aliases": {}}, SECOND: {"aliases": {}}}
    primary = {"docs": {"count": 0}, "indexing": {"index_total": int(written), "index_current": 0}}
    worker.indices.stats.return_value = {
        "_shards": {"successful": 1, "total": 1},
        "indices": {FIRST: {"primaries": primary}},
    }
    execute_es_index_operation(1)
    worker.indices.stats.assert_called_once_with(index=FIRST, metric="docs,indexing")
    if written:
        worker.indices.delete.assert_not_called()
    else:
        worker.indices.delete.assert_called_once_with(index=FIRST)


@pytest.mark.parametrize("moved_back", [True, False])
def test_history_rechecks_target(storage, worker, moved_back):
    storage.storage_cluster_id = 2
    storage.save()
    record = StorageClusterRecord.objects.create(table_id=storage.table_id, cluster_id=1, is_current=False)
    Operation.mark(storage, 1, [FIRST], "HISTORY")
    if moved_back:
        record.is_current = True
        record.save()
        storage.storage_cluster_id = 1
        storage.save()
    execute_es_index_operation(1)
    if moved_back:
        worker.indices.delete.assert_not_called()
    else:
        worker.indices.delete.assert_called_once_with(index=FIRST)


def test_recheck_failure_retries_without_deleting(storage, worker):
    Operation.mark(storage, 1, [FIRST], "EXPIRED")
    worker.indices.get_alias.side_effect = TimeoutError()
    execute_es_index_operation(1)
    worker.indices.delete.assert_not_called()
    assert Operation.objects.get().status == Operation.PENDING


def test_cancel_disabled_reallocation(storage, worker, mocker):
    Operation.mark(storage, 1, [FIRST], "WARM")
    allocation = mocker.patch("metadata.models.storage.curator.Allocation")
    execute_es_index_operation(1)
    allocation.assert_not_called()
    assert Operation.objects.get().status == Operation.CANCELLED


def test_retention_extended_after_alias_removal(storage, worker):
    recent = f"v2_demo_table_{storage.now - timedelta(days=10):%Y%m%d}_0"
    Operation.mark(storage, 1, [recent], "EXPIRED")
    storage.retention = 30
    storage.save()
    execute_es_index_operation(1)
    worker.indices.delete.assert_not_called()
    assert Operation.objects.get().status == Operation.CANCELLED


def test_latest_empty_index_is_preserved(storage, worker):
    Operation.mark(storage, 1, [SECOND], "EMPTY")
    worker.indices.get_alias.side_effect = lambda index: {FIRST: {"aliases": {}}, SECOND: {"aliases": {}}}
    execute_es_index_operation(1)
    worker.indices.stats.assert_not_called()
    worker.indices.delete.assert_not_called()
    assert Operation.objects.get().status == Operation.CANCELLED


@pytest.mark.parametrize("still_expired", [False, True])
def test_warm_scan_after_failed_delete(storage, still_expired):
    Operation.mark(storage, 1, [FIRST], "EXPIRED")
    Operation.objects.filter(index_name=FIRST).update(status=Operation.FAILED, attempts=3)
    if still_expired:
        Operation.mark(storage, 1, [FIRST], "EXPIRED")
    Operation.mark(storage, 1, [FIRST], "WARM")

    task = Operation.objects.get()
    assert task.status == Operation.PENDING
    assert task.attempts == 0
    assert task.operation == (Operation.DELETE if still_expired else Operation.REALLOCATE)
    assert task.reason == ("EXPIRED" if still_expired else "WARM")


@pytest.mark.parametrize("days", [-1, 0, 1])
@pytest.mark.parametrize("history", [True, False])
def test_unaliased_index_protection_by_cluster(storage, worker, days, history):
    if history:
        storage.storage_cluster_id = 2
        storage.save()
        StorageClusterRecord.objects.create(table_id=storage.table_id, cluster_id=1, is_current=False)
    name = f"v2_demo_table_{storage.now + timedelta(days=days):%Y%m%d}_0"
    Operation.mark(storage, 1, [name], "HISTORY" if history else "EXPIRED")
    execute_es_index_operation(1)
    if history and days != 0:
        worker.indices.delete.assert_called_once_with(index=name)
        assert Operation.objects.get().status == Operation.DONE
    else:
        worker.indices.delete.assert_not_called()
        assert Operation.objects.get().status == Operation.CANCELLED
