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
from metadata.models import ESIndexMaintenancePolicy as Policy
from metadata.models import ESStorage, StorageClusterRecord
from metadata.service.es_index_maintenance import confirm_index_operation
from metadata.task.config_refresh import refresh_es_index_operations
from metadata.task.tasks import execute_es_index_operation

pytestmark = pytest.mark.django_db(databases="__all__")


@pytest.fixture
def storage():
    return ESStorage.objects.create(table_id="demo.table", storage_cluster_id=1, date_format="%Y%m%d")


def test_queue_precedence_and_tenant_scope(storage):
    Operation.mark(storage, 1, ["one", "two"], "WARM")
    Operation.mark(storage, 1, ["one"], "EXPIRED")
    queued = Operation.objects.get(index_name="one", operation=Operation.DELETE)
    Operation.mark(storage, 1, ["one"], "WARM")
    Operation.mark(storage, 1, ["one"], "EXPIRED")
    storage.bk_tenant_id = "other"
    Operation.mark(storage, 1, ["one"], "WARM")
    assert Operation.objects.filter(status=Operation.PENDING).count() == 3
    task = Operation.take_next(1, {})
    assert task.pk == queued.pk
    assert task.operation == Operation.DELETE
    assert task.marked_at == queued.marked_at


def test_intervals_without_cross_operation_cooldown(storage, mocker):
    now = timezone.now()
    clock = mocker.patch("metadata.models.es_index_operation.timezone.now", return_value=now)
    Operation.mark(storage, 1, ["a", "b"], "EXPIRED")
    Operation.mark(storage, 1, ["c", "d"], "WARM")
    Operation.mark(storage, 2, ["e"], "HISTORY")
    first = Operation.take_next(1, {})
    first.submitting()
    first.finish()
    assert Operation.take_next(2, {}).index_name == "e"
    clock.return_value = now + timedelta(seconds=59)
    cold = Operation.take_next(1, {})
    assert cold.operation == Operation.REALLOCATE
    cold.finish()
    clock.return_value = now + timedelta(seconds=60)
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


def test_running_request_not_reclaimed_by_next_tick(storage):
    Operation.mark(storage, 1, ["a"], "EXPIRED")
    task = Operation.take_next(1, {})
    assert Operation.take_next(1, {}) is None
    task.refresh_from_db()
    assert task.status == Operation.RUNNING


def test_dispatch_and_pause(storage, mocker, settings):
    dispatch = mocker.patch.object(execute_es_index_operation, "delay")
    mocker.patch("metadata.task.tasks.renewing_share_lock", side_effect=lambda *a: nullcontext(lambda: None))
    Operation.mark(storage, 1, ["one", "two"], "EXPIRED")
    refresh_es_index_operations()
    dispatch.assert_not_called()
    policy = Policy.objects.create(cluster_id=1, enabled=True, paused=True)
    execute_es_index_operation(1)
    assert Operation.objects.filter(status=Operation.PENDING).count() == 2
    policy.paused = False
    policy.save()
    refresh_es_index_operations()
    dispatch.assert_called_once_with(1)


FIRST = "v2_demo_table_20000101_0"
SECOND = "v2_demo_table_20000102_0"


@pytest.fixture
def worker(settings, mocker):
    Policy.objects.create(cluster_id=1, enabled=True)
    mocker.patch.object(execute_es_index_operation, "apply_async")
    mocker.patch("metadata.task.tasks.renewing_share_lock", side_effect=lambda *a: nullcontext(lambda: None))
    client = mocker.patch("metadata.models.storage.es_tools.get_client").return_value
    client.indices.get_alias.side_effect = lambda index: {index: {"aliases": {}}}
    client.indices.delete.return_value = {"acknowledged": True}
    client.indices.exists.return_value = False
    return client


def test_worker_targets_one_index(storage, worker, settings):
    Operation.mark(storage, 1, [FIRST, SECOND], "EXPIRED")
    execute_es_index_operation(1)
    execute_es_index_operation(1)
    worker.indices.delete.assert_called_once_with(index=FIRST)
    assert Operation.objects.get(index_name=FIRST).status == Operation.DONE
    assert Operation.objects.get(index_name=SECOND).status == Operation.PENDING
    Policy.objects.update(delete_config={"interval_seconds": 0})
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
    indices = mocker.patch("metadata.service.es_index_maintenance.IndexList")
    indices.return_value.indices = [FIRST]
    allocation = mocker.patch("metadata.models.storage.curator.Allocation")
    worker.cluster.state.return_value = {
        "routing_table": {"indices": {FIRST: {"shards": {"0": [{"state": "RELOCATING"}]}}}}
    }
    execute_es_index_operation(1)
    indices.assert_called_once_with(worker, index_names=[FIRST])
    worker.indices.put_settings.assert_called_once_with(
        index=FIRST, body={"index.routing.allocation.require.tier": "cold"}
    )
    allocation.assert_not_called()
    assert Operation.objects.get(index_name=FIRST).status == Operation.CONFIRMING
    worker.cluster.state.return_value = {
        "nodes": {"n": {"attributes": {"tier": "cold"}, "name": "test"}},
        "routing_table": {"indices": {FIRST: {"shards": {"0": [{"state": "STARTED", "node": "n"}]}}}},
    }
    Operation.objects.filter(status=Operation.CONFIRMING).update(next_check_at=timezone.now())
    execute_es_index_operation(1)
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

    clock = mocker.patch("metadata.models.es_index_operation.timezone.now", return_value=timezone.now())
    Operation.mark(storage, 1, [FIRST], "EXPIRED")
    worker.indices.delete.side_effect = TimeoutError()
    worker.indices.exists.side_effect = [True, False]
    execute_es_index_operation(1)
    assert Operation.objects.get().last_error == "TimeoutError"
    clock.return_value += timedelta(minutes=1)
    execute_es_index_operation(1)
    assert Operation.objects.get().status == Operation.DONE
    worker.indices.delete.assert_called_once()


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

    task = Operation.objects.get(status=Operation.PENDING)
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


def test_policy_inherits_defaults_and_explicit_zero(mocker):
    from metadata.models import ClusterInfo

    mocker.patch.object(
        ClusterInfo.objects, "filter"
    ).return_value.values_list.return_value.first.return_value = "owner"
    assert not Policy.resolve(1)["enabled"]
    Policy.objects.create(enabled=True, delete_config={"interval_seconds": 60, "max_concurrency": 2})
    Policy.objects.create(bk_tenant_id="owner", paused=True, delete_config={"interval_seconds": 5})
    Policy.objects.create(cluster_id=1, paused=True, delete_config={"interval_seconds": 10, "max_concurrency": 3})
    Policy.objects.create(bk_tenant_id="owner", cluster_id=1, paused=False, delete_config={"interval_seconds": 0})
    resolved = Policy.resolve(1)
    assert resolved["enabled"] and not resolved["paused"]
    assert resolved["delete_config"] == {"interval_seconds": 0, "max_concurrency": 3}
    assert Policy.resolve(2)["paused"]


def test_next_day_and_same_index_exclusion(storage):
    tomorrow = timezone.now() + timedelta(days=1)
    Operation.mark(storage, 1, [FIRST], "EXPIRED", scheduled_at=tomorrow)
    Operation.mark(storage, 1, [FIRST], "ALIAS")
    Operation.mark(storage, 1, [FIRST], "WARM")
    assert Operation.objects.count() == 3
    policy = {"execution_mode": "parallel", "max_concurrency": 2}
    task = Operation.take_next(1, policy)
    assert task.operation == Operation.DELETE_ALIAS
    assert Operation.take_next(1, policy) is None
    task.finish()
    assert Operation.take_next(1, policy).warm


def test_same_day_delete_preempts_queued_alias_and_warm(storage):
    for reason in ("ALIAS", "WARM", "EXPIRED"):
        Operation.mark(storage, 1, [FIRST], reason)
    assert Operation.objects.filter(status=Operation.CANCELLED).count() == 2
    assert Operation.take_next(1, {}).operation == Operation.DELETE


def test_confirmation_occupies_slot_and_pause_allows_check(storage, worker):
    Operation.mark(storage, 1, [FIRST, SECOND], "EXPIRED")
    worker.indices.exists.side_effect = [True, False]
    execute_es_index_operation(1)
    task = Operation.objects.get(index_name=FIRST)
    assert task.status == Operation.CONFIRMING
    assert Operation.take_next(1, {"max_concurrency": 2}) is None
    Policy.objects.update(paused=True)
    Operation.objects.filter(pk=task.pk).update(next_check_at=timezone.now())
    execute_es_index_operation(1)
    task.refresh_from_db()
    assert task.status == Operation.DONE
    worker.indices.delete.assert_called_once_with(index=FIRST)


@pytest.mark.parametrize("ack", [True, False])
def test_interval_requires_acceptance(storage, worker, ack):
    Policy.objects.update(delete_config={"execution_policy": "interval"})
    Operation.mark(storage, 1, [FIRST], "EXPIRED")
    worker.indices.delete.return_value = {"acknowledged": ack}
    worker.indices.exists.return_value = True
    execute_es_index_operation(1)
    assert Operation.objects.get().status == (Operation.DONE if ack else Operation.CONFIRMING)
    assert worker.indices.exists.call_count == int(not ack)


def test_alias_rechecks_names_and_leaves_index(storage, worker):
    storage.retention = 7
    storage.save()
    expired = "demo_table_20000101_read"
    keep = f"demo_table_{storage.now:%Y%m%d}_read"
    worker.indices.get_alias.side_effect = [
        {FIRST: {"aliases": {expired: {}, keep: {}}}},
        {FIRST: {"aliases": {keep: {}}}},
    ]
    worker.indices.delete_alias.return_value = {"acknowledged": True}
    Operation.mark(storage, 1, [FIRST], "ALIAS")
    execute_es_index_operation(1)
    worker.indices.delete_alias.assert_called_once_with(index=FIRST, name=expired)
    worker.indices.delete.assert_not_called()
    assert Operation.objects.get().status == Operation.DONE


@pytest.mark.parametrize("still_latest", [True, False])
def test_all_aliases_expired_rechecks_latest(storage, worker, still_latest):
    expired = "demo_table_20000101_read"
    aliases = {FIRST: {"aliases": {expired: {}}}}
    current = dict(aliases)
    if not still_latest:
        current[SECOND] = {"aliases": {}}
    worker.indices.get_alias.side_effect = [aliases, current, {FIRST: {"aliases": {}}}]
    worker.indices.delete_alias.return_value = {"acknowledged": True}
    Operation.mark(storage, 1, [FIRST], "ALIAS")
    execute_es_index_operation(1)
    worker.indices.delete.assert_not_called()
    if still_latest:
        worker.indices.delete_alias.assert_called_once_with(index=FIRST, name=expired)
        assert Operation.objects.get().status == Operation.DONE
    else:
        worker.indices.delete_alias.assert_not_called()
        assert Operation.objects.get().status == Operation.CANCELLED


def test_alias_never_promoted_to_delete(storage, worker):
    Operation.mark(storage, 1, [FIRST], "ALIAS")
    execute_es_index_operation(1)
    worker.indices.delete_alias.assert_not_called()
    worker.indices.delete.assert_not_called()
    assert Operation.objects.get().status == Operation.CANCELLED


@pytest.mark.parametrize("parallel", [True, False])
def test_parallel_limits(storage, parallel):
    Operation.mark(storage, 1, [FIRST], "EXPIRED")
    Operation.mark(storage, 1, [SECOND], "WARM")
    policy = {"max_concurrency": 2, "execution_mode": "parallel" if parallel else "serial"}
    assert not Operation.take_next(1, policy).warm
    assert bool(Operation.take_next(1, policy)) == parallel
    assert Operation.take_next(1, policy) is None


def test_cross_midnight_window_and_pending_delete(storage, mocker):
    local = timezone.localtime().replace(hour=1, minute=0)
    mocker.patch("metadata.models.es_index_operation.timezone.now", return_value=local)
    Operation.mark(storage, 1, [FIRST], "EXPIRED")
    Operation.mark(storage, 1, [SECOND], "WARM")
    assert Operation.take_next(
        1,
        {
            "time_windows": [{"start": "00:00", "end": "01:00"}],
            "warm_config": {"time_windows": [{"start": "23:00", "end": "02:00"}]},
        },
    ).warm


def test_interrupted_after_submit_confirms_without_resubmission(storage, worker):
    Operation.mark(storage, 1, [FIRST], "EXPIRED")
    task = Operation.take_next(1, {})
    task.submitting()
    Operation.objects.update(next_check_at=timezone.now())
    execute_es_index_operation(1)
    worker.indices.delete.assert_not_called()
    assert Operation.objects.get().status == Operation.DONE


@pytest.mark.parametrize(("size", "delay"), [(None, 60), (0, 0), (1024**3, 0), (1024**3 + 1, 3), (20 * 1024**3, 60)])
def test_size_intervals(size, delay):
    task = Operation(operation=Operation.DELETE, index_size_bytes=size)
    assert task.interval({"size_intervals": [{"max_gib": 10, "seconds": 3}, {"max_gib": 1, "seconds": 0}]}) == delay


@pytest.mark.parametrize(
    ("state", "tier", "expected"),
    [("RELOCATING", "cold", False), ("STARTED", "hot", False), ("STARTED", "cold", True), ("UNASSIGNED", None, False)],
)
def test_confirm_all_copies_on_target(storage, worker, state, tier, expected):
    task = Operation(
        operation=Operation.REALLOCATE,
        index_name=FIRST,
        cluster_id=1,
        target={"allocation_attr_name": "tier", "allocation_attr_value": "cold", "allocation_type": "include"},
    )
    worker.cluster.state.return_value = {
        "nodes": {"a": {"attributes": {"tier": "cold"}, "name": "a"}, "b": {"attributes": {"tier": tier}, "name": "b"}},
        "routing_table": {
            "indices": {FIRST: {"shards": {"0": [{"state": "STARTED", "node": "a"}, {"state": state, "node": "b"}]}}}
        },
    }
    assert confirm_index_operation(task) is expected


def test_seconds_followup_for_small_delete(storage, worker):
    Policy.objects.update(delete_config={"size_intervals": [{"max_gib": 1, "seconds": 3}]})
    Operation.mark(storage, 1, [FIRST, SECOND], "EXPIRED")
    worker.indices.stats.return_value = {"indices": {FIRST: {"total": {"store": {"size_in_bytes": 15}}}}}
    execute_es_index_operation(1)
    execute_es_index_operation.apply_async.assert_any_call(args=(1,), countdown=3)
    execute_es_index_operation(1)
    worker.indices.delete.assert_called_once_with(index=FIRST)


@pytest.mark.parametrize("status", [Operation.RUNNING, Operation.CONFIRMING])
def test_confirmation_timeout_releases_slot(storage, worker, status):
    Policy.objects.update(delete_config={"confirm_timeout_seconds": 1})
    Operation.mark(storage, 1, [FIRST, SECOND], "EXPIRED")
    task = Operation.take_next(1, {})
    task.submitting()
    past = timezone.now() - timedelta(minutes=2)
    Operation.objects.filter(pk=task.pk).update(status=status, next_check_at=past, submitted_at=past)
    worker.indices.exists.return_value = True
    execute_es_index_operation(1)
    task.refresh_from_db()
    assert task.status == Operation.PENDING
    assert task.last_error == "ConfirmationTimeout"
    assert task.next_check_at is None
    assert task.next_retry_at > timezone.now()
    assert Operation.take_next(1, {}).index_name == SECOND
    worker.indices.delete.assert_not_called()


def test_unapplied_delete_retries_after_confirmation_deadline(storage, worker, mocker):
    clock = mocker.patch("metadata.models.es_index_operation.timezone.now", return_value=timezone.now())
    Policy.objects.update(delete_config={"confirm_timeout_seconds": 5, "confirm_interval_seconds": 60})
    Operation.mark(storage, 1, [FIRST], "EXPIRED")
    worker.indices.delete.side_effect = [TimeoutError(), {"acknowledged": True}]
    worker.indices.exists.side_effect = [True, True, False]
    execute_es_index_operation(1)
    task = Operation.objects.get()
    assert task.next_check_at == clock.return_value + timedelta(seconds=5)
    clock.return_value = task.next_check_at
    execute_es_index_operation(1)
    task.refresh_from_db()
    assert task.status == Operation.PENDING
    worker.indices.delete.assert_called_once()
    clock.return_value = task.next_retry_at
    execute_es_index_operation(1)
    task.refresh_from_db()
    assert task.status == Operation.DONE
    assert worker.indices.delete.call_count == 2
    assert worker.indices.get_alias.call_count == 2


@pytest.mark.parametrize("reason,method", [("EXPIRED", "delete"), ("ALIAS", "delete_alias"), ("WARM", "put_settings")])
def test_interrupted_before_request_requeues(storage, worker, mocker, reason, method):
    if reason == "ALIAS":
        worker.indices.get_alias.side_effect = None
        worker.indices.get_alias.return_value = {
            FIRST: {"aliases": {"demo_table_20000101_read": {}, f"demo_table_{storage.now:%Y%m%d}_read": {}}}
        }
    elif reason == "WARM":
        storage.warm_phase_days = 1
        storage.warm_phase_settings = {
            "allocation_attr_name": "tier",
            "allocation_attr_value": "cold",
            "allocation_type": "require",
        }
        storage.save()
        mocker.patch("metadata.service.es_index_maintenance.IndexList").return_value.indices = [FIRST]
    Operation.mark(storage, 1, [FIRST], reason)
    getattr(worker.indices, method).side_effect = SystemExit()
    with pytest.raises(SystemExit):
        execute_es_index_operation(1)
    task = Operation.objects.get()
    assert task.submitted_at is None
    Operation.objects.update(next_check_at=timezone.now())
    execute_es_index_operation(1)
    task.refresh_from_db()
    assert task.status == Operation.PENDING
    assert task.last_error == "Interrupted"
    assert task.next_retry_at is not None


def test_summary_dedup_and_size_refresh(storage):
    Operation.mark(storage, 1, [FIRST], "ALIAS")
    Operation.mark(storage, 1, [FIRST, SECOND], "WARM")
    Operation.mark(storage, 1, [FIRST], "WARM", index_sizes={FIRST: 23})
    rows = list(Operation.plan_summary(1, timezone.localdate()))
    alias, warm = rows
    assert alias["size_bytes"] is None
    assert warm["index_count"] == 2
    assert warm["size_bytes"] == 23
    assert warm["unknown_size"] == 1
    assert warm["unknown_shards"] == 2


@pytest.mark.parametrize("exists", [False, True])
def test_confirm_missing_routing_or_node(storage, worker, exists):
    task = Operation(
        operation=Operation.REALLOCATE,
        index_name=FIRST,
        cluster_id=1,
        target={"allocation_attr_name": "tier", "allocation_attr_value": "cold", "allocation_type": "exclude"},
    )
    worker.cluster.state.return_value = {}
    worker.indices.exists.return_value = exists
    assert confirm_index_operation(task) is (not exists)
    worker.cluster.state.return_value = {
        "routing_table": {"indices": {FIRST: {"shards": {"0": [{"state": "STARTED", "node": "gone"}]}}}}
    }
    assert confirm_index_operation(task) is False
