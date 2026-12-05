import datetime
from unittest.mock import Mock, PropertyMock, patch

import pytest

from metadata.models import ESStorage
from metadata.task.es_rotation import (
    ROTATION_BATCH_SIZE,
    iter_rotation_batches,
    rotation_is_current,
    table_index_aliases,
)


@pytest.fixture
def rotation():
    storage = ESStorage(
        table_id="sample.logs",
        bk_tenant_id="example",
        storage_cluster_id=1,
        slice_gap=1440,
        slice_size=1,
        retention=3,
        time_zone=0,
        date_format="%Y%m%d",
    )
    now = datetime.datetime(2001, 1, 2, 23, tzinfo=datetime.UTC)
    index = "v2_sample_logs_20010102_0"
    client = Mock()
    storage.get_client = Mock(return_value=client)
    storage.refresh_from_db = Mock()
    storage.is_mapping_same = Mock(return_value=True)
    stats = {"primaries": {"store": {"size_in_bytes": 1024}}}
    client.indices.stats.return_value = {"_shards": {"failed": 0}, "indices": {index: stats}}
    aliases = {}
    for date in ("20010102", "20010103"):
        aliases[f"write_{date}_sample_logs"] = {}
        aliases[f"sample_logs_{date}_read"] = {}
    client.indices.get_alias.return_value = {
        index: {"aliases": aliases},
        "v2_sample_logs_20010101_0": {"aliases": {"sample_logs_20010102_read": {}}},
    }
    client.indices.get_mapping.return_value = {index: {"mappings": {"properties": {"log": {"type": "text"}}}}}
    with patch.object(ESStorage, "now", new_callable=PropertyMock, return_value=now):
        yield storage, client, index


@pytest.mark.parametrize(
    "change",
    ["none", "size", "missing_read", "wrong_write", "mapping", "expired", "partial", "failed", "prefix", "route"],
)
def test_rotation_decision(rotation, change):
    storage, client, index = rotation
    stats = client.indices.stats.return_value
    aliases = client.indices.get_alias.return_value
    if change == "size":
        stats["indices"][index]["primaries"]["store"]["size_in_bytes"] = 1024**3 + 1
    elif change == "missing_read":
        del aliases[index]["aliases"]["sample_logs_20010103_read"]
    elif change == "wrong_write":
        aliases["other"] = {"aliases": {"write_20010103_sample_logs": {}}}
    elif change == "mapping":
        storage.is_mapping_same.return_value = False
    elif change == "expired":
        storage.retention = 0
    elif change == "partial":
        stats["_shards"]["failed"] = 1
    elif change == "failed":
        client.indices.get_alias.side_effect = TimeoutError
    elif change == "prefix":
        stats["indices"]["v2_sample_logs_longer_20010102_0"] = stats["indices"].pop(index)
    elif change == "route":
        storage.refresh_from_db.side_effect = lambda: setattr(storage, "storage_cluster_id", 2)

    [(row, snapshot)] = iter_rotation_batches([storage])
    assert (snapshot is not None and rotation_is_current(row, snapshot)) == (change == "none")


def test_queries_are_shared_only_within_cluster_and_tenant(rotation):
    storage, client, index = rotation
    others = []
    for tenant, cluster in [("example", 1), (None, 1), ("example", 2)]:
        other = ESStorage(table_id="sample.second", bk_tenant_id=tenant, storage_cluster_id=cluster)
        other.get_client = Mock()
        others.append(other)
        other.get_client.return_value.indices.stats.return_value = {"_shards": {"failed": 0}}
        other.get_client.return_value.indices.get_alias.return_value = {}
        other.get_client.return_value.indices.get_mapping.return_value = {}
    list(iter_rotation_batches([storage, *others]))
    assert [s.get_client.call_count for s in [storage, *others]] == [1, 0, 1, 1]
    client.indices.stats.assert_called_once()
    assert storage.search_format_v2() in client.indices.stats.call_args.kwargs["index"]
    assert others[0].search_format_v2() in client.indices.stats.call_args.kwargs["index"]
    assert client.indices.get_alias.call_count == 2
    assert storage.search_format_v2() in client.indices.get_alias.call_args_list[0].kwargs["index"]
    assert f"write_*_{storage.index_name}" in client.indices.get_alias.call_args_list[1].kwargs["name"]
    assert f"write_*_{others[0].index_name}" in client.indices.get_alias.call_args_list[1].kwargs["name"]
    client.indices.get_mapping.assert_called_once_with(index=index, ignore_unavailable=True)


@pytest.mark.parametrize("needs_rotation", [True, False])
def test_batch_decision_preserves_maintenance(rotation, mocker, needs_rotation):
    from metadata.task import tasks

    storage, client, index = rotation
    storage.mapping_settings = storage.index_settings = '{"enabled": true}'
    if needs_rotation:
        client.indices.get_alias.return_value[index]["aliases"].pop("write_20010103_sample_logs")
    mocker.patch.object(
        tasks.models.ResultTable.objects, "filter"
    ).return_value.exclude.return_value.exists.return_value = False
    mocker.patch.object(tasks.metrics, "report_all")
    storage.index_exist = Mock(return_value=True)
    storage.update_index_and_aliases = Mock()
    maintenance = {
        name: mocker.patch.object(storage, name)
        for name in (
            "create_snapshot",
            "clean_index_v2",
            "clean_history_es_index",
            "clean_snapshot",
            "reallocate_index",
        )
    }
    [(row, snapshot)] = iter_rotation_batches([storage])

    assert tasks._manage_es_storage(row, snapshot) == (not needs_rotation)
    assert storage.index_exist.call_count == int(needs_rotation)
    assert storage.update_index_and_aliases.call_count == int(needs_rotation)
    for name in ("create_snapshot", "clean_history_es_index", "clean_snapshot"):
        maintenance[name].assert_called_once_with()
    expected_aliases = table_index_aliases(row, snapshot)
    for name in ("clean_index_v2", "reallocate_index"):
        if needs_rotation:
            maintenance[name].assert_called_once_with()
        else:
            maintenance[name].assert_called_once_with(alias_list=expected_aliases)


@pytest.mark.parametrize("empty_setting", ["index_settings", "mapping_settings"])
def test_invalid_settings_keep_rotation_delay(rotation, mocker, empty_setting):
    from metadata.task import tasks

    storage, _, _ = rotation
    storage.index_settings = storage.mapping_settings = '{"enabled": true}'
    setattr(storage, empty_setting, "{}")
    query = mocker.patch.object(tasks.models.ResultTable.objects, "filter")
    query.return_value.exclude.return_value.exists.return_value = False

    assert tasks._manage_es_storage(storage) is False


def test_concurrent_create_rechecks_physical_name(rotation):
    from elasticsearch import RequestError

    storage, client, index = rotation
    storage.es_client = client
    client.indices.get_settings.side_effect = [{}, {index: {}}]
    client.indices.create.side_effect = RequestError(400, "resource_already_exists_exception", {})
    with patch.object(ESStorage, "index_body", new_callable=PropertyMock, return_value={}):
        storage._create_index_with_retry(index)
    assert client.indices.get_settings.call_count == 2
    client.indices.create.assert_called_once()


@pytest.mark.parametrize("already_attached", [False, True])
def test_alias_retry_submits_only_remaining_actions(rotation, already_attached):
    from elasticsearch import NotFoundError

    storage, client, index = rotation
    storage.es_client = client
    storage.is_index_ready = Mock(return_value=True)
    alias = "write_20010102_sample_logs"
    add = {"add": {"alias": alias, "index": index}}
    remove = {"remove": {"alias": alias, "index": "old"}}
    client.indices.update_aliases.side_effect = [
        NotFoundError(404, "index_not_found_exception", {}),
        {"acknowledged": True},
    ]
    if already_attached:
        client.indices.get_alias.return_value = {index: {"aliases": {alias: {}}}}
    else:
        client.indices.get_alias.side_effect = NotFoundError(404, "alias missing", {})
    storage._update_aliases_with_retry([add, remove], index)
    client.indices.get_alias.assert_called_once_with(name=alias)
    writes = [call.kwargs["body"]["actions"] for call in client.indices.update_aliases.call_args_list]
    assert writes == ([[add, remove]] if already_attached else [[add, remove], [add]])


def test_alias_read_timeout_rechecks_before_writing(rotation):
    from elasticsearch import ConnectionTimeout, NotFoundError

    storage, client, index = rotation
    storage.es_client = client
    storage.is_index_ready = Mock(return_value=True)
    alias = "sample_alias"
    add = {"add": {"index": index, "alias": alias}}
    remove = {"remove": {"index": "old_index", "alias": alias}}
    client.indices.update_aliases.side_effect = [NotFoundError(404, "index_not_found_exception", {}), {}]
    client.indices.get_alias.side_effect = [
        ConnectionTimeout("TIMEOUT", "read timed out"),
        NotFoundError(404, "missing"),
    ]

    storage._update_aliases_with_retry([remove, add], index)

    assert [call[0] for call in client.indices.method_calls] == [
        "update_aliases",
        "get_alias",
        "get_alias",
        "update_aliases",
    ]
    assert client.indices.update_aliases.call_args.kwargs["body"]["actions"] == [add]


@pytest.mark.parametrize(("status", "expected_reads"), [(503, 3), (403, 1)])
def test_failed_alias_read_never_replays_writes(rotation, status, expected_reads):
    from elasticsearch import TransportError

    storage, client, index = rotation
    storage.es_client = client
    storage.is_index_ready = Mock(return_value=True)
    client.indices.update_aliases.side_effect = TransportError(503, "write unavailable")
    read_error = TransportError(status, "read failed")
    client.indices.get_alias.side_effect = read_error

    with pytest.raises(TransportError) as error:
        storage._update_aliases_with_retry([{"add": {"index": index, "alias": "sample_alias"}}], index)

    assert error.value is read_error
    assert client.indices.get_alias.call_count == expected_reads
    client.indices.update_aliases.assert_called_once()


def test_cleanup_rechecks_missing_indices_and_aliases(rotation):
    from elasticsearch import NotFoundError

    from metadata.models.storage import _delete_es_aliases, _delete_es_index

    _, client, index = rotation
    client.indices.delete.side_effect = NotFoundError(404, "index_not_found_exception", {})
    client.indices.exists.return_value = False
    _delete_es_index(client, index)
    client.indices.exists.assert_called_once_with(index=index)
    client.indices.delete.assert_called_once()
    client.indices.delete_alias.side_effect = [NotFoundError(404, "aliases_not_found_exception", {}), {}]
    client.indices.get_alias.return_value = {index: {"aliases": {"still_expired": {}}}}
    _delete_es_aliases(client, index, ["gone", "still_expired"])
    client.indices.get_alias.assert_called_once_with(index=index)
    assert [call.kwargs["name"] for call in client.indices.delete_alias.call_args_list] == [
        "gone,still_expired",
        "still_expired",
    ]


def test_alias_retry_retries_when_index_not_ready(rotation, mocker):
    import elasticsearch5

    storage, client, index = rotation
    storage.es_client = client
    mocker.patch("tenacity.nap.time.sleep")
    storage.is_index_ready = Mock(side_effect=[False, True])
    action = {"add": {"index": index, "alias": "write_20010102_sample_logs"}}
    client.indices.update_aliases.return_value = {"acknowledged": True}

    storage._update_aliases_with_retry([action], index)

    assert storage.is_index_ready.call_count == 2
    client.indices.get_alias.assert_not_called()
    client.indices.update_aliases.assert_called_once()

    client.reset_mock()
    storage.is_index_ready = Mock(return_value=False)
    with pytest.raises(elasticsearch5.NotFoundError):
        storage._update_aliases_with_retry([action], index)

    assert storage.is_index_ready.call_count == 4
    client.indices.get_alias.assert_not_called()
    client.indices.update_aliases.assert_not_called()


@pytest.mark.parametrize(
    ("sleep_interval", "expected_sleeps"),
    [(3, [3 / ROTATION_BATCH_SIZE, 3]), (0, [])],
)
def test_cluster_lock_throttles_skipped_and_rotated_tables(rotation, mocker, sleep_interval, expected_sleeps):
    from metadata.task import tasks

    storage, _, _ = rotation
    second = ESStorage(table_id="sample.second", bk_tenant_id="example", storage_cluster_id=1)
    mocker.patch.object(tasks.models.ESStorage.objects, "filter", return_value=[storage, second])
    mocker.patch.object(tasks, "iter_rotation_batches", return_value=[(storage, ({}, {})), (second, ({}, {}))])
    mocker.patch.object(tasks, "_manage_es_storage", side_effect=[True, False])
    mocker.patch.object(tasks.metrics, "report_all")
    mocker.patch.object(tasks.settings, "ES_INDEX_ROTATION_SLEEP_INTERVAL_SECONDS", sleep_interval)
    sleep = mocker.patch.object(tasks.time, "sleep")

    tasks._manage_es_storage_with_cluster_lock([1, 2], cluster_id=1)

    assert [call.args[0] for call in sleep.call_args_list] == expected_sleeps


def test_batch_missing_aliases_returns_empty_bindings_without_error_log(rotation, mocker):
    from elasticsearch import NotFoundError

    from metadata.task import es_rotation

    storage, client, _ = rotation
    client.indices.get_alias.side_effect = NotFoundError(404, "alias missing", {})
    log_exception = mocker.patch.object(es_rotation.logger, "exception")

    [(row, snapshot)] = iter_rotation_batches([storage])

    log_exception.assert_not_called()
    assert snapshot is not None
    assert snapshot.index_aliases == {}
    assert snapshot.write_bindings == {}
    assert rotation_is_current(row, snapshot) is False


@pytest.mark.parametrize("case", ["latest_wins", "newer_ready", "newer_not_ready_strict"])
def test_create_or_update_aliases_reconciles_duplicate_write_alias(rotation, case):
    storage, client, index = rotation
    storage.es_client = client
    stale_index = "v2_sample_logs_20010101_0"
    newer_index = "v2_sample_logs_20010102_1"
    write_alias = "write_20010102_sample_logs"
    read_alias = "sample_logs_20010102_read"
    current = {"datetime_object": storage.now, "index": 0, "index_version": "v2", "size": 1024}
    latest = current if case == "latest_wins" else {**current, "index": 1}
    storage.current_index_info = Mock(side_effect=[current, latest])
    storage.is_index_ready = Mock(side_effect=[True, case != "newer_not_ready_strict"])
    client.indices.get_alias.side_effect = [
        {},
        {stale_index: {"aliases": {write_alias: {}}}, index: {"aliases": {write_alias: {}}}},
    ]
    storage._update_aliases_with_retry = Mock()

    if case == "newer_not_ready_strict":
        with pytest.raises(RuntimeError):
            storage.create_or_update_aliases(ahead_time=0, strict=True)
        storage._update_aliases_with_retry.assert_called_once()
        return

    assert storage.create_or_update_aliases(ahead_time=0) is True
    assert storage._update_aliases_with_retry.call_count == 2
    repair_actions = storage._update_aliases_with_retry.call_args_list[1].args[0]
    if case == "latest_wins":
        assert repair_actions == [
            {"remove": {"index": stale_index, "alias": write_alias}},
            {"add": {"index": index, "alias": write_alias}},
        ]
    else:
        assert repair_actions == [
            {"remove": {"index": stale_index, "alias": write_alias}},
            {"remove": {"index": index, "alias": write_alias}},
            {"add": {"index": newer_index, "alias": write_alias}},
            {"add": {"index": newer_index, "alias": read_alias}},
        ]


def test_update_index_v2_creates_index_when_all_ahead_indices_deleted(rotation):
    import elasticsearch5

    storage, client, _ = rotation
    storage.es_client = client
    storage.is_index_enable = Mock(return_value=True)
    storage.create_index_v2 = Mock(return_value=True)
    ahead_dt = storage.now + datetime.timedelta(days=1)
    ahead_index = storage.make_index_name(ahead_dt, 0, "v2")
    storage.current_index_info = Mock(
        side_effect=[
            {"datetime_object": ahead_dt, "index": 0, "index_version": "v2", "size": 0},
            elasticsearch5.NotFoundError(404, "index not found", {}),
        ]
    )

    assert storage.update_index_v2() is True

    client.indices.delete.assert_called_once_with(index=ahead_index)
    storage.create_index_v2.assert_called_once_with()


@pytest.mark.parametrize("still_present", [False, True])
def test_delete_snapshot_rechecks_missing_snapshot(rotation, mocker, still_present):
    from elasticsearch import NotFoundError

    from metadata.models import storage as storage_module

    storage, client, _ = rotation
    storage.es_client = client
    mocker.patch.object(storage_module.EsSnapshotIndice.objects, "filter")
    client.snapshot.delete.side_effect = NotFoundError(404, "snapshot_missing_exception", {})
    client.snapshot.get.return_value = {"snapshots": [{"snapshot": "snap_1"}] if still_present else []}

    if still_present:
        with pytest.raises(NotFoundError):
            storage.delete_snapshot.__wrapped__(storage, "snap_1", "repo_1")
    else:
        storage.delete_snapshot.__wrapped__(storage, "snap_1", "repo_1")

    client.snapshot.get.assert_called_once_with(repository="repo_1", snapshot="snap_1", ignore_unavailable=True)


@pytest.mark.parametrize("mapping_matches", [True, False])
def test_batch_reuses_mapping_without_per_table_get_mapping(rotation, mapping_matches):
    storage, client, index = rotation
    del storage.is_mapping_same
    storage.es_client = Mock()
    db_properties = (
        {"log": {"type": "text"}} if mapping_matches else {"log": {"type": "text"}, "extra": {"type": "long"}}
    )
    with (
        patch.object(ESStorage, "es_version", new_callable=PropertyMock, return_value=7),
        patch.object(
            ESStorage,
            "index_body",
            new_callable=PropertyMock,
            return_value={"mappings": {"properties": db_properties}},
        ),
    ):
        [(row, snapshot)] = iter_rotation_batches([storage])
        assert rotation_is_current(row, snapshot) is mapping_matches

    client.indices.get_mapping.assert_called_once_with(index=index, ignore_unavailable=True)
    storage.es_client.indices.get_mapping.assert_not_called()


def test_batch_mapping_failure_falls_back_to_per_table_mapping(rotation):
    storage, client, index = rotation
    client.indices.get_mapping.side_effect = TimeoutError("mapping timeout")

    [(row, snapshot)] = iter_rotation_batches([storage])

    assert snapshot is not None
    assert snapshot.index_mappings == {}
    assert rotation_is_current(row, snapshot) is True
    storage.is_mapping_same.assert_called_once_with(index)


def test_clean_index_v2_and_reallocate_reuse_batch_aliases_and_sync_deletions(rotation, mocker):
    from metadata.models import storage as storage_module

    storage, client, index = rotation
    storage.es_client = Mock()
    storage.warm_phase_days = 1
    storage.warm_phase_settings = {
        "allocation_attr_name": "box_type",
        "allocation_attr_value": "warm",
        "allocation_type": "include",
    }
    orphan_expired = "v2_sample_logs_20001220_0"
    custom_alias_index = "v2_sample_logs_20001221_0"
    warm_index = "v2_sample_logs_20010101_0"
    other_table_index = "v2_sample_logs_longer_20001220_0"

    client.indices.get_alias.return_value = {
        index: client.indices.get_alias.return_value[index],
        orphan_expired: {"aliases": {}},
        custom_alias_index: {"aliases": {"custom_keep_alias": {}}},
        warm_index: {"aliases": {"sample_logs_20001220_read": {}, "sample_logs_20010101_read": {}}},
        other_table_index: {"aliases": {}},
    }
    mocker.patch.object(storage_module.EsSnapshot.objects, "filter").return_value.exists.return_value = False
    mocker.patch.object(storage_module.EsSnapshotIndice.objects, "filter").return_value.values_list.return_value = []
    mocker.patch.object(storage_module.settings, "ES_RETAIN_INVALID_ALIAS", True)
    mock_ilo = mocker.patch.object(storage_module, "IndexList")
    mock_ilo.return_value.indices = []

    [(row, snapshot)] = iter_rotation_batches([storage])
    reusable = table_index_aliases(row, snapshot)

    assert other_table_index not in reusable
    assert orphan_expired in reusable
    assert custom_alias_index in reusable

    storage.es_client.indices.get_alias.return_value = {orphan_expired: {"aliases": {}}}

    assert row.clean_index_v2(alias_list=reusable) is True
    # 整索引删除候选会实时复读一次确认无新增别名；孤儿过期索引被删除，自定义保护索引保留，过期历史读别名被清理
    storage.es_client.indices.get_alias.assert_called_once_with(index=orphan_expired, ignore_unavailable=True)
    storage.es_client.indices.delete.assert_called_once_with(index=orphan_expired)
    storage.es_client.indices.delete_alias.assert_called_once_with(index=warm_index, name="sample_logs_20001220_read")
    assert orphan_expired not in reusable
    assert "sample_logs_20001220_read" not in reusable[warm_index]["aliases"]

    row.reallocate_index(alias_list=reusable)
    # reallocate_index 零额外 get_alias，且不会再看到已删索引
    assert storage.es_client.indices.get_alias.call_count == 1
    assert mock_ilo.call_args.kwargs["index_names"] == [warm_index]


def test_clean_index_v2_skips_recheck_without_delete_candidates(rotation, mocker):
    from metadata.models import storage as storage_module

    storage, client, index = rotation
    storage.es_client = Mock()
    warm_index = "v2_sample_logs_20010101_0"
    client.indices.get_alias.return_value = {
        index: client.indices.get_alias.return_value[index],
        warm_index: {"aliases": {"sample_logs_20001220_read": {}, "sample_logs_20010101_read": {}}},
    }
    mocker.patch.object(storage_module.EsSnapshot.objects, "filter").return_value.exists.return_value = False
    mocker.patch.object(storage_module.EsSnapshotIndice.objects, "filter").return_value.values_list.return_value = []

    [(row, snapshot)] = iter_rotation_batches([storage])
    reusable = table_index_aliases(row, snapshot)

    assert row.clean_index_v2(alias_list=reusable) is True
    storage.es_client.indices.get_alias.assert_not_called()
    storage.es_client.indices.delete.assert_not_called()
    storage.es_client.indices.delete_alias.assert_called_once_with(index=warm_index, name="sample_logs_20001220_read")


def test_clean_index_v2_recheck_aborts_delete_when_alias_added_after_prefetch(rotation, mocker):
    from metadata.models import storage as storage_module

    storage, client, index = rotation
    storage.es_client = Mock()
    orphan_expired = "v2_sample_logs_20001220_0"
    client.indices.get_alias.return_value = {
        index: client.indices.get_alias.return_value[index],
        orphan_expired: {"aliases": {}},
    }
    storage.es_client.indices.get_alias.return_value = {
        orphan_expired: {"aliases": {"custom_keep_alias": {}, "sample_logs_20001220_read": {}}}
    }
    mocker.patch.object(storage_module.EsSnapshot.objects, "filter").return_value.exists.return_value = False
    mocker.patch.object(storage_module.EsSnapshotIndice.objects, "filter").return_value.values_list.return_value = []
    mocker.patch.object(storage_module.settings, "ES_RETAIN_INVALID_ALIAS", True)

    [(row, snapshot)] = iter_rotation_batches([storage])
    reusable = table_index_aliases(row, snapshot)

    assert row.clean_index_v2(alias_list=reusable) is True
    storage.es_client.indices.get_alias.assert_called_once_with(index=orphan_expired, ignore_unavailable=True)
    storage.es_client.indices.delete.assert_not_called()
    storage.es_client.indices.delete_alias.assert_called_once_with(
        index=orphan_expired, name="sample_logs_20001220_read"
    )
    assert reusable[orphan_expired]["aliases"] == {"custom_keep_alias": {}}


def test_es56_partial_404_preserves_matched_write_aliases(rotation):
    import elasticsearch5

    from metadata.models.storage import _extract_es_alias_payload

    storage, client, index = rotation
    missing = ESStorage(
        table_id="sample.missing",
        bk_tenant_id="example",
        storage_cluster_id=1,
        slice_gap=1440,
        slice_size=1,
        retention=3,
        time_zone=0,
        date_format="%Y%m%d",
    )
    missing.get_client = Mock(return_value=client)
    missing.refresh_from_db = Mock()
    missing.is_mapping_same = Mock(return_value=True)

    index_aliases = client.indices.get_alias.return_value
    partial_write_body = {
        index: {
            "aliases": {
                "write_20010102_sample_logs": {},
                "write_20010103_sample_logs": {},
            }
        }
    }
    client.indices.get_alias.side_effect = [
        index_aliases,
        elasticsearch5.NotFoundError(404, "alias missing", partial_write_body),
    ]

    [(healthy_row, healthy_snapshot), (missing_row, missing_snapshot)] = iter_rotation_batches([storage, missing])

    assert rotation_is_current(healthy_row, healthy_snapshot) is True
    assert rotation_is_current(missing_row, missing_snapshot) is False
    assert _extract_es_alias_payload({"error": {"type": "alias_not_found_exception"}, "status": 404}) == {}
